"""Deterministic Qwen benchmark checks without ASR, audio devices or GPU."""

from __future__ import annotations

import math

import pytest

from tests.benchmark.quality_metrics import (
    boundary_metrics,
    compare_reports,
    mixed_text_metrics,
    srt_cues,
    subtitle_metrics,
    term_metrics,
    text_metrics,
    timing_metrics,
)
from whisper_subtitle.domain.models import DEFAULT_MODEL_ID, MODELS_BY_ID
from whisper_subtitle.domain.subtitles import SubtitleOptions


def _cue(start: float, end: float, text: str) -> dict:
    return {"start": start, "end": end, "text": text}


def test_mixed_units_are_distinct_from_historical_cer_and_wer():
    reference = "測試Ｑｗｅｎ３-ASR系統"
    candidate = "测试 qwen3 asr 系统"
    old = text_metrics(reference, candidate)
    assert old["cer"] > 0 and old["wer"] > 0
    assert mixed_text_metrics(reference, candidate) == {
        "mixed_reference_units": 6,
        "mixed_edit_count": 0,
        "mixed_error_rate": 0.0,
    }
    assert mixed_text_metrics("你好，World!", "你 word")["mixed_error_rate"] == 2 / 3
    assert mixed_text_metrics("hello world", "")["mixed_error_rate"] == 1
    assert mixed_text_metrics("你好", "你 好 好")["mixed_error_rate"] == .5
    assert text_metrics(reference, candidate) == old


def test_missing_reference_and_explicit_silence_remain_distinct():
    assert mixed_text_metrics(None, "unexpected")["mixed_reference_units"] is None
    assert mixed_text_metrics("", "unexpected")["mixed_reference_units"] == 0
    for reference in (None, "", "。"):
        assert mixed_text_metrics(reference, "unexpected")["mixed_error_rate"] is None
    assert text_metrics("", "您好")["unexpected_text_units"] == 2


def test_term_hits_are_distinct_and_respect_latin_word_boundaries():
    terms = ["Qwen3-ASR", "qwen3 ASR", "正體字", "GPU", "AI", "test", "模型"]
    scores = term_metrics(terms, "模型 qwen3-asr，Qwen3 ASR 支援正体字。GPU中文，OpenAI testing")
    assert scores == {
        "term_count": 6,
        "term_hit_count": 4,
        "term_hit_rate": 4 / 6,
        "missing_terms": ["AI", "test"],
    }
    assert term_metrics(["转录"], "")["term_hit_rate"] == 0
    assert term_metrics(None, "模型")["term_hit_rate"] is None
    assert term_metrics([], "模型")["term_hit_count"] is None


@pytest.mark.parametrize("invalid", ["ASR", [None], [""], ["!?"]])
def test_invalid_term_labels_do_not_inflate_recall(invalid):
    with pytest.raises(ValueError):
        term_metrics(invalid, "ASR")


def test_subtitle_measurement_preserves_legacy_parser_and_multiline_layout():
    source = "1\r\n00:00:01,100 --> 00:00:01,600\r\n123456789\r\n你好\r\n"
    assert srt_cues(source) == [_cue(1.1, 1.6, "123456789 你好")]
    retained = srt_cues(source, preserve_lines=True)
    assert retained == [_cue(1.1, 1.6, "123456789\n你好")]
    scores = subtitle_metrics(source, {"max_characters_per_line": 8})
    assert scores == subtitle_metrics(retained, SubtitleOptions(max_characters_per_line=8))
    assert scores["mean_cps"] == scores["max_cps"] == scores["p95_cps"] == 22
    assert scores["fast_cue_count"] == scores["short_cue_count"] == 1
    assert scores["overlong_line_count"] == scores["excess_line_cue_count"] == 1
    assert scores["min_gap_ms"] is scores["mean_gap_ms"] is None


def test_intervals_are_quantized_at_srt_precision_and_classified_once():
    cues = [
        _cue(0, .8, "1234567890123456"),  # exactly 20 CPS and 800 ms
        _cue(.88, 1.679, "你"),           # target gap, short by 1 ms
        _cue(1.679, 3, "hello"),          # touching
        _cue(3.079, 3.879, "字幕"),       # 1 ms short of the target gap
        _cue(3.878, 10.879, "text"),      # overlap and overlong by 1 ms
    ]
    scores = subtitle_metrics(cues)
    assert scores["short_gap_count"] == 2
    assert scores["overlap_count"] == 1
    assert scores["min_gap_ms"] == -1
    assert scores["mean_gap_ms"] == (80 + 0 + 79 - 1) / 4
    assert scores["short_cue_count"] == scores["long_cue_count"] == 1
    assert scores["short_cue_rate"] == 1 / 5
    assert scores["fast_cue_count"] == 0
    assert scores["max_cps"] == 20
    assert subtitle_metrics(cues, {"cue_gap_ms": 0})["short_gap_count"] == 0


def test_invalid_durations_never_create_infinite_rates_or_bias_distributions():
    invalid = [_cue(1, 1.0001, "bad"), _cue(3, 2, "bad")]
    for items in ([], invalid):
        scores = subtitle_metrics(items)
        assert scores["cue_count"] == scores["invalid_duration_count"] == len(items)
        assert scores["short_cue_count"] == scores["fast_cue_count"] == 0
        for key in ("short_cue_rate", "fast_cue_rate", "mean_cps", "max_cps", "p95_cps"):
            assert scores[key] is None
    scores = subtitle_metrics(invalid + [_cue(4, 4.5, "a b!")])
    assert scores["short_cue_rate"] == 1
    assert scores["mean_cps"] == 8


def test_p95_is_the_nearest_rank_and_includes_only_positive_durations():
    cues = [_cue(i, i + 1, "a" * (20 - i)) for i in range(20)]
    scores = subtitle_metrics(cues, {"max_characters_per_second": 10})
    assert scores["p95_cps"] == 19
    assert scores["mean_cps"] == 10.5
    assert scores["fast_cue_rate"] == .5


@pytest.mark.parametrize(("left", "right", "missing", "repeated"), [
    ("今天測試", "QWEN 模型", 0, 0),
    ("今天", "Qwen 模型", 2, 0),
    ("今天测试", "测试 Qwen 模型", 0, 1),
    ("今天测试 Qwen", "Qwen模型", 0, 1),
    ("今天测试", "other 模型", 0, 0),  # one substitution, no omitted unit
])
def test_boundary_scores_cross_cue_text_including_partial_omissions(left, right, missing, repeated):
    reference = [_cue(29, 31, "今天测试Qwen模型")]
    cues = [_cue(27, 30, "前文" + left), _cue(30, 33, right + "结束")]
    scores = boundary_metrics(reference, cues)
    assert scores["boundary_reference_count"] == 1
    assert scores["boundary_omitted_units"] == missing
    assert scores["boundary_omission_count"] == int(missing > 0)
    assert scores["boundary_repeat_count"] == repeated


def test_boundary_uses_annotated_times_and_tolerates_intended_repetition():
    first = _cue(29, 31, "好好学习")
    second = _cue(59, 61, "Qwen ASR")
    cues = [first, _cue(32, 33, "Qwen ASR"), _cue(61.4, 62, "Qwen ASR Qwen ASR")]
    scores = boundary_metrics([first, second], cues)
    assert scores["boundary_repeat_count"] == 1
    assert scores["boundary_repeat_rate"] == .5
    assert scores["boundary_omission_count"] == 0
    exact = boundary_metrics([first, second], cues, margin_seconds=0)
    assert exact["boundary_omitted_units"] == 2
    assert exact["boundary_omission_rate"] == .5
    assert exact["boundary_repeat_count"] == 0
    assert boundary_metrics([], cues)["boundary_repeat_count"] is None
    assert boundary_metrics(None, [])["boundary_omission_rate"] is None


@pytest.mark.parametrize("span", [_cue(2, 1, "x"), _cue(0, math.inf, "x"), _cue(1, 2, "!")])
def test_invalid_reference_intervals_are_rejected(span):
    with pytest.raises(ValueError):
        boundary_metrics([span], [])
    with pytest.raises(ValueError):
        boundary_metrics([], [], margin_seconds=-.1)


def test_report_comparison_preserves_old_keys_and_does_not_invent_missing_deltas():
    row = {"sample_id": "sample", "model_id": "model", "input_sha256": "input",
           "reference_sha256": "ref", "status": "completed"}
    before = {"results": [{**row, "metrics": {"cer": .25, "term_hit_rate": .5}}]}
    after = {"results": [{**row, "metrics": {"cer": .25, "term_hit_rate": 1, "mean_cps": 8}}]}
    delta = compare_reports(before, after)[0]["delta_candidate_minus_baseline"]
    assert delta["cer"] == 0 and delta["term_hit_rate"] == .5
    assert delta["mean_cps"] is None
    assert "overlap_count" not in delta
    after["results"][0]["reference_sha256"] = "changed"
    assert not compare_reports(before, after)[0]["comparable"]


def test_duplicate_references_never_reuse_a_single_matched_cue():
    references = [_cue(n, n + 1, "保存好原始文件。") for n in (1, 3, 5)]
    scores = timing_metrics(references, [references[1]])
    assert scores["matched_reference_count"] == 0
    assert scores["matched_reference_indices"] == []
    assert scores["mean_boundary_offset_seconds"] is None
    assert timing_metrics(references[:1], references)["matched_reference_count"] == 0


def test_boundary_substitutions_and_extra_context_cannot_hide_unmatched_phrases():
    expected = [_cue(1, 2, "保存"), _cue(9, 11, "测试 Qwen")]
    output = [_cue(2.1, 4, "原始文件"), _cue(9, 10, "测试"), _cue(10, 11, "Ｑｗｅｎ")]
    scores = boundary_metrics(expected, output)
    assert scores["boundary_omission_count"] == 0
    assert scores["boundary_exact_match_count"] == 1
    assert scores["boundary_unmatched_rate"] == .5
    assert boundary_metrics([], output)["boundary_unmatched_rate"] is None
    assert boundary_metrics([_cue(1, 2, "ASR")], [_cue(1, 2, "ASRtools")])["boundary_unmatched_rate"] == 1


def _report(*ids, mode="cold"):
    model = DEFAULT_MODEL_ID
    assets = {asset: {"model.safetensors": "a" * 64}
              for asset in (model, MODELS_BY_ID[model].companion_id)}
    return {
        "measurement_version": 2, "mode": mode, "model_fingerprints": {model: assets},
        "results": [
            {"sample_id": sample, "model_id": model, "input_sha256": "a" * 64,
             "reference_sha256": "b" * 64, "preset_id": "cn", "parameters": {"chunk_length": 30},
             "subtitle_options": {"cue_gap_ms": 80}, "metrics": {"cer": 0.5}, "status": "completed"}
            for sample in ids
        ],
    }


def test_changed_timing_subset_suppresses_delta_even_if_each_side_matches_one_cue():
    spans = [_cue(1, 2, "甲"), _cue(4, 5, "乙")]
    delayed = _cue(6, 7, "乙")
    baseline, candidate = _report("a"), _report("a")
    old = baseline["results"][0]
    new = candidate["results"][0]
    old["metrics"] = timing_metrics(spans, [spans[0], delayed])

    def delta():
        return compare_reports(baseline, candidate)[0]["delta_candidate_minus_baseline"]["mean_boundary_offset_seconds"]

    new["metrics"] = timing_metrics(spans, spans)
    assert delta() == -1
    new["metrics"] = timing_metrics(spans, spans[:1])
    assert delta() is None
    old["metrics"] = timing_metrics(spans, [delayed])
    assert delta() is None
    new["metrics"] = timing_metrics(spans, spans[1:])
    assert delta() == -2
    del old["metrics"]["matched_reference_indices"]
    assert delta() is None


@pytest.mark.parametrize("key", [
    "input_sha256", "reference_sha256", "preset_id", "parameters", "subtitle_options", "metrics",
])
def test_actual_report_cannot_match_missing_inputs_on_both_sides(key):
    report = _report("a")
    del report["results"][0][key]
    assert not compare_reports(report, report)[0]["comparable"]


def test_old_mode_or_protocol_and_incomplete_fingerprints_block_real_comparison():
    valid = _report("a")
    assert compare_reports(valid, valid)[0]["comparable"]
    for key in ("measurement_version", "model_fingerprints", "mode"):
        incomplete = _report("a")
        del incomplete[key]
        assert not compare_reports(incomplete, valid)[0]["comparable"]
    assert not compare_reports(valid, _report("a", mode="per-model"))[0]["comparable"]
    assert not compare_reports(valid, {**valid, "measurement_version": 1})[0]["comparable"]
    for asset in valid["model_fingerprints"][DEFAULT_MODEL_ID]:
        candidate = _report("a")
        files = candidate["model_fingerprints"][DEFAULT_MODEL_ID][asset]
        files["model.safetensors"] = "c" * 64
        assert not compare_reports(valid, candidate)[0]["comparable"]
        files.clear()
        assert not compare_reports(candidate, candidate)[0]["comparable"]


def test_reuse_requires_identical_workload_prefix_but_cold_order_does_not_matter():
    old = _report("a", "b", "c", mode="per-model")
    partial = _report("a", "b", mode="per-model")
    assert all(pair["comparable"] for pair in compare_reports(old, partial))
    changed = _report("b", "a", "c", mode="per-model")
    assert not any(pair["comparable"] for pair in compare_reports(old, changed))
    partial["results"][0]["input_sha256"] = "d" * 64
    assert not any(pair["comparable"] for pair in compare_reports(old, partial))
    old["mode"] = changed["mode"] = "cold"
    assert all(pair["comparable"] for pair in compare_reports(old, changed))


def test_duplicate_rows_and_nonfinite_metrics_cannot_yield_an_apparent_gain():
    old, duplicate = _report("a"), _report("a", "a")
    assert not any(pair["comparable"] for pair in compare_reports(old, duplicate))
    assert not compare_reports(duplicate, old)[0]["comparable"]
    after = _report("a")
    after["results"][0]["metrics"] = {"cer": math.nan, "wer": False}
    old["results"][0]["metrics"]["wer"] = .5
    delta = compare_reports(old, after)[0]["delta_candidate_minus_baseline"]
    assert delta["cer"] is delta["wer"] is None
