"""Structural model fixtures for packaging checks only, never used for inference."""

import json

from whisper_subtitle.domain.models import ASSETS_BY_ID


def write_model_asset(model_root, model_id):
    definition = ASSETS_BY_ID[model_id]
    target = model_root / model_id
    target.mkdir(parents=True)
    for name in definition.required_files:
        (target / name).write_bytes(b"artifact")
    (target / "config.json").write_text(json.dumps({
        "model_type": definition.config_model_type,
        "architectures": [definition.config_architecture],
    }), encoding="utf-8")
    (target / "model.safetensors").write_bytes(b"weights")
    return target


def write_standard_models(model_root):
    for model_id in ASSETS_BY_ID:
        write_model_asset(model_root, model_id)
