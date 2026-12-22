"""Recognition quality diagnostics derived from transcribed segments."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any
from unicodedata import normalize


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
_PREVIEW_LIMIT = 20
_HAN = r"\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af"
_WORD = rf"[^\W{_HAN}]+"
# Keep identifiers, versions, .NET, C++, C# and Wi-Fi intact. Han characters
# are individual tokens. Only horizontal whitespace disappears between tokens.
_TOKEN = re.compile(rf"[{_HAN}]|\.?{_WORD}(?:(?:[.-]|[+#]+){_WORD})*[+#]*|[^\s]|[\r\n]")
_HAN_TERM = re.compile(rf"[{_HAN}]{{3,}}")


def hotword_terms(value: object) -> tuple[str, ...]:
    """Return normalized, de-duplicated user-provided hint terms."""
    if not isinstance(value, str):
        return ()
    return tuple(
        dict.fromkeys(
            term.strip() for term in _HOTWORD_SEPARATOR.split(value) if term.strip()
        )
    )


def fold_hotword_text(text: str) -> str:
    """Apply the same comparison spelling to terms, ASR text and subtitle units."""
    return normalize("NFKC", text).casefold().replace("\u2010", "-")


@dataclass(slots=True)
class _Prefix:
    children: dict[str, _Prefix] = field(default_factory=dict)
    labels: list[str] = field(default_factory=list)


def hotword_matches(folded_text: str, terms: Sequence[str]) -> Iterator[tuple[str, int, int]]:
    """Return original labels and half-open offsets into the folded string."""
    # Share scans for terms starting with the same surname or technical prefix.
    exact, han = _Prefix(), _Prefix()
    for term in terms:
        tokens = _TOKEN.findall(fold_hotword_text(term))
        if not any(c.isalnum() for token in tokens for c in token):
            continue
        node = han if _HAN_TERM.fullmatch("".join(tokens)) else exact
        for token in tokens:
            node = node.children.setdefault(token, _Prefix())
        node.labels.append(term)

    for first in _TOKEN.finditer(folded_text):
        for root in (exact, han):
            node = root.children.get(first[0])
            if node is None:
                continue
            for term in node.labels:
                yield term, first.start(), first.end()
            if not node.children:
                continue
            # Only long Han terms tolerate one inserted enumeration comma.
            allow_pause = root is han
            for token in _TOKEN.finditer(folded_text, first.end()):
                if allow_pause and token[0] == "、":
                    allow_pause = False
                    continue
                node = node.children.get(token[0])
                if node is None:
                    break
                for term in node.labels:
                    yield term, first.start(), token.end()
                if not node.children:
                    break


def hotword_audit(value: object, final_text: str) -> dict[str, Any] | None:
    """Bounded diagnostics for the public progress protocol."""
    return audit_and_terms(value, final_text)[0]


def audit_and_terms(value: object, final_text: str) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    """Keep the full recognized terms for layout, separately from the 20-item preview."""
    terms = hotword_terms(value)
    if not terms:
        return None, ()
    present = {term for term, _, _ in hotword_matches(fold_hotword_text(final_text), terms)}
    matched, missing = [], []
    for term in terms:
        (matched if term in present else missing).append(term)
    hits, misses = matched[:_PREVIEW_LIMIT], missing[:_PREVIEW_LIMIT]
    return {
        "term_count": len(terms),
        "matched_count": len(matched),
        "missing_count": len(missing),
        "matched_terms": hits,
        "missing_terms": misses,
        "omitted_term_count": len(terms) - len(hits) - len(misses),
    }, tuple(matched)
