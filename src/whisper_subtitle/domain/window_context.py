"""Per-file evidence for prompts, review and reconciling overlapping ASR windows."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping
from dataclasses import replace

from .quality import hotword_terms
from .transcription import TranscribedSegment


_LATIN = re.compile(r"(?<![a-zA-Z0-9])[A-Za-z][A-Za-z0-9.+#-]{2,35}(?![a-zA-Z0-9])")
_HAN = re.compile(r"[\u3400-\u9fff]")
_LOOP = re.compile(r"(.{3,36}?)\1{4,}")


def _lexical(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def review_reason(text: str, seconds: float) -> str | None:
    """Conservative signals, never used as a confidence score or deletion rule."""
    lexical = _lexical(text)
    if not lexical:
        return "empty"
    if len(lexical) >= 36 and len(lexical) > 32 * seconds:
        return "density"
    if len(lexical) >= 20 and (loop := _LOOP.search(lexical)):
        if len(loop.group()) > len(lexical) / 2:
            return "loop"
    return None


def context_terms(previous: TranscribedSegment | None, start: float) -> tuple[str, ...]:
    """Carry only distinctive lexical hints from one adjacent, plausible window."""
    if not previous or start - previous.end > 1.5:
        return ()
    if previous.words and start - previous.words[-1].end > 1.5:
        return ()
    if review_reason(previous.text, previous.end - previous.start):
        return ()
    text = re.sub(r"(?i)(?:https?://|www\.)[a-z0-9./_?#&%=-]+", " ", previous.text[-256:])
    mixed = _HAN.search(text) is not None
    tokens = [token.rstrip(".-") for token in _LATIN.findall(text)]
    counts = Counter(token.casefold() for token in tokens)
    found: dict[str, str] = {}
    for token in reversed(tokens):
        key = token.casefold()
        if len(key) < 3:
            continue
        # Avoid carrying generic sentence fragments, single initials and URLs.
        distinctive = (re.search(r"[a-z][A-Z]|[A-Za-z][0-9]|[+#]", token)
                       or token.isupper() or (mixed and token[0].isupper() and len(key) >= 5))
        if distinctive and (mixed or counts[key] >= 2):
            found.setdefault(key, token)
        if len(found) == 4:
            break
    return tuple(reversed(found.values()))


def recognition_prompt(
    params: Mapping[str, object], previous: TranscribedSegment | None = None, start: float = 0,
) -> str | None:
    """Preserve explicit hints verbatim. Never insert a transcript as a prompt."""
    explicit = "\n".join(str(params[k]) for k in ("initial_prompt", "hotwords") if params.get(k))
    hints = []
    remaining = min(96, 4000 - len(explicit))
    for term in context_terms(previous, start):
        if term.casefold() not in explicit.casefold() and len(term) + 2 <= remaining:
            hints.append(term)
            remaining -= len(term) + 2
    return "\n".join(filter(None, (explicit, ", ".join(hints)))) or None


def reconcile_overlap(
    previous: TranscribedSegment | None, current: TranscribedSegment,
) -> TranscribedSegment | None:
    """Remove only the same aligned words in the shared audio, never adjacent echoes."""
    if not (previous and previous.words and current.words and previous.end > current.start):
        return current
    left = [w for w in previous.words if w.end > current.start]
    right = [w for w in current.words if w.start < previous.end]
    for count in range(min(len(left), len(right)), 0, -1):
        pairs = zip(left[-count:], right[:count], strict=True)
        for a, b in pairs:
            common = min(a.end, b.end) - max(a.start, b.start)
            if (common <= 0 or 2 * common < min(a.end - a.start, b.end - b.start)
                    or not _lexical(a.word) or _lexical(a.word) != _lexical(b.word)):
                break
        else:
            words = current.words[count:]
            if not words:
                return None
            return replace(current, start=words[0].start, words=words,
                           text="".join(w.word for w in words).strip())
    return current


def prefer_review(original: str, candidate: str, seconds: float, terms=None) -> bool:
    """Require corroborating text or an empty first pass with energy evidence."""
    a, b = _lexical(original), _lexical(candidate)
    if not b or a == b or review_reason(candidate, seconds):
        return False
    if not a:
        # Never substitute a bare prompt term for a missed utterance.
        return len(b) >= 3 and all(b != _lexical(term) for term in hotword_terms(terms))
    if len(b) > len(a) or len(b) < min(4, len(a)):
        return False
    common = sum((Counter(a) & Counter(b)).values())
    return common >= .85 * len(b) and (a[:3] in b or b[:3] in a)
