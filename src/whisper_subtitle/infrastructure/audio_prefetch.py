"""One speculative CPU decode per serial CUDA batch, scoped to the caller."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import pairwise
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any

from ..domain.execution import HardwareInfo
from ..domain.transcription import TranscriptionCancelled


# 16 kHz mono float32 holds at most 38.4 MB. The decoder temporarily also
# holds the corresponding 19.2 MB of int16 PCM during conversion.
MAX_PREFETCH_SECONDS = 600
Decoder = Callable[..., Any]
Stamp = tuple[int, int, int, int]


def _stamp(path: Path) -> Stamp:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


class _AudioPrefetch:
    def __init__(
        self,
        paths: Collection[Path],
        hardware: Callable[[], HardwareInfo | None],
        cancelled: Callable[[], bool],
        allowed: Callable[[Path], bool] | None,
    ):
        self._pairs = pairwise(paths)
        self._hardware = hardware
        self._cancelled = cancelled
        self._allowed = allowed
        self._stop = Event()
        self._pool: ThreadPoolExecutor | None = None
        self._pending: Future[tuple[Stamp, Any, float] | None] | None = None
        self._target: Path | None = None
        self.timing: dict[str, float | bool] = {}

    def _stopped(self) -> bool:
        return self._stop.is_set() or self._cancelled()

    def _prepare(self, path: Path, decode: Decoder) -> tuple[Stamp, Any, float] | None:
        try:
            if self._stopped() or (self._allowed and not self._allowed(path)):
                return None
            stamp = _stamp(path)
            started = monotonic()
            audio = decode(str(path), max_seconds=MAX_PREFETCH_SECONDS, cancelled=self._stopped)
            if audio is None or self._stopped():
                return None
            return stamp, audio, monotonic() - started
        except Exception:
            # Only an on-demand decode may fail a file. Retrying there also
            # keeps errors in the correct file's progress and output transaction.
            return None

    def _consume(self, path: Path):
        pending, self._pending = self._pending, None
        if pending is None:
            return None
        if path != self._target:
            # A file may have failed its checks before reaching the decoder.
            self._stop.set()
        started = monotonic()
        prepared = pending.result()
        self.timing["audio_prefetch_wait_seconds"] = monotonic() - started
        self._stop.clear()
        if prepared is None or path != self._target:
            return None
        stamp, audio, seconds = prepared
        self.timing["audio_prefetch_seconds"] = seconds
        try:
            if _stamp(path) != stamp:
                return None
        except OSError:
            # The foreground decode owns any missing-file error too.
            return None
        self.timing["audio_prefetch_hit"] = True
        return audio

    def decode(self, source: str, decode: Decoder):
        # Automation resolves the hardware lazily, just before the first file.
        hardware = self._hardware()
        if hardware is None or hardware.device != "cuda":
            return decode(source)
        path = Path(source)
        self.timing = {
            "audio_prefetch_hit": False,
            "audio_prefetch_seconds": 0.0,
            "audio_prefetch_wait_seconds": 0.0,
        }
        audio = self._consume(path)
        if self._cancelled():
            raise TranscriptionCancelled()
        if audio is None:
            audio = decode(source, cancelled=self._cancelled)

        # Only start after obtaining the current audio. No concurrent demux
        # of the current file, second engine, VAD, inference or output writes.
        self._target = next((b for a, b in self._pairs if a == path), None)
        if self._target is not None and not self._stopped():
            try:
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audio-prefetch")
                self._pending = self._pool.submit(self._prepare, self._target, decode)
            except (OSError, RuntimeError):
                self.close()
        return audio

    def close(self) -> None:
        self._stop.set()
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
        self._pending = None


current_prefetch: ContextVar[_AudioPrefetch | None] = ContextVar("audio_prefetch", default=None)


@contextmanager
def prefetch_audio(
    paths: Collection[Path],
    *,
    hardware: Callable[[], HardwareInfo | None],
    cancelled: Callable[[], bool],
    allowed: Callable[[Path], bool] | None = None,
) -> Iterator[None]:
    """Scope lookahead to this batch. Skip thread creation for CPU and single files."""
    # A nested single-file request must not consume an outer batch's slot.
    batch = _AudioPrefetch(paths, hardware, cancelled, allowed) if len(paths) > 1 else None
    token = current_prefetch.set(batch)
    try:
        yield
    finally:
        current_prefetch.reset(token)
        if batch is not None:
            batch.close()
