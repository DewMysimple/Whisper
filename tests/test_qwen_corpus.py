"""Portable corpus tests, independent of local SAPI voices and model weights."""
import hashlib
import json

import numpy as np
import pytest

from tests.benchmark import generate_qwen_corpus as corpus
from tests.benchmark.run_quality_benchmark import load_samples


def test_synthetic_cases_are_replayable_and_keep_scripted_boundaries(tmp_path, monkeypatch):
    def synthesize(requests):
        assert {"zh", "en"} == {item[1] for item in requests}
        assert all(rate > 0 for text, _, rate in requests if text in corpus.FAST)
        return {
            text: np.pad(np.full(3 * corpus.RATE + i, i+100.), (10, 20))
            for i, (text, _, _) in enumerate(requests)
        }
    monkeypatch.setattr(corpus, "_synthesize", synthesize)
    path = corpus.generate_corpus(tmp_path / "first")
    assert path.read_bytes() == corpus.generate_corpus(tmp_path / "second").read_bytes()
    with pytest.raises(FileExistsError):
        corpus.generate_corpus(path.parent)
    cases = {item["id"]: item for item in load_samples(path)}
    assert {item["id"] for item in json.loads(corpus.TEMPLATE.read_text(encoding="utf-8"))["samples"]} <= cases.keys()
    for case in cases.values():
        pcm = corpus._read(case["resolved_path"])
        assert case["sha256"] == hashlib.sha256(case["resolved_path"].read_bytes()).hexdigest()
        assert len(pcm) == round(case["duration_seconds"] * corpus.RATE)
        assert np.max(np.abs(pcm)) < 32767
        assert all(term in case["reference_text"] for term in case["reference_terms"])
        assert case["reference_text"] == "".join(span["text"] for span in case["reference_spans"])
        previous = 0
        for span in case["reference_spans"]:
            assert previous <= span["start"] < span["end"] <= case["duration_seconds"]
            previous = span["end"]
    assert cases["narration-music"]["reference_spans"] == cases["narration-noise"]["reference_spans"]
    assert cases["narration-music"]["sha256"] != cases["narration-noise"]["sha256"]
    assert cases["music"]["reference_text"] == cases["silence"]["reference_text"] == ""
    assert corpus._read(cases["music"]["resolved_path"]).any()
    assert not corpus._read(cases["silence"]["resolved_path"]).any()
    assert len(cases["code-switch"]["reference_terms"]) >= 5
    assert cases["intentional-repetition"]["reference_text"].count("保存好原始文件。") == 3
    long = cases["long-media"]
    assert long["duration_seconds"] > 90
    assert len({span["text"] for span in long["reference_spans"]}) == len(corpus.LONG)
    spans = cases["window-boundary"]["reference_spans"]
    assert [s["text"] for s in spans if s["start"] < 30 < s["end"]] == [corpus.BOUNDARY]


def test_empty_sapi_output_is_not_a_valid_reference():
    with pytest.raises(ValueError, match="Empty reference speech"):
        corpus._speech(np.zeros(400))
