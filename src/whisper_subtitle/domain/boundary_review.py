"""Reconcile a measured ASR cut with an independently aligned short reread."""
from __future__ import annotations

from dataclasses import replace
import math
import unicodedata

from .transcription import TranscribedSegment, TranscribedWord


Words = tuple[TranscribedWord, ...]
_EDGE_PUNCTUATION = " \t\n\r.,、。!?;:…「」『』“”‘’\"()[]"


def _key(word: TranscribedWord) -> str:
    value = unicodedata.normalize("NFKC", word.word).casefold()
    return value.lstrip(_EDGE_PUNCTUATION.replace(".", "")).rstrip(_EDGE_PUNCTUATION)


def _valid(segment: TranscribedSegment) -> bool:
    if (not segment.words or len(segment.words) < 2
            or not 0 <= segment.start < segment.end < math.inf):
        return False
    previous = segment.start
    for word in segment.words:
        if (not previous <= word.start <= word.end <= segment.end + 1e-6
                or not any(c.isalnum() for c in word.word)):
            return False
        previous = word.end
    return "".join(w.word for w in segment.words).strip() == segment.text.strip()


def _update(segment: TranscribedSegment, words: Words) -> TranscribedSegment:
    # Edits are confined to the seam. Keep punctuation and spacing attached
    # to the original words, including any original outer whitespace.
    text = segment.text
    prefix = text[:len(text) - len(text.lstrip())]
    suffix = text[len(text.rstrip()):]
    return replace(segment, words=words, text=prefix + "".join(w.word for w in words).strip() + suffix)


def _anchor(pair: Words, review: Words, original: Words) -> int | None:
    keys = tuple(map(_key, pair))
    if keys[0] == keys[1]:
        return None
    for words in (original, review):
        positions = [i for i in range(len(words) - 1)
                     if _key(words[i]) == keys[0] and _key(words[i + 1]) == keys[1]]
        if len(positions) != 1:
            return None
    start = positions[0]
    for old, new in zip(pair, review[start:start + 2], strict=True):
        if (min(old.end - old.start, new.end - new.start) < .035
                or abs(old.start - new.start) > .24 or abs(old.end - new.end) > .24
                or min(old.end, new.end) + .04 < max(old.start, new.start)):
            return None
    return start


def _between(left: Words, right: Words, review: Words) -> Words | None:
    """Require two different, uniquely measured flanks on each side."""
    if len(left) < 2 or len(right) < 2 or left[-1].end > right[0].start:
        return None
    original = tuple(w for w in left + right if review[0].start - .24 <= w.start <= review[-1].end + .24)
    i = _anchor(left[-2:], review, original)
    j = _anchor(right[:2], review, original)
    if i is None or j is None or not 0 <= j - i - 2 <= 2:
        return None
    return review[i + 2:j]


def _conflict(removed: Words, kept: Words, review: Words, cut: float) -> bool:
    """Never collapse two non-overlapping utterances, even if identical."""
    same = tuple(map(_key, removed)) == tuple(map(_key, kept))
    if not same and (len(removed) != 1 or _key(removed[0]) in map(_key, review)):
        return False
    if (removed[0].start < cut - .55 or removed[-1].end > cut + .35
            or sum(len(w.word) for w in removed) > 24):
        return False
    measured = False
    for extra, original in zip(removed, kept, strict=True):
        if same:
            for char in extra.word:
                if not char.isalnum() and not char.isspace() and char not in original.word:
                    return False
        duration = extra.end - extra.start
        if not duration and same and original.start < extra.start < original.end:
            continue  # A collapsed stamp alone is insufficient evidence.
        common = min(extra.end, original.end) - max(extra.start, original.start)
        if common < .055 or common < duration * (.4 if same else .6):
            return False
        measured = True
    return measured


def has_timed_conflict(left: TranscribedSegment, right: TranscribedSegment, cut: float) -> bool:
    """Preselect overlapping claims before spending a smart-mode review.

    Use the same acoustic overlap floor as the final decision. This precheck
    cannot authorize any edit. Exact, weaker overlap has already been reconciled.
    """
    a, b = left.words, right.words
    if not a or not b or a[-1].end <= b[0].start:
        return False
    return any(
        len(removed) >= count + 2 and len(kept) >= max(count, 2)
        and _conflict(removed[-count:] if tail else removed[:count],
                      kept[:count] if tail else kept[-count:], (), cut)
        for count in (1, 2)
        for removed, kept, tail in ((a, b, True), (b, a, False))
    )


def _space(a: TranscribedWord, b: TranscribedWord) -> str:
    if a.word[-1].isspace() or b.word[0].isspace():
        return ""
    return " " if _key(a).isascii() and _key(b).isascii() else ""


def _fill(left: TranscribedSegment, right: TranscribedSegment, missing: Words, cut: float):
    before, after = left.words[-1], right.words[0]
    keys = set(map(_key, missing))
    if (len(keys) != len(missing) or keys.intersection(map(_key, left.words[-2:] + right.words[:2]))
            or after.start - before.end > .85 or missing[0].start < cut - .55
            or missing[-1].end > cut + .55 or sum(len(w.word) for w in missing) > 24):
        return None
    # Only intersect observed intervals. Do not shift existing words, extend
    # audio beyond a window, or make up timestamps to create room.
    additions = [[], []]
    for word in missing:
        start = max(before.end, word.start)
        end = min(after.start, word.end)
        low, high = max(start, right.start), min(end, left.end)
        side = int(end - low > high - start)
        start, end = (low, end) if side else (start, high)
        if end - start < max(.045, .5 * (word.end - word.start)):
            return None
        additions[side].append(replace(word, start=start, end=end))
    a, b = additions
    if a:
        a[0] = replace(a[0], word=_space(before, a[0]) + a[0].word)
        left = _update(left, left.words + tuple(a))
    if b:
        b[-1] = replace(b[-1], word=b[-1].word + _space(b[-1], after))
        right = _update(right, tuple(b) + right.words)
    return left, right


def reconcile_boundary(
    left: TranscribedSegment, right: TranscribedSegment, review: TranscribedSegment, cut: float,
) -> tuple[TranscribedSegment, TranscribedSegment] | None:
    """Allow one bounded insertion or one proven overlapping extra at a seam.

    The caller has already applied exact timed deduplication. A reread can
    supply evidence for an edit, never a replacement transcript. Abstain on
    disagreement, ambiguity or insufficient independent timing.
    """
    if (not all(map(_valid, (left, right, review))) or not review.start < cut < review.end
            or abs(left.end - cut) > 1e-6 or not left.start < right.start < right.end
            or not cut - .501 <= right.start <= cut + .55 or cut >= right.end):
        return None
    a, b, heard = left.words, right.words, review.words
    if a[-1].end <= b[0].start:
        missing = _between(a, b, heard)
        return _fill(left, right, missing, cut) if missing else None
    edits = []
    for count in (1, 2):
        if (_between(a, b[count:], heard) == ()
                and _conflict(b[:count], a[-count:], heard, cut)):
            edits.append((left, _update(right, b[count:])))
        # When both copies agree, preserve the first occurrence as in the
        # original exact overlap reconciliation.
        if (tuple(map(_key, a[-count:])) != tuple(map(_key, b[:count]))
                and _between(a[:-count], b, heard) == ()
                and _conflict(a[-count:], b[:count], heard, cut)):
            edits.append((_update(left, a[:-count]), right))
    return edits[0] if len(edits) == 1 else None
