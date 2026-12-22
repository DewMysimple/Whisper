"""Inference-library-neutral transcription boundary."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, Protocol, runtime_checkable


class TranscriptionCancelled(RuntimeError):
    """Internal cooperative cancellation, never a successful partial result."""


@dataclass(frozen=True, slots=True)
class TranscribedWord:
    start: float
    end: float
    word: str


@dataclass(frozen=True, slots=True)
class TranscribedSegment:
    start: float
    end: float
    text: str
    words: tuple[TranscribedWord, ...] | None = None


@dataclass(slots=True)
class InferenceTimings:
    """Per-file engine diagnostics, including work on unsuccessful attempts."""

    stage_seconds: dict[str, float] = field(default_factory=dict)
    generation_calls: int = 0
    window_count: int = 0
    selected_window_seconds: float = 0.0
    token_retry_count: int = 0
    alignment_retry_count: int = 0
    context_windows: int = 0
    review_count: int = 0
    accepted_reviews: int = 0
    boundary_reviews: int = 0
    boundary_repairs: int = 0
    boundary_failures: int = 0
    term_candidates: int = 0
    term_reviews: int = 0
    dynamic_term_reviews: int = 0
    term_repairs: int = 0
    term_failures: int = 0
    overlap_removed_words: int = 0
    batch_calls: int = 0
    batch_sizes: dict[str, int] = field(default_factory=dict)
    batch_fallbacks: int = 0
    batch_prompt_retries: int = 0

    @contextmanager
    def measure(self, stage: str) -> Iterator[None]:
        started = monotonic()
        try:
            yield
        finally:
            self.stage_seconds[stage] = self.stage_seconds.get(stage, 0) + (monotonic() - started)

    def report(self) -> dict[str, object]:
        return {
            "stage_seconds": self.stage_seconds,
            "generation_calls": self.generation_calls,
            "window_count": self.window_count,
            "selected_window_seconds": self.selected_window_seconds,
            "token_retry_count": self.token_retry_count,
            "alignment_retry_count": self.alignment_retry_count,
            "context_windows": self.context_windows,
            "review_count": self.review_count,
            "accepted_reviews": self.accepted_reviews,
            "boundary_reviews": self.boundary_reviews,
            "boundary_repairs": self.boundary_repairs,
            "boundary_failures": self.boundary_failures,
            "term_candidates": self.term_candidates,
            "term_reviews": self.term_reviews,
            "dynamic_term_reviews": self.dynamic_term_reviews,
            "term_repairs": self.term_repairs,
            "term_failures": self.term_failures,
            "overlap_removed_words": self.overlap_removed_words,
            "batch_calls": self.batch_calls,
            "batch_sizes": self.batch_sizes,
            "batch_fallbacks": self.batch_fallbacks,
            "batch_prompt_retries": self.batch_prompt_retries,
        }


@dataclass(slots=True)
class TranscriptionInfo:
    duration: float
    language: str | None = None
    language_probability: float | None = None
    inference_timings: InferenceTimings | None = None


@runtime_checkable
class TranscriptionEngine(Protocol):
    """Port implemented by concrete speech-to-text inference adapters."""

    def transcribe(
        self,
        media_path: str,
        **options: Any,
    ) -> tuple[Iterable[Any], Any]:
        """Transcribe one media path with preset-specific options."""


@runtime_checkable
class CancellableTranscriptionEngine(TranscriptionEngine, Protocol):
    def transcribe_cancellable(self, media_path: str, *, cancelled: Callable[[], bool], **options: Any) -> tuple[Iterable[Any], Any]:
        """Optional internal capability; cancellation is not a preset option."""
