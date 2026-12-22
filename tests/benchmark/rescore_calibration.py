"""Re-evaluate frozen local artifacts with a single metric revision, without ASR."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from tests.benchmark import run_calibration as cal


def trace_row(row):
    item = SimpleNamespace(**row)
    for key in ("raw", "resolved"):
        segment = getattr(item, key)
        if segment is not None:
            obj = SimpleNamespace(**segment)
            obj.words = [SimpleNamespace(**w) for w in obj.words or ()]
            setattr(item, key, obj)
    return item


def rescore(source, samples):
    report = cal.read(source)
    if report["status"] != "completed" or not report["results"]:
        raise ValueError("Only finished reports can be rescored")
    controls = {}
    for row in report["results"]:
        name = row["sample_id"]
        sample, _ = samples[name]
        if cal.fingerprint(sample) != row["reference_sha256"] or sample["sha256"] != row["input_sha256"]:
            raise ValueError("Reference or audio mismatch")
        dest = source.parent / name
        paired = sample.get("word_level") and "plan" not in report and "profile" not in report
        if "plan" in report:
            dest = source.parent / row["axis"] / name / row["variant"]
        if not dest.resolve().is_relative_to(source.parent.resolve()):
            raise ValueError("Output outside report directory")
        if paired:
            dest /= str(row["parameters"]["chunk_length"])
        if cal.perf.digest(dest / "windows.json") != row["trace_sha256"]:
            raise ValueError("Trace mismatch")
        for ext in (".txt", ".md", ".srt"):
            if cal.perf.digest(dest / ("result" + ext)) != row["output_sha256"][ext]:
                raise ValueError("Output mismatch")
        text = (dest / "result.txt").read_text(encoding="utf8")
        subtitle = (dest / "result.srt").read_text(encoding="utf8")
        windows = [trace_row(value) for value in cal.read(dest / "windows.json")]
        row.update(cal.evaluate(sample, windows, text, subtitle))
        if paired:
            from tests.benchmark.run_cut_pairs import difference
            if row["parameters"]["chunk_length"] == 30:
                controls[name] = text
            else:
                row["delta"] = difference(sample["reference_spans"], controls[name], text,
                                          row["hard"]["boundary_cut_times"])
    report["original_scorer"] = report["scorer"]
    report["scorer"] = cal.perf.digest(Path(cal.metrics.__file__))
    report["original_report_sha256"] = cal.perf.digest(source)
    return report


def summarize(rows, output="txt"):
    """Pooled counts. Keep real, synthetic and silent groups separate upstream."""
    values = Counter()
    for row in rows:
        m = row[output]
        values.update(files=1, units=m["mixed_reference_units"] or 0, edits=m["mixed_edit_count"] or 0,
                      hits=m["entity_hits"], entities=m["entity_expected"], extras=m["entity_insertions"],
                      confusions=m["entity_confusions"], decoys=m["entity_distractor_insertions"],
                      unexpected=m["unexpected"] or 0)
        for kind, counts in m["entity_by_kind"].items():
            values[kind + "_expected"] += counts["expected"]
            values[kind + "_hits"] += counts["hits"]
    return dict(values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", nargs="+", required=True, type=Path)
    parser.add_argument("--reports", nargs="+", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    samples = cal.load_corpora(args.corpus)
    args.output_dir.mkdir(parents=True, exist_ok=False)
    for path in args.reports:
        report = rescore(path, samples)
        target = args.output_dir / path.parent.parent.name / report["model_id"]
        target.mkdir(parents=True, exist_ok=False)
        cal.perf.write_json(target / "report.json", report)
        for split in ("tune", "holdout"):
            rows = [r for r in report["results"] if r["split"] == split]
            if rows:
                print(target.name, split, summarize(rows))


if __name__ == "__main__":
    main()
