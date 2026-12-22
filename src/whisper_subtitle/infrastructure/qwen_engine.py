"""Offline native Transformers Qwen3 ASR and shared forced alignment adapter."""

from __future__ import annotations

import gc
import importlib
import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from itertools import chain
from typing import Any

from ..domain.alignment import AlignmentError, aligned_words
from ..domain.backend_parameters import QWEN_ALIGNMENT_LANGUAGES, QWEN_LANGUAGES, qwen_defaults
from ..domain.models import MODELS_BY_ID
from ..domain.transcription import (
    InferenceTimings,
    TranscribedSegment,
    TranscribedWord,
    TranscriptionCancelled,
    TranscriptionInfo,
)
from ..paths import ModelLocation
from .audio_chunks import SAMPLE_RATE, decode_media, retry_boundary, speech_windows
from ..domain.execution import HardwareInfo
from .torch_hardware import load_torch


_LOGGER = logging.getLogger(__name__)
_MIN_RETRY_WINDOW_SAMPLES = SAMPLE_RATE
_MAX_WINDOW_RETRY_DEPTH = 5


class QwenTokenLimitError(ValueError):
    """A generated window exhausted its token budget without an end marker."""


class QwenASREngine:
    def __init__(self, model, processor, *, hardware: HardwareInfo,
                 location: ModelLocation, model_name: str, torch, transformers) -> None:
        self._model, self._processor = model, processor
        self.hardware, self.location, self.model_name = hardware, location, model_name
        self._torch, self._transformers = torch, transformers
        self._aligner = self._aligner_processor = None

    @classmethod
    def load(cls, hardware: HardwareInfo, location: ModelLocation, *, model_name: str):
        path = str(location.require_bundle(model_name))
        torch = load_torch()
        try:
            transformers = importlib.import_module("transformers")
            model_class = transformers.Qwen3ASRForConditionalGeneration
            processor_class = transformers.Qwen3ASRProcessor
        except (ImportError, AttributeError) as exc:
            raise RuntimeError("请安装 项目依赖，需要配套的 Transformers 5.17.0。") from exc
        if hardware.compute_type not in {"float16", "bfloat16", "float32"}:
            raise ValueError(f"Qwen 不支持计算精度 {hardware.compute_type}")
        processor = processor_class.from_pretrained(path, local_files_only=True)
        model = model_class.from_pretrained(
            path, local_files_only=True, dtype=getattr(torch, hardware.compute_type),
            attn_implementation="sdpa",
        ).to(f"cuda:{hardware.device_index}" if hardware.device == "cuda" else "cpu").eval()
        return cls(model, processor, hardware=hardware, location=location,
                   model_name=model_name, torch=torch, transformers=transformers)

    def _load_aligner(self):
        if self._aligner is None:
            path = str(self.location.require_model(MODELS_BY_ID[self.model_name].companion_id))
            self._aligner_processor = self._transformers.Qwen3ASRProcessor.from_pretrained(path, local_files_only=True)
            self._aligner = self._transformers.Qwen3ASRForTokenClassification.from_pretrained(
                path, local_files_only=True, dtype=self._model.dtype, attn_implementation="sdpa",
            ).to(self._model.device).eval()

    def transcribe(self, media_path: str, **options: Any):
        return self.transcribe_cancellable(media_path, cancelled=None, **options)

    def transcribe_cancellable(self, media_path: str, *, cancelled: Callable[[], bool] | None, **options: Any):
        self._check_cancelled(cancelled)
        params = qwen_defaults()
        unknown = set(options) - params.keys()
        if unknown:
            raise ValueError(f"Qwen 不支持推理选项: {', '.join(sorted(unknown))}")
        params.update(options)
        if params["max_new_tokens"] is None:
            params["max_new_tokens"] = qwen_defaults()["max_new_tokens"]
        language = params["language"]
        if language is not None and language not in QWEN_LANGUAGES:
            raise ValueError(f"Qwen 不支持语言: {language}")
        if params["word_timestamps"] and language is not None and language not in QWEN_ALIGNMENT_LANGUAGES:
            raise ValueError(f"Qwen 对齐模型不支持 {language}，请仅输出 TXT/Markdown")
        timings = InferenceTimings()
        with timings.measure("audio_decode"):
            audio = decode_media(media_path)
        self._check_cancelled(cancelled)
        info = TranscriptionInfo(len(audio) / SAMPLE_RATE, language, inference_timings=timings)
        iterator = self._segments(audio, params, info, cancelled=cancelled)
        first = next(iterator, None)
        return (chain((first,), iterator) if first is not None else iter(())), info

    @staticmethod
    def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
        if cancelled is not None and cancelled():
            raise TranscriptionCancelled("Qwen task was cancelled; incomplete window discarded")

    @contextmanager
    def _inference_threads(self) -> Iterator[None]:
        """Restore process-wide Torch settings before yielding a segment."""
        previous = self._torch.get_num_threads()
        try:
            if self.hardware.cpu_threads > 0:
                self._torch.set_num_threads(self.hardware.cpu_threads)
            yield
        finally:
            if self._torch.get_num_threads() != previous:
                self._torch.set_num_threads(previous)

    def _recognize_chunk(
        self, chunk: Any, params: Mapping[str, Any], prompt: str | None,
        *, cancelled: Callable[[], bool] | None = None, timings: InferenceTimings | None = None,
    ) -> tuple[str, str | None, str | None]:
        self._check_cancelled(cancelled)
        with timings.measure("prepare_inputs") if timings else nullcontext():
            inputs = self._processor.apply_transcription_request(
                audio=chunk,
                language=QWEN_LANGUAGES.get(params["language"]),
                prompt=prompt,
            ).to(self._model.device, self._model.dtype)
        self._check_cancelled(cancelled)
        generated = self._generate(inputs, params, cancelled=cancelled, timings=timings)
        with timings.measure("decode_generated") if timings else nullcontext():
            return self._parse_generation(generated, params)

    def _generate(
        self, inputs: Any, params: Mapping[str, Any],
        *, cancelled: Callable[[], bool] | None, timings: InferenceTimings | None,
    ) -> Any:
        generation_options = {}
        if cancelled is not None:
            torch = self._torch
            class CancelRequested(self._transformers.StoppingCriteria):
                # The generation loop polls once per token. Reuse the negative
                # mask within this generate() call, without caching the decision.
                running = None

                def __call__(self, input_ids, scores, **kwargs):
                    size = input_ids.shape[0]
                    if cancelled():
                        return torch.full((size,), True, dtype=torch.bool, device=input_ids.device)
                    if self.running is None or self.running.shape[0] != size:
                        self.running = torch.full((size,), False, dtype=torch.bool, device=input_ids.device)
                    return self.running
            generation_options["stopping_criteria"] = self._transformers.StoppingCriteriaList([CancelRequested()])
        stage = "first_generate_host"
        if timings is not None:
            if timings.generation_calls > 0:
                stage = "later_generate_host"
            timings.generation_calls += 1
        # Host wall time. No timing-only synchronization in production.
        with self._torch.inference_mode(), timings.measure(stage) if timings else nullcontext():
            ids = self._model.generate(
                **inputs, max_new_tokens=params["max_new_tokens"], do_sample=False,
                **generation_options,
            )
        self._check_cancelled(cancelled)
        return ids[:, inputs["input_ids"].shape[1]:]

    def _parse_generation(self, generated: Any, params: Mapping[str, Any]) -> tuple[str, str | None, str | None]:
        # A full token budget without EOS means the transcript is incomplete.
        eos = self._model.generation_config.eos_token_id
        eos = [eos] if isinstance(eos, int) else eos
        if (
            generated.shape[1] >= params["max_new_tokens"]
            and int(generated[0, -1]) not in (eos or [])
        ):
            raise QwenTokenLimitError("Qwen 转录达到 token 上限，当前音频窗口需要拆分重试")
        parsed = self._processor.decode(generated, return_format="parsed")[0]
        text = parsed["transcription"].strip()
        detected = parsed.get("language") or params["language"]
        code = next(
            (code for code, name in QWEN_LANGUAGES.items() if detected in (code, name)),
            None,
        )
        return text, detected, code

    def _align_chunk(
        self, chunk: Any, text: str, *, offset: float, duration: float,
    ) -> tuple[TranscribedWord, ...]:
        self._load_aligner()
        # The generic CJK/word splitter avoids optional native tokenizers.
        alignment, tokens = self._aligner_processor.prepare_forced_aligner_inputs(
            audio=chunk, transcript=text, language=None,
        )
        alignment = alignment.to(self._aligner.device, self._aligner.dtype)
        with self._torch.inference_mode():
            output = self._aligner(**alignment)
        stamps = self._aligner_processor.decode_forced_alignment(
            logits=output.logits,
            input_ids=alignment["input_ids"],
            word_lists=tokens,
            timestamp_token_id=self._aligner.config.timestamp_token_id,
        )[0]
        return aligned_words(text, stamps, offset=offset, duration=duration)

    def _segments(
        self, audio: Any, params: Mapping[str, Any], info: TranscriptionInfo,
        *, cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[TranscribedSegment]:
        self._check_cancelled(cancelled)
        prompt = "\n".join(
            str(params[key]) for key in ("initial_prompt", "hotwords") if params.get(key)
        ) or None
        for start, end in self._speech_windows(audio, params, info):
            yield from self._window_segments(
                audio, start, end, params, prompt, info, cancelled=cancelled,
            )

    @staticmethod
    def _speech_windows(audio: Any, params: Mapping[str, Any], info: TranscriptionInfo) -> Iterator[tuple[int, int]]:
        windows = iter(speech_windows(
            audio, chunk_length=params["chunk_length"],
            vad_filter=params["vad_filter"], vad_parameters=params["vad_parameters"],
        ))
        timings = info.inference_timings
        while True:
            with timings.measure("vad_and_window_selection") if timings else nullcontext():
                window = next(windows, None)
            if window is None:
                return
            if timings is not None:
                timings.window_count += 1
                timings.selected_window_seconds += (window[1] - window[0]) / SAMPLE_RATE
            yield window

    def _window_segments(
        self, audio: Any, start: int, end: int, params: Mapping[str, Any],
        prompt: str | None, info: TranscriptionInfo,
        *, cancelled: Callable[[], bool] | None = None, retry_depth: int = 0,
        recognition: tuple[str, str | None, str | None] | QwenTokenLimitError | None = None,
    ) -> Iterator[TranscribedSegment]:
        """Split token-limited or invalidly aligned windows at original offsets."""
        self._check_cancelled(cancelled)
        midpoint = (start + end) // 2
        timings = info.inference_timings
        try:
            retry_clock = timings.measure("retry_attempts") if timings and retry_depth else nullcontext()
            with self._inference_threads(), retry_clock:
                chunk = audio[start:end]
                if isinstance(recognition, QwenTokenLimitError):
                    raise recognition
                if recognition is None:
                    recognition_options = {}
                    if cancelled is not None:
                        recognition_options["cancelled"] = cancelled
                    if timings is not None:
                        recognition_options["timings"] = timings
                    recognition = self._recognize_chunk(chunk, params, prompt, **recognition_options)
                text, detected, code = recognition
                self._check_cancelled(cancelled)
                words = None
                if text and params["word_timestamps"]:
                    if code not in QWEN_ALIGNMENT_LANGUAGES:
                        raise ValueError(f"Qwen 对齐模型不支持检测到的语言 {detected}，请仅输出 TXT/Markdown")
                    with timings.measure("alignment") if timings else nullcontext():
                        words = self._align_chunk(
                            chunk, text, offset=start / SAMPLE_RATE,
                            duration=(end - start) / SAMPLE_RATE,
                        )
                    self._check_cancelled(cancelled)
                if info.language is None:
                    info.language = code
        except (QwenTokenLimitError, AlignmentError) as exc:
            self._check_cancelled(cancelled)
            if (
                retry_depth >= _MAX_WINDOW_RETRY_DEPTH
                or midpoint - start < _MIN_RETRY_WINDOW_SAMPLES
                or end - midpoint < _MIN_RETRY_WINDOW_SAMPLES
            ):
                raise type(exc)(
                    f"{exc}；音频 {start / SAMPLE_RATE:.3f}"
                    f"–{end / SAMPLE_RATE:.3f} 秒已达自动拆分重试下限，未输出截断内容"
                ) from exc
            midpoint = retry_boundary(audio, start, end, _MIN_RETRY_WINDOW_SAMPLES)
            token_limited = isinstance(exc, QwenTokenLimitError)
            if timings is not None:
                if token_limited:
                    timings.token_retry_count += 1
                else:
                    timings.alignment_retry_count += 1
            reason = "token limit" if token_limited else "alignment validation failed"
            _LOGGER.warning(
                "Qwen %s at %.3f–%.3fs; splitting at %.3fs for retry (depth %d)",
                reason, start / SAMPLE_RATE, end / SAMPLE_RATE, midpoint / SAMPLE_RATE,
                retry_depth + 1,
            )
        else:
            yield TranscribedSegment(start / SAMPLE_RATE, end / SAMPLE_RATE, text, words)
            return
        # Leave the exception handler first so its traceback does not retain the
        # failed generation's tensors while the smaller windows run on the GPU.
        for child_start, child_end in ((start, midpoint), (midpoint, end)):
            yield from self._window_segments(
                audio, child_start, child_end, params, prompt, info,
                cancelled=cancelled, retry_depth=retry_depth + 1,
            )

    def close(self) -> None:
        self._model = self._processor = self._aligner = self._aligner_processor = None
        gc.collect()
        if self.hardware.device == "cuda":
            with self._torch.cuda.device(self.hardware.device_index):
                self._torch.cuda.empty_cache()
