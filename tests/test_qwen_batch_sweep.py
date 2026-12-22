"""Offline tests of the batch sweep, including production output and timing collection."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tests.benchmark import run_qwen_batch_sweep as sweep
from whisper_subtitle.domain.execution import HardwareInfo
from whisper_subtitle.domain.transcription import (
    InferenceTimings, TranscribedSegment, TranscribedWord, TranscriptionInfo,
)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    model = "qwen3-asr-0.6b"
    media = tmp_path / "private-audio.wav"
    media.write_bytes(b"fixed sample")
    output = tmp_path / "new"
    actions = []
    cuda = SimpleNamespace(
        synchronize=lambda i: actions.append(("sync", i)),
        reset_peak_memory_stats=lambda i: actions.append(("reset", i)),
        max_memory_allocated=lambda i: 7 * 1024**2,
        max_memory_reserved=lambda i: 11 * 1024**2,
    )
    hw = HardwareInfo("cuda", "float16", True, "mock", "mock", 0, 1)

    class Engine:
        model_name = model
        _batch_size_override = None

        def transcribe(self, path, **opts):
            size = self._batch_size_override
            assert opts["word_timestamps"] and "batch_size" not in opts
            actions.append(("run", size))
            actual = size or 4
            timings = InferenceTimings(
                generation_calls=8 // actual, window_count=8,
                batch_calls=0 if actual == 1 else 8 // actual,
                batch_sizes={} if actual == 1 else {str(actual): 8 // actual},
                batch_fallbacks=int(size == 8), batch_prompt_retries=int(size == 4),
            )
            start = .6 if size == 4 else .25
            text = "另外一句" if size == 2 else "我们开始"
            words = (TranscribedWord(start, 1.8, text),)
            return [TranscribedSegment(start, 1.8, text, words)], TranscriptionInfo(
                3., "zh", inference_timings=timings,
            )

        def close(self):
            actions.append(("close", None))

    engine = Engine()

    def load(hardware, location, name):
        assert (hardware, location, name) == (hw, tmp_path, model)
        actions.append(("load", name))
        return engine

    perf = sweep.perf
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    monkeypatch.setattr(perf, "environment", lambda: {})
    monkeypatch.setattr(perf, "provenance", lambda: {})
    monkeypatch.setattr(perf, "checkpoint_fingerprint", lambda *args: {model: {}})
    monkeypatch.setattr(perf, "configure_runtime", lambda model_dir: model_dir)
    monkeypatch.setattr(perf, "hardware_detector", lambda _: SimpleNamespace(resolve=lambda _: hw))
    monkeypatch.setattr(perf, "load_engine", load)
    monkeypatch.setattr(sweep, "load_torch", lambda: SimpleNamespace(cuda=cuda))
    args = ["--model-id", model, "--model-dir", str(tmp_path), "--device-index", "1",
            "--output-dir", str(output), "--preset", "cn2", "--media", str(media)]
    return SimpleNamespace(args=args, actions=actions, engine=engine, output=output, media=media)


def test_interleaves_warm_measurements_and_separates_text_from_boundary_changes(fake, tmp_path):
    second = tmp_path / "second.wav"
    second.write_bytes(b"second")
    assert sweep.main(fake.args + [str(second), "--runs", "2", "--batch-sizes", "1", "2", "4", "8", "auto"]) == 0
    raw = (fake.output / "report.json").read_text(encoding="utf8")
    assert "我们开始" not in raw and fake.media.name not in raw
    report = json.loads(raw)
    assert report["status"] == "completed"
    expected = [1, 1, 2, 4, 8, None, None, 8, 4, 2, 1]
    assert [n for action, n in fake.actions if action == "run"] == expected * 2
    assert sum(action == "load" for action, _ in fake.actions) == 1
    assert fake.actions[-1] == ("close", None)
    assert fake.actions.count(("reset", 1)) == 23
    assert fake.actions.count(("sync", 1)) == 46
    for media, case in zip((fake.media, second), report["results"], strict=True):
        assert case["input_sha256"] == sweep.perf.digest(media)
        assert case["warmup"]["batch_size"] == 1
        assert len(case["runs"]) == 10
        for run in case["runs"]:
            directory = fake.output / case["directory"] / run["directory"]
            assert run["output_sha256"] == {
                ext: sweep.perf.digest(directory / ("result" + ext)) for ext in (".txt", ".md", ".srt")
            }
        serial, two, four, eight, auto = case["summary"]
        assert serial["speedup_vs_serial"] == 1
        assert two["timeline_matches_serial"] and not two["text_matches_serial"]
        assert not two["normalized_text_matches_serial"] and auto["normalized_text_matches_serial"]
        assert four["text_matches_serial"] and not four["timeline_matches_serial"]
        assert four["batch_prompt_retries"] == 2
        assert eight["batch_fallbacks"] == 2
        assert auto["actual_batch_sizes"] == {"4": 4}
        assert auto["median"]["generation_calls"] == 2
        assert auto["peak_allocated_mib"] == 7 and auto["peak_reserved_mib"] == 11
        assert auto["outputs_match_serial"] and auto["overlap_count"] == 0

    rows = case["runs"][:3]
    for row, seconds in zip(rows, [6., 3., 2.], strict=True):
        row["seconds"] = seconds
    rows[2]["timeline"]["overlap_count"] = 2
    _, two, four = sweep.summarize(rows, (1, 2, 4))
    assert two["speedup_vs_serial"] == 2
    assert four["speedup_vs_serial"] == 3 and four["overlap_count"] == 2
    assert sweep.summarize(rows[1:], (2,))[0]["speedup_vs_serial"] is None


def test_preserves_partial_results_and_closes_engine_after_failure(fake, monkeypatch):
    original = fake.engine.transcribe

    def transcribe(*args, **options):
        if fake.engine._batch_size_override == 4:
            state = json.loads((fake.output / "report.json").read_text(encoding="utf8"))
            assert state["status"] == "running" and len(state["results"][0]["runs"]) == 1
            raise RuntimeError("private failure")
        return original(*args, **options)

    monkeypatch.setattr(fake.engine, "transcribe", transcribe)
    with pytest.raises(RuntimeError, match="private failure"):
        sweep.main(fake.args + ["--batch-sizes", "2,4,auto"])
    report = json.loads((fake.output / "report.json").read_text(encoding="utf8"))
    assert report["status"] == "failed" and report["error_type"] == "RuntimeError"
    assert "private failure" not in str(report)
    assert fake.actions[-1] == ("close", None)


def test_rejects_input_changes_and_refuses_to_reuse_results(fake, monkeypatch):
    original = fake.engine.transcribe

    def transcribe(*args, **options):
        fake.media.write_bytes(b"edited input")
        return original(*args, **options)

    monkeypatch.setattr(fake.engine, "transcribe", transcribe)
    with pytest.raises(RuntimeError, match="Input media changed"):
        sweep.main(fake.args + ["--runs", "1", "--batch-sizes", "auto"])
    with pytest.raises(FileExistsError):
        sweep.main(fake.args)
    assert json.loads((fake.output / "report.json").read_text(encoding="utf8"))["status"] == "failed"


@pytest.mark.parametrize("extra", [["--runs", "0"], ["--batch-sizes", "3"], ["--batch-sizes", "1,1"]])
def test_invalid_configuration_never_loads_the_model(fake, extra):
    with pytest.raises(SystemExit):
        sweep.main(fake.args + extra)
    assert not fake.actions and not fake.output.exists()
