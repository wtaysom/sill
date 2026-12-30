"""Edges of the tool-error words and of the rehearsal's reading of the flag."""
import asyncio
import json
from pathlib import Path
import runpy
import sys

import pytest

import sill_mcp_server as server


@pytest.mark.parametrize("error, words", [
    # A plain OSError is the store's only when asyncio says the connection failed.
    (OSError("No space left on device"), "No space left on device"),
    (OSError(28, "No space left on device"), "[Errno 28] No space left on device"),
    # A connection failure with no words is still named.
    (server.asyncpg.CannotConnectNowError(), "the memory store refused the connection: CannotConnectNowError"),
    (ConnectionResetError(), "the connection to the memory store was lost: ConnectionResetError"),
    (ConnectionError("   "), "the connection to the memory store was lost: ConnectionError"),
    # Before Python 3.11 this is a class of its own.
    (asyncio.TimeoutError(), "the memory store did not answer: TimeoutError (the call waited and got no answer)"),
])
def test_error_words_at_the_edges(error, words):
    assert server._error_words(error) == words


OLD_STYLE = """
import asyncio
from mcp.server import Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.types import ServerCapabilities, TextContent, Tool, ToolsCapability

server = Server("sill")

@server.list_tools()
async def list_tools():
    return [Tool(name="get_goals", description="Get goals.", inputSchema={"type": "object"})]

@server.call_tool()
async def call_tool(name, arguments):
    return [TextContent(type="text", text="Error: all slots taken")]

async def main():
    options = InitializationOptions(server_name="sill", server_version="0.3.1",
                                    capabilities=ServerCapabilities(tools=ToolsCapability()))
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, options)

asyncio.run(main())
"""


def test_rehearsal_refuses_an_error_that_is_only_in_the_text(tmp_path, monkeypatch):
    from functools import partial
    from mcp.client import stdio

    monkeypatch.setattr(stdio, "stdio_client", partial(stdio.stdio_client, errlog=sys.stderr))
    script = Path(__file__).resolve().parents[2] / ".github/scripts/v03_upgrade_rehearsal.py"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"mcpServers": {"sill": {"command": sys.executable, "args": ["-c", OLD_STYLE]}}}))
    mcp_calls = runpy.run_path(str(script))["mcp_calls"]
    with pytest.raises(Exception) as failure:
        asyncio.run(mcp_calls(registry, [dict(tool="get_goals", args={}, expect_error=True)], 20))

    def leaves(error):      # the SDK's task groups wrap what the conversation raised
        inner = getattr(error, "exceptions", None)
        return [leaf for each in inner for leaf in leaves(each)] if inner else [error]

    assert ["MCP get_goals returned unexpected isError=False"] == [
        str(leaf) for leaf in leaves(failure.value) if isinstance(leaf, RuntimeError)]
