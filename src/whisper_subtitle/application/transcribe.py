"""The single application use case for every transcription preset."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
from math import isfinite
from pathlib import Path
import time
from typing import Any

from ..bootstrap import configure_runtime
from ..domain.contracts import (
    BatchResult,
    Preset,
    ProgressEvent,
    TranscriptionRequest,
    TranscriptionResult,
)
from ..domain.models import DEFAULT_MODEL_ID
from ..domain.quality import audit_and_terms, build_recognition_quality_diagnostics
from ..domain.postprocess import (
    merge_chinese_segments_to_sentences,
    merge_english_segments_to_sentences,
)
from ..domain.presets import derive_preset, resolve_preset
from ..domain.transcription import TranscriptionEngine, CancellableTranscriptionEngine, TranscriptionCancelled
from ..domain.subtitles import build_srt_document
from ..domain.transcript_layout import build_transcript_document
from ..domain.execution import HardwareInfo
from ..infrastructure.audio_prefetch import current_prefetch, prefetch_audio
from ..infrastructure.engines import hardware_detector as backend_hardware_detector, load_engine
from ..infrastructure.media_files import MediaDiscoveryError, discover_media_files
from ..infrastructure.output_store import (
    OutputPlan,
    build_output_plan,
    prepare_forced_output_directory,
    prepare_output_plan,
    write_desktop_outputs,
    write_primary_outputs,
)
from ..paths import ModelLocation


ProgressReporter = Callable[[ProgressEvent], None]
RuntimeConfigurer = Callable[[], ModelLocation]
HardwareProbe = Callable[[], HardwareInfo]
EngineLoader = Callable[[HardwareInfo, ModelLocation], TranscriptionEngine]
CancellationProbe = Callable[[], bool]


def _ignore_progress(_event: ProgressEvent) -> None:
    pass


def _not_cancelled() -> bool:
    return False


class TranscriptionService:
    """Coordinate one complete batch without depending on a user interface."""

    def __init__(
        self,
        *,
        progress: ProgressReporter | None = None,
        runtime_configurer: RuntimeConfigurer | None = None,
        hardware_detector: HardwareProbe | None = None,
        engine_loader: EngineLoader | None = None,
        cancelled: CancellationProbe | None = None,
        timing: Callable[[dict[str, Any]], None] | None = None,
        output_writer: Callable[[Path, str], Path] | None = None,
        cache_subtitles: bool = False,
    ) -> None:
        self._cache_subtitles = cache_subtitles
        self._output_writer = output_writer
        self._progress = progress or _ignore_progress
        self._configure_runtime = runtime_configurer or configure_runtime
        self._detect_hardware = hardware_detector
        self._load_engine = engine_loader
        self._cancelled = cancelled or _not_cancelled
        self._timing = timing

    def _check_cancelled(self) -> None:
        if self._cancelled():
            raise TranscriptionCancelled("transcription task was cancelled")

    def _emit(
        self,
        stage: str,
        message: str,
        *,
        current: int | None = None,
        total: int | None = None,
        preset_id: str | None = None,
        input_path: Path | None = None,
        media_progress_percent: float | None = None,
        media_elapsed_seconds: float | None = None,
        media_status: str | None = None,
        output_paths: tuple[Path, ...] = (),
        quality_diagnostics: Mapping[str, Any] | None = None,
    ) -> None:
        self._progress(
            ProgressEvent(
                stage=stage,
                message=message,
                current=current,
                total=total,
                preset_id=preset_id,
                input_path=input_path,
                media_progress_percent=media_progress_percent,
                media_elapsed_seconds=media_elapsed_seconds,
                media_status=media_status,
                output_paths=output_paths,
                quality_diagnostics=quality_diagnostics,
            )
        )

    def _create_default_engine(self, preset_id: str, model_id: str = DEFAULT_MODEL_ID) -> TranscriptionEngine:
        location = self._configure_runtime()
        hardware = (self._detect_hardware() if self._detect_hardware
                    else backend_hardware_detector(model_id).resolve({}))
        self._emit(
            "hardware_detected",
            f"推理设备: {hardware.gpu_name or hardware.device} ({hardware.compute_type})",
            preset_id=preset_id,
        )
        self._emit("model_loading", f"正在加载本地模型 {model_id}", preset_id=preset_id)
        engine = (self._load_engine(hardware, location) if self._load_engine
                  else load_engine(hardware, location, model_id))
        self._emit("model_loaded", "✅ 模型加载完成\n", preset_id=preset_id)
        return engine

    def transcribe_file(
        self,
        request: TranscriptionRequest,
        engine: TranscriptionEngine,
        *,
        current: int = 1,
        total: int = 1,
        preset: Preset | None = None,
        output_plan: OutputPlan | None = None,
        subtitle_options: dict[str, object] | None = None,
        model_id: str = DEFAULT_MODEL_ID,
    ) -> TranscriptionResult:
        """Transcribe one discovered file, propagating operational failures."""
        file_started_at = time.monotonic()
        preset = preset or resolve_preset(request.preset_id)
        media_path = request.input_path
        self._check_cancelled()
        self._emit(
            "file_started",
            "\n".join(("\n" + "=" * 60, f"🎬 正在处理: {media_path.name}", "=" * 60)),
            current=current,
            total=total,
            preset_id=preset.id,
            input_path=media_path,
            media_progress_percent=0,
            media_elapsed_seconds=0,
            media_status="running",
        )

        output_plan = output_plan or build_output_plan(
            media_path, request.output_dir, desktop=request.desktop
        )
        prepare_output_plan(output_plan)
        self._check_cancelled()
        params = preset.transcription_options()
        if output_plan.primary_srt is not None:
            # SRT timing needs the model's real word boundaries. Canonical
            # TXT/Markdown presets keep their established parameter values.
            params["word_timestamps"] = True
        media_started_at = time.monotonic()
        first_segment_seconds = None
        if isinstance(engine, CancellableTranscriptionEngine):
            segments, info = engine.transcribe_cancellable(str(media_path), cancelled=self._cancelled, **params)
        else:
            segments, info = engine.transcribe(str(media_path), **params)
        engine_return_seconds = time.monotonic() - media_started_at
        probability = getattr(info, "language_probability", None)
        if probability is None:
            language_message = f"🌐 识别语言: {info.language or '未识别到语音'}"
        elif params.get("language") is None:
            language_message = (
                f"🌐 检测到主要语言: {info.language} "
                f"(概率: {info.language_probability:.2f})；原声转录已开启"
            )
        else:
            language_message = (
                f"🌐 检测到语言: {info.language} "
                f"(概率: {info.language_probability:.2f})"
            )
        self._emit(
            "language_detected",
            language_message,
            current=current,
            total=total,
            preset_id=preset.id,
            input_path=media_path,
        )

        segment_list = []
        media_duration = getattr(info, "duration", None)
        last_progress_emit = 0.0
        last_progress_percent = -1.0
        segment_iterator = iter(segments)
        while True:
            self._check_cancelled()
            try:
                segment = next(segment_iterator)
            except StopIteration:
                break
            self._check_cancelled()
            segment_list.append(segment)
            if first_segment_seconds is None and str(getattr(segment, "text", "") or "").strip():
                first_segment_seconds = time.monotonic() - media_started_at
            segment_end = getattr(segment, "end", None)
            if (
                isinstance(media_duration, (int, float))
                and media_duration > 0
                and isinstance(segment_end, (int, float))
            ):
                percent = max(0.0, min(100.0, segment_end / media_duration * 100))
                now = time.monotonic()
                if (
                    percent >= 100
                    or (
                        percent > last_progress_percent
                        and now - last_progress_emit >= 0.5
                    )
                ):
                    self._emit(
                        "segment_progress",
                        f"🎧 当前媒体转录 {percent:.1f}%",
                        current=current,
                        total=total,
                        preset_id=preset.id,
                        input_path=media_path,
                        media_progress_percent=percent,
                        media_elapsed_seconds=now - media_started_at,
                        media_status="running",
                    )
                    last_progress_emit = now
                    last_progress_percent = percent
        postprocess_started_at = time.monotonic()
        quality_diagnostics = dict(
            build_recognition_quality_diagnostics(
                segment_list, info
            )
        )
        term_audit, protected_terms = audit_and_terms(
            params.get("hotwords"),
            " ".join(str(getattr(segment, "text", "")) for segment in segment_list),
        )
        if term_audit is not None:
            quality_diagnostics["hotword_audit"] = term_audit
        self._emit(
            "segments_collected",
            f"🧩 原始片段数: {len(segment_list)}；当前模型未提供这些解码质量指标",
            current=current,
            total=total,
            preset_id=preset.id,
            input_path=media_path,
            quality_diagnostics=quality_diagnostics,
        )
        has_text_output = any(
            path is not None
            for path in (
                output_plan.primary_txt,
                output_plan.backup_txt,
                output_plan.primary_md,
                output_plan.backup_md,
                output_plan.desktop_txt,
                output_plan.desktop_md,
            )
        )
        sentences = (
            self._merge_segments(preset, segment_list)
            if not has_text_output or output_plan.primary_srt is not None else []
        )
        if has_text_output:
            transcript = build_transcript_document(
                segment_list,
                preset.format_language,
                preset.postprocess_strategy,
            )
            lines = [unit.text for unit in transcript.units]
            source_line_count = transcript.source_unit_count
            txt_content = transcript.txt_content
            markdown_content = transcript.markdown_content
            merge_message = f"📝 智能分句数: {len(lines)}"
        else:
            # The SRT formatter owns cue-level cleanup and timestamp evidence.
            lines = [str(sentence["text"]) for sentence in sentences]
            source_line_count = len(sentences)
            txt_content = ""
            markdown_content = ""
            merge_message = f"📝 合并后句子数: {len(sentences)}"
        self._emit(
            "sentences_merged",
            merge_message,
            current=current,
            total=total,
            preset_id=preset.id,
            input_path=media_path,
        )
        show_line_count = has_text_output and preset.postprocess_strategy.endswith("anti_hallucination")
        removed_count = source_line_count - len(lines)
        if show_line_count and removed_count > 0:
            self._emit(
                "repetitions_removed",
                f"🧹 清理重复句: 删除 {removed_count} 句幻觉重复",
                current=current,
                total=total,
                preset_id=preset.id,
                input_path=media_path,
            )

        self._check_cancelled()
        srt_content = None
        # Only recognized terms can affect line breaks. Keep unrelated prompts
        # out of the local cache, including the original context paragraph.
        if output_plan.primary_srt is not None:
            srt_content = build_srt_document(
                sentences,
                preset.postprocess_strategy,
                subtitle_options,
                word_segments=segment_list,
                protected_terms=protected_terms,
                media_duration=media_duration,
            )
        output_started_at = time.monotonic()
        write_primary_outputs(
            output_plan,
            txt_content,
            markdown_content=markdown_content,
            srt_content=srt_content,
            writer=self._output_writer,
        )
        output_seconds = time.monotonic() - output_started_at
        cached = False
        if self._cache_subtitles and output_plan.primary_srt is not None and srt_content:
            try:
                from ..infrastructure.transcript_cache import store_transcript

                cached = store_transcript(
                    output_plan.primary_srt, expected_srt=srt_content, segments=segment_list,
                    model_id=model_id, preset_id=preset.id, strategy=preset.postprocess_strategy,
                    format_language=preset.format_language, duration=media_duration,
                    parameters=params, protected_terms=protected_terms,
                )
            except Exception as exc:
                # Publishing already succeeded. Cache I/O must not turn this
                # task into a failure or log any user paths or transcript text.
                logging.getLogger(__name__).warning("Subtitle cache unavailable (%s)", type(exc).__name__)
        suffix = f" ({len(lines)} 句)" if show_line_count else ""
        output_message = "✅ 完成输出: " + " + ".join(
            str(path) for path in output_plan.content_paths
        ) + suffix
        self._emit(
            "output_written",
            output_message,
            current=current,
            total=total,
            preset_id=preset.id,
            input_path=media_path,
            media_progress_percent=100,
            media_elapsed_seconds=time.monotonic() - media_started_at,
            media_status="completed",
            output_paths=output_plan.content_paths,
        )

        if request.desktop:
            desktop_started_at = time.monotonic()
            write_desktop_outputs(
                output_plan,
                txt_content,
                markdown_content=markdown_content,
            )
            output_seconds += time.monotonic() - desktop_started_at
            self._emit(
                "desktop_output_written",
                f"📁 桌面保存: {output_plan.desktop_txt} + {output_plan.desktop_md}",
                current=current,
                total=total,
                preset_id=preset.id,
                input_path=media_path,
            )
        if self._timing is not None:
            duration = media_duration if (
                isinstance(media_duration, (int, float)) and isfinite(media_duration) and media_duration > 0
            ) else None
            inference_seconds = postprocess_started_at - media_started_at
            inference_timings = getattr(info, "inference_timings", None)
            prefetch = current_prefetch.get()
            self._timing({
                **(prefetch.timing if prefetch else {}),
                "file_index": current,
                "file_count": total,
                "model_id": model_id,
                "media_seconds": duration,
                "segment_count": len(segment_list),
                "subtitle_cached": cached,
                "vad_filter": bool(params.get("vad_filter")),
                "word_timestamps": bool(params.get("word_timestamps")),
                "output_prepare_seconds": media_started_at - file_started_at,
                "first_nonempty_segment_seconds": first_segment_seconds,
                "engine_return_seconds": engine_return_seconds,
                "inference_seconds": inference_seconds,
                "postprocess_seconds": output_started_at - postprocess_started_at,
                "output_write_seconds": output_seconds,
                "file_end_to_end_seconds": time.monotonic() - file_started_at,
                "inference_rtf": inference_seconds / duration if duration else None,
                "engine": inference_timings.report() if inference_timings is not None else None,
            })
        return TranscriptionResult(request, True, output_plan.result_path)

    @staticmethod
    def _merge_segments(preset: Preset, segments):
        if preset.format_language == "zh":
            return merge_chinese_segments_to_sentences(segments)
        return merge_english_segments_to_sentences(segments)

    def run(
        self,
        request: TranscriptionRequest,
        *,
        engine: TranscriptionEngine | None = None,
        model_id: str = DEFAULT_MODEL_ID,
    ) -> BatchResult:
        """Run discovery, model setup and every file in a resilient batch."""
        preset = derive_preset(resolve_preset(request.preset_id).id, {}, model_id=model_id)
        try:
            media_files = discover_media_files(request.input_path)
        except MediaDiscoveryError as exc:
            message = str(exc)
            self._emit(
                "input_invalid",
                message,
                preset_id=preset.id,
                input_path=request.input_path,
            )
            return BatchResult.from_results(
                [TranscriptionResult(request, False, error=message)]
            )

        forced_output_dir = None
        if request.output_dir is not None:
            forced_output_dir = prepare_forced_output_directory(request.output_dir)
        normalized_request = TranscriptionRequest(
            request.input_path,
            preset.id,
            forced_output_dir,
            request.desktop,
            request.recognition_strategy,
        )
        active_engine = (
            engine if engine is not None else self._create_default_engine(preset.id, model_id)
        )
        listing = "\n".join(f"   • {path}" for path in media_files)
        self._emit(
            "media_discovered",
            f"📁 找到 {len(media_files)} 个媒体文件:\n{listing}\n",
            current=0,
            total=len(media_files),
            preset_id=preset.id,
            input_path=request.input_path,
        )

        results = []
        total = len(media_files)
        with prefetch_audio(
            media_files,
            hardware=lambda: getattr(active_engine, "hardware", None),
            cancelled=self._cancelled,
        ):
            for current, media_path in enumerate(media_files, start=1):
                file_request = TranscriptionRequest(
                    media_path,
                    preset.id,
                    normalized_request.output_dir,
                    normalized_request.desktop,
                    normalized_request.recognition_strategy,
                )
                try:
                    result = self.transcribe_file(
                        file_request,
                        active_engine,
                        current=current,
                        total=total,
                        preset=preset,
                        model_id=model_id,
                    )
                except TranscriptionCancelled:
                    raise
                except Exception as exc:
                    error = str(exc) or type(exc).__name__
                    result = TranscriptionResult(file_request, False, error=error)
                    self._emit(
                        "file_failed",
                        f"\n❌ 处理 {media_path.name} 时出错: {error}",
                        current=current,
                        total=total,
                        preset_id=preset.id,
                        input_path=media_path,
                        media_status="failed",
                    )
                results.append(result)

        batch = BatchResult.from_results(results)
        output_message = (
            f"📂 强制输出目录: {normalized_request.output_dir.absolute()}"
            if normalized_request.output_dir is not None
            else "📂 输出位置: 各媒体文件所在目录的 Text 子文件夹中"
        )
        self._emit(
            "batch_completed",
            "\n".join(
                (
                    "\n" + "=" * 60,
                    f"🎉 全部处理完成! 成功: {batch.success_count} / {total}",
                    output_message,
                    "=" * 60,
                )
            ),
            current=total,
            total=total,
            preset_id=preset.id,
            input_path=request.input_path,
        )
        return batch


def transcribe(
    request: TranscriptionRequest,
    *,
    engine: TranscriptionEngine | None = None,
    progress: ProgressReporter | None = None,
) -> BatchResult:
    """Convenience function for callers that do not need a service instance."""
    return TranscriptionService(progress=progress).run(request, engine=engine)
