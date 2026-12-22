"""Synthetic PCM tests for Qwen's production window selection, without ASR."""

from __future__ import annotations

from itertools import pairwise

import numpy as np
import pytest

from whisper_subtitle.infrastructure import audio_chunks
from whisper_subtitle.infrastructure.audio_chunks import SAMPLE_RATE as RATE, speech_windows


def _windows(audio, *, seconds=10, overlap=0, vad=None):
    return list(speech_windows(
        audio, chunk_length=seconds, overlap_ms=overlap,
        vad_filter=vad is not None, vad_parameters=vad or {},
    ))


def _check_coverage(windows, start, end, limit, overlap=0):
    assert windows[0][0] == start
    assert windows[-1][1] == end
    for left, right in windows:
        assert type(left) is type(right) is int
        assert start <= left < right <= end
        assert right - left <= limit
    for (left, right), (following, stop) in pairwise(windows):
        assert left < following <= right < stop
        assert right - following in (0, overlap)


def test_without_vad_choose_real_pause_over_later_syllable_dip(monkeypatch):
    monkeypatch.setattr(audio_chunks, "_vad_runtime", lambda: pytest.fail("VAD is disabled"))
    audio = np.full(13 * RATE, .1, dtype=np.float32)
    audio[8 * RATE:8 * RATE + 6400] = 0  # 400 ms
    audio[9 * RATE:9 * RATE + 1280] = 0  # 80 ms
    windows = _windows(audio, overlap=240)
    assert len(windows) == 2
    _check_coverage(windows, 0, len(audio), 10 * RATE)
    assert abs(windows[0][1] - 8.2 * RATE) <= 320
    np.testing.assert_array_equal(np.concatenate([audio[a:b] for a, b in windows]), audio)


def test_silero_internal_limits_are_reconsidered_using_one_probability_pass(monkeypatch):
    # A constant music bed prevents a simple energy detector from finding the
    # speech pause. Silero has already cut the continuous span at 10 seconds.
    audio = np.full(20 * RATE, .08, dtype=np.float32)
    probabilities = np.ones(len(audio) // 512, dtype=np.float32)
    probabilities[310:320] = .001
    calls = []

    class Model:
        def audio_forward(self, pcm, sampling_rate, max_frames):
            calls.append((len(pcm), sampling_rate, max_frames))
            return probabilities

    def timestamps(pcm, model, *, sampling_rate, **options):
        assert model.audio_forward(pcm, sampling_rate=sampling_rate, max_frames=None) is probabilities
        return [{"start": 2 * RATE, "end": 10 * RATE},
                {"start": 10 * RATE, "end": 15 * RATE},
                {"start": 17 * RATE, "end": 18 * RATE}]

    monkeypatch.setattr(audio_chunks, "_vad_runtime", lambda: (Model(), timestamps))
    windows = _windows(audio, overlap=240, vad={"threshold": .05})
    assert calls == [(len(audio), RATE, None)]
    assert windows == [(2 * RATE, 315 * 512), (315 * 512, 15 * RATE), (17 * RATE, 18 * RATE)]


def test_vad_never_reinserts_a_skipped_region_or_duplicates_nested_spans(monkeypatch):
    audio = np.full(22 * RATE, .2, dtype=np.float32)
    spans = [
        {"start": 11, "end": 3 * RATE},
        {"start": 2 * RATE, "end": 2 * RATE + 1},
        {"start": 3 * RATE, "end": 10 * RATE},
        {"start": 10 * RATE + 1, "end": 15 * RATE},
        {"start": 15 * RATE, "end": 23 * RATE},
    ]
    monkeypatch.setattr(audio_chunks, "_vad_runtime", lambda: (object(), lambda *a, **kw: spans))
    options = {"max_speech_duration_s": 4.25, "speech_pad_ms": 200}
    windows = _windows(audio, overlap=200, vad=options)
    first = [window for window in windows if window[0] < 10 * RATE]
    _check_coverage(first, 11, 10 * RATE, int(4.25 * RATE), 3200)
    _check_coverage(windows[len(first):], 10 * RATE + 1, len(audio), int(4.25 * RATE), 3200)
    assert options == {"max_speech_duration_s": 4.25, "speech_pad_ms": 200}


def test_short_silero_tail_is_rebalanced_instead_of_cutting_a_second_time(monkeypatch):
    audio = np.full(30 * RATE + 17, .2, dtype=np.float32)
    spans = [{"start": 0, "end": 29 * RATE}, {"start": 29 * RATE, "end": len(audio)}]
    monkeypatch.setattr(audio_chunks, "_vad_runtime", lambda: (object(), lambda *a, **kw: spans))
    windows = _windows(audio, seconds=30, vad={})
    assert windows == [(0, 28 * RATE + 17), (28 * RATE + 17, len(audio))]
    np.testing.assert_array_equal(np.concatenate([audio[a:b] for a, b in windows]), audio)


@pytest.mark.parametrize("seconds", [1, 2, 8, 30])
@pytest.mark.parametrize("overlap_ms", [0, 240, 500])
def test_forced_cuts_cover_odd_lengths_and_bound_shared_context(seconds, overlap_ms):
    limit = seconds * RATE
    overlap = min(limit // 4, overlap_ms * RATE // 1000)
    audio = np.full(3 * limit + 71, .2, dtype=np.float32)
    for size in (1, limit - 1, limit, limit + 1, 2 * limit + 7, len(audio)):
        windows = _windows(audio[:size], seconds=seconds, overlap=overlap_ms)
        _check_coverage(windows, 0, size, limit, overlap)
        assert all(a[1] - b[0] == overlap for a, b in pairwise(windows))
        if size > limit:
            assert windows[-1][1] - windows[-1][0] >= min(2 * RATE, limit // 3)
        else:
            assert windows == [(0, size)]


def test_unvoiced_audio_does_not_create_duplicate_context_or_call_vad():
    assert _windows(np.empty(0, dtype=np.float32)) == []
    audio = np.zeros(32 * RATE, dtype=np.float32)
    assert _windows(audio, seconds=30, overlap=400) == [(0, 30 * RATE), (30 * RATE, len(audio))]
    assert _windows(audio[:2 * RATE], seconds=1, overlap=240) == [(0, RATE), (RATE, 2 * RATE)]


def test_integer_inputs_keep_the_previous_fixed_grid():
    audio = np.zeros(10 * RATE + 1, dtype=np.int16)
    assert _windows(audio) == [(0, 10 * RATE), (10 * RATE, len(audio))]
    assert _windows(range(len(audio))) == _windows(audio)


@pytest.mark.parametrize("value", [-1, 501, True, 1.5])
def test_overlap_milliseconds_must_be_a_small_nonnegative_integer(value):
    with pytest.raises(ValueError, match="overlap_ms"):
        _windows(np.zeros(16, dtype=np.float32), overlap=value)
