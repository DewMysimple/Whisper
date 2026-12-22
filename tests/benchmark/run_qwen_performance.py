"""Measure the production ASR path in a fresh process per model and media file.

--model-dir models/huggingface --media short.wav long.mp4 --device cuda --output-dir build/before
--compare build/before/report.json build/after/report.json --output-dir build/delta

The first file includes lazy alignment and VAD initialization. File RTF excludes
ASR model loading. Stage timings are host wall time (retries can overlap).
CUDA synchronization occurs only at measurement boundaries. OS caches persist.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import itertools
import json
import multiprocessing
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess
import sys
import threading
import time

import psutil

ROOT = Path(__file__).resolve().parents[2]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from tests.benchmark.quality_metrics import srt_cues
from tests.benchmark.run_quality_benchmark import checkpoint_fingerprint, digest
from whisper_subtitle.application.transcribe import TranscriptionService
from whisper_subtitle.bootstrap import configure_runtime
from whisper_subtitle.domain.contracts import TranscriptionRequest
from whisper_subtitle.domain.execution import EXECUTION_COMPUTE_TYPES, EXECUTION_DEVICES
from whisper_subtitle.domain.models import SUPPORTED_MODEL_IDS
from whisper_subtitle.domain.presets import canonical_preset_id, derive_preset
from whisper_subtitle.domain.subtitles import SubtitleOptions
from whisper_subtitle.infrastructure.engines import hardware_detector, load_engine
from whisper_subtitle.infrastructure.output_store import OutputPlan


def write_json(path: Path, value: dict):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf8")
    # Windows readers can briefly block replacement while monitoring a run.
    # Keep the previous complete JSON visible until the rename succeeds.
    for attempt in range(6):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == 5 or os.name != "nt":
                raise
            time.sleep(.05 * (2 ** attempt))


def environment() -> dict:
    packages = ("torch", "transformers", "av", "numpy", "silero-vad", "onnxruntime", "opencc", "pypinyin")
    return {
        "python": platform.python_version(), "platform": platform.platform(),
        "cpu": platform.processor(), "logical_cores": psutil.cpu_count(),
        "ram_bytes": psutil.virtual_memory().total,
        "packages": {package: version(package) for package in packages},
    }


def provenance() -> dict:
    files = sorted((ROOT / "src/whisper_subtitle").rglob("*.py"))
    tree = hashlib.sha256()
    for file in files:
        tree.update(file.relative_to(ROOT).as_posix().encode() + b"\0" + digest(file).encode())
    try:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = None
    return {"revision": revision, "runtime_sha256": tree.hexdigest(), "benchmark_sha256": digest(Path(__file__))}


def timeline(text: str, duration: float) -> dict:
    """Audit written millisecond boundaries without placing transcript text in reports."""
    blocks = re.split(r"\n\s*\n", text.strip()) if text.strip() else []
    cues = srt_cues(text)
    if len(cues) != len(blocks) or any(
        block.splitlines()[0] != str(i) for i, block in enumerate(blocks, 1)
    ):
        raise ValueError("Malformed SRT output")
    spans = [(round(c["start"] * 1000), round(c["end"] * 1000)) for c in cues]
    return {
        "cue_count": len(spans),
        "first_start_ms": spans[0][0] if spans else None,
        "last_end_ms": spans[-1][1] if spans else None,
        "invalid_duration_count": sum(b <= a for a, b in spans),
        "overlap_count": sum(a[1] > b[0] for a, b in itertools.pairwise(spans)),
        "out_of_bounds_count": sum(b > round(duration * 1000) for _, b in spans),
        "short_count": sum(b - a < SubtitleOptions().min_cue_duration_ms for a, b in spans),
        "boundaries_sha256": hashlib.sha256(json.dumps(spans).encode()).hexdigest(),
    }


@contextmanager
def measure(cuda, index):
    """Sample process RSS. Torch allocator peaks are per device, not global VRAM usage."""
    process = psutil.Process()
    stop = threading.Event()
    mib = 1024**2
    if cuda is not None:
        cuda.synchronize(index)
        cuda.reset_peak_memory_stats(index)
    values = {"rss_start_mib": process.memory_info().rss / mib}
    peak = values["rss_start_mib"]

    def sample():
        nonlocal peak
        while not stop.wait(0.05):
            peak = max(peak, process.memory_info().rss / mib)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    started = time.perf_counter()
    try:
        yield values
        if cuda is not None:
            cuda.synchronize(index)
        values["seconds"] = time.perf_counter() - started
    finally:
        stop.set()
        sampler.join()
    values.update(
        rss_end_mib=process.memory_info().rss / mib,
        torch_peak_allocated_mib=None if cuda is None else cuda.max_memory_allocated(index) / mib,
        torch_peak_reserved_mib=None if cuda is None else cuda.max_memory_reserved(index) / mib,
    )
    values["peak_rss_mib"] = max(peak, values["rss_end_mib"])


def run_file(engine, media, preset, directory, srt, cuda, index):
    timing = {}
    plan = OutputPlan(directory / "result.txt", primary_md=directory / "result.md",
                      primary_srt=directory / "result.srt" if srt else None)
    with measure(cuda, index) as run:
        TranscriptionService(timing=timing.update).transcribe_file(
            TranscriptionRequest(media, preset.id, recognition_profile=preset.recognition_profile),
            engine, preset=preset,
            output_plan=plan, model_id=engine.model_name,
        )
    duration = timing["media_seconds"]
    if not duration or not timing["engine"]:
        raise ValueError("Missing engine timing or decoded audio duration")
    stages = timing["engine"]["stage_seconds"]
    run.update(
        timing=timing, rtf=run["seconds"] / duration,
        first_segment_seconds=timing["first_nonempty_segment_seconds"],
        asr_host_seconds=sum(stages.get(stage, 0.0) for stage in (
            "prepare_inputs", "first_generate_host", "later_generate_host", "decode_generated"
        )),
        alignment_seconds=stages.get("alignment"),
        output_sha256={p.suffix: digest(p) for p in plan.content_paths},
        text_characters=len(plan.primary_txt.read_text(encoding="utf8").strip()),
        timeline=timeline(plan.primary_srt.read_text(encoding="utf8"), duration) if srt else None,
    )
    return run


METRICS = ("seconds", "rtf", "first_segment_seconds", "asr_host_seconds", "alignment_seconds",
           "peak_rss_mib", "torch_peak_allocated_mib", "torch_peak_reserved_mib")


def summarize(first, warm):
    def median(key):
        values = [r[key] for r in warm]
        return statistics.median(values) if None not in values else None

    return {
        "median": {key: median(key) for key in METRICS},
        "range_seconds": [min(r["seconds"] for r in warm), max(r["seconds"] for r in warm)],
        "outputs_consistent": all(r["output_sha256"] == first["output_sha256"] for r in warm),
        "timeline_consistent": all(r["timeline"] == first["timeline"] for r in warm),
    }


def run_case(args, media: Path, model: str, directory: Path):
    """One spawned process owns one engine instance and one media file."""
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    execution = {"device": args.device, "device_index": args.device_index, "compute_type": args.compute_type}
    if args.cpu_threads is not None:
        execution["cpu_threads"] = args.cpu_threads
    preset = derive_preset(args.preset, args.overrides, model_id=model)
    started = time.perf_counter()
    location = configure_runtime(model_dir=args.model_dir)
    hardware = hardware_detector(model).resolve(execution)
    cuda = None
    if hardware.device == "cuda":
        from torch import cuda
    setup_seconds = time.perf_counter() - started
    with measure(cuda, hardware.device_index) as load:
        engine = load_engine(hardware, location, model)
    try:
        result = {
            "model_id": model, "pid": os.getpid(),
            "hardware": asdict(hardware), "requested_execution": execution,
            "preset_id": preset.id, "parameters": {**preset.transcription_options(), "word_timestamps": args.srt},
            "subtitle_options": asdict(SubtitleOptions()) if args.srt else None,
            "runtime_setup_seconds": setup_seconds, "model_load": load, "warm": [],
        }
        for n in range(args.warm_runs + 1):
            name = "first" if not n else f"warm-{n}"
            run = run_file(engine, media, preset, directory / name, args.srt, cuda, hardware.device_index)
            if n == 0:
                result["first"] = run
                result["media_seconds"] = run["timing"]["media_seconds"]
                result["setup_load_first_seconds"] = setup_seconds + load["seconds"] + run["seconds"]
            else:
                result["warm"].append(run)
            print(f"{directory.name} {name} {run['seconds']:.3f}s, RTF {run['rtf']:.4f}", flush=True)
            write_json(directory / "case.json", result)
        result["summary"] = summarize(result["first"], result["warm"])
        write_json(directory / "case.json", result)
    finally:
        engine.close()


def run_suite(args):
    inputs = [(p, digest(p)) for p in args.media]
    if len({fingerprint for _, fingerprint in inputs}) != len(inputs):
        raise ValueError("Duplicate input media hashes")
    report = {
        "schema_version": 1, "started_utc": datetime.now(timezone.utc).isoformat(),
        "status": "running", "source": provenance(), "environment": environment(),
        "checkpoints": {model: checkpoint_fingerprint(args.model_dir, model) for model in args.model},
        "results": [],
    }
    path = args.output_dir / "report.json"
    write_json(path, report)
    for model in args.model:
        for number, (media, fingerprint) in enumerate(inputs, 1):
            directory = args.output_dir / f"{model}-{number:02d}"
            directory.mkdir()
            before = media.stat()
            process = multiprocessing.get_context("spawn").Process(
                target=run_case, args=(args, media, model, directory),
            )
            process.start()
            process.join()
            after = media.stat()
            if process.exitcode != 0 or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                report.update(status="failed", failed_case=directory.name, exitcode=process.exitcode)
                write_json(path, report)
                raise RuntimeError(f"{directory.name} failed or input changed")
            case = json.loads((directory / "case.json").read_text(encoding="utf8"))
            case.update(input_sha256=fingerprint, input_bytes=before.st_size, directory=directory.name)
            report["results"].append(case)
            write_json(path, report)
    report["status"] = "completed"
    write_json(path, report)
    return report


def compare_reports(before, after):
    """Join by model and media bytes, never by run order or filename."""
    def index(report):
        if report.get("schema_version") != 1 or report.get("status") != "completed":
            raise ValueError("Expected a completed performance report")
        rows = {(r["model_id"], r["input_sha256"]): r for r in report["results"]}
        if not rows or len(rows) != len(report["results"]):
            raise ValueError("Empty or duplicate performance cases")
        return rows

    def delta(a, b):
        if a is None or b is None:
            return None
        return b - a

    old, new = index(before), index(after)
    if old.keys() != new.keys():
        raise ValueError("Cannot compare different models or input media hashes")
    results = []
    for (model, fingerprint), a in old.items():
        b = new[model, fingerprint]
        changed = [k for k in ("preset_id", "parameters", "subtitle_options", "hardware", "media_seconds")
                   if a[k] != b[k]]
        if before["checkpoints"][model] != after["checkpoints"][model]:
            changed.append("checkpoint")
        if before["environment"] != after["environment"]:
            changed.append("environment")
        if len(a["warm"]) != len(b["warm"]):
            changed.append("warm_runs")
        old_summary, new_summary = a["summary"], b["summary"]
        old_median, new_median = old_summary["median"], new_summary["median"]
        results.append({
            "model_id": model, "input_sha256": fingerprint,
            "comparable": not changed, "changed_conditions": changed,
            "outputs_match": old_summary["outputs_consistent"] and new_summary["outputs_consistent"]
                             and a["first"]["output_sha256"] == b["first"]["output_sha256"],
            "timeline_matches": old_summary["timeline_consistent"] and new_summary["timeline_consistent"]
                                and a["first"]["timeline"] == b["first"]["timeline"],
            "model_load_seconds_delta": delta(a["model_load"]["seconds"], b["model_load"]["seconds"]),
            "first_delta": {key: delta(a["first"][key], b["first"][key]) for key in METRICS},
            "warm_median_delta": {key: delta(old_median[key], new_median[key]) for key in METRICS},
            "warm_speedup": old_median["seconds"] / new_median["seconds"]
                            if not changed and new_median["seconds"] > 0 else None,
        })
    return {"schema_version": 1, "baseline": before["source"], "candidate": after["source"], "results": results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--compare", nargs=2, type=Path, metavar=("BASELINE", "CANDIDATE"))
    mode.add_argument("--media", nargs="+", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory, never overwritten")
    parser.add_argument("--model-dir", type=Path, default=ROOT / "models/huggingface")
    parser.add_argument("--model", nargs="+", choices=SUPPORTED_MODEL_IDS, default=SUPPORTED_MODEL_IDS)
    parser.add_argument("--device", choices=EXECUTION_DEVICES, default="auto")
    parser.add_argument("--device-index", type=int, default=0)
    parser.add_argument("--compute-type", choices=EXECUTION_COMPUTE_TYPES, default="auto")
    parser.add_argument("--cpu-threads", type=int)
    parser.add_argument("--preset", default="cn2")
    parser.add_argument("--overrides", type=json.loads, default={}, help="JSON parameter object")
    parser.add_argument("--no-srt", action="store_false", dest="srt")
    parser.add_argument("--warm-runs", type=int, default=3)
    args = parser.parse_args(argv)
    if args.compare:
        comparison = compare_reports(*(json.loads(p.read_text(encoding="utf8")) for p in args.compare))
        args.output_dir.mkdir(parents=True, exist_ok=False)
        write_json(args.output_dir / "comparison.json", comparison)
        return 0
    if args.warm_runs < 1 or len(args.model) != len(set(args.model)):
        parser.error("Supply at least one warm run and distinct models")
    if not isinstance(args.overrides, dict) or "word_timestamps" in args.overrides:
        parser.error("Supply a JSON object. Use --no-srt to disable word timestamps.")
    args.preset = canonical_preset_id(args.preset)
    for model in args.model:
        derive_preset(args.preset, args.overrides, model_id=model)
    if any(not p.is_file() for p in args.media):
        parser.error("Each media path must be an existing file")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    run_suite(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
