"""One serial, in-process Worker per automation session."""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event
from time import monotonic
from uuid import uuid4

from ..application.transcribe import TranscriptionService
from ..domain.contracts import TranscriptionRequest
from ..domain.transcription import TranscriptionCancelled
from ..infrastructure.audio_prefetch import prefetch_audio
from ..infrastructure.output_store import atomic_write_text
from ..protocol import EventCode
from ..worker.media_inspector import ProbeProcess
from ..worker.model_cache import ModelCache
from .journal import Journal
from .planning import Item, Request, choose, digest, fingerprint, key, local


@dataclass
class Batch:
    request: Request
    channel: str = "cli"
    parent: str | None = None
    id: str = field(default_factory=lambda: uuid4().hex)
    items: list[Item] = field(default_factory=list)
    status: str = "queued"
    error: str = ""
    current: str | None = None
    percent: float = 0
    stop: Event = field(default_factory=Event)
    started: float = field(default_factory=monotonic)
    elapsed: float | None = None
    load_seconds: float = 0
    loads: int = 0
    hardware: object | None = None
    cache_subtitles: bool = False

    def summary(self):
        counts = Counter(item.status for item in self.items)
        total = len(self.items)
        done = sum(counts[s] for s in ("success", "skipped", "failed", "conflict", "cancelled"))
        return {
            "version": 1, "task_id": self.id, "parent_id": self.parent, "status": self.status,
            "device": getattr(self.hardware, "device", None),
            "error": self.error, "total": total, "counts": dict(counts), "current": self.current,
            "progress": min(1, (done + self.percent / 100) / total) if total else None,
            "elapsed_seconds": self.elapsed if self.elapsed is not None else monotonic() - self.started,
            "eta_seconds": None, "model_loads": self.loads, "load_seconds": self.load_seconds,
            "duration_seconds": sum(i.duration or 0 for i in self.items),
            "unknown_duration": sum(i.duration is None for i in self.items),
            "inference_seconds": sum(i.inference_seconds for i in self.items),
        }

    def results(self, offset=0, limit=None):
        return {**self.summary(), "offset": offset,
                "files": [i.public() for i in self.items[offset:None if limit is None else offset + limit]]}


class Session:
    def __init__(self, state=None, cache=None):
        self.state = state
        self.loads = 0
        self.cache = cache or ModelCache(self._event)

    def _event(self, event):
        if event.event == EventCode.MODEL_READY:
            self.loads += 1

    def close(self):
        self.cache.close()

    def run(self, batch, *, dry=False, resume=False, progress=None, sources=None,
            history=None, stable=None):
        batch.status = "preparing"
        initial_loads = self.loads
        journal = None
        registered = False
        try:
            journal = Journal(self.state, readonly=dry)
            request = batch.request
            config = request.config()
            items = []
            root = request.root
            probe = ProbeProcess()
            try:
                for path in request.files(batch.stop.is_set) if sources is None else sources:
                    if batch.stop.is_set():
                        raise TranscriptionCancelled()
                    local(path, root)
                    item = Item(str(path), str(path.relative_to(root)), "")
                    try:
                        item.stamp = fingerprint(path)
                        if stable and stable[item.source][0] != item.stamp:
                            continue
                        if dry:
                            result = probe.probe(path, batch.stop.is_set)
                            item.duration = result.duration
                            if not result.readable:
                                item.reason = result.code or "媒体不可读"
                    except OSError as exc:
                        item.status, item.reason = "failed", str(exc)
                    items.append(item)
            finally:
                probe.close()
            if batch.stop.is_set():
                raise TranscriptionCancelled()
            if not items and not dry:
                raise ValueError("未找到支持的媒体")
            with journal.planning(dry):
                reserved, known = journal.snapshot(config, dry)
                if resume:
                    batch.id = journal.latest(config, batch.channel)
                previous = journal.items(batch.parent or batch.id) if resume or batch.parent else history or {}
                if resume and set(previous) != {i.source for i in items}:
                    raise ValueError("输入文件列表变化，请重新预演")
                for item in items:
                    if batch.stop.is_set():
                        raise TranscriptionCancelled()
                    if item.status == "failed":
                        continue
                    old = previous.get(item.source)
                    if history and old and old.stamp != item.stamp:
                        old = None
                    choose(request, item, reserved, known, old)
                    if old and old.stamp != item.stamp:
                        item.reason = "输入已变化，原结果失效。" + item.reason
                # Ambiguous stems have no safe owner, even if a disk file looks valid.
                targets = Counter(key(p) for item in items for p in item.targets.values())
                for item in items:
                    collisions = [p for p in item.targets.values() if targets[key(p)] > 1]
                    if collisions:
                        item.status, item.reason = "conflict", "批内同名，无法确定归属"
                        item.conflicts = list(dict.fromkeys(item.conflicts + collisions))
                        item.outputs.clear()
                batch.items = items
                if dry:
                    batch.status = "preview"
                    return batch
                journal.register(batch.id, config, items, batch.channel, batch.parent)
            registered = True
            batch.status = "running"
            pending = {Path(i.source): i.stamp for i in items if i.status == "pending"}
            with prefetch_audio(
                pending,
                hardware=lambda: batch.hardware,
                cancelled=batch.stop.is_set,
                allowed=lambda path: fingerprint(local(path, root)) == pending[path],
            ):
                for index, item in enumerate(items, 1):
                    if item.status != "pending":
                        continue
                    if batch.stop.is_set():
                        raise TranscriptionCancelled()
                    batch.current, item.status = item.source, "running"
                    item.attempts += 1
                    journal.save(batch.id, item)
                    try:
                        self._execute(batch, item, index, journal, config, progress)
                        item.status = "success"
                    except TranscriptionCancelled:
                        raise
                    except Exception as exc:
                        item.status = "failed"
                        item.reason = (type(exc).__name__ if batch.channel == "mcp" and not isinstance(exc, OSError)
                                       else (str(exc) or type(exc).__name__)[:500])
                    finally:
                        batch.percent, batch.current = 0, None
                    journal.save(batch.id, item)
            batch.status = ("failed" if any(i.status in ("failed", "conflict") for i in items)
                            else "completed")
        except (TranscriptionCancelled, KeyboardInterrupt):
            batch.status = "cancelled"
            batch.stop.set()
            for item in batch.items:
                if item.status in ("running", "pending"):
                    item.status = "cancelled"
                    if registered:
                        journal.save(batch.id, item)
        except Exception as exc:
            batch.status, batch.error = "failed", str(exc) or type(exc).__name__
        finally:
            batch.elapsed = monotonic() - batch.started
            batch.loads = self.loads - initial_loads
            try:
                if registered:
                    journal.finish(batch.id, batch.status)
            finally:
                if journal:
                    journal.close()
        return batch

    def _execute(self, batch, item, index, journal, config, progress):
        req = batch.request
        source = Path(item.source)

        def check_source():
            if batch.stop.is_set():
                raise TranscriptionCancelled()
            if fingerprint(local(source, req.root)) != item.stamp:
                raise OSError("媒体在处理期间已改变，请重新扫描")

        def write(path, content):
            local(path, req.output)
            fmt = path.suffix[1:]

            def publish(temp, destination):
                check_source()
                checksum = digest(temp)
                item.hashes[fmt] = checksum
                journal.intent(batch.id, item, path, checksum, config)
                local(destination, req.output)
                if fmt in item.replace:
                    if digest(destination) != item.replace[fmt]:
                        raise FileExistsError("覆盖前目标已改变")
                    os.replace(temp, destination)
                elif os.name == "nt":
                    os.rename(temp, destination)  # Windows rename refuses existing destinations.
                else:
                    os.link(temp, destination)
                    temp.unlink()

            result = atomic_write_text(path, content, publish=publish)
            item.outputs[fmt] = str(path)
            journal.save(batch.id, item)
            return result

        def emit(event):
            if event.media_progress_percent is not None:
                batch.percent = event.media_progress_percent
            if progress:
                progress(event)

        def timing(report):
            item.duration = report["media_seconds"]
            item.inference_seconds = report["inference_seconds"]

        check_source()
        remaining = item.remaining()
        for path in remaining.content_paths:
            local(path, req.output)
        start = monotonic()
        if batch.hardware is None:
            batch.hardware = self.cache.validate(req.model)
        with self.cache.acquire(req.model, hardware=batch.hardware, request_id=batch.id) as (engine, _):
            batch.load_seconds += monotonic() - start
            check_source()
            service = TranscriptionService(
                progress=emit, cancelled=batch.stop.is_set, output_writer=write, timing=timing,
                cache_subtitles=(batch.cache_subtitles and batch.channel == "cli"
                                 and remaining.primary_srt is not None),
            )
            preset = req.profile
            service.transcribe_file(
                TranscriptionRequest(source, preset.id, recognition_profile=preset.recognition_profile),
                engine, preset=preset, model_id=req.model,
                current=index, total=len(batch.items), output_plan=remaining,
                subtitle_options=asdict(req.subtitle_options) if req.subtitle_options else None,
            )
        for fmt, path in item.outputs.items():
            if digest(Path(path)) != item.hashes[fmt]:
                raise OSError("输出在处理期间已改变")
