"""Stage complete offline bundles from the canonical application catalog."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from whisper_subtitle.domain.models import ASSETS_BY_ID, SUPPORTED_MODEL_IDS
from whisper_subtitle.paths import AppPaths


def stage_models(source: Path, destination: Path | None) -> list[str]:
    location = AppPaths.discover(explicit_model_dir=source).model_location
    assets: dict[str, Path] = {}
    for model_id in SUPPORTED_MODEL_IDS:
        assets[model_id] = location.require_bundle(model_id)
        companion = ASSETS_BY_ID[model_id].companion_id
        if companion:
            assets[companion] = location.require_model(companion)
    if destination is not None:
        destination.mkdir(parents=True, exist_ok=True)
        for model_id, path in assets.items():
            shutil.copytree(path, destination / model_id, ignore=shutil.ignore_patterns(".cache", ".git"))
    return list(assets)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path)
    args = parser.parse_args()
    print("Models: " + ", ".join(stage_models(args.source, args.destination)))
