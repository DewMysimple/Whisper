"""Audit cached SRT reflow from local quality suites without loading ASR models.

python -m tests.benchmark.run_qwen_reflow --suite quality-a quality-b --runs 5 \
    --options '{"max_characters_per_line":24,"max_lines_per_cue":2}' --output-dir new-run

Each nonempty file gets a fresh interpreter. Cold time is its first render,
excluding process startup, imports, scoring and report I/O. OS file caches
persist. Warm times cover subsequent renders in the same process. No subtitle
or transcript text is written to the report or printed by the runner.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import re
from statistics import median
import sys
from time import perf_counter_ns

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.benchmark.quality_metrics import srt_cues, subtitle_metrics
from whisper_subtitle.domain.models import SUPPORTED_MODEL_IDS
from whisper_subtitle.domain.subtitles import SubtitleOptions


COUNTS = (
    "cue_count", "short_cue_count", "long_cue_count", "fast_cue_count",
    "overlong_line_count", "excess_line_cue_count", "short_gap_count",
    "overlap_count", "invalid_duration_count", "out_of_bounds_count",
)


def audit(text: str, duration: float, options: SubtitleOptions) -> dict:
    """Measure both versions against the requested layout, at SRT millisecond precision."""
    text = text.replace("\r\n", "\n")
    blocks = re.split(r"\n\s*\n", text.strip()) if text.strip() else []
    cues = srt_cues(text, preserve_lines=True)
    if len(blocks) != len(cues) or any(
        block.splitlines()[0] != str(i) for i, block in enumerate(blocks, 1)
    ):
        raise ValueError("Malformed SRT")
    # Ignore wrapping and word spaces only. Retain punctuation, case and character order.
    characters = "".join("".join(cue["text"].split()) for cue in cues)
    return {
        **subtitle_metrics(cues, options),
        "out_of_bounds_count": sum(
            c["start"] < 0 or round(c["end"] * 1000) > round(duration * 1000) for c in cues
        ),
        "max_line_width": max((len(line) for c in cues for line in c["text"].splitlines()), default=0),
        "character_count": len(characters),
        "characters_sha256": hashlib.sha256(characters.encode()).hexdigest(),
        "srt_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }


def measure(source: Path, options: SubtitleOptions, runs: int, render) -> tuple[str, dict]:
    times = []
    consistent = True
    for index in range(runs + 1):
        start = perf_counter_ns()
        rendered = render(source, options)
        times.append((perf_counter_ns() - start) / 1_000_000)
        if index == 0:
            first = rendered
        elif rendered != first:
            consistent = False
    return first, {
        "n": runs, "cold_ms": times[0], "warm_ms": times[1:],
        "warm_median_ms": median(times[1:]), "repeatable": consistent,
    }


def render_case(source: Path, options: SubtitleOptions, runs: int, duration: float) -> dict:
    """Spawn target. Only content-free measurements cross the process boundary."""
    result = {"n": 0}
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        try:
            start = perf_counter_ns()
            from whisper_subtitle.application.reflow import render_cached_srt
            result["import_ms"] = (perf_counter_ns() - start) / 1_000_000
            text, times = measure(source, options, runs, render_cached_srt)
            result.update(times, reflow=audit(text, duration, options))
        except Exception as exc:
            result["error_type"] = type(exc).__name__
    result["torch_loaded"] = "torch" in sys.modules
    return result


def isolated_render(*args):
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        return pool.submit(render_case, *args).result()


def evaluate(root, row, options, runs, result):
    model, sample = row["model_id"], row["sample_id"]
    if model not in SUPPORTED_MODEL_IDS or not re.fullmatch(r"[a-z0-9-]+", sample):
        raise ValueError("Invalid quality sample identity")
    result.update(model_id=model, sample_id=sample)
    if re.fullmatch(r"[0-9a-f]{64}", row.get("input_sha256", "")):
        result["input_sha256"] = row["input_sha256"]
    if row["status"] != "completed":
        raise ValueError("Incomplete quality sample")
    duration = row["metrics"]["duration_seconds"]
    if type(duration) not in (int, float) or not 0 < duration < math.inf:
        raise ValueError("Missing media duration")
    directory = (root / model / sample).resolve(strict=True)
    if not directory.is_relative_to(root):
        raise ValueError("Sample outside quality suite")
    source, = directory.glob("*.srt")
    source = source.resolve(strict=True)
    if source.parent != directory:
        raise ValueError("External subtitle")
    original = source.read_bytes()
    before = audit(original.decode("utf-8-sig"), duration, options)
    result.update(original=before, duration_seconds=duration)
    if before["cue_count"] != row["metrics"]["cue_count"]:
        raise ValueError("Source SRT differs from quality record")
    if row["category"] in ("silence", "music-only"):
        if before["cue_count"]:
            raise ValueError("Unexpected non-speech subtitles")
        result.update(status="skipped", reason="empty-nonspeech")
        return
    if not before["cue_count"]:
        raise ValueError("Missing speech subtitles")
    result.update(isolated_render(source, options, runs, duration))
    if "error_type" in result:
        return
    after = result["reflow"]
    result.update(
        characters_preserved=before["characters_sha256"] == after["characters_sha256"],
        same_document=before["srt_sha256"] == after["srt_sha256"],
        original_unchanged=source.read_bytes() == original,
        delta={key: after[key] - before[key] for key in COUNTS},
    )
    if (result["characters_preserved"] and result["original_unchanged"] and result["repeatable"]
            and not result["torch_loaded"] and not after["invalid_duration_count"]
            and not after["overlap_count"] and not after["out_of_bounds_count"]):
        result["status"] = "completed"


def summarize(results):
    measured = [row for row in results if "delta" in row]
    cold = [row["cold_ms"] for row in measured]
    warm = [ms for row in measured for ms in row["warm_ms"]]
    return {
        **{name: sum(row["status"] == name for row in results)
           for name in ("completed", "skipped", "failed")},
        "cold_n": len(cold), "cold_median_ms": median(cold) if cold else None,
        "warm_n": len(warm), "warm_median_ms": median(warm) if warm else None,
        "warm_p95_ms": sorted(warm)[math.ceil(.95 * len(warm)) - 1] if warm else None,
        "character_changes": sum(not row["characters_preserved"] for row in measured),
        "document_changes": sum(not row["same_document"] for row in measured),
        **{kind: {key: sum(row[kind][key] for row in measured) for key in COUNTS}
           for kind in ("original", "reflow", "delta")},
    }


def run_suites(roots, options, runs, output):
    results = []
    seen = set()
    for number, root in enumerate(roots, 1):
        suite = json.loads((root / "quality.json").read_text(encoding="utf-8"))
        if suite.get("schema_version") != 1 or not suite.get("results"):
            raise ValueError("Invalid or empty quality suite")
        for row in suite["results"]:
            result = {"suite": number, "status": "failed", "n": 0}
            results.append(result)
            try:
                key = (root, row["model_id"], row["sample_id"])
                if key in seen:
                    raise ValueError("Duplicate quality sample")
                seen.add(key)
                evaluate(root, row, options, runs, result)
            except Exception as exc:
                result["error_type"] = type(exc).__name__
    summary = summarize(results)
    torch_loaded = "torch" in sys.modules or any(row.get("torch_loaded") for row in results)
    passed = summary["completed"] > 0 and not summary["failed"] and not torch_loaded
    report = {
        "schema_version": 1, "status": "completed" if passed else "failed",
        "options": asdict(options), "runs": runs, "torch_loaded": torch_loaded,
        "summary": summary, "results": results,
    }
    (output / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", nargs="+", action="extend", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path, help="Override WHISPER_SUBTITLE_CACHE_DIR")
    parser.add_argument("--runs", type=int, default=5, help="Warm renders per nonempty subtitle")
    parser.add_argument("--options", type=json.loads, default={}, help="JSON object with SubtitleOptions fields")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be positive")
    try:
        options = SubtitleOptions(**args.options)
        if any(type(value) is not int and key != "max_characters_per_second"
               for key, value in args.options.items()):
            raise ValueError
    except (TypeError, ValueError):
        parser.error("Invalid subtitle options")
    if args.cache_dir:
        os.environ["WHISPER_SUBTITLE_CACHE_DIR"] = str(args.cache_dir.resolve())
    args.output_dir.mkdir(parents=True, exist_ok=False)
    try:
        report = run_suites([root.resolve() for root in args.suite], options, args.runs, args.output_dir)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        print(f"Cannot evaluate quality suites ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps({"status": report["status"], "torch_loaded": report["torch_loaded"], **report["summary"]}))
    return int(report["status"] != "completed")


if __name__ == "__main__":
    raise SystemExit(main())
