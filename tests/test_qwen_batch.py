"""Production Qwen grouped generation on CPU-backed fakes, without model files."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
import weakref

import numpy as np
import pytest

from tests.test_qwen_engine import Inputs, make_engine
from whisper_subtitle.domain.alignment import AlignmentError
from whisper_subtitle.domain.backend_parameters import qwen_defaults
from whisper_subtitle.domain.transcription import (
    InferenceTimings, TranscribedWord, TranscriptionCancelled, TranscriptionInfo,
)
from whisper_subtitle.infrastructure.audio_chunks import SAMPLE_RATE as RATE
from whisper_subtitle.infrastructure.qwen_batch import batch_capacity, window_groups
from whisper_subtitle.infrastructure.qwen_engine import QwenTokenLimitError


def _engine(*, override=4, free_mib=13000):
    engine, threads = make_engine()
    engine.hardware = replace(engine.hardware, device="cuda", compute_type="bfloat16",
                              cuda_available=True, device_index=1)
    engine._batch_size_override = override
    engine._torch.cuda = SimpleNamespace(
        mem_get_info=lambda index: (free_mib * 1024 ** 2, 16 * 1024 ** 3),
        device=lambda index: nullcontext(), empty_cache=lambda: None,
    )
    return engine, threads


def _windows(engine, count, *, seconds=3):
    step = seconds * RATE
    engine._speech_windows = lambda *a: ((i * step, (i + 1) * step) for i in range(count))
    audio = np.repeat(np.arange(1, count + 1, dtype=np.float32), step)
    return audio, TranscriptionInfo(count * seconds, inference_timings=InferenceTimings())


def _row(text):
    return text, "Chinese", "zh"


def test_cuda_capacity_conserves_memory_and_uses_the_selected_device():
    engine, _ = _engine()
    devices = []

    def capacity(*, samples=100 * RATE, prompt=0, align=True, override=None):
        return batch_capacity(engine._torch, engine.hardware, samples=samples, prompt_length=prompt,
                              override=override, pending_alignment=align)

    assert capacity() == 8
    assert capacity(samples=30 * RATE) == 1
    assert capacity(prompt=3000) == 1
    engine._torch.cuda.mem_get_info = lambda index: devices.append(index) or (3600 * 1024 ** 2, 0)
    assert capacity() == 2
    assert capacity(align=False) == 4
    assert devices == [1, 1]
    engine._torch.cuda.mem_get_info = lambda index: (512 * 1024 ** 2, 0)
    assert capacity() == 1
    assert capacity(override=2) == 2
    del engine._torch.cuda.mem_get_info
    assert capacity() == 1
    for bad in (0, 3, 16, True, 2.0):
        with pytest.raises(ValueError):
            capacity(override=bad)


def test_auto_groups_bound_padding_without_dropping_the_short_tail():
    windows = [(start * RATE, end * RATE) for start, end in
               [(0, 2), (2, 32), (32, 62), (62, 92), (92, 122), (122, 124)]]
    groups = list(window_groups(windows, 8, adaptive=True))
    assert groups == [windows[:1], windows[1:-1], windows[-1:]]
    # A 12 s ending after a 30 s window still qualifies for the same group.
    regular = [(0, 30 * RATE), (30 * RATE, 42 * RATE)]
    assert list(window_groups(regular, 8, adaptive=True)) == [regular]
    assert list(window_groups(windows, 4, adaptive=False)) == [windows[:4], windows[4:]]


@pytest.mark.parametrize(("capacity", "sizes"), [
    (1, {}), (2, {"2": 3}), (4, {"4": 1, "3": 1}), (8, {"7": 1}), (None, {"7": 1}),
])
def test_group_sizes_and_original_order_are_observable(capacity, sizes):
    engine, threads = _engine(override=capacity)
    audio, info = _windows(engine, 7, seconds=5)
    engine._recognize_batch = lambda chunks, *a, **kw: [_row(str(chunk[0])) for chunk in chunks]
    engine._recognize_chunk = lambda chunk, *a, **kw: _row(str(chunk[0]))
    result = list(engine._segments(audio, qwen_defaults(), info))
    assert [(s.start, s.end, s.text) for s in result] == [
        (i * 5, (i + 1) * 5, f"{i + 1}.0") for i in range(7)
    ]
    report = info.inference_timings.report()
    assert report["batch_sizes"] == sizes
    assert report["batch_calls"] == sum(sizes.values())
    assert report["batch_fallbacks"] == report["batch_prompt_retries"] == 0
    assert threads.value == 8


def test_cpu_and_single_window_remain_serial():
    cpu, _ = make_engine()
    cpu._batch_size_override = 8
    cuda, _ = _engine()
    for engine, count in [(cpu, 3), (cuda, 1)]:
        audio, info = _windows(engine, count, seconds=12)
        engine._recognize_batch = lambda *a, **kw: pytest.fail("Unexpected batch")
        assert len(list(engine._segments(audio, qwen_defaults(), info))) == count
        assert info.inference_timings.batch_calls == 0


def test_one_transfer_and_per_row_eos_only_retry_the_exhausted_window():
    engine, threads = _engine()
    audio, info = _windows(engine, 3, seconds=4)
    transfers, decoded, children = [], [], []

    class Generated(np.ndarray):
        def cpu(self):
            transfers.append(self.shape)
            return self

    def prepare(*, audio, prompt, language):
        assert threads.value == 2
        assert language == "Chinese"
        if isinstance(audio, list):
            assert prompt == ["术语"] * 3
            return Inputs(input_ids=np.array([[0, 1], [1, 1], [0, 1]]))
        assert prompt == "术语"
        children.append((audio[0], len(audio)))
        return Inputs(input_ids=np.array([[1, 1]]))

    engine._processor.apply_transcription_request = prepare
    engine._model.generation_config.eos_token_id = [2, 3]
    engine._model.generate = lambda input_ids, **kw: (
        np.array([[0, 1, 10, 2, 0], [1, 1, 11, 12, 13], [0, 1, 14, 15, 3]]).view(Generated)
        if len(input_ids) == 3 else np.array([[1, 1, 16, 3]])
    )
    engine._processor.decode = lambda tokens, **kw: decoded.append(tokens.tolist()[0]) or [{
        "transcription": str(tokens[0, 0]), "language": "Chinese",
    }]
    params = dict(qwen_defaults(), language="zh", hotwords="术语", max_new_tokens=3)
    results = list(engine._segments(audio, params, info))
    assert [s.text for s in results] == ["10", "16", "16", "14"]
    assert [s.start for s in results] == [0, 4, 6, 8]
    assert transfers == [(3, 3)]
    assert decoded == [[10, 2], [14, 15, 3], [16, 3], [16, 3]]
    assert children == [(2, 2 * RATE), (2, 2 * RATE)]
    assert info.inference_timings.token_retry_count == 1
    assert info.inference_timings.generation_calls == 3
    assert threads.value == 8


def test_recompute_dynamic_prompts_after_review_and_across_groups():
    engine, _ = _engine(override=2)
    audio, info = _windows(engine, 4)
    scheduled, reread = [], []

    def batch(chunks, params, prompt, **kwargs):
        scheduled.append(prompt)
        if chunks[0][0] == 1:
            return [_row("初始文本"), QwenTokenLimitError("stale speculative row")]
        return [_row("下一条"), _row("结束")]

    def review(chunk, params, prompt, recognition, cancelled, timings):
        return _row("复核 Docker") if chunk[0] == 1 else recognition

    engine._recognize_batch = batch
    engine._review = review
    engine._recognize_chunk = lambda chunk, params, prompt, **kw: (
        reread.append((chunk[0], prompt)) or _row("改用 GitHub")
    )
    result = list(engine._segments(audio, dict(qwen_defaults(), initial_prompt="技术"), info))
    assert [s.text for s in result] == ["复核 Docker", "改用 GitHub", "下一条", "结束"]
    assert scheduled == [["技术", "技术"], ["技术\nGitHub", "技术"]]
    assert reread == [(2, "技术\nDocker")]
    assert info.inference_timings.batch_prompt_retries == 1
    assert info.inference_timings.context_windows == 2
    assert info.inference_timings.token_retry_count == 0


def test_retry_marker_and_failed_generation_frames_do_not_keep_pcm_alive():
    engine, _ = _engine()
    audio, info = _windows(engine, 2)
    retained = weakref.ref(audio)
    marker = QwenTokenLimitError("limit")
    engine._recognize_batch = lambda *args, **kw: [marker, _row("正常")]
    engine._recognize_chunk = lambda *args, **kw: _row("子段")
    result = list(engine._segments(audio, qwen_defaults(), info))
    assert [s.text for s in result] == ["子段", "子段", "正常"]
    assert marker.__traceback__ is None
    del audio
    assert retained() is None


def test_oom_releases_batch_buffers_before_serial_retry():
    engine, _ = _engine()
    audio, info = _windows(engine, 2)
    allocations = []

    def fail(*args, **kwargs):
        buffer = np.empty(1024)
        allocations.append(weakref.ref(buffer))
        raise MemoryError("allocation failed")

    def retry(*args, **kwargs):
        assert allocations[0]() is None
        return _row("成功")

    engine._recognize_batch = fail
    engine._recognize_chunk = retry
    assert len(list(engine._segments(audio, qwen_defaults(), info))) == 2


def test_alignment_retry_preserves_order_and_reconciles_only_measured_overlap():
    engine, _ = _engine()
    windows = [(0, 3 * RATE), (3 * RATE - 3200, 6 * RATE), (6 * RATE, 10 * RATE)]
    engine._speech_windows = lambda *a: iter(windows)
    engine._recognize_batch = lambda *a, **kw: [_row("测试"), _row("测试继续"), _row("重试")]
    engine._recognize_chunk = lambda *a, **kw: _row("子段")
    aligned = []

    def align(chunk, text, *, offset, duration):
        aligned.append((offset, text))
        if text == "重试":
            raise AlignmentError("retry this row")
        if text == "测试":
            return (TranscribedWord(2.8, 3, "测试"),)
        if text == "测试继续":
            return (TranscribedWord(2.8, 3, "测试"), TranscribedWord(3.1, 4.1, "继续"))
        return (TranscribedWord(offset, offset + duration, text),)

    engine._align_chunk = align
    info = TranscriptionInfo(10, inference_timings=InferenceTimings())
    results = list(engine._segments(np.ones(10 * RATE), dict(qwen_defaults(), word_timestamps=True), info))
    assert [(s.start, s.text) for s in results] == [(0, "测试"), (3.1, "继续"), (6, "子段"), (8, "子段")]
    assert aligned == [(0, "测试"), (2.8, "测试继续"), (6, "重试"), (6, "子段"), (8, "子段")]
    assert info.inference_timings.alignment_retry_count == info.inference_timings.overlap_removed_words == 1


@pytest.mark.parametrize("failure", ["oom", "missing", "extra"])
def test_bad_group_is_discarded_before_serial_fallback_and_does_not_poison_next_file(failure):
    engine, _ = _engine(override=2)
    calls = []

    def fail(*args, **kwargs):
        calls.append("attempt")
        if failure == "oom":
            raise RuntimeError("CUDA out of memory")
        return [_row("stale")] * (1 if failure == "missing" else 3)

    engine._recognize_batch = fail
    engine._torch.cuda.empty_cache = lambda: calls.append("release")
    engine._recognize_chunk = lambda data, *a, **kw: calls.append(int(data[0])) or _row("有效")
    for _ in range(2):
        audio, info = _windows(engine, 5)
        results = list(engine._segments(audio, qwen_defaults(), info))
        assert [s.text for s in results] == ["有效"] * 5
        assert info.inference_timings.batch_calls == info.inference_timings.batch_fallbacks == 1
    assert calls == ["attempt", "release", 1, 2, 3, 4, 5] * 2


@pytest.mark.parametrize("during", ["generate", "after_first"])
def test_batch_cancellation_does_not_start_serial_retry_or_publish_pending_rows(during):
    engine, _ = _engine()
    audio, info = _windows(engine, 3)
    cancelled = False

    def batch(*args, **kwargs):
        if during == "generate":
            raise TranscriptionCancelled("cancel")
        return [_row("有效")] * 3

    engine._recognize_batch = batch
    engine._recognize_chunk = lambda *a, **kw: pytest.fail("Unexpected serial fallback")
    stream = engine._segments(audio, qwen_defaults(), info, cancelled=lambda: cancelled)
    if during == "after_first":
        assert next(stream).text == "有效"
        cancelled = True
    with pytest.raises(TranscriptionCancelled):
        next(stream)
    assert info.inference_timings.batch_fallbacks == 0
