"""Exercise derived hard-cut recordings with generated, independent stand-ins."""
import wave

import av
import numpy as np
import pytest

from tests.benchmark import prepare_cut_recordings as cuts
from tests.benchmark.run_calibration import load_corpora
from whisper_subtitle.infrastructure.audio_chunks import speech_windows


@pytest.fixture
def sources(tmp_path, monkeypatch):
    cn = tmp_path / "mandarin"
    en = tmp_path / "english"
    cn.mkdir()
    en.mkdir()
    names = ("BAC009S0770W0359", "BAC009S0770W0371")
    reader = "6930-75918-0019"
    monkeypatch.setattr(cuts, "RECIPES", (
        ("cut-cn-repeat", 3, names),
        ("cut-en-square", 4, (reader,)),
    ))
    (cn / "aishell_transcript_v0.8.txt").write_text(
        f"{names[0]}  今天 下雨\n{names[1]} 今天 也 下雨\n", encoding="utf8"
    )
    (en / "6930-75918.trans.txt").write_text(f"{reader} TEST WORDS\n", encoding="utf8")
    pcm = np.tile(np.arange(-200, 200, dtype="<i2"), 360)
    for i, key in enumerate(names, 4):
        with wave.open(str(cn / f"{key}.wav"), "wb") as wav:
            wav.setparams((1, 2, cuts.RATE, 0, "NONE", "not compressed"))
            wav.writeframes(pcm[:i*cuts.RATE].tobytes())
    with av.open(str(en / f"{reader}.flac"), "w") as container:
        stream = container.add_stream("flac", rate=cuts.RATE)
        stream.layout = "mono"
        frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = cuts.RATE
        for packet in stream.encode(frame) + stream.encode():
            container.mux(packet)
    return cn, en


def test_preserve_every_sample_and_sentence_without_claiming_word_times(tmp_path, sources):
    first = cuts.prepare(*sources, tmp_path / "first")
    second = cuts.prepare(*sources, tmp_path / "second")
    assert first.read_bytes() == second.read_bytes()
    rows = load_corpora([first])
    cn = rows["cut-cn-repeat"][0]
    assert cn["reference_text"] == "今天下雨 今天也下雨"
    assert [(s["start"], s["end"]) for s in cn["reference_spans"]] == [(0, 4), (4, 9)]
    assert rows["cut-en-square"][0]["reference_text"] == "TEST WORDS"
    for sample, path in rows.values():
        assert sample["split"] == "tune" and not sample["word_level"]
        assert sample["source_kind"] == "recording-with-added-noise"
        with wave.open(str(path), "rb") as wav:
            assert wav.getnframes() == 9 * cuts.RATE
            pcm = np.frombuffer(wav.readframes(wav.getnframes()), "<i2")
        signals = []
        list(speech_windows(pcm.astype(np.float32) / 32768, **sample["overrides"],
                            vad_parameters={}, overlap_ms=240,
                            on_cut=lambda _, kind: signals.append(kind)))
        assert signals and set(signals) == {"hard"}
    with pytest.raises(FileExistsError):
        cuts.prepare(*sources, first.parent)


def test_non_tuning_keys_rejected_before_accessing_input(tmp_path, monkeypatch):
    monkeypatch.setattr(cuts, "RECIPES", (("unavailable", 4, ("unknown",)),))
    with pytest.raises(ValueError, match="Only tuning"):
        cuts.prepare(tmp_path, tmp_path, tmp_path / "out")


def test_missing_reference_rejected_before_publication(tmp_path, sources):
    (sources[1] / "6930-75918.trans.txt").write_text("", encoding="utf8")
    with pytest.raises(ValueError, match="Incomplete"):
        cuts.prepare(*sources, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_unusable_signal_rejected():
    with pytest.raises(ValueError, match="No speech"):
        cuts.mix([bytes(2 * cuts.RATE)], 1)
