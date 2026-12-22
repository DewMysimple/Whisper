"""Bounded speech windows with original-media offsets for local ASR backends."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from functools import lru_cache
from typing import Any

SAMPLE_RATE = 16000


def decode_media(path: str):
    """Decode the first audio stream to contiguous 16 kHz mono float32 PCM."""
    import av
    import numpy as np

    pcm = bytearray()
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    with av.open(path, mode="r") as container:
        if not container.streams.audio:
            raise ValueError("媒体中没有音轨")
        for packet in container.demux(audio=0):
            try:
                frames = packet.decode()
            except av.error.InvalidDataError:
                continue  # A damaged packet should not discard the rest of the track.
            for frame in frames:
                frame.pts = None
                for block in resampler.resample(frame):
                    pcm.extend(block.to_ndarray().tobytes())
        for block in resampler.resample(None):
            pcm.extend(block.to_ndarray().tobytes())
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


def speech_windows(audio, *, chunk_length: int, vad_filter: bool,
                   vad_parameters: Mapping[str, Any]) -> Iterator[tuple[int, int]]:
    limit = int(chunk_length * SAMPLE_RATE)
    if limit <= 0:
        raise ValueError("chunk_length must be positive")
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
        spans = timestamps(audio, model, sampling_rate=SAMPLE_RATE, **options)
    else:
        spans = [{"start": 0, "end": len(audio)}]
    previous_end = 0
    for span in spans:
        start, end = max(previous_end, int(span["start"])), min(len(audio), int(span["end"]))
        while start < end:
            stop = min(start + limit, end)
            yield start, stop
            start = stop
        previous_end = end


def retry_boundary(audio, start: int, end: int, minimum: int) -> int:
    """Use the center of the longest nearby pause of at least 80 ms."""
    import numpy as np

    middle = (start + end) // 2
    # Inspect up to one second on either side. Keep both children bounded.
    radius = min(SAMPLE_RATE, (end - start) // 6, middle - start - minimum)
    frame = SAMPLE_RATE // 50
    half_frames = radius // frame
    if half_frames < 2:
        return middle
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
        return middle
    _, center = max(candidates, key=lambda span: (span[0], -abs(span[1] - half_frames)))
    return left + center * frame
