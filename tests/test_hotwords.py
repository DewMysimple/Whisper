"""Recognition audits and subtitle layout agree on lexical boundaries."""
import pytest

from whisper_subtitle.domain.quality import audit_and_terms, hotword_audit
from whisper_subtitle.domain.subtitle_layout import TimedUnit, join_text, protect_phrases
from whisper_subtitle.domain.subtitles import SubtitleOptions


@pytest.mark.parametrize(("term", "text"), [
    ("AI", "said Chair OpenAI AIs pre_AI AI3"),
    ("API", "APIS API_v2 API-A API.3 MyApi"),
    ("C", "C++ C#"), ("C++", "C++17"), ("C#", "C#9"),
    (".NET", "ASP.NET .net8"), ("NET", ".NET"),
    ("Wi-Fi", "Wi-Fi6"), ("Node", "Node.js"), ("1.7B", "11.7B"),
    ("Visual Studio", "Nonvisual Studio Visual StudioX"),
    ("Visual Studio", "Visual. Studio"),
    ("张三", "名单有张、三位老师。"),
    ("李冬梅", "李、冬、梅"), ("李冬梅", "李。冬梅"),
    ("李冬梅", "李，冬梅"), ("李冬梅", "李冬\n梅"),
    ("API文档", "API、文档"), ("++", "++"),
])
def test_reject_substrings_identifiers_and_unrelated_text(term, text):
    audit, protected = audit_and_terms(term, text)
    assert audit["matched_count"] == 0
    assert audit["missing_terms"] == [term]
    assert not protected


@pytest.mark.parametrize(("term", "text"), [
    ("AI", "基于ＡＩ推理"), ("API2", "接口api2。"),
    ("Wi-Fi", "通过 Wi‑Fi 连接"), ("C++", "C++ 与 C#。"),
    ("C#", "使用Ｃ＃。"), (".NET", "基于.NET 的服务"),
    ("Qwen3-ASR-1.7B", "使用 QWEN3-ASR-1.7b。"),
    ("Visual Studio Code", "使用visual   Studio\tCode开源软件"),
    ("张三", "这位 张 三 先生"), ("李冬梅", "李 冬、梅说。"),
    ("云计 算", "云计算平台"), ("GPU加速", "使用GPU 加速。"),
])
def test_original_user_spelling_and_hint_order_are_preserved(term, text):
    hints = f"missing; {term}， {term} \nOther"
    audit, protected = audit_and_terms(hints, text)
    assert audit == hotword_audit(hints, text)
    assert audit["term_count"] == 3
    assert audit["matched_terms"] == [term]
    assert audit["missing_terms"] == ["missing", "Other"]
    assert protected == (term,)


@pytest.mark.parametrize(("present", "absent"), [(10, 15), (27, 2), (23, 24), (450, 300)])
def test_only_the_two_previews_are_limited(present, absent):
    hits = [f"X{i}" for i in range(present)]
    misses = [f"Y{i}" for i in range(absent)]
    hints = ",".join(hits + misses)
    assert len(hints) <= 4000
    audit, protected = audit_and_terms(hints, " ".join(hits + hits[:5]))
    assert audit == {
        "term_count": present + absent, "matched_count": present, "missing_count": absent,
        "matched_terms": hits[:20], "missing_terms": misses[:20],
        "omitted_term_count": max(0, present - 20) + max(0, absent - 20),
    }
    assert protected == tuple(hits)


def timed(*words):
    return [TimedUnit(i * .2, (i + 1) * .2, word.strip(), word.startswith(" "))
            for i, word in enumerate(words)]


def test_real_match_does_not_protect_a_different_substring_or_join_unrelated_words():
    units = timed("I", " said", " nothing", " about", " AI", " sa", "id", " A", " I")
    audit, terms = audit_and_terms("AI", join_text(units))
    assert audit["matched_terms"] == ["AI"]
    assert protect_phrases(units, terms, SubtitleOptions()) == units


def test_folded_offsets_preserve_layout_punctuation_and_hard_limits():
    units = timed("ß", " Ｖisual", " Studio", " Code", "李", "冬、", "梅")
    _, terms = audit_and_terms("Visual Studio, Visual Studio Code, 李冬梅", join_text(units))
    result = protect_phrases(units, terms, SubtitleOptions())
    assert [unit.text for unit in result] == ["ß", "Ｖisual Studio Code", "李冬、梅"]
    assert join_text(result) == join_text(units)
    assert result[-1].end == units[-1].end
    narrow = protect_phrases(units, terms, SubtitleOptions(max_characters_per_line=8))
    assert all(len(unit.text) <= 8 for unit in narrow)


def test_long_gap_prevents_subtitle_binding_even_within_a_known_name():
    units = timed("李", "冬、") + [TimedUnit(1.2, 1.5, "梅")]
    assert protect_phrases(units, ("李冬梅",), SubtitleOptions()) == units
