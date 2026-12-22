"""Exercise the SRT cache from the application boundary without a model or media."""

from pathlib import Path
import subprocess
import sys

import pytest

from whisper_subtitle.application.reflow import export_cached_srt, render_cached_srt
from whisper_subtitle.application.transcribe import TranscriptionService
from whisper_subtitle.domain.contracts import TranscriptionRequest
from whisper_subtitle.domain.presets import derive_preset
from whisper_subtitle.domain.quality import audit_and_terms, hotword_audit
from whisper_subtitle.domain.subtitles import SubtitleOptions
from whisper_subtitle.domain.transcription import TranscribedSegment, TranscribedWord, TranscriptionInfo
from whisper_subtitle.infrastructure.output_store import OutputPlan
from whisper_subtitle.infrastructure import transcript_cache


class Recording:
    calls = 0

    def transcribe(self, path, **params):
        self.calls += 1
        assert params["word_timestamps"]
        words = tuple(
            TranscribedWord(0.1 + i * 0.45, 0.5 + i * 0.45, word)
            for i, word in enumerate(("Today", " we", " use", " Visual", " Studio", " Code", " to", " write", " Python."))
        )
        return [TranscribedSegment(0, 4.5, "".join(w.word for w in words), words)], TranscriptionInfo(4.5, "en")


def run_job(root, monkeypatch, enabled=True):
    monkeypatch.setenv("WHISPER_SUBTITLE_CACHE_DIR", str(root / "cache"))
    engine = Recording()
    target = root / "original.srt"
    preset = derive_preset("en_v1", {"hotwords": "not in transcript, Visual Studio Code, Python"})
    timing = {}
    result = TranscriptionService(cache_subtitles=enabled, timing=timing.update).transcribe_file(
        TranscriptionRequest(root / "never-opened.mp4", preset.id), engine,
        preset=preset, output_plan=OutputPlan(primary_txt=None, primary_srt=target),
    )
    assert result.success and engine.calls == 1 and target.is_file()
    return target, timing["subtitle_cached"]


def test_export_reuses_measured_words_and_preserves_source_and_user_files(tmp_path, monkeypatch):
    source, hit = run_job(tmp_path, monkeypatch)
    assert hit
    original = source.read_bytes()
    assert transcript_cache.load_transcript(source).protected_terms == ("Visual Studio Code", "Python")
    assert render_cached_srt(source, SubtitleOptions()) == source.read_text(encoding="utf8")
    target = tmp_path / "wide.srt"
    options = SubtitleOptions(max_characters_per_line=60, max_lines_per_cue=2)
    assert export_cached_srt(source, target, options) == target
    wide = target.read_bytes()
    assert wide != original and b"Visual Studio Code" in wide
    assert source.read_bytes() == original
    for other in [target, source]:
        with pytest.raises(FileExistsError):
            export_cached_srt(source, other, SubtitleOptions())
    assert target.read_bytes() == wide
    with pytest.raises(ValueError):
        export_cached_srt(source, tmp_path / "other.txt", options)
    source.write_text("Manual changes", encoding="utf8")
    with pytest.raises(transcript_cache.TranscriptCacheError):
        export_cached_srt(source, tmp_path / "edited.srt", options)
    assert not (tmp_path / "edited.srt").exists()


def test_no_cache_failure_can_invalidate_committed_outputs(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("private error message")

    monkeypatch.setattr(transcript_cache, "store_transcript", fail)
    source, hit = run_job(tmp_path, monkeypatch)
    assert not hit and source.stat().st_size


def test_export_in_fresh_process_does_not_import_qwen_or_torch(tmp_path, monkeypatch):
    source, hit = run_job(tmp_path, monkeypatch)
    assert hit
    code = """
from pathlib import Path
import sys
from whisper_subtitle.application.reflow import render_cached_srt
from whisper_subtitle.domain.subtitles import SubtitleOptions
assert render_cached_srt(Path(sys.argv[1]), SubtitleOptions())
assert all(n not in sys.modules for n in ('torch','transformers','av','silero_vad'))
"""
    subprocess.run([sys.executable, "-c", code, str(source)], check=True, timeout=20)


def test_ordinary_service_does_not_start_new_background_persistence(tmp_path, monkeypatch):
    source, hit = run_job(tmp_path, monkeypatch, enabled=False)
    assert not hit and not (tmp_path / "cache").exists()
    with pytest.raises(transcript_cache.TranscriptCacheError):
        render_cached_srt(source, SubtitleOptions())


def test_recognized_terms_survive_diagnostic_preview_limit():
    words = [f"name_{i:02d}" for i in range(26)]
    hints = ", ".join(words + ["unspoken"])
    spoken = " ".join(words)
    audit, terms = audit_and_terms(hints, spoken)
    assert audit == hotword_audit(hints, spoken)
    assert len(audit["matched_terms"]) == 20
    assert terms == tuple(words)


def test_desktop_worker_publishes_timings_but_never_adds_cache_to_task_outputs(tmp_path, monkeypatch):
    from dataclasses import asdict
    from tests.worker.test_runtime import make_media, make_runtime, output_policy, start_command, task_events

    monkeypatch.setenv("WHISPER_SUBTITLE_CACHE_DIR", str(tmp_path / "private"))
    media = make_media(tmp_path / "input", "speech.wav")
    target = tmp_path / "out"
    policy = output_policy(mode="custom", root=target, conflict="fail")
    policy.update(txt={"enabled": False}, srt={"enabled": True}, preserve_source_txt=False,
                  subtitle=asdict(SubtitleOptions()))
    events, loads = [], []
    engine = Recording()
    worker = make_runtime(events, engine, loads, ["timed"])
    try:
        worker.handle_command(start_command("start-subtitle", media, policy=policy))
        assert worker.wait_until_idle()
    finally:
        assert worker.close(timeout=4)
    source = target / "speech.srt"
    assert task_events(events, "timed")[-1].data["outputs"] == (str(source),)
    assert render_cached_srt(source, SubtitleOptions()) == source.read_text(encoding="utf8")
    assert len(loads) == engine.calls == 1
    assert transcript_cache.clear_transcript_cache() == 1
    assert source.exists() and media.exists()
