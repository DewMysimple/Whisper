"""Shared display profiles. No style changes language detection or decoding."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, replace
from types import MappingProxyType

from .subtitles import SubtitleOptions


# Keep the former Chinese and English defaults as the standard profile.
SUBTITLE_STYLES = MappingProxyType({
    "standard": ("标准", SubtitleOptions(), 42),
    "film": ("影视", SubtitleOptions(20, 2, 1000, 6000, 17, 80), 40),
    "course": ("课程", SubtitleOptions(24, 2, 1200, 8000, 18, 100), 48),
    "short": ("短视频", SubtitleOptions(12, 1, 600, 3000, 22, 50), 24),
})
SUBTITLE_STYLE_IDS = (*SUBTITLE_STYLES, "custom")


def subtitle_style(
    style: str, language: str, custom: Mapping[str, object] | None = None,
) -> SubtitleOptions:
    """Resolve the same six display fields for a new task or an offline export."""
    if style not in SUBTITLE_STYLE_IDS or language not in ("zh", "en"):
        raise ValueError("不支持的字幕风格或排版语言")
    _, default, english_width = SUBTITLE_STYLES["standard" if style == "custom" else style]
    options = default if language == "zh" else replace(default, max_characters_per_line=english_width)
    if custom is None:
        return options
    if style != "custom" or not isinstance(custom, Mapping):
        raise ValueError("仅自定义风格接受字幕参数")
    fields = asdict(options)
    for name, value in custom.items():
        if name not in fields:
            raise ValueError(f"未知字幕参数 {name}")
        if type(value) is not int and not (name == "max_characters_per_second" and type(value) is float):
            raise ValueError(f"字幕参数类型错误 {name}")
    return replace(options, **custom)
