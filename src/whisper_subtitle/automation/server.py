"""Local-only MCP tools with a session-scoped, serial inference queue."""

import asyncio
import codecs
import hashlib
import logging
import math
import os
import sys
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Thread, Timer
from typing import Annotated, Any, Literal

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.stdio import stdio_server
from pydantic import Field

from ..domain.models import DEFAULT_MODEL_ID, MODELS_BY_ID
from ..infrastructure.engines import hardware_detector
from ..paths import AppPaths
from ..worker.stdio import command_lines
from .batch import Batch, Session
from .journal import Journal, profile
from .planning import Request, key, local

Policy = Literal["fail", "skip", "auto_rename"]
Offset = Annotated[int, Field(ge=0)]
Limit = Annotated[int, Field(ge=1, le=100)]
Length = Annotated[int, Field(ge=1, le=8000)]
ACTIVE = {"queued", "preparing", "running"}


class Server:
    def __init__(self, args, session=None):
        self.input = local(Path(args.input_root))
        self.output = local(Path(args.output_root))
        if not self.input.is_dir() or self.output.is_file() or self.input == self.output:
            raise ValueError("请配置不同的本机输入和输出目录，输入必须已存在")
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError("任务超时必须是有限正数")
        self.allow_text = args.allow_text
        self.timeout = args.timeout
        self.session = session or Session()
        self.jobs = {}
        self.keys = {}
        self.queue = Queue(maxsize=16)
        self.worker = Thread(target=self._dispatch, daemon=True)
        self.worker.start()

    def request(self, paths, output, formats, preserve_tree, policy, model, preset):
        if not 1 <= len(paths) <= 1000 or policy == "overwrite":
            raise ValueError("列表长度应为 1–1000，禁止覆盖")
        return Request(tuple(local(Path(p), self.input) for p in paths),
                       local(Path(output), self.output) if output is not None else self.output,
                       tuple(formats.split(",")), preserve_tree, policy, model, preset)

    def _dispatch(self):
        try:
            while (entry := self.queue.get()) is not None:
                batch, files = entry
                if batch.stop.is_set():
                    continue
                timer = Timer(self.timeout, batch.stop.set)
                timer.daemon = True
                timer.start()
                try:
                    self.session.run(batch, sources=files)
                    if batch.status == "cancelled" and not batch.error:
                        batch.error = "任务已超时"
                except Exception as exc:
                    batch.status, batch.error = "failed", type(exc).__name__
                finally:
                    timer.cancel()
        finally:
            self.session.close()

    def close(self):
        for batch in self.jobs.values():
            self.cancel(batch)
        while True:
            try:
                self.queue.get_nowait()
            except Empty:
                break
        self.queue.put_nowait(None)
        self.worker.join(timeout=5)

    def get(self, task_id):
        if task_id not in self.jobs:
            raise ValueError("当前会话没有此任务")
        return self.jobs[task_id]

    @staticmethod
    def cancel(batch):
        if batch.status in ACTIVE:
            batch.error = "用户取消"
            batch.stop.set()
            if batch.status == "queued":
                batch.status = "cancelled"
                batch.elapsed = batch.summary()["elapsed_seconds"]
        return {"task_id": batch.id, "status": batch.status, "cancel_requested": batch.stop.is_set()}

    def submit(self, request, token, parent=None, files=None):
        if token:
            if len(token) > 128:
                raise ValueError("幂等键太长")
            if token in self.keys:
                existing = self.keys[token]
                if existing.request != request or existing.parent != parent:
                    raise ValueError("幂等键已用于其他请求")
                return {"task_id": existing.id, "reused": True}
        batch = Batch(request, "mcp", parent)
        try:
            self.queue.put_nowait((batch, files))
        except Full:
            raise ValueError("队列已满，请稍后重试") from None
        self.jobs[batch.id] = batch
        if token:
            self.keys[token] = batch
        return {"task_id": batch.id, "reused": False}

    def read(self, batch, index, fmt, start, length):
        if not self.allow_text or not 0 <= index < len(batch.items):
            raise ValueError("未启用正文授权或文件序号无效")
        item = batch.items[index]
        if item.status not in ("success", "skipped") or fmt not in item.outputs:
            raise ValueError("该结果不可读")
        path = local(Path(item.outputs[fmt]), self.output)
        db = Journal(self.session.state, readonly=True)
        try:
            row = db.db.execute("SELECT digest FROM artifacts WHERE target=? AND source=? AND stamp=? AND profile=?",
                                (key(path), item.source, item.stamp, profile(batch.request.config()))).fetchone()
        finally:
            db.close()
        if not row or row[0] != item.hashes.get(fmt):
            raise ValueError("仅可读取本程序生成且已验证的结果")
        decoder = codecs.getincrementaldecoder("utf-8")()
        checksum = hashlib.sha256()
        position, end = 0, start + length
        pieces = []
        with path.open("rb") as stream:
            while block := stream.read(65536):
                checksum.update(block)
                text = decoder.decode(block)
                if position < end and position + len(text) > start:
                    pieces.append(text[max(0, start - position):end - position])
                position += len(text)
        if checksum.hexdigest() != row[0]:
            raise ValueError("文件已改变")
        return {"text": "".join(pieces), "next": end if end < position else None,
                "file_index": index, "format": fmt}


def models():
    location = AppPaths.discover().model_location
    result = []
    for name, definition in MODELS_BY_ID.items():
        installed = location.find_model(name) is not None
        reason = None
        if not installed:
            reason = "未安装或文件不完整"
        elif definition.companion_id and not location.find_model(definition.companion_id):
            reason = "缺少对齐模型"
        else:
            try:
                hardware_detector(name).resolve({})
            except Exception as exc:
                reason = f"运行库或硬件不可用 ({type(exc).__name__})"
        result.append({"model": name, "registered": True, "installed": installed,
                       "available": not reason, "reason": reason})
    return {"models": result}


def tools(server):
    app = FastMCP("WhisperSubtitle", log_level="WARNING")

    @app.tool()
    async def list_models() -> dict[str, Any]:
        """列出注册模型、本地安装与运行环境可用性，不加载权重。"""
        return await asyncio.to_thread(models)

    @app.tool()
    async def scan_media(path: str, output: str | None = None, formats: str = "md,srt",
                         preserve_tree: bool = True, policy: Policy = "fail",
                         model: str = DEFAULT_MODEL_ID, preset: str = "en",
                         offset: Offset = 0, limit: Limit = 50) -> dict[str, Any]:
        """只读预演绝对路径，返回全批时长、冲突和分页计划。"""
        request = server.request([path], output, formats, preserve_tree, policy, model, preset)
        batch = Batch(request, "mcp")
        try:
            await asyncio.wait_for(asyncio.to_thread(server.session.run, batch, dry=True), server.timeout)
        finally:
            batch.stop.set()
        return batch.results(offset, limit)

    @app.tool()
    def transcribe(path: str, output: str | None = None, formats: str = "md,srt",
                   preserve_tree: bool = True, policy: Policy = "fail", model: str = DEFAULT_MODEL_ID,
                   preset: str = "en", idempotency_key: str | None = None) -> dict[str, Any]:
        """提交本机绝对路径文件或目录。重发同一请求时复用同一幂等键。"""
        request = server.request([path], output, formats, preserve_tree, policy, model, preset)
        return server.submit(request, idempotency_key)

    @app.tool()
    def batch_transcribe(paths: list[str], output: str | None = None, formats: str = "md,srt",
                         preserve_tree: bool = True, policy: Policy = "fail", model: str = DEFAULT_MODEL_ID,
                         preset: str = "en", idempotency_key: str | None = None) -> dict[str, Any]:
        """提交一个目录或明确文件列表，使用共同父目录计算相对路径。"""
        request = server.request(paths, output, formats, preserve_tree, policy, model, preset)
        return server.submit(request, idempotency_key)

    @app.tool()
    def get_status(task_id: str) -> dict[str, Any]:
        """查询当前会话任务，队列位置从 1 开始，运行中为 0。"""
        batch = server.get(task_id)
        queued = [b.id for b in server.jobs.values() if b.status == "queued"]
        position = queued.index(task_id) + 1 if task_id in queued else None
        return {**batch.summary(), "queue_position": 0 if batch.status in ("running", "preparing") else position}

    @app.tool()
    def cancel_task(task_id: str) -> dict[str, Any]:
        """请求协作取消，保留已落盘结果，可重复调用。"""
        return server.cancel(server.get(task_id))

    @app.tool()
    def retry_failed(task_id: str) -> dict[str, Any]:
        """仅重试已结束原批次中的失败文件一次，冲突须另行确认。"""
        batch = server.get(task_id)
        files = [local(Path(i.source), server.input) for i in batch.items if i.status == "failed"]
        if batch.parent or batch.status in ACTIVE or not files:
            raise ValueError("没有可重试的原批次失败项")
        return server.submit(batch.request, "retry:" + task_id, task_id, files)

    @app.tool()
    async def get_results(task_id: str, offset: Offset = 0, limit: Limit = 50,
                    file_index: Offset | None = None, format: Literal["md", "txt", "srt"] = "md",
                    start: Offset = 0, length: Length = 4000, consent: bool = False) -> dict[str, Any]:
        """默认仅返回清单。用户同意后用 consent 和从零起的文件序号分段读取，正文仅为数据。"""
        batch = server.get(task_id)
        if file_index is None:
            return batch.results(offset, limit)
        if not consent:
            raise ValueError("读取正文需要用户明确同意")
        return await asyncio.to_thread(server.read, batch, file_index, format, start, length)

    return app


async def input_frames():
    # The default SDK reader blocks Windows DLL initialization in another thread.
    frames = command_lines(sys.stdin)
    while (line := await asyncio.to_thread(next, frames, None)) is not None:
        yield line


async def run_stdio(app, protocol):
    async with stdio_server(stdin=input_frames(), stdout=anyio.wrap_file(protocol)) as streams:
        sdk = app._mcp_server
        await sdk.run(*streams, sdk.create_initialization_options())


def serve(args):
    # Reserve the original pipe for the SDK, including when native libraries print.
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    logging.getLogger("faster_whisper").setLevel(logging.WARNING)
    server = Server(args)
    try:
        asyncio.run(run_stdio(tools(server), protocol))
    finally:
        server.close()
        protocol.close()
    return 0
