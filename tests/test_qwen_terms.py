"""Controller tests for local term recognition, with no weights, GPU or network."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from tests.test_qwen_engine import make_engine
from whisper_subtitle.domain.alignment import AlignmentError
from whisper_subtitle.domain.transcription import (
    InferenceTimings, TranscribedSegment, TranscribedWord, TranscriptionCancelled,
)
from whisper_subtitle.infrastructure import qwen_engine, qwen_terms
from whisper_subtitle.infrastructure.audio_chunks import SAMPLE_RATE as RATE
from whisper_subtitle.infrastructure.qwen_engine import QwenTokenLimitError
from whisper_subtitle.infrastructure.qwen_trace import capture_windows


def _sentence(text="听说张炜来了", offset=0):
    words = tuple(TranscribedWord(offset + 3 + i / 4, offset + 3.2 + i / 4, c)
                  for i, c in enumerate(text))
    return TranscribedSegment(offset, offset + 8, text, words)


def _setup(monkeypatch, mode=None):
    engine, threads = make_engine()
    pcm = np.linspace(.1, .5, 8 * RATE, dtype=np.float32)
    monkeypatch.setattr(qwen_engine, "decode_media", lambda path: pcm)
    prompts = []
    cancelled = False

    def recognize(chunk, params, prompt, **kwargs):
        nonlocal cancelled
        assert threads.value == 2
        prompts.append(prompt)
        if len(chunk) == len(pcm):
            return "听说张炜来了", "Chinese", "zh"
        assert prompt == "张伟"
        np.testing.assert_array_equal(chunk, pcm[24000:95200])
        if mode == "token":
            raise QwenTokenLimitError()
        if mode == "cancel":
            cancelled = True
        if mode == "exception":
            raise TranscriptionCancelled()
        if mode == "empty":
            return "", None, None
        if mode == "echo":
            return "张伟", "Chinese", "zh"
        return "听说张伟来了", "Chinese", "zh"

    def align(chunk, text, *, offset, duration):
        nonlocal cancelled
        assert threads.value == 2
        if offset:
            assert offset == 1.5 and duration == 4.45
            if mode == "align":
                raise AlignmentError("malformed")
            if mode == "cancel_alignment":
                cancelled = True
        return _sentence(text).words

    engine._recognize_chunk = recognize
    engine._align_chunk = align

    def run(profile="smart", words=True, hints="张伟,云计算"):
        with capture_windows() as traces:
            result, info = engine.transcribe_cancellable(
                "test", recognition_profile=profile, initial_prompt="背景", hotwords=hints,
                word_timestamps=words, vad_filter=False, cancelled=lambda: cancelled,
            )
            value, = result
            trace, = traces
            assert trace.resolved == value
            return trace, info.inference_timings

    return run, threads, prompts


@pytest.mark.parametrize("profile", ["smart", "precision"])
def test_explicit_local_check_preserves_absolute_word_times_and_file_isolation(monkeypatch, profile):
    run, threads, prompts = _setup(monkeypatch)
    for _ in range(2):
        trace, timing = run(profile)
        assert trace.raw == _sentence()
        assert trace.resolved == _sentence("听说张伟来了")
        assert timing.term_candidates == timing.term_reviews == timing.term_repairs == 1
        assert not timing.term_failures and not timing.dynamic_term_reviews
        assert timing.report()["stage_seconds"]["term_review"] > 0
        assert "张" not in str(timing.report())
        assert threads.value == 8
    assert prompts == ["背景\n张伟,云计算", "张伟"] * 2


@pytest.mark.parametrize("profile,words,hints", [
    ("standard", True, "张伟"), ("precision", False, "张伟"),
    ("smart", False, "张伟"), ("smart", True, None),
])
def test_inactive_paths_never_create_term_memory(monkeypatch, profile, words, hints):
    run, _, prompts = _setup(monkeypatch)
    monkeypatch.setattr(qwen_terms, "TermMemory", lambda _: pytest.fail("unexpected memory"))
    trace, timing = run(profile, words, hints)
    assert trace.resolved == trace.raw and len(prompts) == 1
    assert "term_review" not in timing.stage_seconds
    assert not timing.term_candidates


@pytest.mark.parametrize("mode", ["empty", "echo", "token", "align"])
def test_unconfirmed_term_does_not_change_the_original(monkeypatch, mode):
    run, threads, _ = _setup(monkeypatch, mode)
    trace, timing = run()
    assert trace.raw == trace.resolved == _sentence()
    assert timing.term_candidates == timing.term_reviews == 1
    assert timing.term_failures == int(mode in {"token", "align"})
    assert timing.term_repairs == timing.token_retry_count == 0
    assert threads.value == 8


@pytest.mark.parametrize("mode", ["cancel", "cancel_alignment", "exception"])
def test_cancel_during_review_is_terminal_and_restores_threads(monkeypatch, mode):
    run, threads, _ = _setup(monkeypatch, mode)
    with pytest.raises(TranscriptionCancelled):
        run()
    assert threads.value == 8


@pytest.mark.parametrize("step", ["init", "candidates", "observe", "review"])
def test_resource_failure_stops_optional_reviews_only_in_this_file(monkeypatch, step):
    class Broken:
        def __init__(self, hotwords):
            if step == "init":
                raise MemoryError()

        def candidates(self, segment):
            if step == "candidates":
                raise ValueError()
            return [_candidate()]

        def observe(self, segment):
            if step == "observe":
                raise RuntimeError("unavailable")

    def fail(*args):
        assert step == "review"
        raise RuntimeError("allocation failed")

    monkeypatch.setattr(qwen_terms, "TermMemory", Broken)
    timing = InferenceTimings()
    controller = qwen_terms.TermReview("张伟", precision=True, timings=timing)
    for offset in [0, 60, 120]:
        original = _sentence(offset=offset)
        assert controller.inspect(original, fail) is original
    assert timing.term_failures == 1
    assert timing.term_reviews == int(step == "review")


def _candidate(term="张伟", start=3.5, explicit=True):
    return SimpleNamespace(term=term, start=start, end=start + .5, explicit=explicit)


@pytest.mark.parametrize("precision,expected", [(False, []), (True, [None])])
def test_dynamic_words_never_bias_confirmation_or_learn_the_correction(monkeypatch, precision, expected):
    seen, prompts = [], []
    original = _sentence()
    next_window = _sentence(offset=8)

    def candidates(segment):
        assert seen == ([] if segment is original else [original])
        return [_candidate(start=segment.start + 3.5, explicit=False)]

    memory = SimpleNamespace(candidates=candidates, observe=seen.append)
    monkeypatch.setattr(qwen_terms, "TermMemory", lambda _: memory)
    monkeypatch.setattr(qwen_terms, "confirm_term", lambda s, c, r: _sentence("听说张伟来了"))
    timing = InferenceTimings()
    controller = qwen_terms.TermReview("other", precision=precision, timings=timing)

    def reread(a, b, prompt):
        prompts.append(prompt)
        return _sentence()

    assert (controller.inspect(original, reread) != original) == precision
    assert controller.inspect(next_window, reread) is next_window
    assert seen == [original, next_window] and prompts == expected
    assert timing.term_reviews == timing.dynamic_term_reviews == len(expected)


@pytest.mark.parametrize("precision,confirmed,attempts", [(True, True, 2), (True, False, 1), (False, True, 1)])
def test_repeat_needs_its_own_confirmation_and_stays_within_original_segment(monkeypatch, precision,
                                                                              confirmed, attempts):
    memory = SimpleNamespace(candidates=lambda _: [_candidate(start=t) for t in (.25, 7., 7.5)],
                             observe=lambda _: None)
    monkeypatch.setattr(qwen_terms, "TermMemory", lambda _: memory)
    monkeypatch.setattr(qwen_terms, "confirm_term", lambda s, c, r: replace(s) if confirmed else None)
    timing = InferenceTimings()
    reviewer = qwen_terms.TermReview("张伟", precision=precision, timings=timing)
    requests = []

    def listen(start, end, prompt):
        requests.append((start, end))
        return _sentence()

    reviewer.inspect(_sentence(), listen)
    assert requests == [(0, int(2.75 * RATE)), (5 * RATE, 8 * RATE)][:attempts]
    assert timing.term_reviews == attempts
    assert timing.term_repairs == attempts * confirmed


@pytest.mark.parametrize("precision,limit", [(False, 1), (True, 2)])
def test_long_gaps_do_not_increase_per_minute_or_file_budget(monkeypatch, precision, limit):
    def candidates(segment):
        return [_candidate(str(segment.start + n), start=segment.start + n) for n in (1, 3, 5)]

    memory = SimpleNamespace(candidates=candidates, observe=lambda _: None)
    monkeypatch.setattr(qwen_terms, "TermMemory", lambda _: memory)
    timing = InferenceTimings()
    controller = qwen_terms.TermReview("张伟", precision=precision, timings=timing)
    for minute in range(10):
        for delta in (0, 10):
            controller.inspect(_sentence(offset=600 + minute * 60 + delta), lambda *a: None)
        assert timing.term_reviews == limit * min(minute + 1, 8)
    assert not timing.term_repairs
