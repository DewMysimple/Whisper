"""Fail assembly before replacement if the frozen MCP transport cannot start."""

import asyncio
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from whisper_subtitle.domain.models import SUPPORTED_MODEL_IDS


async def verify(executable: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="portable-mcp-") as folder:
        directory = Path(folder)
        params = StdioServerParameters(
            command=str(executable.resolve()), cwd=folder,
            args=["mcp", "--input-root", folder, "--output-root", str(directory / "out")],
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            initialized = await client.initialize()
            if initialized.serverInfo.name != "Whisper":
                raise RuntimeError("Unexpected portable MCP identity")
            expected = {"list_models", "scan_media", "transcribe", "batch_transcribe",
                        "get_status", "cancel_task", "retry_failed", "get_results"}
            if {tool.name for tool in (await client.list_tools()).tools} != expected:
                raise RuntimeError("Unexpected portable MCP tools")
            models = await client.call_tool("list_models", {})
            inventory = (models.structuredContent or {}).get("models", [])
            if (models.isError or [row["model"] for row in inventory] != list(SUPPORTED_MODEL_IDS)
                    or not all(row["installed"] and row["available"] for row in inventory)):
                raise RuntimeError(f"Unexpected portable MCP model inventory: {inventory}")
            result = await client.call_tool("scan_media", {"path": folder})
            if result.isError or not result.structuredContent or result.structuredContent["total"] != 0:
                raise RuntimeError("Unexpected MCP scan result")
            print("Verified portable MCP identity, tools, models and empty scan")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(verify(Path(sys.argv[1])), 60))
