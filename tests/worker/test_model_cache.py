"""Deterministic lifecycle checks, including callbacks already past cancel()."""

from types import SimpleNamespace

import pytest

from whisper_subtitle.domain.execution import HardwareInfo
from whisper_subtitle.worker.model_cache import ModelCache


class ManualTimer:
    def __init__(self, interval, function, args=()):
        self.function = function
        self.args = args
        self.cancelled = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True

    def fire(self):
        # Simulate a callback that entered before cancellation and was waiting
        # for the cache lock: it still runs even after cancel() returns.
        self.function(*self.args)


@pytest.mark.parametrize("replacement", ["qwen3-asr-1.7b", "qwen3-asr-0.6b"])
def test_cancelled_timer_cannot_release_reused_or_replaced_model(monkeypatch, replacement):
    monkeypatch.setattr("whisper_subtitle.worker.model_cache.threading.Timer", ManualTimer)
    closed = []
    cache = ModelCache(
        lambda event: None,
        runtime_configurer=lambda: None,
        hardware_detector=lambda: HardwareInfo("cpu", "float32", False, None, None, 4),
        engine_loader=lambda h, loc, model: SimpleNamespace(close=lambda: closed.append(model)),
    )
    try:
        cache.load("qwen3-asr-1.7b")
        stale = cache._timer
        with cache.acquire(replacement):
            stale.fire()
            assert cache.loaded
        current = cache._timer
        assert stale.cancelled
        assert current is not stale
        stale.fire()
        assert cache.loaded
        assert cache.model_id == replacement
        assert cache._timer is current
        current.fire()
        assert not cache.loaded
        assert closed == (["qwen3-asr-1.7b"] if replacement == "qwen3-asr-1.7b"
                          else ["qwen3-asr-1.7b", replacement])
    finally:
        cache.close()


@pytest.mark.parametrize("reason", ["same", "model_path", "device", "txt", "hardware", "location", "dtype"])
def test_only_matching_subtitle_job_reuses_an_idle_companion(monkeypatch, tmp_path, reason):
    from tests.test_qwen_engine import make_engine

    monkeypatch.setattr("whisper_subtitle.worker.model_cache.threading.Timer", ManualTimer)
    companion = tmp_path / "alignment"
    location = SimpleNamespace(find_model=lambda _: companion)
    settings = HardwareInfo("cpu", "float32", False, None, None, 4)
    engines = []

    def load(hw, loc, name):
        engine, _ = make_engine()
        engine.location, engine.model_name, engine.hardware = loc, name, hw
        engines.append(engine)
        return engine

    cache = ModelCache(lambda event: None, runtime_configurer=lambda: location,
                       hardware_detector=lambda: settings, engine_loader=load)
    try:
        cache.load("qwen3-asr-1.7b")
        first = engines[-1]
        first._aligner_path = str(companion)
        first._aligner_processor = processor = object()
        first._aligner = aligner = SimpleNamespace(device="cpu", dtype="float32")
        if reason == "model_path":
            companion = tmp_path / "other"
        elif reason == "device":
            aligner.device = "cuda"
        elif reason == "hardware":
            settings = HardwareInfo("cpu", "float32", False, None, None, 8)
        elif reason == "location":
            location = SimpleNamespace(find_model=lambda _: companion)
        elif reason == "dtype":
            aligner.dtype = "float16"
        with cache.acquire("qwen3-asr-0.6b", needs_alignment=reason != "txt") as (second, _):
            assert first._model is first._aligner is None
            if reason == "same":
                assert second._aligner is aligner
                assert second._aligner_processor is processor
            else:
                assert second._aligner is second._aligner_processor is None
        assert cache.unload()
        assert second._aligner is second._model is None
    finally:
        cache.close()
