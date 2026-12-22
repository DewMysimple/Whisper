"""Offline native Transformers Qwen3 ASR and shared forced alignment adapter."""

from __future__ import annotations

import gc
import importlib
import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from itertools import chain
from typing import Any

from ..domain.alignment import AlignmentError, aligned_words
from ..domain.backend_parameters import QWEN_ALIGNMENT_LANGUAGES, QWEN_LANGUAGES, qwen_defaults
from ..domain.models import MODELS_BY_ID
from ..domain.parameters import DEFAULT_RECOGNITION_PROFILE, RECOGNITION_PROFILES
from ..domain.window_context import prefer_review, recognition_prompt, reconcile_overlap, review_reason
from ..domain.transcription import (
    InferenceTimings,
    TranscribedSegment,
    TranscribedWord,
    TranscriptionCancelled,
    TranscriptionInfo,
)
from ..paths import ModelLocation
from .audio_chunks import SAMPLE_RATE, decode_media, retry_boundary, retry_split, speech_windows
from .qwen_batch import batch_capacity, window_groups
from .qwen_boundary import BoundaryReview
from .qwen_trace import WindowRecorder, window_recorder
from ..domain.execution import HardwareInfo
from .torch_hardware import load_torch


_LOGGER = logging.getLogger(__name__)
_MIN_RETRY_WINDOW_SAMPLES = SAMPLE_RATE
_MAX_WINDOW_RETRY_DEPTH = 5
_TOKEN_LIMIT_MESSAGE = "Qwen 转录达到 token 上限，当前音频窗口需要拆分重试"


class QwenTokenLimitError(ValueError):
    """A generated window exhausted its token budget without an end marker."""


@dataclass(frozen=True, slots=True)
class _SharedAlignment:
    location: ModelLocation
    path: str
    model: Any
    processor: Any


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

    def shared_alignment(self, model_name: str) -> _SharedAlignment | None:
        target = MODELS_BY_ID.get(model_name)
        if (self._aligner is None or target is None
                or target.companion_id != MODELS_BY_ID[self.model_name].companion_id):
            return None
        return _SharedAlignment(self.location, self._aligner_path, self._aligner, self._aligner_processor)

    def reuse_alignment(self, shared: _SharedAlignment) -> None:
        if (shared.location != self.location or self._model.device != shared.model.device
                or self._model.dtype != shared.model.dtype):
            return
        path = self.location.find_model(MODELS_BY_ID[self.model_name].companion_id)
        if path is not None and str(path) == shared.path:
            self._aligner_path = shared.path
            self._aligner = shared.model
            self._aligner_processor = shared.processor
            _LOGGER.info("Qwen shared alignment model reused")

    def _load_aligner(self):
        if self._aligner is None:
            path = str(self.location.require_model(MODELS_BY_ID[self.model_name].companion_id))
            self._aligner_path = path
            self._aligner_processor = self._transformers.Qwen3ASRProcessor.from_pretrained(path, local_files_only=True)
            self._aligner = self._transformers.Qwen3ASRForTokenClassification.from_pretrained(
                path, local_files_only=True, dtype=self._model.dtype, attn_implementation="sdpa",
            ).to(self._model.device).eval()

    def transcribe(self, media_path: str, **options: Any):
        return self.transcribe_cancellable(media_path, cancelled=None, **options)

    def transcribe_cancellable(self, media_path: str, *, cancelled: Callable[[], bool] | None, **options: Any):
        self._check_cancelled(cancelled)
        params = qwen_defaults()
        profile = options.pop("recognition_profile", DEFAULT_RECOGNITION_PROFILE)
        if profile not in RECOGNITION_PROFILES:
            raise ValueError("Qwen 不支持此识别策略")
        unknown = set(options) - params.keys()
        if unknown:
            raise ValueError(f"Qwen 不支持推理选项: {', '.join(sorted(unknown))}")
        params.update(options)
        params["recognition_profile"] = profile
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
            raise QwenTokenLimitError(_TOKEN_LIMIT_MESSAGE)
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

    # Internal experiment control, deliberately outside presets and IPC.
    _batch_size_override: int | None = None

    def _recognize_batch(self, chunks, params, prompt, *, cancelled, timings):
        """Generate once, then decode each row only through its own first EOS."""
        self._check_cancelled(cancelled)
        with self._inference_threads():
            with timings.measure("prepare_inputs") if timings else nullcontext():
                inputs = self._processor.apply_transcription_request(
                    audio=chunks, language=QWEN_LANGUAGES.get(params["language"]), prompt=prompt,
                ).to(self._model.device, self._model.dtype)
            self._check_cancelled(cancelled)
            generated = self._generate(inputs, params, cancelled=cancelled, timings=timings)
        with timings.measure("decode_generated") if timings else nullcontext():
            if generated.shape[0] != len(chunks) or not 0 < generated.shape[1] <= params["max_new_tokens"]:
                raise ValueError("Unexpected Qwen batch output shape")
            generated = generated.cpu()
            eos = self._model.generation_config.eos_token_id
            eos_ids = {eos} if isinstance(eos, int) else set(eos or ())
            results = []
            for index, tokens in enumerate(generated.tolist()):
                self._check_cancelled(cancelled)
                stop = next((i + 1 for i, token in enumerate(tokens) if token in eos_ids), None)
                if stop is None:
                    if len(tokens) < params["max_new_tokens"]:
                        raise ValueError("Qwen batch ended unexpectedly without EOS")
                    # A fresh exception carries no traceback or batch tensors.
                    results.append(QwenTokenLimitError(_TOKEN_LIMIT_MESSAGE))
                else:
                    results.append(self._parse_generation(generated[index:index + 1, :stop], params))
            return results

    def _try_batch(self, audio, group, params, prompts, cancelled, timings):
        """Return only a complete group. Leave failed tensor frames before retry."""
        count = len(group)
        if timings:
            timings.batch_calls += 1
            timings.batch_sizes[str(count)] = timings.batch_sizes.get(str(count), 0) + 1
        try:
            rows = self._recognize_batch(
                [audio[start:end] for start, end in group], params, prompts,
                cancelled=cancelled, timings=timings,
            )
            if len(rows) != count:
                raise ValueError("Incomplete Qwen batch")
            return rows
        except TranscriptionCancelled:
            raise
        except (RuntimeError, ValueError, MemoryError) as exc:
            if timings:
                timings.batch_fallbacks += 1
            _LOGGER.warning("Qwen batch of %d reverted to serial inference (%s)", count, type(exc).__name__)
        return None

    def _window_prompt(self, audio, start, end, params, previous, explicit):
        prompt = recognition_prompt(params, previous, start / SAMPLE_RATE)
        if prompt != explicit and not self._has_context_audio(audio, start, end):
            return explicit
        return prompt

    def _segments(
        self, audio: Any, params: Mapping[str, Any], info: TranscriptionInfo,
        *, cancelled: Callable[[], bool] | None = None,
    ) -> Iterator[TranscribedSegment]:
        self._check_cancelled(cancelled)
        previous = None
        explicit = recognition_prompt(params)
        timings = info.inference_timings
        capacity = batch_capacity(
            self._torch, self.hardware, override=self._batch_size_override,
            samples=len(audio), prompt_length=len(explicit or ""),
            pending_alignment=params["word_timestamps"] and self._aligner is None,
        )
        profile = params.get("recognition_profile", DEFAULT_RECOGNITION_PROFILE)
        precision = profile == "precision" and params["word_timestamps"]
        terms = None
        if precision or (profile == "smart" and params["word_timestamps"] and params.get("hotwords")):
            from .qwen_terms import TermReview

            terms = TermReview(params.get("hotwords"), precision=precision, timings=timings)
        review_cuts = profile != DEFAULT_RECOGNITION_PROFILE and params["word_timestamps"]
        recorder = window_recorder(for_review=review_cuts)
        reviewer = BoundaryReview(timings, conflicts_only=not precision) if review_cuts else None
        pending = None

        def listen(start, end, prompt=None):
            return self._listen_local(audio, start, end, params, cancelled, timings, prompt)

        def finalize(window):
            if terms is not None and window.resolved is not None:
                revised = terms.inspect(window.resolved, listen)
                self._check_cancelled(cancelled)
                if revised is not window.resolved:
                    window = replace(window, resolved=revised)
            recorder.record(window)
            return window.resolved

        windows = self._speech_windows(audio, params, info, recorder)
        for group in window_groups(windows, capacity, adaptive=self._batch_size_override is None):
            self._check_cancelled(cancelled)
            first_prompt = self._window_prompt(audio, *group[0], params, previous, explicit)
            rows = None
            if capacity > 1 and len(group) > 1:
                # Only the first row already knows its resolved predecessor.
                prompts = [first_prompt] + [explicit] * (len(group) - 1)
                rows = self._try_batch(audio, group, params, prompts, cancelled, timings)
                if rows is None:
                    self._check_cancelled(cancelled)
                    capacity = 1  # Avoid repeated allocation failures for this file.
                    gc.collect()
                    with self._torch.cuda.device(self.hardware.device_index):
                        self._torch.cuda.empty_cache()
            for index, (start, end) in enumerate(group):
                self._check_cancelled(cancelled)
                prompt = first_prompt if index == 0 else self._window_prompt(
                    audio, start, end, params, previous, explicit,
                )
                if timings and prompt != explicit:
                    timings.context_windows += 1
                recognition = rows[index] if rows is not None else None
                if index and recognition is not None and prompt != explicit:
                    # Discard a speculative result (including token exhaustion)
                    # before review, alignment, language detection or output.
                    recognition = None
                    if timings:
                        timings.batch_prompt_retries += 1
                for segment in self._window_segments(
                    audio, start, end, params, prompt, info, cancelled=cancelled, recognition=recognition,
                    recorder=recorder,
                ):
                    resolved = reconcile_overlap(previous, segment)
                    if timings and resolved is not segment:
                        timings.overlap_removed_words += len(segment.words or ()) - (
                            len(resolved.words or ()) if resolved else 0
                        )
                    if resolved is not None:
                        # Continue recognition from the original decoded context.
                        # Local repairs only change the output and its word times.
                        previous = resolved
                    if recorder is not None:
                        window = recorder.observe(segment, resolved)
                        if reviewer is not None and pending is not None:
                            ready, window = reviewer.inspect(pending, window, listen)
                            pending = None
                            self._check_cancelled(cancelled)
                            prior = finalize(ready)
                            if prior is not None:
                                yield prior
                                self._check_cancelled(cancelled)
                        if reviewer is not None and recorder.precedes_hard_cut(window.end):
                            # Hold only a hard cut's left side. Pauses, VAD gaps,
                            # and single-window files keep immediate delivery.
                            pending = window
                            continue
                        resolved = finalize(window)
                    if resolved is not None:
                        yield resolved

    def _listen_local(self, audio, start, end, params, cancelled, timings, prompt):
        """One local recognition and real alignment. No recursive retries."""
        self._check_cancelled(cancelled)
        chunk = audio[start:end]
        with self._inference_threads():
            text, _, code = self._recognize_chunk(
                chunk, params, prompt, cancelled=cancelled, timings=timings,
            )
            self._check_cancelled(cancelled)
            duration = (end - start) / SAMPLE_RATE
            if (code not in QWEN_ALIGNMENT_LANGUAGES or (params["language"] and code != params["language"])
                    or review_reason(text, duration)):
                return None
            offset = start / SAMPLE_RATE
            with timings.measure("alignment") if timings else nullcontext():
                words = self._align_chunk(chunk, text, offset=offset, duration=duration)
            self._check_cancelled(cancelled)
            return TranscribedSegment(offset, end / SAMPLE_RATE, text, words)

    @staticmethod
    def _has_context_audio(audio: Any, start: int, end: int) -> bool:
        """A gap can be internal to a selected window, especially with VAD off."""
        import numpy as np

        margin = 3 * SAMPLE_RATE // 2
        for edge in (audio[max(0, start - margin):start], audio[start:min(end, start + margin)]):
            if not len(edge) or np.max(np.abs(edge)) < 0.001:
                return False
        return True

    @staticmethod
    def _speech_windows(audio: Any, params: Mapping[str, Any], info: TranscriptionInfo,
                        recorder: WindowRecorder | None = None) -> Iterator[tuple[int, int]]:
        windows = iter(speech_windows(
            audio, chunk_length=params["chunk_length"],
            vad_filter=params["vad_filter"], vad_parameters=params["vad_parameters"],
            # Reconcile a forced cut only when both windows have measured words.
            overlap_ms=240 if params["word_timestamps"] else 0,
            on_cut=recorder.cut if recorder is not None else None,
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

    def _review(self, chunk, params, prompt, recognition, cancelled, timings):
        """Bounded, local second opinion before alignment. No synthesized words."""
        text, detected, code = recognition
        duration = len(chunk) / SAMPLE_RATE
        reason = review_reason(text, duration)
        if not reason or duration < 2:
            return recognition
        base = recognition_prompt(params)
        if reason == "empty" and prompt == base:
            return recognition
        if timings:
            timings.review_count += 1
        # Never re-use a potentially misleading inferred hint during review.
        try:
            if prompt != base:
                candidate, language, lang_code = self._recognize_chunk(
                    chunk, params, base, cancelled=cancelled, timings=timings,
                )
                if code is not None and code != lang_code:
                    return recognition
            else:
                split = retry_boundary(chunk, 0, len(chunk), _MIN_RETRY_WINDOW_SAMPLES)
                parts = []
                for piece in (chunk[:split], chunk[split:]):
                    self._check_cancelled(cancelled)
                    result, _, language_code = self._recognize_chunk(
                        piece, params, base, cancelled=cancelled, timings=timings,
                    )
                    if not result or language_code != code:
                        return recognition
                    parts.append(result)
                language, lang_code = detected, code
                candidate = ("" if code in {"zh", "yue", "ja"} else " ").join(parts)
        except QwenTokenLimitError:
            return recognition
        if not prefer_review(text, candidate, duration, params.get("hotwords")):
            return recognition
        if timings:
            timings.accepted_reviews += 1
        return candidate, language, lang_code

    def _window_segments(
        self, audio: Any, start: int, end: int, params: Mapping[str, Any],
        prompt: str | None, info: TranscriptionInfo,
        *, cancelled: Callable[[], bool] | None = None, retry_depth: int = 0,
        recognition: tuple[str, str | None, str | None] | QwenTokenLimitError | None = None,
        recorder: WindowRecorder | None = None,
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
                    # The outer group retains its marker. Giving the marker a
                    # traceback would keep this frame and the full PCM alive.
                    raise QwenTokenLimitError(str(recognition))
                if recognition is None:
                    recognition_options = {}
                    if cancelled is not None:
                        recognition_options["cancelled"] = cancelled
                    if timings is not None:
                        recognition_options["timings"] = timings
                    recognition = self._recognize_chunk(chunk, params, prompt, **recognition_options)
                self._check_cancelled(cancelled)
                if not retry_depth:
                    recognition = self._review(chunk, params, prompt, recognition, cancelled, timings)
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
            midpoint, kind = retry_split(audio, start, end, _MIN_RETRY_WINDOW_SAMPLES)
            token_limited = isinstance(exc, QwenTokenLimitError)
            if recorder is not None:
                recorder.retry(start, midpoint, kind, retry_depth + 1, "token" if token_limited else "alignment")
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
                cancelled=cancelled, retry_depth=retry_depth + 1, recorder=recorder,
            )

    def close(self) -> None:
        self._model = self._processor = self._aligner = self._aligner_processor = None
        gc.collect()
        if self.hardware.device == "cuda":
            with self._torch.cuda.device(self.hardware.device_index):
                self._torch.cuda.empty_cache()
