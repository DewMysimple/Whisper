"""File-local, budgeted ASR confirmation for suspected name and term errors."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from contextlib import nullcontext
import math
import unicodedata

from ..domain.term_review import TermMemory, confirm_term
from ..domain.transcription import InferenceTimings, TranscribedSegment, TranscriptionCancelled
from .audio_chunks import SAMPLE_RATE


_OPTIONAL_ERRORS = (RuntimeError, MemoryError, ValueError, KeyError, IndexError, TypeError, OSError)


class TermReview:
    """A model can outlive a file. Its evidence and review budget cannot."""

    def __init__(self, hotwords: object, *, precision: bool, timings: InferenceTimings | None):
        self._precision = precision
        self._timings = timings
        self._seen: set[str] = set()
        self._attempts: Counter[int] = Counter()
        self._disabled = False
        try:
            self._memory = TermMemory(hotwords)
        except TranscriptionCancelled:
            raise
        except _OPTIONAL_ERRORS:
            self._disable()

    def _disable(self) -> None:
        if self._timings:
            self._timings.term_failures += 1
        self._disabled = True

    def inspect(
        self, segment: TranscribedSegment,
        listen: Callable[[int, int, str | None], TranscribedSegment | None],
    ) -> TranscribedSegment:
        if self._disabled or not segment.words:
            return segment
        timings = self._timings
        per_minute = 2 if self._precision else 1
        repeatable = set()
        with timings.measure("term_review") if timings else nullcontext():
            # No candidate can cite its own window. Repaired terms and prompts
            # must never turn into new independent evidence in a subsequent one.
            try:
                candidates = self._memory.candidates(segment)
                self._memory.observe(segment)
            except TranscriptionCancelled:
                raise
            except _OPTIONAL_ERRORS:
                # No further learning from a potentially inconsistent memory.
                self._disable()
                return segment
            for candidate in candidates:
                if not self._precision and not candidate.explicit:
                    continue
                if timings:
                    timings.term_candidates += 1
                key = unicodedata.normalize("NFKC", candidate.term).casefold()
                repeated = key in self._seen
                if repeated and key not in repeatable:
                    continue
                if not (segment.start <= candidate.start < candidate.end <= segment.end + 1e-6):
                    continue
                # Do not spend the unused budget of a long quiet interval all
                # at once. Cap the whole file as well as each media minute.
                minute = int(candidate.start // 60)
                if self._attempts[minute] >= per_minute or self._attempts.total() >= 8 * per_minute:
                    continue
                start = math.ceil(max(segment.start, candidate.start - 2) * SAMPLE_RATE)
                end = math.floor(min(segment.end, candidate.end + 2) * SAMPLE_RATE)
                if not SAMPLE_RATE <= end - start <= 8 * SAMPLE_RATE:
                    continue
                self._attempts[minute] += 1
                self._seen.add(key)
                repeatable.discard(key)
                if timings:
                    timings.term_reviews += 1
                    timings.dynamic_term_reviews += int(not candidate.explicit)
                try:
                    # Only an explicitly supplied spelling may bias the reread.
                    review = listen(start, end, candidate.term if candidate.explicit else None)
                    if review is None:
                        continue
                    revised = confirm_term(segment, candidate, review)
                except TranscriptionCancelled:
                    raise
                except _OPTIONAL_ERRORS as exc:
                    if isinstance(exc, (RuntimeError, MemoryError)):
                        self._disable()
                        break
                    if timings:
                        timings.term_failures += 1
                    continue
                if revised is not None:
                    segment = revised
                    if timings:
                        timings.term_repairs += 1
                    # A second occurrence in this window still needs its own
                    # timed evidence, and consumes the same limited budget.
                    if self._precision and not repeated:
                        repeatable.add(key)
        return segment
