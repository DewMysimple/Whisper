"""Compare the same cut with review off/on, then run labelled fault injections.

Injected faults affect one ASR hypothesis after recognition and alignment. They
never edit PCM, reference text, model weights or the review recognizer. Results
must be reported separately from naturally occurring recognition errors.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from difflib import SequenceMatcher
import os
from unittest.mock import patch

from tests.benchmark import run_calibration as cal
from tests.benchmark.quality_metrics import _mixed_units
from tests.benchmark.run_calibration_grid import overlap_trial


@contextmanager
def omit_one(side):
    """Simulate a lost word after ordinary overlap handling, before optional review."""
    from whisper_subtitle.infrastructure.qwen_trace import WindowRecorder
    original = WindowRecorder.observe
    log = {}

    def observe(recorder, raw, resolved):
        window = original(recorder, raw, resolved)
        chosen = raw.end == 5 if side == "left" else raw.start < 5 < raw.end
        if not log and chosen and resolved and len(resolved.words or ()) > 3:
            words = resolved.words
            word = words[-1 if side == "left" else 0]
            log.update(removed=word.word, start=word.start, end=word.end)
            remaining = words[:-1] if side == "left" else words[1:]
            damaged = replace(resolved, words=remaining, text="".join(w.word for w in remaining).strip())
            return replace(window, resolved=damaged)
        return window

    if side not in ("left", "right"):
        raise ValueError("Select one edge to omit")
    with patch.object(WindowRecorder, "observe", observe):
        yield log


def attribution(before, damaged, repaired):
    """A repair must restore exactly the lost unit and preserve the rest."""
    a, b, c = map(_mixed_units, (before, damaged, repaired))
    changes = [op for op in SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op[0] != "equal"]
    dropped = (len(changes) == 1 and changes[0][0] == "delete"
               and changes[0][2] - changes[0][1] == 1)
    return {"single_deletion": dropped, "restored": dropped and a == c,
            "other_change": c != b and a != c}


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
            item = {"sample_id": key, "split": sample["split"], "cases": {}}
            report["results"].append(item)

            def transcribe(name, profile, overlap=None):
                dest = directory / key / name
                with overlap_trial(overlap):
                    row = cal.run_sample(engine, sample, media, {"overrides": {"recognition_profile": profile}},
                                         dest, cuda)
                row["trial_overlap_ms"] = overlap
                item["cases"][name] = row
                s = row["timing"]["engine"]
                print(model, key, name, row["txt"]["mixed_edit_count"], s.get("boundary_reviews"),
                      s.get("boundary_repairs"), s.get("boundary_failures"), flush=True)
                return (dest / "result.txt").read_text(encoding="utf8")

            before = transcribe("standard", "standard")
            transcribe("precision", "precision")
            trial_ms = 120 if model == "qwen3-asr-1.7b" else 480
            if args.compare_overlap:
                transcribe("overlap", "standard", trial_ms)
            if key in ("cut-en", "cut-zh"):
                # In Chinese, 240 ms already introduced an extra unit in this
                # experiment. Isolate a single loss on the cleaner trial input.
                ms = trial_ms if key == "cut-zh" else None
                if ms is not None:
                    before = transcribe("injection-control", "standard", ms)
                item["injected"] = {}
                for side in ("left", "right"):
                    with omit_one(side) as a:
                        damaged = transcribe("damaged-" + side, "standard", ms)
                    with omit_one(side) as b:
                        restored = transcribe("restored-" + side, "precision", ms)
                    if not a or a != b:
                        raise ValueError("The interventions must be identical")
                    item["injected"][side] = {**a, **attribution(before, damaged, restored)}
            cal.perf.write_json(target, report)

    try:
        cal.session(args, model, collect)
        report["status"] = "completed"
    except BaseException:
        report["status"] = "failed"
        raise
    finally:
        cal.perf.write_json(target, report)


if __name__ == "__main__":
    cli = cal.parser()
    cli.add_argument("--compare-overlap", action="store_true")
    args = cli.parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", WHISPER_SUBTITLE_CACHE_DIR="off")
    samples = cal.select(cal.load_corpora(args.corpus), args.ids, "all")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    for model in args.models:
        run(args, samples, model)
