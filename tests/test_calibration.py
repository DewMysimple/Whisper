"""Calibration boundaries must come from measurements unavailable to ASR."""
import json
from types import SimpleNamespace

import pytest

from tests.benchmark import run_calibration as cal
from tests.benchmark.run_cut_pairs import difference
from whisper_subtitle.domain.transcription import TranscribedSegment, TranscribedWord


def test_changed_or_reused_media_cannot_cross_splits(tmp_path):
    media = tmp_path / "a.wav"
    media.write_bytes(b"untouched")
    item = dict(id="a", path="a.wav", sha256=cal.perf.digest(media), split="tune")
    manifest = tmp_path / "samples.json"
    manifest.write_text(json.dumps({"samples": [item]}))
    rows = cal.load_corpora([manifest])
    assert cal.select(rows, ["a"], "tune") == rows
    with pytest.raises(ValueError):
        cal.select(rows, ["a"], "holdout")
    manifest.write_text(json.dumps({"samples": [item, dict(item, id="b", split="holdout")]}))
    with pytest.raises(ValueError, match="duplicated"):
        cal.load_corpora([manifest])
    media.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Changed"):
        cal.load_corpora([manifest])


def test_reference_does_not_become_prompt():
    sample = dict(glossary=["given", "decoy"], entities=[{"term": "secret", "kind": "technical"}],
                  reference_text="secret", overrides={"chunk_length": 5})
    assert cal.options(sample, {}) == {"chunk_length": 5}
    assert cal.options(sample, dict(glossary=True, overrides={"chunk_length": 30})) == {
        "hotwords": "given\ndecoy", "chunk_length": 30,
    }


def test_actual_word_measurement_is_independent_of_display():
    segment = TranscribedSegment(0, 5, "甲", (TranscribedWord(1, 2, "甲"),))
    window = SimpleNamespace(kind="hard", raw=segment, resolved=segment, cut_sample=4*16000)
    sample = dict(reference_text="甲乙", word_level=True, reference_spans=[
        dict(text="甲", start=1, end=2), dict(text="乙", start=3.5, end=4.5),
    ])
    row = cal.evaluate(sample, [window], "甲", "1\n00:00:00,000 --> 00:00:04,500\n甲乙\n")
    assert row["srt"]["mixed_edit_count"] == 0
    assert row["hard"]["boundary_omission_count"] == 1
    assert row["raw"]["mixed_edit_count"] == 1


def test_cut_attribution_excludes_preexisting_errors_and_distant_changes():
    spans = [dict(start=i, end=i+1, text=t) for i, t in enumerate("甲乙丙丁戊")]
    row = difference(spans, "甲丙丁戊", "甲丁", [2.0])
    assert row["new_deletions"] == [2]
    assert row["eligible_units"] == 1
    assert difference(spans, "甲乙丙丁戊", "甲乙乙丙丁戊", [2.0])["new_insertions"] == 1
    uncertain = difference(spans, "甲乙丙丁戊", "甲己丁戊", [2.0])
    assert uncertain["uncertain_units"] == [1, 2]
    assert uncertain["new_deletions"] == []
    with pytest.raises(ValueError):
        difference(spans, "甲", "乙", [])


def test_pairing_refuses_condition_and_sample_drift():
    row = dict(sample_id="sample", preset="cn", parameters={}, split="tune",
               input_sha256="pcm", reference_sha256="reference")
    report = dict(status="completed", model_id="id", hardware={}, checkpoint={}, environment={},
                  scorer="known", results=[row])
    for change in (dict(status="failed"), dict(model_id="other"), dict(checkpoint={"changed": 1}),
                   dict(results=[dict(row, input_sha256="other")]), dict(results=[row, row])):
        with pytest.raises(ValueError):
            cal.check_paired(report, {**report, **change})
    candidate = dict(report, results=[dict(row, parameters={"language": "zh"})])
    with pytest.raises(ValueError):
        cal.check_paired(report, candidate)
    cal.check_paired(report, candidate, same_parameters=False)


def test_rescore_checks_window_and_output_hashes(tmp_path):
    from tests.benchmark.rescore_calibration import rescore

    directory = tmp_path / "silent"
    directory.mkdir()
    for suffix in (".txt", ".md", ".srt"):
        (directory / ("result" + suffix)).write_text("")
    trace = directory / "windows.json"
    trace.write_text("[]")
    sample = dict(reference_text="", sha256="digest")
    row = dict(sample_id="silent", reference_sha256=cal.fingerprint(sample),
               input_sha256="digest", trace_sha256=cal.perf.digest(trace),
               output_sha256={k: cal.perf.digest(directory / ("result" + k))
                              for k in (".txt", ".md", ".srt")})
    path = tmp_path / "report.json"
    cal.perf.write_json(path, dict(status="completed", scorer="prior", results=[row]))
    inputs = {"silent": (sample, None)}
    assert rescore(path, inputs)["results"][0]["txt"]["unexpected"] == 0
    trace.write_text("[{}]")
    with pytest.raises(ValueError, match="Trace"):
        rescore(path, inputs)
    trace.write_text("[]")
    (directory / "result.txt").write_text("changed")
    with pytest.raises(ValueError, match="Output"):
        rescore(path, inputs)


def test_readonly_control_preparation_requires_aligned_source(tmp_path):
    from tests.benchmark.prepare_calibration_controls import selected, store

    import numpy as np

    source = tmp_path / "source"
    source.mkdir()
    created = store(source, "clip", 16000, np.zeros(16000),
                    [dict(start=.1, end=.7, text="sample")],
                    source_kind="recording", preset_id="en_v1")
    cal.perf.write_json(source / "quality_corpus.json", {"samples": [created]})
    with pytest.raises(ValueError, match="truncate"):
        selected(tmp_path, source, "clip", .5, "english")
    row = selected(tmp_path, source, "clip", .8, "english")
    assert row["reference_text"] == "sample" and row["duration_seconds"] == .8
    (source / "clip.wav").write_bytes(b"other")
    with pytest.raises(ValueError, match="changed"):
        selected(tmp_path, source, "clip", .8, "english")


def test_omit_one_only_changes_one_word_and_only_inside_scope():
    from tests.benchmark.run_boundary_recovery import omit_one, attribution
    words = tuple(TranscribedWord(i, i+1, char) for i, char in enumerate("风轻云淡"))
    left = TranscribedSegment(0, 5, "风轻云淡", words)

    from whisper_subtitle.infrastructure.qwen_trace import WindowRecorder
    recorder = WindowRecorder(None)
    with omit_one("left") as log:
        assert recorder.observe(left, left).resolved.text == "风轻云"
        assert log["removed"] == "淡"
        assert recorder.observe(left, left).resolved == left
    assert recorder.observe(left, left).resolved == left
    assert attribution("风轻云淡", "风轻云", "风轻云淡")["restored"]
    assert not attribution("风轻云淡", "风轻云", "风轻云淡淡")["restored"]
    assert not attribution("风轻云淡", "风轻", "风轻云淡")["single_deletion"]
    assert not attribution("风轻云淡", "风轻云旦", "风轻云淡")["restored"]


def test_measurements_are_rotated_and_incomplete_blocks_are_rejected():
    from tests.benchmark.compare_recognition_profiles import rotation, summarize
    profiles = ["standard", "smart", "precision"]
    rows = []
    for i, cycle in enumerate(rotation(profiles)):
        for order, key in enumerate(cycle):
            rows.append(dict(profile=key, order=order, seconds=[1, 5, 3][i],
                             output_sha256={"txt": str(i) if key == "smart" else "x"},
                             txt={"mixed_edit_count": 1}, srt={"mixed_edit_count": 0}))
    summary = summarize(rows, profiles)
    assert summary["standard"]["median_seconds"] == 3
    assert summary["precision"]["matched_repeats"]
    assert not summary["smart"]["matched_repeats"]
    with pytest.raises(ValueError):
        summarize(rows[:-1], profiles)
    with pytest.raises(ValueError):
        rotation(["standard"] * 2)


def test_dynamic_probe_changes_only_third_spelling_and_preserves_all_times():
    from types import SimpleNamespace
    from tests.benchmark.run_dynamic_recovery import mishear_third

    def stream():
        for i in range(4):
            words = tuple(TranscribedWord(i + j / 10, i + (j + 1) / 10, term)
                          for j, term in enumerate(("测试", "语音", "识别。")))
            yield TranscribedSegment(i, i + 1, "测试语音识别。", words)

    engine = SimpleNamespace(_window_segments=stream)
    with mishear_third(engine) as starts:
        rows = list(engine._window_segments())
    assert starts == [0, 1, 2, 3]
    assert engine._window_segments is stream
    assert [r.text for r in rows] == ["测试语音识别。"] * 2 + ["测试语音时别。", "测试语音识别。"]
    assert "".join(w.word for w in rows[2].words) == rows[2].text

    def times(segments):
        return [(w.start, w.end) for segment in segments for w in segment.words]

    assert times(stream()) == times(rows)


def test_dual_selection_uses_only_distinct_supplied_terms():
    from tests.benchmark.run_dual_review import choose

    terms = "AI,语音识别,Python"
    assert choose(terms, "AI", "AI 和 Python") == "second"
    assert choose(terms, "AI", "语音识别和 Python") == "first"
    assert choose(terms, "AI", "AI AI AI") == "first"
    assert choose(terms, "", "said") == "first"
    assert choose(None, "", "AI") == "first"
