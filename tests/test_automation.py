"""No device, model weights or user files required."""

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from whisper_subtitle import cli
from whisper_subtitle.automation.batch import Batch, Session
from whisper_subtitle.automation.planning import Request, local, valid_output


class Cache:
    def __init__(self):
        self.calls = []
        self.hook = lambda path: None

    def validate(self, model):
        return None

    @contextmanager
    def acquire(self, *args, **kwargs):
        yield self, None

    def close(self):
        pass

    def transcribe(self, source, **kwargs):
        self.calls.append(Path(source))
        self.hook(Path(source))
        if "bad" in Path(source).name:
            raise ValueError("unreadable")
        segment = SimpleNamespace(start=0, end=1, text="Hello.")
        return iter([segment]), SimpleNamespace(duration=1, language="en", language_probability=1)


@pytest.fixture
def case(tmp_path):
    root = tmp_path / "输入"
    for sub in ("甲", "乙"):
        (root / sub).mkdir(parents=True)
        (root / sub / "01.mp4").touch()
    return (Request((root,), tmp_path / "结果", ("txt", "md"), True, "skip"),
            Session(tmp_path / "db", Cache()))


def test_preview_and_partial_skip(case, tmp_path):
    req, session = case
    assert session.run(Batch(req), dry=True).status == "preview"
    assert not req.output.exists() and not (tmp_path / "db").exists()
    old = req.output / "乙/01.txt"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old")
    result = session.run(Batch(req))
    assert result.summary()["counts"] == {"success": 2}
    assert old.read_bytes() == b"old"
    assert len(list(req.output.rglob("*.md"))) == 2
    assert not list(req.root.rglob("*.txt"))
    assert session.run(Batch(req)).summary()["counts"] == {"skipped": 2}
    assert len(session.cache.calls) == 2
    old.write_bytes(b"\xff")
    assert session.run(Batch(req)).items[0].status == "conflict"


def test_same_stem_and_paired_rename(case):
    req, session = case
    (req.root / "乙/01.mp3").touch()
    assert session.run(Batch(req)).summary()["counts"]["conflict"] == 2
    renamed = session.run(Batch(replace(req, policy="auto_rename")))
    assert renamed.status == "completed"
    for item in renamed.items:
        assert len({Path(p).stem for p in item.outputs.values()}) == 1


def test_interruption_resume_and_invalidation(case):
    req, session = case

    def interrupt(path):
        if len(session.cache.calls) == 2:
            raise KeyboardInterrupt()

    session.cache.hook = interrupt
    original = session.run(Batch(req))
    assert original.status == "cancelled"
    resumed = session.run(Batch(req), resume=True)
    assert resumed.id == original.id
    assert resumed.summary()["counts"] == {"skipped": 1, "success": 1}
    assert len(session.cache.calls) == 3
    assert session.run(Batch(replace(req, preset="cn2")), resume=True).error
    session.cache.calls[0].write_bytes(b"new")
    assert session.run(Batch(req), resume=True).items[0].status == "conflict"


def test_concurrent_claims_and_unexpected_disk_file(case):
    req, session = case
    target = req.output / "乙/01.md"
    competing = []

    def race(path):
        if not competing:
            competing.append(Session(session.state, Cache()).run(Batch(replace(req, policy="overwrite"))))
            target.write_bytes(b"keep")

    session.cache.hook = race
    result = session.run(Batch(req))
    assert competing[0].summary()["counts"] == {"conflict": 2}
    assert result.summary()["counts"] == {"failed": 1, "success": 1}
    assert target.read_bytes() == b"keep"


def test_srt_and_paths(tmp_path):
    path = tmp_path / "x.srt"
    path.write_text("1\n00:00:00,000 --> 00:00:01,000\n正文\n", encoding="utf8")
    assert valid_output(path)
    path.write_text("1\n00:00:00,000 --> 00:00:01,000\n")
    assert not valid_output(path)
    for denied in (Path("x"), tmp_path / ".." / "x", tmp_path.parent / "x"):
        with pytest.raises(ValueError):
            local(denied, tmp_path)


@pytest.mark.parametrize("extra", [
    ["--format", "md,md"], ["--format", "json"], ["--preserve-tree"],
    ["--skip-existing", "--on-conflict", "overwrite"], ["--desktop", "--dry-run"],
])
def test_invalid_options(case, extra):
    with pytest.raises(SystemExit) as exc:
        cli.main(["transcribe", str(case[0].root), *extra])
    assert exc.value.code == 2


def test_watch_stability_restart_retry_and_output_exclusion(case):
    from whisper_subtitle.automation.watch import Watcher

    req, session = case
    req = replace(req, output=req.root / "out")
    now = [0]
    watcher = Watcher(req, session, 2, clock=lambda: now[0])
    with pytest.raises(ValueError):
        Watcher(req, session, 2)
    path = req.root / "乙/01.mp4"
    path.write_bytes(b"first")
    (req.root / "甲/01.mp4").write_bytes(b"ok")
    assert watcher.tick() is None
    now[0] = 2
    path.write_bytes(b"still copying")
    assert watcher.tick().summary()["counts"] == {"success": 1}
    assert watcher.tick() is None
    now[0] = 4
    assert watcher.tick().summary()["counts"] == {"success": 1}
    watcher.close()
    (req.output / "loop.wav").write_bytes(b"media")
    (req.root / "temp.part.mp4").write_bytes(b"temp")
    (req.root / "bad.wav").write_bytes(b"bad")
    watcher = Watcher(req, session, 2, clock=lambda: now[0])
    assert watcher.tick() is None
    for attempt in (1, 2):
        now[0] += 2
        result = watcher.tick()
        assert result.summary()["counts"] == {"failed": 1}
        assert result.items[0].attempts == attempt
        assert watcher.tick() is None
    watcher.close()
    assert len(session.cache.calls) == 4


def test_watch_history_uses_profile_and_preserves_older_jobs(case):
    from whisper_subtitle.automation.console import options
    from whisper_subtitle.automation.watch import Watcher

    request, session = case
    args = ["watch", str(request.root), "-o", str(request.output),
            "--format", "txt,md", "--preserve-tree", "--skip-existing"]
    assert session.run(Batch(request, "watch")).summary()["counts"] == {"success": 2}
    for profile in ("standard", "smart", "precision"):
        parsed = cli._build_parser().parse_args([*args, "--recognition-profile", profile])
        current = options(parsed)
        assert current.profile.recognition_profile == profile
        watcher = Watcher(current, session, stable=2)
        try:
            if profile == "standard":
                assert len(watcher.finished) == len(watcher.history) == 2
            else:
                assert not watcher.finished and not watcher.history
        finally:
            watcher.close()


def test_commit_before_ledger_ack_reconciles_without_inference(case, monkeypatch):
    from whisper_subtitle.automation.journal import Journal

    req, session = case
    original = Journal.save

    def crash_once(self, job, item):
        if len(item.outputs) == 2:
            monkeypatch.setattr(Journal, "save", original)
            raise SystemExit(99)
        original(self, job, item)

    monkeypatch.setattr(Journal, "save", crash_once)
    with pytest.raises(SystemExit):
        session.run(Batch(req))
    resumed = session.run(Batch(req), resume=True)
    assert resumed.summary()["counts"] == {"skipped": 1, "success": 1}
    assert len(session.cache.calls) == 2


def test_partial_disk_error_preserves_commit_and_retries_missing_only(case, monkeypatch):
    from whisper_subtitle.automation import batch

    req, session = case
    write = batch.atomic_write_text

    def fail_md(path, *args, **kwargs):
        if path.suffix == ".md":
            raise OSError("disk full")
        return write(path, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(batch, "atomic_write_text", fail_md)
        failed = session.run(Batch(req))
    assert failed.summary()["counts"] == {"failed": 2}
    assert all("disk full" in item.reason and set(item.outputs) == {"txt"} for item in failed.items)
    times = {p: p.stat().st_mtime_ns for p in req.output.rglob("*.txt")}
    assert session.run(Batch(req), resume=True).status == "completed"
    assert times and all(p.stat().st_mtime_ns == t for p, t in times.items())


def test_overwrite_cannot_replace_late_change(case):
    req, session = case
    target = req.output / "乙/01.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old")
    session.cache.hook = lambda path: target.write_bytes(b"concurrent")
    result = session.run(Batch(replace(req, policy="overwrite")))
    assert result.summary()["counts"] == {"failed": 1, "success": 1}
    assert target.read_bytes() == b"concurrent"


def test_removed_input_directory_cannot_expand_to_its_parent(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    (tmp_path / "private.wav").touch()
    req = Request((root,), tmp_path / "output")
    root.rmdir()
    with pytest.raises(OSError):
        list(req.files())


def test_changed_result_cannot_be_read_or_skipped(case):
    from whisper_subtitle.automation.server import Server

    req, session = case
    server = Server(SimpleNamespace(input_root=req.root, output_root=req.output,
                                    allow_text=True, timeout=3), session)
    try:
        result = session.run(Batch(req))
        assert server.read(result, 0, "md", 0, 2)["next"] == 2
        Path(result.items[0].outputs["md"]).write_bytes(b"changed")
        with pytest.raises(ValueError):
            server.read(result, 0, "md", 0, 2)
        assert session.run(Batch(req), resume=True).items[0].status == "conflict"
    finally:
        server.close()


def test_watch_cancelled_requires_explicit_resume(case):
    from whisper_subtitle.automation.watch import Watcher

    req, session = case
    now = [0]

    def cancel(path):
        raise KeyboardInterrupt()

    for source in req.files():
        source.write_bytes(b"ok")
    session.cache.hook = cancel
    watcher = Watcher(req, session, 1, clock=lambda: now[0])
    assert watcher.tick() is None
    now[0] += 1
    assert watcher.tick().status == "cancelled"
    watcher.close()
    session.cache.hook = lambda path: None
    for resume in (False, True):
        watcher = Watcher(req, session, 1, resume=resume, clock=lambda: now[0])
        assert watcher.tick() is None
        now[0] += 1
        result = watcher.tick()
        assert (result.status == "completed") if resume else result is None
        watcher.close()


@pytest.mark.parametrize("timeout", [False, True])
def test_server_running_cancel_or_timeout_stops_before_commit(case, timeout):
    from threading import Event
    from whisper_subtitle.automation.server import Server

    req, session = case
    entered, release = Event(), Event()

    def hold(path):
        entered.set()
        assert release.wait(10)

    session.cache.hook = hold
    server = Server(SimpleNamespace(input_root=req.root, output_root=req.output,
                                    allow_text=False, timeout=1 if timeout else 30), session)
    try:
        batch = server.get(server.submit(req, "key")["task_id"])
        assert entered.wait(5)
        assert batch.status == "running"
        if timeout:
            assert batch.stop.wait(5)
        else:
            assert server.cancel(batch)["cancel_requested"]
        release.set()
    finally:
        release.set()
        server.close()
    assert batch.status == "cancelled"
    assert not list(req.output.rglob("*.md"))
    assert not server.worker.is_alive()


def test_linked_input_is_never_followed(case, tmp_path):
    req, session = case
    private = tmp_path / "elsewhere"
    private.mkdir()
    (private / "private.wav").touch()
    try:
        (req.root / "alias").symlink_to(private, target_is_directory=True)
    except OSError as exc:
        pytest.skip(str(exc))
    preview = session.run(Batch(req), dry=True)
    assert preview.status == "failed" and not preview.items
    assert not req.output.exists()
