"""Bounded speech windows with original-media offsets for local ASR backends."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from functools import lru_cache
from typing import Any

from ..domain.transcription import TranscriptionCancelled
from .audio_prefetch import current_prefetch

SAMPLE_RATE = 16000
_VAD_FRAME = 512  # Silero 6.3 sequence model at 16 kHz
_ENERGY_FRAME = SAMPLE_RATE // 50
_MIN_PAUSE = 120 * SAMPLE_RATE // 1000


def decode_media(path: str):
    """Decode the first audio stream to contiguous 16 kHz mono float32 PCM."""
    batch = current_prefetch.get()
    return _decode_pcm(path) if batch is None else batch.decode(path, _decode_pcm)


def _decode_pcm(
    path: str,
    *,
    max_seconds: float | None = None,
    cancelled: Callable[[], bool] | None = None,
):
    """Return None on a speculative size limit. Never return a truncated clip."""
    import av
    import numpy as np

    max_bytes = None if max_seconds is None else int(max_seconds * SAMPLE_RATE) * 2
    pcm = bytearray()

    def append(block) -> bool:
        # Missing and inaccurate metadata must never bypass the PCM limit.
        if max_bytes is not None and len(pcm) + block.samples * 2 > max_bytes:
            return False
        pcm.extend(block.to_ndarray().tobytes())
        return True

    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    with av.open(path, mode="r") as container:
        if not container.streams.audio:
            raise ValueError("媒体中没有音轨")
        if max_seconds is not None:
            stream = container.streams.audio[0]
            if (stream.duration is not None and stream.time_base is not None
                    and stream.duration * stream.time_base > max_seconds):
                return None
        for packet in container.demux(audio=0):
            if cancelled is not None and cancelled():
                raise TranscriptionCancelled()
            try:
                frames = packet.decode()
            except av.error.InvalidDataError:
                continue  # A damaged packet should not discard the rest of the track.
            for frame in frames:
                frame.pts = None
                for block in resampler.resample(frame):
                    if not append(block):
                        return None
        for block in resampler.resample(None):
            if not append(block):
                return None
    if not pcm:
        raise ValueError("未解码到有效音频")
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    samples *= 1 / 32768
    return samples


@lru_cache(maxsize=1)
def _vad_runtime():
    """Reuse one stateless sequence session without changing ASR thread settings."""
    import torch

    threads = torch.get_num_threads()
    try:
        # silero_vad sets the process-wide Torch thread count to 1 on import.
        from silero_vad import load_silero_vad
        from silero_vad.sequence_vad import get_speech_timestamps_sequence
        return load_silero_vad(sequence=True), get_speech_timestamps_sequence
    finally:
        if torch.get_num_threads() != threads:
            torch.set_num_threads(threads)


class _VadFrames:
    """Keep this clip's posteriors from Silero's single sequence inference."""

    def __init__(self, model):
        self.model = model
        self.probabilities = None

    def audio_forward(self, *args, **kwargs):
        self.probabilities = self.model.audio_forward(*args, **kwargs)
        return self.probabilities


def _speech_ranges(spans, length: int, join: bool) -> Iterator[tuple[int, int]]:
    """Rejoin touching Silero cuts but never fill a gap excluded by VAD."""
    start = end = 0
    for span in spans:
        left = max(0, int(span["start"]))
        right = min(length, int(span["end"]))
        if right <= max(left, end):
            continue
        if left > end or not join:
            if start < end:
                yield start, end
            start = max(left, end)
        end = right
    if start < end:
        yield start, end


def _pause_centers(quiet, offset: int, frame: int, earliest: int, latest: int):
    """Rank reliable pauses, trading 50 ms of extra silence for 1 s of context."""
    import numpy as np

    edges = np.flatnonzero(np.diff(quiet, prepend=False, append=False)).reshape(-1, 2)
    for begin, stop in edges:
        left, right = offset + int(begin) * frame, offset + int(stop) * frame
        width = right - left
        if width < _MIN_PAUSE:
            continue
        # Keep at least 60 ms of quiet on each side, even at the hard limit.
        low = max(earliest, left + _MIN_PAUSE // 2)
        high = min(latest, right - _MIN_PAUSE // 2)
        if low <= high:
            center = min(high, max(low, (left + right) // 2))
            if high == latest and (width >= SAMPLE_RATE or width == len(quiet) * frame):
                center = latest
            yield min(width, SAMPLE_RATE // 2) - (latest - center) // 20, center


def _window_boundary(audio, start, end, limit, probabilities, threshold) -> tuple[int, str]:
    """Search near the end of the window, reserving speech for the final window."""
    import numpy as np

    latest = min(start + limit, end - min(2 * SAMPLE_RATE, limit // 3))
    earliest = max(start + limit // 2, latest - min(6 * SAMPLE_RATE, limit // 4))
    left = max(start, earliest - SAMPLE_RATE // 4)
    right = min(end, latest + SAMPLE_RATE // 4)
    if probabilities is not None:
        first, last = (left + _VAD_FRAME - 1) // _VAD_FRAME, right // _VAD_FRAME
        quiet = np.asarray(probabilities[first:last]) < threshold
        pause = max(_pause_centers(quiet, first * _VAD_FRAME, _VAD_FRAME, earliest, latest),
                    default=None)
        if pause:
            return pause[1], "vad_pause"

    # VAD can stay active across a pause, especially at the low speech
    # threshold used for narration. Require both absolute and relative quiet.
    frames = (right - left) // _ENERGY_FRAME
    if frames >= _MIN_PAUSE // _ENERGY_FRAME:
        pcm = audio[left:left + frames * _ENERGY_FRAME]
        energy = np.square(pcm, dtype=np.float32).reshape(-1, _ENERGY_FRAME).mean(axis=1)
        quiet = energy <= min(0.0001, float(energy.mean()) * 0.04)
        pause = max(_pause_centers(quiet, left, _ENERGY_FRAME, earliest, latest), default=None)
        if pause:
            return pause[1], "energy_pause"
    return latest, "hard"


def speech_windows(audio, *, chunk_length: int, vad_filter: bool,
                   vad_parameters: Mapping[str, Any], overlap_ms: int = 0,
                   on_cut: Callable[[int, str], None] | None = None) -> Iterator[tuple[int, int]]:
    """Yield absolute, half-open sample intervals. The limit includes overlap.

    Decoded mono float PCM can use adaptive cuts. Only a forced cut can carry
    up to 500 ms of preceding context into the next window. Callers requesting
    that context must reconcile shared words using the actual returned offsets.
    The optional observer receives the next window's start and left cut type.
    """
    limit = int(chunk_length * SAMPLE_RATE)
    if limit <= 0:
        raise ValueError("chunk_length must be positive")
    if type(overlap_ms) is not int or not 0 <= overlap_ms <= 500:
        raise ValueError("overlap_ms must be an integer in 0..500")
    adaptive = getattr(getattr(audio, "dtype", None), "kind", None) == "f" and audio.ndim == 1
    probabilities = None
    threshold = 0.0
    if vad_filter:
        model, timestamps = _vad_runtime()
        options = dict(vad_parameters)
        maximum = min(float(options.get("max_speech_duration_s", chunk_length)), chunk_length)
        options["max_speech_duration_s"] = maximum
        # Silero subtracts both pads and a 32 ms frame from its speech budget.
        # Reserve at least half the window for speech and that frame.
        if "speech_pad_ms" in options:
            options["speech_pad_ms"] = min(options["speech_pad_ms"], int(maximum * 1000 / 4))
        options.setdefault("min_speech_duration_ms", 0)
        frames = _VadFrames(model)
        spans = timestamps(audio, frames, sampling_rate=SAMPLE_RATE, **options)
        probabilities = frames.probabilities
        # Mirror the Silero exit threshold, with a conservative upper bound.
        negative = options.get("neg_threshold")
        if negative is None:
            negative = max(options.get("threshold", 0.5) - 0.15, 0.01)
        threshold = min(negative, 0.1)
        if adaptive:
            limit = min(limit, max(1, int(maximum * SAMPLE_RATE)))
    else:
        spans = [{"start": 0, "end": len(audio)}]
    overlap = min(limit // 4, overlap_ms * SAMPLE_RATE // 1000) if adaptive else 0
    for start, end in _speech_ranges(spans, len(audio), join=adaptive):
        while end - start > limit:
            if adaptive:
                stop, kind = _window_boundary(audio, start, end, limit, probabilities, threshold)
            else:
                stop, kind = start + limit, "hard"
            following = stop - overlap if kind == "hard" else stop
            if on_cut is not None:
                on_cut(following, kind)
            yield start, stop
            start = following
        yield start, end


def retry_boundary(audio, start: int, end: int, minimum: int) -> int:
    """Use the center of the longest nearby pause of at least 80 ms."""
    return retry_split(audio, start, end, minimum)[0]


def retry_split(audio, start: int, end: int, minimum: int) -> tuple[int, str]:
    """Distinguish a genuine pause at the midpoint from a forced midpoint."""
    import numpy as np

    middle = (start + end) // 2
    # Inspect up to one second on either side. Keep both children bounded.
    radius = min(SAMPLE_RATE, (end - start) // 6, middle - start - minimum)
    frame = _ENERGY_FRAME
    half_frames = radius // frame
    if half_frames < 2:
        return middle, "retry_hard"
    left = middle - half_frames * frame
    region = audio[left:middle + half_frames * frame]
    energy = np.square(region, dtype=np.float32).reshape(-1, frame).mean(axis=1)
    # Only move the boundary for a clear pause relative to the surrounding audio.
    quiet = energy <= min(0.0001, float(energy.mean()) * 0.04)
    # A short dip near the midpoint can be inside a word. Prefer the longest
    # contiguous pause and break ties by proximity to the original midpoint.
    edges = np.flatnonzero(np.diff(quiet, prepend=False, append=False)).reshape(-1, 2)
    candidates = [
        (int(stop - begin), int(begin + stop) // 2)
        for begin, stop in edges if stop - begin >= 4
    ]
    if not candidates:
        return middle, "retry_hard"
    _, center = max(candidates, key=lambda span: (span[0], -abs(span[1] - half_frames)))
    return left + center * frame, "retry_pause"
