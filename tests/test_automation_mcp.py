"""Use the public SDK client against a real stdio server, without a GPU."""

import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_client(tmp_path):
    root = tmp_path / "课 件"
    root.mkdir()
    source = root / "一.wav"
    source.write_bytes(b"broken")
    output = tmp_path / "结果"
    output.mkdir()
    (output / "一.md").write_bytes(b"do not disclose")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "whisper_subtitle", "mcp", "--input-root", str(root),
              "--output-root", str(output)],
        env={**os.environ, "LOCALAPPDATA": str(tmp_path)},
    )

    async def check():
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            available = (await client.list_tools()).tools
            assert {t.name for t in available} == {
                "list_models", "scan_media", "transcribe", "batch_transcribe",
                "get_status", "cancel_task", "get_results", "retry_failed",
            }
            assert all("recognition_profile" not in t.inputSchema["properties"] for t in available)

            async def call(name, **kw):
                response = await client.call_tool(name, kw)
                assert not response.isError, response.content
                return response.structuredContent

            for path in (str(tmp_path), str(root / ".." / root.name), "relative", r"\\host\share"):
                assert (await client.call_tool("scan_media", {"path": path})).isError
            assert (await client.call_tool("transcribe", {"path": str(root), "output": str(tmp_path)})).isError
            assert (await client.call_tool("transcribe", {"path": str(root), "policy": "overwrite"})).isError
            scan = await call("scan_media", path=str(root), formats="md", policy="skip")
            assert scan["counts"] == {"skipped": 1}
            options = dict(paths=[str(source)], formats="md", policy="skip", idempotency_key="A")
            task = await call("batch_transcribe", **options)
            assert (await call("batch_transcribe", **options))["reused"]
            assert (await client.call_tool("batch_transcribe", {**options, "formats": "txt"})).isError
            ident = {"task_id": task["task_id"]}
            for _ in range(100):
                status = await call("get_status", **ident)
                if status["status"] == "completed":
                    break
                await asyncio.sleep(.05)
            assert status["status"] == "completed"
            assert "do not disclose" not in str(await call("get_results", **ident))
            assert (await client.call_tool("get_results", dict(**ident, file_index=0, consent=True))).isError
            assert (await call("cancel_task", **ident))["status"] == "completed"
            assert (await client.call_tool("get_results", dict(**ident, limit=101))).isError

    asyncio.run(asyncio.wait_for(check(), timeout=45))
