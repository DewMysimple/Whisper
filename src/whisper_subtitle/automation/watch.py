"""Foreground polling with stable-file admission and persistent restart handling."""

import json
import math
import os
import sys
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from ..paths import MODEL_DIR_ENV
from ..presentation.console import progress_event_payload
from .batch import Batch, Session
from .console import options
from .journal import Journal
from .planning import digest, fingerprint, local


class Watcher:
    def __init__(self, request, session, stable, resume=False, clock=monotonic):
        self.request = request
        self.session = session
        self.stable = stable
        self.clock = clock
        self.seen = {}
        self.finished = {}
        self.owner = uuid4().hex
        self.db = Journal(session.state)
        try:
            self.history = self.db.watch_history(request.config(), self.owner)
            for path, item in self.history.items():
                if ((item.status == "cancelled" and not resume) or item.status == "conflict"
                        or (item.status == "failed" and item.attempts >= 2)
                        or (item.status in ("skipped", "success") and self._intact(item))):
                    self.finished[path] = item.stamp
        except BaseException:
            self.close()
            raise

    def _intact(self, item):
        try:
            return len(item.outputs) == len(self.request.formats) and all(
                digest(local(Path(p), self.request.output)) == item.hashes[fmt]
                for fmt, p in item.outputs.items())
        except OSError:
            return False

    def close(self):
        self.db.finish(self.owner, "stopped")
        self.db.close()

    def tick(self, progress=None):
        current = {}
        ready = []
        now = self.clock()
        for path in self.request.files():
            name = str(path)
            try:
                stamp = fingerprint(path)
                if self.finished.get(name) == stamp:
                    continue
                last, since = self.seen.get(name, (stamp, now))
                current[name] = (stamp, since if last == stamp else now)
                if now - current[name][1] < self.stable or len(ready) >= 32:
                    continue
                with path.open("rb") as stream:
                    stream.read(1)
                    if fingerprint(path) == stamp:
                        ready.append(path)
            except OSError:
                current.pop(name, None)  # Locked or renamed; require a fresh stable window.
        self.seen = current
        if not ready:
            return None
        batch = self.session.run(Batch(self.request, "watch"), sources=ready, stable=current,
                                 history=self.history, progress=progress)
        for item in batch.items:
            self.history[item.source] = item
            if item.status != "failed" or item.attempts >= 2:
                self.finished[item.source] = item.stamp
            self.seen.pop(item.source, None)
        return batch


def watch(args):
    if not args.output or not Path(args.input).is_dir():
        raise ValueError("watch 需要输入目录和 --output")
    if not all(math.isfinite(v) and v > 0 for v in (args.stable_seconds, args.interval)):
        raise ValueError("稳定时间和轮询间隔必须是有限正数")
    if args.model_dir:
        os.environ[MODEL_DIR_ENV] = args.model_dir
    request = options(args)
    session = Session()
    watcher = Watcher(request, session, args.stable_seconds, args.resume)

    def progress(event):
        print(json.dumps(progress_event_payload(event), ensure_ascii=False)
              if args.progress == "jsonl" else event.message, flush=True)

    try:
        while True:
            try:
                batch = watcher.tick(progress)
                if batch:
                    print(json.dumps(batch.results(), ensure_ascii=False),
                          file=sys.stderr if args.progress == "jsonl" else sys.stdout, flush=True)
                    if batch.stop.is_set():
                        return 130
            except OSError as exc:
                print(str(exc), file=sys.stderr, flush=True)
            sleep(args.interval)
    except KeyboardInterrupt:
        return 130
    finally:
        watcher.close()
        session.close()
