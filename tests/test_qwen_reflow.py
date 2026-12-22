"""Synthetic, local-only acceptance checks for the offline reflow benchmark."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tests.benchmark import run_qwen_reflow as runner
from whisper_subtitle.application import reflow
from whisper_subtitle.domain.subtitles import SubtitleOptions
from whisper_subtitle.domain.transcription import TranscribedSegment, TranscribedWord
from whisper_subtitle.infrastructure.transcript_cache import CACHE_DIR_ENV, store_transcript


MODEL = "qwen3-asr-1.7b"
SOURCE = "1\n00:00:00,100 --> 00:00:00,500\nHello World!\n"
REFLOW = "1\n00:00:00,100 --> 00:00:01,350\nHello\nWorld!\n"


def suite(root: Path, original=SOURCE, *, nonspeech=False):
    rows = []
    examples = [("voice", "clear-english", original)]
    if nonspeech:
        examples.extend([("music", "music-only", ""), ("silence", "silence", "")])
    for sample, category, text in examples:
        directory = root / MODEL / sample
        directory.mkdir(parents=True)
        source = directory / "private-file.srt"
        source.write_text(text, encoding="utf-8")
        rows.append({
            "model_id": MODEL, "sample_id": sample, "category": category,
            "transcript": "sensitive transcript", "status": "completed",
            "metrics": {"duration_seconds": 2, "cue_count": int(bool(text))},
        })
    (root / "quality.json").write_text(json.dumps({"schema_version": 1, "results": rows}), encoding="utf-8")
    return root / MODEL / "voice" / "private-file.srt"


def test_audit_counts_cps_width_duration_gaps_overlaps_and_media_bounds():
    text = SOURCE + (
        "\n2\n00:00:00,530 --> 00:00:00,830\nQuick\nwords\n\n"
        "3\n00:00:00,820 --> 00:00:00,820\nA\n\n"
        "4\n00:00:01,000 --> 00:00:02,001\nLast\n"
    )
    options = SubtitleOptions(max_characters_per_line=8)
    row = runner.audit(text, 2, options)
    assert row["cue_count"] == 4
    assert row["overlap_count"] == row["out_of_bounds_count"] == row["invalid_duration_count"] == 1
    assert row["short_cue_count"] == row["fast_cue_count"] == 2
    assert row["short_gap_count"] == row["overlong_line_count"] == row["excess_line_cue_count"] == 1
    assert row["min_gap_ms"] == -10 and row["max_line_width"] == 12
    assert row["characters_sha256"] == runner.audit(text.replace("\nwords", " words"), 2, options)["characters_sha256"]
    with pytest.raises(ValueError, match="Malformed"):
        runner.audit("1\ninvalid timestamp\nsecret\n", 1, options)


def test_multiple_suites_compare_same_layout_without_reporting_private_content(tmp_path, monkeypatch, capsys):
    roots = [tmp_path / "first", tmp_path / "second"]
    originals = [suite(root, nonspeech=True) for root in roots]
    out = tmp_path / "result"
    calls = []

    def render(path, options):
        calls.append(path)
        assert path.is_absolute() and options.max_characters_per_line == 8 and options.max_lines_per_cue == 2
        return REFLOW

    monkeypatch.setattr(reflow, "render_cached_srt", render)
    monkeypatch.setattr(runner, "isolated_render", runner.render_case)
    monkeypatch.setattr(runner, "sys", SimpleNamespace(modules={}))
    args = ["--suite", *map(str, roots), "--output-dir", str(out), "--runs", "3",
            "--options", '{"max_characters_per_line":8,"max_lines_per_cue":2}']
    assert runner.main(args) == 0
    assert calls == [path for path in originals for _ in range(4)]
    raw = (out / "report.json").read_text(encoding="utf-8")
    for private in ("sensitive transcript", "Hello", "World", "private-file"):
        assert private not in raw
    assert "Hello" not in capsys.readouterr().out
    report = json.loads(raw)
    assert not report["torch_loaded"]
    summary = report["summary"]
    assert summary["cold_n"] == summary["completed"] == 2
    assert summary["warm_n"] == 6 and summary["skipped"] == 4
    assert summary["character_changes"] == 0 and summary["document_changes"] == 2
    assert summary["delta"]["overlong_line_count"] == summary["delta"]["fast_cue_count"] == -2
    for row in report["results"]:
        if row["status"] == "skipped":
            assert row["n"] == 0 and "warm_ms" not in row
        else:
            assert row["original_unchanged"] and row["repeatable"] and row["characters_preserved"]
            assert row["n"] == len(row["warm_ms"]) == 3
    assert all(path.read_text(encoding="utf-8") == SOURCE for path in originals)
    assert list(out.iterdir()) == [out / "report.json"]
    with pytest.raises(FileExistsError):
        runner.main(args)


@pytest.mark.parametrize("reason", ["empty", "cache", "text", "duration", "overlap", "different", "torch"])
def test_bad_results_never_pass_and_exceptions_do_not_leak_content(reason, tmp_path, monkeypatch):
    root, out = tmp_path / "suite", tmp_path / "report"
    suite(root, "" if reason == "empty" else SOURCE)
    answers = iter([SOURCE, REFLOW])

    def render(*_):
        if reason == "cache":
            raise FileNotFoundError("sensitive file name")
        if reason == "torch":
            runner.sys.modules["torch"] = object()
        if reason == "text":
            return SOURCE.replace("!", "?")
        if reason == "duration":
            return SOURCE.replace("00,500", "02,001")
        if reason == "overlap":
            return SOURCE.replace(" World!", "") + "\n2\n00:00:00,400 --> 00:00:01,500\nWorld!\n"
        if reason == "different":
            return next(answers)
        return SOURCE

    monkeypatch.setattr(reflow, "render_cached_srt", render)
    monkeypatch.setattr(runner, "isolated_render", runner.render_case)
    monkeypatch.setattr(runner, "sys", SimpleNamespace(modules={}))
    assert runner.main(["--suite", str(root), "--output-dir", str(out), "--runs", "1"]) == 1
    raw = (out / "report.json").read_text(encoding="utf-8")
    assert "sensitive" not in raw
    report = json.loads(raw)
    assert report["summary"]["failed"] == 1 and not report["summary"]["skipped"]
    assert report["torch_loaded"] == (reason == "torch")
    if reason == "text":
        assert report["summary"]["character_changes"] == 1
    if reason == "cache":
        assert report["results"][0]["error_type"] == "FileNotFoundError"


@pytest.mark.parametrize("options", [
    ["--runs", "0"], ["--options", '{"unknown":1}'], ["--options", '{"max_lines_per_cue":1.4}'],
])
def test_rejects_invalid_run_count_and_layout_before_creating_report(tmp_path, options):
    out = tmp_path / "out"
    with pytest.raises(SystemExit):
        runner.main(["--suite", str(tmp_path), "--output-dir", str(out), *options])
    assert not out.exists()


def test_real_cache_in_fresh_interpreter_uses_no_models_or_media(tmp_path, monkeypatch):
    root, out, cache = tmp_path / "synthetic", tmp_path / "measurements", tmp_path / "cache"
    source = suite(root, nonspeech=True)
    original = source.read_bytes()
    words = (TranscribedWord(.1, .25, "Hello"), TranscribedWord(.25, .5, " World!"))
    monkeypatch.setenv(CACHE_DIR_ENV, str(cache))
    assert store_transcript(
        source, segments=[TranscribedSegment(.1, .5, "Hello World!", words)],
        model_id=MODEL, preset_id="en_v1", strategy="english_standard",
        format_language="en", duration=2., protected_terms=(), parameters={}, expected_srt=SOURCE,
    )
    monkeypatch.setenv(CACHE_DIR_ENV, "off")
    run = subprocess.run(
        [sys.executable, "-m", "tests.benchmark.run_qwen_reflow", "--suite", str(root),
         "--output-dir", str(out), "--cache-dir", str(cache), "--runs", "2"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30,
    )
    assert run.returncode == 0, (run.stdout, run.stderr)
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    row = report["results"][0]
    assert not report["torch_loaded"] and not row["torch_loaded"]
    assert report["summary"]["cold_n"] == 1 and report["summary"]["warm_n"] == 2
    assert row["characters_preserved"] and row["repeatable"]
    assert source.read_bytes() == original
    assert "Hello" not in run.stdout + run.stderr
