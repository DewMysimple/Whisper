"""Public task-local inference options, independent of the runtime dependency.

The catalog projects to the UI and IPC schema. Omitted overrides retain preset
calibration or the engine default; this does not change canonical CLI presets.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

# (type, lower bound, upper bound). VAD names are flattened only at the IPC edge.
PARAMETER_RULES = {
    "word_timestamps": (bool, 0, 1),
    "vad_filter": (bool, 0, 1),
    "vad_threshold": (float, 0, 1),
    "vad_neg_threshold": (float, 0, 1),
    "min_speech_duration_ms": (int, 0, 10000),
    "min_silence_duration_ms": (int, 0, 10000),
    "max_speech_duration_s": (float, 1, 999999),
    "speech_pad_ms": (int, 0, 5000),
    "max_new_tokens": (int, 1, 440),
    "chunk_length": (int, 1, 30),
}
VAD_PARAMETER_NAMES = {
    "vad_threshold": "threshold",
    "vad_neg_threshold": "neg_threshold",
    "min_speech_duration_ms": "min_speech_duration_ms",
    "min_silence_duration_ms": "min_silence_duration_ms",
    "max_speech_duration_s": "max_speech_duration_s",
    "speech_pad_ms": "speech_pad_ms",
}
DEFAULT_RECOGNITION_PROFILE = "standard"
RECOGNITION_PROFILES = (DEFAULT_RECOGNITION_PROFILE, "smart", "precision")
TEXT_PARAMETERS = frozenset({"initial_prompt", "hotwords"})
SPECIAL_PARAMETERS = TEXT_PARAMETERS | {"language", "recognition_profile"}
NULLABLE_PARAMETERS = TEXT_PARAMETERS | {"language", "vad_neg_threshold", "max_new_tokens"}
LANGUAGE_NAMES = dict(zip(
    "zh en yue ar de fr es pt id it ko ru th vi ja tr hi ms nl sv da fi pl cs tl fa el hu mk ro".split(),
    ("Chinese English Cantonese Arabic German French Spanish Portuguese Indonesian Italian "
     "Korean Russian Thai Vietnamese Japanese Turkish Hindi Malay Dutch Swedish Danish Finnish "
     "Polish Czech Filipino Persian Greek Hungarian Macedonian Romanian").split(),
    strict=True,
))
LANGUAGE_CODES = tuple(LANGUAGE_NAMES)

# Optional VAD values omitted by the presets and inherited from the detector.
ENGINE_DEFAULTS = {"vad_neg_threshold": None, "min_speech_duration_ms": 0}


def normalize_parameter(name: str, value: Any) -> Any:
    if value is None and name in NULLABLE_PARAMETERS:
        return None
    valid = False
    if name in TEXT_PARAMETERS:
        if isinstance(value, str):
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            value = value.strip()
            valid = len(value) <= 4000 and all(
                ord(c) >= 0x20 or c in {"\n", "\t"} for c in value
            ) and bool(value)
    elif name == "language":
        valid = isinstance(value, str) and value in LANGUAGE_CODES
        if not valid:
            raise ValueError(f"不支持语言: {value!r}")
    elif name == "recognition_profile":
        valid = isinstance(value, str) and value in RECOGNITION_PROFILES
    elif name in PARAMETER_RULES:
        kind, low, high = PARAMETER_RULES[name]
        valid = (
            type(value) is kind if kind in {int, bool}
            else type(value) in {int, float}
        ) and (kind is bool or (low <= value <= high and math.isfinite(value)))
    else:
        raise ValueError(f"不支持参数: {name}")
    if not valid:
        raise ValueError(f"invalid override for {name}: {value!r}")
    return value


def normalize_overrides(overrides: Mapping[str, Any]) -> dict[str, Any]:
    return {name: normalize_parameter(name, value) for name, value in overrides.items()}


def parameter_schema() -> dict[str, Any]:
    properties: dict[str, Any] = {}
    for name, (kind, low, high) in PARAMETER_RULES.items():
        properties[name] = {"type": "boolean"} if kind is bool else {
            "type": "integer" if kind is int else "number", "minimum": low, "maximum": high,
        }
    properties.update({name: {
        "type": "string", "maxLength": 4000,
        "minLength": 1,
    } for name in sorted(TEXT_PARAMETERS)})
    properties["language"] = {"type": "string", "enum": list(LANGUAGE_CODES)}
    properties["recognition_profile"] = {"type": "string", "enum": list(RECOGNITION_PROFILES)}
    for name in sorted(NULLABLE_PARAMETERS):
        properties[name] = {"anyOf": [properties[name], {"type": "null"}]}
    return {"type": "object", "additionalProperties": False, "properties": properties}
