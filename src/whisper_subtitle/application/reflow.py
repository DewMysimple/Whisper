"""Recompose subtitles from local word timings without opening media or loading ASR."""

from __future__ import annotations

import os
from pathlib import Path

from ..domain.postprocess import merge_chinese_segments_to_sentences, merge_english_segments_to_sentences
from ..domain.subtitles import SubtitleOptions, build_srt_document
from ..infrastructure.output_store import atomic_write_text


def render_cached_srt(source: Path, options: SubtitleOptions) -> str:
    """The original SRT identifies a validated cache entry. Timings are never interpolated from SRT."""
    from ..infrastructure.transcript_cache import load_transcript

    record = load_transcript(source)
    merge = (merge_chinese_segments_to_sentences if record.format_language == "zh"
             else merge_english_segments_to_sentences)
    content = build_srt_document(
        merge(record.segments), record.strategy, options,
        word_segments=record.segments, protected_terms=record.protected_terms,
        media_duration=record.duration,
    )
    if not content.strip():
        raise ValueError("缓存里没有可导出的字幕")
    return content


def _publish_new(temporary: Path, target: Path) -> None:
    """Commit a complete new file without overwriting a racing creator."""
    if os.name == "nt":
        # On Windows rename fails for an existing destination, including on exFAT.
        os.rename(temporary, target)
    else:
        os.link(temporary, target)
        temporary.unlink()


def export_cached_srt(source: Path, destination: Path, options: SubtitleOptions) -> Path:
    """Publish a new SRT. Never replace the input, an edited file or any existing output."""
    if source.suffix.lower() != ".srt" or destination.suffix.lower() != ".srt":
        raise ValueError("仅支持 SRT 字幕文件")
    if not destination.parent.is_dir():
        raise ValueError("导出目录不存在")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("目标字幕已存在，请选择新的文件名")
    text = render_cached_srt(source, options)
    return atomic_write_text(destination, text, publish=_publish_new)


def export_sibling_srt(source: Path, options: SubtitleOptions) -> Path:
    """Save by the source, reusing one render and avoiding naming races."""
    source = source.absolute()
    text = render_cached_srt(source, options)
    stem = source.stem[:200]
    for n in range(1, 1001):
        tail = ".reflow.srt" if n == 1 else f".reflow-{n}.srt"
        target = source.with_name(stem + tail)
        try:
            return atomic_write_text(target, text, publish=_publish_new)
        except FileExistsError:
            continue
    raise FileExistsError("同名重排文件过多，请整理输出目录")
