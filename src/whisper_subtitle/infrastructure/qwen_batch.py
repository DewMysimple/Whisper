"""Bounded, in-order Qwen generation groups for a single media file."""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from ..domain.execution import HardwareInfo
from .audio_chunks import SAMPLE_RATE


def batch_capacity(torch, hardware: HardwareInfo, *, override: int | None, samples: int,
                   prompt_length: int, pending_alignment: bool) -> int:
    """Conservative CUDA headroom policy. Overrides are for benchmarks only."""
    if override is not None and (type(override) is not int or override not in (1, 2, 4, 8)):
        raise ValueError("Qwen batch size must be 1, 2, 4, 8 or None")
    if hardware.device != "cuda":
        return 1
    if override is not None:
        return override
    if samples <= 30 * SAMPLE_RATE or prompt_length > 2048:
        return 1
    try:
        free, _ = torch.cuda.mem_get_info(hardware.device_index)
    except (AttributeError, RuntimeError, OSError):
        return 1
    # Reserve space for lazy alignment, the display and other applications.
    # This is a scheduling budget, not a peak-memory guarantee.
    scale = 2 if hardware.compute_type == "float32" else 1
    available_mib = free // (1024 ** 2) - 768 - (1536 * scale if pending_alignment else 0)
    row_mib = scale * (512 + prompt_length // 4)
    return next((size for size in (8, 4, 2) if available_mib >= size * row_mib), 1)


def window_groups(windows: Iterable[tuple[int, int]], capacity: int, *,
                  adaptive: bool) -> Iterator[list[tuple[int, int]]]:
    """Keep input order and cap padding cost for very different durations."""
    group = []
    total = longest = 0
    for start, end in windows:
        size = end - start
        if group and adaptive:
            padded = max(longest, size)
            # Keep at least 60% of the padded audio useful.
            if padded > 8 * SAMPLE_RATE and 5 * (total + size) < 3 * padded * (len(group) + 1):
                yield group
                group = []
        total = total + size if group else size
        longest = max(longest, size) if group else size
        group.append((start, end))
        if len(group) == capacity:
            yield group
            group = []
    if group:
        # The last utterance can be much shorter than regular windows. With
        # more padding than speech, batched decoding can change its last words.
        if adaptive and len(group) > 1 and 5 * (group[-1][1] - group[-1][0]) < 2 * longest:
            yield group[:-1]
            yield group[-1:]
        else:
            yield group
