"""Prepare local, non-commercial evaluation inputs from authorized recordings.

python -m tests.benchmark.prepare_qwen_recordings --source-dir RAW --output-dir NEW

No downloads or ASR calls. Keep the recordings, generated references and reports
outside the repository. CS-Dialogue uses the first (utterance) tier; LibriSpeech
provides clip boundaries and chapter text rather than word-level annotations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import wave

import av
import numpy as np

from tests.benchmark.generate_qwen_corpus import _mix, _music


RATE = 16000
CHAPTER = "6930-75918"
GRID = "ZH-CN_U0001_S0.TextGrid"
# Include silence on both sides, never cut through a labelled utterance.
CUTS = (
    ("dialogue-mandarin", "clear-mandarin", 388.8, 612.9),
    ("dialogue-code-switch", "mixed-mandarin-english", 1021., 1238.3),
    ("dialogue-mixed-phrases", "mixed-mandarin-english", 876.6, 999.3),
    ("dialogue-music", "mandarin-with-music", 406.8, 446.9),
)


def read_intervals(path: Path) -> list[dict]:
    """Read complete first-tier utterances, omitting non-lexical event tags."""
    tiers = re.split(r"(?m)^\s*item \[\d+\]:", path.read_text(encoding="utf-8-sig"))
    if len(tiers) < 2 or 'class = "IntervalTier"' not in tiers[1]:
        raise ValueError("Expected a first TextGrid interval tier")
    matches = re.findall(
        r'xmin\s*=\s*([\d.]+)\s+xmax\s*=\s*([\d.]+)\s+text\s*=\s*"((?:[^"]|"")*)"',
        tiers[1],
    )
    count = re.search(r"intervals:\s*size\s*=\s*(\d+)", tiers[1])
    if not count or int(count[1]) != len(matches):
        raise ValueError("Incomplete TextGrid annotation")
    spans = []
    previous = 0.
    for left, right, label in matches:
        start, end = float(left), float(right)
        if not previous <= start < end:
            raise ValueError("Unordered TextGrid intervals")
        previous = end
        text = " ".join(re.sub(r"<[^>]+>", " ", label.replace('""', '"')).split())
        if text:
            spans.append({"start": start, "end": end, "text": text})
    return spans


def cut_audio(source: Path, intervals: list[dict], left: float, right: float):
    spans = []
    for span in intervals:
        if span["end"] <= left or span["start"] >= right:
            continue
        if span["start"] < left or span["end"] > right:
            raise ValueError("Cut would truncate a labelled utterance")
        spans.append({**span, "start": round(span["start"] - left, 6),
                      "end": round(span["end"] - left, 6)})
    if not spans:
        raise ValueError("No utterances in requested interval")
    with wave.open(str(source), "rb") as audio:
        if audio.getparams()[:3] != (1, 2, RATE):
            raise ValueError("Expected 16 kHz mono PCM16")
        start = round(left * RATE)
        count = round(right * RATE) - start
        audio.setpos(start)
        data = audio.readframes(count)
    # Partial WAV downloads retain the original declared length.
    if len(data) != 2*count:
        raise ValueError("Insufficient WAV data for the requested reference interval")
    return np.frombuffer(data, dtype="<i2"), spans


def read_chapter(root: Path):
    transcript = root / f"{CHAPTER}.trans.txt"
    blocks, spans, files = [], [], {}
    offset = 0
    for index, line in enumerate(transcript.read_text(encoding="utf-8").splitlines()):
        key, text = line.split(maxsplit=1)
        if key != f"{CHAPTER}-{index:04d}":
            raise ValueError("Unexpected chapter order")
        path = root / f"{key}.flac"
        files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        with av.open(str(path)) as container:
            frames = []
            for frame in container.decode(audio=0):
                if (frame.sample_rate, frame.layout.name, frame.format.name) != (RATE, "mono", "s16"):
                    raise ValueError(f"Unexpected LibriSpeech format: {key}")
                frames.append(frame.to_ndarray()[0])
        block = np.concatenate(frames)
        blocks.append(block)
        spans.append({"text": text, "start": offset/RATE, "end": (offset+len(block))/RATE,
                      "utterance_id": key})
        offset += len(block)
    if len(blocks) != 21:
        raise ValueError("Expected all 21 chapter utterances")
    return np.concatenate(blocks), spans, {
        "dataset": "LibriSpeech", "chapter": CHAPTER, "audio_sha256": files,
        "annotation": transcript.name, "annotation_sha256": hashlib.sha256(transcript.read_bytes()).hexdigest(),
        "span_source": "Concatenated labelled FLAC extents, including clip-edge silence",
    }


def _save(root: Path, name: str, category: str, pcm, spans, origin, *, music=False, english=False):
    path = root / f"{name}.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        audio.writeframes(np.rint(pcm).astype("<i2").tobytes())
    text = " ".join(span["text"] for span in spans)
    # Lexical probes are taken from the references only, never supplied to ASR.
    terms = list(dict.fromkeys(
        token for span in spans if english or re.search(r"[\u4e00-\u9fff]", span["text"])
        for token in re.findall(r"[A-Za-z]+", span["text"]) if len(token) >= (8 if english else 3)
    ))
    return {
        "id": name, "path": path.name, "category": category,
        "source_kind": "recording-with-synthetic-music" if music else "recording",
        "source": origin, "duration_seconds": len(pcm)/RATE,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "preset_id": "en_v1" if english else "cn2" if category == "mixed-mandarin-english" else "cn",
        "reference_text": text, "reference_spans": spans, "reference_terms": terms,
    }


def prepare_recordings(source_dir: Path, output_dir: Path) -> Path:
    if output_dir.exists():
        raise FileExistsError(output_dir)
    grid, wav = source_dir / GRID, source_dir / "cs-audio.bin"
    intervals = read_intervals(grid)
    source = {
        "dataset": "BAAI/CS-Dialogue", "recording": grid.stem,
        "annotation": grid.name, "annotation_sha256": hashlib.sha256(grid.read_bytes()).hexdigest(),
        "wav_prefix_bytes": wav.stat().st_size, "wav_prefix_sha256": hashlib.sha256(wav.read_bytes()).hexdigest(),
        "span_source": "TextGrid tier 1 utterances, relative to source_start_seconds",
    }
    chapter = read_chapter(source_dir)
    clips = []
    for name, category, left, right in CUTS:
        audio, spans = cut_audio(wav, intervals, left, right)
        origin = {**source, "source_start_seconds": left, "source_end_seconds": right}
        if category == "mixed-mandarin-english":
            mixed = sum(bool(re.search("[A-Za-z]", span["text"]) and
                             re.search(r"[\u4e00-\u9fff]", span["text"])) for span in spans)
            if mixed < 3:
                raise ValueError("Insufficient bilingual utterances")
            origin["mixed_utterances"] = mixed
        if category == "mandarin-with-music":
            origin["synthetic_music_snr_db"] = 8
            audio = _mix(audio.astype(float), _music(len(audio), RATE), 8)
        clips.append((name, category, audio, spans, origin))
    output_dir.mkdir(parents=True)
    samples = [_save(output_dir, name, category, audio, spans, origin, music="synthetic_music_snr_db" in origin)
               for name, category, audio, spans, origin in clips]
    samples.append(_save(output_dir, "librispeech-chapter", "clear-english", *chapter, english=True))
    manifest = output_dir / "quality_corpus.json"
    manifest.write_text(json.dumps({
        "schema_version": 1, "corpus_kind": "recordings-and-derived-mix",
        "usage_scope": "local-noncommercial-evaluation-only", "sample_rate": RATE,
        "samples": samples,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    manifest = prepare_recordings(args.source_dir, args.output_dir)
    print(manifest, hashlib.sha256(manifest.read_bytes()).hexdigest())
