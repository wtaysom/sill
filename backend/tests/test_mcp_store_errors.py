"""Exercise the MCP error flag over a real SDK session with a local client double."""
import asyncio
import json
from pathlib import Path
import runpy
import socket
import sys
from unittest.mock import AsyncMock

import asyncpg
import pytest

import sill_mcp_server as server


@pytest.mark.parametrize("error", [
    asyncpg.TooManyConnectionsError("connection limit reached"),
    asyncpg.CannotConnectNowError("still starting"),
    asyncpg.ConnectionRejectionError("connections disabled"),
    asyncpg.InvalidAuthorizationSpecificationError("unknown role"),
    asyncpg.InvalidPasswordError("authentication failed"),
    asyncpg.InvalidCatalogNameError("missing database"),
])
def test_store_refusal_keeps_the_reason(error):
    assert server._error_words(error) == f"the memory store refused the connection: {error}"


@pytest.mark.parametrize("error", [
    asyncpg.ClientCannotConnectError("could not open a socket"),
    ConnectionRefusedError("refused"),
    OSError("multiple addresses: Connect call failed"),
    TimeoutError("Connect call failed while waiting"),
    PermissionError("Connect call failed on this port"),
    ConnectionResetError("Connect call failed before startup"),
    FileNotFoundError("Connect call failed.txt"),
    socket.gaierror("unknown host"),
])
def test_unreachable_store_keeps_the_reason(error):
    assert server._error_words(error) == f"the memory store could not be reached: {error}"


@pytest.mark.parametrize("error", [
    asyncpg.PostgresConnectionError("lost connection"),
    asyncpg.ConnectionDoesNotExistError("closed during a statement"),
    asyncpg.ConnectionFailureError("server disconnected"),
    asyncpg.TransactionResolutionUnknownError("commit result unknown"),
    asyncpg.ProtocolViolationError("unexpected response"),
    asyncpg.AdminShutdownError("stopped by the operator"),
    asyncpg.CrashShutdownError("server stopped unexpectedly"),
    ConnectionError("peer disconnected"),
    ConnectionResetError("reset by peer"),
    ConnectionAbortedError("aborted"),
    BrokenPipeError("broken pipe"),
])
def test_lost_connection_does_not_rule_out_a_completed_write(error):
    assert server._error_words(error) == f"the connection to the memory store was lost: {error}"


@pytest.mark.parametrize("error, words", [
    (ValueError("  Connect call failed  "), "Connect call failed"),
    (PermissionError("read access denied"), "read access denied"),
    (TimeoutError(" slow index "), "slow index"),
    (ValueError(), "ValueError"),
])
def test_other_errors_keep_their_meaning(error, words):
    assert server._error_words(error) == words


@pytest.mark.parametrize("error", [TimeoutError(), TimeoutError("  ")])
def test_timeout_without_a_reason_names_the_store(error):
    assert server._error_words(error) == (
        "the memory store did not answer: TimeoutError (the call waited and got no answer)")


def test_store_error_precedence():
    # Make each neighbouring pair overlap so swapping the checks changes the answer.
    class Rejected(asyncpg.CannotConnectNowError, asyncpg.ClientCannotConnectError):
        pass

    class Unreachable(ConnectionRefusedError, TimeoutError):
        pass

    class Unanswered(TimeoutError, ConnectionError):
        pass

    assert server._error_words(Rejected("busy")) == "the memory store refused the connection: busy"
    assert server._error_words(Unreachable()).startswith("the memory store could not be reached:")
    assert server._error_words(Unanswered()).startswith("the memory store did not answer:")


STAND_IN = """
import asyncio, asyncpg, sill_mcp_server as server

class Client:
    failures = [asyncpg.TooManyConnectionsError("all slots taken"), TimeoutError()]

    async def get_goals(self, **kwargs):
        if self.failures:
            raise self.failures.pop(0)
        return []

    async def close(self):
        pass

async def make(dsn):
    return Client()

async def provider(path, beat):
    raise ConnectionRefusedError("provider connection refused")

server._stage_callable = lambda: provider
server.CognitiveMemory.create = make
asyncio.run(server._run_server("unused"))
"""


def test_rehearsal_reads_flagged_errors_then_success_from_one_server(tmp_path, monkeypatch):
    from functools import partial
    from mcp import ClientSession
    from mcp.client import stdio

    # The SDK can capture a previous test's in-memory stderr at import time.
    monkeypatch.setattr(stdio, "stdio_client", partial(stdio.stdio_client, errlog=sys.stderr))

    flags = []
    call = ClientSession.call_tool

    async def observe(*args, **kwargs):
        result = await call(*args, **kwargs)
        flags.append(result.isError)
        return result

    monkeypatch.setattr(ClientSession, "call_tool", observe)
    script = Path(__file__).resolve().parents[2] / ".github/scripts/v03_upgrade_rehearsal.py"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"mcpServers": {"sill": {
        "command": sys.executable, "args": ["-c", STAND_IN],
    }}}))
    calls = [dict(tool="get_goals", args={}, expect_error=failed) for failed in (True, True, False)]
    stage = dict(name="stage", arguments={"transcript_path": "unused", "beat": {"content": "Test", "cast": {}}})
    calls.extend([
        dict(tool="stage", args=stage["arguments"], expect_error=True),
        dict(tool="batch", args={"operations": [stage]}, expect_error=True),
    ])
    wire = asyncio.run(runpy.run_path(str(script))["mcp_calls"](registry, calls, 20))
    assert flags == [True, True, False, True, True]
    assert wire["results"] == [
        "Error: the memory store refused the connection: all slots taken",
        "Error: the memory store did not answer: TimeoutError (the call waited and got no answer)", "[]",
        "Error: provider connection refused", "Error: provider connection refused"]


@pytest.mark.parametrize("done, prefix", [
    (0, ""),
    (1, "operation 2 of 3 (hold) failed after 1 earlier operation completed: "),
    (2, "operation 3 of 3 (hold) failed after 2 earlier operations completed: "),
])
def test_batch_stops_and_reports_completed_operations(done, prefix):
    client = AsyncMock()
    client.hold.side_effect = ["saved"] * done + [ConnectionRefusedError("port closed")]
    operations = [{"name": "hold", "arguments": {"content": item}}
                  for item in ("Pack the tripod.", "Fold the screen.", "Seal the case.")]
    with pytest.raises((ConnectionRefusedError, RuntimeError)) as failure:
        asyncio.run(server._dispatch_tool(client, "batch", {"operations": operations}))
    assert client.hold.await_count == done + 1
    assert server._error_words(failure.value) == prefix + "the memory store could not be reached: port closed"


def test_batch_keeps_the_explanation_and_continues():
    client = AsyncMock()
    client.get_goals.side_effect = [TimeoutError(), ConnectionError("disconnected"), []]
    results = asyncio.run(server._dispatch_tool(client, "batch", {
        "operations": [{"name": "get_goals"}] * 3, "continue_on_error": True,
    }))
    assert results[0]["error"] == "the memory store did not answer: TimeoutError (the call waited and got no answer)"
    assert results[1]["error"] == "the connection to the memory store was lost: disconnected"
    assert results[2]["result"] == []


@pytest.mark.parametrize("error, expected", [
    (socket.gaierror("provider has no address"), "provider has no address"),
    (OSError("Connect call failed"), "Connect call failed"),
    (ConnectionError(), "ConnectionError"),
    (asyncpg.ConnectionRejectionError("provider busy"), "provider busy"),
    (asyncpg.ConnectionFailureError("provider disconnected"), "provider disconnected"),
    (TimeoutError(), "TimeoutError (the call waited and got no answer)"),
    (asyncio.TimeoutError(), "TimeoutError (the call waited and got no answer)"),
])
def test_provider_failure_inside_a_continuing_batch(monkeypatch, error, expected):
    async def provider(path, beat):
        raise error

    monkeypatch.setattr(server, "_stage_callable", lambda: provider)
    operation = {"name": "stage", "arguments": {"transcript_path": "unused", "beat": {}}}
    result = asyncio.run(server._dispatch_tool(None, "batch", {
        "operations": [operation], "continue_on_error": True,
    }))
    assert result == [{"name": "stage", "error": expected}]
