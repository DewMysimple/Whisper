"""Profile choice uses only matched tune rows. Frozen evaluations stay separate."""
from copy import deepcopy
import json

import pytest

from tests.benchmark.quality_metrics import actual_boundary_metrics, entity_metrics, mixed_text_metrics
from tests.benchmark.rank_calibration import main, rank, summarize_report, validate
from whisper_subtitle.domain.presets import derive_preset


def _row(key="a", variant="default", *, axis="window", split="tune",
         text="雷均", srt=None, reference="雷军", seconds=1., **effective):
    def scores(output):
        labels = [{"term": "雷军", "kind": "name", "confusions": ["雷均"]}] if reference else []
        return {**mixed_text_metrics(reference, output),
                **entity_metrics(reference, output, labels, ["雷均"]),
                "unexpected": int(bool(output) and not reference)}

    overrides = {k: v for k, v in effective.items() if k != "overlap_ms"}
    return {
        "axis": axis, "variant": variant, "sample_id": key, "split": split, "effective": effective,
        "input_sha256": key, "reference_sha256": key, "category": "cn", "source_kind": "real",
        "timing": {"model_id": "qwen3-asr-1.7b"}, "seconds": seconds,
        "preset": "cn", "parameters": derive_preset("cn", overrides).transcription_options(),
        "txt": scores(text), "srt": scores(text if srt is None else srt),
        "boundary": actual_boundary_metrics([], [], []),
    }


def test_rank_matches_by_axis_and_id_without_pooled_coverage_or_a_speed_advantage():
    rows = [_row("a", "20", seconds=.01, chunk_length=20), _row("b"), _row("a"),
            _row("a", "15", text="雷军", seconds=2, chunk_length=15),
            _row("a", "25", text="雷军", chunk_length=25), _row("b", "25", chunk_length=25),
            _row("a", axis="other", text="雷军"), _row("a", "15", axis="other", chunk_length=15)]
    result = rank(rows)
    assert rank(rows[::-1]) == result
    assert [(r["axis"], r["variant"]) for r in result if r["recommended"]] == [
        ("window", "15"), ("window", "25"),
    ]
    item = next(s for s in result if s["variant"] == "25")
    assert item["sample_ids"] == ["a", "b"]
    assert item["baseline"]["txt_errors"] == item["baseline"]["srt_misses"] == 2
    assert item["candidate"]["txt_confusions"] == item["candidate"]["srt_insertions"] == 1
    assert item["delta"]["txt_distractors"] == -1 and item["relative"]["txt_errors"] == -.5
    assert item["relative"]["txt_hits"] is None and item["relative"]["seconds"] == 0
    assert item["baseline"]["boundary_repeats"] is None
    assert not next(s for s in result if s["variant"] == "20")["eligible"]


def test_adverse_single_sample_subtitle_or_unspoken_distractor_vetoes_switch():
    rows = [_row("a"), _row("a", "15", text="雷军", chunk_length=15),
            _row("b", text="雷军"), _row("b", "15", text="雷军", srt="雷均", chunk_length=15),
            _row("silent", text="", reference=""),
            _row("silent", "15", text="雷均", reference="", chunk_length=15)]
    item, = rank(rows)
    assert not item["recommended"]
    assert "srt_name_misses" in item["regressions"]["b"]
    assert "txt_unexpected" in item["regressions"]["silent"]
    assert item["candidate"]["txt_unexpected"] == 1


def test_repeats_are_compared_only_with_the_same_measured_cuts_and_reference_subset():
    before, after = _row(), _row(variant="15", text="雷军", chunk_length=15)
    reference = [{"start": 1., "end": 3., "text": "雷军"}]
    before["boundary"] = actual_boundary_metrics(reference, reference, [1.7])
    after["boundary"] = actual_boundary_metrics(reference, reference * 2, [1.7])
    item, = rank([before, after])
    assert item["delta"]["boundary_repeats"] == 1
    assert item["improved"] and not item["recommended"]
    after["boundary"]["boundary_cut_times"] = [2.]
    item, = rank([before, after])
    assert item["recommended"] and item["delta"]["boundary_repeats"] is None


def test_shortest_equal_quality_prompt_is_preferred_and_hotwords_can_vary_per_file():
    rows = []
    for key in ("a", "b"):
        rows += [_row(key), _row(key, "long", text="雷军", hotwords=key + " longer", seconds=.01),
                 _row(key, "short", text="雷军", hotwords=key)]
    a, b = rank(rows)
    assert a["single_factor"] and a["changed_parameters"] == ["hotwords"]
    assert a["recommended"] and a["variant"] == "short" and not b["recommended"]
    assert a["samples"][1]["effective"] == {"hotwords": "b"}


def test_only_named_vad_combinations_may_tune_multiple_parameters():
    options = {"vad_threshold": .1, "min_silence_duration_ms": 500}
    result, = rank([_row(axis="vad-combined"), _row("a", "mixed", axis="vad-combined", **options)])
    assert not result["single_factor"]
    with pytest.raises(ValueError):
        rank([_row(), _row("a", "mixed", **options)])
    with pytest.raises(ValueError):
        rank([_row(axis="vad-combined"),
              _row("a", "mixed", axis="vad-combined", vad_threshold=.1, chunk_length=15)])
    item, = rank([_row(chunk_length=5, vad_filter=False),
                  _row("a", "0", chunk_length=5, vad_filter=False, overlap_ms=0)])
    assert item["changed_parameters"] == ["overlap_ms"]


def test_validate_rejects_search_and_unpaired_samples_and_never_returns_a_ranking():
    before = _row(split="holdout")
    candidate = _row("a", "cn", split="holdout", language="zh", chunk_length=20, text="雷军")
    item, = validate([before, candidate])
    assert "recommended" not in item and item["improved"] and not item["single_factor"]
    with pytest.raises(ValueError):
        validate([before, candidate, dict(candidate, variant="alternative")])
    with pytest.raises(ValueError):
        validate([before, candidate, _row("b", split="holdout")])
    with pytest.raises(ValueError):
        validate([before, {**candidate, "split": "tune"}])
    with pytest.raises(ValueError):
        rank([before, candidate])


def test_incomplete_and_duplicate_rows_and_condition_drift_cannot_rank():
    base, trial = _row(), _row("a", "short", chunk_length=15)
    for rows in ([], [base], [trial], [base, base, trial], [base, trial, trial],
                 [base, trial, _row("b"), _row("b", "short", chunk_length=20)]):
        with pytest.raises(ValueError):
            rank(rows)
    for field, value in (
        ("sample_id", "unknown"), ("split", "holdout"), ("input_sha256", "other"),
        ("reference_sha256", "other"), ("preset", "en"), ("axis", "other"),
        ("timing", {"model_id": "qwen3-asr-0.6b"}), ("status", "failed"),
        ("seconds", float("inf")), ("seconds", -1.), ("effective", {"chunk_length": 20}),
    ):
        with pytest.raises(ValueError):
            rank([base, {**trial, field: value}])
    for key in ("mixed_edit_count", "entity_misses", "entity_expected", "entity_insertions"):
        altered = deepcopy(trial)
        altered["txt"][key] = None
        with pytest.raises(ValueError):
            rank([base, altered])


def _grid(validation=False):
    split = "holdout" if validation else "tune"
    sample = "private-sample"
    return {
        "model_id": "qwen3-asr-1.7b", "status": "completed", "validation": validation,
        "plan": {"terms": {"ids": [sample], "variants": {"two": {"hint_count": 2}}}},
        "results": [
            _row(sample, axis="terms", split=split),
            _row(sample, "two", axis="terms", split=split, hotwords="secret\n雷军", text="雷军"),
        ],
    }


@pytest.mark.parametrize("validation", [True, False])
def test_report_entrypoint_hides_prompts_transcript_and_sample_ids(validation, tmp_path, capsys):
    grid = _grid(validation)
    path = tmp_path / "report.json"
    path.write_text(json.dumps(grid), encoding="utf8")
    main([str(path)])
    output = capsys.readouterr().out
    assert ("holdout" if validation else "tune") in output
    assert ("recommended" in output) is not validation
    assert "terms two 1 -1/-1" in output
    assert not any(value in output for value in ("private-sample", "secret", "雷军"))


@pytest.mark.parametrize("problem", [
    "failed", "unknown-model", "wrong-model", "missing-mode", "wrong-mode", "duplicate-id",
    "missing-axis", "wrong-options", "duplicate-row", "extra-variant", "missing-row",
])
def test_summary_requires_a_completed_grid_matching_one_model_and_one_plan(problem):
    report = _grid()
    axis = report["plan"]["terms"]
    if problem == "failed":
        report["status"] = "running"
    elif problem == "unknown-model":
        report["model_id"] = "unknown"
    elif problem == "wrong-model":
        report["model_id"] = "qwen3-asr-0.6b"
    elif problem == "missing-mode":
        del report["validation"]
    elif problem == "wrong-mode":
        report["validation"] = True
    elif problem == "duplicate-id":
        axis["ids"] *= 2
    elif problem == "missing-axis":
        report["plan"]["another"] = axis
    elif problem == "wrong-options":
        axis["variants"]["two"]["hint_count"] = 3
    elif problem == "duplicate-row":
        report["results"].append(report["results"][1])
    elif problem == "extra-variant":
        report["results"][1]["variant"] = "unplanned"
    elif problem == "missing-row":
        report["results"].pop()
    with pytest.raises(ValueError):
        summarize_report(report)


def test_report_entrypoint_exits_with_an_error_and_no_summary_on_malformed_data(tmp_path, capsys):
    path = tmp_path / "report.json"
    path.write_text('{"secret":', encoding="utf8")
    with pytest.raises(SystemExit) as exc:
        main([str(path)])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert not output.out and "secret" not in output.err
