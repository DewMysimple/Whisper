"""Canonical model identities, local artifacts and backend capabilities."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class ModelDefinition:
    """Stable model identity shared by Python and generated desktop catalogs."""

    id: str
    label: str
    repositories: tuple[str, ...]
    backend: str
    required_files: tuple[str, ...]
    config_model_type: str
    config_architecture: str
    companion_id: str | None = None
    decoding_diagnostics: bool = False


_QWEN_FILES = (
    "config.json", "processor_config.json", "tokenizer_config.json",
    "tokenizer.json", "chat_template.jinja",
)
_ALIGNER_ID = "qwen3-forced-aligner-0.6b"

MODEL_DEFINITIONS = (
    ModelDefinition(
        "qwen3-asr-1.7b", "Qwen3-ASR 1.7B", ("Qwen/Qwen3-ASR-1.7B-hf",),
        backend="qwen3-asr", required_files=_QWEN_FILES, config_model_type="qwen3_asr",
        config_architecture="Qwen3ASRForConditionalGeneration", companion_id=_ALIGNER_ID,
    ),
    ModelDefinition(
        "qwen3-asr-0.6b", "Qwen3-ASR 0.6B", ("Qwen/Qwen3-ASR-0.6B-hf",),
        backend="qwen3-asr", required_files=_QWEN_FILES, config_model_type="qwen3_asr",
        config_architecture="Qwen3ASRForConditionalGeneration", companion_id=_ALIGNER_ID,
    ),
)

# Companions share discovery/packaging rules but cannot be selected as ASR models.
COMPANION_DEFINITIONS = (
    ModelDefinition(
        _ALIGNER_ID, "Qwen3 ForcedAligner 0.6B", ("Qwen/Qwen3-ForcedAligner-0.6B-hf",),
        backend="qwen3-asr", required_files=_QWEN_FILES, config_model_type="qwen3_asr",
        config_architecture="Qwen3ASRForTokenClassification",
    ),
)
MODEL_ASSETS = MODEL_DEFINITIONS + COMPANION_DEFINITIONS
MODELS_BY_ID = MappingProxyType({model.id: model for model in MODEL_DEFINITIONS})
ASSETS_BY_ID = MappingProxyType({model.id: model for model in MODEL_ASSETS})

DEFAULT_MODEL_ID = "qwen3-asr-1.7b"
SUPPORTED_MODEL_IDS = tuple(model.id for model in MODEL_DEFINITIONS)
MODEL_REPOSITORIES = MappingProxyType(
    {model.id: model.repositories for model in MODEL_ASSETS}
)
DECODING_DIAGNOSTIC_MODEL_IDS = frozenset(
    model.id for model in MODEL_DEFINITIONS if model.decoding_diagnostics
)
