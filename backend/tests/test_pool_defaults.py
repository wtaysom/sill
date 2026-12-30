"""A session can start before a connection is available."""
import asyncio
import socket
from unittest.mock import AsyncMock

import pytest

import cognitive_memory_api as api


@pytest.mark.parametrize("method", ["create", "connect"])
@pytest.mark.parametrize("options, expected", [
    ({}, {"min_size": 0}),
    ({"max_size": 4}, {"min_size": 0, "max_size": 4}),
    ({"min_size": 1, "max_size": 3}, {"min_size": 1, "max_size": 3}),
])
def test_pool_options(monkeypatch, method, options, expected):
    factory = AsyncMock()
    monkeypatch.setattr(api.asyncpg, "create_pool", factory)

    async def open_and_close():
        if method == "connect":
            async with api.CognitiveMemory.connect("dsn", **options):
                pass
        else:
            client = await api.CognitiveMemory.create("dsn", **options)
            await client.close()

    asyncio.run(open_and_close())
    factory.assert_awaited_once_with("dsn", init=api._init_connection, **expected)
    factory.return_value.close.assert_awaited_once()


def test_client_starts_with_no_listener():
    async def check(port):
        if port is None:
            # In a sandbox that forbids bind(), fail any attempted connection locally.
            async def deny(*args, **kwargs):
                pytest.fail("client tried to connect during construction")
            asyncio.get_running_loop().create_connection = deny
            port = 1
        async with api.CognitiveMemory.connect(f"postgresql://reader@127.0.0.1:{port}/unused") as client:
            assert client._pool.get_size() == 0

    with socket.socket() as reserved:
        try:
            reserved.bind(("127.0.0.1", 0))
        except PermissionError:
            asyncio.run(check(None))
        else:
            asyncio.run(check(reserved.getsockname()[1]))
