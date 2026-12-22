"""Public controls survive protocol freezing and reach the inference adapter."""

import pytest

from whisper_subtitle.domain.parameters import LANGUAGE_CODES, parameter_schema
from whisper_subtitle.domain.presets import derive_preset, get_preset_by_id
from whisper_subtitle.domain.backend_parameters import QWEN_LANGUAGES, QWEN_PARAMETER_NAMES
from whisper_subtitle.domain.execution import HardwareInfo
from whisper_subtitle.domain.models import SUPPORTED_MODEL_IDS
from whisper_subtitle.infrastructure import qwen_engine
from whisper_subtitle.protocol import CommandMessage, CommandMethod, ProtocolValidationError


PUBLIC_OVERRIDES = {
    "language": "zh", "recognition_profile": "precision",
    "initial_prompt": "术语\r\nWhisper", "hotwords": "本地 识别",
    "max_new_tokens": 256, "chunk_length": 20, "word_timestamps": True,
    "vad_filter": True, "vad_threshold": 0.6, "vad_neg_threshold": 0.3,
    "min_speech_duration_ms": 100, "max_speech_duration_s": 60,
    "min_silence_duration_ms": 400, "speech_pad_ms": 200,
}


def command(overrides, model_id):
    return CommandMessage("public-controls", CommandMethod.TRANSCRIPTION_START, {
        "inputs": [{"path": "fixture.wav", "kind": "file", "origin": "dialog"}],
        "model_id": model_id,
        "profile": {"base_preset_id": "cn2", "overrides": overrides},
        "output": {"mode": "compatibility", "txt": {"enabled": True},
                   "markdown": {"enabled": False}, "preserve_source_txt": False,
                   "conflict_policy": "overwrite"},
    })


def capture_inference_options(monkeypatch, model_id):
    observed = []

    def capture(self, audio, params, info, *, cancelled):
        observed.append(params)
        return iter(())

    monkeypatch.setattr(qwen_engine, "decode_media", lambda _: [0.0])
    monkeypatch.setattr(qwen_engine.QwenASREngine, "_segments", capture)
    engine = qwen_engine.QwenASREngine(
        None, None, hardware=HardwareInfo("cpu", "float32", False, None, None, 4),
        location=None, model_name=model_id, torch=None, transformers=None,
    )
    return engine, observed


@pytest.mark.parametrize("model_id", SUPPORTED_MODEL_IDS)
def test_every_public_control_reaches_engine_and_preserves_canonical_preset(monkeypatch, model_id):
    original = get_preset_by_id("cn2").transcription_options()
    frozen = command(PUBLIC_OVERRIDES, model_id).params["profile"]["overrides"]
    derived = derive_preset("cn2", frozen, model_id=model_id)
    engine, captures = capture_inference_options(monkeypatch, model_id)
    engine.transcribe("fixture.wav", **derived.transcription_options())
    observed, = captures
    assert set(PUBLIC_OVERRIDES) == set(parameter_schema()["properties"]) == QWEN_PARAMETER_NAMES
    assert observed["vad_parameters"] == {
        "threshold": 0.6, "neg_threshold": 0.3, "min_speech_duration_ms": 100,
        "max_speech_duration_s": 60, "min_silence_duration_ms": 400, "speech_pad_ms": 200,
    }
    assert observed["initial_prompt"] == "术语\nWhisper"
    for name in set(PUBLIC_OVERRIDES) - {"initial_prompt", "vad_threshold", "vad_neg_threshold",
            "min_speech_duration_ms", "max_speech_duration_s", "min_silence_duration_ms", "speech_pad_ms"}:
        assert observed[name] == PUBLIC_OVERRIDES[name], name
    assert get_preset_by_id("cn2").transcription_options() == original


@pytest.mark.parametrize("overrides", [
    {"language": "invalid"}, {"language": "he"}, {"temperature": [0, 0.2]},
    {"temperature": 0}, {"beam_size": 5}, {"suppress_tokens": [-1]},
    {"task": "translate"}, {"max_new_tokens": 441}, {"chunk_length": 31},
    {"vad_filter": 1}, {"vad_threshold": -0.1}, {"speech_pad_ms": 1.5},
    {"initial_prompt": "bad\x00"}, {"hotwords": "x" * 4001},
    {"recognition_profile": None}, {"recognition_profile": "stable_primary"},
    {"recognition_profile": "Smart"}, {"recognition_profile": True},
    {"recognition_profile": ["smart"]},
])
def test_protocol_and_domain_reject_invalid_public_options(overrides):
    for model_id in SUPPORTED_MODEL_IDS:
        with pytest.raises(ProtocolValidationError):
            command(overrides, model_id)
        with pytest.raises(ValueError):
            derive_preset("cn2", overrides, model_id=model_id)


def test_public_language_codes_match_recognizer():
    assert len(LANGUAGE_CODES) == 30
    assert set(LANGUAGE_CODES) == set(QWEN_LANGUAGES)
    assert all(derive_preset("cn", {"language": code}).params["language"] == code
               for code in LANGUAGE_CODES)


@pytest.mark.parametrize("preset_id", ["cn", "cn2", "en_v1", "en_v2"])
def test_reused_engine_does_not_retain_previous_task_overrides(monkeypatch, preset_id):
    model_id = "qwen3-asr-0.6b"
    engine, captures = capture_inference_options(monkeypatch, model_id)
    for overrides in (PUBLIC_OVERRIDES, {}):
        preset = derive_preset(preset_id, overrides, model_id=model_id)
        engine.transcribe("fixture.wav", **preset.transcription_options())

    assert [entry["chunk_length"] for entry in captures] == [20, 30]
    assert [entry["word_timestamps"] for entry in captures] == [True, False]
    assert [entry["vad_parameters"]["speech_pad_ms"] for entry in captures] == [200, 600]
    assert [entry["hotwords"] for entry in captures] == ["本地 识别", None]
    assert [entry["recognition_profile"] for entry in captures] == ["precision", "standard"]
    original = get_preset_by_id(preset_id)
    assert "recognition_profile" not in original.params
    assert derive_preset(preset_id, {"recognition_profile": "standard"}) == original
