"""Conservative cleanup of exact Qwen decoding loops."""

from __future__ import annotations

from collections.abc import Sequence
import re


# A speaker may intentionally repeat a phrase two or three times. Without
# independent timings, require at least four copies of the same fragment.
_MIN_LOOP_COPIES = 4
_ADDITIONAL_COPIES = "{%d,}" % (_MIN_LOOP_COPIES - 1)
_INNER_REPETITION_PATTERN = re.compile(
    r"(?P<phrase>[\u3400-\u9fff]{2,6}?)(?P=phrase)" + _ADDITIONAL_COPIES
)
_PHRASE_REPETITION_PATTERN = re.compile(
    r"(?P<phrase>[\u3400-\u9fff]{4,32}?)"
    r"(?:[\s，,。.!！？?；;：:、]*(?P=phrase))" + _ADDITIONAL_COPIES
)
_ENGLISH_PHRASE_REPETITION_PATTERN = re.compile(
    r"(?P<phrase>\b[\w’'-]+(?:\s+[\w’'-]+){1,7}?)"
    r"(?:[\s,.!?;:]+(?P=phrase)(?![\w’'-]))" + _ADDITIONAL_COPIES,
    re.IGNORECASE,
)


def _keep_emphasis(match: re.Match[str]) -> str:
    phrase = match["phrase"]
    # A sustained syllable or laughter is not a repeated multi-character phrase.
    return match[0] if len(set(phrase)) == 1 else phrase


def clean_inner_repetition(text: str) -> str:
    """Collapse uninterrupted loops of a short Chinese fragment."""
    return _INNER_REPETITION_PATTERN.sub(_keep_emphasis, text)


def clean_phrase_repetition(text: str) -> str:
    """Collapse exact Chinese or English phrase loops, preserving short repeats."""
    text = _PHRASE_REPETITION_PATTERN.sub(_keep_emphasis, text)
    return _ENGLISH_PHRASE_REPETITION_PATTERN.sub(r"\g<phrase>", text)


def repetition_mask(
    lines: Sequence[str], spans: Sequence[tuple[float, float]] | None = None
) -> list[bool]:
    """Keep independent spoken intervals even if their normalized text matches."""
    if spans is not None and len(spans) != len(lines):
        raise ValueError("each line must have one time span")
    keep = [True] * len(lines)
    start = 0
    for index in range(1, len(lines) + 1):
        if index < len(lines) and lines[index] == lines[start]:
            if spans is None:
                continue
            left_start, left_end = spans[index - 1]
            right_start, right_end = spans[index]
            # Sentence splitting can assign a single source interval to many
            # lines. Only advancing, non-overlapping timings prove separation.
            if not left_start < left_end <= right_start < right_end:
                continue
        if index - start >= _MIN_LOOP_COPIES:
            keep[start + 1 : index] = [False] * (index - start - 1)
        start = index
    return keep


def clean_repetition(lines: Sequence[str]) -> list[str]:
    """Remove only consecutive loops without independent timing evidence."""
    return [line for line, keep in zip(lines, repetition_mask(lines)) if keep]
