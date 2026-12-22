"""Paired Qwen profile comparisons within a single model session.

Only the tuning split may select a profile. Keep timing descriptive and never
compare totals for different sample sets or different boundary annotations.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re

from tests.benchmark.quality_metrics import _same_boundaries
from whisper_subtitle.domain.models import SUPPORTED_MODEL_IDS
from whisper_subtitle.domain.parameters import ENGINE_DEFAULTS, VAD_PARAMETER_NAMES


_IDENTITY = ("input_sha256", "reference_sha256", "preset", "category", "source_kind")
_COUNTS = {
    "units": "mixed_reference_units",
    "errors": "mixed_edit_count",
    "expected": "entity_expected",
    "hits": "entity_hits",
    "misses": "entity_misses",
    "insertions": "entity_insertions",
    "confusions": "entity_confusions",
    "distractors": "entity_distractor_insertions",
    "unexpected": "unexpected",
}
_OUTCOMES = tuple(
    f"{output}_{field}" for output in ("txt", "srt")
    for field in ("errors", "misses", "insertions", "confusions", "distractors", "unexpected")
)


def _conditions(row):
    options = row["parameters"].copy()
    vad = options.pop("vad_parameters", {})
    keys = {key: name for name, key in VAD_PARAMETER_NAMES.items()}
    options = {**ENGINE_DEFAULTS, **options, **{keys.get(k, k): v for k, v in vad.items()}}
    # Overlap is a benchmark-only argument patched at the window selector.
    options["overlap_ms"] = row["effective"].get("overlap_ms", 240)
    if any(name in options and options[name] != value for name, value in row["effective"].items()):
        raise ValueError("Override differs from the recorded inference parameters")
    return options


def _count(record, key):
    value = record.get(key)
    if type(value) is not int or value < 0:
        raise ValueError(f"Missing or invalid count: {key}")
    return value


def _measure(row, paired):
    seconds = row["seconds"]
    if type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Invalid elapsed time")
    values = {"seconds": seconds}
    for output in ("txt", "srt"):
        score = row[output]
        units = _count(score, "mixed_reference_units")
        for field, name in _COUNTS.items():
            value = None if field == "errors" and not units else _count(score, name)
            values[f"{output}_{field}"] = value
        if (score["entity_expected"] != score["entity_hits"] + score["entity_misses"]
                or score["entity_confusions"] > score["entity_misses"]
                or score["entity_distractor_insertions"] > score["entity_insertions"]):
            raise ValueError("Inconsistent entity counts")
    boundary = row["boundary"]
    for label, name in (("references", "reference_count"), ("repeats", "repeat_count"),
                        ("omissions", "omission_count")):
        values["boundary_" + label] = _count(boundary, "boundary_" + name) if paired else None
    return values


def _changes(before, after):
    delta = {k: after[k] - v if v is not None else None for k, v in before.items()}
    relative = {k: delta[k] / v if v else None for k, v in before.items()}
    return dict(baseline=before, candidate=after, delta=delta, relative=relative)


def _pair(before, after):
    if any(not before.get(k) or before.get(k) != after.get(k) for k in _IDENTITY):
        raise ValueError("Mismatched input, reference or preset")
    paired = _same_boundaries(before["boundary"], after["boundary"])
    old, new = _measure(before, paired), _measure(after, paired)
    if any(old[k] != new[k] for k in ("txt_units", "srt_units", "txt_expected", "srt_expected")):
        raise ValueError("Reference denominators changed")
    comparisons = _changes(old, new)
    delta = comparisons["delta"]
    regressions = [k for k in (*_OUTCOMES, "boundary_repeats", "boundary_omissions")
                   if delta[k] is not None and delta[k] > 0]
    # A gain on technical terms must not hide newly missed names.
    for output in ("txt", "srt"):
        kinds = before[output]["entity_by_kind"]
        for kind, counts in kinds.items():
            candidate = after[output]["entity_by_kind"][kind]
            if candidate["expected"] != counts["expected"]:
                raise ValueError("Entity annotations changed")
            for metric in ("misses", "confusions", "insertions"):
                if _count(candidate, metric) > _count(counts, metric):
                    regressions.append(f"{output}_{kind}_{metric}")
    return {
        "sample_id": before["sample_id"], "effective": after["effective"],
        "boundary_source": before["boundary"]["boundary_source"] if paired else None,
        "regressions": regressions, **comparisons,
    }


def _sum(samples, side):
    result = {}
    for metric in samples[0][side]:
        values = [s[side][metric] for s in samples if s[side][metric] is not None]
        result[metric] = sum(values) if values else None
    return result


def _compare(axis, variant, defaults, candidates, tuning):
    if not candidates.keys() <= defaults.keys() or (not tuning and candidates.keys() != defaults.keys()):
        raise ValueError("Every candidate needs its own same-axis, same-sample baseline")
    changed = {}
    samples = []
    for key in sorted(candidates):
        before, after = defaults[key], candidates[key]
        left, right = _conditions(before), _conditions(after)
        for name in left.keys() | right.keys():
            if left.get(name) != right.get(name):
                value = right.get(name)
                if (changed.setdefault(name, value) != value and tuning
                        and name not in ("hotwords", "initial_prompt")):
                    raise ValueError("One tuning variant changed its value across samples")
        samples.append(_pair(before, after))
    if tuning and len(changed) > 1 and not (axis == "vad-combined" and changed.keys() <= VAD_PARAMETER_NAMES.keys()):
        raise ValueError("Only one factor may change within a tuning variant")
    totals = _changes(_sum(samples, "baseline"), _sum(samples, "candidate"))
    regressions = {s["sample_id"]: s["regressions"] for s in samples if s["regressions"]}
    improved = any((totals["delta"][key] or 0) < 0 for key in _OUTCOMES)
    return {
        "model_id": before["timing"]["model_id"], "axis": axis, "variant": variant,
        "sample_ids": sorted(candidates), "sample_count": len(samples),
        "changed_parameters": sorted(changed), "single_factor": len(changed) == 1,
        "samples": samples, "regressions": regressions, "improved": improved,
        "eligible": bool(changed) and improved and not regressions, **totals,
    }


def _comparisons(rows, *, tuning):
    split = "tune" if tuning else "holdout"
    axes = defaultdict(lambda: defaultdict(dict))
    models = set()
    for row in rows:
        if row.get("split") != split or row.get("status", "completed") != "completed":
            raise ValueError(f"Only completed {split} rows are accepted")
        model = row.get("timing", {}).get("model_id")
        axis, variant, sample = row["axis"], row["variant"], row["sample_id"]
        if not all(isinstance(v, str) and v.strip() for v in (axis, variant, sample, model)):
            raise ValueError("Missing model, axis, variant or sample")
        models.add(model)
        if sample in axes[axis][variant]:
            raise ValueError("Duplicate sample in a profile")
        axes[axis][variant][sample] = row
    if len(models) != 1:
        raise ValueError("Expected rows for exactly one model")
    for axis, variants in axes.items():
        defaults = variants.pop("default", None)
        if not defaults or not variants or (not tuning and len(variants) != 1):
            raise ValueError("Missing default, missing candidate or multiple holdout variants")
        for variant, candidates in variants.items():
            yield _compare(axis, variant, defaults, candidates, tuning)


def _priority(item):
    # Prefer fewer final errors, then better entity scores. For exact ties use
    # shorter prompts, never noisy wall-clock measurements.
    counts = item["candidate"]
    quality = tuple((counts["txt_" + key] or 0) + (counts["srt_" + key] or 0)
                    for key in ("errors", "misses", "insertions", "confusions", "distractors", "unexpected"))
    length = sum(len(sample["effective"].get("hotwords") or "") for sample in item["samples"])
    return not item["eligible"], quality, length, item["variant"]


def rank(rows: list[dict]) -> list[dict]:
    """Recommend at most one strictly improving profile per axis and coverage."""
    groups = defaultdict(list)
    for item in _comparisons(rows, tuning=True):
        groups[item["axis"], tuple(item["sample_ids"])].append(item)
    result = []
    for key in sorted(groups):
        for position, item in enumerate(sorted(groups[key], key=_priority)):
            result.append({**item, "recommended": position == 0 and item["eligible"]})
    return result


def validate(rows: list[dict]) -> list[dict]:
    """Evaluate one frozen profile per holdout axis, without ranking profiles."""
    return list(_comparisons(rows, tuning=False))


def _check_plan(plan, rows, model):
    actual = {}
    for row in rows:
        key = (row["axis"], row["sample_id"], row["variant"])
        if key in actual:
            raise ValueError("Duplicate measurement")
        if row["timing"]["model_id"] != model or row.get("model_id", model) != model:
            raise ValueError("Model differs from report header")
        actual[key] = row["effective"]

    expected = set()
    for axis, spec in plan.items():
        ids, variants = spec["ids"], spec["variants"]
        if (not isinstance(ids, list) or not ids or len(set(ids)) != len(ids)
                or not isinstance(variants, dict) or not variants or "default" in variants
                or any(not re.fullmatch(r"[a-zA-Z0-9_-]+", key) for key in (axis, *ids, *variants))):
            raise ValueError("Invalid calibration plan")
        for sample in ids:
            expected.add((axis, sample, "default"))
            for variant in variants:
                expected.add((axis, sample, variant))
    if not expected or expected != actual.keys():
        raise ValueError("Plan and measured tasks do not match")

    for (axis, sample, variant), options in actual.items():
        if variant == "default":
            continue
        planned = {**actual[axis, sample, "default"], **plan[axis]["variants"][variant]}
        # Prompts are expanded per sample. Check their declared size, without
        # exposing any of their entries in the public summary.
        if "hint_count" in planned:
            count = planned.pop("hint_count")
            if type(count) is not int or count <= 0 or len(options.get("hotwords", "").splitlines()) != count:
                raise ValueError("Hint count differs from plan")
            planned["hotwords"] = options["hotwords"]
        if planned.pop("glossary", False) and "hotwords" in options:
            planned["hotwords"] = options["hotwords"]
        if planned != options:
            raise ValueError("Measured options differ from plan")


def summarize_report(report):
    """Return only labels and aggregate deltas. Omit prompts and media details."""
    if report.get("status") != "completed" or type(report.get("validation")) is not bool:
        raise ValueError("Expected a completed grid with explicit validation mode")
    model, rows, plan = report.get("model_id"), report.get("results"), report.get("plan")
    if model not in SUPPORTED_MODEL_IDS or not isinstance(rows, list) or not isinstance(plan, dict):
        raise ValueError("Invalid grid header")
    _check_plan(plan, rows, model)
    items = validate(rows) if report["validation"] else rank(rows)
    variants = []
    for item in items:
        fields = ("axis", "variant", "sample_count", "eligible", "recommended")
        delta = {k: item["delta"][k] for k in (*_OUTCOMES, "boundary_repeats", "boundary_omissions")}
        variants.append({
            **{k: item[k] for k in fields if k in item},
            "regressed_samples": len(item["regressions"]), "delta": delta,
            "seconds_change_percent": round(100 * item["relative"]["seconds"], 2),
        })
    return {"model_id": model, "validation": report["validation"], "task_count": len(rows),
            "variants": variants}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    try:
        summary = summarize_report(json.loads(args.report.read_bytes()))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.error("Incomplete or inconsistent Qwen calibration report")
    split = "holdout" if summary["validation"] else "tune"
    print(summary["model_id"], split, summary["task_count"], "tasks",
          "(candidate minus default, TXT/SRT, time descriptive only)")
    print("axis variant samples errors misses insertions confusions decoys unexpected repeats omissions time regressed eligible"
          + ("" if summary["validation"] else " recommended"))
    for item in summary["variants"]:
        delta = {k: "-" if v is None else v for k, v in item["delta"].items()}
        pairs = [f"{delta['txt_' + k]}/{delta['srt_' + k]}"
                 for k in ("errors", "misses", "insertions", "confusions", "distractors", "unexpected")]
        print(item["axis"], item["variant"], item["sample_count"], *pairs, delta["boundary_repeats"],
              delta["boundary_omissions"], f"{item['seconds_change_percent']:+.2f}%",
              item["regressed_samples"], item["eligible"], *([] if summary["validation"] else [item["recommended"]]))


if __name__ == "__main__":
    main()
