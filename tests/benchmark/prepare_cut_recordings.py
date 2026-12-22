"""Make phrase-level hard-cut controls from complete tune utterances, offline.

python -m tests.benchmark.prepare_cut_recordings --raw-cn RAW --raw-en REAL --output-dir NEW

The Mandarin WAVs and AISHELL-1 labels follow prepare_calibration_cn. Supply
the original LibriSpeech test-clean 6930-75918 FLACs and chapter transcription
in REAL. Compare each derived file with chunk_length=30 on the same waveform.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import av
import numpy as np

from tests.benchmark.prepare_calibration_cn import RATE, TUNE, read_pcm
from tests.benchmark.prepare_calibration_controls import CHAPTERS, store


# Only read the listed tune utterances. The negative control uses independent
# performances of a repeated phrase, not a copied waveform or generated speech.
RECIPES = (
    ("cut-cn-cloud", 3, ("BAC009S0901W0467", "BAC009S0901W0316")),
    ("cut-cn-mortgage", 4, ("BAC009S0913W0165",)),
    ("cut-cn-repeat", 3, ("BAC009S0770W0359", "BAC009S0770W0371")),
    ("cut-en-dialogue", 4, ("6930-75918-0009", "6930-75918-0010")),
    ("cut-en-square", 3, ("6930-75918-0019",)),
)
NOISE_RMS = 384
SEED = 2468


def read_flac(path: Path) -> bytes:
    with av.open(str(path)) as source:
        data = bytearray()
        for frame in source.decode(audio=0):
            if (frame.sample_rate, frame.layout.name, frame.format.name) != (RATE, "mono", "s16"):
                raise ValueError(f"Unexpected FLAC format for {path.name}")
            data.extend(frame.to_ndarray()[0].astype("<i2", copy=False).tobytes())
    return bytes(data)


def read_labels(path: Path, keys: set[str]) -> dict[str, str]:
    result = {}
    with path.open(encoding="utf-8-sig") as src:
        for line in src:
            parts = line.split()
            if parts and parts[0] in keys:
                key = parts[0]
                if key in result or len(parts) < 2:
                    raise ValueError(f"Invalid or duplicate reference for {key}")
                separator = "" if key.startswith("BAC009") else " "
                result[key] = separator.join(parts[1:])
    return result


def mix(blocks: list[bytes], seed: int) -> np.ndarray:
    """Adjust gain per utterance, preserving every sample including silences."""
    normalized = []
    for block in blocks:
        samples = np.frombuffer(block, dtype="<i2").astype(np.float64)
        if not samples.size or not samples.std():
            raise ValueError("No speech signal")
        gain = min(29_000 / np.abs(samples).max(), 3_500 / samples.std())
        normalized.append(samples * gain)
    clean = np.concatenate(normalized)
    floor = np.random.default_rng(seed).normal(0, NOISE_RMS, len(clean))
    if np.abs(clean + floor).max() > 32_767:
        raise ValueError("Noise would clip the signal")
    return clean + floor


def prepare(raw_cn: Path, raw_en: Path, output_dir: Path) -> Path:
    if output_dir.exists():
        raise FileExistsError(output_dir)
    allowed = {"BAC009" + key for probe in TUNE for key in probe.ids}
    allowed.update(f"6930-{chapter}-{n:04}" for chapter, split, ids, _ in CHAPTERS
                   if split == "tune" for n in ids)
    keys = {k for _, _, ids in RECIPES for k in ids}
    if keys - allowed:
        raise ValueError("Only tuning utterances are allowed")
    cn_path = raw_cn / "aishell_transcript_v0.8.txt"
    if not cn_path.exists():
        cn_path = raw_cn / "transcript" / cn_path.name
    labels = read_labels(cn_path, keys)
    labels.update(read_labels(raw_en / "6930-75918.trans.txt", keys))
    if labels.keys() != keys:
        raise ValueError("Incomplete reference transcripts")
    prepared = []
    for i, (name, length, ids) in enumerate(RECIPES):
        chinese = ids[0].startswith("BAC009")
        blocks, spans = [], []
        offset = 0
        for key in ids:
            block = read_pcm(raw_cn, key) if chinese else read_flac(raw_en / f"{key}.flac")
            end = offset + len(block) // 2
            spans.append({"text": labels[key], "start": offset / RATE, "end": end / RATE,
                          "utterance_id": key, "pcm_sha256": hashlib.sha256(block).hexdigest()})
            blocks.append(block)
            offset = end
        if not 8 * RATE <= offset <= 16 * RATE:
            raise ValueError(f"Unexpected probe duration for {name}")
        fields = {
            "preset_id": "cn" if chinese else "en_v1",
            "category": "real-repetition" if name.endswith("-repeat") else "real-forced-cut",
            "source_kind": "recording-with-added-noise", "split": "tune", "word_level": False,
            "source": {"dataset": "AISHELL-1" if chinese else "LibriSpeech test-clean",
                       "span_source": "Full labelled utterances, including silence",
                       "noise_seed": SEED + i, "noise_sigma_pcm16": NOISE_RMS},
            "overrides": {"vad_filter": False, "chunk_length": length},
        }
        prepared.append((name, mix(blocks, SEED + i), spans, fields))
    output_dir.mkdir(parents=True)
    samples = [store(output_dir, name, RATE, pcm, spans, **fields)
               for name, pcm, spans, fields in prepared]
    manifest = output_dir / "quality_corpus.json"
    manifest.write_text(json.dumps({"schema_version": 1, "sample_rate": RATE, "samples": samples},
                                   indent=2, ensure_ascii=False) + "\n", encoding="utf8", newline="\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("raw-cn", "raw-en", "output-dir"):
        parser.add_argument("--" + option, required=True, type=Path)
    args = parser.parse_args()
    target = prepare(args.raw_cn, args.raw_en, args.output_dir)
    print(target, hashlib.sha256(target.read_bytes()).hexdigest())
