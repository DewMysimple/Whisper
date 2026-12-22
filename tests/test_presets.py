"""Structural and parameter contracts for canonical presets."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from whisper_subtitle.domain.contracts import Preset
from whisper_subtitle.domain.presets import (
    CLI_ALIASES,
    DISPLAY_KEYS,
    PRESETS,
    PRESETS_BY_ID,
    derive_preset,
    get_display_value,
    get_preset_by_id,
)


def test_four_logical_presets_are_available_through_cli_aliases():
    assert set(CLI_ALIASES) == {"cn", "cn2", "en", "en2"}
    assert set(PRESETS_BY_ID) == {"cn", "cn2", "en_v1", "en_v2"}


@pytest.mark.parametrize("preset", PRESETS, ids=lambda preset: preset.id)
def test_each_preset_has_complete_typed_business_configuration(preset):
    assert isinstance(preset, Preset)
    for value in (
        preset.id,
        preset.cli_alias,
        preset.label,
        preset.description,
        preset.group,
        preset.postprocess_strategy,
    ):
        assert isinstance(value, str) and value
    assert isinstance(preset.params, Mapping)


@pytest.mark.parametrize("preset", PRESETS, ids=lambda preset: preset.id)
def test_each_preset_parameter_types_are_stable(preset):
    params = preset.params
    assert params["language"] is None
    assert params["initial_prompt"] is None
    assert params["hotwords"] is None
    assert type(params["max_new_tokens"]) is int
    assert type(params["chunk_length"]) is int
    assert type(params["word_timestamps"]) is bool
    assert type(params["vad_filter"]) is bool
    assert type(params["vad_parameters"]["min_silence_duration_ms"]) is int
    assert type(params["vad_parameters"]["max_speech_duration_s"]) is int


@pytest.mark.parametrize(
    ("standard_id", "robust_id"),
    [("cn", "cn2"), ("en_v1", "en_v2")],
)
def test_anti_hallucination_presets_change_postprocessing_only(standard_id, robust_id):
    standard = get_preset_by_id(standard_id)
    robust = get_preset_by_id(robust_id)
    assert standard.params == robust.params
    assert standard.format_language == robust.format_language
    assert robust.postprocess_strategy.endswith("_anti_hallucination")
    assert standard.postprocess_strategy.endswith("_standard")


def test_display_values_include_nested_and_derived_fields():
    preset = get_preset_by_id("cn2")
    assert "后处理" in DISPLAY_KEYS
    assert get_display_value(preset, "min_silence_duration_ms") == "2000"
    assert get_display_value(preset, "后处理")
    assert get_display_value(preset, "missing") == "-"


def test_unknown_preset_raises_key_error():
    with pytest.raises(KeyError, match="未知 preset id"):
        get_preset_by_id("unknown")


def test_derived_preset_freezes_valid_overrides_without_mutating_registry():
    original = get_preset_by_id("cn2")

    derived = derive_preset(
        "cn2",
        {
            "chunk_length": 20,
            "vad_threshold": 0.25,
            "min_silence_duration_ms": 750,
        },
    )

    assert derived.id == original.id
    assert derived.params["chunk_length"] == 20
    assert derived.params["vad_parameters"]["threshold"] == 0.25
    assert derived.params["vad_parameters"]["min_silence_duration_ms"] == 750
    assert original.params["chunk_length"] == 30
    assert original.params["vad_parameters"]["threshold"] == 0.05
    assert original.params["vad_parameters"]["min_silence_duration_ms"] == 2000


@pytest.mark.parametrize("model_id", [None, "qwen3-asr-1.7b", "qwen3-asr-0.6b"])
@pytest.mark.parametrize("preset_id", ["cn", "cn2", "en_v1", "en_v2"])
def test_presets_preserve_spoken_language_for_both_models(model_id, preset_id):
    preset = derive_preset(preset_id, {}, model_id=model_id)
    assert preset.params == get_preset_by_id(preset_id).params
    assert preset.params["language"] is None
    assert preset.params["initial_prompt"] is None
    assert preset.params["max_new_tokens"] == 440
    assert preset.params["vad_filter"] is True
    assert preset.params["vad_parameters"]["min_silence_duration_ms"] == 2000


def test_guidance_overrides_canonicalize_line_endings_and_whitespace():
    preset = derive_preset(
        "en_v2", {"initial_prompt": "  Qwen\r\nWebView2  ", "hotwords": "  Whisper  "},
    )
    assert preset.params["initial_prompt"] == "Qwen\nWebView2"
    assert preset.params["hotwords"] == "Whisper"


@pytest.mark.parametrize("model_id", ["tiny", "base", "small", "medium", "large-v3",
                                      "large-v3-turbo", "qwen3-forced-aligner-0.6b", ""])
def test_unsupported_models_cannot_silently_use_the_default(model_id):
    with pytest.raises(ValueError, match="不支持模型"):
        derive_preset("cn", {}, model_id=model_id)


@pytest.mark.parametrize("overrides", [
    {"initial_prompt": ""}, {"hotwords": "bad\u0000term"},
    {"initial_prompt": "x" * 4001}, {"language": "he"}, {"unknown": 1},
    {"chunk_length": True}, {"max_new_tokens": 0}, {"speech_pad_ms": 5001},
    {"vad_filter": 1}, {"vad_neg_threshold": float("nan")},
    {"task": "translate"}, {"temperature": 0}, {"beam_size": 5},
])
def test_derived_preset_revalidates_worker_override_boundaries(overrides):
    with pytest.raises(ValueError):
        derive_preset("en_v1", overrides)
