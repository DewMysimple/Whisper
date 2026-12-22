"""Opt-in Windows GPU and stdio acceptance using only isolated fixture copies."""

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from threading import Event, Thread

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures"
OPTIONS = ["--format", "md,srt", "--preserve-tree", "--skip-existing", "--preset", "cn2"]


def prepare(source):
    for sub in ("A", "B"):
        (source / sub).mkdir(parents=True)
        subprocess.run(["ffmpeg", "-v", "error", "-i", FIXTURES / "chinese_short.wav",
                        "-c:a", "aac", source / sub / "01.mp4"], check=True)
    shutil.copyfile(FIXTURES / "english_short.wav", source / "中文 空格.wav")


def measure(command, cwd, env, source, output, *extra):
    start = time.perf_counter()
    proc = subprocess.run([*command, "transcribe", source, "-o", output, *OPTIONS,
                           "--report", "json-v1", *extra], capture_output=True,
                          encoding="utf-8", env=env, cwd=cwd, timeout=300)
    assert proc.returncode == 0, (proc.stdout, proc.stderr[-500:])
    data = json.loads(proc.stdout)
    data["wall_seconds"] = time.perf_counter() - start
    print(json.dumps({k: v for k, v in data.items() if k != "files"}), flush=True)
    return data


def interrupt(command, cwd, env, source, output):
    before = [*command, "transcribe", source, "-o", output, *OPTIONS, "--progress", "jsonl"]
    if command[0] == sys.executable and os.name == "nt":
        before[0] = sys._base_executable
        env = {**env, "__PYVENV_LAUNCHER__": sys.executable}
    proc = subprocess.Popen(before, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            encoding="utf8")
    try:
        for line in proc.stdout:
            event = json.loads(line)
            if event["stage"] == "file_started" and event["current"] == 2:
                break
        else:
            raise AssertionError("missing second file")
    finally:
        proc.kill()
        proc.wait(timeout=10)
    report = measure(command, cwd, env, source, output, "--resume")
    assert report["counts"] == {"skipped": 1, "success": 2}
    assert [f["attempts"] for f in report["files"]] == [1, 2, 1]


async def check_mcp(command, cwd, env, source, output):
    (source / "bad.wav").write_bytes(b"bad")
    params = StdioServerParameters(
        command=command[0], args=[*command[1:], "mcp", "--input-root", str(source),
                                 "--output-root", str(output), "--allow-text"],
        env=env, cwd=str(cwd),
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        assert len((await client.list_tools()).tools) == 8

        async def call(tool, **values):
            reply = await client.call_tool(tool, values)
            assert not reply.isError, reply.content
            return reply.structuredContent

        async def wait(job):
            while True:
                status = await call("get_status", task_id=job)
                if status["status"] in ("completed", "failed", "cancelled"):
                    print(json.dumps(status), flush=True)
                    return status
                await asyncio.sleep(.1)

        assert any(m["model"] == "qwen3-asr-1.7b" and m["available"]
                   for m in (await call("list_models"))["models"])
        options = dict(path=str(source), preset="cn2", policy="skip")
        scan = await call("scan_media", **options, limit=1)
        assert scan["total"] == 4 and scan["unknown_duration"] == 1 and len(scan["files"]) == 1
        assert (await client.call_tool("scan_media", {"path": str(cwd)})).isError
        first = (await call("transcribe", **options, idempotency_key="one"))["task_id"]
        assert (await call("transcribe", **options, idempotency_key="one"))["reused"]
        cancelled = (await call("transcribe", **options, output=str(output / "unused")))["task_id"]
        for _ in range(2):
            await call("cancel_task", task_id=cancelled)
        assert (await wait(cancelled))["status"] == "cancelled"
        assert (await wait(first))["counts"] == {"success": 3, "failed": 1}
        retry = (await call("retry_failed", task_id=first))["task_id"]
        assert (await wait(retry))["counts"] == {"failed": 1}
        assert (await call("retry_failed", task_id=first))["task_id"] == retry
        assert (await client.call_tool("retry_failed", {"task_id": retry})).isError
        second = (await call("batch_transcribe", paths=[str(source / "中文 空格.wav")],
                             output=str(output / "second"), preset="cn2"))["task_id"]
        cached = await wait(second)
        assert cached["counts"] == {"success": 1} and cached["model_loads"] == 0
        listing = await call("get_results", task_id=first)
        assert "text" not in listing and all("text" not in f for f in listing["files"])
        notes = cwd / "notes"
        for index, item in enumerate(listing["files"]):
            if item["status"] != "success":
                continue
            values = dict(task_id=first, file_index=index, format="srt", length=12)
            assert (await client.call_tool("get_results", values)).isError
            text, start = "", 0
            while start is not None:
                chunk = await call("get_results", **values, consent=True, start=start)
                text += chunk["text"]
                start = chunk["next"]
            assert text == Path(item["outputs"]["srt"]).read_bytes().decode("utf8")
            # Simulate a client writing derived Markdown, with real cue times only.
            stamp = next(line for line in text.splitlines() if " --> " in line)
            target = (notes / item["relative"]).with_suffix(".md")
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("x", encoding="utf8") as stream:
                stream.write(f"# 模拟笔记\n\n## {stamp}\n\n摘要与知识点待审核\n")
        assert len(list(notes.rglob("*.md"))) == 3
        (notes / "index.md").write_text("\n".join(p.relative_to(notes).as_posix()
                                                   for p in notes.rglob("*.md")), encoding="utf8")
        # Disconnect while a job is in flight.
        await call("transcribe", **options, output=str(output / "disconnect"))


def sample(stop, samples):
    import pynvml
    pynvml.nvmlInit()
    try:
        gpu = pynvml.nvmlDeviceGetHandleByIndex(0)
        while not stop.is_set():
            samples.append(pynvml.nvmlDeviceGetMemoryInfo(gpu).used)
            stop.wait(.1)
    finally:
        pynvml.nvmlShutdown()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--mcp-only", action="store_true")
    args = parser.parse_args()
    command = [str(args.exe.resolve())] if args.exe else [sys.executable, "-m", "whisper_subtitle"]
    with tempfile.TemporaryDirectory(prefix="自动化 验收 ") as directory:
        cwd = Path(directory).resolve()
        env = {**os.environ, "LOCALAPPDATA": str(cwd / "state"), "HF_HUB_OFFLINE": "1",
               "WHISPER_SUBTITLE_MODEL_DIR": str(ROOT / "models/huggingface")}
        if args.exe:
            del env["WHISPER_SUBTITLE_MODEL_DIR"]
        source = cwd / "待转录"
        prepare(source)
        stop, samples = Event(), []
        monitor = Thread(target=sample, args=(stop, samples), daemon=True)
        monitor.start()
        try:
            if not args.mcp_only:
                output = cwd / "转录结果"
                scan = measure(command, cwd, env, source, output, "--dry-run")
                assert scan["total"] == 3 and not output.exists()
                assert not (cwd / "state/WhisperSubtitle/automation.sqlite3").exists()
                for index, path in enumerate(sorted(p for p in source.rglob("*") if p.is_file())):
                    measure(command, cwd, env, path, cwd / f"once{index}")
                batch = measure(command, cwd, env, source, output)
                assert batch["counts"] == {"success": 3} and batch["model_loads"] == 1
                assert len(list(output.rglob("*.srt"))) == len(list(output.rglob("*.md"))) == 3
                assert not list(source.rglob("*.md")) and not list(source.rglob("*.srt"))
                skipped = measure(command, cwd, env, source, output)
                assert skipped["counts"] == {"skipped": 3} and skipped["model_loads"] == 0
                interrupt(command, cwd, env, source, cwd / "恢复")
            asyncio.run(asyncio.wait_for(check_mcp(command, cwd, env, source, cwd / "工具"), 300))
        finally:
            stop.set()
            monitor.join()
            if samples:
                print("Device MiB baseline/peak", samples[0] // 2**20, max(samples) // 2**20)


if __name__ == "__main__":
    main()
