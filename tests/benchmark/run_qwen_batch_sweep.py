"""Compare production Qwen window batching on fixed local media and a resident model.

python -m tests.benchmark.run_qwen_batch_sweep --media recording.wav --runs 2 \
    --batch-sizes 1 2 4 8 auto --output-dir tests/benchmark/runs/new-sweep

Each file gets one serial warmup, excluded from all speed calculations. Measured
rounds alternate direction. Torch peak reserved memory includes the resident
allocator cache from preceding runs. Local TXT/MD/SRT files contain transcripts,
whereas report.json records hashes, counters and timing only.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import os
from pathlib import Path
import statistics
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.benchmark import run_qwen_performance as perf
from tests.benchmark.quality_metrics import mixed_text_metrics
from whisper_subtitle.domain.models import DEFAULT_MODEL_ID
from whisper_subtitle.infrastructure.torch_hardware import load_torch


SIZES = (1, 2, 4, 8, "auto")


def summarize(runs: list[dict], sizes) -> list[dict]:
    """Speed references measured serial passes. Correctness references the serial warmup."""
    serial = [run["seconds"] for run in runs if run["batch_size"] == 1]
    rows = []
    for size in sizes:
        group = [run for run in runs if run["batch_size"] == size]
        if not group:
            continue
        summary = perf.summarize(group[0], group)
        median = summary["median"]
        median["generation_calls"] = statistics.median(run["generation_calls"] for run in group)
        median["audio_seconds_per_wall_second"] = 1 / median["rtf"]
        timings = [run["timing"]["engine"] for run in group]
        actual_sizes = Counter()
        for engine in timings:
            actual_sizes.update(engine["batch_sizes"])
        rows.append({
            "batch_size": size, "runs": len(group), **summary,
            "speedup_vs_serial": statistics.median(serial) / median["seconds"] if serial else None,
            "text_matches_serial": all(run["text_matches_serial"] for run in group),
            "normalized_text_matches_serial": all(run["normalized_text_matches_serial"] for run in group),
            "timeline_matches_serial": all(run["timeline_matches_serial"] for run in group),
            "outputs_match_serial": all(run["outputs_match_serial"] for run in group),
            "peak_allocated_mib": max(run["torch_peak_allocated_mib"] for run in group),
            "peak_reserved_mib": max(run["torch_peak_reserved_mib"] for run in group),
            "actual_batch_sizes": dict(actual_sizes),
            **{key: sum(engine[key] for engine in timings)
               for key in ("batch_calls", "batch_fallbacks", "batch_prompt_retries")},
            **{key: sum(run["timeline"][key] for run in group)
               for key in ("overlap_count", "invalid_duration_count", "out_of_bounds_count")},
        })
    return rows


def sweep_file(args, media, case, engine, preset, cuda, save):
    directory = args.output_dir / case["directory"]
    index = args.device_index

    def run(size, name):
        engine._batch_size_override = None if size == "auto" else size
        row = perf.run_file(engine, media, preset, directory / name, True, cuda, index)
        row.update(batch_size=size, directory=name, generation_calls=row["timing"]["engine"]["generation_calls"])
        print(f"{directory.name} {name}: {row['seconds']:.3f}s, RTF {row['rtf']:.4f}, "
              f"generate {row['generation_calls']}, peak {row['torch_peak_allocated_mib']:.0f} MiB, "
              f"overlaps {row['timeline']['overlap_count']}", flush=True)
        return row

    warmup = case["warmup"] = run(1, "warmup-serial")
    # Different punctuation can alter raw file hashes. Keep those hashes and
    # separately compare normalized tokens, without exporting transcript text.
    baseline = (directory / warmup["directory"] / "result.txt").read_text(encoding="utf-8")
    case["media_seconds"] = warmup["timing"]["media_seconds"]
    save()
    for n in range(1, args.runs + 1):
        order = args.batch_sizes if n % 2 else reversed(args.batch_sizes)
        for size in order:
            row = run(size, f"batch-{size}-run-{n}")
            if row["timing"]["media_seconds"] != case["media_seconds"]:
                raise RuntimeError("Decoded audio duration changed during sweep")
            transcript = (directory / row["directory"] / "result.txt").read_text(encoding="utf-8")
            edits = mixed_text_metrics(baseline, transcript)["mixed_edit_count"]
            row.update(
                run_number=n,
                normalized_text_matches_serial=edits == 0 if edits is not None else not transcript.strip(),
                normalized_edit_count_vs_serial=edits,
                text_matches_serial=row["output_sha256"][".txt"] == warmup["output_sha256"][".txt"],
                timeline_matches_serial=row["timeline"]["boundaries_sha256"] == warmup["timeline"]["boundaries_sha256"],
                outputs_match_serial=row["output_sha256"] == warmup["output_sha256"],
            )
            case["runs"].append(row)
            case["summary"] = summarize(case["runs"], args.batch_sizes)
            save()
    if perf.digest(media) != case["input_sha256"]:
        raise RuntimeError("Input media changed during sweep")


def run_suite(args):
    inputs = [(media, perf.digest(media)) for media in args.media]
    if len({digest for _, digest in inputs}) != len(inputs):
        raise ValueError("Duplicate input media hashes")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    model = args.model_id
    preset = perf.derive_preset(args.preset, {}, model_id=model)
    report = {
        "schema_version": 1, "started_utc": datetime.now(timezone.utc).isoformat(),
        "status": "running", "model_id": model, "batch_sizes": args.batch_sizes,
        "runs_per_batch": args.runs, "preset_id": preset.id,
        "parameters": {**preset.transcription_options(), "word_timestamps": True},
        "subtitle_options": asdict(perf.SubtitleOptions()),
        "source": {**perf.provenance(), "sweep_sha256": perf.digest(Path(__file__))},
        "results": [],
    }

    def save():
        perf.write_json(args.output_dir / "report.json", report)

    save()
    try:
        report["environment"] = perf.environment()
        report["checkpoint"] = perf.checkpoint_fingerprint(args.model_dir, model)
        location = perf.configure_runtime(model_dir=args.model_dir)
        hardware = perf.hardware_detector(model).resolve({
            "device": "cuda", "device_index": args.device_index, "compute_type": args.compute_type,
        })
        if hardware.device != "cuda" or hardware.device_index != args.device_index:
            raise RuntimeError("Requested CUDA device is unavailable")
        report["hardware"] = asdict(hardware)
        cuda = load_torch().cuda
        with perf.measure(cuda, args.device_index) as load:
            engine = perf.load_engine(hardware, location, model)
        try:
            if not hasattr(engine, "_batch_size_override"):
                raise RuntimeError("Engine does not support the production batch override")
            report["model_load"] = load
            for number, (media, fingerprint) in enumerate(inputs, 1):
                case = {"input_sha256": fingerprint, "input_bytes": media.stat().st_size,
                        "directory": f"media-{number:02d}", "runs": [], "summary": []}
                report["results"].append(case)
                save()
                sweep_file(args, media, case, engine, preset, cuda, save)
        finally:
            engine.close()
    except BaseException as exc:
        report.update(status="failed", error_type=type(exc).__name__)
        save()
        raise
    report["status"] = "completed"
    save()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-id", choices=perf.SUPPORTED_MODEL_IDS, default=DEFAULT_MODEL_ID)
    parser.add_argument("--model-dir", type=Path, default=perf.ROOT / "models/huggingface")
    parser.add_argument("--media", nargs="+", type=Path, required=True)
    parser.add_argument("--preset", default="cn2")
    parser.add_argument("--runs", default=2, type=int, help="Measured passes per batch size and file")
    parser.add_argument("--batch-sizes", nargs="+", default=list(map(str, SIZES)))
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory, never overwritten")
    parser.add_argument("--device-index", type=int, default=0)
    parser.add_argument("--compute-type", choices=perf.EXECUTION_COMPUTE_TYPES, default="auto")
    args = parser.parse_args(argv)
    labels = [label for value in args.batch_sizes for label in value.split(",")]
    if len(set(labels)) != len(labels) or not set(labels) <= set(map(str, SIZES)):
        parser.error("Supply distinct batch sizes from 1, 2, 4, 8, auto")
    args.batch_sizes = [label if label == "auto" else int(label) for label in labels]
    if args.runs < 1 or args.device_index < 0:
        parser.error("Expected positive run count and non-negative device index")
    if any(not media.is_file() for media in args.media):
        parser.error("Each media path must be an existing file")
    args.preset = perf.canonical_preset_id(args.preset)
    args.output_dir.mkdir(parents=True, exist_ok=False)
    run_suite(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
