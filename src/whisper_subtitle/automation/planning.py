"""Local path policy, batch identity and per-format conflict planning."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..domain.models import DEFAULT_MODEL_ID, SUPPORTED_MODEL_IDS
from ..domain.parameters import DEFAULT_RECOGNITION_PROFILE, normalize_parameter
from ..domain.presets import derive_preset, get_preset_by_cli_alias
from ..domain.subtitles import SubtitleOptions
from ..infrastructure.media_files import SUPPORTED_MEDIA_EXTENSIONS, discover_media_files
from ..infrastructure.output_store import OutputPlan, configured_plan, suffixed_plan
from ..paths import AppPaths

POLICIES = ("fail", "skip", "auto_rename", "overwrite")
FORMATS = ("txt", "md", "srt")


def local(path: Path, root: Path | None = None) -> Path:
    """Reject aliases before following any path component, including junctions."""
    if (not path.is_absolute() or str(path).startswith(("\\\\", "//"))
            or any(p.endswith((" ", ".")) or ":" in p or "\0" in p
                   or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", p)
                   for p in path.parts[1:])
            or (root and not path.is_relative_to(root))):
        raise ValueError("需要授权根内的本机绝对路径，禁止父目录、网络路径或数据流")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4:
            raise ValueError("禁止网络驱动器")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("禁止符号链接及目录联接")
        if part == path and stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            raise ValueError("禁止硬链接")
    if root and not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("路径越界")
    return path


def fingerprint(path: Path) -> str:
    info = local(path).stat()
    return f"{info.st_size}:{info.st_mtime_ns}:{info.st_ino}"


def digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with local(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def valid_output(path: Path) -> bool:
    try:
        text = local(path).read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError):
        return False
    if not text or "\0" in text:
        return False
    if path.suffix != ".srt":
        return True
    stamp = r"(\d{2,}):([0-5]\d):([0-5]\d),(\d{3})"
    for index, block in enumerate(re.split(r"\n\s*\n", text), 1):
        lines = block.splitlines()
        if len(lines) < 3 or lines[0].strip() != str(index):
            return False
        match = re.fullmatch(stamp + " --> " + stamp, lines[1])
        if not match or tuple(map(int, match.groups()[:4])) >= tuple(map(int, match.groups()[4:])):
            return False
    return True


@dataclass(frozen=True)
class Request:
    inputs: tuple[Path, ...]
    output: Path
    formats: tuple[str, ...] = ("txt",)
    tree: bool = False
    policy: str = "fail"
    model: str = DEFAULT_MODEL_ID
    preset: str = "en"
    subtitle_options: SubtitleOptions | None = None
    recognition_profile: str = DEFAULT_RECOGNITION_PROFILE
    directory: bool = field(init=False)

    def __post_init__(self):
        if (not self.inputs or not self.formats or set(self.formats) - set(FORMATS)
                or len(set(self.formats)) != len(self.formats) or self.policy not in POLICIES
                or self.model not in SUPPORTED_MODEL_IDS):
            raise ValueError("输入、格式、冲突策略或模型无效")
        get_preset_by_cli_alias(self.preset)
        normalize_parameter("recognition_profile", self.recognition_profile)
        if self.subtitle_options is not None:
            if "srt" not in self.formats:
                raise ValueError("--subtitle-style 和 --subtitle-options 需要 --format 包含 srt")
            if not isinstance(self.subtitle_options, SubtitleOptions):
                raise ValueError("字幕参数无效")
        object.__setattr__(self, "inputs", tuple(dict.fromkeys(self.inputs)))
        if local(self.output).is_file():
            raise ValueError("输出必须为目录")
        for source in self.inputs:
            if not local(source).exists() or source == self.output:
                raise ValueError("输入不存在或与输出目录相同")
        if len(self.inputs) > 1 and not all(p.is_file() for p in self.inputs):
            raise ValueError("列表仅接受文件")
        object.__setattr__(self, "directory", self.inputs[0].is_dir())

    @property
    def profile(self):
        return derive_preset(
            get_preset_by_cli_alias(self.preset).id,
            {"recognition_profile": self.recognition_profile},
            model_id=self.model,
        )

    def config(self):
        location = AppPaths.discover().model_location
        state = asdict(self)
        # Store it only inside effective parameters, shared by resume and artifact reuse.
        state.pop("recognition_profile")
        if self.subtitle_options is None:
            # Preserve exact journal identities for commands without a style.
            state.pop("subtitle_options")
        return json.loads(json.dumps({
            **state, "parameters": self.profile.transcription_options(),
            "model_path": location.find_model(self.model) or location.hf_home,
        }, default=str))

    @property
    def root(self):
        if len(self.inputs) > 1:
            return Path(os.path.commonpath(self.inputs))
        path = self.inputs[0]
        return path if self.directory else path.parent

    def files(self, cancelled=lambda: False):
        root = self.root
        if not self.directory:
            for path in dict.fromkeys(self.inputs):
                if not local(path, root).is_file():
                    raise ValueError("提交的文件已移动或被替换")
                yield discover_media_files(local(path, root))[0]
            return

        def raise_error(exc):
            raise exc

        for parent, dirs, names in os.walk(local(root), onerror=raise_error):
            if cancelled():
                return
            folder = local(Path(parent), root)
            dirs[:] = sorted(name for name in dirs if folder / name != self.output)
            for name in dirs:
                local(folder / name, root)
            for name in sorted(names):
                path = folder / name
                if (path.suffix.lower() in SUPPORTED_MEDIA_EXTENSIONS
                        and not name.startswith((".", "~"))
                        and not path.stem.lower().endswith((".tmp", ".part", ".crdownload", ".download"))):
                    yield discover_media_files(local(path, root))[0]

    def plan(self, source: Path, relative: Path):
        parent = self.output / relative.parent if self.tree else self.output
        return configured_plan(source, {
            "mode": "custom", "root_directory": str(local(parent, self.output)),
            "preserve_source_txt": False,
            **{key: {"enabled": fmt in self.formats}
               for key, fmt in zip(("txt", "markdown", "srt"), FORMATS)},
        })


@dataclass
class Item:
    source: str
    relative: str
    stamp: str
    targets: dict[str, str] = field(default_factory=dict)
    outputs: dict[str, str] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)
    replace: dict[str, str] = field(default_factory=dict)
    status: str = "pending"
    reason: str = ""
    attempts: int = 0
    duration: float | None = None
    inference_seconds: float = 0
    conflicts: list[str] = field(default_factory=list)

    def public(self):
        return {k: v.copy() if isinstance(v, dict) else v for k, v in vars(self).items()
                if k not in {"hashes", "replace", "stamp"}}

    def remaining(self):
        return output_plan({fmt: p for fmt, p in self.targets.items() if fmt not in self.outputs})


def output_plan(targets):
    return OutputPlan(**{f"primary_{fmt}": Path(targets[fmt]) if fmt in targets else None
                         for fmt in FORMATS})


def key(path):
    return str(path).casefold()


def choose(request, item, reserved, known, previous=None):
    """Keep verified commits, then apply policy to the uncommitted remainder."""
    base = request.plan(Path(item.source), Path(item.relative))
    index = 1
    if previous:
        item.attempts = previous.attempts
        if previous.targets and previous.stamp == item.stamp:
            if set(previous.targets) != set(request.formats):
                raise ValueError("原清单格式不匹配")
            saved = output_plan(previous.targets)
            for fmt, name in previous.targets.items():
                target = Path(name)
                local(target, request.output)
                stem = re.escape(base.result_path.stem)
                if (target.parent != base.result_path.parent or target.suffix != "." + fmt
                        or not re.fullmatch(stem + r"(?: \(\d+\))*", target.stem)):
                    raise ValueError("原清单目标不匹配")
            base = saved
        else:
            previous = None
    while True:
        paths = suffixed_plan(base, index).content_paths
        item.targets = {p.suffix[1:]: str(local(p, request.output)) for p in paths}
        occupied = [p for p in paths if key(p) in reserved]
        existing = [p for p in paths if p.exists()]
        item.conflicts.extend(str(p) for p in paths if p in occupied or p in existing)
        if request.policy != "auto_rename" or not (occupied or existing):
            break
        if previous and not occupied and all(
            p.is_file() and previous.hashes.get(p.suffix[1:]) == digest(p) for p in existing
        ):
            break
        previous = None
        index += 1
    reserved.update(key(p) for p in paths)
    if occupied:
        item.status, item.reason = "conflict", "批内同名或活动任务已预留"
        return
    for path in existing:
        fmt = path.suffix[1:]
        record = known.get(key(path))
        if not path.is_file():
            item.status, item.reason = "conflict", "目标不是文件"
            continue
        try:
            checksum = digest(path)
        except OSError:
            item.status, item.reason = "conflict", "无法核验已有目标"
            continue
        matching = record == (item.source, item.stamp, checksum)
        verified = (previous and previous.stamp == item.stamp
                    and previous.hashes.get(fmt) == checksum and matching)
        external = (record is None and request.policy == "skip"
                    and (not previous or previous.hashes.get(fmt, checksum) == checksum)
                    and valid_output(path))
        if verified or external or (request.policy == "skip" and matching):
            item.outputs[fmt], item.hashes[fmt] = str(path), checksum
        elif request.policy == "overwrite" and (not record or record[0] == item.source):
            item.replace[fmt] = checksum
        else:
            item.status, item.reason = "conflict", "目标已存在、内容失效或归属不符"
    if len(item.outputs) == len(paths):
        item.status = "skipped"
        item.reason = "清单核验通过" if previous else "已有有效输出"
    elif item.outputs and item.status == "pending":
        item.reason = "保留已验证格式，仅补缺项"
