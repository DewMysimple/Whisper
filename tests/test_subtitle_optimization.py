"""Text fidelity and display constraints for globally planned word subtitles."""

from __future__ import annotations

from itertools import pairwise

import pytest

from tests.benchmark.quality_metrics import srt_cues, subtitle_metrics
from whisper_subtitle.domain.subtitles import (
    SubtitleOptions,
    build_srt_document,
    build_word_timed_subtitle_cues,
)


def _timed(tokens, step=.24):
    return [{"words": [{"word": token, "start": i * step, "end": (i + 1) * step}
                       for i, token in enumerate(tokens)]}]


def _english(text, step=.24):
    return _timed([" " + token for token in text.split()], step)


def _compact(text):
    return "".join(text.split())


def _transcript(document):
    return "".join(_compact(cue["text"]) for cue in srt_cues(document))


def test_global_break_prefers_a_complete_phrase_to_an_isolated_last_word():
    cues = build_word_timed_subtitle_cues(
        _english("it is a small simple example now"), "english_standard", media_duration=2.08,
    )
    assert [c.lines for c in cues] == [("it is a small",), ("simple example now",)]
    assert all(c.end - c.start >= .8 for c in cues)
    assert cues[0].end + .08 <= cues[1].start


def test_balance_two_lines_by_visual_width_across_scripts():
    words = _timed(["我的", "任务", " is", " writing", " an", " SRT"])
    cues = build_word_timed_subtitle_cues(words, "chinese_standard", SubtitleOptions(max_lines_per_cue=2))
    assert [cue.lines for cue in cues] == [("我的任务 is", "writing an SRT")]


@pytest.mark.parametrize(("width", "rows"), [(8, 1), (18, 1), (24, 2), (42, 3)])
@pytest.mark.parametrize("strategy", [
    "english_standard", "english_anti_hallucination", "chinese_standard", "chinese_anti_hallucination",
])
def test_reflow_never_changes_casing_apostrophes_or_punctuation(width, rows, strategy):
    text = "we’re using iPhone, Visual Studio Code and Qwen3-ASR. 这里，保留逗号，重复，重复，重复。"
    words = _english(text)
    options = SubtitleOptions(max_characters_per_line=width, max_lines_per_cue=rows)
    document = build_srt_document(
        [], strategy, options, word_segments=words,
        protected_terms=("Visual Studio Code", "Qwen3-ASR"), media_duration=3.2,
    )
    assert _transcript(document) == _compact(text)
    metrics = subtitle_metrics(document, options)
    for key in ("invalid_duration_count", "overlap_count", "overlong_line_count", "excess_line_cue_count"):
        assert metrics[key] == 0
    assert srt_cues(document)[-1]["end"] <= 3.2


@pytest.mark.parametrize("rows", [1, 2, 3])
def test_protect_multiword_and_han_terms_across_possible_breaks(rows):
    words = _english("open Visual Studio Code and try it today")
    words.extend(_timed(list("请选择音频的量化精度然后打开保存按钮")))
    for item in words[1]["words"]:
        item["start"] += 3
        item["end"] += 3
    document = build_srt_document(
        [], "chinese_standard", {"max_lines_per_cue": rows}, word_segments=words,
        protected_terms=("visual studio code", "量化精度"), media_duration=8.0,
    )
    assert "Visual Studio Code" in document
    assert "量化精度" in document
    assert _transcript(document) == _compact("open Visual Studio Code and try it today请选择音频的量化精度然后打开保存按钮")


def test_hard_split_only_when_a_word_exceeds_the_layout_and_never_drops_letters():
    text = "abcdefghijklmnopqrstuvwxyz12345678901"
    cues = build_word_timed_subtitle_cues(_timed([text], step=5), "english_standard")
    assert "".join(cue.lines[0] for cue in cues) == text
    assert [len(cue.lines[0]) for cue in cues] == [13, 13, 11]


def test_silence_is_used_without_merging_distinct_utterances_or_exceeding_media():
    words = [{"words": [
        {"word": "你好。", "start": .1, "end": .48},
        {"word": "世界。", "start": 1.4, "end": 1.8},
    ]}]
    cues = build_word_timed_subtitle_cues(words, "chinese_standard", media_duration=2.1009)
    assert [c.lines for c in cues] == [("你好。",), ("世界。",)]
    assert [(c.start, c.end) for c in cues] == [(.1, .9), (1.3, 2.1)]


def test_use_right_hand_surplus_for_spacing_without_creating_a_flash():
    words = [{"words": [
        {"word": "第一句话。", "start": 0, "end": .8},
        {"word": "第二句话。", "start": .8, "end": 2},
    ]}]
    cues = build_word_timed_subtitle_cues(words, "chinese_standard", media_duration=2)
    assert [(c.start, c.end) for c in cues] == [(0, .8), (.88, 2)]


def test_speech_time_borrowing_is_bounded_and_prioritizes_reading_over_gap():
    words = [{"words": [
        {"word": "abcdefgh", "start": 0, "end": .65},
        {"word": " ijklmnop", "start": .65, "end": 1.6},
    ]}]
    cues = build_word_timed_subtitle_cues(
        words, "english_standard", {"max_characters_per_line": 8}, media_duration=1.6,
    )
    assert [(c.start, c.end) for c in cues] == [(0, .8), (.8, 1.6)]
    words[0]["words"][0]["end"] = words[0]["words"][1]["start"] = .3
    cues = build_word_timed_subtitle_cues(
        words, "english_standard", {"max_characters_per_line": 8}, media_duration=1.6,
    )
    assert cues[0].end == cues[1].start == .5


def test_crowded_final_millisecond_edges_keep_every_word_within_media():
    items = [{"words": [{"word": text, "start": 1, "end": 1}]}
             for text in ("testing.", "another.", "example.")]
    options = SubtitleOptions(max_characters_per_line=8)
    result = build_word_timed_subtitle_cues(items, "english_standard", options, media_duration=1)
    assert [c.lines for c in result] == [("testing.",), ("another.",), ("example.",)]
    assert all(0 <= c.start < c.end <= 1 for c in result)
    assert all(a.end <= b.start for a, b in pairwise(result))
    with pytest.raises(ValueError, match="too short"):
        build_word_timed_subtitle_cues(items, "english_standard", options, media_duration=.002)


def test_fallback_layout_stays_unchanged_unless_outside_the_supplied_media():
    sentences = [{"start": .2, "end": 2.5, "text": "example"}]
    document = build_srt_document(sentences, "english_standard")
    assert build_srt_document(sentences, "english_standard", media_duration=3) == document
    clipped = build_srt_document(sentences, "english_standard", media_duration=2)
    assert srt_cues(clipped) == [{"start": .2, "end": 2.0, "text": "Example."}]
