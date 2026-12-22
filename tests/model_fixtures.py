"""Small structural Qwen bundles for offline discovery tests."""
import json

from whisper_subtitle.domain.models import ASSETS_BY_ID


QWEN = "qwen3-asr-1.7b"
ALIGNER = "qwen3-forced-aligner-0.6b"


def write_model(path, model_id, *, sharded=False):
    path.mkdir(parents=True)
    for name in ASSETS_BY_ID[model_id].required_files:
        (path / name).write_text("{}", encoding="utf-8")
    (path / "config.json").write_text(json.dumps({"model_type": "qwen3_asr", "architectures": [ASSETS_BY_ID[model_id].config_architecture]}), encoding="utf-8")
    if sharded:
        (path / "model.safetensors.index.json").write_text(json.dumps({"weight_map": {"a": "part1.safetensors", "b": "part2.safetensors"}}))
        (path / "part1.safetensors").write_bytes(b"weights")
    else:
        (path / "model.safetensors").write_bytes(b"weights")


def write_bundle(root):
    write_model(root / QWEN, QWEN)
    write_model(root / ALIGNER, ALIGNER)
