import pytest

from tests.benchmark import run_calibration_grid as grid
from whisper_subtitle.infrastructure import qwen_engine


def samples(split="tune"):
    return {"a": ({"id": "a", "glossary": ["图形学", "声卡"], "split": split}, "file")}


def plan():
    return {"glossary": {"ids": ["a"], "variants": {"five": {"hint_count": 5}}}}


def test_vocabulary_size_adds_only_decoys():
    jobs = list(grid.jobs(plan(), samples()))
    assert jobs[0][2] == "default" and jobs[0][-1] == {}
    assert jobs[1][-1]["hotwords"].splitlines() == [
        "图形学", "声卡", "旁路节点000", "旁路节点001", "旁路节点002",
    ]
    with pytest.raises(ValueError):
        grid.term_options(samples()["a"][0], 1)


def test_split_is_locked_and_single_candidate_only():
    with pytest.raises(ValueError):
        list(grid.jobs(plan(), samples("holdout")))
    assert len(list(grid.jobs(plan(), samples("holdout"), True))) == 2
    invalid = plan()
    invalid["glossary"]["variants"]["extra"] = {"hint_count": 8}
    with pytest.raises(ValueError):
        list(grid.jobs(invalid, samples("holdout"), True))
    with pytest.raises(ValueError):
        list(grid.jobs(plan(), samples(), True))
    with pytest.raises(ValueError):
        list(grid.jobs({"../unsafe": plan()["glossary"]}, samples()))


def test_overlap_patch_is_local_and_unwinds_on_error(monkeypatch):
    def fake(audio, **kwargs):
        return kwargs
    monkeypatch.setattr(qwen_engine, "speech_windows", fake)
    with pytest.raises(RuntimeError):
        with grid.overlap_trial(120):
            assert qwen_engine.speech_windows([], overlap_ms=240) == {"overlap_ms": 120}
            raise RuntimeError
    assert qwen_engine.speech_windows is fake
    with pytest.raises(ValueError), grid.overlap_trial(900):
        pass


@pytest.mark.parametrize("factory", [grid.grid, grid.vad_grid])
def test_grid_conditions_use_only_supported_overrides(factory):
    mapping = factory()
    for spec in mapping.values():
        assert spec["ids"] and len(spec["ids"]) == len(set(spec["ids"]))
        for params in spec["variants"].values():
            override = dict(params)
            if "hint_count" in override:
                override.update(grid.term_options(samples()["a"][0], override.pop("hint_count")))
            with grid.overlap_trial(override.pop("overlap_ms", None)):
                grid.cal.perf.derive_preset("cn", override)
