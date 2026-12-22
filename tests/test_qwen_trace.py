"""Window observations must follow committed decoding, not VAD plans or nominal grids."""

from dataclasses import asdict
from types import SimpleNamespace

import numpy as np
import pytest

from tests.test_qwen_batch import _engine
from tests.test_qwen_engine import make_engine
from whisper_subtitle.domain.alignment import AlignmentError
from whisper_subtitle.domain.backend_parameters import qwen_defaults
from whisper_subtitle.domain.transcription import (
    InferenceTimings, TranscribedWord, TranscriptionCancelled, TranscriptionInfo,
)
from whisper_subtitle.infrastructure import audio_chunks, qwen_engine
from whisper_subtitle.infrastructure.audio_chunks import SAMPLE_RATE as RATE
from whisper_subtitle.infrastructure.qwen_engine import QwenTokenLimitError
from whisper_subtitle.infrastructure.qwen_trace import capture_windows, window_recorder


def _params(**overrides):
    return {**qwen_defaults(), "chunk_length": 10, "vad_filter": False, **overrides}


def _info(audio):
    return TranscriptionInfo(len(audio) / RATE, inference_timings=InferenceTimings())


def test_trace_follows_vad_and_energy_pauses_with_leading_and_internal_silence(monkeypatch):
    audio = np.full(33 * RATE, .1, dtype=np.float32)
    audio[20 * RATE:20 * RATE + 3200] = 0
    probabilities = np.ones(len(audio) // 512, dtype=np.float32)
    probabilities[310:320] = .001
    model = SimpleNamespace(audio_forward=lambda: probabilities)

    def timestamps(samples, frames, **kwargs):
        frames.audio_forward()
        return [{"start": 2 * RATE, "end": 16 * RATE},
                {"start": 16 * RATE, "end": 25 * RATE},
                {"start": 29 * RATE, "end": 33 * RATE}]

    monkeypatch.setattr(audio_chunks, "_vad_runtime", lambda: (model, timestamps))
    engine, _ = make_engine()
    params = _params(vad_filter=True)
    expected = list(engine._segments(audio, params, _info(audio)))
    with capture_windows() as windows:
        results = list(engine._segments(audio, params, _info(audio)))
    assert results == expected == [trace.resolved for trace in windows]
    assert [trace.kind for trace in windows] == ["start", "vad_pause", "energy_pause", "vad_gap"]
    assert windows[0].start == 2 * RATE
    assert windows[1].cut_sample == 315 * 512
    assert windows[2].cut_sample == windows[2].start
    assert windows[-1].start == 29 * RATE
    assert windows[0].cut_sample is windows[-1].cut_sample is None
    assert all(trace.overlap_samples == 0 for trace in windows)


@pytest.mark.parametrize("partial", [False, True])
def test_trace_keeps_real_overlap_when_dedup_changes_or_discards_segment(monkeypatch, partial):
    engine, _ = make_engine()
    audio = np.ones(15 * RATE + 13, dtype=np.float32)
    duplicate = TranscribedWord(9.8, 9.98, "甲")
    tail = (TranscribedWord(10.1, 10.5, "乙"),) if partial else ()
    rows = iter(["甲", "甲乙" if partial else "甲"])
    monkeypatch.setattr(engine, "_recognize_chunk", lambda *a, **k: (next(rows), "Chinese", "zh"))
    monkeypatch.setattr(engine, "_align_chunk", lambda *a, offset, **k: (duplicate, *tail) if offset else (duplicate,))
    info = _info(audio)
    with capture_windows() as windows:
        results = list(engine._segments(audio, _params(word_timestamps=True), info))
    assert [w.kind for w in windows] == ["start", "hard"]
    second = windows[1]
    assert second.cut_sample == 10 * RATE
    assert second.start == second.cut_sample - second.overlap_samples
    assert second.overlap_samples == 3840
    assert second.end == len(audio)
    assert second.raw.words == (duplicate, *tail)
    if partial:
        assert results[1] == second.resolved
        assert second.resolved.words == tail and second.resolved.start == 10.1
    else:
        assert len(results) == 1 and second.resolved is None
    assert "甲" not in str(asdict(info))
    assert info.inference_timings.overlap_removed_words == 1


def test_nested_retry_uses_leaf_offsets_and_preserves_left_parent_edge(monkeypatch):
    engine, _ = make_engine()
    audio = np.full(8 * RATE + 1, .1, dtype=np.float32)
    audio[4 * RATE - 1280:4 * RATE + 1280] = 0
    align_calls = []

    def recognize(chunk, *args, **kwargs):
        if len(chunk) > 5 * RATE:
            raise QwenTokenLimitError("budget")
        return "语音", "Chinese", "zh"

    def align(chunk, text, *, offset, duration):
        align_calls.append(offset)
        if len(align_calls) == 1:
            raise AlignmentError("invalid alignment")
        return (TranscribedWord(offset, offset + duration, text),)

    monkeypatch.setattr(engine, "_recognize_chunk", recognize)
    monkeypatch.setattr(engine, "_align_chunk", align)
    with capture_windows() as windows:
        results = list(engine._segments(audio, _params(word_timestamps=True), _info(audio)))
    assert [w.raw for w in windows] == results
    assert [(w.kind, w.retry_depth, w.retry_reason, w.cut_sample) for w in windows] == [
        ("start", 2, "alignment", None),
        ("retry_hard", 2, "alignment", 2 * RATE),
        ("retry_pause", 1, "token", 4 * RATE),
    ]
    assert windows[-1].end == len(audio)


def test_batch_lookahead_captures_only_consumed_results_and_no_data_after_cancel(monkeypatch):
    engine, _ = _engine()
    audio = np.ones(35 * RATE, dtype=np.float32)
    monkeypatch.setattr(qwen_engine, "decode_media", lambda path: audio)
    rows = [(text, "Chinese", "zh") for text in ["", "甲", "乙", "丙"]]
    monkeypatch.setattr(engine, "_recognize_batch", lambda *a, **k: rows)
    stopped = False
    assert window_recorder() is None
    with capture_windows() as outer:
        with capture_windows() as windows:
            iterator, _ = engine.transcribe_cancellable("file", cancelled=lambda: stopped, **_params())
            assert next(iterator).text == ""
            assert next(iterator).text == "甲"
            stopped = True
            with pytest.raises(TranscriptionCancelled):
                next(iterator)
            assert [trace.kind for trace in windows] == ["start", "hard"]
            assert [trace.raw.text for trace in windows] == ["", "甲"]
            assert windows[1].overlap_samples == 0 and windows[1].cut_sample == 10 * RATE
        assert outer == []
        assert len(list(engine.transcribe("other", **_params())[0])) == 4
        assert [trace.kind for trace in outer] == ["start", "hard", "hard", "hard"]
    assert window_recorder() is None
    assert len(windows) == 2


def test_late_iteration_cannot_populate_another_files_capture():
    engine, _ = make_engine()
    audio = np.ones(15 * RATE, dtype=np.float32)
    with capture_windows() as first:
        stream = engine._segments(audio, _params(), _info(audio))
        next(stream)
    with capture_windows() as second:
        assert len(list(stream)) == 1
    assert len(first) == 1 and not second
