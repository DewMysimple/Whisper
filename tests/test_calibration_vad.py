"""The VAD parameter screen does not tune on held-out audio or rely on total lengths."""
import numpy as np
import pytest

from tests.benchmark import screen_calibration_vad as vad


def test_uncovered_samples_does_not_offset_a_gap_with_duplicate_audio_or_labels():
    spans = [{"start": 0, "end": 1.5}, {"start": 1, "end": 2}]
    rate = vad.SAMPLE_RATE
    windows = [(0, rate), (rate - 180, rate + 180), (rate + 380, 2 * rate)]
    assert vad.uncovered_samples(spans, windows) == 200
    assert vad.uncovered_samples(spans, []) == 2 * rate
    assert vad.uncovered_samples([], windows) is None


def test_held_out_and_preset_overrides_refused_before_decoding(monkeypatch):
    monkeypatch.setattr(vad, "SAMPLES", ("one",))
    monkeypatch.setattr(vad, "decode_media", lambda _: pytest.fail("unexpected decode"))
    with pytest.raises(ValueError, match="split"):
        vad.screen({"one": ({"split": "holdout"}, None)})
    with pytest.raises(ValueError, match="canonical"):
        vad.screen({"one": ({"split": "tune", "overrides": {"language": "zh"}}, None)})


def test_segment_identity_includes_absolute_sample_offsets_and_all_recordings(monkeypatch):
    monkeypatch.setattr(vad, "SAMPLES", ("one", "two"))
    monkeypatch.setattr(vad, "decode_media", lambda path: np.ones(5 if path == "one" else 6))

    def windows(pcm, *, chunk_length, vad_filter, vad_parameters, overlap_ms):
        assert chunk_length == 30 and vad_filter and overlap_ms == 240
        if len(pcm) == 5:
            return []
        return [(1, 5)] if vad_parameters["threshold"] >= .3 else [(0, 4)]

    monkeypatch.setattr(vad, "speech_windows", windows)
    rows = {key: (dict(split="tune", sha256=key, preset_id="cn"), key) for key in vad.SAMPLES}
    result = vad.screen(rows)
    assert len(result["results"]["one"]["groups"]) == 1
    assert len(result["groups"]) == 2
    first, second = result["groups"]
    assert "default" in first and "moderate" in first
    assert "strict" in second and "vad_threshold-0.5" in second
    assert len(first) + len(second) == len(vad.profiles())
    assert all(group["asr_samples"] == 4 for group in result["results"]["two"]["groups"])
