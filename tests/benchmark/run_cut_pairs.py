"""Differential hard-cut probes with a single-window control for each waveform."""
from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import json
import os

from tests.benchmark import run_calibration as cal
from tests.benchmark.quality_metrics import _mixed_units


def edits(spans, text):
    expected = [u for s in spans for u in _mixed_units(s["text"])]
    observed = _mixed_units(text)
    unmatched = {}
    ambiguous = set()
    extras = Counter()
    matcher = SequenceMatcher(None, expected, observed, autojunk=False)
    for operation, i, end, j, stop in matcher.get_opcodes():
        if operation == "equal":
            continue
        if operation == "replace" and end - i != stop - j:
            ambiguous.update(range(i, end))
        for k in range(i, end):
            unmatched[k] = "replace" if k - i < stop - j else "delete"
        if stop - j > end - i:
            extras[end] += stop - j - (end - i)
    return unmatched, extras, ambiguous


def difference(spans, control, segmented, cuts, radius=.4):
    """Count changes only near known seams. Reference times come from splicing.

    A location already transcribed incorrectly in the control isn't evidence of
    a newly dropped word. Compare unmatched units and excess insertions separately.
    Chinese characters share their source token's interval.
    """
    if not cuts or any(a["end"] > b["start"] for a, b in zip(spans, spans[1:])):
        raise ValueError("Expected measured cuts and non-overlapping annotated tokens")
    baseline, original_extra, _ = edits(spans, control)
    observed, extra, ambiguous = edits(spans, segmented)
    near = set()
    index = 0
    for span in spans:
        count = len(_mixed_units(span["text"]))
        if any(span["start"] - radius <= t <= span["end"] + radius for t in cuts):
            near.update(range(index, index + count))
        index += count
    if not near:
        raise ValueError("No annotated units around these cuts")
    eligible = near - baseline.keys() - ambiguous
    return {
        "cuts": cuts, "radius_seconds": radius, "near_units": len(near),
        "eligible_units": len(eligible), "uncertain_units": sorted(ambiguous & near),
        "new_deletions": sorted(i for i in eligible if observed.get(i) == "delete"),
        "new_substitutions": sorted(i for i in eligible if observed.get(i) == "replace"),
        "new_insertions": sum((extra - original_extra)[i] for i in near | {i + 1 for i in near}),
    }


def run(args, samples, model):
    directory = args.output_dir / model
    directory.mkdir()
    report = {"status": "running", "results": []}
    target = directory / "report.json"

    def collect(engine, cuda, meta):
        report.update(meta)
        cal.perf.run_file(engine, cal.perf.ROOT / "tests/fixtures/chinese_short.wav",
                          cal.perf.derive_preset("cn", {}), directory / "warmup", True, cuda, 0)
        for key, (sample, media) in samples.items():
            for length in (30, *args.windows):
                dest = directory / key / str(length)
                options = {"overrides": {**args.overrides, "chunk_length": length, "vad_filter": False}}
                row = cal.run_sample(engine, sample, media, options, dest, cuda)
                text = (dest / "result.txt").read_text(encoding="utf8")
                cuts = row["hard"]["boundary_cut_times"]
                if length == 30:
                    if row["boundary"]["boundary_cut_count"] or row["timing"]["engine"]["window_count"] != 1:
                        raise ValueError("Continuous control split unexpectedly")
                    control = text
                else:
                    row["delta"] = difference(sample["reference_spans"], control, text, cuts)
                print(model, key, length, row["txt"]["mixed_edit_count"], row.get("delta", {}), flush=True)
                report["results"].append(row)
                cal.perf.write_json(target, report)

    cal.session(args, model, collect)
    report["status"] = "completed"
    cal.perf.write_json(target, report)


if __name__ == "__main__":
    cli = cal.parser()
    cli.add_argument("--windows", nargs="+", type=int, default=[3, 5])
    cli.add_argument("--overrides", type=json.loads, default={})
    args = cli.parse_args()
    if len(set(args.windows)) != len(args.windows) or not all(2 <= n < 30 for n in args.windows):
        cli.error("Supply distinct shorter windows")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", WHISPER_SUBTITLE_CACHE_DIR="off")
    samples = cal.select({k: v for k, v in cal.load_corpora(args.corpus).items() if v[0].get("word_level")},
                         args.ids, "all")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    for model in args.models:
        run(args, samples, model)
