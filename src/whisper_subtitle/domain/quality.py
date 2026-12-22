"""Recognition quality diagnostics derived from transcribed segments."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any


def build_recognition_quality_diagnostics(
    segments: Sequence[object],
    info: object,
) -> dict[str, Any]:
    """Return the v1 diagnostic carrier without changing recognized text.

    Language and term-audit information share this carrier with decoding metrics.
    For models without decoding diagnostics the v1 required numeric fields remain
    compatibility placeholders, not an assessment. Consumers must consult the
    canonical model capability before interpreting those fields.
    """

    language = getattr(info, "language", None)
    language_probability = _finite_number(
        getattr(info, "language_probability", None)
    )
    return {
        "detected_language": language if isinstance(language, str) and language else None,
        "language_probability": language_probability,
        "segment_count": len(segments),
        "fallback_segment_count": 0,
        "max_temperature": 0.0,
        "low_confidence_count": 0,
        "segments": [],
    }


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


_HOTWORD_SEPARATOR = re.compile(r"[\n,，;；]+")


def hotword_terms(value: object) -> tuple[str, ...]:
    """Return normalized, de-duplicated user-provided hint terms."""
    if not isinstance(value, str):
        return ()
    return tuple(
        dict.fromkeys(
            term.strip() for term in _HOTWORD_SEPARATOR.split(value) if term.strip()
        )
    )


def hotword_audit(value: object, final_text: str) -> dict[str, Any] | None:
    """Bounded diagnostics for the public progress protocol."""
    return audit_and_terms(value, final_text)[0]


def audit_and_terms(value: object, final_text: str) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    """Keep the full recognized terms for layout, separately from the 20-item preview."""
    terms = hotword_terms(value)
    if not terms:
        return None, ()
    normalized = re.sub(r"\s+", "", final_text.casefold())
    matched, missing = [], []
    for term in terms:
        present = re.sub(r"\s+", "", term.casefold()) in normalized
        (matched if present else missing).append(term)
    return {
        "term_count": len(terms),
        "matched_count": len(matched),
        "missing_count": len(missing),
        "matched_terms": matched[:20],
        "missing_terms": missing[:20],
        "omitted_term_count": max(0, len(terms) - 20),
    }, tuple(matched)
