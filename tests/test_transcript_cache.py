"""Reflow cache ownership, privacy, integrity and resource limits."""

from dataclasses import replace
from hashlib import sha256
import json
from types import MappingProxyType

import pytest

from whisper_subtitle.domain.transcription import TranscribedSegment, TranscribedWord
from whisper_subtitle.infrastructure import transcript_cache as cache


SRT = "1\n00:00:00,100 --> 00:00:01,000\nHello world.\n"
WORDS = (TranscribedWord(0.1, 0.5, "Hello"), TranscribedWord(0.5, 1.0, " world."))
SEGMENT = TranscribedSegment(0, 1.0, "Hello world.", WORDS)
FIELDS = {
    "segments": (SEGMENT, TranscribedSegment(0.9, 1.5, "", None)),
    "model_id": "qwen3-asr-1.7b",
    "preset_id": "en_v1",
    "strategy": "english_standard",
    "format_language": "en",
    "duration": 1.5,
    "parameters": {"initial_prompt": "private prompt", "hotwords": "private hotwords"},
    "protected_terms": ("Hello",),
}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    base = tmp_path / "cache"
    monkeypatch.setenv(cache.CACHE_DIR_ENV, str(base))
    return base / "transcripts-v1"


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "private-name-字幕.SRT"
    path.write_bytes(SRT.replace("\n", "\r\n").encode())
    return path


def _entry(root):
    path, = root.glob("*.json")
    return path


def test_same_path_byte_hash_and_crlf_checked_without_storing_paths_or_prompts(source, isolated):
    assert cache.cache_enabled()
    assert cache.store_transcript(source, **FIELDS, expected_srt=SRT)
    record = cache.load_transcript(source)
    for field, value in FIELDS.items():
        if field != "parameters":
            assert getattr(record, field) == value
    assert len(record.parameters_sha256) == 64
    raw = _entry(isolated).read_text(encoding="utf8")
    assert all(secret not in raw for secret in ("private-name", "private prompt", "private hotwords"))
    assert str(source.parent) not in raw
    copy = source.with_name("other.srt")
    copy.write_bytes(source.read_bytes())
    with pytest.raises(cache.TranscriptCacheError, match="没有找到"):
        cache.load_transcript(copy)
    source.write_bytes(SRT.encode())
    with pytest.raises(cache.TranscriptCacheError, match="修改"):
        cache.load_transcript(source)
    source.write_bytes(b"edited")
    assert not cache.store_transcript(source, **FIELDS, expected_srt=SRT)
    assert source.read_bytes() == b"edited"


def test_default_user_directory_does_not_inspect_models(tmp_path, source, monkeypatch):
    from whisper_subtitle import paths

    monkeypatch.delenv(cache.CACHE_DIR_ENV)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(paths, "complete_model_directory", lambda *args: pytest.fail("scanned model"))
    assert cache.store_transcript(source, **FIELDS)
    assert _entry(tmp_path / "local" / "WhisperSubtitle" / "transcripts-v1").is_file()


def test_frozen_parameter_fingerprint_does_not_depend_on_key_order(source):
    frozen = MappingProxyType({"vad": MappingProxyType({"a": 2, "b": 1})})
    assert cache.store_transcript(source, **{**FIELDS, "parameters": frozen})
    fingerprint = cache.load_transcript(source).parameters_sha256
    assert cache.store_transcript(source, **{**FIELDS, "parameters": {"vad": {"b": 1, "a": 2}}})
    assert cache.load_transcript(source).parameters_sha256 == fingerprint


@pytest.mark.parametrize("setting", ["", "off", " False ", "0"])
def test_disabled_never_reads_writes_or_clears_existing_cache(setting, source, isolated, monkeypatch):
    assert cache.store_transcript(source, **FIELDS)
    original = _entry(isolated).read_bytes()
    monkeypatch.setenv(cache.CACHE_DIR_ENV, setting)
    assert not cache.cache_enabled()
    assert not cache.store_transcript(source, **FIELDS)
    with pytest.raises(cache.TranscriptCacheError, match="禁用"):
        cache.load_transcript(source)
    with pytest.raises(cache.TranscriptCacheError, match="禁用"):
        cache.clear_transcript_cache()
    assert _entry(isolated).read_bytes() == original


def test_missing_empty_and_unrecognized_caches_preserve_all_user_files(isolated, source):
    assert cache.clear_transcript_cache() == 0
    assert not isolated.exists()
    isolated.mkdir(parents=True)
    assert cache.clear_transcript_cache() == 0
    assert cache.store_transcript(source, **FIELDS)
    entry = _entry(isolated)
    other = isolated / "nested" / entry.name
    other.parent.mkdir()
    other.write_bytes(entry.read_bytes())
    unrelated = isolated / "prompt.json"
    unrelated.write_bytes(b"unrelated")
    unknown = isolated / ("timings-" + "0" * 64 + ".json")
    unknown.write_bytes(b'{"schema":"another-application"}')
    damaged = isolated / ("timings-" + "1" * 64 + ".json")
    damaged.write_bytes(entry.read_bytes().replace(json.loads(entry.read_bytes())["key"].encode(), b"1" * 64))
    assert cache.clear_transcript_cache() == 1
    assert cache.clear_transcript_cache() == 0
    assert not entry.exists()
    assert all(path.exists() for path in (other, unrelated, unknown, damaged, source))
    entry.write_bytes(b"user-owned")
    assert not cache.store_transcript(source, **FIELDS)
    assert entry.read_bytes() == b"user-owned"


def test_busy_cache_cannot_report_success_or_overwrite_existing_data(source, isolated):
    assert cache.store_transcript(source, **FIELDS)
    with cache._regular(isolated / ".writer.lock", lock=True):
        with pytest.raises(cache.TranscriptCacheError, match="清理"):
            cache.clear_transcript_cache()
        assert not cache.store_transcript(source, **FIELDS)
    assert cache.load_transcript(source).segments == FIELDS["segments"]
    assert cache.clear_transcript_cache() == 1


def test_clear_reports_removal_failure(source, isolated, monkeypatch):
    assert cache.store_transcript(source, **FIELDS)
    entry = _entry(isolated)
    path_type = type(entry)
    original = path_type.unlink

    def denied(path, *args, **kwargs):
        if path == entry:
            raise PermissionError("access denied")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(path_type, "unlink", denied)
    with pytest.raises(cache.TranscriptCacheError, match="清理"):
        cache.clear_transcript_cache()
    assert entry.is_file()


def test_atomic_write_failure_preserves_valid_entry(source, isolated, monkeypatch):
    assert cache.store_transcript(source, **FIELDS)
    expected = cache.load_transcript(source)
    original = _entry(isolated).read_bytes()

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(cache.os, "replace", fail)
    assert not cache.store_transcript(source, **{**FIELDS, "protected_terms": ()})
    assert _entry(isolated).read_bytes() == original
    assert cache.load_transcript(source) == expected
    assert not list(isolated.glob("*.tmp"))


def test_expired_entries_are_unusable_and_pruned_on_publication(source, isolated, monkeypatch):
    monkeypatch.setattr(cache, "time", lambda: 10.0)
    assert cache.store_transcript(source, **FIELDS)
    original = _entry(isolated)
    monkeypatch.setattr(cache, "time", lambda: 10.0 + cache.TTL_SECONDS)
    with pytest.raises(cache.TranscriptCacheError, match="过期"):
        cache.load_transcript(source)
    new = source.with_name("next.srt")
    new.write_bytes(source.read_bytes())
    assert cache.store_transcript(new, **FIELDS)
    assert not original.exists()
    assert cache.load_transcript(new).segments == FIELDS["segments"]


@pytest.mark.parametrize("limit", ["bytes", "entries"])
def test_capacity_discards_oldest_cache_first(limit, source, isolated, monkeypatch):
    files = [source.with_name(f"file-{n}.srt") for n in range(3)]
    for index, path in enumerate(files):
        monkeypatch.setattr(cache, "time", lambda: 100.0 + index)
        path.write_bytes(source.read_bytes())
        assert cache.store_transcript(path, **FIELDS)
        if index == 0:
            if limit == "bytes":
                monkeypatch.setattr(cache, "MAX_CACHE_BYTES", 2 * _entry(isolated).stat().st_size)
            else:
                monkeypatch.setattr(cache, "MAX_ENTRIES", 2)
    with pytest.raises(cache.TranscriptCacheError, match="没有找到"):
        cache.load_transcript(files[0])
    assert all(cache.load_transcript(path) for path in files[1:])
    assert sum(f.stat().st_size for f in isolated.iterdir()) <= cache.MAX_CACHE_BYTES
    assert all(f.is_file() for f in files)


@pytest.mark.parametrize("change", [
    {"segments": ()},
    {"segments": (replace(SEGMENT, words=None),)},
    {"segments": (replace(SEGMENT, words=WORDS[::-1]),)},
    {"segments": (replace(SEGMENT, text="different"),)},
    {"segments": (replace(SEGMENT, end=2),)},
    {"segments": (replace(SEGMENT, words=(replace(WORDS[0], start=float("nan")), WORDS[1])),)},
    {"duration": float("inf")},
    {"duration": True},
    {"model_id": "unknown"},
    {"preset_id": "unknown"},
    {"format_language": "zh"},
    {"strategy": "unknown"},
    {"parameters": {"unknown": float("nan")}},
])
def test_invalid_data_never_published(change, source, isolated):
    assert not cache.store_transcript(source, **{**FIELDS, **change})
    assert not list(isolated.glob("*.json"))


@pytest.mark.parametrize("issue", ["truncated", "oversize", "nonfinite", "shape", "timeline", "extra-path"])
def test_damaged_or_malformed_records_fail_even_with_recomputed_checksum(issue, source, isolated, monkeypatch):
    assert cache.store_transcript(source, **FIELDS)
    entry = _entry(isolated)
    data = json.loads(entry.read_bytes())
    if issue == "oversize":
        monkeypatch.setattr(cache, "MAX_ENTRY_BYTES", entry.stat().st_size - 1)
    elif issue == "truncated":
        entry.write_bytes(b"{")
    else:
        fields = data["transcript"]
        word = fields["segments"][0]["words"][0]
        if issue == "nonfinite":
            word["end"] = float("inf")
        elif issue == "shape":
            fields["segments"] = {}
        elif issue == "timeline":
            word["end"] = 4.0
        else:
            fields["output"] = str(source)
        data.pop("checksum")
        unsigned = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        data["checksum"] = sha256(unsigned).hexdigest()
        entry.write_bytes(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
    with pytest.raises(cache.TranscriptCacheError):
        cache.load_transcript(source)


def test_hard_links_are_never_read_replaced_or_removed(source, isolated, tmp_path):
    assert cache.store_transcript(source, **FIELDS)
    entry = _entry(isolated)
    alias = tmp_path / "user.json"
    alias.hardlink_to(entry)
    assert not cache.store_transcript(source, **FIELDS)
    with pytest.raises(cache.TranscriptCacheError):
        cache.load_transcript(source)
    assert cache.clear_transcript_cache() == 0
    assert entry.samefile(alias)
    (tmp_path / "duplicate.srt").hardlink_to(source)
    assert not cache.store_transcript(source, **FIELDS)


def test_directory_and_leaf_links_are_not_followed(source, isolated, tmp_path, monkeypatch):
    assert cache.store_transcript(source, **FIELDS)
    entry = _entry(isolated)
    alternative = tmp_path / "alternative"
    try:
        alternative.symlink_to(isolated.parent, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    with monkeypatch.context() as patch:
        patch.setenv(cache.CACHE_DIR_ENV, str(alternative))
        with pytest.raises(cache.TranscriptCacheError):
            cache.clear_transcript_cache()
        assert not cache.store_transcript(source, **FIELDS)
    target = tmp_path / "user.json"
    entry.rename(target)
    entry.symlink_to(target)
    with pytest.raises(cache.TranscriptCacheError):
        cache.load_transcript(source)
    assert not cache.store_transcript(source, **FIELDS)
    assert cache.clear_transcript_cache() == 0
    assert target.is_file() and entry.is_symlink()
    alias = tmp_path / "alias.srt"
    alias.symlink_to(source)
    assert not cache.store_transcript(alias, **FIELDS)
