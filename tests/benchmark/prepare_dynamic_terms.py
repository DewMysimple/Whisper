"""Render three distinct, unprompted sentences for file-local vocabulary tests.

python -m tests.benchmark.prepare_dynamic_terms --output-dir NEW
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from tests.benchmark.generate_qwen_corpus import VOICES, _sequence
from tests.benchmark.prepare_calibration_controls import RATE, _speech, _synthesize, entity, store


TERM = "语音识别"
LINES = (
    "本节介绍语音识别的基础知识。",
    "今天学习语音识别的基本原理。",
    "现在开始详细讲解语音识别的测试方法。",
)
SPEED = -1
GAP = 3.5


def prepare(output_dir: Path) -> Path:
    if output_dir.exists():
        raise FileExistsError(output_dir)
    rendered = _synthesize([(line, "zh", SPEED) for line in LINES])
    clips = {line: _speech(rendered[line]) for line in LINES}
    # Leave room for the default 600 ms of VAD padding on each side.
    if any(len(clip) > round((7 - 1.2) * RATE) for clip in clips.values()):
        raise ValueError("Speech exceeds the window budget. Check the installed SAPI voice.")
    pcm, spans = _sequence(LINES, clips, gap=GAP)
    output_dir.mkdir(parents=True)
    sample = store(
        output_dir, "dynamic-tech", RATE, pcm, spans, category="dynamic-terms",
        split="tune", preset_id="cn", source_kind="sapi-synthetic",
        source={"voice": VOICES["zh"], "speed": SPEED, "gap_seconds": GAP},
        entities=[entity(TERM)], glossary=[], distractors=[],
        overrides={"vad_filter": True, "chunk_length": 7},
    )
    target = output_dir / "quality_corpus.json"
    target.write_text(json.dumps({"schema_version": 1, "samples": [sample]}, ensure_ascii=False,
                                 indent=2) + "\n", encoding="utf8", newline="\n")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    result = prepare(parser.parse_args().output_dir)
    print(result, hashlib.sha256(result.read_bytes()).hexdigest())
