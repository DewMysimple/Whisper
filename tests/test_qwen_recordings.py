"""Small generated stand-ins exercise the offline recording preparer."""
import wave

import av
import numpy as np
import pytest

from tests.benchmark import prepare_qwen_recordings as recordings
from tests.benchmark.run_quality_benchmark import load_samples


def _sources(root):
    with wave.open(str(root / "cs-audio.bin"), "wb") as audio:
        audio.setparams((1, 2, recordings.RATE, 0, "NONE", "not compressed"))
        audio.writeframes(np.arange(recordings.RATE, dtype="<i2").tobytes())
    labels = ["<S>", "先打开 Python。", '点击 ""Build"" 按钮。', "再按 Enter。", "<Z>"]
    rows = [
        f'intervals [{i+1}]:\nxmin = {i/5}\nxmax = {(i+1)/5}\ntext = "{text}"'
        for i, text in enumerate(labels)
    ]
    grid = 'item [1]:\nclass = "IntervalTier"\nintervals: size = 5\n'
    grid += "\n".join(rows) + '\nitem [2]:\nclass = "IntervalTier"\n' + rows[1]
    (root / recordings.GRID).write_text(grid, encoding="utf-8")


def test_first_tier_uses_measured_offsets_and_rejects_missing_wave_bytes(tmp_path):
    _sources(tmp_path)
    intervals = recordings.read_intervals(tmp_path / recordings.GRID)
    assert len(intervals) == 3
    path = tmp_path / "cs-audio.bin"
    pcm, spans = recordings.cut_audio(path, intervals, .1, .9)
    assert pcm.tolist() == list(range(1600, 14400))
    assert spans[1] == {"text": '点击 "Build" 按钮。', "start": .3, "end": .5}
    with pytest.raises(ValueError, match="truncate"):
        recordings.cut_audio(path, intervals, .3, .9)
    path.write_bytes(path.read_bytes()[:-5000])
    with pytest.raises(ValueError, match="Insufficient WAV"):
        recordings.cut_audio(path, intervals, .1, .9)


def test_prepare_manifest_uses_all_labelled_flacs_and_preserves_inputs(tmp_path, monkeypatch):
    _sources(tmp_path)
    monkeypatch.setattr(recordings, "CUTS", (
        ("mixed", "mixed-mandarin-english", .1, .9),
        ("music", "mandarin-with-music", .1, .9),
    ))
    pcm = np.arange(1024, dtype="int16").reshape(1, -1)
    flac = tmp_path / "clip.flac"
    with av.open(str(flac), "w") as out:
        stream = out.add_stream("flac", rate=recordings.RATE)
        stream.layout = "mono"
        frame = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
        frame.sample_rate = recordings.RATE
        for packet in stream.encode(frame) + stream.encode():
            out.mux(packet)
    transcript = tmp_path / f"{recordings.CHAPTER}.trans.txt"
    keys = [f"{recordings.CHAPTER}-{i:04d}" for i in range(21)]
    for key in keys:
        (tmp_path / f"{key}.flac").write_bytes(flac.read_bytes())
    transcript.write_text("\n".join(f"{key} EXAMPLE RECORDING" for key in keys), encoding="utf-8")
    initial = {p: p.read_bytes() for p in tmp_path.iterdir()}
    out = tmp_path / "evaluation"
    samples = load_samples(recordings.prepare_recordings(tmp_path, out))
    assert len(samples) == 3
    mixed, music, chapter = samples
    assert mixed["reference_terms"] == ["Python", "Build", "Enter"]
    assert mixed["reference_spans"] == music["reference_spans"]
    assert music["source_kind"] == "recording-with-synthetic-music"
    assert music["sha256"] != mixed["sha256"]
    assert chapter["reference_text"].count("EXAMPLE RECORDING") == len(keys)
    assert chapter["reference_spans"][-1]["end"] == len(keys) * pcm.size / recordings.RATE
    assert [span["utterance_id"] for span in chapter["reference_spans"]] == keys
    with pytest.raises(FileExistsError):
        recordings.prepare_recordings(tmp_path, out)
    assert all(path.read_bytes() == data for path, data in initial.items())
