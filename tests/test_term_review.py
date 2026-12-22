"""Exercise only lexical decisions and aligned evidence, with no model or media."""

from dataclasses import replace
import math

import pytest

from whisper_subtitle.domain.term_review import TermMemory, confirm_term
from whisper_subtitle.domain.transcription import TranscribedSegment, TranscribedWord


def _segment(tokens, start=10., gap_at=None, gap=0.):
    words = []
    t = start
    for index, token in enumerate(tokens):
        if gap_at == index:
            t += gap
        words.append(TranscribedWord(t, t + .25, token))
        t += .25
    return TranscribedSegment(start, t, "".join(tokens), tuple(words))


@pytest.mark.parametrize("source", ["童建", "董剑", "董健"])
def test_explicit_near_sound_is_never_authority_to_replace(source):
    memory = TermMemory("佟健，其他；佟健")
    original = _segment(["  欢", "迎", "「" + source[0], source[1] + "」，", "上", "台！ "])
    candidate, = memory.candidates(original)
    assert candidate.explicit and candidate.term == "佟健" and candidate.source == source
    assert (candidate.start, candidate.end) == (10.5, 11.)
    assert confirm_term(original, candidate, original) is None
    assert confirm_term(original, candidate, _segment("佟健", 10.5)) is None
    result = confirm_term(original, candidate, _segment("欢迎佟健上台", 10.08))
    assert result == _segment(["  欢", "迎", "「佟", "健」，", "上", "台！ "])
    assert not memory.candidates(result)
    assert confirm_term(result, candidate, _segment("欢迎佟健上台")) is None


@pytest.mark.parametrize("gap_at,gap,accepted", [
    (2, .8, True), (4, .64, True), (2, 1., True), (4, 1.01, False),
    (3, .61, False), (1, .64, False), (5, .64, False),
])
def test_allow_pause_around_names_but_not_inside_them_or_the_flanks(gap_at, gap, accepted):
    original = _segment("制图黄鑫晨报", gap_at=gap_at, gap=gap)
    review = _segment("制图黄欣晨报", gap_at=gap_at, gap=gap)
    candidates = TermMemory("黄欣").candidates(original)
    assert bool(candidates) is accepted
    if accepted:
        assert confirm_term(original, candidates[0], review) == review


@pytest.mark.parametrize("terms,source", [
    ("陈晨,陈辰", "这里陈尘发言"),  # two compatible targets
    ("陈晨,陈辰", "这里陈晨发言"),  # exact match protected
    ("陈晨", "这里陈华发言"), ("陈晨", "这里陈辰陈辰发言"),
    ("陈晨", "陈辰只有右侧"), ("陈晨", "只有左侧陈辰"),
    ("陈晨", ["这", "里", "陈，", "辰", "发", "言"]),
    ("陈晨", "这里陈辰发言这里陈辰发言这里陈辰发言"),
    ("陈晨", "这里陈辰发言https://example.org"),
    ("陈晨", "这里陈辰发言邮箱abc@abc.cn"),
    ("陈晨", "这里陈辰发言测试ExampleCode.io"),
    ("陈晨", "这里陈辰发言测试ExampleCode.ai"),
    ("陈晨", "嗯嗯陈辰哈哈"),
    ("陈晨", "来陈辰了"), ("陈晨", "这里陈发言"),
    ("东东", "这里痛痛发言"),  # more than one aspiration contrast
])
def test_weak_exact_ambiguous_or_repeated_evidence_skips_reread(terms, source):
    assert not TermMemory(terms).candidates(_segment(source))


@pytest.mark.parametrize("bad", ["missing", "overlap", "empty", "nan", "outside", "mismatch"])
def test_missing_or_inconsistent_alignment_is_never_evidence(bad):
    original = _segment("欢迎林山老师")
    memory = TermMemory("林杉")
    candidate, = memory.candidates(original)

    def corrupt(segment):
        if bad == "missing":
            return replace(segment, words=None)
        if bad == "mismatch":
            return replace(segment, text=segment.text + "。")
        word = segment.words[2]
        word = replace(word, start={
            "overlap": word.start - .01, "empty": word.end,
            "nan": math.nan, "outside": segment.end + 1,
        }[bad])
        return replace(segment, words=segment.words[:2] + (word,) + segment.words[3:])

    assert not memory.candidates(corrupt(original))
    assert confirm_term(original, candidate, corrupt(_segment("欢迎林杉老师"))) is None
    memory.observe(corrupt(original))
    memory.observe(_segment("请教林山老师", start=14))
    assert not memory.dynamic_terms


def test_prompt_echo_changed_context_and_wrong_timestamps_cannot_confirm():
    original = _segment("今天晨辰到场")
    candidate, = TermMemory("陈辰").candidates(original)
    for review in (_segment("今天陈辰登场"), _segment("昨日陈辰到场"),
                   _segment("今天陈辰到场陈辰"), _segment("今天陈辰到场", 10.4),
                   _segment("今天陈辰到场", 9.5, 2, .5)):
        assert confirm_term(original, candidate, review) is None
    review = _segment("今天陈辰到场")
    assert confirm_term(original, replace(candidate, term="别人"), review) is None
    assert confirm_term(original, replace(candidate, first=-1), review) is None
    assert confirm_term(original, replace(candidate, end=120.), review) is None


def test_multiple_occurrences_remain_independently_addressable():
    first, second = "听说张炜来了", "再请张炜发言"
    original = _segment(first + second)
    c1, c2 = TermMemory("张伟").candidates(original)
    one = confirm_term(original, c1, _segment("听说张伟来了"))
    assert one == _segment("听说张伟来了" + second)
    assert confirm_term(one, c2, _segment("再请张伟发言", 11.5)) == _segment("听说张伟来了再请张伟发言")


def test_split_identifier_needs_complete_reread_and_preserves_word_slots():
    original = _segment(["Try", "  Py", " Torch,", " now."])
    memory = TermMemory("PyTorch")
    candidate, = memory.candidates(original)
    assert confirm_term(original, candidate, original) is None
    review = _segment(["try", " PyTorch", " now"])
    first, term, last = review.words
    review = replace(review, end=11., words=(
        first, replace(term, end=10.75), replace(last, start=10.75, end=11.),
    ))
    result = confirm_term(original, candidate, review)
    assert result == _segment(["Try", "  Py", "Torch,", " now."])
    assert not memory.candidates(result)
    assert not memory.candidates(_segment(["Try", " MyPy", " Torch,", " now."]))
    assert not memory.candidates(_segment(["Try", " Py.", " Torch,", " now."]))


def test_dynamic_observations_require_distinct_context_time_and_same_tone():
    memory = TermMemory(None)
    memory.observe(_segment("欢迎林杉老师"))
    memory.observe(_segment("感谢林杉老师", 10.4))  # overlapping source
    memory.observe(_segment(["欢", "迎，", "林", "杉", "老", "师"], 15))
    assert not memory.dynamic_terms
    memory.observe(_segment("请教林杉老师", 20))
    assert memory.dynamic_terms == ("林杉",)
    assert not memory.candidates(_segment("谢谢林闪老师", 25))
    original = _segment("谢谢林山老师", 25)
    candidate, = memory.candidates(original)
    assert not candidate.explicit
    review = _segment("谢谢林杉老师", 25)
    assert confirm_term(original, candidate, review) == review
    assert not TermMemory(None).candidates(original)
    assert not memory.candidates(_segment("再请林山老师", 350))
    assert not memory.dynamic_terms


def test_dynamic_technical_terms_and_explicit_candidates_first():
    memory = TermMemory("王宇")
    memory.observe(_segment(["介绍声学模型", " PyTorch", " 方法"], 0))
    memory.observe(_segment(["使用声学模型", " PyTorch", " 工具"], 5))
    assert set(memory.dynamic_terms) == {"声学模型", "PyTorch"}
    original = _segment([*"使用生学模型分析", " Py", " Torch", *"欢迎王羽加入"])
    assert [c.term for c in memory.candidates(original)] == ["王宇", "声学模型", "PyTorch"]


def test_dynamic_terms_can_come_from_a_self_introduction_or_a_title():
    memory = TermMemory(None)
    memory.observe(_segment(["大", "家", "好，", "我", "叫", "林", "杉。"]))
    memory.observe(_segment("请林杉老师上台", 20.))
    assert memory.dynamic_terms == ("林杉",)


def test_multireading_character_with_a_matching_pronunciation_is_reviewable():
    original = _segment("前往虫庆开会")
    candidate, = TermMemory("重庆").candidates(original)
    review = _segment("前往重庆开会")
    assert confirm_term(original, candidate, review) == review


@pytest.mark.parametrize("text", [
    "这是一句普通话", "老师告诉我们", "这里使用一个模型", "这是我们的系统",
    "https://PyTorch.org", "发送给me@PyTorch.io", "PyTorchPyTorchPyTorch",
    "Hello World", "PyTorch PyTorch", "PyTorch", "AReallyVeryLongTermThatShouldNotBeSaved",
])
def test_generic_sentences_urls_replays_and_excessive_length_are_not_learned(text):
    memory = TermMemory(None)
    memory.observe(_segment([text, "资料"], 0))
    memory.observe(_segment([text, "教程"], 10))
    assert not memory.dynamic_terms


def test_bounded_dynamic_memory_and_candidate_count():
    memory = TermMemory(None)
    for i in range(70):
        memory.observe(_segment(["介绍", f"Widget{i}", "接口"], i * 2))
        memory.observe(_segment(["更新", f"Widget{i}", "功能"], i * 2 + 1))
    assert len(memory.dynamic_terms) == 16 and "Widget0" not in memory.dynamic_terms
    assert len(TermMemory("陈晨").candidates(_segment("请问陈辰到了随后陈辰来了接着陈辰走了后来陈辰回家"))) == 3
