"""Build repeatable English, bilingual and forced-cut controls. No ASR or network.

Run with Python -m tests.benchmark.prepare_calibration_controls. Use --raw for
LibriSpeech chapters, --recordings and --synthetic for the existing prepared
corpora. Source materials and generated evaluation data stay outside Git.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import wave

import av
import numpy as np

from tests.benchmark.generate_qwen_corpus import RATE, _speech, _synthesize


# Each measured interval is the inserted waveform of an isolated spoken token.
# These stress probes are deliberately separate from intact human recordings.
PROBES = {
    ("zh", "tune"): (
        "运行 检查 切换 模型 开启 记录 关闭 提示 输入 名字 "
        "复制 文字 选择 保存 预览 字幕 对齐 时间 标记 完成 "
        "继续 等待 读取 文档 打开 文件 接收 反馈 提交 结果"
    ),
    ("en", "tune"): (
        "open window select language record voice check speaker repeat slowly "
        "close preview start playback compare timing export captions finish first "
        "project remove silence enter title enable settings update audio monitor "
        "watch progress review notes correct spelling measure volume save changes"
    ),
    ("zh", "holdout"): (
        "春天 午后 花园 蝴蝶 天空 颜色 远处 汽车 经过 桥梁 "
        "街道 两旁 树木 安静 阳光 温暖 走过 公园 抬头 看见 "
        "白云 慢慢 穿过 山谷 北方 城市 清晨 广场 窗外 雨水"
    ),
    ("en", "holdout"): (
        "green orchard river valley wind leaves flowing water stone bridge "
        "crossing narrow road sunny afternoon morning coffee winter weather "
        "children playing outside white house entrance peaceful village "
        "little boat sailing along shore clear sky birds flying above"
    ),
}
CHAPTERS = (
    ("75918", "tune", (9, 10, 14, 17, 19, 20), ("Raoul", "Manicamp", "Bragelonne")),
    ("76324", "holdout", (0, 2, 4, 7, 15, 16, 25), ("Goliath", "Cynthia", "Joyce", "Sprague")),
    ("81414", "holdout", (1, 16, 19, 22, 23, 24), ("Kaffar", "Voltaire")),
)


def entity(term, kind="technical"):
    return {"term": term, "kind": kind, "confusions": []}


def store(root, name, rate, pcm, spans, **fields):
    path = root / f"{name}.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "NONE"))
        stream.writeframes(np.rint(pcm).clip(-32768, 32767).astype("<i2").tobytes())
    return {
        "id": name, "path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "duration_seconds": len(pcm) / rate, "reference_spans": spans,
        "reference_text": " ".join(s["text"] for s in spans), **fields,
    }


def chapter(root, raw, chapter_id, split, numbers, names):
    chapter = "6930-" + chapter_id
    labels = dict(line.split(maxsplit=1) for line in
                  (raw / f"{chapter}.trans.txt").read_text(encoding="utf8").splitlines())
    blocks, spans = [], []
    offset = 0
    for number in numbers:
        key = f"{chapter}-{number:04}"
        with av.open(str(raw / f"{key}.flac")) as source:
            samples = []
            for frame in source.decode(audio=0):
                if (frame.sample_rate, frame.layout.name, frame.format.name) != (16000, "mono", "s16"):
                    raise ValueError(key)
                samples.append(frame.to_ndarray()[0])
        block = np.concatenate(samples)
        spans.append({"start": offset / 16000, "end": (offset + len(block)) / 16000,
                      "text": labels[key], "utterance_id": key})
        blocks.append(block)
        offset += len(block)
    return store(
        root, "reader-" + chapter_id, 16000, np.concatenate(blocks), spans,
        category="english", source_kind="recording", source=f"LibriSpeech test-clean {chapter}",
        split=split, preset_id="en_v1", entities=[entity(x, "name") for x in names],
        glossary=[*names, "Milton", "Clara"], distractors=["Milton", "Clara"],
    )


def probes(root):
    requests = [(word, lang, 2) for (lang, _), script in PROBES.items() for word in script.split()]
    speech = _synthesize(list(dict.fromkeys(requests)))
    samples = []
    for (lang, split), script in PROBES.items():
        offset = 0
        blocks, spans = [], []
        for token in script.split():
            block = _speech(speech[token])
            blocks.append(block)
            spans.append({"start": offset/RATE, "end": (offset+len(block))/RATE, "text": token})
            offset += len(block)
        # The continuous floor removes long energy pauses. No transcript or
        # model-derived alignment is used to place a probe at a hard cut.
        mixed = np.concatenate(blocks) + np.random.default_rng(42).normal(0, 440, offset)
        if not 10 * RATE < offset < 30 * RATE:
            raise ValueError("Check voice or speech rate")
        samples.append(store(
            root, "cut-" + lang + ("-extra" if split == "holdout" else ""), RATE, mixed, spans, category="forced-cut",
            source_kind="sapi-token-splice", split=split, word_level=True,
            preset_id="cn" if lang == "zh" else "en_v1",
            overrides={"vad_filter": False, "chunk_length": 5},
        ))
    return samples


def selected(root, prepared, sample_id, end, category, terms=(), distractors=()):
    data = json.loads((prepared / "quality_corpus.json").read_text(encoding="utf8"))
    item = next(x for x in data["samples"] if x["id"] == sample_id)
    path = prepared / item["path"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
        raise ValueError("Source audio changed")
    with wave.open(str(path), "rb") as stream:
        rate = stream.getframerate()
        if stream.getparams()[:2] != (1, 2):
            raise ValueError("Expected mono PCM16")
        pcm = np.frombuffer(stream.readframes(round(end * rate) if end else stream.getnframes()), "<i2")
    spans = [span for span in item.get("reference_spans", []) if not end or span["start"] < end]
    if end and any(span["end"] > end for span in spans):
        raise ValueError("Would truncate an annotated phrase")
    row = store(root, sample_id, rate, pcm, spans, category=category, split="tune",
                source_kind=item["source_kind"], preset_id=item["preset_id"],
                entities=[entity(x) for x in terms], distractors=list(distractors),
                glossary=[*terms, *distractors])
    if not end:
        row["reference_text"] = item.get("reference_text") or ""
    return row


def prepare_reserve(root, raw):
    """Extra held-out scene checks from separate stretches of the same dialogue."""
    from tests.benchmark.generate_qwen_corpus import _mix, _music
    from tests.benchmark.prepare_qwen_recordings import GRID, cut_audio, read_intervals

    intervals = read_intervals(raw / GRID)
    root.mkdir(parents=True, exist_ok=False)
    samples = []
    for label, left, right in (("mixed", 876.6, 931.), ("music", 470., 526.),
                               ("quiet", 544., 579.)):
        pcm, spans = cut_audio(raw / "cs-audio.bin", intervals, left, right)
        if label == "music":
            pcm = _mix(pcm.astype(float), _music(len(pcm), 16000), 8)
        if label == "quiet":
            pcm = pcm.astype(float) * .08
        samples.append(store(
            root, "reserve-" + label, 16000, pcm, spans, category=label, split="holdout",
            preset_id="cn2" if label == "mixed" else "cn",
            source_kind="recording" if label == "mixed" else "derived-recording",
            source={"dataset": "BAAI/CS-Dialogue", "file": GRID, "left": left, "right": right},
        ))
    path = root / "quality_corpus.json"
    path.write_text(json.dumps({"schema_version": 1, "samples": samples}, indent=2,
                               ensure_ascii=False) + "\n", encoding="utf8", newline="\n")
    print(path, hashlib.sha256(path.read_bytes()).hexdigest())


def prepare(root, raw, recordings, synthetic):
    root.mkdir(parents=True, exist_ok=False)
    samples = [chapter(root, raw, *args) for args in CHAPTERS]
    samples += [
        selected(root, recordings, "dialogue-code-switch", 96, "mixed",
                 ("vocabulary", "sentence", "word"), ("syllable", "curriculum")),
        selected(root, recordings, "dialogue-music", None, "music"),
        selected(root, synthetic, "code-switch", None, "mixed",
                 ("Python", "Visual Studio Code", "GitHub", "JSON", "Docker"), ("Linux", "Oracle")),
        selected(root, synthetic, "fast-technical", None, "technical",
                 ("傅里叶变换", "梅尔滤波", "语音活动检测", "量化精度"), ("余弦变换", "小波变换")),
        selected(root, synthetic, "intentional-repetition", None, "emphasis"),
        selected(root, synthetic, "music", None, "negative", (), ("张伟", "PyTorch")),
        selected(root, synthetic, "silence", None, "negative", (), ("王明", "Qwen")),
        *probes(root),
    ]
    path = root / "quality_corpus.json"
    path.write_text(json.dumps({"schema_version": 1, "samples": samples}, indent=2,
                               ensure_ascii=False) + "\n", encoding="utf8", newline="\n")
    print(path, hashlib.sha256(path.read_bytes()).hexdigest())


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("output-dir", "raw", "recordings", "synthetic"):
        cli.add_argument("--" + arg, type=Path, required=True)
    cli.add_argument("--reserve-dir", type=Path)
    args = cli.parse_args()
    prepare(args.output_dir, args.raw, args.recordings, args.synthetic)
    if args.reserve_dir:
        prepare_reserve(args.reserve_dir, args.raw)
