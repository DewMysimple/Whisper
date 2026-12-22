"""Unit tests for pure post-processing functions."""

from __future__ import annotations

import pytest

from whisper_subtitle.domain.postprocess import (
    clean_inner_repetition,
    clean_phrase_repetition,
    clean_repetition,
    ensure_chinese_punctuation,
    ensure_proper_case,
)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("", ""),
        ("hello world. i use youtube on monday.", "Hello world. I use YouTube on Monday."),
        ("i'm learning english with google", "I'm learning English with Google"),
        ("...", "..."),
        ("  hello", "Hello"),
    ],
)
def test_ensure_proper_case_common_and_edge_cases(source, expected):
    assert ensure_proper_case(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("", ""),
        ("你好,世界", "你好，世界。"),
        ("真的?", "真的？"),
        ("(测试):完成!", "（测试）：完成！"),
        ("收到很多祝福，", "收到很多祝福。"),
        (".", "。"),
        ("已经结束。", "已经结束。"),
        (
            "don't couldn't doesn't can't won't it's I'm I'll you're we're John's.",
            "don't couldn't doesn't can't won't it's I'm I'll you're we're John's.",
        ),
        ("don’t couldn’t it’s John’s.", "don’t couldn’t it’s John’s."),
    ],
)
def test_ensure_chinese_punctuation_common_and_edge_cases(source, expected):
    assert ensure_chinese_punctuation(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ([], []),
        (["one"], ["one"]),
        (["one", "one", "two", "two"], ["one", "one", "two", "two"]),
        (["one"] * 3, ["one"] * 3),
        (["one"] * 4 + ["end"], ["one", "end"]),
        (["one", "two", "one"], ["one", "two", "one"]),
        (["start", "tail", "tail", "tail", "tail", "tail"], ["start", "tail"]),
    ],
)
def test_clean_repetition_only_removes_long_consecutive_loops(source, expected):
    assert clean_repetition(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("", ""),
        ("谢谢观看" * 3, "谢谢观看" * 3),
        ("谢谢观看" * 6, "谢谢观看"),
        ("天气天气天气", "天气天气天气"),
        ("哈哈哈哈哈哈哈哈哈哈", "哈哈哈哈哈哈哈哈哈哈"),
        ("对对对，好的好的好的", "对对对，好的好的好的"),
        ("测试测试测试测试结束", "测试结束"),
        ("好的好的", "好的好的"),
        ("对对", "对对"),
    ],
)
def test_clean_inner_repetition_keeps_short_emphasis_and_laughter(source, expected):
    assert clean_inner_repetition(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "所以我们也有很多工作要做，所以我们也有很多工作要做，"
            "所以我们也有很多工作要做，所以我们也有很多工作要做。",
            "所以我们也有很多工作要做。",
        ),
        ("保存好原始文件，保存好原始文件，保存好原始文件。", "保存好原始文件，保存好原始文件，保存好原始文件。"),
        ("please check this " * 3, "please check this " * 3),
        ("please check this " * 4, "please check this "),
        ("go on " * 3 + "go online", "go on " * 3 + "go online"),
        ("非常非常感谢", "非常非常感谢"),
    ],
)
def test_clean_phrase_repetition_collapses_only_four_or_more_exact_loops(source, expected):
    assert clean_phrase_repetition(source) == expected
