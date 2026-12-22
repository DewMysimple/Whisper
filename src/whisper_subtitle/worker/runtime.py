"""Headless persistent Worker runtime for Desktop IPC v1."""

from __future__ import annotations

import json
import logging
import os
import platform
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..bootstrap import configure_runtime
from ..domain.contracts import ProgressEvent
from ..domain.presets import derive_preset
from ..infrastructure.environment_check import check_worker_environment
from ..infrastructure.engines import hardware_detector as backend_hardware_detector
from ..infrastructure.output_store import (
    OutputConflictError,
    OutputReservationError,
    select_configurable_outputs,
)
from ..infrastructure.performance import PerformanceMonitor
from ..domain.models import DEFAULT_MODEL_ID
from ..protocol import (
    CommandMessage,
    CommandMethod,
    ErrorCode,
    ErrorMessage,
    EventCode,
    EventMessage,
    TaskStage,
)
from .runtime_types import (
    DEFAULT_MODEL_IDLE_TIMEOUT_SECONDS,
    EngineLoader,
    EnvironmentChecker,
    HardwareProbe,
    HardwareResolver,
    HardwareCapabilitiesProbe,
    MediaDurationProbe,
    MessageEmitter,
    PerformanceSampler,
    RuntimeConfigurer,
    TaskIdFactory,
    WorkerCommandError,
    _default_engine_loader,
)
from .media import (
    expand_input_sources,
    normalize_input_path,
    path_key,
)
from .media_inspector import Inspection, MediaInspector
from .model_cache import ModelCache
from .task import WorkerTask
from .task_execution import execute_task
from .build_identity import WORKER_BUILD


_PROGRESS_STAGE_MAP = {
    "file_started": TaskStage.TRANSCRIPTION_RUNNING,
    "segment_progress": TaskStage.TRANSCRIPTION_RUNNING,
    "language_detected": TaskStage.TRANSCRIPTION_RUNNING,
    "segments_collected": TaskStage.TRANSCRIPTION_RUNNING,
    "language_scan_started": TaskStage.TRANSCRIPTION_RUNNING,
    "language_scan_completed": TaskStage.TRANSCRIPTION_RUNNING,
    "secondary_pass_progress": TaskStage.TRANSCRIPTION_RUNNING,
    "detail_scan_started": TaskStage.TRANSCRIPTION_RUNNING,
    "detail_scan_completed": TaskStage.TRANSCRIPTION_RUNNING,
    "detail_primary_scoring_started": TaskStage.TRANSCRIPTION_RUNNING,
    "detail_primary_scoring_completed": TaskStage.TRANSCRIPTION_RUNNING,
    "detail_second_pass_progress": TaskStage.TRANSCRIPTION_RUNNING,
    "file_failed": TaskStage.TRANSCRIPTION_RUNNING,
    "sentences_merged": TaskStage.POSTPROCESS_RUNNING,
    "repetitions_removed": TaskStage.POSTPROCESS_RUNNING,
    "output_written": TaskStage.OUTPUT_WRITING,
    "desktop_output_written": TaskStage.OUTPUT_WRITING,
}


class WorkerRuntime:
    """Queue and execute Worker commands while keeping one model resident."""

    def __init__(
        self,
        emit: MessageEmitter,
        *,
        environment_checker: EnvironmentChecker = check_worker_environment,
        model_cache: ModelCache | None = None,
        idle_timeout_seconds: float = DEFAULT_MODEL_IDLE_TIMEOUT_SECONDS,
        task_id_factory: TaskIdFactory | None = None,
        logger: logging.Logger | None = None,
        runtime_configurer: RuntimeConfigurer = configure_runtime,
        hardware_detector: HardwareProbe | None = None,
        hardware_resolver: HardwareResolver | None = None,
        hardware_capabilities_probe: HardwareCapabilitiesProbe | None = None,
        engine_loader: EngineLoader = _default_engine_loader,
        performance_sampler: PerformanceSampler | None = None,
        media_duration_probe: MediaDurationProbe | None = None,
    ) -> None:
        self._emit = emit
        self._check_environment = environment_checker
        self._logger = logger or logging.getLogger(__name__)
        self._task_id_factory = task_id_factory or (
            lambda: f"task-{uuid.uuid4().hex}"
        )
        self._performance_monitor = (
            PerformanceMonitor() if performance_sampler is None else None
        )
        self._performance_sampler = (
            self._performance_monitor if performance_sampler is None else performance_sampler
        )
        self._media_inspector = MediaInspector(media_duration_probe)
        self._hardware_capabilities = hardware_capabilities_probe
        self._condition = threading.Condition()
        self._queue: deque[WorkerTask] = deque()
        self._tasks: dict[str, WorkerTask] = {}
        self._request_ids: set[str] = set()
        self._preparing: dict[str, tuple[threading.Event, float]] = {}
        self._reserved_output_paths: dict[str, int] = {}
        self._active_task: WorkerTask | None = None
        self._stopping = False
        self._model_cache = model_cache or ModelCache(
            emit,
            runtime_configurer=runtime_configurer,
            hardware_detector=hardware_detector,
            hardware_resolver=hardware_resolver,
            engine_loader=engine_loader,
            idle_timeout_seconds=idle_timeout_seconds,
            logger=self._logger,
        )
        self._dispatcher = threading.Thread(
            target=self._dispatch_loop,
            name="whisper-worker-dispatcher",
            daemon=True,
        )
        self._dispatcher.start()

    @property
    def model_cache(self) -> ModelCache:
        return self._model_cache

    @property
    def active_task_id(self) -> str | None:
        with self._condition:
            return self._active_task.task_id if self._active_task else None

    def _complete_command(
        self,
        command: CommandMessage,
        result: Mapping[str, Any],
    ) -> None:
        self._emit(
            EventMessage(
                EventCode.COMMAND_COMPLETED,
                {"method": command.method.value, "result": dict(result)},
                request_id=command.request_id,
            )
        )

    def _subtitle_command(self, command: CommandMessage) -> None:
        # Commands are serialized on the command thread. Do not inspect media,
        # resolve hardware, acquire a model or expose transcript text over IPC.
        from ..application.reflow import export_sibling_srt
        from ..domain.subtitles import SubtitleOptions
        from ..infrastructure.transcript_cache import clear_transcript_cache

        try:
            if command.method is CommandMethod.SUBTITLE_CACHE_CLEAR:
                result = {"removed": clear_transcript_cache()}
            else:
                source = Path(command.params["source"])
                if not source.is_absolute():
                    raise ValueError("请使用本机 SRT 绝对路径")
                options = SubtitleOptions.from_mapping(command.params["subtitle"])
                result = {"path": str(export_sibling_srt(source, options))}
        except ValueError as exc:
            raise WorkerCommandError(ErrorCode.REQUEST_INVALID, str(exc)) from exc
        except OSError as exc:
            raise WorkerCommandError(ErrorCode.OUTPUT_FAILED, f"字幕文件操作失败：{exc}") from exc
        self._complete_command(command, result)

    def _health_result(self) -> dict[str, Any]:
        with self._condition:
            if self._stopping:
                state = "stopping"
            elif self._active_task is not None:
                state = "running"
            else:
                state = "idle"
            active_task_id = (
                self._active_task.task_id if self._active_task is not None else None
            )
            queued_count = len(self._queue)
        hardware = self._model_cache.hardware
        return {
            "status": "ok",
            "start_cancellation_version": 1,
            "worker_build": WORKER_BUILD,
            "worker_state": state,
            "active_task_id": active_task_id,
            "queued_count": queued_count,
            "model_loaded": self._model_cache.loaded,
            "model_id": self._model_cache.model_id,
            "media_inspection_version": 1,
            "hardware": (
                {
                    "device": hardware.device,
                    "device_index": hardware.device_index,
                    "compute_type": hardware.compute_type,
                    "cpu_threads": hardware.cpu_threads,
                }
                if hardware is not None
                else None
            ),
        }

    def handle_command(self, command: CommandMessage) -> bool:
        """Handle one validated command; return True when the loop should stop."""
        if command.method is CommandMethod.SYSTEM_HEALTH:
            self._complete_command(command, self._health_result())
            return False
        if command.method is CommandMethod.SYSTEM_ENVIRONMENT:
            errors = self._check_environment()
            result = {
                "available": not errors,
                "errors": errors,
                "python": platform.python_version(),
                "platform": platform.platform(),
            }
            try:
                model_id = str(command.params.get("model_id") or DEFAULT_MODEL_ID)
                probe = self._hardware_capabilities or backend_hardware_detector(model_id).capabilities
                result["hardware_capabilities"] = probe()
            except Exception as exc:
                result["hardware_error"] = str(exc) or type(exc).__name__
            self._complete_command(command, result)
            return False
        if command.method is CommandMethod.SYSTEM_METRICS:
            self._complete_command(command, self._performance_sampler())
            return False
        if command.method is CommandMethod.MEDIA_INSPECT:
            paths = tuple(Path(str(value)) for value in command.params["paths"])
            if command.params.get("progressive") is True:
                self._inspect_media_progressively(command, paths)
            else:
                inspections = self._media_inspector.inspect(paths)
                self._complete_command(command, {
                    "items": [
                        inspection.payload(path, diagnostics=False)
                        for path, inspection in zip(paths, inspections, strict=True)
                    ],
                })
            return False
        if command.method is CommandMethod.MEDIA_CANCEL_INSPECTION:
            accepted = self._media_inspector.cancel(str(command.params["inspection_request_id"]))
            self._complete_command(command, {"accepted": accepted})
            return False

        with self._condition:
            if self._stopping:
                raise WorkerCommandError(
                    ErrorCode.WORKER_BUSY,
                    "worker is shutting down",
                )

        if command.method is CommandMethod.MODEL_LOAD:
            model_id = str(command.params.get("model_id") or DEFAULT_MODEL_ID)
            loaded_new = self._model_cache.load(
                model_id,
                request_id=command.request_id,
            )
            self._complete_command(
                command,
                {"model_id": model_id, "reused": not loaded_new},
            )
            return False
        if command.method is CommandMethod.MODEL_UNLOAD:
            unloaded = self._model_cache.unload()
            self._complete_command(command, {"unloaded": unloaded})
            return False
        if command.method in (CommandMethod.SUBTITLE_REFLOW, CommandMethod.SUBTITLE_CACHE_CLEAR):
            with self._condition:
                if self._active_task is not None or self._queue or self._preparing:
                    raise WorkerCommandError(ErrorCode.WORKER_BUSY, "请等当前转录队列完成后再操作字幕缓存")
            self._subtitle_command(command)
            return False
        if command.method is CommandMethod.TRANSCRIPTION_START:
            cancel, received_at = self.register_start(command.request_id)
            try:
                self._start_task(command, cancel, received_at)
            finally:
                with self._condition:
                    self._preparing.pop(command.request_id, None)
            return False
        if command.method is CommandMethod.TRANSCRIPTION_CANCEL_START:
            self.cancel_start(command)
            return False
        if command.method is CommandMethod.TRANSCRIPTION_CANCEL:
            self._cancel_task(command)
            return False
        if command.method is CommandMethod.WORKER_SHUTDOWN:
            self._complete_command(command, {"accepted": True})
            self.request_shutdown(reason="shutdown")
            return True
        raise WorkerCommandError(
            ErrorCode.PROTOCOL_UNKNOWN_METHOD,
            f"unsupported worker command: {command.method.value}",
        )

    def _inspect_media_progressively(self, command: CommandMessage, paths: tuple[Path, ...]) -> None:
        received = time.monotonic()

        def inspect(cancel: threading.Event) -> None:
            began = time.monotonic()
            wait_ms = (began - received) * 1000
            batch: list[dict[str, Any]] = []
            last_update = 0.0

            def flush(now: float) -> None:
                nonlocal last_update
                self._emit(EventMessage(
                    EventCode.MEDIA_INSPECTION_PROGRESS,
                    {"items": batch, "worker_wait_ms": wait_ms},
                    request_id=command.request_id,
                ))
                batch.clear()
                last_update = now

            def progress(index: int, entry: Inspection) -> None:
                batch.append({"index": index, "item": entry.payload(paths[index], diagnostics=True)})
                now = time.monotonic()
                if now - last_update >= 0.04 or len(batch) >= 32:
                    flush(now)

            def flush_pending() -> None:
                if batch:
                    flush(time.monotonic())

            try:
                inspected = self._media_inspector.inspect(paths, cancel, progress, flush_pending)
                if not cancel.is_set():
                    flush_pending()
                self._complete_command(command, {
                    "items": [
                        event.payload(path, diagnostics=True)
                        for path, event in zip(paths, inspected, strict=True)
                    ],
                    "worker_wait_ms": wait_ms,
                    "worker_elapsed_ms": (time.monotonic() - began) * 1000,
                    "cancelled": cancel.is_set(),
                })
            except Exception as exc:
                self._logger.exception("media inspection failed")
                self._emit(ErrorMessage(
                    ErrorCode.WORKER_INTERNAL,
                    request_id=command.request_id,
                    message=str(exc) or type(exc).__name__,
                ))

        if not self._media_inspector.submit(command.request_id, inspect):
            raise WorkerCommandError(ErrorCode.WORKER_BUSY, "too many pending media inspections")

    def _inspect_media_paths(
        self, paths: Sequence[Path], cancel: threading.Event | None = None
    ) -> tuple[tuple[bool, float | None, str | None], ...]:
        return tuple(
            (entry.result.readable, entry.result.duration, entry.result.error)
            for entry in self._media_inspector.inspect(paths, cancel)
        )

    def register_start(self, request_id: str) -> tuple[threading.Event, float]:
        with self._condition:
            pending = self._preparing.get(request_id)
            if pending is None:
                pending = (threading.Event(), time.monotonic())
                self._preparing[request_id] = pending
            return pending

    def cancel_start(self, command: CommandMessage) -> None:
        target = str(command.params["start_request_id"])
        with self._condition:
            pending = self._preparing.get(target)
            accepted = pending is not None and target not in self._request_ids
            if accepted and pending is not None:
                pending[0].set()
        self._complete_command(command, {"accepted": accepted, "start_request_id": target})

    @staticmethod
    def _check_start_cancel(cancel: threading.Event) -> None:
        if cancel.is_set():
            raise WorkerCommandError(
                ErrorCode.REQUEST_INVALID,
                "启动准备已取消。",
                data={"exception": "StartCancelled"},
            )

    def _log_start(self, request_id: str, phase: str, **details: Any) -> None:
        self._logger.info("[START] %s", json.dumps({"request_id": request_id, "phase": phase, **details}))

    def _start_task(self, command: CommandMessage, cancel: threading.Event, received_at: float) -> None:
        self._check_start_cancel(cancel)
        began = time.monotonic()
        self._log_start(command.request_id, "worker_validation", command_wait_ms=round((began - received_at) * 1000, 2))
        model_id = str(command.params.get("model_id") or DEFAULT_MODEL_ID)
        profile = command.params["profile"]
        try:
            preset = derive_preset(
                str(profile["base_preset_id"]),
                profile["overrides"],
                model_id=model_id,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise WorkerCommandError(
                ErrorCode.REQUEST_INVALID,
                str(exc),
            ) from exc
        media_paths = expand_input_sources(command.params["inputs"])
        with self._condition:
            reserved_paths = tuple(self._reserved_output_paths)
        try:
            output_selection = select_configurable_outputs(
                media_paths,
                command.params["output"],
                reserved_paths=reserved_paths,
            )
            media_paths = output_selection.media_paths
            output_plans = output_selection.plans
            skipped_media = output_selection.skipped
            if not media_paths:
                raise WorkerCommandError(
                    ErrorCode.OUTPUT_FAILED,
                    "all media inputs were skipped because outputs already exist",
                    data={
                        "exception": "AllOutputsSkipped",
                        "skipped_media": [
                            {
                                "input_path": str(conflict.media_path),
                                "paths": [str(path) for path in conflict.paths],
                            }
                            for conflict in skipped_media
                        ],
                    },
                )
        except OutputConflictError as exc:
            raise WorkerCommandError(
                ErrorCode.TASK_CONFLICT
                if isinstance(exc, OutputReservationError)
                else ErrorCode.OUTPUT_FAILED,
                str(exc),
                data={
                    "exception": type(exc).__name__,
                    "paths": [str(path) for path in exc.paths],
                    "media_paths": [str(path) for path in exc.media_paths],
                    "conflicts": [
                        {
                            "input_path": str(conflict.media_path),
                            "paths": [str(path) for path in conflict.paths],
                        }
                        for conflict in exc.conflicts
                    ],
                },
            ) from exc
        except (OSError, TypeError, ValueError) as exc:
            raise WorkerCommandError(
                ErrorCode.REQUEST_INVALID,
                str(exc),
                data={"exception": type(exc).__name__},
            ) from exc

        self._check_start_cancel(cancel)
        planning_finished = time.monotonic()
        media_inspections = self._inspect_media_paths(media_paths, cancel)
        self._check_start_cancel(cancel)
        inspected_at = time.monotonic()
        unreadable = [
            (path, error)
            for path, (readable, _duration, error) in zip(
                media_paths, media_inspections, strict=True
            )
            if not readable
        ]
        if unreadable:
            path, error = unreadable[0]
            raise WorkerCommandError(
                ErrorCode.REQUEST_INVALID,
                f"media container cannot be read: {path}",
                data={
                    "exception": "MediaInspectionError",
                    "path": str(path),
                    "reason": error or "unknown media inspection failure",
                },
            )
        media_durations_seconds = tuple(
            duration for _readable, duration, _error in media_inspections
        )

        # The Windows process must perform the first inference library
        # lazy import and model initialization on the main command thread.
        # Loading a model for the first time from the dispatcher while this
        # thread blocks on the next stdin line can deadlock some runtimes.
        with self._condition:
            can_preload = self._active_task is None and not self._queue
        if can_preload:
            self._model_cache.load(
                model_id,
                needs_alignment=any(plan.primary_srt is not None for plan in output_plans),
                execution=command.params.get("execution"),
                request_id=command.request_id,
            )
            hardware = self._model_cache.hardware
            if hardware is None:
                raise WorkerCommandError(
                    ErrorCode.MODEL_LOAD_FAILED,
                    "model loaded without a resolved hardware configuration",
                )
        else:
            hardware = self._model_cache.validate(model_id, execution=command.params.get("execution"))
        task = WorkerTask(
            task_id=self._task_id_factory(),
            request_id=command.request_id,
            inputs=tuple(command.params["inputs"]),
            model_id=model_id,
            hardware=hardware,
            preset=preset,
            recognition_strategy=str(
                command.params.get("recognition_strategy") or "stable_primary"
            ),
            media_paths=media_paths,
            media_durations_seconds=media_durations_seconds,
            output_plans=output_plans,
            subtitle_options=command.params["output"].get("subtitle"),
            skipped_media=skipped_media,
        )
        with self._condition:
            self._check_start_cancel(cancel)
            if command.request_id in self._request_ids:
                raise WorkerCommandError(
                    ErrorCode.TASK_CONFLICT,
                    "request_id already created a task",
                )
            if task.task_id in self._tasks:
                raise WorkerCommandError(
                    ErrorCode.TASK_CONFLICT,
                    "task_id factory produced a duplicate identifier",
                )
            position = len(self._queue) + (1 if self._active_task else 0)
            self._request_ids.add(command.request_id)
            self._tasks[task.task_id] = task
            task.queued_at_monotonic = time.monotonic()
            self._queue.append(task)
            for plan in task.output_plans:
                for path in plan.content_paths:
                    key = path_key(path)
                    self._reserved_output_paths[key] = (
                        self._reserved_output_paths.get(key, 0) + 1
                    )
            self._log_start(
                command.request_id, "queued", task_id=task.task_id,
                planning_ms=round((planning_finished - began) * 1000, 2),
                input_inspection_ms=round((inspected_at - planning_finished) * 1000, 2),
                model_preparation_ms=round((task.queued_at_monotonic - inspected_at) * 1000, 2),
                worker_preparation_ms=round((task.queued_at_monotonic - received_at) * 1000, 2),
                files=len(task.media_paths),
                known_media_seconds=sum(d for d in media_durations_seconds if d is not None),
                unknown_duration_count=media_durations_seconds.count(None),
                model=model_id, device=hardware.device, compute_type=hardware.compute_type,
                device_index=hardware.device_index, cpu_threads=hardware.cpu_threads,
                parameters={k: v for k, v in task.preset.transcription_options().items()
                            if k not in {"hotwords", "initial_prompt", "prefix"}},
            )
            self._emit(
                EventMessage(
                    EventCode.TASK_QUEUED,
                    {
                        "position": position,
                        "input_count": len(task.media_paths) + len(task.skipped_media),
                        "media_paths": [str(path) for path in task.media_paths],
                        "media_durations_seconds": list(task.media_durations_seconds),
                        "skipped_media": [
                            {
                                "input_path": str(conflict.media_path),
                                "paths": [str(path) for path in conflict.paths],
                            }
                            for conflict in task.skipped_media
                        ],
                        "model_id": task.model_id,
                        "recognition_strategy": task.recognition_strategy,
                        "hardware": {
                            "device": task.hardware.device,
                            "device_index": task.hardware.device_index,
                            "compute_type": task.hardware.compute_type,
                            "cpu_threads": task.hardware.cpu_threads,
                        },
                        "effective_parameters": task.preset.transcription_options(),
                    },
                    request_id=task.request_id,
                    task_id=task.task_id,
                    message="任务已加入队列",
                )
            )
            self._condition.notify_all()

    def _cancel_task(self, command: CommandMessage) -> None:
        task_id = str(command.params["task_id"])
        queued_task: WorkerTask | None = None
        with self._condition:
            task = self._tasks.get(task_id)
            if task is None or task.state in {"completed", "failed", "cancelled"}:
                raise WorkerCommandError(
                    ErrorCode.TASK_NOT_FOUND,
                    "task is not active or queued",
                    task_id=task_id,
                )
            if task is self._active_task:
                task.cancel.set()
                state = "running"
            else:
                self._queue.remove(task)
                task.state = "cancelled"
                task.cancel.set()
                self._release_task_reservations_locked(task)
                queued_task = task
                state = "queued"
            self._condition.notify_all()
        self._complete_command(
            command,
            {"accepted": True, "task_id": task_id, "previous_state": state},
        )
        if queued_task is not None:
            self._emit_cancelled(queued_task, "user")

    def _emit_progress(
        self,
        task: WorkerTask,
        stage: TaskStage,
        current: int,
        total: int,
        *,
        input_path: Path | None = None,
        message: str | None = None,
        media_progress_percent: float | None = None,
        media_elapsed_seconds: float | None = None,
        media_status: str | None = None,
        output_paths: Sequence[Path] = (),
        quality_diagnostics: Mapping[str, Any] | None = None,
    ) -> None:
        data: dict[str, Any] = {
            "stage": stage.value,
            "current": current,
            "total": total,
        }
        if input_path is not None:
            data["input_path"] = str(input_path)
        if current > 0:
            data["media_index"] = current
        if media_progress_percent is not None:
            # Inference libraries can surface NumPy scalar timing values. Normalize
            # them at the IPC boundary so the strict JSON envelope never sees
            # a third-party numeric scalar.
            data["media_progress_percent"] = round(float(media_progress_percent), 2)
        if media_elapsed_seconds is not None:
            data["media_elapsed_seconds"] = round(float(media_elapsed_seconds), 3)
        if task.started_at_monotonic is not None:
            data["task_elapsed_seconds"] = round(
                max(0.0, time.monotonic() - task.started_at_monotonic),
                3,
            )
        if media_status is not None:
            data["media_status"] = media_status
        if output_paths:
            data["output_paths"] = [str(path) for path in output_paths]
        if quality_diagnostics is not None:
            data["quality_diagnostics"] = quality_diagnostics
        self._emit(
            EventMessage(
                EventCode.TASK_PROGRESS,
                data,
                task_id=task.task_id,
                message=message,
            )
        )

    def _progress_adapter(self, task: WorkerTask) -> Callable[[ProgressEvent], None]:
        def report(event: ProgressEvent) -> None:
            stage = _PROGRESS_STAGE_MAP.get(event.stage)
            if stage is None:
                return
            self._emit_progress(
                task,
                stage,
                event.current or 0,
                event.total or 0,
                input_path=event.input_path,
                message=event.message,
                media_progress_percent=event.media_progress_percent,
                media_elapsed_seconds=event.media_elapsed_seconds,
                media_status=event.media_status,
                output_paths=event.output_paths,
                quality_diagnostics=event.quality_diagnostics,
            )

        return report

    def _emit_cancelled(self, task: WorkerTask, reason: str) -> None:
        task.state = "cancelled"
        self._emit(
            EventMessage(
                EventCode.TASK_CANCELLED,
                {"reason": reason},
                task_id=task.task_id,
                message="任务已取消",
            )
        )

    def _emit_failed(
        self,
        task: WorkerTask,
        code: ErrorCode,
        error: Exception,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        task.state = "failed"
        machine_details = dict(details or {})
        machine_details.setdefault("exception", type(error).__name__)
        machine_details.setdefault("reason", str(error) or type(error).__name__)
        self._emit(
            EventMessage(
                EventCode.TASK_FAILED,
                {"error_code": code.value, "details": machine_details},
                task_id=task.task_id,
                message=str(error) or type(error).__name__,
            )
        )
    def _execute_task(self, task: WorkerTask) -> None:
        execute_task(self, task)

    def _dispatch_loop(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self._stopping:
                    self._condition.wait()
                if not self._queue and self._stopping:
                    return
                task = self._queue.popleft()
                self._active_task = task
            try:
                if task.queued_at_monotonic is not None:
                    self._log_start(task.request_id, "execution", task_id=task.task_id,
                                    queue_ms=round((time.monotonic() - task.queued_at_monotonic) * 1000, 2))
                self._execute_task(task)
            finally:
                with self._condition:
                    self._active_task = None
                    self._release_task_reservations_locked(task)
                    self._condition.notify_all()

    def _release_task_reservations_locked(self, task: WorkerTask) -> None:
        for plan in task.output_plans:
            for path in plan.content_paths:
                key = path_key(path)
                remaining = self._reserved_output_paths.get(key, 0) - 1
                if remaining > 0:
                    self._reserved_output_paths[key] = remaining
                else:
                    self._reserved_output_paths.pop(key, None)

    def request_shutdown(self, *, reason: str = "shutdown") -> None:
        queued: list[WorkerTask] = []
        with self._condition:
            if self._stopping:
                return
            self._stopping = True
            if self._active_task is not None:
                self._active_task.cancel.set()
            while self._queue:
                task = self._queue.popleft()
                task.cancel.set()
                task.state = "cancelled"
                self._release_task_reservations_locked(task)
                queued.append(task)
            self._condition.notify_all()
        for task in queued:
            self._emit_cancelled(task, reason)
        self._media_inspector.stop()

    def wait_until_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._condition:
            while self._active_task is not None or self._queue:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def close(self, timeout: float | None = None) -> bool:
        self.request_shutdown(reason="shutdown")
        self._dispatcher.join(timeout)
        stopped = not self._dispatcher.is_alive()
        if stopped:
            try:
                self._model_cache.close()
            finally:
                try:
                    self._media_inspector.close()
                finally:
                    if self._performance_monitor is not None:
                        self._performance_monitor.close()
        return stopped

    def command_error(
        self,
        command: CommandMessage,
        error: WorkerCommandError,
    ) -> ErrorMessage:
        return ErrorMessage(
            error.code,
            error.data,
            request_id=command.request_id,
            task_id=error.task_id,
            message=str(error),
        )


def worker_ready_event() -> EventMessage:
    return EventMessage(
        EventCode.WORKER_READY,
        {
            "pid": os.getpid(),
            "capabilities": {
                # Older strict v1 readers can still start this Worker. Optional
                # inspection features are negotiated via system.health. The
                # bundled Host invokes subtitle operations by name.
                "methods": [
                    method.value for method in CommandMethod
                    if method not in {
                        CommandMethod.MEDIA_CANCEL_INSPECTION, CommandMethod.TRANSCRIPTION_CANCEL_START,
                        CommandMethod.SUBTITLE_REFLOW, CommandMethod.SUBTITLE_CACHE_CLEAR,
                    }
                ],
                "events": [
                    event.value for event in EventCode
                    if event is not EventCode.MEDIA_INSPECTION_PROGRESS
                ],
            },
        },
        message="Worker ready",
    )
