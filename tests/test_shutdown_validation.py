"""Shutdown measurement must not mistake an exit code for kernel completion."""

from types import SimpleNamespace

import pytest

from tests.benchmark import run_shutdown_validation as validation


def test_windows_wait_does_not_accept_cached_exit_code_before_handle_signals(monkeypatch):
    calls = []
    process = SimpleNamespace(
        _handle=123, returncode=0,
        poll=lambda: calls.append("poll"),
    )
    monkeypatch.setattr(validation, "WINDOWS", True)
    monkeypatch.setattr(
        validation, "_wait_for_windows_handle",
        lambda handle, timeout: calls.append((handle, timeout)) or False,
    )

    assert validation.wait_for_exit(process, 0.5) is False
    assert calls == [(123, 0.5)]


def test_cleanup_keeps_teardown_and_kill_failure_diagnostics(monkeypatch):
    def denied():
        raise PermissionError("process is terminating")

    process = SimpleNamespace(returncode=0, kill=denied)
    waits = []
    monkeypatch.setattr(
        validation, "wait_for_exit",
        lambda process, timeout: waits.append(timeout) or False,
    )
    errors = []

    report = validation.cleanup_worker(process, errors)

    assert waits == [0, 2]
    assert report["return_code"] == 0
    assert report["worker_exit_signaled_before_cleanup"] is False
    assert report["worker_exit_signaled_after_cleanup"] is False
    assert report["worker_remaining_after_cleanup"] is True
    assert any("PermissionError" in error for error in errors)
    assert any("kernel teardown" in error for error in errors)


def test_failed_case_stops_subsequent_model_launches(monkeypatch, tmp_path):
    cases = []

    def failed_case(args, model, method):
        cases.append((model, method))
        return {"model": model, "exit_method": method, "errors": ["stuck teardown"]}

    monkeypatch.setattr(validation, "run_case", failed_case)
    monkeypatch.setattr(validation.sys, "argv", [
        "shutdown-validation", "--output-dir", str(tmp_path),
        "--model-dir", str(tmp_path / "models"),
    ])

    assert validation.main() == 1
    assert cases == [("qwen3-asr-1.7b", "command")]
    assert (tmp_path / "shutdown-validation.json").is_file()


def test_metrics_correlates_completion_and_keeps_interleaved_task_event():
    task_event = {"event": "task.completed", "task_id": "task-1"}
    unrelated_completion = {"event": "command.completed", "request_id": "other"}
    snapshot = {"cpu_percent": 17.5, "gpu_percent": None}
    metrics_event = {
        "event": "command.completed", "request_id": "metrics-1",
        "data": {"method": "system.metrics", "result": snapshot},
    }
    incoming = iter([task_event, unrelated_completion, metrics_event])
    archived = []
    sent = []

    def receive(deadline):
        message = next(incoming)
        archived.append(message)
        return message

    result = validation.request_metrics(
        lambda *args: sent.append(args), receive, "metrics-1", 100,
    )

    assert sent == [("metrics-1", "system.metrics", {})]
    assert result == snapshot  # GPU metrics remain optional.
    assert archived == [task_event, unrelated_completion, metrics_event]


def test_metrics_rejects_mismatched_method_in_matching_completion():
    response = {
        "event": "command.completed", "request_id": "metrics-1",
        "data": {"method": "system.health", "result": {}},
    }

    with pytest.raises(RuntimeError, match="Invalid system.metrics completion"):
        validation.request_metrics(lambda *_args: None, lambda _deadline: response, "metrics-1", 100)


def test_console_descendant_can_finish_after_worker_within_shared_deadline(monkeypatch):
    clock = [1.0]
    monkeypatch.setattr(validation.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(validation.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    console = SimpleNamespace(pid=11, is_running=lambda: clock[0] < 1.05)
    stuck = SimpleNamespace(pid=12, is_running=lambda: True)
    errors = []
    assert validation.remaining_descendants([console, stuck], 1.12, errors) == [stuck]
    assert clock[0] == 1.12 and not errors
    assert validation.remaining_descendants([stuck], 0.0, errors) == [stuck]
    assert clock[0] == 1.12
