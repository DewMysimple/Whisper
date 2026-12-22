"""Bounded lookahead contracts, using CPU decoders and a simulated engine."""

from contextlib import contextmanager
from pathlib import Path
from threading import Event, current_thread
from time import monotonic, sleep
from types import SimpleNamespace
import wave

import pytest

from whisper_subtitle.application.transcribe import TranscriptionService
from whisper_subtitle.automation.batch import Batch, Session
from whisper_subtitle.automation.planning import Request
from whisper_subtitle.domain.contracts import TranscriptionRequest
from whisper_subtitle.domain.transcription import TranscriptionCancelled
from whisper_subtitle.infrastructure import audio_chunks, audio_prefetch
from whisper_subtitle.infrastructure.audio_chunks import decode_media
from whisper_subtitle.infrastructure.audio_prefetch import current_prefetch, prefetch_audio


CUDA = SimpleNamespace(device="cuda")


def _files(root, count):
    paths = [root / f"{n}.wav" for n in range(count)]
    for n, path in enumerate(paths):
        with wave.open(str(path), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(16000)
            stream.writeframes(bytes((n, 0)) * 1600)
    return paths


class _Engine:
    def __init__(self, device="cuda", on_inference=None):
        self.hardware = SimpleNamespace(device=device)
        self.calls = []
        self.on_inference = on_inference

    def transcribe(self, source, **options):
        audio = decode_media(source)
        self.calls.append((Path(source), len(audio), audio[0]))
        if self.on_inference:
            self.on_inference(Path(source))
        return iter([SimpleNamespace(start=0.0, end=0.1, text="hello.")]), SimpleNamespace(
            language="en", duration=0.1
        )


def test_batch_overlaps_one_decode_and_reports_wait_without_duplicate_outputs(tmp_path, monkeypatch):
    paths = _files(tmp_path, 3)
    decoder = audio_chunks._decode_pcm
    calls, outputs, timing = [], [], []
    started = [Event() for _ in paths]
    foreground = current_thread()

    def decode(path, **options):
        calls.append((Path(path), current_thread(), options.get("max_seconds")))
        started[paths.index(Path(path))].set()
        return decoder(path, **options)

    def inference(path):
        if path == paths[0]:
            assert started[1].wait(3)
            assert not started[2].is_set()

    def write(path, text):
        outputs.append((path, text, current_thread()))
        return path

    monkeypatch.setattr(audio_chunks, "_decode_pcm", decode)
    engine = _Engine(on_inference=inference)
    service = TranscriptionService(output_writer=write, timing=timing.append)
    result = service.run(TranscriptionRequest(tmp_path, "en_v1"), engine=engine)
    assert result.success_count == 3
    assert [path for path, _, _ in calls] == paths
    assert calls[0][1:] == (foreground, None)
    assert calls[1][1] is calls[2][1] and calls[1][1] is not foreground
    assert all(c[2] == audio_prefetch.MAX_PREFETCH_SECONDS for c in calls[1:])
    assert not calls[1][1].is_alive()
    assert engine.calls == [(path, 1600, n / 32768) for n, path in enumerate(paths)]
    assert outputs == [(tmp_path / "Text" / f"{n}.txt", "Hello.\n", foreground) for n in range(3)]
    assert [record["audio_prefetch_hit"] for record in timing] == [False, True, True]
    assert all(record["audio_prefetch_seconds"] > 0 for record in timing[1:])
    assert all(record["audio_prefetch_wait_seconds"] >= 0 for record in timing)
    assert current_prefetch.get() is None


@pytest.mark.parametrize(("device", "count"), [("cpu", 3), ("cuda", 1)])
def test_serial_batches_never_create_a_pool(device, count, tmp_path, monkeypatch):
    _files(tmp_path, count)
    monkeypatch.setattr(audio_prefetch, "ThreadPoolExecutor", lambda **kw: pytest.fail("unexpected thread"))
    timing = []
    result = TranscriptionService(timing=timing.append).run(
        TranscriptionRequest(tmp_path, "en_v1"), engine=_Engine(device)
    )
    assert result.success_count == count
    assert all("audio_prefetch_hit" not in record for record in timing)


def test_size_limit_falls_back_to_complete_audio(tmp_path, monkeypatch):
    paths = _files(tmp_path, 2)
    monkeypatch.setattr(audio_prefetch, "MAX_PREFETCH_SECONDS", 0.01)
    engine, timing = _Engine(), []
    result = TranscriptionService(timing=timing.append).run(
        TranscriptionRequest(tmp_path, "en_v1"), engine=engine
    )
    assert result.success_count == 2
    assert engine.calls[-1] == (paths[1], 1600, 1 / 32768)
    assert not timing[1]["audio_prefetch_hit"]


def test_actual_pcm_limit_stops_unknown_duration_before_reading_more_packets(tmp_path, monkeypatch):
    import av

    source = _files(tmp_path, 1)[0]
    original_open = av.open

    @contextmanager
    def unknown_duration(*args, **kwargs):
        with original_open(*args, **kwargs) as real:
            def packets(**streams):
                yield next(real.demux(**streams))
                pytest.fail("decode continued beyond the PCM budget")

            yield SimpleNamespace(
                streams=SimpleNamespace(audio=[SimpleNamespace(duration=None)]),
                demux=packets,
            )

    monkeypatch.setattr(av, "open", unknown_duration)
    assert audio_chunks._decode_pcm(str(source), max_seconds=0.001) is None


def test_speculative_failure_does_not_fail_the_previous_file_or_write_failed_file(tmp_path):
    paths = _files(tmp_path, 3)
    paths[1].write_bytes(b"invalid")
    result = TranscriptionService().run(TranscriptionRequest(tmp_path, "en_v1"), engine=_Engine())
    assert [item.success for item in result.results] == [True, False, True]
    assert sorted(p.name for p in (tmp_path / "Text").glob("*.txt")) == ["0.txt", "2.txt"]


def test_changed_or_skipped_inputs_cannot_reuse_stale_audio(tmp_path, monkeypatch):
    paths = _files(tmp_path, 4)
    ready = Event()

    def read(path, **options):
        data = Path(path).read_bytes()
        if options.get("max_seconds"):
            ready.set()
        return data

    monkeypatch.setattr(audio_chunks, "_decode_pcm", read)
    with prefetch_audio(paths, hardware=lambda: CUDA, cancelled=lambda: False):
        decode_media(str(paths[0]))
        assert ready.wait(3)
        paths[1].write_bytes(b"new")
        assert decode_media(str(paths[1])) == b"new"
        # File 2 failed output preparation before the decoder was called.
        assert decode_media(str(paths[3])) == paths[3].read_bytes()


def test_nested_single_file_preserves_outer_decode_and_transient_errors_retry(tmp_path, monkeypatch):
    paths = _files(tmp_path, 3)
    calls = []

    def decode(path, **options):
        background = options.get("max_seconds") is not None
        calls.append((Path(path), background))
        if Path(path) == paths[2] and background:
            raise OSError("transient read error")
        return b"background" if background else b"foreground"

    monkeypatch.setattr(audio_chunks, "_decode_pcm", decode)
    with prefetch_audio(paths, hardware=lambda: CUDA, cancelled=lambda: False):
        assert decode_media(str(paths[0])) == b"foreground"
        with prefetch_audio(paths[1:2], hardware=lambda: CUDA, cancelled=lambda: False):
            assert decode_media(str(paths[1])) == b"foreground"
        assert decode_media(str(paths[1])) == b"background"
        assert decode_media(str(paths[2])) == b"foreground"
    assert calls[-2:] == [(paths[2], True), (paths[2], False)]


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_and_early_exit_join_an_active_decoder(tmp_path, monkeypatch, cancel):
    paths = _files(tmp_path, 2)
    started, stop, stopped = Event(), Event(), Event()

    def decode(path, *, cancelled, max_seconds=None):
        if max_seconds is None:
            return b"first"
        started.set()
        deadline = monotonic() + 3
        while not cancelled() and monotonic() < deadline:
            sleep(0.005)
        if cancelled():
            stopped.set()
        raise TranscriptionCancelled()

    monkeypatch.setattr(audio_chunks, "_decode_pcm", decode)
    with prefetch_audio(paths, hardware=lambda: CUDA, cancelled=stop.is_set):
        assert decode_media(str(paths[0])) == b"first"
        assert started.wait(3)
        if cancel:
            stop.set()
            with pytest.raises(TranscriptionCancelled):
                decode_media(str(paths[1]))
    assert stopped.is_set()
    assert current_prefetch.get() is None


def test_automation_only_prefetches_pending_sources_with_a_valid_stamp(tmp_path, monkeypatch):
    paths = _files(tmp_path, 3)
    request = Request(tuple(paths), tmp_path / "out", policy="skip")
    request.output.mkdir()
    (request.output / "1.txt").write_text("old", encoding="utf8")
    calls = []
    decoder = audio_chunks._decode_pcm

    def decode(path, **options):
        calls.append((Path(path), options.get("max_seconds") is not None))
        return decoder(path, **options)

    class Cache:
        def validate(self, model):
            return CUDA

        @contextmanager
        def acquire(self, *args, **kwargs):
            yield engine, CUDA

    monkeypatch.setattr(audio_chunks, "_decode_pcm", decode)
    engine = _Engine()
    batch = Session(tmp_path / "db", Cache()).run(Batch(request))
    assert batch.summary()["counts"] == {"success": 2, "skipped": 1}
    assert calls == [(paths[0], False), (paths[2], True)]
    assert (request.output / "1.txt").read_text(encoding="utf8") == "old"
