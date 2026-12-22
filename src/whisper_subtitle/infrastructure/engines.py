"""Composition boundary for inference backends; no eager ML imports."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from ..domain.models import DEFAULT_MODEL_ID, MODELS_BY_ID
from ..domain.transcription import TranscriptionEngine
from ..paths import ModelLocation
from ..domain.execution import HardwareInfo


class BackendHardwareDetector(Protocol):
    """Shared probe surface; precision selection belongs to each runtime."""

    def capabilities(self) -> dict[str, Any]: ...

    def resolve(self, execution: Mapping[str, Any]) -> HardwareInfo: ...


def hardware_detector(model_id: str = DEFAULT_MODEL_ID) -> BackendHardwareDetector:
    if model_id not in MODELS_BY_ID:
        raise ValueError(f"Unsupported model: {model_id}")
    from .torch_hardware import TorchHardwareDetector
    return TorchHardwareDetector()


def load_engine(hardware: HardwareInfo, location: ModelLocation,
                model_id: str = DEFAULT_MODEL_ID) -> TranscriptionEngine:
    if model_id not in MODELS_BY_ID:
        raise ValueError(f"Unsupported model: {model_id}")
    from .qwen_engine import QwenASREngine
    return QwenASREngine.load(hardware, location, model_name=model_id)
