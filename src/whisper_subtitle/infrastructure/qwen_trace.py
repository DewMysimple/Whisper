"""Track Qwen cuts for local review, with optional in-memory evaluation capture."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from ..domain.transcription import TranscribedSegment
from .audio_chunks import SAMPLE_RATE


@dataclass(frozen=True, slots=True)
class WindowTrace:
    """One completed leaf, including empty and entirely deduplicated windows.

    All positions are absolute sample offsets in the decoded 16 kHz stream.
    The left cut is the previous leaf's end, before any overlap or trimming.
    A start or a VAD gap has no such shared cut.
    """

    start: int
    end: int
    kind: str
    overlap_samples: int
    cut_sample: int | None
    raw: TranscribedSegment
    resolved: TranscribedSegment | None
    retry_depth: int
    retry_reason: str | None
    boundary_review: str | None = None


_sink: ContextVar[list[WindowTrace] | None] = ContextVar("qwen_window_trace", default=None)


@contextmanager
def capture_windows() -> Iterator[list[WindowTrace]]:
    """Consume a file's iterator in this scope. No text is logged or persisted."""
    windows: list[WindowTrace] = []
    token = _sink.set(windows)
    try:
        yield windows
    finally:
        _sink.reset(token)


class WindowRecorder:
    """Per-file state. Batched lookahead may plan several cuts before decoding."""

    def __init__(self, sink: list[WindowTrace] | None):
        self._sink = sink
        self._cuts: dict[int, str] = {}
        self._retries: dict[int, tuple[int, str]] = {}
        self._previous_end: int | None = None

    def cut(self, start: int, kind: str) -> None:
        self._cuts[start] = kind

    def precedes_hard_cut(self, end: int) -> bool:
        # The current cut was consumed by observe(). Any remaining cut at
        # or before this end starts the next (possibly overlapping) window.
        return any(start <= end and kind in {"hard", "retry_hard"}
                   for start, kind in self._cuts.items())

    def retry(self, start: int, midpoint: int, kind: str, depth: int, reason: str) -> None:
        # The first child inherits the parent's left edge, including overlap.
        self.cut(midpoint, kind)
        self._retries[start] = self._retries[midpoint] = (depth, reason)

    def observe(self, raw: TranscribedSegment, resolved: TranscribedSegment | None) -> WindowTrace:
        # Engine raw bounds are sample / SAMPLE_RATE, never aligned word times.
        start, end = round(raw.start * SAMPLE_RATE), round(raw.end * SAMPLE_RATE)
        kind = self._cuts.pop(start, "start" if self._previous_end is None else "vad_gap")
        cut = None if kind in {"start", "vad_gap"} else self._previous_end
        depth, reason = self._retries.pop(start, (0, None))
        self._previous_end = end
        return WindowTrace(
            start, end, kind, max(0, cut - start) if cut is not None else 0,
            cut, raw, resolved, depth, reason,
        )

    def record(self, window: WindowTrace) -> None:
        if self._sink is not None and _sink.get() is self._sink:
            self._sink.append(window)


def window_recorder(*, for_review: bool = False) -> WindowRecorder | None:
    sink = _sink.get()
    return WindowRecorder(sink) if sink is not None or for_review else None
