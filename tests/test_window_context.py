"""Boundary, local hint isolation and bounded review checks without checkpoints."""

from dataclasses import replace

import numpy as np
import pytest

from tests.test_qwen_engine import make_engine
from whisper_subtitle.domain.backend_parameters import qwen_defaults
from whisper_subtitle.domain.transcription import (
    InferenceTimings, TranscribedSegment, TranscribedWord, TranscriptionCancelled, TranscriptionInfo,
)
from whisper_subtitle.domain.window_context import (
    context_terms, prefer_review, recognition_prompt, reconcile_overlap, review_reason,
)
from whisper_subtitle.infrastructure.qwen_engine import QwenTokenLimitError


def test_hint_is_short_lexical_evidence_not_a_copied_transcript():
    params = dict(qwen_defaults(), initial_prompt="技术课", hotwords="GitHub")
    previous = TranscribedSegment(0, 10, "我们在 GitHub 上传了 Kubernetes 代码，正常运行。")
    assert recognition_prompt(params, previous, 10) == "技术课\nGitHub\nKubernetes"
    assert recognition_prompt(params, previous, 13) == "技术课\nGitHub"
    assert not context_terms(TranscribedSegment(0, 7, "This Is A Normal Sentence"), 7)
    assert not context_terms(replace(previous, words=(TranscribedWord(2, 4, "GitHub"),)), 10)
    assert len(recognition_prompt(dict(params, initial_prompt="x" * 3980), previous, 10)) <= 4000
    assert not context_terms(replace(previous, text="重复GitHub" * 12), 10)
    assert not context_terms(replace(previous, text="详见 https://GitHub.com/Kubernetes。"), 10)


def test_reconcile_requires_both_word_text_and_actual_acoustic_overlap():
    previous = TranscribedSegment(0, 3, "准备测试", (TranscribedWord(2.8, 3, "测试"),))
    current = TranscribedSegment(2.76, 6, "测试，继续", (
        TranscribedWord(2.81, 3.02, "测试，"), TranscribedWord(3.1, 4.1, "继续"),
    ))
    result = reconcile_overlap(previous, current)
    assert result.text == "继续" and result.words == current.words[1:] and result.start == 3.1
    assert reconcile_overlap(previous, replace(current, words=current.words[:1])) is None
    for word in (TranscribedWord(2.98, 3.3, "测试"), TranscribedWord(2.8, 3, "新词"),
                 TranscribedWord(3, 3.2, "测试")):
        other = replace(current, words=(word,))
        assert reconcile_overlap(previous, other) is other
    assert reconcile_overlap(replace(previous, words=None), current) is current


def test_context_reset_between_files_and_after_silence(monkeypatch):
    engine, _ = make_engine()
    monkeypatch.setattr(engine, "_speech_windows", lambda *a: iter([(0, 48000), (48000, 96000), (144000, 192000)]))
    prompts = []
    def recognize(data, params, prompt, **kwargs):
        prompts.append(prompt)
        return "试用 Docker", "Chinese", "zh"
    monkeypatch.setattr(engine, "_recognize_chunk", recognize)
    for _ in range(2):
        info = TranscriptionInfo(12, inference_timings=InferenceTimings())
        list(engine._segments(np.ones(192000), qwen_defaults(), info))
        assert info.inference_timings.context_windows == 1
    assert prompts == [None, "Docker", None] * 2


def test_no_lexical_hint_across_silence_even_without_vad():
    engine, _ = make_engine()
    audio = np.ones(96000)
    assert engine._has_context_audio(audio, 48000, 96000)
    audio[48000:72000] = 0
    assert not engine._has_context_audio(audio, 48000, 96000)
    assert not engine._has_context_audio(audio[::-1], 48000, 96000)


def test_review_only_for_anomalous_generation_and_reject_unrelated_replacement(monkeypatch):
    engine, _ = make_engine()
    data = np.ones(160000)
    log = InferenceTimings()
    assert not review_reason("真的真的真的", 3)
    assert not prefer_review("单词重复" * 8, "完全无关内容", 8)
    assert not prefer_review("", "Kubernetes", 8, "Kubernetes")
    assert not prefer_review("重复" * 25, "重复" * 24, 8)
    assert review_reason("大" * 48, 1) == "density"
    monkeypatch.setattr(engine, "_recognize_chunk", lambda *a, **kw: ("播放录音", "Chinese", "zh"))
    bad = ("播放录音" * 8, "Chinese", "zh")
    assert engine._review(data, qwen_defaults(), None, bad, None, log)[0] == "播放录音播放录音"
    assert log.review_count == log.accepted_reviews == 1
    assert engine._review(data, qwen_defaults(), None, ("", None, None), None, log)[0] == ""
    assert log.review_count == 1
    with pytest.raises(TranscriptionCancelled):
        engine._review(data, qwen_defaults(), None, bad, lambda: True, log)
    def limit(*a, **kw):
        raise QwenTokenLimitError("limit")
    monkeypatch.setattr(engine, "_recognize_chunk", limit)
    assert engine._review(data, qwen_defaults(), None, bad, None, log) == bad
