"""Build offline, speaker-disjoint Mandarin probes from AISHELL-1 recordings.

Use an extracted test directory or the compact local copy described in
docs/development/calibration_cn.md. No audio, transcripts or ASR results ship.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import wave

RATE = 16_000
# Ordered utterance IDs, normalized reference strings and per-utterance PCM hashes.
SOURCE_SHA256 = "305228489aeac7872ea7ea7f0d3ce100de238f01f8063fb70a827ec90bfbfa86"


@dataclass(frozen=True)
class Probe:
    topic: str
    ids: tuple[str, ...]
    glossary: tuple[str, ...]  # Fixed project hints, never computed from a transcript.
    distractors: tuple[str, ...]
    names: tuple[tuple[str, str], ...] = ()
    technical: tuple[str, ...] = ()
    homophones: tuple[tuple[str, str], ...] = ()


# Include difficult unhinted names and unrelated glossary entries. Labels are
# manually selected from the reference corpus, independent of recognition runs.
TUNE = (
    Probe("cloud", ("S0770W0304", "S0770W0316", "S0901W0473", "S0901W0467",
                    "S0901W0329", "S0901W0328", "S0901W0316"),
          ("混合云", "物联网", "边缘计算", "虚拟机"), ("边缘计算", "虚拟机"),
          technical=("服务器", "云盘", "网络空间", "云计算", "混合云", "物联网", "芯片"),
          homophones=(("市场", "试场"),)),
    Probe("appeal", ("S0770W0474", "S0770W0471"),
          ("李冬梅", "门头沟", "王建国", "听证会"), ("王建国", "听证会"),
          names=(("李冬梅", "李东梅"),), technical=("行政批复",),
          homophones=(("复议", "附议"), ("雁翅镇", "燕翅镇"))),
    Probe("internship", ("S0770W0458",), ("邓泽惠", "王明"), ("王明",),
          names=(("张林", "张琳"), ("邓泽惠", "邓泽慧"))),
    Probe("skating", ("S0770W0359", "S0770W0371"),
          ("佟健", "申雪", "双人滑"), ("申雪", "双人滑"),
          names=(("庞清", "庞青"), ("佟健", "童健"))),
    Probe("graphics", ("S0901W0465",), ("黄欣", "佟继萍", "田林"), ("田林",),
          names=(("黄欣", "黄鑫"), ("佟继萍", "童继平"), ("王亦菲", "王艺菲"),
                 ("张诗欢", "章诗欢"))),
    Probe("property", ("S0913W0172",), ("中原地产", "张大伟", "王石"), ("王石",),
          names=(("张大伟", "张大纬"),), technical=("市场总监",)),
    Probe("mortgage", ("S0913W0165",), ("按揭贷款", "公积金"), ("公积金",),
          technical=("按揭贷款", "外债")),
)
HOLDOUT = (
    Probe("finance", ("S0916W0233", "S0916W0240", "S0916W0232", "S0916W0241",
                      "S0768W0233", "S0768W0232"),
          ("商业银行", "机构投资者", "期权", "市盈率"), ("期权", "市盈率"),
          technical=("商业银行", "基金管理公司", "资本市场", "机构投资者", "债务风险", "偿债风险")),
    Probe("authentication", ("S0916W0145",), ("加解密", "证书"), ("证书",),
          technical=("加解密", "认证"), homophones=(("功夫", "工夫"),)),
    Probe("combat", ("S0768W0351", "S0768W0347"),
          ("徐永昊", "张伟丽", "拳击"), ("张伟丽", "拳击"),
          names=(("徐永昊", "徐永浩"),), technical=("地面技术",),
          homophones=(("防摔", "防衰"), ("无疑", "无遗"))),
    Probe("appliances", ("S0916W0308", "S0916W0321"),
          ("乌守保", "美的", "格力"), ("格力",),
          names=(("乌守保", "乌守宝"), ("赵继宏", "赵继红")), technical=("厨电",),
          homophones=(("电器", "电气"),)),
    Probe("battery", ("S0767W0334", "S0767W0333"),
          ("锂电池", "充电桩"), ("充电桩",), technical=("锂电池", "新能源车")),
    Probe("actors", ("S0903W0426", "S0903W0418"),
          ("郑嘉颖", "张智霖"), ("张智霖",),
          names=(("陈展鹏", "陈展朋"), ("郑嘉颖", "郑嘉影"))),
    Probe("press", ("S0767W0240",), ("王颖春", "林海"), ("林海",),
          names=(("王婷", "王庭"), ("王颖春", "王影春"))),
    Probe("soil", ("S0903W0224",), ("测土配方施肥", "水土保持"), ("水土保持",),
          technical=("土壤有机质", "测土配方施肥", "培肥地力")),
)


def labels(probe: Probe, text: str) -> list[dict]:
    entities = []
    for kind, pairs in (("name", probe.names), ("technical", [(t, "") for t in probe.technical]),
                        ("homophone", probe.homophones)):
        for term, confusion in pairs:
            if term not in text or (confusion and confusion in text):
                raise ValueError(f"Invalid entity or confusion in {probe.topic}")
            entities.append({"kind": kind, "term": term, "confusions": [confusion] if confusion else []})
    if not entities or any(t in text for t in probe.distractors):
        raise ValueError(f"Invalid probes in {probe.topic}")
    return entities


def read_pcm(root: Path, key: str) -> bytes:
    file = root / f"{key}.wav"
    if not file.exists():
        file = root / "wav" / "test" / key[6:11] / file.name
    with wave.open(str(file), "rb") as audio:
        if audio.getparams()[:3] != (1, 2, RATE):
            raise ValueError(f"Expected mono PCM16 at 16 kHz for {key}")
        pcm = audio.readframes(audio.getnframes())
        if not pcm or len(pcm) != audio.getnframes() * 2:
            raise ValueError(f"Empty or truncated audio for {key}")
        return pcm


def prepare(source_dir: Path, output_dir: Path) -> Path:
    if output_dir.exists():
        raise FileExistsError(output_dir)
    transcript = source_dir / "aishell_transcript_v0.8.txt"
    if not transcript.exists():
        transcript = source_dir / "transcript" / transcript.name
    requested = {f"BAC009{key}" for probe in TUNE + HOLDOUT for key in probe.ids}
    reference = {}
    with transcript.open(encoding="utf-8-sig") as lines:
        for line in lines:
            fields = line.split()
            if fields and fields[0] in requested:
                if fields[0] in reference or len(fields) < 2:
                    raise ValueError(f"Duplicate or empty transcript for {fields[0]}")
                reference[fields[0]] = "".join(fields[1:])

    fingerprint = hashlib.sha256()
    clips, speakers, seen = [], {}, set()
    for split, probes in (("tune", TUNE), ("holdout", HOLDOUT)):
        for probe in probes:
            data, spans = bytearray(), []
            for part in probe.ids:
                key, speaker = f"BAC009{part}", part[:5]
                if speakers.setdefault(speaker, split) != split:
                    raise ValueError(f"Speaker crosses splits: {speaker}")
                if key in seen or key not in reference:
                    raise ValueError(f"Repeated or missing utterance: {key}")
                seen.add(key)
                pcm, text = read_pcm(source_dir, key), reference[key]
                start = len(data) // 2
                data.extend(pcm)
                fingerprint.update(f"{key} {text} {hashlib.sha256(pcm).hexdigest()}\n".encode())
                spans.append({"start": start/RATE, "end": len(data)/(2*RATE), "text": text,
                              "utterance_id": key, "speaker": speaker})
            joined = " ".join(span["text"] for span in spans)
            clips.append((data, {
                "id": f"cn-{probe.topic}", "split": split, "category": "clear-mandarin",
                "source_kind": "recording", "preset_id": "cn", "duration_seconds": spans[-1]["end"],
                "source": {"dataset": "AISHELL-1", "partition": "test",
                           "span_source": "Whole utterances including silence, concatenated in order"},
                "reference_text": joined, "reference_spans": spans, "entities": labels(probe, joined),
                "glossary": list(probe.glossary), "distractors": list(probe.distractors),
            }))
    if fingerprint.hexdigest() != SOURCE_SHA256:
        raise ValueError("Unexpected AISHELL audio or annotation digest")
    output_dir.mkdir(parents=True)
    for data, sample in clips:
        path = output_dir / f"{sample['id']}.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            audio.writeframes(data)
        sample.update(path=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    manifest = output_dir / "quality_corpus.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "corpus_kind": "aishell-1-calibration", "sample_rate": RATE,
        "source_sha256": SOURCE_SHA256, "samples": [sample for _, sample in clips],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    result = prepare(args.source_dir, args.output_dir)
    print(result, hashlib.sha256(result.read_bytes()).hexdigest())
