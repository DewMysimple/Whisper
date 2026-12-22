"""One-factor Qwen comparisons in one model session. Never search the holdout."""
from __future__ import annotations

from contextlib import contextmanager
import os
import re
from pathlib import Path
from unittest.mock import patch

from tests.benchmark import run_calibration as cal
from whisper_subtitle.infrastructure import qwen_engine


# Keep the representative short list intact. Larger lists add unrelated
# numbered entries so the available knowledge never grows with list length.
def term_options(sample, count):
    terms = list(sample.get("glossary", []))
    if count < len(terms) or not terms or count > 100:
        raise ValueError("Invalid target list length")
    extra = [f"旁路节点{i:03}" for i in range(count - len(terms))]
    return {"hotwords": "\n".join(terms + extra)}


def grid():
    return {
        "window": {
            "ids": ["cn-cloud", "reader-75918", "dialogue-music", "dialogue-code-switch"],
            "variants": {str(n): {"chunk_length": n} for n in [15, 20, 25]},
        },
        "language-cn": {
            "ids": ["cn-appeal", "cn-graphics", "cn-skating", "cn-cloud", "fast-technical"],
            "variants": {"zh": {"language": "zh"}},
        },
        "language-en": {"ids": ["reader-75918"], "variants": {"en": {"language": "en"}}},
        "language-mixed": {
            "ids": ["dialogue-code-switch", "code-switch"], "variants": {"zh": {"language": "zh"}},
        },
        "terms": {
            "ids": ["cn-appeal", "cn-graphics", "cn-skating"],
            "variants": {str(n): {"hint_count": n} for n in [5, 10, 20, 50, 100]},
        },
        "overlap": {
            "ids": ["cut-zh", "cut-en"],
            "variants": {str(n): {"overlap_ms": n} for n in [0, 120, 360, 480]},
        },
    }


def vad_grid():
    """Representative active contrasts after screening exact VAD sample ranges."""
    from tests.benchmark.screen_calibration_vad import profiles

    presets = profiles()
    return {
        "vad-start": {
            "ids": ["dialogue-code-switch", "dialogue-music", "music", "silence"],
            "variants": {"start10": presets["vad_threshold-0.1"]},
        },
        "vad-end": {
            "ids": ["dialogue-music", "dialogue-code-switch", "cn-cloud"],
            "variants": {"end02": presets["vad_neg_threshold-0.02"],
                         "end04": presets["vad_neg_threshold-0.04"]},
        },
        "vad-pad": {
            "ids": ["cn-appeal", "cn-internship", "code-switch"],
            "variants": {"pad300": presets["speech_pad_ms-300"]},
        },
        "vad-mixed": {
            "ids": ["dialogue-code-switch"],
            "variants": {"pad800": presets["speech_pad_ms-800"], "start20": presets["vad_threshold-0.2"]},
        },
        "vad-combined": {
            "ids": ["cn-cloud", "dialogue-music", "dialogue-code-switch", "music", "silence"],
            "variants": {"moderate": presets["moderate"]},
        },
    }


@contextmanager
def overlap_trial(milliseconds):
    """Only change a single call-site argument. Restore even on cancellation."""
    if milliseconds is None:
        yield
        return
    if type(milliseconds) is not int or not 0 <= milliseconds <= 500:
        raise ValueError("Invalid overlap")
    original = qwen_engine.speech_windows

    def windows(*args, **kwargs):
        return original(*args, **{**kwargs, "overlap_ms": milliseconds})

    with patch.object(qwen_engine, "speech_windows", windows):
        yield


def jobs(plan, samples, validate=False):
    if not plan:
        raise ValueError("Empty plan")
    for axis, spec in plan.items():
        variants = spec["variants"]
        if (not variants or "default" in variants or not spec["ids"]
                or (validate and len(variants) != 1)
                or any(not re.fullmatch(r"[a-zA-Z0-9_-]+", label) for label in (axis, *variants))):
            raise ValueError("One frozen variant per validation axis, safe labels required")
        selected = cal.select(samples, spec["ids"], "holdout" if validate else "tune")
        for i, (key, (sample, media)) in enumerate(selected.items()):
            cases = [("default", {}), *variants.items()]
            for variant, options in (cases if i % 2 == 0 else reversed(cases)):
                overrides = {**sample.get("overrides", {}), **options}
                if "hint_count" in overrides:
                    overrides.update(term_options(sample, overrides.pop("hint_count")))
                if "glossary" in overrides and overrides.pop("glossary"):
                    overrides.update(cal.options(sample, {"glossary": True}))
                yield axis, key, variant, sample, media, overrides


def run(args, model, samples, plan):
    directory = args.output_dir / model
    directory.mkdir()
    report = {"status": "running", "validation": args.validate, "plan": plan, "results": []}
    target = directory / "report.json"

    def collect(engine, cuda, meta):
        report.update(meta)
        cal.perf.run_file(engine, cal.perf.ROOT / "tests/fixtures/chinese_short.wav",
                          cal.perf.derive_preset("cn", {}), directory / "warmup", True, cuda, 0)
        for axis, key, variant, sample, media, parameters in jobs(plan, samples, args.validate):
            dest = directory / axis / key / variant
            overrides = dict(parameters)
            with overlap_trial(overrides.pop("overlap_ms", None)):
                row = cal.run_sample(engine, sample, media, {"overrides": overrides}, dest, cuda)
            row.update(axis=axis, variant=variant, effective=parameters)
            report["results"].append(row)
            cal.perf.write_json(target, report)
            print(model, axis, key, variant, f"{row['seconds']:.3f}s", flush=True)

    try:
        cal.session(args, model, collect)
        report["status"] = "completed"
    except BaseException:
        report["status"] = "failed"
        raise
    finally:
        cal.perf.write_json(target, report)


def main():
    cli = cal.parser()
    selection = cli.add_mutually_exclusive_group()
    selection.add_argument("--plan", type=Path)
    selection.add_argument("--vad", action="store_true")
    cli.add_argument("--validate", action="store_true")
    args = cli.parse_args()
    if args.validate and not args.plan:
        cli.error("Validation requires an explicit frozen plan")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", WHISPER_SUBTITLE_CACHE_DIR="off")
    samples = cal.load_corpora(args.corpus)
    plan = cal.read(args.plan) if args.plan else (vad_grid() if args.vad else grid())
    if args.ids:
        plan = {key: plan[key] for key in args.ids}
    list(jobs(plan, samples, args.validate))
    args.output_dir.mkdir(parents=True, exist_ok=False)
    for model in args.models:
        run(args, model, samples, plan)


if __name__ == "__main__":
    main()
