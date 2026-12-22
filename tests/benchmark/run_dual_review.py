"""Offline feasibility only. Compare one ASR with two resident ASRs sharing alignment.

The default experiment runs both full transcripts. The challenger may change
a whole result only by covering more distinct supplied terms. A second,
separate experiment uses the smaller model only for local confirmation.
Neither selection function sees the reference. Never used by the application.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import asdict
import os
from unittest.mock import patch

from tests.benchmark import run_calibration as cal
from tests.benchmark.quality_metrics import _mixed_units
from whisper_subtitle.domain.quality import audit_and_terms

PRIMARY = "qwen3-asr-1.7b"
CHALLENGER = "qwen3-asr-0.6b"


def choose(terms, first, second):
    """Require strictly more distinct supplied terms without losing any hits."""
    a, b = [set(audit_and_terms(terms, text)[1]) for text in (first, second)]
    return "second" if a < b else "first"


def compare(directory, rows, terms):
    first, second = [(directory / key / "result.txt").read_text(encoding="utf8")
                     for key in ("first", "second")]
    key = choose(terms, first, second)
    return {
        "selected": key, "disagree": _mixed_units(first) != _mixed_units(second),
        "selected_edits": rows[key]["txt"]["mixed_edit_count"],
        "both_seconds": rows["first"]["seconds"] + rows["second"]["seconds"],
    }


def run(args, samples):
    perf = cal.perf
    cuda = cal.load_torch().cuda
    location = perf.configure_runtime(model_dir=args.model_dir)
    root = args.output_dir
    report = {"status": "running", "source": perf.provenance(), "environment": perf.environment(),
              "models": {}, "results": []}
    target = root / "report.json"
    warmup = perf.ROOT / "tests/fixtures/chinese_short.wav"
    with ExitStack() as stack:
        def load(model, shared=None):
            hw = perf.hardware_detector(model).resolve({
                "device": "cuda", "device_index": 0, "compute_type": "auto",
            })
            if hw.device != "cuda" or hw.device_index != 0:
                raise RuntimeError("This study requires the same GPU for both models")
            with perf.measure(cuda, 0) as loading:
                engine = perf.load_engine(hw, location, model)
                stack.callback(engine.close)
                if shared is not None:
                    engine.reuse_alignment(shared)
            warm = perf.run_file(engine, warmup, perf.derive_preset("cn", {}, model_id=model),
                                 root / model / "warmup", True, cuda, 0)
            report["models"][model] = {
                "device": asdict(hw), "load": loading, "warmup": warm,
                "checkpoint": perf.checkpoint_fingerprint(args.model_dir, model),
            }
            perf.write_json(target, report)
            return engine

        first = load(PRIMARY)
        shared = first.shared_alignment(CHALLENGER)
        if shared is None:
            raise RuntimeError("No compatible alignment")
        second = load(CHALLENGER, shared)
        if second.shared_alignment(PRIMARY).model is not shared.model:
            raise RuntimeError("The two backends must share the same forced aligner")
        report["shared_alignment"] = True
        for i, (key, (sample, media)) in enumerate(samples.items()):
            dest = root / key
            rows = {}
            pair = [("first", first), ("second", second)]
            if i % 2:
                pair.reverse()
            for label, engine in pair:
                rows[label] = cal.run_sample(engine, sample, media, {"glossary": True}, dest / label, cuda)
            terms = rows["first"]["parameters"]["hotwords"]
            selection = compare(dest, rows, terms)
            # Same term and time gates. Only the local reread switches models.
            # Smart review does not invent terms or use reference labels.
            with patch.object(first, "_listen_local", second._listen_local):
                profile = {"glossary": True, "overrides": {"recognition_profile": "smart"}}
                rows["local"] = cal.run_sample(first, sample, media, profile, dest / "local", cuda)
            report["results"].append({"id": key, "split": sample["split"], **selection, "cases": rows})
            perf.write_json(target, report)
            print(key, selection["selected"], [rows[k]["txt"]["mixed_edit_count"]
                  for k in ("first", "second", "local")], flush=True)
    report["status"] = "completed"
    perf.write_json(target, report)


if __name__ == "__main__":
    parser = cal.parser()
    args = parser.parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", WHISPER_SUBTITLE_CACHE_DIR="off")
    inputs = cal.select(cal.load_corpora(args.corpus), args.ids, "all")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    run(args, inputs)
