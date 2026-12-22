"""Per-user automation ledger. No transcript text or client-supplied state paths."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import psutil

from .planning import Item, key


def state_file():
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "WhisperSubtitle" / "automation.sqlite3"


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def profile(config, *, subtitle=False):
    fields = ("model", "model_path", "preset", "parameters")
    if subtitle and "subtitle_options" in config:
        fields += ("subtitle_options",)
    return encode({k: config[k] for k in fields})


def alive(pid, created):
    try:
        return psutil.Process(pid).create_time() == created
    except psutil.NoSuchProcess:
        return False
    except psutil.AccessDenied:
        return True


class Journal:
    def __init__(self, path=None, *, readonly=False):
        path = path or state_file()
        if readonly:
            self.db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) if path.exists() else None
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, config TEXT, parent TEXT, status TEXT, channel TEXT);
            CREATE TABLE IF NOT EXISTS items(
                job TEXT, source TEXT, data TEXT, PRIMARY KEY(job,source));
            CREATE TABLE IF NOT EXISTS claims(
                target TEXT PRIMARY KEY, job TEXT, pid INTEGER, created REAL);
            CREATE TABLE IF NOT EXISTS artifacts(
                target TEXT PRIMARY KEY, source TEXT, stamp TEXT, digest TEXT, profile TEXT);
        """)

    def close(self):
        if self.db:
            self.db.close()

    @contextmanager
    def planning(self, dry):
        if not self.db:
            yield
            return
        with self.db:
            if not dry:
                self.db.execute("BEGIN IMMEDIATE")
            yield

    def snapshot(self, config, dry):
        reserved, known = set(), {}
        if self.db:
            for pid, created in self.db.execute("SELECT DISTINCT pid,created FROM claims").fetchall():
                if alive(pid, created):
                    reserved.update(row[0] for row in self.db.execute(
                        "SELECT target FROM claims WHERE pid=? AND created=?", (pid, created)))
                elif not dry:
                    self.db.execute("DELETE FROM claims WHERE pid=? AND created=?", (pid, created))
            current = profile(config)
            current_srt = profile(config, subtitle=True)
            for path, source, stamp, checksum, saved in self.db.execute("SELECT * FROM artifacts"):
                expected = current_srt if path.endswith(".srt") else current
                known[path] = (source, stamp, checksum if saved == expected else None)
        return reserved, known

    def latest(self, config, channel):
        if self.db:
            row = self.db.execute(
                "SELECT id FROM jobs WHERE config=? AND channel=? AND parent IS NULL ORDER BY rowid DESC LIMIT 1",
                (encode(config), channel)).fetchone()
            if row:
                return row[0]
        raise ValueError("没有参数、模型和路径匹配的批次，请核对原命令")

    def watch_history(self, config, owner):
        """Hold one live watcher per input/output pair; recover abandoned leases."""
        lease = encode([config["inputs"], config["output"]]).casefold()
        with self.planning(False):
            reserved, _ = self.snapshot(config, False)
            if lease in reserved:
                raise ValueError("同一目录已有监听任务")
            self.db.execute("INSERT INTO claims VALUES (?,?,?,?)",
                            (lease, owner, os.getpid(), psutil.Process().create_time()))
        return {source: Item(**json.loads(data)) for source, data in self.db.execute(
            """SELECT source,data FROM items JOIN jobs ON items.job=jobs.id
               WHERE channel='watch' AND config=? ORDER BY jobs.rowid""", (encode(config),))}

    def items(self, job):
        if not self.db:
            return {}
        return {source: Item(**json.loads(data)) for source, data in self.db.execute(
            "SELECT source,data FROM items WHERE job=? ORDER BY rowid", (job,))}

    def register(self, job, config, items, channel, parent):
        if self.db.execute("SELECT 1 FROM claims WHERE job=?", (job,)).fetchone():
            raise ValueError("原任务仍在运行")
        self.db.execute("INSERT OR REPLACE INTO jobs VALUES (?,?,?,?,?)",
                        (job, encode(config), parent, "running", channel))
        created = psutil.Process().create_time()
        for item in items:
            self._save(job, item)
            if item.status == "pending":
                self.db.executemany("INSERT INTO claims VALUES (?,?,?,?)",
                                    [(key(p), job, os.getpid(), created) for p in item.targets.values()])

    def _save(self, job, item):
        self.db.execute("INSERT OR REPLACE INTO items VALUES (?,?,?)",
                        (job, item.source, encode(vars(item))))

    def save(self, job, item):
        with self.db:
            self._save(job, item)

    def intent(self, job, item, path, checksum, config):
        # Commit the expected digest *before* the rename. Recovery trusts it only
        # when the published bytes and the input/configuration still match.
        with self.db:
            if not self.db.execute("SELECT 1 FROM claims WHERE job=? AND target=?",
                                   (job, key(path))).fetchone():
                raise FileExistsError("预留已失效")
            saved = profile(config, subtitle=path.suffix.lower() == ".srt")
            self.db.execute("INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?,?)",
                            (key(path), item.source, item.stamp, checksum, saved))
            self._save(job, item)

    def finish(self, job, status):
        with self.db:
            self.db.execute("DELETE FROM claims WHERE job=?", (job,))
            self.db.execute("UPDATE jobs SET status=? WHERE id=?", (status, job))
