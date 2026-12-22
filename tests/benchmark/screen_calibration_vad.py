"""Screen CPU Silero settings by exact ASR inputs on calibration tuning audio."""

from __future__ import annotations

import argparse
from pathlib import Path

from tests.benchmark.run_calibration import load_corpora, perf, select
from whisper_subtitle.domain.presets import derive_preset
from whisper_subtitle.infrastructure.audio_chunks import SAMPLE_RATE, decode_media, speech_windows


SAMPLES = (
    "cn-cloud", "dialogue-music", "dialogue-code-switch", "music", "silence",
    "cn-appeal", "fast-technical", "reader-75918", "cn-internship", "code-switch",
)


def profiles():
    """Default plus single-factor contrasts and three coupled VAD settings."""
    result = {"default": {}}
    for key, values in (
        ("vad_threshold", (.1, .2, .3, .5)),
        ("vad_neg_threshold", (.02, .04)),
        ("min_silence_duration_ms", (300, 500, 800, 1200)),
        ("min_speech_duration_ms", (100, 200, 250)),
        ("speech_pad_ms", (200, 300, 400, 800)),
    ):
        for value in values:
            result[f"{key}-{value}"] = {key: value}
    result.update({
        "moderate": dict(vad_threshold=.1, vad_neg_threshold=.04, min_silence_duration_ms=1200,
                         min_speech_duration_ms=100, speech_pad_ms=600),
        "compact": dict(vad_threshold=.2, vad_neg_threshold=.08, min_silence_duration_ms=800,
                        min_speech_duration_ms=100, speech_pad_ms=400),
        "strict": dict(vad_threshold=.3, vad_neg_threshold=.15, min_silence_duration_ms=500,
                       min_speech_duration_ms=200, speech_pad_ms=300),
    })
    return result


def uncovered_samples(spans, windows):
    """Count unselected samples in the union of labeled spans, not missing words."""
    if not spans:
        return None
    right = missing = 0
    for span in sorted(spans, key=lambda x: x["start"]):
        left = max(right, round(span["start"] * SAMPLE_RATE))
        right = max(right, round(span["end"] * SAMPLE_RATE))
        for start, end in windows:
            if start >= right:
                break
            missing += max(0, start - left)
            left = max(left, end)
        missing += max(0, right - left)
    return missing


def screen(samples):
    rows = select(samples, list(SAMPLES), "tune")
    overrides = profiles()
    result = {}
    signatures = {name: [] for name in overrides}
    for key, (sample, media) in rows.items():
        if sample.get("overrides"):
            raise ValueError(f"Expected canonical preset for {key}")
        pcm = decode_media(str(media))
        groups = {}
        for name, values in overrides.items():
            params = derive_preset(sample["preset_id"], values).transcription_options()
            if params["chunk_length"] != 30 or not params["vad_filter"]:
                raise ValueError("Requires 30-second windows and enabled VAD")
            windows = tuple(speech_windows(
                pcm, chunk_length=30, vad_filter=True, vad_parameters=params["vad_parameters"],
                overlap_ms=240,  # Production SRT path.
            ))
            groups.setdefault(windows, []).append(name)
            signatures[name].append(windows)
        result[key] = {
            "sha256": sample["sha256"], "preset": sample["preset_id"], "samples": len(pcm),
            "groups": [{"profiles": names, "windows": windows,
                        "uncovered_reference_samples": uncovered_samples(sample.get("reference_spans"), windows),
                        "asr_samples": sum(end - start for start, end in windows)}
                       for windows, names in groups.items()],
        }
        print(key, len(groups), "groups", flush=True)
    common = {}
    for name, signature in signatures.items():
        common.setdefault(tuple(signature), []).append(name)
    return {
        "sample_rate": SAMPLE_RATE, "split": "tune", "chunk_length": 30, "overlap_ms": 240,
        "preset_vad": {k: derive_preset(k, {}).transcription_options()["vad_parameters"]
                       for k in sorted({sample["preset_id"] for sample, _ in rows.values()})},
        "profiles": overrides, "groups": list(common.values()), "results": result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", action="append", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = screen(load_corpora(args.corpus))
    perf.write_json(args.output, report)


if __name__ == "__main__":
    main()
