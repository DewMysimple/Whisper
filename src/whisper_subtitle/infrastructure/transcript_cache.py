"""Private, bounded word timings for reflowing a previously written SRT."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
from time import time

from ..domain.models import SUPPORTED_MODEL_IDS
from ..domain.presets import PRESETS_BY_ID
from ..domain.transcription import TranscribedSegment, TranscribedWord
from ..paths import _user_model_home
from .output_store import atomic_write_text


CACHE_DIR_ENV = "WHISPER_SUBTITLE_CACHE_DIR"
TTL_SECONDS = 7 * 86400
MAX_ENTRY_BYTES = 16 * 1024 * 1024
MAX_CACHE_BYTES = 128 * 1024 * 1024
MAX_ENTRIES = 256
_SCHEMA = "whisper-transcript-v1"
_ENTRY = re.compile(r"timings-([0-9a-f]{64})\.json")
_INVALID = "字幕缓存损坏或格式不受支持，请重新转录。"


class TranscriptCacheError(ValueError):
    """A cache miss must not trigger an implicit transcription."""


@dataclass(frozen=True, slots=True)
class CachedTranscript:
    segments: tuple[TranscribedSegment, ...]
    model_id: str
    preset_id: str
    strategy: str
    format_language: str
    duration: float
    protected_terms: tuple[str, ...]
    parameters_sha256: str


def _require(condition, message=_INVALID):
    if not condition:
        raise TranscriptCacheError(message)


def cache_enabled() -> bool:
    """A missing override uses the per-user default. An empty one opts out."""
    setting = os.environ.get(CACHE_DIR_ENV)
    return setting is None or setting.strip().casefold() not in {"", "0", "off", "false"}


def _directory(path: Path, *, create=False) -> Path:
    """Check every component before descending or creating a child."""
    _require(path.is_absolute() and not str(path).startswith(("//", "\\\\"))
             and all(not part.endswith((" ", ".")) and ":" not in part for part in path.parts[1:]),
             "字幕缓存需要本地绝对路径。")
    if os.name == "nt":
        import ctypes
        _require(ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 4, "字幕缓存不支持网络驱动器。")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            if not create:
                raise
            part.mkdir(mode=0o700, exist_ok=True)
            info = part.lstat()
        _require(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                 "字幕路径或缓存目录含链接，已拒绝访问。")
    return path


def _root(*, create=False) -> Path:
    _require(cache_enabled(), "字幕缓存已禁用。")
    setting = os.environ.get(CACHE_DIR_ENV)
    if setting is None:
        # Use the same per-user root as AppPaths without inspecting model bundles.
        base = _user_model_home(os.environ).parents[1]
    else:
        base = Path(setting)
    return _directory(base / "transcripts-v1", create=create)


@contextmanager
def _regular(path: Path, *, lock=False):
    """Check the opened file identity too, including on Windows without O_NOFOLLOW."""
    try:
        before = path.lstat()
    except FileNotFoundError:
        if not lock:
            raise
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL
        before = None
    else:
        _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                 and not getattr(before, "st_file_attributes", 0) & 0x400,
                 "拒绝读取链接或非常规文件。")
        flags = os.O_RDWR if lock else os.O_RDONLY
    flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "r+b" if lock else "rb") as stream:
        info = os.fstat(fd)
        _require(before is None or os.path.samestat(before, info))
        if lock:
            # A non-blocking OS lock serializes eviction and publication across
            # Worker and CLI processes. Closing the handle releases it on crash.
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield stream, info


def _read(path: Path) -> bytes:
    with _regular(path) as (stream, info):
        _require(0 < info.st_size <= MAX_ENTRY_BYTES, "字幕或缓存为空或超过大小限制。")
        data = stream.read(info.st_size + 1)
        _require(len(data) == info.st_size and info.st_mtime_ns == os.fstat(stream.fileno()).st_mtime_ns)
        return data


def _source(srt: Path, expected_srt: str | None = None) -> tuple[str, str]:
    path = Path(srt).absolute()
    _require(path.suffix.lower() == ".srt" and ":" not in path.name, "请选择已有的 SRT 文件。")
    _directory(path.parent)
    data = _read(path)
    if expected_srt is not None:
        _require(isinstance(expected_srt, str)
                 and data.decode("utf-8").replace("\r\n", "\n") == expected_srt.replace("\r\n", "\n"),
                 "字幕已被修改。")
    key = sha256(os.fsencode(os.path.normcase(str(path)))).hexdigest()
    return key, sha256(data).hexdigest()


def _json(value, *, sort=False) -> str:
    def mapping(value):
        if isinstance(value, Mapping):
            return dict(value)
        raise TypeError("expected a JSON value")

    return json.dumps(value, ensure_ascii=False, sort_keys=sort, allow_nan=False,
                      separators=(",", ":"), default=mapping)


def _seconds(value) -> float:
    _require(type(value) in (int, float) and math.isfinite(value) and value >= 0)
    return value


def _text(value, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit and "\0" not in value


def _validate(record: CachedTranscript) -> None:
    preset = PRESETS_BY_ID.get(record.preset_id)
    _require(record.model_id in SUPPORTED_MODEL_IDS and preset is not None
             and record.strategy == preset.postprocess_strategy
             and record.format_language == preset.format_language)
    _require(re.fullmatch("[0-9a-f]{64}", record.parameters_sha256))
    _require(_seconds(record.duration) > 0)
    _require(len(record.protected_terms) <= 1024
             and all(_text(term, 1024) and term.strip() for term in record.protected_terms))
    _require(0 < len(record.segments) <= 20000)
    previous = count = text_size = 0
    for segment in record.segments:
        _require(isinstance(segment, TranscribedSegment) and _text(segment.text, 65536))
        # Overlap between successive Qwen windows is intentional.
        _require(previous <= _seconds(segment.start) <= _seconds(segment.end) <= record.duration + 1e-6)
        previous = start = segment.start
        text_size += len(segment.text)
        _require(segment.words is None or isinstance(segment.words, (tuple, list)))
        words = segment.words or ()
        _require(bool(words) == bool(segment.text.strip()))
        count += len(words)
        _require(count <= 200000)
        for word in words:
            _require(isinstance(word, TranscribedWord) and _text(word.word, 4096) and word.word.strip())
            _require(start <= _seconds(word.start) <= _seconds(word.end) <= segment.end + 1e-6)
            text_size += len(word.word)
            _require(text_size <= MAX_ENTRY_BYTES)
            start = word.start
        _require("".join(word.word for word in words).strip() == segment.text.strip())
    _require(count > 0)


def _envelope(path: Path) -> dict:
    data = json.loads(_read(path).decode("utf-8"))
    _require(isinstance(data, dict) and set(data) == {
        "schema", "key", "created_at", "srt_sha256", "transcript", "checksum",
    })
    checksum = data.pop("checksum")
    _require(data["schema"] == _SCHEMA and path.name == f"timings-{data['key']}.json"
             and checksum == sha256(_json(data).encode()).hexdigest())
    return data


def _entries(root: Path):
    """Scan headers only. Verify the entire entry again before removal."""
    for path in root.iterdir():
        match = _ENTRY.fullmatch(path.name)
        if not match:
            continue
        prefix = _json({"schema": _SCHEMA, "key": match[1]})[:-1].encode() + b',"created_at":'
        try:
            with _regular(path) as (stream, info):
                header = stream.read(len(prefix) + 32)
            if header.startswith(prefix) and info.st_size <= MAX_ENTRY_BYTES:
                created = _seconds(float(header[len(prefix):].split(b",", 1)[0]))
                yield created, path, info.st_size
        except (FileNotFoundError, ValueError):
            continue


def _remove_entry(path: Path) -> bool:
    try:
        _envelope(path)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return False  # Unknown or corrupted data does not establish ownership.
    path.unlink()
    return True


def _publish(path: Path, data: str) -> None:
    size = len(data.encode())
    _require(size <= min(MAX_ENTRY_BYTES, MAX_CACHE_BYTES))
    root = path.parent
    with _regular(root / ".writer.lock", lock=True):
        try:
            _envelope(path)
        except FileNotFoundError:
            pass
        others = sorted(entry for entry in _entries(root) if entry[1] != path)
        total = size + sum(entry[2] for entry in others)
        count = len(others) + 1
        for created, file, length in others:
            if time() - created < TTL_SECONDS and total <= MAX_CACHE_BYTES and count <= MAX_ENTRIES:
                break
            if _remove_entry(file):
                total -= length
                count -= 1
        _require(total <= MAX_CACHE_BYTES and count <= MAX_ENTRIES)
        atomic_write_text(path, data)


def store_transcript(
    srt: Path, *, segments: Sequence[TranscribedSegment], model_id: str, preset_id: str,
    strategy: str, format_language: str, duration: float, protected_terms: tuple[str, ...],
    parameters: Mapping, expected_srt: str | None = None,
) -> bool:
    """Best effort only. A cache write must never invalidate a published SRT."""
    try:
        root = _root(create=True)
        key, digest = _source(srt, expected_srt)
        _require(isinstance(parameters, Mapping) and isinstance(protected_terms, (list, tuple)))
        fingerprint = sha256(_json(parameters, sort=True).encode()).hexdigest()
        record = CachedTranscript(tuple(segments), model_id, preset_id, strategy,
                                  format_language, duration, tuple(protected_terms), fingerprint)
        _validate(record)
        data = {"schema": _SCHEMA, "key": key, "created_at": time(),
                "srt_sha256": digest, "transcript": asdict(record)}
        data["checksum"] = sha256(_json(data).encode()).hexdigest()
        _publish(root / f"timings-{key}.json", _json(data))
        return True
    except (OSError, TypeError, ValueError, OverflowError, RecursionError):
        return False


def load_transcript(srt: Path) -> CachedTranscript:
    """Load timings only for the same SRT path and exact on-disk bytes."""
    try:
        root = _root()
        key, digest = _source(srt)
        data = _envelope(root / f"timings-{key}.json")
        _require(data["srt_sha256"] == digest, "SRT 已被修改，无法复用原有时间戳。")
        _require(0 <= time() - _seconds(data["created_at"]) < TTL_SECONDS, "字幕缓存已过期，请重新转录。")
        fields = data["transcript"]
        _require(isinstance(fields, dict) and isinstance(fields["protected_terms"], list)
                 and isinstance(fields["segments"], list))
        segments = []
        for segment in fields["segments"]:
            _require(isinstance(segment, dict) and set(segment) == {"start", "end", "text", "words"})
            if segment["words"] is not None:
                _require(isinstance(segment["words"], list))
                segment["words"] = tuple(TranscribedWord(**word) for word in segment["words"])
            segments.append(TranscribedSegment(**segment))
        fields["segments"] = tuple(segments)
        fields["protected_terms"] = tuple(fields["protected_terms"])
        record = CachedTranscript(**fields)
        _validate(record)
        return record
    except TranscriptCacheError:
        raise
    except FileNotFoundError as exc:
        raise TranscriptCacheError("没有找到与该 SRT 对应的字幕缓存，请先转录。") from exc
    except (OSError, TypeError, ValueError, KeyError, OverflowError, RecursionError) as exc:
        raise TranscriptCacheError(_INVALID) from exc


def clear_transcript_cache() -> int:
    """Remove owned timing files only, without recursion or reading any SRT."""
    count = 0
    try:
        try:
            root = _root()
        except FileNotFoundError:
            return 0
        with _regular(root / ".writer.lock", lock=True):
            for _, path, _ in _entries(root):
                count += int(_remove_entry(path))
    except TranscriptCacheError:
        raise
    except (OSError, ValueError) as exc:
        raise TranscriptCacheError("无法清理字幕缓存。请确认权限，或在其他任务结束后重试。") from exc
    return count
