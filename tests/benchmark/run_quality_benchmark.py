"""Explicit offline corpus evaluation via the production Worker, beside existing goldens.

Run as python -m tests.benchmark.run_quality_benchmark --help. Never writes inputs.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import math
import os
from pathlib import Path
import platform
import queue
import re
import subprocess
import sys
import threading
import time
import wave

import psutil
import pynvml

from tests.benchmark.quality_metrics import (
    actual_boundary_metrics, boundary_metrics, compare_reports, mixed_text_metrics, srt_cues, subtitle_metrics,
    term_metrics, text_metrics, timing_metrics,
)
from tests.benchmark.run_benchmark import process_tree_rss, gpu_process_memory
from tests.benchmark.run_worker_gpu_validation import command
from tests.benchmark.run_shutdown_validation import wait_for_exit
from whisper_subtitle.domain.models import ASSETS_BY_ID, SUPPORTED_MODEL_IDS
from whisper_subtitle.domain.presets import derive_preset
from whisper_subtitle.domain.subtitles import SubtitleOptions
from whisper_subtitle.paths import AppPaths
from whisper_subtitle.protocol import parse_protocol_line
from whisper_subtitle.infrastructure.media_probe import probe_container

ROOT = Path(__file__).resolve().parents[2]
MEASUREMENT_VERSION = 3


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024*1024), b""):
            sha.update(block)
    return sha.hexdigest()


def load_samples(path: Path) -> list[dict]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("schema_version") != 1 or not isinstance(value.get("samples"), list):
        raise ValueError("Invalid corpus manifest")
    seen = set()
    for sample in value["samples"]:
        name = sample["id"]
        if not re.fullmatch(r"[a-z0-9-]+", name) or name in seen:
            raise ValueError("Sample IDs must be unique safe slugs")
        seen.add(name)
        if sample.get("reference_text") is not None and not isinstance(sample["reference_text"], str):
            raise ValueError("reference_text must be text or null")
        seconds = sample.get("generate_silence_seconds")
        if seconds is not None and (type(seconds) is not int or not 1 <= seconds <= 10800):
            raise ValueError("Generated silence must be 1..10800 seconds")
        if sample.get("path"):
            sample["resolved_path"] = (path.parent / sample["path"]).resolve()
        if "reference_terms" in sample and not (
            isinstance(sample["reference_terms"], list)
            and all(isinstance(term, str) and term.strip() for term in sample["reference_terms"])
        ):
            raise ValueError("Expected a list of reference terms")
        for key in ("reference_spans", "boundary_spans"):
            for span in sample.get(key, []):
                if not (isinstance(span.get("text"), str) and span["text"].strip()
                        and 0 <= span["start"] < span["end"] < float("inf")):
                    raise ValueError("Expected a timed text reference")
    if not seen:
        raise ValueError("Empty corpus")
    return value["samples"]


def checkpoint_fingerprint(model_dir: Path, model: str) -> dict:
    location = AppPaths.discover(explicit_model_dir=model_dir).model_location
    assets = [model]
    if ASSETS_BY_ID[model].companion_id:
        assets.append(ASSETS_BY_ID[model].companion_id)
    return {asset: {file.name: digest(file) for file in sorted(location.require_model(asset).iterdir())
                    if file.is_file() and file.suffix in {".json", ".bin", ".safetensors", ".jinja"}}
            for asset in assets}


@contextmanager
def worker_session(args, output):
    output.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", WHISPER_SUBTITLE_MODEL_DIR=str(args.model_dir.resolve()))
    cmd = [str(args.worker_executable.resolve())] if args.worker_executable else [sys.executable, "-m", "whisper_subtitle", "worker"]
    stderr_file = (output / "worker.log").open("w", encoding="utf-8")
    process = subprocess.Popen(cmd, cwd=output, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=stderr_file, text=True, encoding="utf-8",
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    lines = queue.Queue()
    def read():
        for line in process.stdout:
            lines.put(line)
        lines.put(None)
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    def receive(deadline):
        line = lines.get(timeout=max(.001, deadline-time.monotonic()))
        if line is None:
            raise RuntimeError("Worker closed stdout; see local worker.log")
        parse_protocol_line(line)
        message = json.loads(line)
        if message.get("type") == "error":
            raise RuntimeError(str(message))
        return message
    def send(request, method, params):
        process.stdin.write(command(request, method, params) + "\n")
        process.stdin.flush()
    try:
        if receive(time.monotonic() + args.timeout).get("event") != "worker.ready":
            raise RuntimeError("Worker handshake failed")
        yield process, send, receive
    finally:
        try:
            send("shutdown", "worker.shutdown", {})
        except (OSError, ValueError):
            pass
        timed_out = not wait_for_exit(process, 30)
        if timed_out:
            # Contain only this explicit benchmark child after a bounded graceful exit.
            process.kill()
            if not wait_for_exit(process, 10):
                raise RuntimeError("Worker teardown stuck; stop benchmark and preserve diagnostics")
        reader.join(2)
        stderr_file.close()
        if timed_out or getattr(process, "returncode", None):
            raise RuntimeError("Worker shutdown failed")


def score_outputs(sample, row, text, subtitle, *, cuts=None):
    """Score the two products independently. Never assume SRT equals TXT."""
    cues = srt_cues(subtitle)
    blocks = re.split(r"\n\s*\n", subtitle.strip()) if subtitle.strip() else []
    if len(cues) != len(blocks) or (text.strip() and not cues):
        raise ValueError("Invalid or missing subtitle cues")
    spans = sample.get("reference_spans", [])
    seconds = row["parameters"]["chunk_length"]
    # The worker protocol need not expose internal cut times. A nominal grid
    # can describe the corpus, but cannot establish which utterances were cut.
    boundaries = sample.get("boundary_spans")
    if cuts is None:
        diagnostics = {**boundary_metrics(boundaries, cues),
                       "boundary_source": "annotated" if boundaries is not None else "unmeasured"}
    else:
        diagnostics = actual_boundary_metrics(boundaries if boundaries is not None else spans, cues, cuts)
    reference = sample.get("reference_text")
    subtitle_text = " ".join(cue["text"] for cue in cues)
    return {
        **text_metrics(reference, text), **timing_metrics(spans, cues),
        **mixed_text_metrics(reference, text), **term_metrics(sample.get("reference_terms"), text),
        **subtitle_metrics(subtitle, row["subtitle_options"]), **diagnostics,
        "nominal_grid_reference_count": sum((int(s["start"] // seconds) + 1) * seconds < s["end"]
                                            for s in spans),
        **{"srt_" + key: value for key, value in text_metrics(reference, subtitle_text).items()},
        "srt_mixed_error_rate": mixed_text_metrics(reference, subtitle_text)["mixed_error_rate"],
    }


def run_sample(args, sample: dict, model: str, output: Path, gpu, worker=None) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    media = sample.get("resolved_path")
    if sample.get("generate_silence_seconds"):
        media = output / "silence.wav"
        with wave.open(str(media), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            for _ in range(sample["generate_silence_seconds"]):
                wav.writeframes(bytes(32000))
    if media is None or not media.is_file():
        return {"sample_id": sample["id"], "model_id": model, "status": "blocked",
                "reason": "Missing authorized corpus media"}
    reference = sample.get("reference_text")
    preset = derive_preset(sample["preset_id"], {}, model_id=model)
    fingerprint = digest(media)
    if sample.get("sha256") and fingerprint.lower() != sample["sha256"].lower():
        raise ValueError(f"Media hash differs for {sample['id']}")
    duration = probe_container(media).duration
    identity = [reference, sample.get("reference_spans", [])]
    if "reference_terms" in sample or "boundary_spans" in sample:
        identity.extend([sample.get("reference_terms"), sample.get("boundary_spans")])
    result = {"source_kind": sample.get("source_kind", "unspecified"),
              "sample_id": sample["id"], "model_id": model, "category": sample["category"],
              "input_sha256": fingerprint, "reference_sha256": hashlib.sha256(
                  json.dumps(identity, ensure_ascii=False).encode()).hexdigest(),
              "preset_id": preset.id, "parameters": {**preset.transcription_options(), "word_timestamps": True},
              "subtitle_options": asdict(SubtitleOptions()), "status": "failed"}
    started = time.monotonic()
    peak = {"rss": 0, "device_gpu": None, "process_gpu": None}
    stop = threading.Event()
    def sample_resources():
        worker = psutil.Process(process.pid)
        while not stop.is_set():
            try:
                peak["rss"] = max(peak["rss"], process_tree_rss(worker))
                if gpu is not None:
                    peak["device_gpu"] = max(peak["device_gpu"] or 0, pynvml.nvmlDeviceGetMemoryInfo(gpu).used)
                    used = gpu_process_memory(gpu, {worker.pid, *(child.pid for child in worker.children(recursive=True))})
                    if used is not None:
                        peak["process_gpu"] = max(peak["process_gpu"] or 0, used)
            except (psutil.Error, pynvml.NVMLError):
                pass
            stop.wait(.05)
    try:
        with (nullcontext(worker) if worker else worker_session(args, output)) as session:
            process, send, receive = session
            sampler = threading.Thread(target=sample_resources, daemon=True)
            sampler.start()
            try:
                send("quality-" + sample["id"], "transcription.start", {"model_id": model,
                    "inputs": [{"path": str(media), "kind": "file", "origin": "manual"}],
                    "profile": {"base_preset_id": preset.id, "overrides": {}},
                    "output": {"mode": "custom", "root_directory": str(output),
                               "txt": {"enabled": True}, "markdown": {"enabled": True},
                               "srt": {"enabled": True}, "subtitle": asdict(SubtitleOptions()),
                               "preserve_source_txt": False, "conflict_policy": "fail"}})
                while True:
                    event = receive(started + args.timeout)
                    if event.get("event") in {"task.completed", "task.failed", "task.cancelled"}:
                        if event["event"] != "task.completed" or event["data"]["failure_count"]:
                            raise RuntimeError(str(event))
                        break
                elapsed = time.monotonic() - started
            finally:
                stop.set()
                sampler.join(2)
        paths = [Path(p) for p in event["data"]["outputs"]]
        if {p.suffix for p in paths} != {".txt", ".md", ".srt"}:
            raise RuntimeError("Incomplete output formats")
        text = next(p for p in paths if p.suffix == ".txt").read_text(encoding="utf-8")
        subtitle = next(p for p in paths if p.suffix == ".srt").read_text(encoding="utf-8")
        result.update(status="completed", transcript=text, metrics={
            **score_outputs(sample, result, text, subtitle),
            "rtf": elapsed / duration if duration else None,
            "duration_seconds": duration, "total_seconds": elapsed,
            "audio_seconds_per_wall_second": duration/elapsed if duration else None,
            "peak_rss_mib": peak["rss"]/1024**2,
            "peak_gpu_process_mib": peak["process_gpu"]/1024**2 if peak["process_gpu"] is not None else None,
            "peak_gpu_device_mib": peak["device_gpu"]/1024**2 if peak["device_gpu"] is not None else None})
    except Exception as exc:
        result["reason"] = str(exc)
    return result


def complete_metrics(metrics: dict) -> bool:
    required = ["cue_count", "short_cue_count", "fast_cue_count", "term_count",
                "mixed_reference_units", "boundary_reference_count"]
    if metrics.get("mixed_reference_units"):
        required.extend(["cer", "wer", "mixed_error_rate", "srt_cer", "srt_wer", "srt_mixed_error_rate"])
    if metrics.get("term_count"):
        required.append("term_hit_rate")
    if metrics.get("boundary_reference_count"):
        required.extend(["boundary_exact_match_count", "boundary_omission_count", "boundary_repeat_count"])
    return all(type(metrics.get(k)) in (int, float) and math.isfinite(metrics[k]) for k in required)


def quality_failures(report: dict) -> list[str]:
    failures = [] if report["results"] else ["Empty suite"]
    for row in report["results"]:
        metrics = row.get("metrics", {})
        if (row["status"] != "completed" or metrics.get("unexpected_text_units") != 0
                or metrics.get("srt_unexpected_text_units") != 0
                or metrics.get("empty_omission") is not False or metrics.get("srt_empty_omission") is not False
                or metrics.get("invalid_duration_count") != 0 or metrics.get("overlap_count") != 0
                or not all(math.isfinite(v) for v in metrics.values() if isinstance(v, float))
                or (report.get("measurement_version") in (2, MEASUREMENT_VERSION) and not complete_metrics(metrics))):
            failures.append(f"{row['model_id']} / {row['sample_id']} failed completeness or timing checks")
    if "comparison" in report and (
        len(report["comparison"]) != len(report["results"])
        or not all(pair["comparable"] for pair in report["comparison"])
    ):
        failures.append("Incomplete or incompatible baseline")
    return failures


def markdown(report: dict) -> str:
    rows = ["# Audio quality benchmark", "", ("One Worker per model. First sample includes model loading."
             if report.get("mode") == "per-model" else "Cold Worker per sample including model load."),
            "GPU device peak includes other applications; unavailable metrics are null, not zero.", "",
            "| Sample | Model | Status | CER | WER | Unexpected text units | Seconds | RSS MiB |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in report["results"]:
        metrics = row.get("metrics", {})
        values = [row["sample_id"], row["model_id"], row["status"], *(
            metrics.get(k) for k in ("cer", "wer", "unexpected_text_units", "total_seconds", "peak_rss_mib"))]
        rows.append("| " + " | ".join("unmeasured" if v is None else f"{v:.4f}" if isinstance(v, float) else str(v) for v in values) + " |")
    rows.extend(["", "## Subtitle and recognition diagnostics", "",
                 "Boundary counts flag local discrepancies only. A nominal grid is never scored.", "",
                 "| Sample | Model | Source | TXT mixed error | SRT mixed error | Term recall | Boundary labels | Unmatched boundaries | Omission candidates | Repeats | Short cues | Overlaps | RTF |",
                 "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"])
    for row in report["results"]:
        metrics = row.get("metrics", {})
        values = [row["sample_id"], row["model_id"], row.get("source_kind"), *(
            metrics.get(k) for k in ("mixed_error_rate", "srt_mixed_error_rate", "term_hit_rate",
                                     "boundary_source", "boundary_unmatched_rate",
                                     "boundary_omission_count",
                                     "boundary_repeat_count", "short_cue_rate", "overlap_count", "rtf"))]
        rows.append("| " + " | ".join("unmeasured" if v is None else f"{v:.4f}" if isinstance(v, float)
                                      else str(v) for v in values) + " |")
    rows.extend(["", "## Per-sample comparison", "", "```json", json.dumps(report.get("comparison", []), ensure_ascii=False, indent=2), "```", ""])
    return "\n".join(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "tests/benchmark/quality_corpus.json")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--worker-executable", type=Path)
    parser.add_argument("--models", nargs="+", choices=SUPPORTED_MODEL_IDS, default=["qwen3-asr-1.7b", "qwen3-asr-0.6b"])
    parser.add_argument("--reuse-worker", action="store_true", help="Load once per model for quality sweeps")
    parser.add_argument("--strict", action="store_true", help="Require all references, outputs and paired rows")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--timeout", type=float, default=1800)
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    samples = load_samples(args.manifest)
    if len(set(args.models)) != len(args.models):
        parser.error("Duplicate models")
    baseline = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else None
    if baseline is not None and args.strict:
        if baseline.get("measurement_version") != MEASUREMENT_VERSION or quality_failures(baseline):
            parser.error(f"Strict comparison requires a complete version {MEASUREMENT_VERSION} baseline")
        expected = {(sample["id"], model) for sample in samples for model in args.models}
        keys = [(r["sample_id"], r["model_id"]) for r in baseline["results"]]
        if set(keys) != expected or len(keys) != len(expected):
            parser.error("Strict comparison requires exactly the same samples and models")
        if baseline.get("mode", "cold") != ("per-model" if args.reuse_worker else "cold"):
            parser.error("Do not compare cold and reused Worker timings")
    args.output_dir = args.output_dir.resolve()
    args.output_dir.mkdir(parents=True, exist_ok=False)
    packages = {}
    for package in ("silero-vad", "onnxruntime", "torch", "transformers", "av"):
        try:
            packages[package] = version(package)
        except PackageNotFoundError:
            packages[package] = None
    report = {"schema_version": 1, "code_revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
              "dirty_worktree": bool(subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT)),
              "environment": {"scope": "benchmark runner; frozen Worker dependencies are identified by worker_sbom_sha256",
                              "python": platform.python_version(), "platform": platform.platform(), "packages": packages},
              "model_fingerprints": {}, "worker_sha256": digest(args.worker_executable) if args.worker_executable else None,
              "results": []}
    report["measurement_version"] = MEASUREMENT_VERSION
    report["mode"] = "per-model" if args.reuse_worker else "cold"
    if args.worker_executable:
        sbom = args.worker_executable.resolve().parents[1] / "distribution/sbom-python.cdx.json"
        report["worker_sbom_sha256"] = digest(sbom) if sbom.is_file() else None
    gpu = None
    initialized = False
    try:
        try:
            pynvml.nvmlInit()
            initialized = True
            gpu = pynvml.nvmlDeviceGetHandleByIndex(0)
            report["environment"].update(gpu_name=pynvml.nvmlDeviceGetName(gpu), driver=pynvml.nvmlSystemGetDriverVersion())
        except pynvml.NVMLError:
            pass
        for model in args.models:
            model_error = None
            try:
                report["model_fingerprints"][model] = checkpoint_fingerprint(args.model_dir, model)
            except FileNotFoundError:
                model_error = "Missing complete local model or shared aligner"
            reuse = args.reuse_worker and not model_error
            with (worker_session(args, args.output_dir / model) if reuse else nullcontext()) as worker:
                for sample in samples:
                    row = ({"sample_id": sample["id"], "model_id": model, "status": "blocked", "reason": model_error}
                           if model_error else run_sample(args, sample, model, args.output_dir / model / sample["id"], gpu, worker))
                    report["results"].append(row)
                    if args.baseline:
                        report["comparison"] = compare_reports(baseline, report)
                    (args.output_dir / "quality.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                    (args.output_dir / "quality.md").write_text(markdown(report), encoding="utf-8")
                    print(f"{model} {sample['id']}: {row['status']}", flush=True)
                    if row["status"] == "failed":
                        return 1
    finally:
        if initialized:
            pynvml.nvmlShutdown()
    if args.strict:
        failures = quality_failures(report)
        if failures:
            print("; ".join(failures), file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
