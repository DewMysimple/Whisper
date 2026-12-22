"""Rotate warmed profiles on identical inputs. Retain all results for paired checks."""
from __future__ import annotations

from collections import defaultdict
import os
from statistics import median

from tests.benchmark import run_calibration as cal


def rotation(profiles):
    if len(set(profiles)) != len(profiles) or len(profiles) < 2:
        raise ValueError("Choose distinct profiles")
    return [profiles[i:] + profiles[:i] for i in range(len(profiles))]


def summarize(rows, profiles):
    results = {}
    groups = defaultdict(list)
    for row in rows:
        groups[row["profile"]].append(row)
    if set(groups) != set(profiles):
        raise ValueError("Incomplete profiles")
    for profile, cases in groups.items():
        if len(cases) != len(profiles) or {c["order"] for c in cases} != set(range(len(profiles))):
            raise ValueError("Incomplete rotation")
        results[profile] = {
            "median_seconds": median(c["seconds"] for c in cases),
            "matched_repeats": all(c["output_sha256"] == cases[0]["output_sha256"] for c in cases),
            "mixed_edits": [c["txt"]["mixed_edit_count"] for c in cases],
            "subtitle_edits": [c["srt"]["mixed_edit_count"] for c in cases],
        }
    return results


def run(args, model, samples):
    directory = args.output_dir / model
    directory.mkdir()
    report = {"status": "running", "results": {}, "summary": {}}
    target = directory / "report.json"

    def collect(engine, cuda, meta):
        report.update(meta)
        cal.perf.run_file(engine, cal.perf.ROOT / "tests/fixtures/chinese_short.wav",
                          cal.perf.derive_preset("cn", {}), directory / "warmup", True, cuda, 0)
        for key, (sample, media) in samples.items():
            rows = report["results"][key] = []
            for i, profiles in enumerate(rotation(args.profiles)):
                for order, profile in enumerate(profiles):
                    settings = {"glossary": args.glossary, "overrides": {"recognition_profile": profile}}
                    dest = directory / key / str(i) / profile
                    row = cal.run_sample(engine, sample, media, settings, dest, cuda)
                    row.update(profile=profile, order=order)
                    rows.append(row)
                    print(model, key, i, profile, round(row["seconds"], 3), flush=True)
                    cal.perf.write_json(target, report)
            report["summary"][key] = summarize(rows, args.profiles)

    try:
        cal.session(args, model, collect)
        report["status"] = "completed"
    except BaseException:
        report["status"] = "failed"
        raise
    finally:
        cal.perf.write_json(target, report)


if __name__ == "__main__":
    parser = cal.parser()
    modes = ["standard", "smart", "precision"]
    parser.add_argument("--profiles", choices=modes, nargs="+", default=modes)
    parser.add_argument("--glossary", action="store_true")
    args = parser.parse_args()
    rotation(args.profiles)
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", WHISPER_SUBTITLE_CACHE_DIR="off")
    inputs = cal.select(cal.load_corpora(args.corpus), args.ids, "all")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    for model in args.models:
        run(args, model, inputs)
