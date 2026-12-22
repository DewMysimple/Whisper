"""Desktop Worker lookahead must not introduce a second model or writer."""

from pathlib import Path
from threading import Event, current_thread

from whisper_subtitle.infrastructure import audio_chunks
from whisper_subtitle.protocol import EventCode

from .test_runtime import FakeEngine, make_media, make_runtime, start_command, task_events


def test_worker_prefetches_within_one_model_lease_and_keeps_output_order(tmp_path, monkeypatch):
    files = [make_media(tmp_path, f"{n}.wav") for n in range(2)]
    events, loads, decoding = [], [], []
    ready = Event()

    def decode(source, **kwargs):
        path = Path(source)
        decoding.append((path, current_thread()))
        if path == files[1]:
            ready.set()
        return path.name

    class Engine(FakeEngine):
        def transcribe(self, media_path, **options):
            assert audio_chunks.decode_media(media_path) == Path(media_path).name
            if Path(media_path) == files[0]:
                assert ready.wait(3)
            return super().transcribe(media_path, **options)

    monkeypatch.setattr(audio_chunks, "_decode_pcm", decode)
    engine = Engine()
    runtime = make_runtime(events, engine, loads, ["queue"])
    try:
        runtime.handle_command(start_command("batch", *files))
        assert runtime.wait_until_idle()
    finally:
        assert runtime.close(timeout=3)
    assert len(loads) == 1
    assert [path for path, _ in engine.calls] == files
    assert [path for path, _ in decoding] == files
    assert decoding[0][1] is not decoding[1][1]
    assert not decoding[1][1].is_alive()
    completed = [event for event in task_events(events, "queue") if event.event == EventCode.TASK_COMPLETED]
    assert len(completed) == 1
    assert list(completed[0].data["outputs"]) == [
        str(tmp_path / "Text" / f"{n}.txt") for n in range(2)
    ]
