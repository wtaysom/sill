"""Only the two MCP fetch tools can use the short id in a recall block."""
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

import sill_mcp_server as server
from cognitive_memory_api import CognitiveMemory


FIRST = UUID("ab123456-0000-0000-0000-000000000000")
LAST = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
OTHER = UUID("ab123456-ffff-ffff-ffff-ffffffffffff")


@pytest.fixture
def client():
    # Run the range query against indexed UUID bytes in the same order as Postgres.
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE memories (id BLOB PRIMARY KEY, archived_at TEXT)")
    db.executemany("INSERT INTO memories VALUES (?, ?)", [
        (FIRST.bytes, None), (OTHER.bytes, None), (LAST.bytes, None),
        (UUID("ffffffff-0000-0000-0000-000000000000").bytes, "2026-12-25"),
    ])

    async def fetch(sql, lo, hi):
        bounds = {"1": lo.bytes, "2": hi.bytes}
        plan = db.execute("EXPLAIN QUERY PLAN " + sql, bounds).fetchone()[-1]
        assert "SEARCH" in plan and "INDEX" in plan
        return [{"id": UUID(bytes=mid)} for mid, in db.execute(sql, bounds)]

    mem = CognitiveMemory(SimpleNamespace(fetch=fetch))
    mem.recall_by_id = AsyncMock(side_effect=lambda mid: mid)
    mem.recall_batch = AsyncMock(side_effect=lambda ids: ids)
    yield mem
    db.close()


@pytest.mark.asyncio
async def test_unique_prefix_can_reach_either_endpoint_and_ignores_archived_rows(client):
    for value, expected in [("FFFFFFFF", LAST), ("ab1234560", FIRST), ("ab123456" + "f" * 23, OTHER)]:
        assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": value}) == expected


@pytest.mark.asyncio
async def test_batch_accepts_mixed_ids_and_keeps_whole_uuid_semantics(client):
    absent = UUID(int=0)
    args = {"memory_ids": ["AB123456F", str(FIRST), "ffffffff", absent.hex]}
    assert await server._dispatch_tool(client, "recall_batch", args) == [OTHER, FIRST, LAST, absent]
    assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": str(absent)}) == absent


@pytest.mark.asyncio
async def test_pasted_prefixes_accept_outer_whitespace_and_uuid_dashes(client):
    assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": " \tFFFFFFFF\n"}) == LAST
    # A prefix may stop partway through a group or on the dash itself.
    for end in range(10, 36):
        prefix = str(OTHER)[:end].upper()
        args = {"memory_ids": ["  ab123456-0000 ", prefix + "\n", f" {LAST} "]}
        assert await server._dispatch_tool(client, "recall_batch", args) == [FIRST, OTHER, LAST]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad, reason", [
    ("01234567", "No memory matches.*01234567.*full UUID"),
    ("ffffffff-0000", "No memory matches prefix ffffffff-0000. Check the id or pass the full UUID."),
    ("ab123456", "More than one memory matches.*ab123456.*longer prefix.*full UUID"),
    ("ab123456-", "More than one memory matches.*ab123456-.*longer prefix.*full UUID"),
    ("abcdef0", "at least 8 hexadecimal"), ("abcd-1234", "at least 8 hexadecimal"),
    ("ab123456--0", "at least 8 hexadecimal"), ("ab123456-00-00", "at least 8 hexadecimal"),
    ("ab123456 0", "at least 8 hexadecimal"),
    ("ab12345g", "at least 8 hexadecimal"), ("a" * 33, "at least 8 hexadecimal"),
    (None, "at least 8 hexadecimal"),
])
async def test_bad_prefix_identified_before_either_read_or_any_partial_batch(client, bad, reason):
    with pytest.raises(ValueError, match=reason):
        await server._dispatch_tool(client, "recall_by_id", {"memory_id": bad})
    with pytest.raises(ValueError, match=reason) as refused:
        await server._dispatch_tool(client, "recall_batch", {"memory_ids": [str(FIRST), bad]})
    assert str(bad) in str(refused.value)
    client.recall_by_id.assert_not_awaited()
    client.recall_batch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("name, args", [
    ("forget", {"memory_id": "ffffffff"}),
    ("update_importance", {"memory_id": "ffffffff", "importance": 0.4}),
    ("flag_for_review", {"memory_id": "ffffffff", "question": "Which day?"}),
    ("link_concept", {"memory_id": "ffffffff", "concept": "weather"}),
    ("link_commitment", {"memory_id": "ffffffff", "goal_id": str(FIRST)}),
    ("connect", {"from_id": "ffffffff", "to_id": str(FIRST), "relationship": "SUPPORTS"}),
    ("connect", {"from_id": str(FIRST), "to_id": "ffffffff", "relationship": "SUPPORTS"}),
    ("connect_batch", {"relationships": [{"from_id": "ffffffff", "to_id": str(FIRST),
                                          "relationship_type": "SUPPORTS"}]}),
    ("find_causes", {"memory_id": "ffffffff"}),
    ("find_contradictions", {"memory_id": "ffffffff"}),
    ("follow_supersedes", {"memory_id": "ffffffff"}),
])
async def test_other_tools_still_require_a_whole_id(name, args):
    with pytest.raises(ValueError, match="UUID"):
        await server._dispatch_tool(None, name, args)


def test_both_fetch_tools_explain_the_short_id():
    tools = {tool.name: tool.description for tool in server._tools()}
    for name in ("recall_by_id", "recall_batch"):
        assert "short id" in tools[name] and "recall block" in tools[name]
        assert "unique" in tools[name] and "8 hexadecimal" in tools[name]
