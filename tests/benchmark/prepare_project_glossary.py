"""Create a fixed cross-topic project from predeclared terms, never from reference spelling."""
from __future__ import annotations

import argparse
from pathlib import Path
import shutil

from tests.benchmark import run_calibration as cal


def prepare(source: Path, target: Path):
    corpus = cal.load_corpora([source])
    # The project vocabulary is fixed once, including both relevant and irrelevant
    # entries. Reference text is consulted only to label unused terms for scoring.
    terms = sorted({term for sample, _ in corpus.values() for term in sample["glossary"]})
    if not terms:
        raise ValueError("Expected predeclared project terms")
    rows = []
    target.mkdir(parents=True, exist_ok=False)
    for key, (sample, audio) in corpus.items():
        dest = target / (key + audio.suffix)
        shutil.copyfile(audio, dest)
        absent = [term for term in terms if term not in sample["reference_text"]]
        rows.append({**sample, "path": dest.name, "glossary": terms, "distractors": absent})
    manifest = target / "quality_corpus.json"
    cal.perf.write_json(manifest, {**cal.read(source), "samples": rows})
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    print(prepare(args.corpus, args.output_dir))
