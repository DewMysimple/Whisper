"""Lock the dependency decisions proven by the batch 9 candidate environment."""

from __future__ import annotations

import ast
from array import array
from pathlib import Path
import wave

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 development environments
    import tomli as tomllib


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REMOVED = {"faster_whisper", "ctranslate2", "torchaudio", "torchvision"}


def test_offline_runtime_is_complete_and_has_no_retired_engines():
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    dependencies = project["dependencies"]
    for package in ("torch", "transformers", "silero-vad", "onnxruntime", "av", "numpy", "pypinyin"):
        assert any(dep.startswith((package + "==", package + ">=")) for dep in dependencies)
    assert not any(package in str(project) for package in ("faster-whisper", "ctranslate2", "nvidia-cublas-cu12"))


def test_production_source_has_no_retired_engine_imports():
    imported = set()
    source_root = PROJECT_ROOT / "src" / "whisper_subtitle"
    for path in source_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

    assert imported.isdisjoint(REMOVED)


def test_real_shared_audio_decoder_reads_pcm_without_models(tmp_path):
    """Exercise the shared PyAV decoder."""
    import numpy as np

    from whisper_subtitle.infrastructure.audio_chunks import decode_media

    samples = array("h", [-16384, 0, 16384, 0] * 400)
    media = tmp_path / "decoder-compatibility.wav"
    with wave.open(str(media), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(samples.tobytes())

    decoded = decode_media(str(media))

    assert decoded.dtype == np.float32
    assert decoded.shape == (len(samples),)
    np.testing.assert_array_equal(decoded, np.array(samples, dtype=np.float32) / 32768)


def test_sequence_vad_distinguishes_speech_and_silence_and_restores_threads():
    import numpy as np
    import torch
    from whisper_subtitle.infrastructure.audio_chunks import decode_media, speech_windows
    from whisper_subtitle.domain.backend_parameters import qwen_defaults

    before = torch.get_num_threads()
    options = dict(chunk_length=30, vad_filter=True, vad_parameters=qwen_defaults()["vad_parameters"])
    audio = decode_media(str(PROJECT_ROOT / "tests/fixtures/chinese_short.wav"))
    assert list(speech_windows(audio, **options))
    assert not list(speech_windows(np.zeros_like(audio), **options))
    assert before == torch.get_num_threads()
