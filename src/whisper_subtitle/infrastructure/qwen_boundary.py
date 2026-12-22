"""Bounded local review of adjacent Qwen windows with measured word times."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace

from ..domain.boundary_review import has_timed_conflict, reconcile_boundary
from ..domain.transcription import InferenceTimings, TranscribedSegment, TranscriptionCancelled
from .audio_chunks import SAMPLE_RATE
from .qwen_trace import WindowTrace


class BoundaryReview:
    """Per-file budget. Inspect the resolved text without feeding it back to ASR."""

    def __init__(self, timings: InferenceTimings | None, *, conflicts_only: bool = False):
        self._conflicts_only = conflicts_only
        self._last_minute = -1
        self._timings = timings
        self._last_end = 0
        self._attempts = 0
        self._disabled = False

    def inspect(
        self, left: WindowTrace, right: WindowTrace,
        listen: Callable[[int, int], TranscribedSegment | None],
    ) -> tuple[WindowTrace, WindowTrace]:
        cut = right.cut_sample
        if cut is None or right.kind not in {"hard", "retry_hard"}:
            return left, right

        def keep(decision: str):
            return left, replace(right, boundary_review=decision)

        # Both halves need evidence. Never retrieve audio from a VAD gap,
        # retry's neighboring child, or an already reviewed interval.
        a, b = left.resolved, right.resolved
        if not a or not b or len(a.words or ()) < 2 or len(b.words or ()) < 2:
            return keep("anchors")
        if self._conflicts_only and not has_timed_conflict(a, b, cut / SAMPLE_RATE):
            return keep("no_conflict")
        start = max(left.start, cut - 3 * SAMPLE_RATE)
        end = min(right.end, cut + 3 * SAMPLE_RATE)
        if min(cut - start, end - cut) < SAMPLE_RATE or start < self._last_end:
            return keep("short")
        if a.words[-1].end < cut / SAMPLE_RATE - 1.5 or b.words[0].start > cut / SAMPLE_RATE + 1.5:
            return keep("distant")
        # At most one allowance per started minute, no more than twelve per file.
        minute = (cut - 1) // (60 * SAMPLE_RATE)
        if self._disabled or self._attempts >= 12 or minute <= self._last_minute:
            return keep("budget")
        self._last_minute = minute
        self._last_end = end
        self._attempts += 1
        timings = self._timings
        if timings:
            timings.boundary_reviews += 1
        try:
            with timings.measure("boundary_review") if timings else nullcontext():
                review = listen(start, end)
                if review is None:
                    return keep("empty_or_invalid")
                pair = reconcile_boundary(a, b, review, cut / SAMPLE_RATE)
        except TranscriptionCancelled:
            raise
        except (RuntimeError, MemoryError, ValueError, KeyError, IndexError, TypeError) as error:
            # A failed optional inference never discards successful primary ASR.
            # Stop additional calls on resource failures for the rest of this file.
            self._disabled = isinstance(error, (RuntimeError, MemoryError))
            if timings:
                timings.boundary_failures += 1
            return keep("failed")
        if pair is None:
            return keep("unchanged")
        if timings:
            timings.boundary_repairs += 1
        return replace(left, resolved=pair[0]), replace(right, resolved=pair[1], boundary_review="repaired")
