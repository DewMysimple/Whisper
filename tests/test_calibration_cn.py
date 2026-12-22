"""Exercise the Mandarin calibration preparer without downloading any media."""
from dataclasses import replace
import hashlib
import wave

import pytest

from tests.benchmark import prepare_calibration_cn as cn
from tests.benchmark.run_quality_benchmark import load_samples


def test_aishell_recipe_has_disjoint_speakers_and_real_confusables():
    groups = []
    for probes in (cn.TUNE, cn.HOLDOUT):
        parts = [p for probe in probes for p in probe.ids]
        assert len(set(parts)) == len(parts)
        groups.append({p[:5] for p in parts})
        assert all(probe.distractors and set(probe.distractors) <= set(probe.glossary)
                   for probe in probes)
        assert all(any(getattr(probe, field) for probe in probes)
                   for field in ("names", "technical", "homophones"))
        assert any(term not in probe.glossary for probe in probes for term, _ in probe.names)
    assert groups[0].isdisjoint(groups[1])


@pytest.fixture
def source(tmp_path, monkeypatch):
    first = cn.Probe("first", ("S1001W0001", "S1001W0002"), ("张伟", "港口"), ("港口",),
                     names=(("张伟", "张玮"),), technical=("云服务",))
    second = cn.Probe("second", ("S1002W0001",), ("足球",), ("足球",),
                      homophones=(("功夫", "工夫"),))
    monkeypatch.setattr(cn, "TUNE", (first,))
    monkeypatch.setattr(cn, "HOLDOUT", (second,))
    root = tmp_path / "data"
    (root / "transcript").mkdir(parents=True)
    lines, sha = [], hashlib.sha256()
    for i, (part, text) in enumerate(zip(
        first.ids + second.ids, ["张伟 介绍", "张伟 说 云服务", "真 功夫"], strict=True,
    ), start=1):
        key = f"BAC009{part}"
        lines.append(f"{key}   {text}\n")
        folder = root / "wav" / "test" / part[:5]
        folder.mkdir(parents=True, exist_ok=True)
        data = bytes((i, 0)) * (i * cn.RATE)
        with wave.open(str(folder / f"{key}.wav"), "wb") as audio:
            audio.setparams((1, 2, cn.RATE, 0, "NONE", "not compressed"))
            audio.writeframes(data)
        sha.update(f"{key} {text.replace(' ', '')} {hashlib.sha256(data).hexdigest()}\n".encode())
    (root / "transcript/aishell_transcript_v0.8.txt").write_text("".join(lines), encoding="utf8")
    monkeypatch.setattr(cn, "SOURCE_SHA256", sha.hexdigest())
    return root


def test_build_reproducible_utterance_extents_and_reference_labels(tmp_path, source):
    manifest = cn.prepare(source, tmp_path / "first")
    assert manifest.read_bytes() == cn.prepare(source, tmp_path / "second").read_bytes()
    first, second = load_samples(manifest)
    assert [first["split"], second["split"]] == ["tune", "holdout"]
    assert first["reference_text"] == "张伟介绍 张伟说云服务"
    assert first["reference_spans"][1]["start"] == 1
    assert first["reference_spans"][1]["end"] == first["duration_seconds"] == 3
    assert [e["kind"] for e in first["entities"]] == ["name", "technical"]
    assert second["entities"] == [{"term": "功夫", "kind": "homophone", "confusions": ["工夫"]}]
    for sample in (first, second):
        assert sample["sha256"] == hashlib.sha256(sample["resolved_path"].read_bytes()).hexdigest()
    assert [first["path"], second["path"]] == ["cn-first.wav", "cn-second.wav"]
    with pytest.raises(FileExistsError):
        cn.prepare(source, manifest.parent)


@pytest.mark.parametrize("failure", ["speaker", "audio", "annotation", "confusion", "distractor"])
def test_invalid_inputs_cannot_publish_partial_corpus(tmp_path, source, monkeypatch, failure):
    if failure == "speaker":
        monkeypatch.setattr(cn, "HOLDOUT", (replace(cn.HOLDOUT[0], ids=("S1001W0001",)),))
    elif failure == "audio":
        path = next(source.rglob("*.wav"))
        path.write_bytes(path.read_bytes()[:-2])
    elif failure == "annotation":
        path = next(source.rglob("*.txt"))
        path.write_text(path.read_text(encoding="utf8").replace("介绍", "谈论"), encoding="utf8")
    elif failure == "confusion":
        monkeypatch.setattr(cn, "TUNE", (replace(cn.TUNE[0], names=(("张伟", "云服务"),)),))
    else:
        monkeypatch.setattr(cn, "TUNE", (replace(cn.TUNE[0], distractors=("张伟",)),))
    output = tmp_path / "new"
    with pytest.raises(ValueError):
        cn.prepare(source, output)
    assert not output.exists()


def test_shared_project_uses_only_predeclared_terms(tmp_path, source):
    from tests.benchmark.prepare_project_glossary import prepare
    manifest = cn.prepare(source, tmp_path / "base")
    target = tmp_path / "shared"
    first, second = load_samples(prepare(manifest, target))
    assert first["glossary"] == second["glossary"] == sorted(["足球", "张伟", "港口"])
    assert "功夫" not in second["glossary"]
    assert first["distractors"] == sorted(["足球", "港口"])
    assert second["distractors"] == second["glossary"]
    with pytest.raises(FileExistsError):
        prepare(manifest, target)
