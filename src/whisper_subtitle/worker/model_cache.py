"""Reusable model lifecycle and idle-release policy for the Worker."""

from __future__ import annotations

import gc
import logging
import threading
from time import monotonic
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any

from ..bootstrap import configure_runtime
from ..domain.execution import HardwareInfo
from ..infrastructure.engines import hardware_detector as backend_hardware_detector
from ..protocol import ErrorCode, EventCode, EventMessage
from .runtime_types import (
    DEFAULT_MODEL_IDLE_TIMEOUT_SECONDS,
    EngineLoader,
    HardwareProbe,
    HardwareResolver,
    MessageEmitter,
    RuntimeConfigurer,
    WorkerCommandError,
    _default_engine_loader,
)


class ModelCache:
    """Own one reusable model and release it after a configurable idle period."""

    def __init__(
        self,
        emit: MessageEmitter,
        *,
        runtime_configurer: RuntimeConfigurer = configure_runtime,
        hardware_detector: HardwareProbe | None = None,
        hardware_resolver: HardwareResolver | None = None,
        engine_loader: EngineLoader = _default_engine_loader,
        idle_timeout_seconds: float = DEFAULT_MODEL_IDLE_TIMEOUT_SECONDS,
        logger: logging.Logger | None = None,
    ) -> None:
        if idle_timeout_seconds < 0:
            raise ValueError("idle_timeout_seconds must be non-negative")
        self._emit = emit
        self._configure_runtime = runtime_configurer
        self._detect_hardware = hardware_detector
        self._resolve_hardware = hardware_resolver
        self._load_engine = engine_loader
        self._idle_timeout = float(idle_timeout_seconds)
        self._logger = logger or logging.getLogger(__name__)
        self._lock = threading.RLock()
        self._timer: threading.Timer | None = None
        self._timer_generation = 0
        self._engine: Any | None = None
        self._hardware: HardwareInfo | None = None
        self._model_id: str | None = None
        self._active_users = 0

    @property
    def model_id(self) -> str | None:
        with self._lock:
            return self._model_id

    @property
    def loaded(self) -> bool:
        with self._lock:
            return self._engine is not None

    @property
    def active_users(self) -> int:
        with self._lock:
            return self._active_users

    def _cancel_timer_locked(self) -> None:
        # cancel() cannot stop a callback that has already begun waiting for
        # our lock. Invalidate it before scheduling a new idle period.
        self._timer_generation += 1
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule_idle_release_locked(self) -> None:
        self._cancel_timer_locked()
        if self._engine is None or self._active_users or self._idle_timeout == 0:
            if self._engine is not None and not self._active_users and self._idle_timeout == 0:
                self._release_locked("zero idle timeout")
            return
        timer = threading.Timer(
            self._idle_timeout, self._release_if_idle, args=(self._timer_generation,)
        )
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _release_if_idle(self, generation: int) -> None:
        with self._lock:
            if generation != self._timer_generation:
                return
            self._timer = None
            if self._active_users == 0:
                self._release_locked("idle timeout")

    def _release_locked(self, reason: str) -> bool:
        if self._engine is None:
            return False
        model_id = self._model_id
        close = getattr(self._engine, "close", None)
        if close is not None:
            close()
        self._engine = None
        self._hardware = None
        self._model_id = None
        gc.collect()
        self._logger.info("released model %s (%s)", model_id, reason)
        return True

    @property
    def hardware(self) -> HardwareInfo | None:
        with self._lock:
            return self._hardware

    def _ensure_loaded_locked(
        self,
        model_id: str,
        *,
        hardware: HardwareInfo | None = None,
        execution: Mapping[str, Any] | None = None,
        request_id: str | None = None,
        needs_alignment: bool = False,
    ) -> tuple[Any, HardwareInfo, bool]:
        resolution_started = monotonic()
        try:
            resolved_hardware = hardware or self._task_hardware(model_id, execution)
        except Exception as exc:
            raise WorkerCommandError(
                ErrorCode.MODEL_LOAD_FAILED,
                str(exc) or type(exc).__name__,
                data={"model_id": model_id, "exception": type(exc).__name__},
            ) from exc
        if (
            self._engine is not None
            and self._model_id == model_id
            and self._hardware == resolved_hardware
        ):
            self._logger.info("[MODEL-TIMING] request_id=%s model=%s hardware_ms=%.2f cache=hit",
                              request_id, model_id, (monotonic() - resolution_started) * 1000)
            return self._engine, self._hardware, False
        self._logger.info("[MODEL-TIMING] request_id=%s model=%s hardware_ms=%.2f cache=miss",
                          request_id, model_id, (monotonic() - resolution_started) * 1000)
        if self._active_users:
            raise WorkerCommandError(
                ErrorCode.WORKER_BUSY,
                "cannot replace the model while a task is using it",
            )
        self._cancel_timer_locked()
        # Keep at most one compatible companion during an idle SRT-to-SRT
        # transition. The previous recognition model is always closed first.
        shared = None
        if needs_alignment and self._hardware == resolved_hardware:
            export = getattr(self._engine, "shared_alignment", None)
            if export is not None:
                shared = export(model_id)
        self._release_locked("model replacement")
        self._emit(
            EventMessage(
                EventCode.MODEL_LOADING,
                {"model_id": model_id},
                request_id=request_id,
                message="正在加载模型",
            )
        )
        try:
            config_started = monotonic()
            location = self._configure_runtime()
            hardware = resolved_hardware
            if shared is not None and shared.location != location:
                shared = None
            load_started = monotonic()
            try:
                engine = self._load_engine(hardware, location, model_id)
                if shared is not None and hasattr(engine, "reuse_alignment"):
                    engine.reuse_alignment(shared)
            finally:
                shared = None
            self._logger.info("[MODEL-TIMING] request_id=%s model=%s runtime_config_ms=%.2f engine_load_ms=%.2f",
                              request_id, model_id, (load_started - config_started) * 1000,
                              (monotonic() - load_started) * 1000)
        except Exception as exc:
            raise WorkerCommandError(
                ErrorCode.MODEL_LOAD_FAILED,
                str(exc) or type(exc).__name__,
                data={"model_id": model_id, "exception": type(exc).__name__},
            ) from exc
        self._engine = engine
        self._hardware = hardware
        self._model_id = model_id
        self._emit(
            EventMessage(
                EventCode.MODEL_READY,
                {
                    "model_id": model_id,
                    "device": hardware.device,
                    "compute_type": hardware.compute_type,
                    "device_index": hardware.device_index,
                    "cpu_threads": hardware.cpu_threads,
                },
                request_id=request_id,
                message="模型已就绪",
            )
        )
        return engine, hardware, True

    def _task_hardware(self, model_id: str, execution: Mapping[str, Any] | None) -> HardwareInfo:
        if execution and self._resolve_hardware is not None:
            return self._resolve_hardware(execution)
        if not execution and self._detect_hardware is not None:
            return self._detect_hardware()
        return backend_hardware_detector(model_id).resolve(execution or {})

    def load(
        self,
        model_id: str,
        *,
        execution: Mapping[str, Any] | None = None,
        request_id: str | None = None,
        needs_alignment: bool = False,
    ) -> bool:
        with self._lock:
            _engine, _hardware, loaded_new = self._ensure_loaded_locked(
                model_id,
                execution=execution,
                request_id=request_id,
                needs_alignment=needs_alignment,
            )
            self._schedule_idle_release_locked()
            return loaded_new

    def validate(
        self,
        model_id: str,
        *,
        execution: Mapping[str, Any] | None = None,
    ) -> HardwareInfo:
        """Resolve task hardware and verify a local model without loading it."""
        try:
            resolved_hardware = self._task_hardware(model_id, execution)
            if self.loaded and self.model_id == model_id and self.hardware == resolved_hardware:
                return resolved_hardware
            location = self._configure_runtime()
            require_model = getattr(location, "require_bundle", None) or getattr(location, "require_model", None)
            if require_model is not None:
                require_model(model_id)
        except Exception as exc:
            raise WorkerCommandError(
                ErrorCode.MODEL_LOAD_FAILED,
                str(exc) or type(exc).__name__,
                data={"model_id": model_id, "exception": type(exc).__name__},
            ) from exc
        return resolved_hardware

    @contextmanager
    def acquire(
        self,
        model_id: str,
        *,
        hardware: HardwareInfo | None = None,
        request_id: str | None = None,
        needs_alignment: bool = False,
    ):
        with self._lock:
            engine, hardware, _loaded_new = self._ensure_loaded_locked(
                model_id,
                hardware=hardware,
                request_id=request_id,
                needs_alignment=needs_alignment,
            )
            self._cancel_timer_locked()
            self._active_users += 1
        try:
            yield engine, hardware
        finally:
            with self._lock:
                self._active_users -= 1
                self._schedule_idle_release_locked()

    def unload(self, *, reason: str = "explicit request") -> bool:
        """Keep the Desktop IPC v1 unload command as a compatibility surface."""
        with self._lock:
            if self._active_users:
                raise WorkerCommandError(
                    ErrorCode.WORKER_BUSY,
                    "cannot unload the model while a task is running",
                )
            self._cancel_timer_locked()
            return self._release_locked(reason)

    def close(self) -> None:
        with self._lock:
            self._cancel_timer_locked()
            self._release_locked("worker shutdown")
