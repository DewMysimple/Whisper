"""Exercise Qwen's bounded seam review with simulated CPU generation and real cuts."""

from dataclasses import replace

import numpy as np
import pytest

from tests.test_qwen_engine import make_engine
from whisper_subtitle.domain.alignment import AlignmentError
from whisper_subtitle.domain.transcription import TranscribedWord, TranscriptionCancelled
from whisper_subtitle.infrastructure import qwen_engine
from whisper_subtitle.infrastructure.audio_chunks import SAMPLE_RATE as RATE
from whisper_subtitle.infrastructure.qwen_engine import QwenTokenLimitError
from whisper_subtitle.infrastructure.qwen_trace import capture_windows


def _setup(monkeypatch, *, seconds=9):
    engine, threads = make_engine()
    engine.model_name = "qwen3-asr-1.7b"
    audio = np.linspace(.1, .2, RATE * seconds, dtype=np.float32)
    monkeypatch.setattr(qwen_engine, "decode_media", lambda path: audio)
    return engine, threads, audio


@pytest.mark.parametrize("model", ["1.7b", "0.6b"])
@pytest.mark.parametrize("profile", ["standard", "smart", "precision"])
@pytest.mark.parametrize("words", [False, True])
def test_profile_overlap_is_file_local_and_requires_measured_words(monkeypatch, model, profile, words):
    engine, _, _ = _setup(monkeypatch)
    engine.model_name = f"qwen3-asr-{model}"
    # A single word cannot anchor a repair.
    engine._align_chunk = lambda _, text, *, offset, duration: (
        TranscribedWord(offset, offset + duration, text),
    )
    for options in ({"recognition_profile": profile}, {}):
        with capture_windows() as traces:
            stream, info = engine.transcribe("test", word_timestamps=words, vad_filter=False,
                                             chunk_length=5, **options)
            assert len(list(stream)) == 2
        assert info.inference_timings.boundary_reviews == 0
        assert traces[1].overlap_samples == (3840 if words else 0)
        assert traces[1].boundary_review == ("anchors" if profile != "standard" and words and options else None)
    with pytest.raises(ValueError):
        engine.transcribe("test", recognition_profile="invalid")


def _words():
    return tuple(TranscribedWord(t, t + .16, word) for t, word in zip(
        (4., 4.25, 4.50, 4.78, 5.04, 5.29, 5.54), "刚刚学会打篮球", strict=True,
    ))


def _exercise(monkeypatch, *, failure=None, capture=True, retry=False):
    engine, threads, audio = _setup(monkeypatch, seconds=10 if retry else 9)
    cancelled = False
    words = _words()
    left, right = words[:3], words[4:]
    calls = []

    def recognize(chunk, params, prompt, **kwargs):
        nonlocal cancelled
        assert threads.value == 2
        if len(chunk) == len(audio):
            assert retry
            raise QwenTokenLimitError("synthetic retry")
        if prompt is None:
            calls.append("review")
            np.testing.assert_array_equal(chunk, audio[2 * RATE:8 * RATE])
            if failure == "token":
                raise QwenTokenLimitError("saturated")
            if failure == "cancel_generation":
                cancelled = True
            if failure == "runtime":
                raise RuntimeError("bad model output")
            if failure == "empty":
                return "", None, None
            if failure == "cancel_exception":
                raise TranscriptionCancelled()
            result = left + right if failure == "already_correct" else words
        else:
            assert prompt == "背景"
            calls.append("window")
            result = left if chunk[0] == audio[0] else right
        return "".join(w.word for w in result), "Chinese", "zh"

    def align(chunk, text, *, offset, duration):
        nonlocal cancelled
        if offset == 2:
            assert duration == 6
            calls.append("review_alignment")
            if failure == "alignment":
                raise AlignmentError("invalid review alignment")
            if failure == "cancel_alignment":
                cancelled = True
            return left + right if failure == "already_correct" else words
        return left if offset == 0 else right

    engine._recognize_chunk = recognize
    engine._align_chunk = align

    def transcribe():
        stream, info = engine.transcribe_cancellable(
            "test", recognition_profile="precision", initial_prompt="背景", chunk_length=12 if retry else 5,
            vad_filter=False, word_timestamps=True, cancelled=lambda: cancelled,
        )
        return list(stream), info.inference_timings

    if failure and failure.startswith("cancel"):
        with capture_windows() as traces:
            with pytest.raises(TranscriptionCancelled):
                transcribe()
            assert not traces
            assert threads.value == 8
            assert ("review_alignment" in calls) == (failure == "cancel_alignment")
        return
    if capture:
        with capture_windows() as traces:
            results, timing = transcribe()
    else:
        results, timing = transcribe()
        traces = []
    assert calls[:3] == ["window", "window", "review"]
    assert threads.value == 8
    assert timing.boundary_reviews == 1
    assert timing.stage_seconds["boundary_review"] > 0
    return results, timing, traces


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("capture", [False, True])
def test_measured_gap_restored_on_hard_cut_and_forced_retry(monkeypatch, retry, capture):
    results, timing, traces = _exercise(monkeypatch, retry=retry, capture=capture)
    assert "".join(s.text for s in results) == "刚刚学会打篮球"
    assert tuple(word for s in results for word in s.words) == _words()
    assert timing.boundary_repairs == 1 and not timing.boundary_failures
    assert timing.token_retry_count == int(retry)
    if capture:
        assert "".join(w.raw.text for w in traces) == "刚刚学打篮球"
        assert [w.resolved for w in traces] == results
        assert traces[1].boundary_review == "repaired"
        assert traces[1].kind == ("retry_hard" if retry else "hard")
        assert traces[1].cut_sample == 5 * RATE


@pytest.mark.parametrize("failure", ["alignment", "runtime", "token", "empty", "already_correct"])
def test_failed_or_uncertain_review_retains_every_original_word(monkeypatch, failure):
    results, timing, traces = _exercise(monkeypatch, failure=failure)
    assert [w.raw for w in traces] == results
    assert not timing.boundary_repairs
    assert timing.boundary_failures == int(failure in {"alignment", "runtime", "token"})
    assert traces[1].boundary_review == {
        "empty": "empty_or_invalid", "already_correct": "unchanged",
    }.get(failure, "failed")


@pytest.mark.parametrize("failure", ["cancel_exception", "cancel_generation", "cancel_alignment"])
def test_review_always_propagates_cancellation(monkeypatch, failure):
    _exercise(monkeypatch, failure=failure)


def _anchor_words(chunk, text, *, offset, duration):
    return (TranscribedWord(offset + .1, offset + .2, "甲"),
            TranscribedWord(offset + duration - .2, offset + duration - .1, "乙"))


def test_budget_resets_each_file_and_repaired_words_never_become_hints(monkeypatch):
    from whisper_subtitle.infrastructure import qwen_boundary

    engine, _, audio = _setup(monkeypatch, seconds=130)
    prompts = []
    rereads = []

    def recognize(chunk, params, prompt, **kwargs):
        if prompt is None:
            rereads.append(chunk[0])
        else:
            prompts.append(prompt)
        return "甲乙", "Chinese", "zh"

    def corrected(a, b, review, cut):
        # Independent of domain acceptance. The second result would normally
        # seed an automatic context hint in the following window.
        return a, replace(b, text="甲 CloudASR")

    engine._recognize_chunk = recognize
    engine._align_chunk = _anchor_words
    monkeypatch.setattr(qwen_boundary, "reconcile_boundary", corrected)
    for _ in range(2):
        rereads.clear()
        with capture_windows() as traces:
            iterator, info = engine.transcribe(
                "test", initial_prompt="背景", recognition_profile="precision",
                chunk_length=9, vad_filter=False, word_timestamps=True,
            )
            results = list(iterator)
        assert [w.resolved for w in traces] == results
        assert len(results) == info.inference_timings.window_count
        assert traces[-1].end == len(audio)
        assert any(w.boundary_review == "budget" for w in traces)
        assert sum(s.text == "甲 CloudASR" for s in results) == 3
        assert len(rereads) == info.inference_timings.report()["boundary_reviews"] == 3
        assert set(prompts) == {"背景"}


def test_natural_boundary_yields_without_waiting_for_the_next_generation(monkeypatch):
    engine, _, audio = _setup(monkeypatch, seconds=15)
    audio[8 * RATE:9 * RATE] = 0
    calls = []

    def recognize(chunk, *args, **kwargs):
        calls.append(len(chunk))
        return "甲乙", "Chinese", "zh"

    engine._recognize_chunk = recognize
    engine._align_chunk = _anchor_words
    with capture_windows() as traces:
        stream, timing = engine.transcribe("test", chunk_length=10, vad_filter=False,
                                            word_timestamps=True, recognition_profile="precision")
        assert len(calls) == 1
        assert len(list(stream)) == len(calls) == 2
    assert traces[1].kind == "energy_pause"
    assert timing.inference_timings.boundary_reviews == 0


def test_nearby_short_cuts_keep_all_segments_without_duplicate_rechecks(monkeypatch):
    engine, _, _ = _setup(monkeypatch, seconds=11)
    engine._recognize_chunk = lambda *a, **k: ("甲乙", "Chinese", "zh")
    engine._align_chunk = _anchor_words
    with capture_windows() as traces:
        stream, info = engine.transcribe(
            "test", chunk_length=3, vad_filter=False, word_timestamps=True, recognition_profile="precision",
        )
        assert list(stream) == [w.raw for w in traces]
    assert len(traces) == info.inference_timings.window_count
    assert traces[2].boundary_review == "short"
    assert info.inference_timings.boundary_reviews == 1


def test_group_lookahead_keeps_first_and_last_leaf_across_batches(monkeypatch):
    from tests.test_qwen_batch import _engine

    engine, _ = _engine(override=2)
    audio = np.full(26 * RATE + 7, .12, dtype=np.float32)
    monkeypatch.setattr(qwen_engine, "decode_media", lambda path: audio)
    engine._recognize_batch = lambda chunks, *a, **kw: [("甲乙", "Chinese", "zh")] * len(chunks)
    engine._recognize_chunk = lambda *a, **k: ("甲乙", "Chinese", "zh")
    engine._align_chunk = _anchor_words
    with capture_windows() as traces:
        stream, info = engine.transcribe(
            "test", chunk_length=5, vad_filter=False, word_timestamps=True, recognition_profile="precision",
        )
        assert list(stream) == [w.raw for w in traces]
    assert info.inference_timings.batch_calls >= 2
    assert len(traces) == info.inference_timings.window_count
    assert [w.start for w in traces] == sorted({w.start for w in traces})
    assert traces[0].start == 0 and traces[-1].end == len(audio)
    assert all(w.kind == "hard" and w.overlap_samples == 3840 for w in traces[1:])


@pytest.mark.parametrize("conflict", [False, True])
def test_smart_rechecks_only_strong_timing_conflicts(monkeypatch, conflict):
    engine, _, audio = _setup(monkeypatch)
    words = _words()
    left, right = words[:4], words[4:]
    if conflict:
        right = (TranscribedWord(4.78, 4.94, "回"), *right)

    def identify(chunk, params, prompt, **kwargs):
        if prompt is None:
            assert conflict
            result = words
        else:
            result = left if chunk[0] == audio[0] else right
        return "".join(w.word for w in result), "Chinese", "zh"

    def align(chunk, text, *, offset, duration):
        return words if offset == 2 else left if offset == 0 else right

    engine._recognize_chunk = identify
    engine._align_chunk = align
    with capture_windows() as windows:
        stream, info = engine.transcribe(
            "test", recognition_profile="smart", initial_prompt="背景", chunk_length=5,
            vad_filter=False, word_timestamps=True,
        )
        assert "".join(s.text for s in stream) == "刚刚学会打篮球"
    assert info.inference_timings.boundary_reviews == int(conflict)
    assert windows[-1].boundary_review == ("repaired" if conflict else "no_conflict")
