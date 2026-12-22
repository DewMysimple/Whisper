"""The performance runner's contracts, without a GPU or model downloads."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from tests.benchmark import run_qwen_performance as runner
from whisper_subtitle.domain.execution import HardwareInfo
from whisper_subtitle.domain.transcription import (
    InferenceTimings, TranscribedSegment, TranscribedWord, TranscriptionInfo,
)


MODEL = "qwen3-asr-1.7b"


@pytest.fixture
def fake_case(tmp_path, monkeypatch):
    calls = []
    hardware = HardwareInfo("cpu", "float32", False, None, None, 4)

    class Engine:
        model_name = MODEL

        def transcribe(self, path, **options):
            calls.append(options)
            times = InferenceTimings(
                stage_seconds={"first_generate_host": .4, "later_generate_host": .1,
                               "prepare_inputs": .2, "decode_generated": .01, "alignment": .3,
                               "retry_attempts": .05},
                generation_calls=2, token_retry_count=1,
            )
            words = (TranscribedWord(.25, 1.75, "你好"),) if options["word_timestamps"] else None
            return [TranscribedSegment(.25, 1.75, "你好", words)], TranscriptionInfo(3., "zh", inference_timings=times)

        def close(self):
            calls.append("closed")

    def load(h, location, model):
        assert h == hardware and model == MODEL
        calls.append("load")
        return Engine()

    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    monkeypatch.setattr(runner, "configure_runtime", lambda **kw: None)
    monkeypatch.setattr(runner, "hardware_detector", lambda _: SimpleNamespace(resolve=lambda e: hardware))
    monkeypatch.setattr(runner, "load_engine", load)
    args = SimpleNamespace(
        preset="cn2", overrides={"chunk_length": 20}, srt=True, model_dir=tmp_path,
        device="cpu", compute_type="auto", cpu_threads=None, device_index=0, warm_runs=3,
    )
    runner.run_case(args, tmp_path / "input.wav", MODEL, tmp_path)
    return json.loads((tmp_path / "case.json").read_text(encoding="utf8")), calls


def test_first_and_warm_runs_share_one_engine_and_measure_real_output_files(fake_case, tmp_path):
    row, calls = fake_case
    assert calls == ["load"] + [row["parameters"]] * 4 + ["closed"]
    assert row["parameters"]["word_timestamps"] and row["parameters"]["chunk_length"] == 20
    assert len(row["warm"]) == 3
    assert row["summary"]["outputs_consistent"] and row["summary"]["timeline_consistent"]
    assert row["summary"]["median"]["torch_peak_allocated_mib"] is None
    assert row["model_load"]["seconds"] >= 0
    for run in [row["first"], *row["warm"]]:
        assert run["rtf"] == run["seconds"] / 3
        assert run["first_segment_seconds"] is not None
        assert run["timing"]["engine"]["token_retry_count"] == 1
        assert run["asr_host_seconds"] == pytest.approx(.71)
        assert run["alignment_seconds"] == .3
        assert run["peak_rss_mib"] > 0
        assert run["timeline"]["cue_count"] == 1
        assert set(run["output_sha256"]) == {".txt", ".md", ".srt"}
    assert "你好" not in (tmp_path / "case.json").read_text(encoding="utf8")
    assert "你好" in (tmp_path / "warm-3/result.srt").read_text(encoding="utf8")


def test_no_srt_and_silence_do_not_fabricate_first_segment_or_alignment(tmp_path):
    def silent(path, **options):
        assert not options["word_timestamps"]
        return [], TranscriptionInfo(120, inference_timings=InferenceTimings())
    engine = SimpleNamespace(model_name=MODEL, transcribe=silent)
    run = runner.run_file(engine, tmp_path / "silence.wav", runner.derive_preset("cn", {}), tmp_path, False, None, 0)
    assert run["first_segment_seconds"] is None and run["alignment_seconds"] is None
    assert run["timeline"] is None and run["text_characters"] == 0
    assert set(run["output_sha256"]) == {".txt", ".md"}


def test_timeline_audit_handles_boundary_changes_and_invalid_cues():
    text = ("1\n00:00:00,010 --> 00:00:00,100\nhello\n\n"
            "2\n00:00:00,099 --> 00:00:00,099\nworld\n")
    evidence = runner.timeline(text, .098)
    assert evidence["overlap_count"] == evidence["invalid_duration_count"] == 1
    assert evidence["out_of_bounds_count"] == evidence["short_count"] == 2
    assert runner.timeline(text.replace("hello", "hi"), 1)["boundaries_sha256"] == evidence["boundaries_sha256"]
    assert runner.timeline("", 1)["first_start_ms"] is None
    with pytest.raises(ValueError):
        runner.timeline("1\nmalformed\nabc", 1)


def test_cuda_counters_are_reset_and_synchronized_on_selected_device():
    calls = []
    cuda = SimpleNamespace(
        synchronize=lambda i: calls.append(("sync", i)),
        reset_peak_memory_stats=lambda i: calls.append(("reset", i)),
        max_memory_allocated=lambda i: 4 * 1024**2,
        max_memory_reserved=lambda i: 8 * 1024**2,
    )
    with runner.measure(cuda, 1) as values:
        calls.append(("run", 1))
    assert calls == [("sync", 1), ("reset", 1), ("run", 1), ("sync", 1)]
    assert values["torch_peak_allocated_mib"] == 4
    assert values["torch_peak_reserved_mib"] == 8


def test_compare_detects_mismatches_and_uses_warm_median(fake_case, tmp_path):
    sample, _ = fake_case
    sample["input_sha256"] = "fixture"
    before = {
        "schema_version": 1, "status": "completed", "source": {}, "environment": {},
        "results": [sample], "checkpoints": {MODEL: {"weights": "fixed"}},
    }
    after = deepcopy(before)
    row = after["results"][0]
    for n, run in enumerate(row["warm"]):
        run["seconds"] = [1, 5, 2][n]
    row["warm"][0]["output_sha256"][".txt"] = "different"
    row["summary"] = runner.summarize(row["first"], row["warm"])
    sample["summary"]["median"]["seconds"] = 4
    for name, report in (("before", before), ("after", after)):
        runner.write_json(tmp_path / f"{name}.json", report)
    out = tmp_path / "compare"
    assert runner.main(["--compare", str(tmp_path / "before.json"), str(tmp_path / "after.json"),
                        "--output-dir", str(out)]) == 0
    pair = json.loads((out / "comparison.json").read_text(encoding="utf8"))["results"][0]
    assert pair["warm_speedup"] == 2 and pair["warm_median_delta"]["seconds"] == -2
    assert not pair["outputs_match"] and pair["timeline_matches"]
    row["parameters"]["chunk_length"] = 10
    after["checkpoints"][MODEL]["weights"] = "changed"
    pair = runner.compare_reports(before, after)["results"][0]
    assert pair["changed_conditions"] == ["parameters", "checkpoint"]
    assert not pair["comparable"] and pair["warm_speedup"] is None
    row["input_sha256"] = "other"
    with pytest.raises(ValueError, match="different models or input media"):
        runner.compare_reports(before, after)
    after["status"] = "failed"
    with pytest.raises(ValueError, match="completed"):
        runner.compare_reports(before, after)


def test_cli_rejects_invalid_run_counts_or_reusing_directory(tmp_path):
    args = ["--media", str(__file__), "--output-dir", str(tmp_path)]
    with pytest.raises(SystemExit):
        runner.main(args + ["--warm-runs", "0"])
    with pytest.raises(FileExistsError):
        runner.main(args)


@pytest.mark.parametrize("fail", [False, True])
def test_suite_isolates_pairs_and_never_reports_a_failed_child_as_complete(tmp_path, monkeypatch, fail):
    launches = []

    class Process:
        def __init__(self, target, args):
            assert target is runner.run_case
            _, self.media, self.model, self.directory = args

        def start(self):
            launches.append((self.media, self.model))
            self.exitcode = int(fail and len(launches) == 2)
            if not self.exitcode:
                runner.write_json(self.directory / "case.json", {"model_id": self.model})

        def join(self):
            assert self.exitcode is not None

    monkeypatch.setattr(runner.multiprocessing, "get_context", lambda _: SimpleNamespace(Process=Process))
    monkeypatch.setattr(runner, "environment", lambda: {})
    monkeypatch.setattr(runner, "provenance", lambda: {})
    monkeypatch.setattr(runner, "checkpoint_fingerprint", lambda *args: {})
    inputs = [tmp_path / "a.wav", tmp_path / "b.wav"]
    for media in inputs:
        media.write_bytes(media.name.encode())
    target = tmp_path / "report"
    args = ["--media", *map(str, inputs), "--output-dir", str(target)]
    if fail:
        with pytest.raises(RuntimeError, match="failed"):
            runner.main(args)
    else:
        runner.main(args)
        assert launches == [(media, model) for model in runner.SUPPORTED_MODEL_IDS for media in inputs]
    report = json.loads((target / "report.json").read_text(encoding="utf8"))
    assert report["status"] == ("failed" if fail else "completed")
    assert len(report["results"]) == len(launches) - int(fail)
    assert report["results"][0]["input_sha256"] == runner.digest(inputs[0])


@pytest.mark.parametrize("blocked", [2, 10])
def test_busy_windows_report_keeps_previous_snapshot(monkeypatch, tmp_path, blocked):
    destination = tmp_path / "results.json"
    runner.write_json(destination, {"status": "before"})
    waits = []
    original = type(destination).replace
    monkeypatch.setattr(runner, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(runner, "time", SimpleNamespace(sleep=waits.append))

    def replace(source, target):
        assert json.loads(destination.read_text(encoding="utf8"))["status"] == "before"
        if len(waits) < blocked:
            raise PermissionError("busy")
        return original(source, target)

    monkeypatch.setattr(type(destination), "replace", replace)
    if blocked < 6:
        runner.write_json(destination, {"status": "after"})
        assert json.loads(destination.read_text(encoding="utf8"))["status"] == "after"
        assert len(waits) == blocked
    else:
        with pytest.raises(PermissionError):
            runner.write_json(destination, {"status": "after"})
        assert json.loads(destination.read_text(encoding="utf8"))["status"] == "before"
        assert len(waits) == 5
