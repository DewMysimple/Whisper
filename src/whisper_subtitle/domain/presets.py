"""The single typed registry for every Whisper transcription preset."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any

from .contracts import Preset
from .backend_parameters import qwen_defaults
from .models import SUPPORTED_MODEL_IDS
from .parameters import (
    DEFAULT_RECOGNITION_PROFILE, PARAMETER_RULES, VAD_PARAMETER_NAMES, normalize_overrides,
)
from .postprocess.strategies import STRATEGY_LABELS


POSTPROCESS_STRATEGIES = STRATEGY_LABELS

DISPLAY_KEYS = (
    "language", "initial_prompt", "hotwords", "word_timestamps",
    "max_new_tokens", "chunk_length", "vad_filter", *VAD_PARAMETER_NAMES,
    "后处理",
)

DEFAULT_PRESET_ID = "en_v1"
DEFAULT_CLI_ALIAS = "en"

EDITABLE_PARAMETER_RULES = MappingProxyType(PARAMETER_RULES)


PRESETS = (
    Preset(
        id="cn",
        cli_alias="cn",
        label="中文转录",
        description="中文语音转录，输出到 Text 文件夹",
        group="中文",
        params=qwen_defaults(),
        postprocess_strategy="chinese_standard",
    ),
    Preset(
        id="cn2",
        cli_alias="cn2",
        label="中文防幻觉",
        description="中文防幻觉版，减少上下文循环与重复片段，兼顾轻声旁白，输出到 Text 文件夹",
        group="中文",
        params=qwen_defaults(),
        postprocess_strategy="chinese_anti_hallucination",
    ),
    Preset(
        id="en_v1",
        cli_alias="en",
        label="英文标准版",
        description="英文标准版，输出到 Text 文件夹",
        group="英文",
        params=qwen_defaults(),
        postprocess_strategy="english_standard",
    ),
    Preset(
        id="en_v2",
        cli_alias="en2",
        label="英文防幻觉",
        description="英文防幻觉版，自动清理视频结尾的重复幻觉，输出到 Text 文件夹",
        group="英文",
        params=qwen_defaults(),
        postprocess_strategy="english_anti_hallucination",
    ),
)


def _validate_params(preset: Preset, errors: list[str]) -> None:
    expected = qwen_defaults()
    params = preset.transcription_options()
    if set(params) != set(expected):
        errors.append(f"{preset.id}: invalid preset fields {sorted(set(params) ^ set(expected))}")
        return
    vad = params.pop("vad_parameters")
    if not isinstance(vad, Mapping) or set(vad) != set(expected["vad_parameters"]):
        errors.append(f"{preset.id}: invalid VAD parameters")
        return
    params.update({name: vad[key] for name, key in VAD_PARAMETER_NAMES.items() if key in vad})
    try:
        normalize_overrides(params)
    except ValueError as exc:
        errors.append(f"{preset.id}: {exc}")


def validate_registry(presets: Iterable[Preset]) -> None:
    """Fail fast when identifiers, aliases, strategies or parameters drift."""
    values = tuple(presets)
    errors: list[str] = []
    ids = [preset.id for preset in values]
    aliases = [preset.cli_alias for preset in values]
    duplicate_ids = sorted({value for value in ids if ids.count(value) > 1})
    duplicate_aliases = sorted(
        {value for value in aliases if aliases.count(value) > 1}
    )
    if duplicate_ids:
        errors.append(f"duplicate preset ids: {duplicate_ids}")
    if duplicate_aliases:
        errors.append(f"duplicate CLI aliases: {duplicate_aliases}")

    for preset in values:
        if preset.postprocess_strategy not in POSTPROCESS_STRATEGIES:
            errors.append(
                f"{preset.id}: unknown postprocess strategy "
                f"{preset.postprocess_strategy}"
            )
        _validate_params(preset, errors)

    if errors:
        raise ValueError("invalid preset registry:\n- " + "\n- ".join(errors))


validate_registry(PRESETS)

PRESETS_BY_ID = MappingProxyType({preset.id: preset for preset in PRESETS})
PRESETS_BY_CLI_ALIAS = MappingProxyType(
    {preset.cli_alias: preset for preset in PRESETS}
)
CLI_ALIASES = tuple(PRESETS_BY_CLI_ALIAS)


def get_preset_by_id(preset_id: str) -> Preset:
    try:
        return PRESETS_BY_ID[preset_id]
    except KeyError as exc:
        raise KeyError(f"未知 preset id: {preset_id}") from exc


def get_preset_by_cli_alias(cli_alias: str) -> Preset:
    try:
        return PRESETS_BY_CLI_ALIAS[cli_alias]
    except KeyError as exc:
        raise KeyError(f"未知 CLI preset: {cli_alias}") from exc


def resolve_preset(value: str) -> Preset:
    """Resolve either a canonical ID or a public CLI alias."""
    if value in PRESETS_BY_ID:
        return PRESETS_BY_ID[value]
    if value in PRESETS_BY_CLI_ALIAS:
        return PRESETS_BY_CLI_ALIAS[value]
    raise KeyError(f"未知 preset: {value}")


def canonical_preset_id(value: str) -> str:
    return resolve_preset(value).id


def derive_preset(
    base_preset_id: str,
    overrides: Mapping[str, Any],
    *,
    model_id: str | None = None,
) -> Preset:
    """Create a validated task-local preset without mutating the registry."""
    base = get_preset_by_id(base_preset_id)
    if not isinstance(overrides, Mapping):
        raise TypeError("overrides must be a mapping")
    if model_id is not None and model_id not in SUPPORTED_MODEL_IDS:
        raise ValueError(f"不支持模型: {model_id}")
    overrides = normalize_overrides(overrides)
    params = base.transcription_options()

    for name, value in overrides.items():
        if name == "recognition_profile" and value == DEFAULT_RECOGNITION_PROFILE:
            # Preserve the previous journal and transcript-cache fingerprints.
            continue
        if name in VAD_PARAMETER_NAMES:
            params["vad_parameters"][VAD_PARAMETER_NAMES[name]] = value
        else:
            params[name] = value

    return Preset(
        id=base.id,
        cli_alias=base.cli_alias,
        label=base.label,
        description=base.description,
        group=base.group,
        params=params,
        postprocess_strategy=base.postprocess_strategy,
    )


def get_postprocess_label(preset: Preset) -> str:
    return POSTPROCESS_STRATEGIES[preset.postprocess_strategy]


def get_display_value(preset: Preset, key: str) -> str:
    if key == "后处理":
        return get_postprocess_label(preset)
    if key in VAD_PARAMETER_NAMES:
        value = preset.params["vad_parameters"].get(VAD_PARAMETER_NAMES[key])
    else:
        value = preset.params.get(key)
    return str(value) if value is not None else "-"
