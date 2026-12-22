"""A seam edit must be local, unambiguous and supported by aligned audio."""
from dataclasses import replace
from itertools import pairwise
import math

import pytest

from whisper_subtitle.domain.boundary_review import reconcile_boundary
from whisper_subtitle.domain.transcription import TranscribedSegment, TranscribedWord


def _segment(start, end, *items):
    words = tuple(TranscribedWord(*w) for w in items)
    return TranscribedSegment(start, end, "".join(w.word for w in words).strip(), words)


LEFT = ((1.2, 1.4, "请"), (1.4, 1.7, "先，"))
RIGHT = ((2.3, 2.5, "文"), (2.5, 2.7, "件。"))
OPEN = ((1.8, 1.97, "打"), (2.05, 2.2, "开"))


def _check(left, right, review, cut=2):
    a, b = reconcile_boundary(left, right, review, cut)
    for original, revised in ((left, a), (right, b)):
        assert (original.start, original.end) == (revised.start, revised.end)
        assert all(original.start <= word.start < word.end <= original.end for word in revised.words)
        assert revised.text.strip() == "".join(w.word for w in revised.words).strip()
    assert all(prev.end <= word.start for prev, word in pairwise(a.words + b.words))
    assert reconcile_boundary(a, b, review, cut) is None
    return a, b


def test_restore_two_words_on_opposite_sides_and_preserve_punctuation():
    left, right = _segment(1, 2, *LEFT), _segment(2, 3, *RIGHT)
    review = _segment(1, 3, *LEFT, *OPEN, *RIGHT)
    a, b = _check(left, right, review)
    assert a.text == "请先，打" and b.text == "开文件。"
    assert a.words[:-1] == left.words and b.words[1:] == right.words
    assert a.words[-1] == review.words[2] and b.words[0] == review.words[3]


def test_crossing_token_keeps_measured_times_when_right_window_has_overlap():
    left, right = _segment(1, 2, *LEFT), _segment(1.76, 3, *RIGHT)
    review = _segment(1, 3, *LEFT, (1.8, 2.1, "看"), *RIGHT)
    a, b = _check(left, right, review)
    assert a is left and b.words[0] == review.words[2]
    _, b = _check(left, replace(right, start=2), _segment(1, 3, *LEFT, (1.95, 2.1, "看"), *RIGHT))
    assert b.words[0] == TranscribedWord(2, 2.1, "看")


def test_english_separators_casing_and_existing_within_window_whitespace_survive():
    left = _segment(1, 2, (1.1, 1.35, "Select"), (1.38, 1.65, "  project,"))
    right = _segment(2, 3, (2.3, 2.5, "new"), (2.6, 2.9, " window!"))
    review = _segment(1, 3, (1.1, 1.37, "select"), (1.4, 1.65, " project"), (1.78, 1.98, "open"),
                      (2.02, 2.25, " a"), (2.3, 2.5, " NEW"), (2.6, 2.9, " window"))
    a, b = _check(left, right, review)
    assert a.text == "Select  project, open"
    assert b.text == "a new window!"
    assert a.words[:-1] == left.words and b.words[1:] == right.words


@pytest.mark.parametrize("middle", [
    (), ((1.8, 1.8, "看"),), ((1.84, 1.88, "看"),),
    ((1.5, 1.64, "看"),), ((1.8, 2.16, "文"),),
    ((1.8, 1.9, "看"), (1.94, 2.2, "看")), ((1.9, 2.1, "a" * 25),),
    ((1.75, 1.85, "查"), (1.9, 2.1, "看"), (2.12, 2.21, "新")),
])
def test_refuse_zero_weak_repeating_and_unbounded_candidates(middle):
    review = _segment(1, 3, *LEFT, *middle, *RIGHT)
    assert reconcile_boundary(_segment(1, 2, *LEFT), _segment(2, 3, *RIGHT), review, 2) is None


def test_prune_overlapping_spurious_first_token_with_both_anchors():
    a = ((1.45, 1.65, "选"), (1.8, 1.96, "择。"))
    b = ((2., 2.08, "保"), (2.16, 2.24, "存、"))
    left, right = _segment(1, 2, *a), _segment(1.76, 3, (1.76, 1.92, "则"), *b)
    review = _segment(1, 3, *a, *b)
    x, y = _check(left, right, review)
    assert x is left and y.text == "保存、"
    assert y.words == right.words[1:]
    # A full utterance in non-overlapping time cannot be removed by a reread.
    later = _segment(1.76, 3, (1.96, 2., "则"), *b)
    assert reconcile_boundary(left, later, review, 2) is None
    assert reconcile_boundary(left, right, _segment(1, 3, *a, (1.96, 2., "则"), *b), 2) is None


def test_prune_only_spurious_tail_when_first_pass_and_review_agree_on_the_next_word():
    left = _segment(1, 2, (1., 1.25, "Close"), (1.26, 1.7, " preview,"), (1.72, 2., " stop."))
    right = _segment(1.76, 3, (1.76, 2.16, "Start"), (2.16, 2.72, " playback."))
    review = _segment(1, 3, (1., 1.27, "close"), (1.27, 1.72, " preview"), (1.76, 2.16, " start"),
                      (2.18, 2.74, " playback"))
    a, b = _check(left, right, review)
    assert a.text == "Close preview," and b is right
    assert a.words == left.words[:-1]


def test_duplicate_pair_can_have_one_collapsed_stamp_but_not_two():
    left = _segment(1, 2, (1.64, 1.8, "预"), (1.8, 1.96, "览。"))
    b = ((2., 2.08, "字"), (2.16, 2.24, "幕。"))
    right = _segment(1.76, 3, (1.76, 1.76, "预"), (1.76, 1.92, "览"), *b)
    review = _segment(1, 3, (1.68, 1.78, "预"), (1.8, 1.92, "览"), *b)
    a, y = _check(left, right, review)
    assert a is left and y.text == "字幕。"
    collapsed = _segment(1.76, 3, (1.76, 1.76, "预"), (1.85, 1.85, "览"), *b)
    assert reconcile_boundary(left, collapsed, review, 2) is None


def test_intentional_repetitions_require_both_timing_conflict_and_reread_confirmation():
    a = ((1.36, 1.65, "快"), (1.78, 1.94, "看"))
    left = _segment(1, 2, *a)
    review = _segment(1, 3, *a, *RIGHT)
    for word in ((2., 2.2, "看"), (1.91, 2.1, "看"), (1.8, 1.9, "看！")):
        assert reconcile_boundary(left, _segment(1.76, 3, word, *RIGHT), review, 2) is None
    right = _segment(1.76, 3, (1.85, 1.95, "看"), *RIGHT)
    repeated = _segment(1, 3, *a, (1.95, 2.1, "看"), *RIGHT)
    assert reconcile_boundary(left, right, repeated, 2) is None


def test_reject_ambiguous_anchors_substitutions_and_timing_drift():
    left, right = _segment(1, 2, *LEFT), _segment(2, 3, *RIGHT)
    again = ((1., 1.1, "请"), (1.1, 1.18, "先"))
    review = _segment(1, 3, *LEFT, *OPEN, *RIGHT)
    earlier = _segment(.5, 3, (.55, .7, "请"), (.7, .8, "先"), *OPEN, *RIGHT)
    repeated = _segment(1, 3, *again, *LEFT, *OPEN, *RIGHT)
    changed = _segment(1, 3, LEFT[0], (1.4, 1.7, "仙"), *OPEN, *RIGHT)
    for candidate in (earlier, repeated, changed):
        assert reconcile_boundary(left, right, candidate, 2) is None
    assert reconcile_boundary(_segment(1, 2, *again, *LEFT), right, review, 2) is None
    assert reconcile_boundary(_segment(1, 2, LEFT[1]), right, review, 2) is None


def test_reject_invalid_timing_incomplete_words_or_a_different_cut():
    left, right = _segment(1, 2, *LEFT), _segment(2, 3, *RIGHT)
    review = _segment(1, 3, *LEFT, *OPEN, *RIGHT)
    for cut in (1.89, 2.11, -1, math.nan, math.inf):
        assert reconcile_boundary(left, right, review, cut) is None
    for segment in (replace(left, text="不一致"), replace(left, words=None),
                    _segment(1, 2, *reversed(LEFT)), _segment(1, 2, LEFT[0], (1.5, 2.1, "先")),
                    _segment(1, 2, LEFT[0], (1.5, math.nan, "先"))):
        assert reconcile_boundary(segment, right, review, 2) is None
