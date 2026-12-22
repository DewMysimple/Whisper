"""Exercise CLI publication, local reflow and automation isolation without a model."""

from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path

import pytest

from tests.test_reflow import Recording
from whisper_subtitle import cli
from whisper_subtitle.application.reflow import render_cached_srt
from whisper_subtitle.automation.batch import Batch, Session
from whisper_subtitle.automation.planning import Request
from whisper_subtitle.domain.subtitle_styles import subtitle_style
from whisper_subtitle.domain.subtitles import SubtitleOptions
from whisper_subtitle.infrastructure import transcript_cache


class LocalRecording(Recording):
    def validate(self, model):
        return None

    @contextmanager
    def acquire(self, *args, **kwargs):
        yield self, None

    def close(self):
        pass


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv(transcript_cache.CACHE_DIR_ENV, str(tmp_path / "cache"))
    media = tmp_path / "课堂 01.wav"
    media.touch()
    session = Session(tmp_path / "automation.sqlite", LocalRecording())
    monkeypatch.setattr("whisper_subtitle.automation.console.Session", lambda: session)
    return Request((media,), tmp_path / "out", ("srt",)), session


def transcribe(request, *extra):
    return cli.main(["transcribe", str(request.inputs[0]), "-o", str(request.output),
                     "--format", ",".join(request.formats), "--report", "json-v1", *extra])


@pytest.mark.parametrize("args, options, language", [
    ([], SubtitleOptions(), "en"),
    (["--subtitle-style", "film"], subtitle_style("film", "en"), "en"),
    (["--subtitle-options", '{"cue_gap_ms":20}'], subtitle_style("custom", "en", {"cue_gap_ms": 20}), "en"),
    (["--preset", "cn2", "--subtitle-style", "custom"], subtitle_style("standard", "zh"), "zh"),
])
def test_explicit_srt_caches_measured_words_and_uses_language_defaults(case, args, options, language, capsys):
    request, session = case
    assert transcribe(request, *args) == 0
    original = request.output / "课堂 01.srt"
    item, = json.loads(capsys.readouterr().out)["files"]
    assert item["outputs"] == {"srt": str(original)}
    assert transcript_cache.load_transcript(original).format_language == language
    assert original.read_text(encoding="utf8") == render_cached_srt(original, options)
    assert session.cache.calls == 1


def test_offline_reflow_auto_names_and_clear_preserves_files(case, capsys):
    request, session = case
    assert transcribe(request, "--subtitle-style", "short") == 0
    capsys.readouterr()
    source = request.output / "课堂 01.srt"
    before = source.read_bytes()
    request.inputs[0].unlink()
    for style in ("course", "standard"):
        flags = ["--style", style] if style == "course" else []
        assert cli.main(["reflow", str(source), *flags]) == 0
        target = Path(capsys.readouterr().out.strip())
        assert target.parent == source.parent and target != source
        assert target.read_text(encoding="utf8") == render_cached_srt(source, subtitle_style(style, "en"))
    assert len(list(source.parent.glob("*.srt"))) == 3
    target = request.output / "custom.srt"
    custom = {"max_characters_per_line": 24, "max_lines_per_cue": 2}
    command = ["reflow", str(source), "-o", str(target), "--style", "custom",
               "--subtitle-options", json.dumps(custom)]
    assert cli.main(command) == 0
    assert target.read_text(encoding="utf8") == render_cached_srt(source, subtitle_style("custom", "en", custom))
    target.write_bytes(b"user edits")
    assert cli.main(command) == 1
    assert cli.main(["reflow", str(source), "-o", str(source)]) == 1
    assert cli.main(["clear-subtitle-cache"]) == 0
    assert cli.main(["reflow", str(source)]) == 1
    assert source.read_bytes() == before and target.read_bytes() == b"user edits"
    assert len(list(source.parent.glob("*.srt"))) == 4
    assert session.cache.calls == 1


def test_edit_prevents_export_and_cache_miss_never_starts_recognition(case):
    request, session = case
    assert transcribe(request) == 0
    source = request.output / "课堂 01.srt"
    source.write_bytes(b"edited")
    assert cli.main(["reflow", str(source), "--style", "film"]) == 1
    assert list(request.output.iterdir()) == [source]
    assert session.cache.calls == 1


def test_preview_skip_and_opt_out_never_backfill_cache(case, tmp_path, monkeypatch):
    request, session = case
    assert transcribe(request, "--dry-run", "--subtitle-style", "film") == 0
    assert not request.output.exists() and not session.state.exists()
    with monkeypatch.context() as disabled:
        disabled.setenv(transcript_cache.CACHE_DIR_ENV, "off")
        assert transcribe(request, "--subtitle-style", "film") == 0
    assert transcribe(request, "--subtitle-style", "film", "--skip-existing") == 0
    assert session.cache.calls == 1
    assert not (tmp_path / "cache").exists()


def test_reflow_rejects_invalid_custom_layout_before_publication(case):
    request, _ = case
    assert transcribe(request) == 0
    source = request.output / "课堂 01.srt"
    with pytest.raises(SystemExit) as exc:
        cli.main(["reflow", str(source), "--subtitle-options", '{"max_lines_per_cue":10}'])
    assert exc.value.code == 2
    assert list(request.output.iterdir()) == [source]


@pytest.mark.parametrize("extra", [
    ["--subtitle-options", "[]"],
    ["--subtitle-options", "{"],
    ["--subtitle-options", '{"max_lines_per_cue":1,"max_lines_per_cue":2}'],
    ["--subtitle-options", '{"max_lines_per_cue":true}'],
    ["--subtitle-options", '{"unknown":1}'],
    ["--subtitle-options", '{"cue_gap_ms":-1}'],
    ["--subtitle-options", "{}", "--subtitle-style", "standard"],
    ["--subtitle-style", "film", "--format", "txt,md"],
])
def test_invalid_options_stop_before_journal_or_inference(case, extra):
    request, session = case
    with pytest.raises(SystemExit) as exc:
        transcribe(request, *extra)
    assert exc.value.code == 2
    assert session.cache.calls == 0 and not session.state.exists()


@pytest.mark.parametrize("channel", ["mcp", "watch"])
def test_non_console_transports_cannot_enable_cli_cache(case, channel, tmp_path):
    request, session = case
    result = session.run(Batch(request, channel=channel, cache_subtitles=True))
    assert result.status == "completed" and session.cache.calls == 1
    assert (request.output / "课堂 01.srt").is_file()
    assert not (tmp_path / "cache").exists()


def test_change_of_style_invalidates_only_srt_and_blocks_wrong_resume(case):
    request, session = case
    request = replace(request, formats=("txt", "md", "srt"), policy="skip")
    assert "subtitle_options" not in request.config()
    film = replace(request, subtitle_options=subtitle_style("film", "en"))
    assert transcribe(request, "--subtitle-style", "film", "--skip-existing") == 0
    assert session.run(Batch(film), resume=True).items[0].status == "skipped"
    for different in (request, replace(request, subtitle_options=subtitle_style("course", "en"))):
        assert session.run(Batch(different), resume=True).error
        item, = session.run(Batch(different)).items
        assert item.status == "conflict"
        assert set(item.outputs) == {"txt", "md"}
    assert session.cache.calls == 1


def test_cli_profiles_are_part_of_every_output_identity_and_resume(case):
    request, session = case
    request = replace(request, formats=("txt", "md", "srt"), policy="skip")
    precision = replace(request, recognition_profile="precision")
    config = precision.config()
    assert "recognition_profile" not in config
    assert config["parameters"]["recognition_profile"] == "precision"
    assert transcribe(request, "--recognition-profile", "precision", "--skip-existing") == 0
    assert session.run(Batch(precision), resume=True).items[0].status == "skipped"
    for other in (request, replace(request, recognition_profile="smart")):
        assert session.run(Batch(other), resume=True).error
        item, = session.run(Batch(other)).items
        assert item.status == "conflict" and not item.outputs
    assert session.cache.calls == 1


def test_cli_word_cache_preserves_legacy_identity_and_separates_recognition_profiles(case, monkeypatch):
    request, session = case
    original = session.cache.transcribe
    actual = []

    def capture(path, **params):
        actual.append(params.get("recognition_profile"))
        return original(path, **params)

    monkeypatch.setattr(session.cache, "transcribe", capture)
    hashes = []
    # The fake recognizer returns identical words each time. Replacing that SRT
    # must still publish the current parameters for its path in the reflow cache.
    for profile in (None, "standard", "smart", "precision"):
        flags = ["--recognition-profile", profile] if profile else []
        assert transcribe(request, "--on-conflict", "overwrite", *flags) == 0
        cached = transcript_cache.load_transcript(request.output / "课堂 01.srt")
        hashes.append(cached.parameters_sha256)
    assert actual == [None, None, "smart", "precision"]
    assert hashes[0] == hashes[1] and len(set(hashes)) == 3
    assert "recognition_profile" not in request.config()["parameters"]
    assert replace(request, recognition_profile="standard").config() == request.config()
