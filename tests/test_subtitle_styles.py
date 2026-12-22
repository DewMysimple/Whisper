"""Desktop IPC v1 style, cache lifecycle and offline export acceptance."""

from dataclasses import asdict
from pathlib import Path

import pytest

from tests.test_reflow import run_job
from whisper_subtitle.domain.subtitle_styles import SUBTITLE_STYLE_IDS, subtitle_style
from whisper_subtitle.domain.subtitles import SubtitleOptions
from whisper_subtitle.protocol import (
    CommandMessage, CommandMethod, ErrorCode, EventCode, ProtocolValidationError,
)
from whisper_subtitle.worker.runtime import WorkerRuntime
from whisper_subtitle.worker.runtime_types import WorkerCommandError


@pytest.mark.parametrize(("language", "width"), [("en", 42), ("zh", 18)])
def test_style_defaults_and_explicit_overrides(language, width):
    assert SUBTITLE_STYLE_IDS == ("standard", "film", "course", "short", "custom")
    assert subtitle_style("standard", language) == SubtitleOptions(max_characters_per_line=width)
    assert subtitle_style("film", language).max_lines_per_cue == 2
    assert subtitle_style("short", language).max_characters_per_line < width
    assert subtitle_style("course", language).max_characters_per_line > width
    custom = subtitle_style("custom", language, {"max_lines_per_cue": 3})
    assert custom.max_characters_per_line == width and custom.max_lines_per_cue == 3


@pytest.mark.parametrize("invalid", [
    {"max_characters_per_line": True}, {"min_cue_duration_ms": 800.0},
    {"cue_gap_ms": 1001}, {"max_characters_per_second": float("nan")},
    {"max_cue_duration_ms": 1200, "min_cue_duration_ms": 1300}, {"model": "qwen"},
])
def test_custom_options_reject_invalid_fields(invalid):
    with pytest.raises(ValueError):
        subtitle_style("custom", "zh", invalid)
    with pytest.raises(ValueError):
        subtitle_style("film", "en", invalid)


def reflow_command(source, options=None):
    return CommandMessage("reflow-id", CommandMethod.SUBTITLE_REFLOW,
                          {"source": str(source), "subtitle": asdict(options or SubtitleOptions())})


@pytest.mark.parametrize("name", [
    "relative.srt", "/absolute.txt", r"\\host\share\a.srt", "/cache/../x.srt", "/input\0.srt",
])
def test_reflow_source_must_be_local_and_absolute(name):
    with pytest.raises(ProtocolValidationError):
        reflow_command(name)


def test_no_destination_override_or_extra_fields(tmp_path):
    opts = asdict(SubtitleOptions())
    with pytest.raises(ProtocolValidationError):
        CommandMessage("x", CommandMethod.SUBTITLE_REFLOW, {
            "source": str(tmp_path / "a.srt"), "subtitle": opts, "destination": "untrusted.srt"})
    with pytest.raises(ProtocolValidationError):
        CommandMessage("x", CommandMethod.SUBTITLE_CACHE_CLEAR, {"path": str(tmp_path)})
    opts["cue_gap_ms"] = -1
    with pytest.raises(ProtocolValidationError):
        CommandMessage("x", CommandMethod.SUBTITLE_REFLOW, {"source": str(tmp_path / "a.srt"), "subtitle": opts})


def test_cache_commands_do_not_enter_model_or_task_lifecycle(tmp_path, monkeypatch):
    original, hit = run_job(tmp_path, monkeypatch)
    assert hit
    events = []

    def no_model(*args):
        pytest.fail("A reflow must not require hardware, models or media")

    runtime = WorkerRuntime(events.append, hardware_detector=no_model, runtime_configurer=no_model,
                            engine_loader=no_model, media_duration_probe=no_model)
    clear = CommandMessage("clear-id", CommandMethod.SUBTITLE_CACHE_CLEAR, {})
    paths = set()
    occupied = original.with_suffix(".reflow.srt")
    occupied.write_text("mine", encoding="utf8")
    try:
        runtime.register_start("reserved")
        with pytest.raises(WorkerCommandError) as busy:
            runtime.handle_command(clear)
        assert busy.value.code == ErrorCode.WORKER_BUSY
        runtime._preparing.clear()
        for style in SUBTITLE_STYLE_IDS:
            options = subtitle_style(style, "en")
            runtime.handle_command(reflow_command(original, options))
            event = events[-1]
            assert event.event == EventCode.COMMAND_COMPLETED and event.request_id == "reflow-id"
            assert set(event.data["result"]) == {"path"}
            output = Path(event.data["result"]["path"])
            assert output.parent == original.parent and output.is_file() and output != original
            assert output not in paths
            paths.add(output)
        runtime.handle_command(clear)
        assert events[-1].data["result"] == {"removed": 1}
        assert all(path.is_file() for path in paths) and original.is_file()
        assert occupied.read_text(encoding="utf8") == "mine"
        with pytest.raises(WorkerCommandError) as missing:
            runtime.handle_command(reflow_command(original))
        assert missing.value.code == ErrorCode.REQUEST_INVALID
        assert not runtime.model_cache.loaded
    finally:
        runtime.close()


def test_optional_subtitle_methods_do_not_break_older_strict_v1_readers():
    from whisper_subtitle.worker.runtime import worker_ready_event

    advertised = worker_ready_event().data["capabilities"]["methods"]
    assert "transcription.start" in advertised
    assert "subtitle.reflow" not in advertised
    assert "subtitle.cache_clear" not in advertised
