"""Task parameter capabilities and defaults for Qwen3-ASR."""

from __future__ import annotations

from typing import Any

from .parameters import LANGUAGE_NAMES, PARAMETER_RULES, SPECIAL_PARAMETERS


QWEN_LANGUAGES = LANGUAGE_NAMES
QWEN_ALIGNMENT_LANGUAGES = frozenset("zh en yue fr de it ja ko pt ru es".split())
QWEN_PARAMETER_NAMES = frozenset(PARAMETER_RULES) | SPECIAL_PARAMETERS


def qwen_defaults() -> dict[str, Any]:
    return {
        "language": None, "initial_prompt": None, "hotwords": None,
        "word_timestamps": False, "max_new_tokens": 440, "chunk_length": 30,
        "vad_filter": True,
        "vad_parameters": {
            "threshold": 0.05, "min_silence_duration_ms": 2000,
            "speech_pad_ms": 600, "max_speech_duration_s": 999999,
        },
    }
