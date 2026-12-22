"""Runtime tests for the persistent headless Worker."""

from __future__ import annotations

import threading
import time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from whisper_subtitle.domain.execution import HardwareInfo
from whisper_subtitle.protocol import (
    CommandMessage,
    CommandMethod,
    ErrorCode,
    EventCode,
    EventMessage,
    TaskStage,
    validate_task_event_sequence,
)
from whisper_subtitle.worker.runtime import (
    ModelCache,
    WorkerCommandError,
    WorkerRuntime,
    expand_input_sources,
)


def output_policy(*, mode="compatibility", root=None, conflict="overwrite"):
    policy = {
        "mode": mode,
        "txt": {"enabled": True},
        "markdown": {"enabled": False},
        "preserve_source_txt": True,
        "conflict_policy": conflict,
    }
    if root is not None:
        policy["root_directory"] = str(root)
    return policy


def start_command(
    request_id,
    *paths,
    overrides=None,
    policy=None,
    model_id=None,
    preset_id="en_v1",
    execution=None,
):
    params = {
        "inputs": [
            {"path": str(path), "kind": "file", "origin": "dialog"}
            for path in paths
        ],
        "profile": {
            "base_preset_id": preset_id,
            "overrides": overrides or {},
        },
        "output": policy or output_policy(),
    }
    if model_id is not None:
        params["model_id"] = model_id
    if execution is not None:
        params["execution"] = execution
    return CommandMessage(
        request_id,
        CommandMethod.TRANSCRIPTION_START,
        params,
    )


def make_media(directory: Path, name: str) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fixture")
    return path


class FakeEngine:
    def __init__(self, *, started=None, release=None, fail_calls=(), texts=None):
        self.started = started
        self.release = release
        self.fail_calls = set(fail_calls)
        self.texts = texts or ("worker transcript.",)
        self.calls = []

    def transcribe(self, media_path, **options):
        self.calls.append((Path(media_path), options))
        call_number = len(self.calls)
        if call_number in self.fail_calls:
            raise RuntimeError(f"inference failure {call_number}")

        def segments():
            if self.started is not None:
                self.started.set()
            if self.release is not None:
                assert self.release.wait(3), "test did not release fake inference"
            for index, text in enumerate(self.texts):
                yield SimpleNamespace(
                    text=text,
                    start=float(index),
                    end=float(index) + 1.0,
                )

        info = SimpleNamespace(language="en", language_probability=0.99)
        return segments(), info


def hardware():
    return HardwareInfo(
        device="cuda",
        compute_type="float16",
        cuda_available=True,
        gpu_name="Test GPU",
        cuda_version="driver 555.0",
        cpu_threads=0,
    )


def make_runtime(events, engine, load_calls, task_ids):
    def load(_hardware, _location, model_id):
        load_calls.append(model_id)
        return engine

    ids = iter(task_ids)
    return WorkerRuntime(
        events.append,
        environment_checker=lambda: [],
        runtime_configurer=lambda: SimpleNamespace(),
        hardware_detector=hardware,
        engine_loader=load,
        media_duration_probe=lambda _path: (True, 12.5, None),
        idle_timeout_seconds=60,
        task_id_factory=lambda: next(ids),
    )


def task_events(events, task_id):
    return [
        event
        for event in events
        if isinstance(event, EventMessage)
        and event.task_id == task_id
        and event.event.value.startswith("task.")
    ]


def test_partial_format_failure_reports_successful_paths_and_failure_reason(tmp_path, monkeypatch):
    from whisper_subtitle.infrastructure import output_store
    media = make_media(tmp_path, "one.wav")
    events = []
    original = output_store.atomic_write_text
    def write(path, content):
        if path.suffix == ".md":
            raise PermissionError("disk denied")
        return original(path, content)
    monkeypatch.setattr(output_store, "atomic_write_text", write)
    runtime = make_runtime(events, FakeEngine(), [], ["partial"])
    policy = {**output_policy(mode="source"), "markdown": {"enabled": True}, "preserve_source_txt": False}
    try:
        runtime.handle_command(start_command("req", media, policy=policy))
        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)
    sequence = task_events(events, "partial")
    validate_task_event_sequence(sequence)
    finished = sequence[-1]
    assert finished.data["failure_count"] == 1
    assert finished.data["success_count"] == 0
    assert tuple(finished.data["outputs"]) == (str(media.with_suffix(".txt")),)
    failed = next(e for e in sequence if e.data.get("media_status") == "failed")
    assert "disk denied" in failed.message and ".md" in failed.message
    assert tuple(failed.data["output_paths"]) == (str(media.with_suffix(".txt")),)


def test_progress_boundary_normalizes_third_party_numeric_scalars():
    events = []
    runtime = WorkerRuntime(events.append, environment_checker=lambda: [])
    task = SimpleNamespace(task_id="task-scalars", started_at_monotonic=None)
    try:
        runtime._emit_progress(
            task,
            TaskStage.TRANSCRIPTION_RUNNING,
            1,
            1,
            media_progress_percent=Decimal("42.125"),
            media_elapsed_seconds=Decimal("3.4567"),
        )
    finally:
        assert runtime.close(timeout=3)

    event = next(item for item in events if isinstance(item, EventMessage))
    assert type(event.data["media_progress_percent"]) is float
    assert event.data["media_progress_percent"] == 42.12
    assert type(event.data["media_elapsed_seconds"]) is float
    assert event.data["media_elapsed_seconds"] == 3.457


def test_consecutive_tasks_reuse_one_model_and_keep_valid_lifecycles(tmp_path):
    first = make_media(tmp_path, "first.wav")
    second = make_media(tmp_path, "second.wav")
    events = []
    engine = FakeEngine()
    load_calls = []
    runtime = make_runtime(events, engine, load_calls, ["task-1", "task-2"])
    try:
        runtime.handle_command(start_command("req-1", first, overrides={"chunk_length": 7}))
        runtime.handle_command(start_command("req-2", second))

        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)

    assert load_calls == ["qwen3-asr-1.7b"]
    assert len(engine.calls) == 2
    assert engine.calls[0][1]["chunk_length"] == 7
    assert (tmp_path / "Text" / "first.txt").read_text(encoding="utf-8") == (
        "Worker transcript.\n"
    )
    assert (tmp_path / "Text" / "second.txt").is_file()
    for task_id in ("task-1", "task-2"):
        sequence = task_events(events, task_id)
        validate_task_event_sequence(sequence)
        output_progress = next(
            event
            for event in sequence
            if event.event is EventCode.TASK_PROGRESS
            and event.data.get("media_status") == "completed"
        )
        expected_name = "first.txt" if task_id == "task-1" else "second.txt"
        assert output_progress.data["output_paths"] == (
            str(tmp_path / "Text" / expected_name),
        )


def test_queued_recognition_profile_follows_task_and_preserves_legacy_default(tmp_path):
    events, loads = [], []
    engine = FakeEngine()
    profiles = ("precision", None, "smart", "standard")
    ids = [f"task-{i}" for i in range(len(profiles))]
    runtime = make_runtime(events, engine, loads, ids)
    try:
        for i, profile in enumerate(profiles):
            media = make_media(tmp_path, f"file-{i}.wav")
            overrides = {} if profile is None else {"recognition_profile": profile}
            runtime.handle_command(start_command(f"req-{i}", media, overrides=overrides))
        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)

    assert loads == ["qwen3-asr-1.7b"]
    for task_id, profile, (_, options) in zip(ids, profiles, engine.calls, strict=True):
        sequence = task_events(events, task_id)
        validate_task_event_sequence(sequence)
        queued = next(event.data for event in sequence if event.event is EventCode.TASK_QUEUED)
        assert queued["recognition_strategy"] == "stable_primary"
        assert "recognition_profile" not in queued
        expected = None if profile in (None, "standard") else profile
        assert queued["effective_parameters"].get("recognition_profile") == expected
        assert options.get("recognition_profile") == expected
    assert engine.calls[1][1] == engine.calls[3][1]


@pytest.mark.parametrize("preset_id", ["cn2", "en_v2"])
def test_anti_hallucination_preset_identity_survives_queue_and_output(
    tmp_path, preset_id
):
    media = make_media(tmp_path, f"{preset_id}.wav")
    events = []
    source = "don't couldn't doesn't can't won't it's I'm I'll you're we're John's."
    engine = FakeEngine(texts=(source,))
    runtime = make_runtime(events, engine, [], [f"task-{preset_id}"])
    try:
        runtime.handle_command(
            start_command(f"req-{preset_id}", media, preset_id=preset_id)
        )
        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)

    assert engine.calls[0][1]["language"] is None
    assert engine.calls[0][1]["max_new_tokens"] == 440
    assert "temperature" not in engine.calls[0][1]
    output = (tmp_path / "Text" / f"{preset_id}.txt").read_text(encoding="utf-8")
    assert ",\n        \"'\": " not in output
    folded = output.casefold()
    contractions = (
        "don't",
        "couldn't",
        "doesn't",
        "can't",
        "won't",
        "it's",
        "I'm",
        "I'll",
        "you're",
        "we're",
        "John's",
    )
    assert all(token.casefold() in folded for token in contractions)
    validate_task_event_sequence(task_events(events, f"task-{preset_id}"))


def test_mixed_model_queue_freezes_each_task_without_interrupting_active_work(tmp_path):
    first = make_media(tmp_path, "first-model.wav")
    second = make_media(tmp_path, "second-model.wav")
    started = threading.Event()
    release = threading.Event()
    events = []
    load_calls = []
    runtime = make_runtime(
        events,
        FakeEngine(started=started, release=release),
        load_calls,
        ["task-primary", "task-light"],
    )
    try:
        runtime.handle_command(
            start_command("req-primary", first, model_id="qwen3-asr-1.7b")
        )
        assert started.wait(3)
        runtime.handle_command(start_command("req-light", second, model_id="qwen3-asr-0.6b"))
        release.set()
        assert runtime.wait_until_idle()
    finally:
        release.set()
        assert runtime.close(timeout=3)

    assert load_calls == ["qwen3-asr-1.7b", "qwen3-asr-0.6b"]
    queued_events = [
        event
        for event in events
        if isinstance(event, EventMessage) and event.event is EventCode.TASK_QUEUED
    ]
    assert [event.data["model_id"] for event in queued_events] == [
        "qwen3-asr-1.7b",
        "qwen3-asr-0.6b",
    ]


def test_queued_tasks_freeze_automatically_resolved_hardware(tmp_path):
    first = make_media(tmp_path, "first-hardware.wav")
    second = make_media(tmp_path, "second-hardware.wav")
    events = []
    engine = FakeEngine()
    detected = []
    loaded = []

    resolved = iter(
        [
            HardwareInfo(
                device="cuda",
                compute_type="float16",
                cuda_available=True,
                gpu_name="Test GPU",
                cuda_version="driver 555.0",
                cpu_threads=0,
            ),
            HardwareInfo(
                device="cpu",
                compute_type="float32",
                cuda_available=False,
                gpu_name=None,
                cuda_version=None,
                cpu_threads=4,
            ),
        ]
    )

    def detect():
        hardware = next(resolved)
        detected.append(hardware)
        return hardware

    def load(resolved_hardware, _location, model_id):
        loaded.append((model_id, resolved_hardware.device, resolved_hardware.compute_type))
        return engine

    runtime = WorkerRuntime(
        events.append,
        environment_checker=lambda: [],
        runtime_configurer=lambda: SimpleNamespace(),
        hardware_detector=detect,
        engine_loader=load,
        media_duration_probe=lambda _path: (True, 12.5, None),
        idle_timeout_seconds=60,
        task_id_factory=iter(["task-cuda", "task-cpu"]).__next__,
    )
    try:
        runtime.handle_command(start_command("req-cuda", first))
        runtime.handle_command(start_command("req-cpu", second))
        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)

    assert loaded == [
        ("qwen3-asr-1.7b", "cuda", "float16"),
        ("qwen3-asr-1.7b", "cpu", "float32"),
    ]
    queued_events = [
        event
        for event in events
        if isinstance(event, EventMessage) and event.event is EventCode.TASK_QUEUED
    ]
    assert [dict(event.data["hardware"]) for event in queued_events] == [
        {
            "device": "cuda",
            "device_index": 0,
            "compute_type": "float16",
            "cpu_threads": 0,
        },
        {
            "device": "cpu",
            "device_index": 0,
            "compute_type": "float32",
            "cpu_threads": 4,
        },
    ]
    assert detected == [
        HardwareInfo(
            device="cuda",
            compute_type="float16",
            cuda_available=True,
            gpu_name="Test GPU",
            cuda_version="driver 555.0",
            cpu_threads=0,
        ),
        HardwareInfo(
            device="cpu",
            compute_type="float32",
            cuda_available=False,
            gpu_name=None,
            cuda_version=None,
            cpu_threads=4,
        ),
    ]


def test_system_metrics_returns_read_only_machine_snapshot():
    events = []
    runtime = WorkerRuntime(
        events.append,
        environment_checker=lambda: [],
        performance_sampler=lambda: {
            "timestamp_ms": 1234,
            "cpu_percent": 25.0,
            "memory_percent": 40.0,
            "memory_used_gib": 12.0,
            "memory_total_gib": 32.0,
            "memory_available_gib": 20.0,
            "worker_rss_gib": 0.2,
            "gpu_percent": 70.0,
            "vram_used_gib": 8.0,
            "vram_total_gib": 16.0,
            "gpu_name": "Test GPU",
        },
    )
    try:
        runtime.handle_command(
            CommandMessage("req-metrics", CommandMethod.SYSTEM_METRICS, {})
        )
    finally:
        assert runtime.close(timeout=3)

    completed = next(
        event
        for event in events
        if isinstance(event, EventMessage)
        and event.event is EventCode.COMMAND_COMPLETED
    )
    assert completed.data["method"] == "system.metrics"
    assert completed.data["result"]["gpu_percent"] == 70.0
    assert completed.data["result"]["memory_available_gib"] == 20.0


def test_explicit_execution_freezes_queue_and_reuses_only_identical_constructor_settings(tmp_path):
    from whisper_subtitle.infrastructure.torch_hardware import TorchHardwareDetector
    from tests.test_qwen_backend import torch_stub

    started = threading.Event()
    release = threading.Event()
    events = []
    resolved = []
    constructed = []
    fake_model = FakeEngine(started=started, release=release)
    detector = TorchHardwareDetector(torch_stub)

    def resolve(settings):
        resolved.append(dict(settings))
        return detector.resolve(settings)

    def load(selected, location, model_id):
        constructed.append(dict(device=selected.device, device_index=selected.device_index,
                                compute_type=selected.compute_type, cpu_threads=selected.cpu_threads))
        return fake_model

    runtime = WorkerRuntime(
        events.append,
        environment_checker=lambda: [],
        runtime_configurer=lambda: SimpleNamespace(require_model=lambda _model: tmp_path),
        hardware_resolver=resolve,
        engine_loader=load,
        media_duration_probe=lambda _path: (True, 12.5, None),
        task_id_factory=iter(["task-gpu", "task-reuse", "task-bfloat16", "task-cpu"]).__next__,
    )
    settings_list = [
        {"device": "cuda", "compute_type": "float16", "cpu_threads": 2},
        {"device": "cuda", "compute_type": "float16", "cpu_threads": 2},
        {"device": "cuda", "compute_type": "bfloat16", "cpu_threads": 2},
        {"device": "cpu", "compute_type": "float32", "cpu_threads": 0},
    ]
    originals = [dict(settings) for settings in settings_list]
    try:
        for index, settings in enumerate(settings_list):
            runtime.handle_command(start_command(
                f"req-{index}", make_media(tmp_path, f"hardware-{index}.wav"), execution=settings,
            ))
            if index == 0:
                assert started.wait(3)
            settings["cpu_threads"] = 128
        assert len(resolved) == 4
        release.set()
        assert runtime.wait_until_idle()
    finally:
        release.set()
        assert runtime.close(timeout=3)

    assert resolved == originals
    assert constructed == [
        {"device": "cuda", "device_index": 0, "compute_type": "float16", "cpu_threads": 2},
        {"device": "cuda", "device_index": 0, "compute_type": "bfloat16", "cpu_threads": 2},
        {"device": "cpu", "device_index": 0, "compute_type": "float32", "cpu_threads": 0},
    ]
    queued_events = [event for event in events if isinstance(event, EventMessage) and event.event is EventCode.TASK_QUEUED]
    assert [dict(event.data["hardware"]) for event in queued_events] == [
        {**settings, "device_index": 0} for settings in originals
    ]
    assert all((tmp_path / "Text" / f"hardware-{index}.txt").is_file() for index in range(4))


def test_unsupported_execution_fails_before_queue_or_model_loading(tmp_path):
    from whisper_subtitle.infrastructure.torch_hardware import TorchHardwareDetector

    events = []
    detector = TorchHardwareDetector(lambda: SimpleNamespace(cuda=SimpleNamespace(device_count=lambda: 0)))
    runtime = WorkerRuntime(
        events.append,
        environment_checker=lambda: [],
        hardware_resolver=detector.resolve,
        media_duration_probe=lambda _path: (True, 12.5, None),
    )
    try:
        with pytest.raises(WorkerCommandError, match="CUDA device 0 is unavailable") as failure:
            runtime.handle_command(start_command(
                "req-cuda", make_media(tmp_path, "unavailable.wav"), execution={"device": "cuda"},
            ))
        assert failure.value.code is ErrorCode.MODEL_LOAD_FAILED
        assert events == []
    finally:
        assert runtime.close(timeout=3)


@pytest.mark.parametrize("fails", [False, True])
def test_environment_capabilities_are_optional_and_failure_preserves_environment_result(fails):
    events = []
    capabilities = {"cpu_threads": 16, "devices": [{"device": "cpu", "device_index": 0, "name": "CPU", "compute_types": ["float32"]}]}

    def probe():
        if fails:
            raise RuntimeError("PyTorch capability probe failed")
        return capabilities

    runtime = WorkerRuntime(events.append, environment_checker=lambda: [], hardware_capabilities_probe=probe)
    try:
        runtime.handle_command(CommandMessage("req-environment", CommandMethod.SYSTEM_ENVIRONMENT, {}))
    finally:
        assert runtime.close(timeout=3)
    result = events[0].data["result"]
    assert result["available"] is True
    assert result["errors"] == ()
    if fails:
        assert "hardware_capabilities" not in result
        assert result["hardware_error"] == "PyTorch capability probe failed"
    else:
        assert result["hardware_capabilities"]["cpu_threads"] == 16
        assert result["hardware_capabilities"]["devices"][0]["compute_types"] == ("float32",)


def test_media_inspect_uses_metadata_cache_and_returns_unknown_duration(tmp_path):
    media = make_media(tmp_path, "duration.mp4")
    events = []
    calls = []

    def probe(path):
        calls.append(path)
        return True, None, None

    runtime = WorkerRuntime(
        events.append,
        environment_checker=lambda: [],
        media_duration_probe=probe,
    )
    try:
        for request_id in ("req-inspect-1", "req-inspect-2"):
            runtime.handle_command(
                CommandMessage(
                    request_id,
                    CommandMethod.MEDIA_INSPECT,
                    {"paths": [str(media)]},
                )
            )
    finally:
        assert runtime.close(timeout=3)

    completed = [
        event
        for event in events
        if isinstance(event, EventMessage)
        and event.event is EventCode.COMMAND_COMPLETED
        and event.data["method"] == CommandMethod.MEDIA_INSPECT.value
    ]
    assert len(completed) == 2
    assert calls == [media.resolve()]
    assert completed[0].data["result"]["items"][0]["readable"] is True
    assert completed[0].data["result"]["items"][0]["duration_seconds"] is None


def test_v1_model_commands_load_and_unload_with_automatic_hardware():
    events = []
    load_calls = []
    runtime = make_runtime(events, FakeEngine(), load_calls, [])
    try:
        runtime.handle_command(
            CommandMessage(
                "req-model-load",
                CommandMethod.MODEL_LOAD,
                {"model_id": "qwen3-asr-1.7b"},
            )
        )
        assert runtime.model_cache.loaded
        runtime.handle_command(
            CommandMessage("req-model-unload", CommandMethod.MODEL_UNLOAD, {})
        )
        assert not runtime.model_cache.loaded
    finally:
        assert runtime.close(timeout=3)

    assert load_calls == ["qwen3-asr-1.7b"]
    completed = [
        event
        for event in events
        if isinstance(event, EventMessage) and event.event is EventCode.COMMAND_COMPLETED
    ]
    assert [event.data["method"] for event in completed] == ["model.load", "model.unload"]
    assert completed[0].data["result"] == {
        "model_id": "qwen3-asr-1.7b",
        "reused": False,
    }
    assert completed[1].data["result"] == {"unloaded": True}


def test_active_task_can_be_cancelled_and_v1_model_unload_remains_busy(tmp_path):
    media = make_media(tmp_path, "blocked.wav")
    started = threading.Event()
    release = threading.Event()
    events = []
    runtime = make_runtime(
        events,
        FakeEngine(started=started, release=release),
        [],
        ["task-cancel"],
    )
    try:
        runtime.handle_command(start_command("req-start", media))
        assert started.wait(3)

        with pytest.raises(WorkerCommandError) as captured:
            runtime.handle_command(
                CommandMessage("req-unload", CommandMethod.MODEL_UNLOAD, {})
            )
        assert captured.value.code is ErrorCode.WORKER_BUSY

        runtime.handle_command(
            CommandMessage(
                "req-cancel",
                CommandMethod.TRANSCRIPTION_CANCEL,
                {"task_id": "task-cancel"},
            )
        )
        release.set()
        assert runtime.wait_until_idle()
    finally:
        release.set()
        assert runtime.close(timeout=3)

    sequence = task_events(events, "task-cancel")
    validate_task_event_sequence(sequence)
    assert sequence[-1].event is EventCode.TASK_CANCELLED
    assert not (tmp_path / "Text" / "blocked.txt").exists()


def test_one_failed_inference_does_not_crash_dispatcher_or_reload_model(tmp_path):
    first = make_media(tmp_path, "bad.wav")
    second = make_media(tmp_path, "good.wav")
    events = []
    load_calls = []
    runtime = make_runtime(
        events,
        FakeEngine(fail_calls={1}),
        load_calls,
        ["task-bad", "task-good"],
    )
    try:
        runtime.handle_command(start_command("req-bad", first))
        runtime.handle_command(start_command("req-good", second))
        assert runtime.wait_until_idle()
        runtime.handle_command(
            CommandMessage("req-health", CommandMethod.SYSTEM_HEALTH, {})
        )
    finally:
        assert runtime.close(timeout=3)

    assert load_calls == ["qwen3-asr-1.7b"]
    bad_terminal = task_events(events, "task-bad")[-1]
    good_terminal = task_events(events, "task-good")[-1]
    assert bad_terminal.event is EventCode.TASK_COMPLETED
    assert bad_terminal.data["failure_count"] == 1
    assert any(
        event.event is EventCode.TASK_PROGRESS
        and event.data.get("media_status") == "failed"
        for event in task_events(events, "task-bad")
    )
    assert good_terminal.data["success_count"] == 1
    assert any(
        event.event is EventCode.COMMAND_COMPLETED
        and event.request_id == "req-health"
        for event in events
    )


def test_model_cache_releases_after_idle_timeout():
    events = []
    load_calls = []

    def load(_hardware, _location, model_id):
        load_calls.append(model_id)
        return object()

    cache = ModelCache(
        events.append,
        runtime_configurer=lambda: SimpleNamespace(),
        hardware_detector=hardware,
        engine_loader=load,
        idle_timeout_seconds=0.03,
    )
    cache.load("qwen3-asr-1.7b", request_id="req-load")
    deadline = time.monotonic() + 2
    while cache.loaded and time.monotonic() < deadline:
        time.sleep(0.01)

    assert load_calls == ["qwen3-asr-1.7b"]
    assert not cache.loaded
    cache.close()


def test_input_sources_strip_one_quote_layer_expand_and_deduplicate(tmp_path):
    media = make_media(tmp_path, "中文 音频.wav")

    expanded = expand_input_sources(
        [
            {"path": f'"{media}"', "kind": "file", "origin": "paste"},
            {"path": str(tmp_path), "kind": "directory", "origin": "dialog"},
        ]
    )

    assert expanded == (media.resolve(),)


def test_invalid_source_is_not_silently_dropped(tmp_path):
    valid = make_media(tmp_path, "valid.wav")

    with pytest.raises(WorkerCommandError) as captured:
        expand_input_sources(
            [
                {"path": str(valid), "kind": "file", "origin": "dialog"},
                {
                    "path": str(tmp_path / "missing.wav"),
                    "kind": "file",
                    "origin": "dialog",
                },
            ]
        )

    assert captured.value.code is ErrorCode.REQUEST_INVALID
    assert captured.value.data["inputs"][0]["path"].endswith("missing.wav")


def test_worker_writes_custom_txt_lines_and_markdown_paragraphs(tmp_path):
    media = make_media(tmp_path / "input", "custom.wav")
    root = tmp_path / "outputs"
    policy = {
        "mode": "custom",
        "root_directory": str(root),
        "txt": {"enabled": True},
        "markdown": {"enabled": True},
        "preserve_source_txt": True,
        "preserve_source_markdown": True,
        "conflict_policy": "fail",
    }
    events = []
    runtime = make_runtime(
        events,
        FakeEngine(texts=("first.", "second.", "third.", "fourth.")),
        [],
        ["task-custom"],
    )
    try:
        runtime.handle_command(
            start_command("req-custom", media, policy=policy)
        )
        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)

    txt = root / "custom.txt"
    markdown = root / "custom.md"
    assert txt.read_text(encoding="utf-8") == "First.\nSecond.\nThird.\nFourth.\n"
    assert markdown.read_text(encoding="utf-8") == (
        "First. Second. Third.\n\nFourth.\n"
    )
    assert (media.parent / "Text" / "custom.txt").read_text(
        encoding="utf-8"
    ) == txt.read_text(encoding="utf-8")
    assert (media.parent / "Markdown" / "custom.md").read_text(
        encoding="utf-8"
    ) == markdown.read_text(encoding="utf-8")


def test_worker_writes_only_selected_srt_output(tmp_path):
    media = make_media(tmp_path / "input", "subtitle.wav")
    root = tmp_path / "outputs"
    policy = {
        "mode": "custom",
        "root_directory": str(root),
        "txt": {"enabled": False},
        "markdown": {"enabled": False},
        "srt": {"enabled": True},
        "subtitle": {
            "max_characters_per_line": 42,
            "max_lines_per_cue": 2,
            "min_cue_duration_ms": 800,
            "max_cue_duration_ms": 7000,
            "max_characters_per_second": 20,
            "cue_gap_ms": 80,
        },
        "preserve_source_txt": False,
        "conflict_policy": "fail",
    }
    events = []
    runtime = make_runtime(events, FakeEngine(), [], ["task-srt"])
    try:
        runtime.handle_command(start_command("req-srt", media, policy=policy))
        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)

    srt = root / "subtitle.srt"
    assert srt.read_text(encoding="utf-8") == (
        "1\n00:00:00,000 --> 00:00:01,000\nWorker transcript.\n"
    )
    timestamped_txt = root / "subtitle.txt"
    assert not timestamped_txt.exists()
    completed = next(
        event
        for event in events
        if isinstance(event, EventMessage) and event.event is EventCode.TASK_COMPLETED
    )
    assert completed.data["outputs"] == (str(srt),)


def test_worker_writes_independent_srt_and_plain_txt_outputs(tmp_path):
    media = make_media(tmp_path / "input", "subtitle.wav")
    root = tmp_path / "outputs"
    policy = {
        "mode": "custom",
        "root_directory": str(root),
        "txt": {"enabled": True},
        "markdown": {"enabled": False},
        "srt": {"enabled": True},
        "subtitle": {
            "max_characters_per_line": 42,
            "max_lines_per_cue": 2,
            "min_cue_duration_ms": 800,
            "max_cue_duration_ms": 7000,
            "max_characters_per_second": 20,
            "cue_gap_ms": 80,
        },
        "preserve_source_txt": False,
        "conflict_policy": "fail",
    }
    events = []
    runtime = make_runtime(events, FakeEngine(), [], ["task-srt-txt"])
    try:
        runtime.handle_command(start_command("req-srt-txt", media, policy=policy))
        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)

    srt = root / "subtitle.srt"
    txt = root / "subtitle.txt"
    assert srt.is_file()
    assert txt.read_text(encoding="utf-8") == "Worker transcript.\n"
    completed = next(
        event
        for event in events
        if isinstance(event, EventMessage) and event.event is EventCode.TASK_COMPLETED
    )
    assert completed.data["outputs"] == (str(txt), str(srt))


def test_output_conflict_fails_before_model_loading(tmp_path):
    media = make_media(tmp_path / "input", "same.wav")
    root = tmp_path / "outputs"
    destination = root / "same.txt"
    destination.parent.mkdir(parents=True)
    destination.write_text("existing", encoding="utf-8")
    policy = {
        "mode": "custom",
        "root_directory": str(root),
        "txt": {"enabled": True},
        "markdown": {"enabled": False},
        "preserve_source_txt": False,
        "conflict_policy": "fail",
    }
    events = []
    load_calls = []
    runtime = make_runtime(events, FakeEngine(), load_calls, ["task-conflict"])
    try:
        with pytest.raises(WorkerCommandError) as captured:
            runtime.handle_command(
                start_command("req-conflict", media, policy=policy)
            )
    finally:
        assert runtime.close(timeout=3)

    assert captured.value.code is ErrorCode.OUTPUT_FAILED
    assert captured.value.data == {
        "exception": "OutputConflictError",
        "paths": [str(destination)],
        "media_paths": [str(media)],
        "conflicts": [
            {
                "input_path": str(media),
                "paths": [str(destination)],
            }
        ],
    }
    assert load_calls == []
    assert destination.read_text(encoding="utf-8") == "existing"


@pytest.mark.parametrize("conflict", ["fail", "overwrite"])
def test_output_policy_detects_an_active_task_reserved_output(tmp_path, conflict):
    media = make_media(tmp_path / "input", "reserved.wav")
    root = tmp_path / "outputs"
    started = threading.Event()
    release = threading.Event()
    events = []
    runtime = make_runtime(
        events,
        FakeEngine(started=started, release=release),
        [],
        ["task-reserved"],
    )
    first_policy = output_policy(mode="custom", root=root, conflict="overwrite")
    second_policy = output_policy(mode="custom", root=root, conflict=conflict)
    try:
        runtime.handle_command(start_command("req-first", media, policy=first_policy))
        assert started.wait(3)
        with pytest.raises(WorkerCommandError) as captured:
            runtime.handle_command(
                start_command("req-second", media, policy=second_policy)
            )
    finally:
        release.set()
        assert runtime.wait_until_idle()
        assert runtime.close(timeout=3)

    assert captured.value.code is ErrorCode.TASK_CONFLICT
    assert captured.value.data["exception"] == "OutputReservationError"
    assert captured.value.data["paths"] == [
        str(root / "reserved.txt"),
        str(media.parent / "Text" / "reserved.txt"),
    ]


@pytest.mark.parametrize("conflict", ["fail", "overwrite"])
def test_batch_output_collision_is_rejected_before_loading_or_inference(tmp_path, conflict):
    first = make_media(tmp_path / "A", "lesson.mp4")
    second = make_media(tmp_path / "B", "lesson.mp4")
    events = []
    engine = FakeEngine()
    load_calls = []
    runtime = make_runtime(events, engine, load_calls, ["task-clean"])
    policy = output_policy(mode="custom", root=tmp_path / "outputs", conflict=conflict)
    try:
        with pytest.raises(WorkerCommandError) as captured:
            runtime.handle_command(start_command("req-collision", first, second, policy=policy))
        assert captured.value.code is ErrorCode.TASK_CONFLICT
        assert runtime._reserved_output_paths == {}
        assert load_calls == []
        assert engine.calls == []
        assert not any(event.event is EventCode.TASK_QUEUED for event in events)

        # Failed planning did not reserve any path or consume the task identifier.
        runtime.handle_command(start_command("req-clean", second, policy=policy))
        assert runtime.wait_until_idle()
        assert task_events(events, "task-clean")[-1].data["success_count"] == 1
    finally:
        assert runtime.close(timeout=3)


@pytest.mark.parametrize("outcome", ["completed", "failed", "cancelled"])
def test_terminal_task_releases_reservations_for_a_later_overwrite(tmp_path, monkeypatch, outcome):
    media = make_media(tmp_path / "input", "lesson.wav")
    started = threading.Event()
    release = threading.Event()
    if outcome != "cancelled":
        release.set()
    events = []
    runtime = make_runtime(
        events, FakeEngine(started=started, release=release), [], ["task-first", "task-next"]
    )
    if outcome == "failed":
        acquire = runtime._model_cache.acquire
        first_acquisition = True

        def fail_first_acquisition(*args, **kwargs):
            nonlocal first_acquisition
            if first_acquisition:
                first_acquisition = False
                raise RuntimeError("model acquisition failed")
            return acquire(*args, **kwargs)

        monkeypatch.setattr(runtime._model_cache, "acquire", fail_first_acquisition)
    policy = output_policy(mode="custom", root=tmp_path / "outputs", conflict="overwrite")
    try:
        runtime.handle_command(start_command("req-first", media, policy=policy))
        if outcome == "cancelled":
            assert started.wait(3)
            runtime.handle_command(CommandMessage(
                "req-cancel", CommandMethod.TRANSCRIPTION_CANCEL, {"task_id": "task-first"}
            ))
            release.set()
        assert runtime.wait_until_idle()
        assert task_events(events, "task-first")[-1].event.value == f"task.{outcome}"
        assert runtime._reserved_output_paths == {}
        runtime.handle_command(start_command("req-next", media, policy=policy))
        assert runtime.wait_until_idle()
        assert task_events(events, "task-next")[-1].data["success_count"] == 1
        assert runtime._reserved_output_paths == {}
    finally:
        release.set()
        assert runtime.close(timeout=3)


def test_queued_cancellation_releases_its_reserved_outputs(tmp_path):
    blocker = make_media(tmp_path / "input", "blocker.wav")
    queued = make_media(tmp_path / "input", "lesson.wav")
    started = threading.Event()
    release = threading.Event()
    events = []
    runtime = make_runtime(
        events, FakeEngine(started=started, release=release), [],
        ["task-blocker", "task-cancelled", "task-retry"],
    )
    policy = output_policy(mode="custom", root=tmp_path / "outputs", conflict="overwrite")
    try:
        runtime.handle_command(start_command("req-blocker", blocker, policy=policy))
        assert started.wait(3)
        runtime.handle_command(start_command("req-queued", queued, policy=policy))
        with pytest.raises(WorkerCommandError) as captured:
            runtime.handle_command(start_command("req-collision", queued, policy=policy))
        assert captured.value.code is ErrorCode.TASK_CONFLICT
        runtime.handle_command(CommandMessage(
            "req-cancel", CommandMethod.TRANSCRIPTION_CANCEL, {"task_id": "task-cancelled"}
        ))
        runtime.handle_command(start_command("req-retry", queued, policy=policy))
        release.set()
        assert runtime.wait_until_idle()
        assert task_events(events, "task-cancelled")[-1].event is EventCode.TASK_CANCELLED
        assert task_events(events, "task-retry")[-1].data["success_count"] == 1
        assert runtime._reserved_output_paths == {}
    finally:
        release.set()
        assert runtime.close(timeout=3)


def test_skip_policy_queues_only_clean_media_and_reports_skipped_group(tmp_path):
    root = tmp_path / "outputs"
    conflict = make_media(tmp_path / "input", "conflict.wav")
    clean = make_media(tmp_path / "input", "clean.wav")
    destination = root / "conflict.txt"
    destination.parent.mkdir(parents=True)
    destination.write_text("existing", encoding="utf-8")
    policy = output_policy(mode="custom", root=root, conflict="skip")
    events = []
    engine = FakeEngine()
    runtime = make_runtime(events, engine, [], ["task-skip"])
    try:
        runtime.handle_command(
            start_command("req-skip", conflict, clean, policy=policy)
        )
        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)

    queued = next(event for event in events if event.event is EventCode.TASK_QUEUED)
    completed = next(
        event for event in events if event.event is EventCode.TASK_COMPLETED
    )
    assert queued.data["input_count"] == 2
    assert tuple(queued.data["media_paths"]) == (str(clean),)
    queued_skip = queued.data["skipped_media"][0]
    completed_skip = completed.data["skipped_media"][0]
    assert queued_skip["input_path"] == str(conflict)
    assert tuple(queued_skip["paths"]) == (str(destination),)
    assert completed_skip["input_path"] == str(conflict)
    assert tuple(completed_skip["paths"]) == (str(destination),)
    assert len(engine.calls) == 1
    assert engine.calls[0][0] == clean


def test_skip_policy_with_only_conflicts_does_not_create_a_task(tmp_path):
    root = tmp_path / "outputs"
    media = make_media(tmp_path / "input", "same.wav")
    destination = root / "same.txt"
    destination.parent.mkdir(parents=True)
    destination.write_text("existing", encoding="utf-8")
    runtime = make_runtime([], FakeEngine(), [], ["unused-task-id"])
    try:
        with pytest.raises(WorkerCommandError) as captured:
            runtime.handle_command(
                start_command(
                    "req-all-skipped",
                    media,
                    policy=output_policy(mode="custom", root=root, conflict="skip"),
                )
            )
    finally:
        assert runtime.close(timeout=3)

    assert captured.value.code is ErrorCode.OUTPUT_FAILED
    assert captured.value.data["exception"] == "AllOutputsSkipped"
