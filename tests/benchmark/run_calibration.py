"""Score production Qwen recognition and subtitle output on a frozen local corpus.

All records, outputs, references and window traces are private evaluation data.
No reference text, reference entities or expected timing is passed to the ASR.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re

from tests.benchmark import quality_metrics as metrics
from tests.benchmark import run_qwen_performance as perf
from whisper_subtitle.infrastructure.audio_chunks import SAMPLE_RATE
from whisper_subtitle.infrastructure.torch_hardware import load_torch


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def load_corpora(paths):
    samples = {}
    hashes = set()
    for path in paths:
        for sample in read(path)["samples"]:
            key = sample["id"]
            media = (path.parent / sample["path"]).resolve()
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", key) or key in samples:
                raise ValueError(f"Invalid or duplicate ID: {key}")
            if not media.is_relative_to(path.parent.resolve()) or not media.is_file():
                raise ValueError(f"Invalid media path: {key}")
            if sample["split"] not in ("tune", "holdout"):
                raise ValueError(f"Missing split: {key}")
            if perf.digest(media) != sample["sha256"] or sample["sha256"] in hashes:
                raise ValueError(f"Changed or duplicated audio: {key}")
            hashes.add(sample["sha256"])
            samples[key] = sample, media
    if not samples:
        raise ValueError("Empty calibration corpus")
    return samples


def select(samples, ids, split):
    if ids and (set(ids) - samples.keys() or len(ids) != len(set(ids))):
        raise ValueError("Unknown or repeated sample")
    selected = {k: row for k, row in samples.items() if (not ids or k in ids)
                and (split == "all" or row[0]["split"] == split)}
    if not selected or (ids and len(ids) != len(selected)):
        raise ValueError("Empty selection or wrong split")
    return selected


def options(sample, profile):
    overrides = {**sample.get("overrides", {}), **profile.get("overrides", {})}
    if profile.get("glossary") and sample.get("glossary"):
        overrides["hotwords"] = "\n".join(sample["glossary"])
    return overrides


def score(sample, text):
    ref = sample["reference_text"]
    return {
        **metrics.mixed_text_metrics(ref, text),
        **metrics.entity_metrics(ref, text, sample.get("entities", []), sample.get("distractors", [])),
        "unexpected": metrics.text_metrics(ref, text)["unexpected_text_units"],
    }


def evaluate(sample, windows, text, subtitle):
    cues = metrics.srt_cues(subtitle)
    spans = sample.get("reference_spans", [])
    words = bool(sample.get("word_level"))
    out = {
        "txt": score(sample, text),
        "srt": score(sample, " ".join(c["text"] for c in cues)),
    }
    for key in ("raw", "resolved"):
        out[key] = score(sample, " ".join(s.text for w in windows if (s := getattr(w, key))))
    if words:
        cues = [
            {"text": word.word, "start": word.start, "end": word.end}
            for w in windows if w.resolved for word in (w.resolved.words or ())
        ]
    for kind, selected in [("boundary", windows),
                           ("hard", [w for w in windows if w.kind in {"hard", "retry_hard"}])]:
        cuts = [w.cut_sample / SAMPLE_RATE for w in selected if w.cut_sample is not None]
        out[kind] = metrics.actual_boundary_metrics(spans, cues, cuts, word_level=words)
    return out


def run_sample(engine, sample, media, profile, directory, cuda):
    from whisper_subtitle.infrastructure.qwen_trace import capture_windows

    overrides = options(sample, profile)
    preset = perf.derive_preset(sample["preset_id"], overrides, model_id=engine.model_name)
    with capture_windows() as windows:
        measurement = perf.run_file(engine, media, preset, directory, True, cuda, 0)
    if abs(sample["duration_seconds"] - measurement["timing"]["media_seconds"]) > .005:
        raise ValueError("Unexpected media duration")
    if not windows and sample["reference_text"]:
        raise RuntimeError(f"No selected windows for speech: {sample['id']}")
    if any(measurement["timeline"][k] for k in
           ("overlap_count", "out_of_bounds_count", "invalid_duration_count")):
        raise RuntimeError("Invalid subtitle timeline")
    perf.write_json(directory / "windows.json", [asdict(w) for w in windows])
    measurement["trace_sha256"] = perf.digest(directory / "windows.json")
    text = (directory / "result.txt").read_text(encoding="utf8")
    subtitle = (directory / "result.srt").read_text(encoding="utf8")
    return {
        "sample_id": sample["id"], "split": sample["split"], "category": sample["category"],
        "source_kind": sample["source_kind"], "reference_sha256": fingerprint(sample),
        "input_sha256": sample["sha256"], "preset": preset.id,
        "parameters": {**preset.transcription_options(), "word_timestamps": True},
        **measurement, **evaluate(sample, windows, text, subtitle),
    }


def check_paired(before, after, *, same_parameters=True):
    for item in (before, after):
        if item["status"] != "completed" or not item["results"]:
            raise ValueError("Incomplete run")
    if any(before[k] != after[k] for k in ("model_id", "hardware", "checkpoint", "environment", "scorer")):
        raise ValueError("Model, device, environment or metric changed")
    keys = ["sample_id", "input_sha256", "reference_sha256", "preset", "split"]
    if same_parameters:
        keys.append("parameters")
    for a, b in zip(before["results"], after["results"], strict=True):
        if any(a[k] != b[k] for k in keys):
            raise ValueError("Unpaired samples")


def session(args, model, callback):
    location = perf.configure_runtime(model_dir=args.model_dir)
    hardware = perf.hardware_detector(model).resolve({
        "device": "cuda", "device_index": 0, "compute_type": "auto",
    })
    if hardware.device != "cuda" or hardware.device_index != 0:
        raise RuntimeError("Calibration requires GPU 0")
    cuda = load_torch().cuda
    meta = {
        "schema_version": 1, "model_id": model, "source": perf.provenance(),
        "checkpoint": perf.checkpoint_fingerprint(args.model_dir, model),
        "environment": perf.environment(), "hardware": asdict(hardware),
        "scorer": perf.digest(Path(metrics.__file__)),
    }
    engine = perf.load_engine(hardware, location, model)
    try:
        callback(engine, cuda, meta)
    finally:
        engine.close()


def run_suite(args, model, samples, profile):
    directory = args.output_dir / model
    directory.mkdir()
    report = {"status": "running", "profile": profile, "results": []}
    target = directory / "report.json"

    def collect(engine, cuda, meta):
        report.update(meta)
        # Reserve a distinct fixture for lazy VAD and aligner setup.
        warm = perf.ROOT / "tests/fixtures/chinese_short.wav"
        perf.run_file(engine, warm, perf.derive_preset("cn", {}), directory / "warmup", True, cuda, 0)
        for key, (sample, media) in samples.items():
            row = run_sample(engine, sample, media, profile, directory / key, cuda)
            report["results"].append(row)
            perf.write_json(target, report)
            print(f"{model} {key} {sample['split']} {row['seconds']:.3f}s "
                  f"cuts={row['boundary']['boundary_cut_count']}", flush=True)

    try:
        session(args, model, collect)
        report["status"] = "completed"
    except BaseException:
        report["status"] = "failed"
        raise
    finally:
        perf.write_json(target, report)


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--corpus", nargs="+", required=True, type=Path)
    cli.add_argument("--output-dir", type=Path, required=True)
    cli.add_argument("--model-dir", type=Path, default=perf.ROOT / "models/huggingface")
    cli.add_argument("--models", nargs="+", choices=perf.SUPPORTED_MODEL_IDS,
                     default=list(perf.SUPPORTED_MODEL_IDS))
    cli.add_argument("--ids", nargs="+")
    return cli


def main():
    cli = parser()
    cli.add_argument("--split", choices=("tune", "holdout", "all"), default="all")
    cli.add_argument("--glossary", action="store_true")
    cli.add_argument("--overrides", type=json.loads, default={})
    args = cli.parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", WHISPER_SUBTITLE_CACHE_DIR="off")
    samples = select(load_corpora(args.corpus), args.ids, args.split)
    args.output_dir.mkdir(parents=True, exist_ok=False)
    for model in args.models:
        run_suite(args, model, samples, {"glossary": args.glossary, "overrides": args.overrides})


if __name__ == "__main__":
    main()
