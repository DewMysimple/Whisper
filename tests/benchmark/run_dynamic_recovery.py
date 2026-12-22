"""Inject one homophone in a third occurrence after ASR and compare unprompted recovery."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import os
from unittest.mock import patch

from tests.benchmark import run_calibration as cal


@contextmanager
def mishear_third(engine):
    """Change one aligned spelling after recognition, never the waveform or reread."""
    original = engine._window_segments
    log = []

    def generate(*args, **kwargs):
        for segment in original(*args, **kwargs):
            if "语音识别" in segment.text:
                if segment.text.count("语音识别") != 1:
                    raise ValueError("The diagnostic requires separate windows")
                log.append(segment.start)
                if len(log) == 3:
                    text = segment.text.replace("语音识别", "语音时别")
                    words = list(segment.words)
                    at = "".join(w.word for w in words).index("语音识别") + 2
                    for i, word in enumerate(words):
                        if at < len(word.word):
                            words[i] = replace(word, word=word.word[:at] + "时" + word.word[at+1:])
                            break
                        at -= len(word.word)
                    segment = replace(segment, text=text, words=tuple(words))
            yield segment

    with patch.object(engine, "_window_segments", generate):
        yield log


def run(args, model):
    sample, media = cal.load_corpora(args.corpus)["dynamic-tech"]
    if sample.get("glossary") or sample.get("overrides", {}).get("hotwords"):
        raise ValueError("No explicit glossary is permitted")
    directory = args.output_dir / model
    directory.mkdir()

    def collect(engine, cuda, meta):
        def transcribe(name, profile):
            return cal.run_sample(engine, sample, media, {"overrides": {"recognition_profile": profile}},
                                  directory / name, cuda)

        control = transcribe("control", "precision")
        with mishear_third(engine) as left:
            damaged = transcribe("damaged", "standard")
        with mishear_third(engine) as right:
            reviewed = transcribe("reviewed", "precision")
        if len(left) != 3 or left != right:
            raise ValueError("A matched intervention was not possible")
        unchanged = reviewed["output_sha256"] == control["output_sha256"]
        evidence = reviewed["timing"]["engine"]
        measured = (all(damaged[m]["mixed_edit_count"] == control[m]["mixed_edit_count"] + 1
                        for m in ("txt", "srt"))
                    and evidence["dynamic_term_reviews"] == evidence["term_repairs"] == 1)
        passed = measured and unchanged
        cal.perf.write_json(directory / "report.json", {
            **meta, "case": "third-homophone", "occurrences": left, "control": control,
            "damaged": damaged, "reviewed": reviewed, "passed": passed,
        })
        print(model, "confirmed" if passed else "not confirmed", flush=True)
        if not passed:
            raise ValueError("Dynamic recovery did not restore the paired control")

    cal.session(args, model, collect)


if __name__ == "__main__":
    args = cal.parser().parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", WHISPER_SUBTITLE_CACHE_DIR="off")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    for model in args.models:
        run(args, model)
