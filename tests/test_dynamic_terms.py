"""Synthetic vocabulary probe invariants without SAPI, VAD or ASR."""
import wave

import numpy as np
import pytest

from tests.benchmark import prepare_dynamic_terms as dynamic
from tests.benchmark.run_calibration import load_corpora, options, score
from whisper_subtitle.domain.term_review import _distinctive


def test_three_contexts_are_separated_and_do_not_feed_reference_into_prompt(tmp_path, monkeypatch):
    def render(requests):
        assert requests == [(line, "zh", dynamic.SPEED) for line in dynamic.LINES]
        return {line: np.full(dynamic.RATE * (i + 1), 200.) for i, (line, _, _) in enumerate(requests)}

    monkeypatch.setattr(dynamic, "_synthesize", render)
    output = tmp_path / "probe"
    sample, path = load_corpora([dynamic.prepare(output)])["dynamic-tech"]
    assert sample["source_kind"] == "sapi-synthetic" and sample["split"] == "tune"
    assert sample["glossary"] == []
    assert options(sample, {"glossary": True}) == {"vad_filter": True, "chunk_length": 7}
    spans = sample["reference_spans"]
    assert len(spans) == len({span["text"] for span in spans}) == 3
    assert score(sample, sample["reference_text"])["entity_by_kind"]["technical"]["expected"] == 3
    with wave.open(str(path), "rb") as wav:
        assert wav.getframerate() == dynamic.RATE
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    for i, ref in enumerate(spans):
        assert list(_distinctive(ref["text"])) == [dynamic.TERM]
        start = round(ref["start"] * dynamic.RATE)
        end = round(ref["end"] * dynamic.RATE)
        assert end - start == (i + 1) * dynamic.RATE
        assert samples[start:end].all()
        if i:
            before = round(spans[i - 1]["end"] * dynamic.RATE)
            assert start - before == 3.5 * dynamic.RATE
            assert not samples[before:start].any()
    with pytest.raises(FileExistsError):
        dynamic.prepare(output)


def test_refuse_clips_longer_than_the_window_budget(tmp_path, monkeypatch):
    source = {line: np.full(6 * dynamic.RATE, 200.) for line in dynamic.LINES}
    monkeypatch.setattr(dynamic, "_synthesize", lambda _: source)
    with pytest.raises(ValueError, match="window budget"):
        dynamic.prepare(tmp_path / "too-long")
    assert not (tmp_path / "too-long").exists()
