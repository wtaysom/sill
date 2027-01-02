"""What the MCP server does with an id, and what `sill show` does with one.

The two fetch tools, recall_by_id and recall_batch, take the short id a recall
block prints. A prefix has to be the start of exactly one memory's id, counting
archived memories; an id that names an archived memory, short or whole, is
refused as archived, with its whole id and how it can be read; and only an
id no memory has is answered with nothing. Every other tool that takes an id
takes a whole one, reads it strictly, and says how to get one.

`sill show`, the command-line program, is where an archived memory is read
whole: it takes a whole id or a short one, and prints an archived memory under
a first line that says it is archived.

A batch is answered from one statement: which of its memories are archived,
and which rows are returned and counted as used, are true of the store at one
moment.

The rule behind it: a reader of the store never turns "archived" or "could not
answer" into "has nothing".
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import inspect
import json
import logging
from pathlib import Path
import re
import runpy
import shlex
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import asyncpg
import pytest

import cognitive_memory_api as api
import sill_cli
import sill_mcp_server as server
from cognitive_memory_api import ARCHIVED_ADVICE, ArchivedMemory, CognitiveMemory, IdRefused, RecallIdRefused


BACKEND = Path(__file__).resolve().parents[1]
REPOSITORY = BACKEND.parent

FIRST = UUID("ab123456-0000-0000-0000-000000000000")
OTHER = UUID("ab123456-ffff-ffff-ffff-ffffffffffff")
BESIDE_THE_TWO = UUID("ab123456-7777-0000-0000-000000000000")  # archived, with the prefix FIRST and OTHER share
LAST = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
ARCHIVED_ALONE = UUID("0dd5a1ad-1111-2222-3333-444444444444")
ARCHIVED_LAST = UUID("fade0ff5-ffff-ffff-ffff-ffffffffffff")
TWIN_A = UUID("22222222-0000-0000-0000-00000000000a")
TWIN_B = UUID("22222222-0000-0000-0000-00000000000b")
ACTIVE_BESIDE_ONE = UUID("33333333-1111-0000-0000-000000000000")
ARCHIVED_BESIDE_ACTIVE = UUID("33333333-2222-0000-0000-000000000000")
# One active memory whose id sorts after five archived ones with the same prefix.
CROWD = [UUID(f"44444444-0000-0000-0000-00000000000{n}") for n in range(1, 6)]
ACTIVE_AFTER_CROWD = UUID("44444444-ffff-0000-0000-000000000000")
# Five active memories with one prefix; exactly four with another; four and an archived fifth with a third.
PACK = [UUID(f"55555555-0000-0000-0000-00000000000{n}") for n in range(1, 6)]
QUAD = [UUID(f"66666666-0000-0000-0000-00000000000{n}") for n in range(1, 5)]
FOUR = [UUID(f"77777777-0000-0000-0000-00000000000{n}") for n in range(1, 5)]
FIFTH_ARCHIVED = UUID("77777777-0000-0000-0000-000000000000")  # sorts first by id, last by kind
ABSENT = UUID("98989898-7676-5454-3232-101010101010")

ACTIVE = [FIRST, OTHER, LAST, ACTIVE_BESIDE_ONE, ACTIVE_AFTER_CROWD, *PACK, *QUAD, *FOUR]
ARCHIVED = [BESIDE_THE_TWO, ARCHIVED_ALONE, ARCHIVED_LAST, TWIN_A, TWIN_B, ARCHIVED_BESIDE_ACTIVE, *CROWD,
            FIFTH_ARCHIVED]
INVALID = "Invalid memory id {}. Pass a full UUID or a unique prefix of at least 8 hexadecimal digits."
ALIKE = ("They are different memories whose ids happen to start alike. Pass the full id of the one you mean; "
         "only an active one can be fetched.")
NONE = ("No memory, active or archived, has an id that starts with {}. Check the id: an eight-character id in a "
        "file can also be a goal's or a git commit's.")
ARCHIVED_ONE = "Prefix {} names one memory, {}, and it is archived, so the fetch tools do not return it."
ARCHIVED_WHOLE = "Memory {} is archived, so the fetch tools do not return it."
HOW = ("recall_by_id takes the short id a recall block prints: it returns the memory with its full id, says which "
       "archived memory the id names, lists up to four memories that share it, or says that no memory has it.")


class _StoreUUID(UUID):
    """asyncpg hands back its own subclass of UUID, so the stand-in does too."""


class _Store:
    """The memories table in sqlite, with ids as bytes so that a range means what it means in Postgres.

    Every statement the code sends is run as it is written, and each row carries the column names the
    statement gives, so a clause added or dropped, or a column renamed, shows. It offers `acquire` and
    nothing else, as the client inside a transaction does in the integration tests. The table has every
    column a fetch reads, so that the fetch of a batch and `sill show` can be run against it too.
    """

    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute(
            "CREATE TABLE memories (id BLOB PRIMARY KEY, archived_at TEXT, archive_reason TEXT, content TEXT, "
            "type TEXT DEFAULT 'semantic', importance REAL DEFAULT 0.5, trust_level REAL, source_attribution TEXT, "
            "created_at TEXT, force TEXT, speaker TEXT, production TEXT, minted_in TEXT, restates_id BLOB)")
        self.db.execute("CREATE TABLE episodic_memories (memory_id BLOB PRIMARY KEY, emotional_valence REAL)")
        self.db.executemany("INSERT INTO memories (id, archived_at) VALUES (?, ?)",
                            [(mid.bytes, None) for mid in ACTIVE] + [(mid.bytes, "2026-12-25") for mid in ARCHIVED])
        self.asked = []
        self.fail = None          # an exception every question raises
        self.fail_when = None     # or only a question whose statement contains this
        self.open = 0
        self.most_open = 0

    async def _ask(self, sql):
        self.asked.append(sql)
        await asyncio.sleep(0)    # a real question gives way to other tasks; questions asked together would overlap
        if self.fail is not None and (self.fail_when is None or self.fail_when in sql):
            raise self.fail

    async def fetch(self, sql, *args):
        await self._ask(sql)
        if "ANY(" in sql:
            (ids,) = args         # sqlite has no arrays: the same statement with the list spelled out
            names = {f"a{n}": mid.bytes for n, mid in enumerate(ids)}
            spelled_out = "id IN (" + ", ".join(f":{name}" for name in names) + ")"
            listed, places = re.subn(r"id = ANY\(\$1(?:::uuid\[\])?\)", spelled_out, sql)
            assert places == 1
            return self._rows(self.db.execute(listed, names))
        lo, hi = args
        bounds = {"1": lo.bytes, "2": hi.bytes}
        plan = self.db.execute("EXPLAIN QUERY PLAN " + sql, bounds).fetchone()[-1]
        assert "SEARCH" in plan and "INDEX" in plan
        return self._rows(self.db.execute(sql, bounds))

    async def fetchrow(self, sql, memory_id):
        await self._ask(sql)
        rows = self._rows(self.db.execute(sql, {"1": memory_id.bytes}))
        return rows[0] if rows else None

    @staticmethod
    def _rows(cursor):
        names = [column[0] for column in cursor.description]
        return [{name: _Store._as_the_driver_gives_it(name, value) for name, value in zip(names, row)}
                for row in cursor]

    @staticmethod
    def _as_the_driver_gives_it(name, value):
        if name == "id" or (name == "restates_id" and value is not None):
            return _StoreUUID(bytes=value)
        if name == "active":
            return bool(value)
        if name in ("archived_at", "created_at") and value is not None:
            return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)  # a timestamptz comes with its zone
        return value

    @asynccontextmanager
    async def acquire(self):
        self.open += 1
        self.most_open = max(self.most_open, self.open)
        try:
            yield self
        finally:
            self.open -= 1

    def put(self, memory_id, content, archived_at=None, reason=None):
        """A memory with its text, in place of any row that has its id."""
        self.db.execute("INSERT OR REPLACE INTO memories (id, content, archived_at, archive_reason) VALUES (?, ?, ?, ?)",
                        (memory_id.bytes, content, archived_at, reason))

    def is_active(self, memory_id):
        row = self.db.execute("SELECT archived_at FROM memories WHERE id = ?", (memory_id.bytes,)).fetchone()
        return row is not None and row[0] is None

    def archive(self, memory_id, when="2027-01-01"):
        self.db.execute("UPDATE memories SET archived_at = ? WHERE id = ?", (when, memory_id.bytes))

    def ranges(self):
        return [sql for sql in self.asked if "BETWEEN" in sql]

    def list_questions(self):
        """The statements asked about a whole list of ids: the fetch of a batch, and "which of these are archived"."""
        return [sql for sql in self.asked if "ANY(" in sql]


@pytest.fixture
def store():
    store = _Store()
    yield store
    store.db.close()


@pytest.fixture
def client(store):
    mem = CognitiveMemory(SimpleNamespace(acquire=store.acquire))
    # The fetch of one memory returns a memory that is not archived, as the real one does.
    mem.recall_by_id = AsyncMock(side_effect=lambda mid: mid if store.is_active(mid) else None)
    # The fetch of a batch is the real one, run on the stand-in store, with a watch on what it is handed.
    # Only the write that counts a use is set aside, and what it was asked to count is kept in `counted`.
    mem.counted = []

    async def count(conn, memory_ids, *, used=False):
        if memory_ids:            # the real one writes nothing for an empty list
            mem.counted.append((list(memory_ids), used))

    mem._record_access = count
    mem.recall_batch_unless_archived = AsyncMock(wraps=mem.recall_batch_unless_archived)
    mem.store = store
    return mem


async def _refusal(client, name, args):
    with pytest.raises(ValueError) as refused:
        await server._dispatch_tool(client, name, args)
    return str(refused.value)


def _ids(memories):
    """The ids of the memories a batch returned, in order of id: the store promises no order of its own."""
    return sorted(memory.id for memory in memories)


# --- a prefix that names one active memory -----------------------------------------------------

@pytest.mark.asyncio
async def test_unique_prefix_can_reach_either_endpoint(client):
    for value, expected in [("FFFFFFFF", LAST), ("ab1234560", FIRST), ("ab123456" + "f" * 23, OTHER)]:
        assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": value}) == expected


@pytest.mark.asyncio
async def test_a_prefix_costs_one_statement_and_a_whole_id_none(client):
    assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": "ffffffff"}) == LAST
    assert len(client.store.asked) == 1 and "BETWEEN" in client.store.asked[0]
    odd = "-".join(FIRST.hex[n:n + 4] for n in range(0, 32, 4))  # seven dashes, none where a UUID has one
    for form in (str(FIRST), FIRST.hex, str(FIRST).upper(), "{" + str(FIRST) + "}", FIRST.urn, f"  {FIRST}\n",
                 "{" + FIRST.urn + "}", odd):
        assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": form}) == FIRST
    assert len(client.store.asked) == 1
    # The statement itself: active first, then by id, and no more rows than a refusal can use.
    assert client.store.asked[0] == api._PREFIX_ROWS_SQL == (
        "SELECT id, archived_at IS NULL AS active FROM memories WHERE id BETWEEN $1 AND $2 "
        "ORDER BY archived_at IS NOT NULL, id LIMIT 5")


@pytest.mark.asyncio
async def test_batch_accepts_mixed_ids_and_an_absent_whole_id_is_left_out(client):
    args = {"memory_ids": ["AB123456F", str(FIRST), "ffffffff", ABSENT.hex, str(FIRST)]}
    # Each memory once, however often its id was given, and nothing for the id no memory has.
    assert _ids(await server._dispatch_tool(client, "recall_batch", args)) == [FIRST, OTHER, LAST]
    # What is handed to the fetch is every id as it came, in its place, as a UUID: a prefix the store
    # resolved (its own kind of UUID) beside a whole id that was only parsed.
    client.recall_batch_unless_archived.assert_awaited_once_with([OTHER, FIRST, LAST, ABSENT, FIRST])
    # Two prefixes looked up, and then one statement about the whole list, which is the fetch.
    assert len(client.store.ranges()) == 2 and len(client.store.list_questions()) == 1
    assert [(sorted(ids), used) for ids, used in client.counted] == [([FIRST, OTHER, LAST], True)]


@pytest.mark.asyncio
async def test_a_batch_asks_one_question_at_a_time(client):
    # Twenty prefixes asked together would hold twenty connections of a pool that has ten. No two of these
    # have the same digits, so each is a question of its own.
    ids = ["ffffffff", "ffffffff-f", "ffffffff-ff", "ffffffff-fff", "ab1234560", "ab123456-00", "ab123456-000",
           "ab123456-0000", "ab123456f", "ab123456-ff", "ab123456-fff", "ab123456-ffff", "33333333-1", "33333333-11",
           "33333333-111", "33333333-1111", "44444444-f", "44444444-ff", "44444444-fff", "44444444-ffff"]
    assert len({prefix.replace("-", "") for prefix in ids}) == 20
    found = await server._dispatch_tool(client, "recall_batch", {"memory_ids": ids})
    assert _ids(found) == sorted([LAST, FIRST, OTHER, ACTIVE_BESIDE_ONE, ACTIVE_AFTER_CROWD])
    assert len(client.store.ranges()) == 20 and client.store.most_open == 1


@pytest.mark.asyncio
async def test_an_id_given_twice_is_asked_about_once_and_counted_twice(client):
    # Asked twice, a store that changed in between could call one memory archived and active in one refusal.
    assert await _refusal(client, "recall_batch", {"memory_ids": ["0dd5a1ad", "ffffffff", "0dd5a1ad"]}) == "\n".join([
        "Nothing is returned: 2 of the 3 ids were refused.",
        "- " + ARCHIVED_ONE.format("0dd5a1ad", ARCHIVED_ALONE),
        "- " + ARCHIVED_ONE.format("0dd5a1ad", ARCHIVED_ALONE),
        ARCHIVED_ADVICE])
    assert len(client.store.ranges()) == 2


@pytest.mark.asyncio
async def test_an_absent_whole_id_still_answers_null(client):
    assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": str(ABSENT)}) is None
    # It was asked about first: null is only for an id no memory has.
    assert len(client.store.asked) == 1 and "WHERE id = $1" in client.store.asked[0]
    client.recall_by_id.assert_awaited_once_with(ABSENT)


@pytest.mark.asyncio
async def test_pasted_prefixes_accept_outer_whitespace_and_uuid_dashes(client):
    assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": " \tFFFFFFFF\n"}) == LAST
    # A prefix may stop partway through a group or on the dash itself.
    for end in range(10, 36):
        prefix = str(OTHER)[:end].upper()
        args = {"memory_ids": ["  ab123456-0000 ", prefix + "\n", f" {LAST} "]}
        assert _ids(await server._dispatch_tool(client, "recall_batch", args)) == [FIRST, OTHER, LAST]
        client.recall_batch_unless_archived.assert_awaited_with([FIRST, OTHER, LAST])


def test_the_schemas_let_a_short_id_through():
    # The MCP library checks arguments against each tool's schema before any of this code runs.
    jsonschema = pytest.importorskip("jsonschema")
    schemas = {tool.name: tool.inputSchema for tool in server._tools()}
    jsonschema.validate({"memory_id": "1a2b3c4d"}, schemas["recall_by_id"])
    jsonschema.validate({"memory_ids": ["1a2b3c4d", "ab123456-0000", str(FIRST)]}, schemas["recall_batch"])
    jsonschema.validate({"memory_ids": ["1a2b3c4d"] * 20}, schemas["recall_batch"])
    # An empty id reaches find_contradictions, which is why the handler has to refuse it.
    jsonschema.validate({"memory_id": ""}, schemas["find_contradictions"])


@pytest.mark.asyncio
async def test_a_list_of_the_wrong_length_gets_past_the_schema_so_that_the_tool_says_the_limits_itself(client):
    # What a schema refuses, the MCP library refuses in words of its own before any of this code runs. For a
    # list of the wrong length those words give no limit, and for one that is too long they send the whole
    # list back. So the schema holds no limit on the list, and the tool says its limits in one sentence.
    jsonschema = pytest.importorskip("jsonschema")
    tool = next(tool for tool in server._tools() if tool.name == "recall_batch")
    assert tool.inputSchema["properties"]["memory_ids"] == {"type": "array", "items": {"type": "string"}}
    for count in (0, 21, 400):
        ids = ["7" * 500] * count
        jsonschema.validate({"memory_ids": ids}, tool.inputSchema)
        assert await _refusal(client, "recall_batch", {"memory_ids": ids}) == (
            f"recall_batch takes from 1 to 20 ids in one call and got {count}.")
    assert not client.store.asked
    # A model still reads the limits before it calls.
    assert "from 1 to 20 in one call" in tool.description
    # What an id is made of stays the schema's to check.
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"memory_ids": [None]}, tool.inputSchema)


# --- what is not an id -------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    "abcdef0", "abcd-1234", "ab123456--0", "ab123456-00-00", "ffffffff--", "ffffffff-ffff--", "-55555555",
    "ab123456 0", "ab12345g", "a" * 33, "1234_5678", "\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18",
    "\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668", "`ffffffff`", "'ffffffff'", "id=ffffffff", "ffffffff,ab123456",
    "", "   ", None, 12345678, 1234567.8, ["ffffffff"], {"id": "ffffffff"}, b"ffffffff", LAST,
])
async def test_what_is_not_an_id_is_refused_as_given_before_anything_is_read(client, bad):
    said = INVALID.format(repr(bad))
    assert await _refusal(client, "recall_by_id", {"memory_id": bad}) == said
    assert await _refusal(client, "recall_batch", {"memory_ids": [bad]}) == said
    assert await _refusal(client, "recall_batch", {"memory_ids": [str(FIRST), bad]}) == (
        "Nothing is returned: 1 of the 2 ids was refused. " + said)
    client.recall_by_id.assert_not_awaited()
    client.recall_batch_unless_archived.assert_not_awaited()
    assert not client.store.ranges() and client.counted == []


# One invented id, mistyped seven ways. Python's UUID() reads each of the first five as some other id.
MISTYPED = [
    "7c0a1e9d-3b52-4f86-9d17-e4a8602bc5_3",    # int() reads the underscore as a separator
    "+c0a1e9d-3b52-4f86-9d17-e4a8602bc5f3",    # and a sign
    "0x0a1e9d-3b52-4f86-9d17-e4a8602bc5f3",    # and a base prefix
    "{7c0a1e9d-3b52-4f86-9d17-e4a8602bc5f }",  # and space at either end of the digits
    "\uff11" * 32,                             # and the digits of other scripts
    "{ 7c0a1e9d-3b52-4f86-9d17-e4a8602bc5f3 }",  # nor is a near miss tidied: space inside the braces,
    "7c0a1e9d_3b52_4f86_9d17_e4a8602bc5f3",      # underscores where the dashes go
]


@pytest.mark.asyncio
@pytest.mark.parametrize("mistyped", MISTYPED)
async def test_a_mistyped_whole_id_is_refused_and_never_repaired_into_another_id(client, mistyped):
    assert await _refusal(client, "recall_by_id", {"memory_id": mistyped}) == INVALID.format(repr(mistyped))
    assert await _refusal(client, "recall_batch", {"memory_ids": [mistyped]}) == INVALID.format(repr(mistyped))
    assert not client.store.asked  # a call with no id left to ask about asks nothing
    assert repr(mistyped) in await _refusal(client, "recall_batch", {"memory_ids": [str(FIRST), mistyped]})
    client.recall_by_id.assert_not_awaited()
    client.recall_batch_unless_archived.assert_not_awaited()
    assert not client.store.ranges() and client.counted == []


def test_pythons_own_reader_takes_five_of_the_mistyped_ids_for_other_ids():
    # Why no id reaches UUID(): it answers for these five, and never with the id that was meant.
    meant = UUID("7c0a1e9d-3b52-4f86-9d17-e4a8602bc5f3")
    assert meant not in [UUID(mistyped) for mistyped in MISTYPED[:5]]
    for near_miss in MISTYPED[5:]:
        with pytest.raises(ValueError):
            UUID(near_miss)
    assert [api.whole_uuid(mistyped) for mistyped in MISTYPED] == [None] * 7


@pytest.mark.asyncio
async def test_a_huge_argument_is_not_quoted_back_whole(client):
    words = await _refusal(client, "recall_by_id", {"memory_id": "z" * 200_000})
    assert words == INVALID.format("'" + "z" * 79 + "... (200002 characters)")
    # Eighty characters, quotes included, come back whole; eighty-one are cut.
    assert await _refusal(client, "recall_by_id", {"memory_id": "z" * 78}) == INVALID.format("'" + "z" * 78 + "'")
    assert await _refusal(client, "recall_by_id", {"memory_id": "z" * 79}) == (
        INVALID.format("'" + "z" * 79 + "... (81 characters)"))
    assert api.shown_argument("z" * 78) == "'" + "z" * 78 + "'"
    # What cannot be shown at all is still refused as an id, in the same words (a Python caller only). Its
    # representation raises whatever Python is told: an integer of five thousand digits is such a value
    # only while Python's limit on the digits of an integer stands, and that limit can be lifted.
    class Unshowable:
        def __repr__(self):
            raise RuntimeError("synthetic: this value has no representation")

    assert api.shown_argument(Unshowable()) == "<a Unshowable that cannot be shown>"
    assert await _refusal(client, "recall_by_id", {"memory_id": Unshowable()}) == (
        INVALID.format("<a Unshowable that cannot be shown>"))
    assert await _refusal(client, "forget", {"memory_id": Unshowable()}) == (
        f"forget needs a full UUID in 'memory_id' and got <a Unshowable that cannot be shown>. {HOW}")


@pytest.mark.asyncio
async def test_a_missing_argument_a_list_that_is_not_one_and_a_list_of_the_wrong_length_are_named_as_such(client):
    assert await _refusal(client, "recall_by_id", {}) == "Missing required argument 'memory_id' for tool 'recall_by_id'"
    for not_a_list in ("ffffffff", {"ffffffff": 1}, 5):
        assert await _refusal(client, "recall_batch", {"memory_ids": not_a_list}) == "memory_ids must be an array of strings"
    # The tool says its own limits: the schema holds none, and an operation inside the server's `batch` tool
    # is not held to a schema at all.
    for count in (0, 21):
        assert await _refusal(client, "recall_batch", {"memory_ids": [str(FIRST)] * count}) == (
            f"recall_batch takes from 1 to 20 ids in one call and got {count}.")
    assert not client.store.asked
    client.recall_batch_unless_archived.assert_not_awaited()
    assert _ids(await server._dispatch_tool(client, "recall_batch", {"memory_ids": [str(FIRST)] * 20})) == [FIRST]
    client.recall_batch_unless_archived.assert_awaited_once_with([FIRST] * 20)


# --- a store that cannot answer ----------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ConnectionRefusedError("synthetic: nothing is listening"), TimeoutError()])
@pytest.mark.parametrize("when", ["BETWEEN", "ANY(", "WHERE id = $1"])
async def test_a_store_that_cannot_answer_is_never_read_as_an_empty_answer(client, failure, when):
    client.store.fail, client.store.fail_when = failure, when
    calls = {
        "BETWEEN": [("recall_by_id", {"memory_id": "0dd5a1ad"}),
                    ("recall_batch", {"memory_ids": [str(FIRST), "ffffffff", "01234567"]})],
        # The one statement that fetches a batch; and, when an id was already refused, the question of
        # which of the others are archived.
        "ANY(": [("recall_batch", {"memory_ids": [str(FIRST), "ffffffff"]}),
                 ("recall_batch", {"memory_ids": [str(ARCHIVED_ALONE)]}),
                 ("recall_batch", {"memory_ids": [str(ARCHIVED_ALONE), "nonsense"]})],
        # A whole id the fetch does not find is asked about.
        "WHERE id = $1": [("recall_by_id", {"memory_id": str(ARCHIVED_ALONE)}),
                          ("recall_by_id", {"memory_id": str(ABSENT)})],
    }[when]
    for name, args in calls:
        with pytest.raises(type(failure)) as raised:
            await server._dispatch_tool(client, name, args)
        assert not isinstance(raised.value, ValueError)
        assert server._error_words(raised.value).startswith("the memory store ")
    assert client.counted == []


# --- a prefix that names archived memories, or more than one memory ----------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("prefix, whole", [
    ("0dd5a1ad", ARCHIVED_ALONE), ("0DD5A1AD-1111", ARCHIVED_ALONE), ("  0dd5a1ad\n", ARCHIVED_ALONE),
    ("fade0ff5" + "f" * 23, ARCHIVED_LAST), ("fade0ff5", ARCHIVED_LAST),
])
async def test_a_prefix_whose_only_memory_is_archived_is_refused_as_archived_with_its_whole_id(client, prefix, whole):
    facts = ARCHIVED_ONE.format(prefix.strip(), whole)
    assert await _refusal(client, "recall_by_id", {"memory_id": prefix}) == f"{facts} {ARCHIVED_ADVICE}"
    assert await _refusal(client, "recall_batch", {"memory_ids": [prefix]}) == f"{facts} {ARCHIVED_ADVICE}"
    assert await _refusal(client, "recall_batch", {"memory_ids": [str(FIRST), prefix]}) == (
        f"Nothing is returned: 1 of the 2 ids was refused. {facts} {ARCHIVED_ADVICE}")
    client.recall_by_id.assert_not_awaited()
    client.recall_batch_unless_archived.assert_not_awaited()
    assert len(client.store.ranges()) == 3  # one statement for each refusal


@pytest.mark.asyncio
async def test_a_prefix_shared_by_an_active_and_an_archived_memory_never_means_the_active_one_quietly(client):
    assert await _refusal(client, "recall_by_id", {"memory_id": "33333333"}) == (
        f"Prefix 33333333 is shared by more than one memory: {ACTIVE_BESIDE_ONE} (active), "
        f"{ARCHIVED_BESIDE_ACTIVE} (archived). {ALIKE} {ARCHIVED_ADVICE}")
    client.recall_by_id.assert_not_awaited()
    # A longer prefix, or the whole id the refusal gave, reaches the active one.
    assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": "33333333-1"}) == ACTIVE_BESIDE_ONE
    assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": str(ACTIVE_BESIDE_ONE)}) == ACTIVE_BESIDE_ONE


@pytest.mark.asyncio
async def test_active_memories_are_named_first_and_and_more_belongs_to_no_kind(client):
    # One active memory after five archived ones in id order: it is still the first named.
    assert await _refusal(client, "recall_batch", {"memory_ids": ["44444444"]}) == (
        f"Prefix 44444444 is shared by more than one memory: {ACTIVE_AFTER_CROWD} (active), {CROWD[0]} (archived), "
        f"{CROWD[1]} (archived), {CROWD[2]} (archived) and more. {ALIKE} {ARCHIVED_ADVICE}")
    # Two active memories and an archived one: all three, and the advice about the archived one.
    assert await _refusal(client, "recall_by_id", {"memory_id": " AB123456-\n"}) == (
        f"Prefix AB123456- is shared by more than one memory: {FIRST} (active), {OTHER} (active), "
        f"{BESIDE_THE_TWO} (archived). {ALIKE} {ARCHIVED_ADVICE}")
    client.recall_batch_unless_archived.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_prefix_shared_by_memories_of_one_kind_lists_them(client):
    assert await _refusal(client, "recall_by_id", {"memory_id": "22222222"}) == (
        f"Prefix 22222222 is shared by more than one memory: {TWIN_A} (archived), {TWIN_B} (archived). "
        f"{ALIKE} {ARCHIVED_ADVICE}")
    assert await _refusal(client, "recall_by_id", {"memory_id": "44444444-0000"}) == (
        f"Prefix 44444444-0000 is shared by more than one memory: {CROWD[0]} (archived), {CROWD[1]} (archived), "
        f"{CROWD[2]} (archived), {CROWD[3]} (archived) and more. {ALIKE} {ARCHIVED_ADVICE}")
    # Nothing archived among those named: the advice about archived memories is left out.
    assert await _refusal(client, "recall_by_id", {"memory_id": "55555555"}) == (
        f"Prefix 55555555 is shared by more than one memory: {PACK[0]} (active), {PACK[1]} (active), "
        f"{PACK[2]} (active), {PACK[3]} (active) and more. {ALIKE}")
    # Exactly four: all named, and nothing more is promised.
    assert await _refusal(client, "recall_by_id", {"memory_id": "66666666"}) == (
        f"Prefix 66666666 is shared by more than one memory: {QUAD[0]} (active), {QUAD[1]} (active), "
        f"{QUAD[2]} (active), {QUAD[3]} (active). {ALIKE}")
    # A fifth that is archived is "and more": it is not named, so the advice about archived ones is not given.
    assert await _refusal(client, "recall_by_id", {"memory_id": "77777777"}) == (
        f"Prefix 77777777 is shared by more than one memory: {FOUR[0]} (active), {FOUR[1]} (active), "
        f"{FOUR[2]} (active), {FOUR[3]} (active) and more. {ALIKE}")
    assert len(client.store.asked) == 5
    client.recall_by_id.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_prefix_no_memory_has_is_said_to_match_nothing_active_or_archived(client):
    assert await _refusal(client, "recall_by_id", {"memory_id": "01234567"}) == NONE.format("01234567")
    assert len(client.store.asked) == 1
    # The prefix is named as it was passed, less the space around it: its case and its dashes kept.
    assert await _refusal(client, "recall_by_id", {"memory_id": " 0FACADE0-4\n"}) == NONE.format("0FACADE0-4")


def test_what_else_an_eight_character_id_can_be_is_true_of_sill():
    # A goal has an id of its own, in its own table, and two tools take one.
    schema = (BACKEND / "schema.sql").read_text()
    assert re.search(r"CREATE TABLE goals \(\s*id UUID PRIMARY KEY", schema)
    tools = {tool.name: tool.inputSchema for tool in server._tools()}
    assert "goal_id" in tools["link_commitment"]["properties"] and "goal_id" in tools["change_goal_priority"]["properties"]


# --- a whole id that names an archived memory --------------------------------------------------

@pytest.mark.asyncio
async def test_a_whole_id_of_an_archived_memory_is_refused_as_archived_and_not_answered_null(client):
    assert await _refusal(client, "recall_by_id", {"memory_id": str(ARCHIVED_ALONE)}) == (
        f"{ARCHIVED_WHOLE.format(ARCHIVED_ALONE)} {ARCHIVED_ADVICE}")
    assert len(client.store.asked) == 1


@pytest.mark.asyncio
async def test_a_memory_that_changes_between_the_fetch_and_the_question_is_never_answered_null(client):
    # Reopening a goal un-archives the commitments it released. Between the fetch that finds nothing and the
    # question that asks why, this one comes back: null would say no memory has the id.
    def fetch(memory_id):
        found = memory_id if client.store.is_active(memory_id) else None
        client.store.db.execute("UPDATE memories SET archived_at = NULL WHERE id = ?", (memory_id.bytes,))
        return found

    client.recall_by_id = AsyncMock(side_effect=fetch)
    assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": str(ARCHIVED_ALONE)}) == ARCHIVED_ALONE
    assert client.recall_by_id.await_count == 2

    # A memory found by its prefix and archived before the fetch is refused as archived too, not answered null.
    def archived_meanwhile(memory_id):
        client.store.db.execute("UPDATE memories SET archived_at = '2027-01-01' WHERE id = ?", (memory_id.bytes,))
        return None

    client.recall_by_id = AsyncMock(side_effect=archived_meanwhile)
    assert await _refusal(client, "recall_by_id", {"memory_id": "ffffffff"}) == (
        f"{ARCHIVED_WHOLE.format(LAST)} {ARCHIVED_ADVICE}")

    # And one that keeps changing is not answered null either, nor fetched a third time.
    client.recall_by_id = AsyncMock(return_value=None)
    with pytest.raises(RuntimeError, match=f"Memory {FIRST} changed while it was being read. Try again."):
        await server._dispatch_tool(client, "recall_by_id", {"memory_id": str(FIRST)})
    assert client.recall_by_id.await_count == 2

    # A second fetch the store cannot answer is the store's failure, not null.
    client.recall_by_id = AsyncMock(side_effect=[None, TimeoutError()])
    with pytest.raises(TimeoutError):
        await server._dispatch_tool(client, "recall_by_id", {"memory_id": str(FIRST)})


@pytest.mark.asyncio
async def test_a_batch_names_every_id_it_refuses_in_the_order_given_and_returns_nothing(client):
    ids = ["ffffffff", str(TWIN_B), "0dd5a1ad", "01234567", "nonsense", str(FIRST), "33333333", "55555555", str(ABSENT)]
    assert await _refusal(client, "recall_batch", {"memory_ids": ids}) == "\n".join([
        "Nothing is returned: 6 of the 9 ids were refused.",
        "- " + ARCHIVED_WHOLE.format(TWIN_B),
        "- " + ARCHIVED_ONE.format("0dd5a1ad", ARCHIVED_ALONE),
        "- " + NONE.format("01234567"),
        "- " + INVALID.format("'nonsense'"),
        f"- Prefix 33333333 is shared by more than one memory: {ACTIVE_BESIDE_ONE} (active), "
        f"{ARCHIVED_BESIDE_ACTIVE} (archived). {ALIKE}",
        f"- Prefix 55555555 is shared by more than one memory: {PACK[0]} (active), {PACK[1]} (active), "
        f"{PACK[2]} (active), {PACK[3]} (active) and more. {ALIKE}",
        ARCHIVED_ADVICE,
    ])
    # With an id already refused nothing will be returned, so the memories are not read: the store is asked
    # only which of the ids that did resolve are archived, which is how the second id of the list came to be
    # named.
    client.recall_batch_unless_archived.assert_not_awaited()
    assert len(client.store.list_questions()) == 1 and "archived_at IS NOT NULL" in client.store.list_questions()[0]
    assert client.store.most_open == 1 and client.counted == []
    # Several refusals are one refusal of ids in general; one, alone or among ids that are fine, keeps its kind.
    with pytest.raises(ValueError) as several:
        await server._dispatch_tool(client, "recall_batch", {"memory_ids": ids})
    assert type(several.value) is IdRefused
    for one in (["0dd5a1ad"], [str(FIRST), "0dd5a1ad"]):
        with pytest.raises(RecallIdRefused) as single:
            await server._dispatch_tool(client, "recall_batch", {"memory_ids": one})
        assert single.value.archived and single.value.facts.endswith("so the fetch tools do not return it.")


@pytest.mark.asyncio
async def test_a_batch_counts_every_place_in_the_list_and_asks_about_the_last_id_too(client):
    # The same archived memory twice, in two spellings, is two refusals of three, not one of three.
    assert await _refusal(client, "recall_batch", {"memory_ids": [str(ARCHIVED_ALONE), ARCHIVED_ALONE.hex, "oops"]}) == (
        "\n".join(["Nothing is returned: 3 of the 3 ids were refused.",
                   "- " + ARCHIVED_WHOLE.format(ARCHIVED_ALONE),
                   "- " + ARCHIVED_WHOLE.format(ARCHIVED_ALONE),
                   "- " + INVALID.format("'oops'"),
                   ARCHIVED_ADVICE]))
    # Two different archived memories are both named, whichever way the store returns them.
    assert await _refusal(client, "recall_batch", {"memory_ids": [str(TWIN_B), str(FIRST), TWIN_A.hex, str(ABSENT)]}) == (
        "\n".join(["Nothing is returned: 2 of the 4 ids were refused.",
                   "- " + ARCHIVED_WHOLE.format(TWIN_B),
                   "- " + ARCHIVED_WHOLE.format(TWIN_A),
                   ARCHIVED_ADVICE]))
    # An archived memory in the last place is found as surely as one in the first, the twentieth included.
    twenty = [str(mid) for mid in (*ACTIVE, FIRST, ARCHIVED_ALONE)]
    assert len(twenty) == 20
    for ids in ([str(FIRST), str(ARCHIVED_ALONE)], [str(ARCHIVED_ALONE), str(FIRST)], twenty):
        assert await _refusal(client, "recall_batch", {"memory_ids": ids}) == (
            f"Nothing is returned: 1 of the {len(ids)} ids was refused. {ARCHIVED_WHOLE.format(ARCHIVED_ALONE)} "
            f"{ARCHIVED_ADVICE}")
    # Refusals keep the order the ids were given in, whatever kind each is; and every archived id is named.
    assert await _refusal(client, "recall_batch", {"memory_ids": ["oops", str(TWIN_B), str(CROWD[1]), str(TWIN_A)]}) == (
        "\n".join(["Nothing is returned: 4 of the 4 ids were refused.",
                   "- " + INVALID.format("'oops'"),
                   "- " + ARCHIVED_WHOLE.format(TWIN_B),
                   "- " + ARCHIVED_WHOLE.format(CROWD[1]),
                   "- " + ARCHIVED_WHOLE.format(TWIN_A),
                   ARCHIVED_ADVICE]))
    # Without an archived memory among the refused, the advice about archived ones is left out.
    plain = await _refusal(client, "recall_batch", {"memory_ids": ["01234567", "nonsense"]})
    assert plain == "\n".join(["Nothing is returned: 2 of the 2 ids were refused.", "- " + NONE.format("01234567"),
                               "- " + INVALID.format("'nonsense'")])
    # Where every id resolved, the statement that would have fetched them is the one that found the
    # archived memory; and in none of these calls was a use counted, of that memory or of the ones beside it.
    assert client.recall_batch_unless_archived.await_count == 4 and client.counted == []


def test_a_refusal_is_a_value_error_whose_words_reach_the_reader_unchanged():
    refusal = RecallIdRefused("Memory X is archived, so the fetch tools do not return it.", archived=True)
    assert isinstance(refusal, IdRefused) and isinstance(refusal, ValueError) and refusal.archived
    # call_tool sends "Error: " and these words, with the error flag set.
    assert server._error_words(refusal) == f"{refusal.facts} {ARCHIVED_ADVICE}"
    plain = RecallIdRefused("Plain.")
    assert not plain.archived and server._error_words(plain) == "Plain."
    assert str(api.archived_refusal(FIRST)) == f"{ARCHIVED_WHOLE.format(FIRST)} {ARCHIVED_ADVICE}"
    several = IdRefused("Nothing is returned: 2 of the 2 ids were refused.\n- One.\n- Two.")
    assert server._error_words(several) == str(several)


# --- what there is for reading an archived memory ----------------------------------------------

NOWHERE = "postgresql://sill:unused@127.0.0.1:59999/sill"   # nothing listens there, and nothing is opened
# One memory's text: well past four hundred characters, with line breaks, a blank line, a letter outside
# ASCII, and space at both ends. All of it has to come back.
WHOLE_TEXT = ("  The orchard book, copied out whole.\n\n"
              + "\n".join(f"Row {n}: a {('pear', 'quince', 'medlar')[n % 3]} tree, grafted in the spring of year {n}."
                          for n in range(1, 25))
              + "\nDéjà noté: the north wall was limed.\t")
# A definition of follow_supersedes, however its name is written: bare, as schema.sql writes it; with its
# schema, as the migrations write a function's name; and with either name in double quotes.
_DEFINES_FOLLOW_SUPERSEDES = re.compile(
    r'CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+(?:"?\w+"?\s*\.\s*)?"?follow_supersedes"?\s*\(', re.IGNORECASE)


def _show(monkeypatch, capsys, store, given):
    """`sill show`, run against the stand-in store: the real command, the real client, its own statements.

    Only the write that counts a use is set aside, and what it was asked to count comes back instead.
    """
    counted = []

    async def count(conn, memory_ids, *, used=False):
        counted.append((list(memory_ids), used))

    @asynccontextmanager
    async def connect(dsn, **kwargs):
        assert dsn == NOWHERE
        yield CognitiveMemory(SimpleNamespace(acquire=store.acquire))

    monkeypatch.setattr(CognitiveMemory, "connect", connect)
    monkeypatch.setattr(CognitiveMemory, "_record_access", staticmethod(count))
    monkeypatch.delenv("SILL_INSTANCE_ENV_FILE", raising=False)
    monkeypatch.setenv("SILL_DB_DSN", NOWHERE)
    store.asked.clear()
    status = sill_cli.main(["show", given])
    said = capsys.readouterr()
    return status, said.out, said.err, counted


def _statements(store):
    """What a run asked of the store, in order, each statement named for what it is for."""
    kinds = {"BETWEEN": "prefix", "LEFT JOIN episodic_memories": "fetch",
             "archived_at IS NOT NULL": "archived", "archived_at IS NULL AS active": "state"}
    return [next(kind for mark, kind in kinds.items() if mark in sql) for sql in store.asked]


def _first_match(text, pattern):
    """Postgres's `substring(text from 'pattern')` for a pattern with one group: what the group matched first."""
    found = re.search(pattern, text) if text is not None else None
    return found.group(1) if found else None


def _what_follow_supersedes_returns(definition, memory_id, memories):
    """The rows one definition of follow_supersedes returns for a memory: its query, run on sqlite.

    `definition` starts at CREATE. The function is one RETURN QUERY, and that query is run as it is
    written but for what sqlite spells another way: a cast is dropped, ILIKE is sqlite's LIKE,
    `substring(text from 'pattern')` and `LEFT(text, count)` are supplied as functions, and the
    function's arguments are bound by name. Each row comes back under the names the function declares in
    RETURNS TABLE, in its order, which is how Postgres hands it to the caller. A definition that cannot be
    run this way raises here. It then has to be read against the advice by hand, and this stand-in
    extended to run it.

    `memories` are rows of id, created_at, archived_at, content, archive_reason and supersedes_id.
    """
    signature, tag, rest = re.split(r"(\$\w*\$)", definition, maxsplit=1)
    arguments = [argument.split()[0] for argument in signature[signature.index("(") + 1:].partition(")")[0].split(",")]
    columns = re.search(r"RETURNS\s+TABLE\s*\((.*?)\)", signature, re.IGNORECASE | re.DOTALL).group(1)
    columns = [column.split()[0] for column in columns.split(",")]
    query = re.split(r"\bRETURN\s+QUERY\b", rest.partition(tag)[0], flags=re.IGNORECASE)[1]
    query = re.sub(r";\s*END\s*;?\s*$", "", query, flags=re.IGNORECASE)     # the function's own END, after the query
    query = re.sub(r"substring\((.+?)\s+from\s+('[^']*')\)", r"first_match(\1, \2)", query, flags=re.IGNORECASE)
    query = re.sub(r"\bLEFT\s*\(", "first_characters(", query, flags=re.IGNORECASE)     # not the LEFT of a join
    query = re.sub(r"\bILIKE\b", "LIKE", query, flags=re.IGNORECASE)
    query = re.sub(r"::\w+", "", query)
    for name in arguments:
        query = re.sub(rf"\b{name}\b", f":{name}", query)
    db = sqlite3.connect(":memory:")
    try:
        db.create_function("first_match", 2, _first_match)
        db.create_function("first_characters", 2, lambda text, count: None if text is None else text[:count])
        db.execute("CREATE TABLE memories (id TEXT PRIMARY KEY, type TEXT DEFAULT 'semantic', created_at TEXT, "
                   "archived_at TEXT, importance REAL DEFAULT 0.5, content TEXT, archive_reason TEXT, "
                   "supersedes_id TEXT)")
        db.executemany("INSERT INTO memories (id, created_at, archived_at, content, archive_reason, supersedes_id) "
                       "VALUES (?, ?, ?, ?, ?, ?)", memories)
        rows = db.execute(query, dict(zip(arguments, (memory_id, 10), strict=True))).fetchall()
    finally:
        db.close()
    return [dict(zip(columns, row, strict=True)) for row in rows]


def _hold_the_advice_to(definition):
    """Hold each clause of what the advice says of follow_supersedes to what one definition of it returns."""
    (cut,) = map(int, re.findall(r"gives the first (\d+) characters of it", ARCHIVED_ADVICE))
    assert len(WHOLE_TEXT) > 2 * cut
    replaced, later, retired = str(ARCHIVED_ALONE), "5ca1ab1e-0000-4000-8000-000000000001", str(TWIN_A)
    memories = [(replaced, "2026-12-01", "2026-12-25", WHOLE_TEXT, f"superseded by {later}", None),
                (later, "2026-12-25", None, "A later note.", None, None),
                (retired, "2026-12-02", "2026-12-26", "Kept for the record.", None, None)]
    own, *others = _what_follow_supersedes_returns(definition, replaced, memories)
    # "Follow_supersedes with its full id gives the first 400 characters of it": of an archived memory,
    # which is there to be given, and no more of it and no less.
    assert (own["memory_id"], own["direction"], own["content"]) == (replaced, "self", WHOLE_TEXT[:cut])
    # "Its archive reason if one was recorded."
    assert own["archive_reason"] == f"superseded by {later}"
    # "And its possible successors."
    assert [(row["memory_id"], row["direction"]) for row in others] == [(later, "successor")]
    # An archived memory with no reason recorded and nothing after it answers for itself alone.
    (alone,) = _what_follow_supersedes_returns(definition, retired, memories)
    assert (alone["memory_id"], alone["direction"], alone["content"], alone["archive_reason"]) == (
        retired, "self", "Kept for the record.", None)


def _hold_the_advice_to_every_definition(paths):
    """Hold the advice to follow_supersedes as each of these files defines it; return the files that do.

    schema.sql writes the name bare, a migration writes `public.follow_supersedes(`, and either name may
    stand in double quotes: all are definitions. Each is run for an archived memory, and has to return
    what the advice says the tool gives. Looking for pieces of text in the function let through a
    function that had them and returned something else.
    """
    defined = []
    for path in paths:
        text = path.read_text()
        for found in _DEFINES_FOLLOW_SUPERSEDES.finditer(text):
            try:
                _hold_the_advice_to(text[found.start():])
            except Exception as exc:
                raise AssertionError(f"{path.name}: follow_supersedes as this file defines it does not return what "
                                     f"the advice says, or could not be run here to see ({exc!r})") from exc
            defined.append(path.name)
    return defined


def test_the_advice_promises_only_what_sill_can_keep(monkeypatch, capsys, store):
    # Where the server has no instance file to name, the command is bare, and a bare command reads whatever
    # store its shell selects. So the advice says when the command does what is said of it.
    assert ARCHIVED_ADVICE == api.archived_advice() == (
        "To read an archived memory: in a shell, `sill show <its id>` prints it whole, marked archived, when it "
        "is run with this same store's settings; from these tools, follow_supersedes with its full id gives the "
        "first 400 characters of it, its archive reason if one was recorded, and its possible successors.")
    # A server that was started with an instance file gives the command with that file. The file selects
    # the server's store wherever the command is run, so nothing more has to be said of it. Each command is
    # run as it is printed further down: test_the_command_in_the_advice_reads_the_store_the_server_reads,
    # and test_the_bare_command_reads_the_store_its_shell_selects_which_is_why_the_advice_says_when_it_holds.
    assert api.archived_advice(Path("/srv/sill/backend/.env")) == (
        "To read an archived memory: in a shell, `sill show <its id> --env-file /srv/sill/backend/.env` prints "
        "it whole, marked archived; from these tools, follow_supersedes with its full id gives the first 400 "
        "characters of it, its archive reason if one was recorded, and its possible successors.")

    # "In a shell, `sill show <its id>` prints it whole, marked archived, when it is run with this same
    # store's settings." `sill` is the command an install puts on the path, and this is that command run
    # against the stand-in store, which is the only store its settings name: with the whole id a refusal
    # gives, and with the short id the reader began with.
    assert 'sill = "sill_cli:main"' in (BACKEND / "pyproject.toml").read_text()
    assert len(WHOLE_TEXT) > 2 * 400
    store.put(ARCHIVED_ALONE, WHOLE_TEXT, "2026-12-25 08:30:12", "replaced by a later note")
    for its_id in (str(ARCHIVED_ALONE), "0dd5a1ad"):
        status, out, err, _ = _show(monkeypatch, capsys, store, its_id)
        marked, _, text = out.partition("\n")
        assert (status, err, text) == (0, "", WHOLE_TEXT + "\n")
        assert marked.startswith(f"Memory {ARCHIVED_ALONE} is archived (")

    # "From these tools, follow_supersedes with its full id": it is one of them, and it takes a whole id only.
    assert "follow_supersedes" in {tool.name for tool in server._tools()}
    assert ("follow_supersedes", "memory_id") in {(name, key) for name, key, _, _ in MEMORY_ID_TOOLS}

    # "Gives the first 400 characters of it, its archive reason if one was recorded, and its possible
    # successors": as schema.sql defines the function, and as any migration defines it again. Each
    # definition is run for an archived memory, and these are what it returns.
    sql_files = [BACKEND / "schema.sql", *sorted((BACKEND / "migrations").glob("*.sql"))]
    assert "schema.sql" in _hold_the_advice_to_every_definition(sql_files)
    # Nor does the statement that calls it leave a row out: it has no condition of its own, in any case
    # of letters.
    (statement,) = re.findall(r'"(SELECT r\.\*[^"]*)"', inspect.getsource(CognitiveMemory.follow_supersedes))
    assert "FROM follow_supersedes($1::uuid, $2::int)" in statement
    assert not re.search(r"\bwhere\b|archived_at", statement, re.IGNORECASE)

    # Where a document says how much follow_supersedes shows, it gives the same number.
    (cut,) = re.findall(r"gives the first (\d+) characters of it", ARCHIVED_ADVICE)
    said = {name: re.findall(r"`follow_supersedes`[^.]*?\bfirst (\d+) characters",
                             " ".join((REPOSITORY / name).read_text().split()))
            for name in ("README.md", "docs/concepts.md", "docs/hooks.md")}
    assert all(set(numbers) <= {cut} for numbers in said.values()) and said["docs/concepts.md"] == [cut], said


_BARE = "CREATE OR REPLACE FUNCTION follow_supersedes("


def _follow_supersedes_as_schema_sql_defines_it():
    schema = (BACKEND / "schema.sql").read_text()
    return schema[schema.index(_BARE):].partition("$$;")[0] + "$$;\n"


@pytest.mark.parametrize("written", [
    "CREATE OR REPLACE FUNCTION public.follow_supersedes(",   # as the migrations write a function's name
    "CREATE FUNCTION public.follow_supersedes (",
    "create or replace function\n    follow_supersedes(",
    'CREATE OR REPLACE FUNCTION public."follow_supersedes"(',   # a name in double quotes is the same name
    'CREATE OR REPLACE FUNCTION "public"."follow_supersedes" (',
    'CREATE FUNCTION "follow_supersedes"(',
    "CREATE OR REPLACE FUNCTION public . follow_supersedes(",
])
def test_a_later_definition_of_follow_supersedes_is_held_to_the_advice_however_its_name_is_written(tmp_path, written):
    definition = _follow_supersedes_as_schema_sql_defines_it()
    (cut,) = re.findall(r"LEFT\(m\.content, (\d+)\) AS content", definition)
    # The same function again, its name written another way: it is seen, and it agrees with the advice.
    later = tmp_path / "099_follow_supersedes_again.sql"
    later.write_text("-- A later migration.\n" + definition.replace(_BARE, written))
    assert _hold_the_advice_to_every_definition([BACKEND / "schema.sql", later]) == ["schema.sql", later.name]
    # With another cut it no longer gives what the advice says it gives, and the check names the file.
    later.write_text(later.read_text().replace(f"LEFT(m.content, {cut})", f"LEFT(m.content, {int(cut) - 100})"))
    with pytest.raises(AssertionError, match=later.name):
        _hold_the_advice_to_every_definition([BACKEND / "schema.sql", later])


# follow_supersedes with one thing changed, so that it no longer returns what the advice says it gives. While
# the check looked for pieces of text somewhere in the function, the last four of these passed it under any
# name, and every one of them passed it under a name in double quotes, which it did not see.
NO_LONGER_AS_THE_ADVICE_SAYS = {
    "a shorter cut": ("LEFT(m.content, 400)", "LEFT(m.content, 300)"),
    "no cut": ("LEFT(m.content, 400)", "m.content"),
    "no archive reason": ("        m.archive_reason,\n", "        NULL::text AS archive_reason,\n"),
    "archived memories left out, in small letters": (
        "JOIN memories m ON m.id = d.id", "JOIN memories m ON m.id = d.id WHERE m.archived_at is null"),
    "no successors": ("WHERE e.predecessor = p_memory_id", "WHERE false"),
    "the content and the reason in each other's places": (
        "LEFT(m.content, 400) AS content,\n        m.archive_reason,",
        "m.archive_reason,\n        LEFT(m.content, 400) AS content,"),
}


@pytest.mark.parametrize("change", NO_LONGER_AS_THE_ADVICE_SAYS.values(), ids=NO_LONGER_AS_THE_ADVICE_SAYS.keys())
@pytest.mark.parametrize("written", [_BARE, 'CREATE OR REPLACE FUNCTION public."follow_supersedes"('])
def test_a_definition_that_no_longer_returns_what_the_advice_says_is_not_let_through(tmp_path, change, written):
    definition = _follow_supersedes_as_schema_sql_defines_it()
    old, new = change
    assert definition.count(old) == 1    # the change is made, and made once
    later = tmp_path / "099_follow_supersedes_changed.sql"
    later.write_text("-- A later migration.\n" + definition.replace(old, new).replace(_BARE, written))
    with pytest.raises(AssertionError, match=later.name):
        _hold_the_advice_to_every_definition([BACKEND / "schema.sql", later])


def test_a_definition_that_cannot_be_run_here_is_not_taken_for_one_that_is_fine(tmp_path):
    # Postgres reads this as the same cut. The stand-in cannot run it, so the check cannot see what the
    # function returns, and it says so instead of passing: someone has to read the definition.
    definition = _follow_supersedes_as_schema_sql_defines_it()
    assert definition.count("LEFT(m.content, 400)") == 1
    later = tmp_path / "099_follow_supersedes_respelled.sql"
    later.write_text(definition.replace("LEFT(m.content, 400)", "SUBSTRING(m.content FOR 400)"))
    with pytest.raises(AssertionError, match=f"{later.name}: .* could not be run here"):
        _hold_the_advice_to_every_definition([later])


@pytest.mark.asyncio
async def test_follow_supersedes_answers_for_a_chain_that_has_a_row_with_no_importance():
    # The advice sends a reader to this tool with an archived memory's id. The importance column takes a
    # null, and one row on the chain without an importance used to cost the whole answer a TypeError.
    later = UUID("5ca1ab1e-0000-4000-8000-000000000001")
    written, replaced = datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 25, tzinfo=timezone.utc)
    chain = [
        dict(memory_id=ARCHIVED_ALONE, direction="self", depth=0, memory_type="semantic", created_at=written,
             archived_at=replaced, importance=None, content="An earlier note.",
             archive_reason=f"superseded by {later}", successor_id=later, successor_pointer="5ca1ab1e"),
        dict(memory_id=later, direction="successor", depth=1, memory_type="semantic", created_at=replaced,
             archived_at=None, importance=0.75, content="A later note.", archive_reason=None,
             successor_id=None, successor_pointer=None),
    ]

    class Connection:
        async def fetch(self, sql, memory_id, max_depth):
            assert "FROM follow_supersedes($1::uuid, $2::int)" in sql
            assert (memory_id, max_depth) == (ARCHIVED_ALONE, 10)
            return chain

    @asynccontextmanager
    async def acquire():
        yield Connection()

    found = await server._dispatch_tool(CognitiveMemory(SimpleNamespace(acquire=acquire)), "follow_supersedes",
                                        {"memory_id": str(ARCHIVED_ALONE)})
    assert [(row["id"], row["direction"], row["importance"]) for row in found] == [
        (str(ARCHIVED_ALONE), "self", None), (str(later), "successor", 0.75)]
    # The rest of the row without an importance is all there, and it goes to the client as JSON's null.
    assert (found[0]["content"], found[0]["archive_reason"], found[0]["successor_id"]) == (
        "An earlier note.", f"superseded by {later}", str(later))
    assert json.loads(json.dumps(server._jsonable(found)))[0]["importance"] is None


# --- the store that the command in the advice reads ---------------------------------------------

def _what_sill_mcp_starts(monkeypatch, argv):
    """What `sill-mcp` with these arguments hands to the server it starts: the address of the store, and the
    instance file that selected the store, if one did. Nothing is started."""
    started = []

    async def run(dsn, env_file=None):
        started.append((dsn, env_file))

    monkeypatch.setattr(server, "_run_server", run)
    monkeypatch.setattr(server, "load_dotenv", lambda: None)    # a .env beside the code is not this test's
    assert server.main(argv) == 0
    (handed,) = started
    return handed


def _run_as_printed(monkeypatch, capsys, stores, advice, its_id):
    """Run the command that an advice gives, as a shell would, with an id in place of "<its id>".

    Returns the address of the store it asked for, its status, what it printed, and the uses it asked that
    store to record. Nothing is opened. `stores` is one stand-in store, which answers whatever address is
    asked for, or the stand-in store at each address.
    """
    (command,) = re.findall(r"`(sill show [^`]*)`", advice)
    words = shlex.split(command.replace("<its id>", str(its_id)))
    assert words[0] == "sill"
    asked_for, counted = [], []

    async def count(conn, memory_ids, *, used=False):
        counted.append((list(memory_ids), used))

    @asynccontextmanager
    async def connect(dsn, **kwargs):
        asked_for.append(dsn)
        store = stores[dsn] if isinstance(stores, dict) else stores
        yield CognitiveMemory(SimpleNamespace(acquire=store.acquire))

    monkeypatch.setattr(CognitiveMemory, "connect", connect)
    monkeypatch.setattr(CognitiveMemory, "_record_access", staticmethod(count))
    status = sill_cli.main(words[1:])
    said = capsys.readouterr()
    (dsn,) = asked_for
    return dsn, status, said.out, said.err, counted


def test_the_command_in_the_advice_reads_the_store_the_server_reads(monkeypatch, capsys, store, tmp_path):
    store.put(ARCHIVED_ALONE, "Kept for the record.", "2026-12-25", None)
    printed = (f"Memory {ARCHIVED_ALONE} is archived (since 2026-12-25 00:00:00+00:00; no reason recorded). "
               "Its text:\nKept for the record.\n")
    # A second store beside a first one, with an instance file of its own, in a folder whose name has a space.
    instance = tmp_path / "second copy" / ".env"
    instance.parent.mkdir()
    instance.write_text("POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT=59999\nPOSTGRES_DB=second\n")
    # The shell that a reader pastes into names the first store, in every way a shell can name one.
    first = tmp_path / "first.env"
    first.write_text("POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT=59998\n")
    monkeypatch.setenv("SILL_INSTANCE_ENV_FILE", str(first))
    monkeypatch.setenv("SILL_DB_DSN", "postgresql://sill:unused@127.0.0.1:59997/first")
    monkeypatch.setenv("POSTGRES_PORT", "59996")
    monkeypatch.setenv("PGPORT", "59995")

    # Started with its instance file, the server reads the store that the file selects, and its advice
    # gives the command with the file. Run as printed, in that shell, the command asks for the same store.
    dsn, env_file = _what_sill_mcp_starts(monkeypatch, ["--env-file", str(instance)])
    assert (dsn, env_file) == ("postgresql://sill:sill_password@127.0.0.1:59999/second", instance)
    advice = api.archived_advice(env_file)
    quoted = shlex.quote(str(instance))
    assert quoted != str(instance)      # the space has to be quoted for a shell
    assert advice == (
        f"To read an archived memory: in a shell, `sill show <its id> --env-file {quoted}` prints it whole, "
        "marked archived; from these tools, follow_supersedes with its full id gives the first 400 characters of "
        "it, its archive reason if one was recorded, and its possible successors.")
    assert _run_as_printed(monkeypatch, capsys, store, advice, ARCHIVED_ALONE) == (dsn, 0, printed, "", [])
    # The bare command, in that shell, asks for the first store: this is what the file in the command is
    # for, and why an advice that can only give the bare command says when it holds.
    assert _run_as_printed(monkeypatch, capsys, store, ARCHIVED_ADVICE, ARCHIVED_ALONE)[0] == (
        "postgresql://sill:sill_password@127.0.0.1:59998/sill")

    # Started with no instance file, the server reads the store that its own settings name, and has no file
    # to give. In a shell with this same store's settings the bare command asks for the same store, and
    # does there what the advice says of it.
    monkeypatch.delenv("SILL_INSTANCE_ENV_FILE")
    dsn, env_file = _what_sill_mcp_starts(monkeypatch, [])
    assert (dsn, env_file) == ("postgresql://sill:unused@127.0.0.1:59997/first", None)
    assert api.archived_advice(env_file) == ARCHIVED_ADVICE
    assert ("in a shell, `sill show <its id>` prints it whole, marked archived, when it is run with this same "
            "store's settings;") in ARCHIVED_ADVICE
    assert _run_as_printed(monkeypatch, capsys, store, ARCHIVED_ADVICE, ARCHIVED_ALONE) == (dsn, 0, printed, "", [])


@pytest.fixture
def other_store():
    other = _Store()
    yield other
    other.db.close()


def test_the_bare_command_reads_the_store_its_shell_selects_which_is_why_the_advice_says_when_it_holds(
        monkeypatch, capsys, store, other_store, tmp_path):
    # One id in two stores, as after one store was copied to make a second. The memory was then archived in
    # the copy, which the server reads. It is still active in the original, which the reader's shell selects.
    copy = "postgresql://sill:unused@127.0.0.1:59999/copy"
    original = "postgresql://sill:unused@127.0.0.1:59999/original"
    stores = {copy: store, original: other_store}
    store.put(FIRST, "Withdrawn in the copy.", "2026-12-25", "withdrawn")
    other_store.put(FIRST, "Still current in the original.")
    archived_in_the_copy = (f"Memory {FIRST} is archived (since 2026-12-25 00:00:00+00:00; reason: 'withdrawn'). "
                            "Its text:\nWithdrawn in the copy.\n")
    instance = tmp_path / "copy.env"
    instance.write_text("POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT=59998\n")
    monkeypatch.delenv("SILL_INSTANCE_ENV_FILE", raising=False)

    # The server is started with the copy's address and no instance file; or with an instance file and a
    # --dsn beside it, which takes the file's place, so that the file no longer says which store this is.
    # Either way the server has no file to put in the command, and its refusal gives the bare command with
    # the condition it holds on.
    for argv in (["--dsn", copy], ["--env-file", str(instance), "--dsn", copy]):
        monkeypatch.setenv("SILL_DB_DSN", original)
        dsn, env_file = _what_sill_mcp_starts(monkeypatch, argv)
        assert (dsn, env_file) == (copy, None)
        served = CognitiveMemory(SimpleNamespace(acquire=stores[dsn].acquire))
        served.archived_advice = api.archived_advice(env_file)      # as the server puts it on its client
        refusal = asyncio.run(_refusal(served, "recall_by_id", {"memory_id": str(FIRST)}))
        assert refusal == f"{ARCHIVED_WHOLE.format(FIRST)} {ARCHIVED_ADVICE}"
        assert ("in a shell, `sill show <its id>` prints it whole, marked archived, when it is run with this "
                "same store's settings;") in refusal

        # Run as printed in the reader's shell, whose settings select the original, the command succeeds
        # there. It prints the memory that is still active in that store, with no line to say that this is
        # not the archived one, and it asks that store to record a use of it.
        assert _run_as_printed(monkeypatch, capsys, stores, refusal, FIRST) == (
            original, 0, "Still current in the original.\n", "", [([FIRST], True)])
        # Run with this same store's settings, it prints the archived memory whole, marked archived, and
        # asks for no use to be recorded.
        monkeypatch.setenv("SILL_DB_DSN", copy)
        assert _run_as_printed(monkeypatch, capsys, stores, refusal, FIRST) == (copy, 0, archived_in_the_copy, "", [])

    # Nor are this same store's settings simply the server's own environment. Started with no arguments,
    # the server reads the store that SILL_DB_DSN names. In that very environment the command reads first
    # the instance file that SILL_INSTANCE_ENV_FILE names, which can be another store's.
    monkeypatch.setenv("SILL_DB_DSN", copy)
    monkeypatch.setenv("SILL_INSTANCE_ENV_FILE", str(instance))
    assert _what_sill_mcp_starts(monkeypatch, []) == (copy, None)
    assert _run_as_printed(monkeypatch, capsys, store, ARCHIVED_ADVICE, FIRST)[0] == (
        "postgresql://sill:sill_password@127.0.0.1:59998/sill")


@pytest.mark.asyncio
async def test_every_refusal_that_gives_the_advice_gives_the_one_on_the_client_that_was_asked(client):
    here = api.archived_advice(Path("/srv/sill two/backend/.env"))
    assert "`sill show <its id> --env-file '/srv/sill two/backend/.env'`" in here
    # A client has the bare advice until a server puts its own there, which is all a server does about it.
    assert client.archived_advice == ARCHIVED_ADVICE
    client.archived_advice = here
    whole, by_prefix = ARCHIVED_WHOLE.format(ARCHIVED_ALONE), ARCHIVED_ONE.format("0dd5a1ad", ARCHIVED_ALONE)
    shared = (f"Prefix 33333333 is shared by more than one memory: {ACTIVE_BESIDE_ONE} (active), "
              f"{ARCHIVED_BESIDE_ACTIVE} (archived). {ALIKE}")
    for name, args, said in [
        ("recall_by_id", {"memory_id": "0dd5a1ad"}, by_prefix),
        ("recall_by_id", {"memory_id": str(ARCHIVED_ALONE)}, whole),
        ("recall_by_id", {"memory_id": "33333333"}, shared),
        ("recall_batch", {"memory_ids": ["0dd5a1ad"]}, by_prefix),
        ("recall_batch", {"memory_ids": [str(ARCHIVED_ALONE)]}, whole),
        ("recall_batch", {"memory_ids": [str(FIRST), str(ARCHIVED_ALONE)]},
         "Nothing is returned: 1 of the 2 ids was refused. " + whole),
        ("batch", {"operations": [{"name": "recall_by_id", "arguments": {"memory_id": "0dd5a1ad"}}]},
         "operation 1 of 1 (recall_by_id): " + by_prefix),
    ]:
        assert await _refusal(client, name, args) == f"{said} {here}"
    # Several refusals: the advice once, on the last line.
    assert await _refusal(client, "recall_batch", {"memory_ids": [str(ARCHIVED_ALONE), "33333333", "nonsense"]}) == (
        "\n".join(["Nothing is returned: 3 of the 3 ids were refused.", "- " + whole, "- " + shared,
                   "- " + INVALID.format("'nonsense'"), here]))
    # A refusal that is not about an archived memory gives no advice, as before.
    assert await _refusal(client, "recall_by_id", {"memory_id": "01234567"}) == NONE.format("01234567")
    # And a client that no server has touched still gives the bare advice: what was put on the other one
    # is on that one alone.
    untouched = CognitiveMemory(SimpleNamespace(acquire=client.store.acquire))
    assert await _refusal(untouched, "recall_by_id", {"memory_id": "0dd5a1ad"}) == f"{by_prefix} {ARCHIVED_ADVICE}"


@pytest.mark.asyncio
async def test_servers_that_run_together_in_one_process_each_give_their_own_advice(store, monkeypatch):
    # The real server function, three times over, each held open where the library would wait on its
    # input, and each asked through the handler it registered with the library. While the advice was kept
    # where every server could reach it, a server gave the advice of whichever had started last, and the
    # bare advice once any other had stopped.
    from mcp import types
    from mcp.server import Server, stdio

    async def close():
        pass

    async def create(dsn):
        assert dsn == NOWHERE
        return CognitiveMemory(SimpleNamespace(acquire=store.acquire, close=close))

    held, servers = asyncio.Queue(), []

    async def run(self, read_stream, write_stream, options, *args, **kwargs):
        let_go = asyncio.Event()
        await held.put((self, let_go))
        await let_go.wait()

    @asynccontextmanager
    async def no_input():
        yield None, None

    monkeypatch.setattr(CognitiveMemory, "create", create)
    monkeypatch.setattr(Server, "run", run)
    monkeypatch.setattr(stdio, "stdio_server", no_input)

    async def start(env_file):
        """Start a server; return what it registered with the library once it is waiting on its input."""
        running = asyncio.ensure_future(server._run_server(NOWHERE, env_file=env_file))
        up = asyncio.ensure_future(held.get())
        await asyncio.wait({running, up}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
        if not up.done():
            up.cancel()
            raise AssertionError(f"the server did not come up: {running.exception() if running.done() else 'no word'}")
        registered, let_go = up.result()
        servers.append((running, let_go))
        return registered

    async def stop(these):
        for _, let_go in these:
            let_go.set()
        await asyncio.wait_for(asyncio.gather(*(running for running, _ in these)), 5)

    async def said(registered, name, arguments):
        answer = await registered.request_handlers[types.CallToolRequest](types.CallToolRequest(
            method="tools/call", params=types.CallToolRequestParams(name=name, arguments=arguments)))
        (content,) = answer.root.content
        assert answer.root.isError
        return content.text

    whole = ARCHIVED_WHOLE.format(ARCHIVED_ALONE)

    async def refusals(registered):
        return (await said(registered, "recall_by_id", {"memory_id": str(ARCHIVED_ALONE)}),
                await said(registered, "recall_batch", {"memory_ids": [str(ARCHIVED_ALONE), "nonsense"]}))

    def with_advice(advice):
        return (f"Error: {whole} {advice}",
                "\n".join(["Error: Nothing is returned: 2 of the 2 ids were refused.", "- " + whole,
                           "- " + INVALID.format("'nonsense'"), advice]))

    one, two = Path("/srv/one/.env"), Path("/srv/two/.env")
    assert len({api.archived_advice(one), api.archived_advice(two), ARCHIVED_ADVICE}) == 3
    try:
        first = await start(one)
        assert await refusals(first) == with_advice(api.archived_advice(one))
        # A second server with another instance file, and a third with none, start while the first runs.
        second, third = await start(two), await start(None)
        for registered, advice in ((first, api.archived_advice(one)), (second, api.archived_advice(two)),
                                   (third, ARCHIVED_ADVICE)):
            assert await refusals(registered) == with_advice(advice)
        # The others stop, and the first still gives its own.
        await stop(servers[1:])
        assert await refusals(first) == with_advice(api.archived_advice(one))
    finally:
        await stop(servers)


# A memory server over a store that holds one memory, which is archived. It is started as a client starts
# one: as a process, through `main`, with the arguments the client's registration gives it.
WIRE_SERVER = f"""
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

import sill_mcp_server as server

ARCHIVED = UUID("{ARCHIVED_ALONE}")


class Connection:
    async def fetch(self, sql, ids):
        when = datetime(2026, 12, 25, tzinfo=timezone.utc)
        return [dict(id=ARCHIVED, archived_at=when)] if ARCHIVED in ids else []

    async def fetchrow(self, sql, memory_id):
        return dict(active=False) if "AS active" in sql and memory_id == ARCHIVED else None


@asynccontextmanager
async def acquire():
    yield Connection()


async def close():
    pass


async def create(dsn):
    return server.CognitiveMemory(SimpleNamespace(acquire=acquire, close=close))


server.CognitiveMemory.create = create
raise SystemExit(server.main(sys.argv[1:]))
"""


def _over_the_wire(tmp_path, arguments, calls):
    """Start WIRE_SERVER with these arguments and make these calls through the MCP library's own client.

    Returns the text of each answer. Every call has to come back flagged as an error, or this raises.
    """
    script = REPOSITORY / ".github/scripts/v03_upgrade_rehearsal.py"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"mcpServers": {"sill": {
        "command": sys.executable, "args": ["-c", WIRE_SERVER, *arguments]}}}))
    calls = [dict(tool=tool, args=args, expect_error=True) for tool, args in calls]
    return asyncio.run(runpy.run_path(str(script))["mcp_calls"](registry, calls, 20))["results"]


def test_what_a_client_is_sent_is_the_tools_own_sentence_and_the_command_for_this_servers_store(
        tmp_path, monkeypatch):
    from functools import partial

    from mcp.client import stdio

    # The SDK can capture a previous test's in-memory stderr at import time.
    monkeypatch.setattr(stdio, "stdio_client", partial(stdio.stdio_client, errlog=sys.stderr))
    instance = tmp_path / "second copy" / ".env"
    instance.parent.mkdir()
    instance.write_text("POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT=59999\n")
    archived, whole = str(ARCHIVED_ALONE), ARCHIVED_WHOLE.format(ARCHIVED_ALONE)

    none, too_many, by_batch, by_id = _over_the_wire(tmp_path, ["--env-file", str(instance)], [
        ("recall_batch", {"memory_ids": []}),
        ("recall_batch", {"memory_ids": ["7" * 500] * 21}),
        ("recall_batch", {"memory_ids": [archived]}),
        ("recall_by_id", {"memory_id": archived}),
    ])
    # A list of the wrong length: the tool's sentence, with its limits, and the list not sent back.
    assert none == "Error: recall_batch takes from 1 to 20 ids in one call and got 0."
    assert too_many == "Error: recall_batch takes from 1 to 20 ids in one call and got 21."
    # A server that was started with an instance file: the command with that file, from both fetch tools.
    here = api.archived_advice(instance)
    assert f"`sill show <its id> --env-file {shlex.quote(str(instance))}`" in here
    assert by_batch == by_id == f"Error: {whole} {here}"

    # A server that was started without one: the bare command.
    (bare,) = _over_the_wire(tmp_path, ["--dsn", NOWHERE], [("recall_batch", {"memory_ids": [archived]})])
    assert bare == f"Error: {whole} {ARCHIVED_ADVICE}"


# --- `sill show`, which reads an archived memory whole -----------------------------------------

def test_sill_show_prints_an_active_memory_as_it_always_did_and_counts_the_use(monkeypatch, capsys, store):
    store.put(FIRST, WHOLE_TEXT)
    for given in (str(FIRST), FIRST.hex.upper(), "{" + str(FIRST) + "}", FIRST.urn, f"  {FIRST}\n"):
        # The text and a line break on standard output, nothing else anywhere, and the use counted once.
        assert _show(monkeypatch, capsys, store, given) == (0, WHOLE_TEXT + "\n", "", [([FIRST], True)])
        # One statement, the fetch, which returns only a memory that is not archived. A whole id is not looked up.
        assert _statements(store) == ["fetch"] and "AND m.archived_at IS NULL" in store.asked[0]


def test_sill_show_prints_an_active_memory_whether_or_not_its_use_is_recorded(monkeypatch, capsys, caplog, store):
    # What the command's help says of itself, and no more than it can keep: the write that records a use
    # is the real one here, and the store refuses it.
    with pytest.raises(SystemExit):
        sill_cli.main(["show", "--help"])
    assert ("Reading an active memory asks the store to record an explicit use, and the memory is printed "
            "whether or not that is recorded.") in " ".join(capsys.readouterr().out.split())
    # The one line about the command in `sill --help`, and the program's account of itself at the head of
    # its file, say the same and no more: the store is asked.
    with pytest.raises(SystemExit):
        sill_cli.main(["--help"])
    summary, account = " ".join(capsys.readouterr().out.split()), " ".join(sill_cli.__doc__.split())
    assert ("Read a memory by ID, asking the store to record an explicit use of an active one; an archived one "
            "is printed too, marked archived") in summary
    assert ("Asks the store to record an explicit use of an active memory, and prints it whether or not that is "
            "recorded; prints an archived memory too, marked archived.") in account
    assert "record explicit use" not in summary + account
    store.put(FIRST, WHOLE_TEXT)
    asked = []

    def transaction():
        asked.append("to record a use")
        raise PermissionError("synthetic: this reader may not write")

    @asynccontextmanager
    async def connect(dsn, **kwargs):
        assert dsn == NOWHERE
        yield CognitiveMemory(SimpleNamespace(acquire=store.acquire))

    monkeypatch.setattr(store, "transaction", transaction, raising=False)
    monkeypatch.setattr(store, "terminate", lambda: None, raising=False)
    monkeypatch.setattr(CognitiveMemory, "connect", connect)
    monkeypatch.delenv("SILL_INSTANCE_ENV_FILE", raising=False)
    monkeypatch.setenv("SILL_DB_DSN", NOWHERE)
    with caplog.at_level(logging.WARNING, logger="cognitive_memory_api"):
        assert sill_cli.main(["show", str(FIRST)]) == 0
    assert capsys.readouterr().out == WHOLE_TEXT + "\n" and asked == ["to record a use"]
    assert "Memory use telemetry failed (PermissionError)" in caplog.text


def test_sill_show_takes_the_short_id_a_recall_block_prints(monkeypatch, capsys, store):
    store.put(LAST, "The key is under the third pot.")
    for given in ("ffffffff", "FFFFFFFF-ffff", " ffffffff\n"):
        assert _show(monkeypatch, capsys, store, given) == (
            0, "The key is under the third pot.\n", "", [([LAST], True)])
        assert _statements(store) == ["prefix", "fetch"] and store.asked[0] == api._PREFIX_ROWS_SQL


def test_sill_show_prints_an_archived_memory_whole_under_a_first_line_that_says_it_is_archived(
        monkeypatch, capsys, store):
    store.put(ARCHIVED_ALONE, WHOLE_TEXT, "2026-12-25 08:30:12.345678", f"superseded by {FIRST}")
    first_line = (f"Memory {ARCHIVED_ALONE} is archived (since 2026-12-25 08:30:12+00:00; "
                  f"reason: 'superseded by {FIRST}'). Its text:")
    for given, asked in [(str(ARCHIVED_ALONE), ["fetch", "archived"]),
                         (ARCHIVED_ALONE.hex.upper(), ["fetch", "archived"]),
                         ("0dd5a1ad", ["prefix", "fetch", "archived"]),
                         (" 0DD5A1AD-1111 ", ["prefix", "fetch", "archived"])]:
        status, out, err, counted = _show(monkeypatch, capsys, store, given)
        assert (status, err) == (0, "") and out == f"{first_line}\n{WHOLE_TEXT}\n"
        # The fetch found nothing, as it does for every archived memory; the read that found it counts no
        # use, so nothing is written to an archived row.
        assert _statements(store) == asked and counted == []
    assert store.asked[-1] == ("SELECT content, archived_at, archive_reason FROM memories "
                               "WHERE id = $1 AND archived_at IS NOT NULL")
    # After its first line an archived memory is printed exactly as an active one is.
    store.put(FIRST, WHOLE_TEXT)
    assert out == first_line + "\n" + _show(monkeypatch, capsys, store, str(FIRST))[1]


@pytest.mark.parametrize("reason, why", [
    (None, "no reason recorded"),
    ("", "no reason recorded"),            # what `forget` records when it is given no reason
    (" \n", "no reason recorded"),
    ("retired", "reason: 'retired'"),
    (" retired,\tin haste ", "reason: ' retired,\\tin haste '"),   # as it was recorded, space and all
    ("released: home goal closed\nas completed", "reason: 'released: home goal closed\\nas completed'"),
    ("it's \"done\"", "reason: 'it\\'s \"done\"'"),
    ("two\u2028lines", "reason: 'two\\u2028lines'"),
])
def test_the_line_above_an_archived_memory_is_one_line_and_gives_the_reason_if_one_was_recorded(
        monkeypatch, capsys, store, reason, why):
    store.put(ARCHIVED_LAST, "Kept for the record.", "2026-12-25", reason)
    status, out, err, _ = _show(monkeypatch, capsys, store, "fade0ff5")
    assert (status, err) == (0, "")
    assert out == (f"Memory {ARCHIVED_LAST} is archived (since 2026-12-25 00:00:00+00:00; {why}). Its text:\n"
                   "Kept for the record.\n")
    assert len(out.splitlines()) == 2


def test_sill_show_lists_the_memories_a_short_id_shares_and_prints_none_of_them(monkeypatch, capsys, store):
    alike = "They are different memories whose ids happen to start alike. Pass the full id of the one you mean."
    for given, listed in [
        ("33333333", f"{ACTIVE_BESIDE_ONE} (active), {ARCHIVED_BESIDE_ACTIVE} (archived)"),
        ("22222222", f"{TWIN_A} (archived), {TWIN_B} (archived)"),
        ("44444444", f"{ACTIVE_AFTER_CROWD} (active), {CROWD[0]} (archived), {CROWD[1]} (archived), "
                     f"{CROWD[2]} (archived) and more"),
        ("66666666", f"{QUAD[0]} (active), {QUAD[1]} (active), {QUAD[2]} (active), {QUAD[3]} (active)"),
    ]:
        # In the words of the fetch tools' refusal, less what is true only of them: this command reads an
        # archived memory, so it neither says that only an active one can be fetched nor how to read one.
        assert _show(monkeypatch, capsys, store, given) == (
            1, "", f"sill show: Prefix {given} is shared by more than one memory: {listed}. {alike}\n", [])
        assert _statements(store) == ["prefix"]
    # The full id of either one prints it, whichever state it is in.
    store.put(ACTIVE_BESIDE_ONE, "The newer note.")
    store.put(ARCHIVED_BESIDE_ACTIVE, "The older note.", "2026-12-25", None)
    assert _show(monkeypatch, capsys, store, str(ACTIVE_BESIDE_ONE))[:3] == (0, "The newer note.\n", "")
    assert _show(monkeypatch, capsys, store, str(ARCHIVED_BESIDE_ACTIVE))[:3] == (
        0, f"Memory {ARCHIVED_BESIDE_ACTIVE} is archived (since 2026-12-25 00:00:00+00:00; no reason recorded). "
           "Its text:\nThe older note.\n", "")


def test_sill_show_says_that_no_memory_has_an_id_only_when_none_has(monkeypatch, capsys, store):
    assert _show(monkeypatch, capsys, store, "01234567") == (1, "", f"sill show: {NONE.format('01234567')}\n", [])
    assert _statements(store) == ["prefix"]
    # A whole id no memory has: the words it always had, said after both reads found nothing and the store
    # was asked whether a memory has the id at all.
    assert _show(monkeypatch, capsys, store, str(ABSENT)) == (1, "", "sill show: memory not found\n", [])
    assert _statements(store) == ["fetch", "archived", "state"]


@pytest.mark.parametrize("ends", ["active", "archived"])
def test_sill_show_does_not_call_a_memory_missing_when_it_changed_while_it_was_read(monkeypatch, capsys, store, ends):
    # Reopening a goal restores the commitments it released. The fetch finds nothing while the memory is
    # archived; it is restored before the read of archived memories, which then finds nothing either.
    store.put(ARCHIVED_ALONE, "A promise released, and restored.", "2026-12-25", "released: home goal closed")
    real = store.fetchrow

    async def fetchrow(sql, memory_id):
        row = await real(sql, memory_id)
        if "LEFT JOIN episodic_memories" in sql:
            store.db.execute("UPDATE memories SET archived_at = NULL WHERE id = ?", (memory_id.bytes,))
        elif "archived_at IS NOT NULL" in sql and ends == "archived":
            store.db.execute("UPDATE memories SET archived_at = '2027-01-01' WHERE id = ?", (memory_id.bytes,))
        return row

    monkeypatch.setattr(store, "fetchrow", fetchrow)
    assert _show(monkeypatch, capsys, store, str(ARCHIVED_ALONE)) == (
        1, "", f"sill show: memory {ARCHIVED_ALONE} changed while it was being read; try again\n", [])
    assert _statements(store) == ["fetch", "archived", "state"]


@pytest.mark.parametrize("given", [
    *MISTYPED, "abcdef0", "nonsense", "ab123456--0", "ffffffff,ab123456", "a" * 33, "", " "])
def test_sill_show_refuses_what_is_not_an_id_before_anything_is_opened(monkeypatch, capsys, given):
    # The argument is read as the memory server reads one. Python's own UUID(), which read it until now,
    # takes the first five of the mistyped ids for the ids of other memories.
    def connect(*args, **kwargs):
        raise AssertionError("nothing is opened for an argument that is not an id")

    monkeypatch.setattr(CognitiveMemory, "connect", connect)
    monkeypatch.delenv("SILL_INSTANCE_ENV_FILE", raising=False)
    monkeypatch.setenv("SILL_DB_DSN", NOWHERE)
    with pytest.raises(SystemExit) as stopped:
        sill_cli.main(["show", given])
    said = capsys.readouterr()
    assert stopped.value.code == 2 and said.out == ""
    assert said.err.endswith(f"sill show: error: argument memory_id: {INVALID.format(repr(given))}\n")


@pytest.mark.parametrize("failure, when", [
    (ConnectionRefusedError("synthetic: nothing is listening"), "BETWEEN"),
    (TimeoutError(), "LEFT JOIN episodic_memories"),
    (ConnectionResetError("synthetic: the store went away"), "archived_at IS NOT NULL"),
    # A failure of the store that is a ValueError, as a refusal is. Only a refusal's words are printed: a
    # failure's can hold the store's address.
    (asyncpg.ClientConfigurationError("synthetic: these settings cannot be used"), "BETWEEN"),
])
def test_sill_show_keeps_a_store_that_cannot_answer_apart_from_a_refusal(monkeypatch, capsys, store, failure, when):
    store.put(ARCHIVED_ALONE, "Not to be printed.", "2026-12-25", None)
    store.fail, store.fail_when = failure, when
    assert _show(monkeypatch, capsys, store, "0dd5a1ad") == (
        1, "", f"sill show: request failed ({type(failure).__name__})\n", [])


@pytest.mark.asyncio
async def test_the_read_of_an_archived_memory_returns_it_whole_and_returns_no_active_one(client):
    client.store.put(ARCHIVED_ALONE, WHOLE_TEXT, "2026-12-25 08:30:12.345678", "retired")
    client.store.put(FIRST, "Still current.")
    assert await client.archived_memory(ARCHIVED_ALONE) == ArchivedMemory(
        id=ARCHIVED_ALONE, content=WHOLE_TEXT, archive_reason="retired",
        archived_at=datetime(2026, 12, 25, 8, 30, 12, 345678, tzinfo=timezone.utc))
    assert await client.archived_memory(FIRST) is None and await client.archived_memory(ABSENT) is None
    assert len(client.store.asked) == 3 and client.store.most_open == 1
    # It is a read beside the fetches, which are as they were: each returns only memories that are not archived.
    for fetch in (CognitiveMemory.recall_by_id, CognitiveMemory.recall_batch):
        assert "AND m.archived_at IS NULL" in inspect.getsource(fetch)


@pytest.mark.asyncio
async def test_a_short_id_for_a_reader_of_archived_memories_names_one_memory_in_either_state(client):
    # What `sill show` asks of the resolver. The fetch tools ask without `archived_too`, and are refused.
    assert await client.resolve_recall_id("0dd5a1ad", archived_too=True) == ARCHIVED_ALONE
    assert await client.resolve_recall_id(" FFFFFFFF ", archived_too=True) == LAST
    assert await client.resolve_recall_id(ARCHIVED_ALONE.hex, archived_too=True) == ARCHIVED_ALONE
    assert len(client.store.ranges()) == 2 and len(client.store.asked) == 2
    for given, said in [
        ("33333333", f"Prefix 33333333 is shared by more than one memory: {ACTIVE_BESIDE_ONE} (active), "
                     f"{ARCHIVED_BESIDE_ACTIVE} (archived). They are different memories whose ids happen to start "
                     "alike. Pass the full id of the one you mean."),
        ("01234567", NONE.format("01234567")),
        ("abcdef0", INVALID.format("'abcdef0'")),
    ]:
        with pytest.raises(RecallIdRefused) as refused:
            await client.resolve_recall_id(given, archived_too=True)
        assert (str(refused.value), refused.value.facts, refused.value.archived) == (said, said, False)
    with pytest.raises(RecallIdRefused, match="so the fetch tools do not return it"):
        await client.resolve_recall_id("0dd5a1ad")


def test_the_lowest_and_the_highest_id_a_prefix_can_start():
    assert api.prefix_bounds("ab123456") == (FIRST, OTHER)
    assert api.prefix_bounds("AB123456-0000-0000-0000-00000000000") == (
        FIRST, UUID("ab123456-0000-0000-0000-00000000000f"))
    assert api.prefix_bounds("ffffffff-") == (UUID("ffffffff-0000-0000-0000-000000000000"), LAST)
    # Seven digits, a whole id, a dash where a UUID has none, a letter that is not a digit, and nothing.
    for not_a_prefix in ("ab12345", FIRST.hex, str(FIRST), "ab123456--0", "ab1234-56", "ab12345g", ""):
        assert api.prefix_bounds(not_a_prefix) is None


# --- the tools that take whole ids only --------------------------------------------------------

MEMORY_ID_TOOLS = [
    ("forget", "memory_id", "", {"memory_id": "ffffffff"}),
    ("update_importance", "memory_id", "", {"memory_id": "ffffffff", "importance": 0.4}),
    ("flag_for_review", "memory_id", "", {"memory_id": "ffffffff", "question": "Which day?"}),
    ("link_concept", "memory_id", "", {"memory_id": "ffffffff", "concept": "weather"}),
    ("link_commitment", "memory_id", "", {"memory_id": "ffffffff", "goal_id": str(FIRST)}),
    ("connect", "from_id", "", {"from_id": "ffffffff", "to_id": str(FIRST), "relationship": "SUPPORTS"}),
    ("connect", "to_id", "", {"from_id": str(FIRST), "to_id": "ffffffff", "relationship": "SUPPORTS"}),
    ("connect_batch", "from_id", " of relationship 1", {"relationships": [
        {"from_id": "ffffffff", "to_id": str(FIRST), "relationship_type": "SUPPORTS"}]}),
    ("connect_batch", "to_id", " of relationship 2", {"relationships": [
        {"from_id": str(OTHER), "to_id": str(FIRST), "relationship_type": "SUPPORTS"},
        {"from_id": str(FIRST), "to_id": "ffffffff", "relationship_type": "SUPPORTS"}]}),
    ("find_causes", "memory_id", "", {"memory_id": "ffffffff"}),
    ("find_contradictions", "memory_id", "", {"memory_id": "ffffffff"}),
    ("follow_supersedes", "memory_id", "", {"memory_id": "ffffffff"}),
]
OTHER_ID_TOOLS = [
    ("link_commitment", "goal_id", {"memory_id": str(FIRST), "goal_id": "ffffffff"}),
    ("change_goal_priority", "goal_id", {"goal_id": "ffffffff", "priority": "active"}),
    ("find_supporting_evidence", "worldview_id", {"worldview_id": "ffffffff"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name, key, item, args", MEMORY_ID_TOOLS)
async def test_other_tools_still_require_a_whole_id_and_say_how_to_get_one(name, key, item, args):
    with pytest.raises(ValueError) as refused:
        await server._dispatch_tool(None, name, args)
    assert str(refused.value) == f"{name} needs a full UUID in '{key}'{item} and got 'ffffffff'. {HOW}"
    assert type(refused.value) is IdRefused  # the fetch tools' own kind of refusal is theirs alone


@pytest.mark.asyncio
@pytest.mark.parametrize("name, key, args", OTHER_ID_TOOLS)
async def test_an_id_that_is_not_a_memorys_is_not_sent_to_recall_by_id(name, key, args):
    # recall_by_id looks among memories: it could not find a goal or a worldview row.
    with pytest.raises(ValueError) as refused:
        await server._dispatch_tool(None, name, args)
    assert str(refused.value) == f"{name} needs a full UUID in '{key}' and got 'ffffffff'."
    assert type(refused.value) is IdRefused


def test_no_argument_reaches_pythons_own_uuid_reader():
    # UUID() reads some mistyped ids as other ids. Every id the dispatcher takes goes through _whole_id or
    # the fetch tools' resolver, and the dispatcher builds no UUID itself.
    dispatch = inspect.getsource(server._dispatch_tool)
    assert "UUID(" not in dispatch
    assert dispatch.count("_whole_id(") == 15 and dispatch.count("resolve_recall_id(") == 1
    assert dispatch.count("_fetch_batch(") == 1
    # Each property that is an id, by its name, in every tool's schema, is one the tests above refuse.
    named = {(tool.name, key) for tool in server._tools() for key in _id_properties(tool.inputSchema)}
    assert named == ({(name, key) for name, key, _, _ in MEMORY_ID_TOOLS} | {(name, key) for name, key, _ in OTHER_ID_TOOLS}
                     | {("recall_by_id", "memory_id"), ("recall_batch", "memory_ids")})


def _id_properties(schema):
    for key, value in schema.get("properties", {}).items():
        if key.endswith(("_id", "_ids")):
            yield key
        if isinstance(value, dict):
            yield from _id_properties(value)
            yield from _id_properties(value.get("items", {}))


@pytest.mark.asyncio
async def test_a_tool_that_takes_whole_ids_reads_nothing_else_as_one(client):
    client.forget = AsyncMock(return_value=True)
    assert await _refusal(client, "forget", {}) == "Missing required argument 'memory_id' for tool 'forget'"
    # A number of 32 digits can reach a tool through `batch`, which is not held to the schema.
    for not_text in (int("1" * 32), None, ["1" * 32], 0.5):
        assert await _refusal(client, "forget", {"memory_id": not_text}) == (
            f"forget needs a full UUID in 'memory_id' and got {not_text!r}. {HOW}")
    for near_miss in ("{ " + str(FIRST) + " }", str(FIRST).replace("-", "_")):
        assert f"got {near_miss!r}" in await _refusal(client, "forget", {"memory_id": near_miss})
    assert await _refusal(client, "forget", {"memory_id": "z" * 500}) == (
        f"forget needs a full UUID in 'memory_id' and got '{'z' * 79}... (502 characters). {HOW}")
    client.forget.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("name, method, key, args", [
    ("find_causes", "find_causes", "memory_id", {}),
    ("link_concept", "link_concept", "memory_id", {"concept": "weather"}),
    ("follow_supersedes", "follow_supersedes", "memory_id", {}),
    ("update_importance", "update_importance", "memory_id", {"importance": 0.4}),
    ("flag_for_review", "flag_for_review", "memory_id", {"question": "Which day?"}),
    ("find_contradictions", "find_contradictions", "memory_id", {}),
    ("forget", "forget", "memory_id", {}),
    ("find_supporting_evidence", "find_supporting_evidence", "worldview_id", {}),
    ("change_goal_priority", "change_goal_priority", "goal_id", {"priority": "active"}),
])
async def test_a_whole_id_is_handed_on_as_a_uuid(client, name, method, key, args):
    setattr(client, method, AsyncMock(return_value=[]))
    await server._dispatch_tool(client, name, {key: f" {str(FIRST).upper()} ", **args})
    (handed, *_), _ = getattr(client, method).await_args
    assert handed == FIRST and type(handed) is UUID


@pytest.mark.asyncio
async def test_a_commitment_is_linked_to_the_memory_and_the_goal_in_that_order(client):
    client.link_commitment = AsyncMock()
    said = await server._dispatch_tool(client, "link_commitment", {"memory_id": str(FIRST), "goal_id": OTHER.hex})
    client.link_commitment.assert_awaited_once_with(FIRST, OTHER)
    assert said == {"memory_id": str(FIRST), "goal_id": str(OTHER)}


@pytest.mark.asyncio
async def test_a_tool_that_changes_a_memory_never_repairs_a_mistyped_id_into_another(client):
    client.forget = AsyncMock(return_value=True)
    mistyped = "7c0a1e9d-3b52-4f86-9d17-e4a8602bc5_3"  # UUID() reads this as 07c0a1e9-d3b5-24f8-69d1-7e4a8602bc53
    assert UUID(mistyped) == UUID("07c0a1e9-d3b5-24f8-69d1-7e4a8602bc53")
    assert f"got {mistyped!r}" in await _refusal(client, "forget", {"memory_id": mistyped})
    client.forget.assert_not_awaited()
    assert await server._dispatch_tool(client, "forget", {"memory_id": f" {FIRST}\n", "reason": "a test"}) == {
        "archived": True, "memory_id": str(FIRST)}
    client.forget.assert_awaited_once_with(FIRST, reason="a test")


@pytest.mark.asyncio
async def test_a_link_keeps_its_direction_and_a_refused_item_links_nothing(client):
    client.connect_memories = AsyncMock()
    client.connect_batch = AsyncMock()
    await server._dispatch_tool(client, "connect", {"from_id": str(FIRST), "to_id": str(OTHER), "relationship": "CAUSES"})
    assert client.connect_memories.await_args.args[:2] == (FIRST, OTHER)
    assert await server._dispatch_tool(client, "connect_batch", {"relationships": [
        {"from_id": str(FIRST), "to_id": str(OTHER), "relationship_type": "CAUSES"}]}) == {"ok": True}
    (links,) = client.connect_batch.await_args.args
    assert [(link.from_id, link.to_id) for link in links] == [(FIRST, OTHER)]
    # An item that is missing an end, or whose id is not one, is named by its place, and no link is made.
    client.connect_batch.reset_mock()
    good = {"from_id": str(FIRST), "to_id": str(OTHER), "relationship_type": "CAUSES"}
    assert await _refusal(client, "connect_batch", {"relationships": [good, good, {**good, "to_id": 7}]}) == (
        f"connect_batch needs a full UUID in 'to_id' of relationship 3 and got 7. {HOW}")
    assert await _refusal(client, "connect_batch", {"relationships": [good, {"to_id": str(OTHER)}]}) == (
        "Missing required argument 'from_id' of relationship 2 for tool 'connect_batch'")
    client.connect_batch.assert_not_awaited()


@pytest.mark.asyncio
async def test_find_contradictions_asks_about_every_memory_only_when_no_id_is_given(client):
    client.find_contradictions = AsyncMock(return_value=[])
    for unscoped in ({}, {"memory_id": None}):
        assert await server._dispatch_tool(client, "find_contradictions", unscoped) == []
        client.find_contradictions.assert_awaited_with(None)
    assert client.find_contradictions.await_count == 2
    # An empty id, or a value that is not an id, must not turn into a question about every memory.
    for not_an_id in ("", " ", 0, False, [], {}):
        assert await _refusal(client, "find_contradictions", {"memory_id": not_an_id}) == (
            f"find_contradictions needs a full UUID in 'memory_id' and got {not_an_id!r}. {HOW}")
    assert client.find_contradictions.await_count == 2
    assert await server._dispatch_tool(client, "find_contradictions", {"memory_id": str(FIRST)}) == []
    client.find_contradictions.assert_awaited_with(FIRST)


@pytest.mark.asyncio
async def test_an_id_refused_inside_the_batch_tool_is_refused_the_same_way_and_the_refusal_says_which_operation(client):
    client.hold = AsyncMock(return_value="held")
    client.forget = AsyncMock(return_value=True)
    refused = f"forget needs a full UUID in 'memory_id' and got 'ffffffff'. {HOW}"
    hold = {"name": "hold", "arguments": {"content": "Water the fig."}}
    forget = {"name": "forget", "arguments": {"memory_id": "ffffffff"}}
    fetch = {"name": "recall_by_id", "arguments": {"memory_id": "0dd5a1ad"}}
    # First in the list: nothing has run, and the operation is named.
    with pytest.raises(IdRefused) as first:
        await server._dispatch_tool(client, "batch", {"operations": [forget, hold]})
    assert str(first.value) == f"operation 1 of 2 (forget): {refused}"
    client.hold.assert_not_awaited()
    assert await _refusal(client, "batch", {"operations": [fetch]}) == (
        f"operation 1 of 1 (recall_by_id): {ARCHIVED_ONE.format('0dd5a1ad', ARCHIVED_ALONE)} {ARCHIVED_ADVICE}")
    # After another operation: what had already run is said too.
    with pytest.raises(RuntimeError) as later:
        await server._dispatch_tool(client, "batch", {"operations": [hold, forget]})
    assert str(later.value) == f"operation 2 of 2 (forget) failed after 1 earlier operation completed: {refused}"
    # Asked to go on: each operation's place in the answer is its place in the list.
    assert await server._dispatch_tool(client, "batch", {"operations": [forget, hold], "continue_on_error": True}) == [
        {"name": "forget", "error": refused}, {"name": "hold", "result": "held"}]
    client.forget.assert_not_awaited()
    # A store that cannot answer the first operation keeps its own kind, which is how it is put into words.
    client.hold = AsyncMock(side_effect=ConnectionRefusedError("synthetic: nothing is listening"))
    with pytest.raises(ConnectionRefusedError):
        await server._dispatch_tool(client, "batch", {"operations": [hold]})


def test_both_fetch_tools_explain_the_short_id_and_what_happens_to_an_archived_memory():
    tools = {tool.name: tool.description for tool in server._tools()}
    short = "(a prefix of at least 8 hexadecimal digits, unique among all memories, archived ones included)"
    assert tools["recall_by_id"] == (
        f"Fetch one active memory by full UUID or the short id from a recall block {short}. An id that names an "
        "archived memory is refused: the refusal gives its full UUID and says how to read it. A full UUID that "
        "no memory has answers null.")
    assert tools["recall_batch"] == (
        "Fetch full memories after recall_preview or from a recall block. For each memory, pass its full UUID "
        f"or its short id {short}, from 1 to 20 in one call. Only active memories are returned. If any id cannot "
        "be resolved, or names an archived memory, nothing is returned and the refusal names every such id; a "
        "full UUID that no memory has is left out of the answer.")


# --- what deliberate breaks of the id handling got past ----------------------------------------
#
# The tests from here on were written after a run of one-line breaks of cognitive_memory_api.py and
# sill_mcp_server.py. Fifteen breaks that a caller could see got past every test there was then, and each
# of them fails a test below.

# Three active memories and an archived one with one prefix. The archived one sorts first by id and is
# named last, in the fourth place, which is the last place a refusal names.
TRIO = [UUID(f"88888888-0000-0000-0000-00000000000{n}") for n in range(1, 4)]
FOURTH_ARCHIVED = UUID("88888888-0000-0000-0000-000000000000")


# --- a batch of one id that is fine ------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_batch_of_one_id_that_is_fine_fetches_it(client):
    # The refusal for a lone id must wait until there is a refusal.
    assert _ids(await server._dispatch_tool(client, "recall_batch", {"memory_ids": [str(FIRST)]})) == [FIRST]
    client.recall_batch_unless_archived.assert_awaited_with([FIRST])
    assert _ids(await server._dispatch_tool(client, "recall_batch", {"memory_ids": ["ffffffff"]})) == [LAST]
    client.recall_batch_unless_archived.assert_awaited_with([LAST])
    # A whole id no memory has, alone: handed on, asked about, and left out of the answer.
    assert await server._dispatch_tool(client, "recall_batch", {"memory_ids": [str(ABSENT)]}) == []
    client.recall_batch_unless_archived.assert_awaited_with([ABSENT])
    # A batch of one id is answered as any batch is: one statement about the list each time, and a use
    # counted for each memory it returned.
    assert len(client.store.list_questions()) == 3 and client.counted == [([FIRST], True), ([LAST], True)]


# --- the forms of a whole id -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_every_form_pythons_reader_takes_for_a_whole_id_is_taken_in_any_order_of_its_parts(client):
    client.forget = AsyncMock(return_value=True)
    forms = ["urn:uuid:{" + str(FIRST) + "}", "{urn:uuid:" + FIRST.hex + "}", "uuid:" + str(FIRST),
             "{{" + str(FIRST) + "}}", "urn:uuid:" + FIRST.hex.upper()]
    for form in forms:
        assert UUID(form) == FIRST                 # Python reads it as this id, so nothing is repaired
        assert api.whole_uuid(form) == FIRST
        assert await server._dispatch_tool(client, "recall_by_id", {"memory_id": form}) == FIRST
        await server._dispatch_tool(client, "forget", {"memory_id": form})
        client.forget.assert_awaited_with(FIRST, reason="")
    assert not client.store.asked


# --- the advice, when the archived memory is the fourth one named ------------------------------

@pytest.mark.asyncio
async def test_the_advice_is_given_when_the_only_archived_memory_named_is_the_fourth(client):
    client.store.db.executemany("INSERT INTO memories (id, archived_at) VALUES (?, ?)",
                                [(mid.bytes, None) for mid in TRIO] + [(FOURTH_ARCHIVED.bytes, "2026-12-25")])
    shared = (f"Prefix 88888888 is shared by more than one memory: {TRIO[0]} (active), {TRIO[1]} (active), "
              f"{TRIO[2]} (active), {FOURTH_ARCHIVED} (archived). {ALIKE}")
    assert await _refusal(client, "recall_by_id", {"memory_id": "88888888"}) == f"{shared} {ARCHIVED_ADVICE}"
    # Among several refusals it is the one that brings the advice.
    assert await _refusal(client, "recall_batch", {"memory_ids": ["88888888", "nonsense"]}) == "\n".join([
        "Nothing is returned: 2 of the 2 ids were refused.", "- " + shared, "- " + INVALID.format("'nonsense'"),
        ARCHIVED_ADVICE])


# --- the two helper questions, asked directly --------------------------------------------------

@pytest.mark.asyncio
async def test_the_two_helper_questions_on_the_stand_in_store(client):
    # The integration tests ask these of Postgres; these keep the answers' kinds where every run sees them.
    archived = await client.archived_among([FIRST, ARCHIVED_ALONE, ABSENT, ARCHIVED_ALONE, TWIN_A])
    assert archived == {ARCHIVED_ALONE, TWIN_A} and type(archived) is set
    assert await client.archived_among([FIRST, ABSENT]) == set()
    assert [await client.memory_state(one) for one in (FIRST, ARCHIVED_ALONE, ABSENT)] == ["active", "archived", None]
    assert len(client.store.asked) == 5 and client.store.most_open == 1


# --- an id given more than once ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_prefix_that_resolves_is_asked_about_once_however_often_it_is_given(client):
    found = await server._dispatch_tool(client, "recall_batch", {"memory_ids": ["ffffffff", "ffffffff"]})
    assert _ids(found) == [LAST]
    client.recall_batch_unless_archived.assert_awaited_once_with([LAST, LAST])
    assert len(client.store.ranges()) == 1 and client.counted == [([LAST], True)]
    # The memory of a short id is by what the store is asked about it, which is the range of ids that can
    # start with its digits. Its case, the space around it and its dashes are spelling: every spelling of
    # it is the same question, asked once.
    client.store.asked.clear()
    spellings = [" ffffffff", "ffffffff", "FFFFFFFF", "ffffffff-", "\tFfFfFfFf-\n"]
    assert _ids(await server._dispatch_tool(client, "recall_batch", {"memory_ids": spellings})) == [LAST]
    client.recall_batch_unless_archived.assert_awaited_with([LAST] * 5)
    assert len(client.store.ranges()) == 1
    # More digits are another question, though the answer is the same memory.
    client.store.asked.clear()
    longer = ["ffffffff", "ffffffff-f", "FFFFFFFFF", "ffffffff-ff"]
    assert _ids(await server._dispatch_tool(client, "recall_batch", {"memory_ids": longer})) == [LAST]
    assert len(client.store.ranges()) == 3


@pytest.mark.asyncio
async def test_one_call_gives_one_account_of_a_short_id_however_it_is_spelled(client):
    # Two active memories and an archived one share this prefix. One of the active two is archived just
    # after the first question about the prefix. Asked again for each other spelling, one refusal would
    # list the same memory as active in one line and as archived in the next.
    real = client.store.fetch

    async def fetch(sql, *args):
        rows = await real(sql, *args)
        if "BETWEEN" in sql:
            client.store.archive(OTHER)
        return rows

    client.store.fetch = fetch
    account = (f"- Prefix ab123456 is shared by more than one memory: {FIRST} (active), {OTHER} (active), "
               f"{BESIDE_THE_TWO} (archived). {ALIKE}")
    spellings = ["ab123456", "AB123456", " ab123456\n", "ab123456-", "Ab123456-"]
    assert await _refusal(client, "recall_batch", {"memory_ids": spellings}) == "\n".join([
        "Nothing is returned: 5 of the 5 ids were refused.", *[account] * 5, ARCHIVED_ADVICE])
    assert len(client.store.ranges()) == 1 and not client.store.is_active(OTHER)
    # A call of its own is a question of its own, and gets the account that is true by then.
    assert await _refusal(client, "recall_batch", {"memory_ids": ["AB123456"]}) == (
        f"Prefix AB123456 is shared by more than one memory: {FIRST} (active), {BESIDE_THE_TWO} (archived), "
        f"{OTHER} (archived). {ALIKE} {ARCHIVED_ADVICE}")


@pytest.mark.asyncio
async def test_only_what_is_asked_of_the_store_is_remembered_within_a_call(client):
    # A whole id is read without a question, and what is not an id is refused without one, so neither has
    # an answer to remember, and no spelling is lent another's. Python's own reader takes "urn:uuid:" in
    # small letters only. The same id under "URN:UUID:" is refused as it was given, whichever of the two
    # comes first, and the one in small letters is read either way.
    small, capitals = FIRST.urn, FIRST.urn.upper()
    assert api.whole_uuid(small) == FIRST and api.whole_uuid(capitals) is None
    for ids in ([small, capitals], [capitals, small]):
        assert await _refusal(client, "recall_batch", {"memory_ids": ids}) == (
            "Nothing is returned: 1 of the 2 ids was refused. " + INVALID.format(repr(capitals)))
    # Two arguments that are not ids and differ only in their case are each refused as given.
    assert await _refusal(client, "recall_batch", {"memory_ids": ["Nonsense", "nonsense", " nonsense"]}) == "\n".join([
        "Nothing is returned: 3 of the 3 ids were refused.", "- " + INVALID.format("'Nonsense'"),
        "- " + INVALID.format("'nonsense'"), "- " + INVALID.format("' nonsense'")])
    # A short id with a dash where a UUID has none is not an id, and is not taken for the short id that
    # has its digits.
    assert await _refusal(client, "recall_batch", {"memory_ids": ["ffffffff", "ffff-ffff"]}) == (
        "Nothing is returned: 1 of the 2 ids was refused. " + INVALID.format("'ffff-ffff'"))
    assert len(client.store.ranges()) == 1 and client.counted == []


@pytest.mark.asyncio
async def test_one_call_gives_one_account_of_an_id_even_if_the_memory_is_archived_meanwhile(client):
    # The memory is archived just after the first question about its prefix. Asked again for the second
    # place, the prefix would be called archived in other words than the first place gets.
    real = client.store.fetch

    async def fetch(sql, *args):
        rows = await real(sql, *args)
        if "BETWEEN" in sql:
            client.store.db.execute("UPDATE memories SET archived_at = '2027-01-01' WHERE id = ?", (LAST.bytes,))
        return rows

    client.store.fetch = fetch
    assert await _refusal(client, "recall_batch", {"memory_ids": ["ffffffff", "ffffffff"]}) == "\n".join([
        "Nothing is returned: 2 of the 2 ids were refused.",
        "- " + ARCHIVED_WHOLE.format(LAST), "- " + ARCHIVED_WHOLE.format(LAST), ARCHIVED_ADVICE])
    assert client.counted == []


# --- a memory archived while a batch is being answered ------------------------------------------

def _archive_once_the_store_has_answered(store, mark, memory_id):
    """Archive a memory just after the store has worked out its answer to any statement that contains `mark`."""
    real = store.fetch

    async def fetch(sql, *args):
        rows = await real(sql, *args)
        if mark in sql:
            store.archive(memory_id)
        return rows

    store.fetch = fetch


@pytest.mark.asyncio
async def test_a_memory_archived_just_after_a_batch_was_asked_about_is_not_left_out_without_a_word(client):
    # The other side of the check from the test above: the memory is archived just after the store has
    # worked out its answer to the first statement about the whole list. While that statement asked only
    # which of the ids were archived, and a second one fetched, the second left the memory out. A batch
    # of two was answered with the other memory alone, which was counted as used, though the tool says
    # that nothing is returned when an id names an archived memory. Now the statement about the list is
    # the fetch itself, and what it read is what is returned and counted.
    store = client.store
    store.put(FIRST, WHOLE_TEXT)
    store.put(OTHER, "The pump was replaced in March.")
    _archive_once_the_store_has_answered(store, "ANY(", OTHER)
    found = await server._dispatch_tool(client, "recall_batch", {"memory_ids": [str(FIRST), str(OTHER)]})
    assert sorted((memory.id, memory.content) for memory in found) == [
        (FIRST, WHOLE_TEXT), (OTHER, "The pump was replaced in March.")]
    assert len(store.list_questions()) == 1
    assert [(sorted(ids), used) for ids, used in client.counted] == [([FIRST, OTHER], True)]
    # From then on it is archived. The same batch is refused whole, and the memory beside it is not
    # counted a second time.
    assert await _refusal(client, "recall_batch", {"memory_ids": [str(FIRST), str(OTHER)]}) == (
        f"Nothing is returned: 1 of the 2 ids was refused. {ARCHIVED_WHOLE.format(OTHER)} {ARCHIVED_ADVICE}")
    assert len(client.counted) == 1 and not store.is_active(OTHER)


@pytest.mark.asyncio
async def test_a_memory_archived_just_after_it_was_asked_about_alone_is_not_answered_with_an_empty_list(client):
    # An empty list is the answer for an id no memory has. This memory was there throughout.
    store = client.store
    store.put(LAST, "The key is under the third pot.")
    _archive_once_the_store_has_answered(store, "ANY(", LAST)
    for given in (str(LAST), "ffffffff"):
        store.db.execute("UPDATE memories SET archived_at = NULL WHERE id = ?", (LAST.bytes,))
        (found,) = await server._dispatch_tool(client, "recall_batch", {"memory_ids": [given]})
        assert (found.id, found.content) == (LAST, "The key is under the third pot.")
    assert client.counted == [([LAST], True), ([LAST], True)]
    # Asked for again it is called archived, by its whole id and by its short one.
    assert await _refusal(client, "recall_batch", {"memory_ids": [str(LAST)]}) == (
        f"{ARCHIVED_WHOLE.format(LAST)} {ARCHIVED_ADVICE}")
    assert await _refusal(client, "recall_batch", {"memory_ids": ["ffffffff"]}) == (
        f"{ARCHIVED_ONE.format('ffffffff', LAST)} {ARCHIVED_ADVICE}")
    assert len(client.counted) == 2


@pytest.mark.asyncio
async def test_a_batch_with_an_archived_memory_returns_nothing_and_counts_no_use_of_the_others(client):
    # Every id here resolves, so each of these batches reaches the statement that fetches.
    for ids in ([str(FIRST), str(ARCHIVED_ALONE), "ffffffff"], [str(ARCHIVED_ALONE)],
                [str(TWIN_A), str(OTHER), str(TWIN_B), str(ABSENT)]):
        with pytest.raises(IdRefused, match="so the fetch tools do not return it"):
            await server._dispatch_tool(client, "recall_batch", {"memory_ids": ids})
    # One statement about each list, and it is the fetch: no other statement asked which ids were archived.
    asked = client.store.list_questions()
    assert len(asked) == 3 and all("LEFT JOIN episodic_memories" in sql for sql in asked)
    assert client.counted == []


@pytest.mark.asyncio
async def test_the_fetch_of_a_batch_is_recall_batchs_own_less_the_filter_and_returns_what_it_returns(client):
    store = client.store
    stamp = {"session": "a synthetic session", "via": "test"}
    store.db.execute(
        "INSERT OR REPLACE INTO memories (id, content, type, importance, trust_level, source_attribution, "
        "created_at, force, speaker, production, minted_in) "
        "VALUES (?, ?, 'episodic', 0.9, 0.25, ?, '2026-12-24 10:00:00', 'assertive', 'Inez', ?, ?)",
        (FIRST.bytes, WHOLE_TEXT, json.dumps({"kind": "conversation"}), json.dumps(server.PRODUCTION_EXAMPLE),
         json.dumps(stamp)))
    store.db.execute("INSERT INTO episodic_memories (memory_id, emotional_valence) VALUES (?, -0.5)", (FIRST.bytes,))
    # A second memory restates the first: the same words from another speaker, with a link to the first.
    store.put(OTHER, WHOLE_TEXT)
    store.db.execute("UPDATE memories SET speaker = 'Oriel', restates_id = ? WHERE id = ?", (FIRST.bytes, OTHER.bytes))
    # An id given twice, an id no memory has, and two memories with nothing but their ids.
    ids = [LAST, FIRST, ABSENT, FIRST, OTHER, ACTIVE_BESIDE_ONE]
    fetched, archived = await client.recall_batch_unless_archived(ids)
    assert archived == set() and sorted(memory.id for memory in fetched) == [ACTIVE_BESIDE_ONE, FIRST, OTHER, LAST]
    assert next(memory for memory in fetched if memory.id == FIRST) == api.Memory(
        id=FIRST, type=api.MemoryType.EPISODIC, content=WHOLE_TEXT, importance=0.9, trust_level=0.25,
        source_attribution={"kind": "conversation"}, created_at=datetime(2026, 12, 24, 10, tzinfo=timezone.utc),
        emotional_valence=-0.5, force="assertive", speaker="Inez", production=server.PRODUCTION_EXAMPLE,
        minted_in=stamp, restates_id=None)
    # The link of the one that restates it comes back as the store gave it: a null link in every row would
    # hide a reader that dropped the link.
    restating = next(memory for memory in fetched if memory.id == OTHER)
    assert (restating.content, restating.speaker, restating.restates_id) == (WHOLE_TEXT, "Oriel", FIRST)
    assert isinstance(restating.restates_id, UUID)
    (statement,), counted = store.asked, client.counted
    assert counted == [([memory.id for memory in fetched], True)] and store.most_open == 1

    # recall_batch, asked for the same ids: the same memories with the same fields in the same order, and
    # the same use counted.
    store.asked, client.counted = [], []
    assert await client.recall_batch(ids) == fetched and client.counted == counted
    (its_own,) = store.asked
    # And the statement is recall_batch's own with the filter on archived memories taken out and the
    # archive date read: every id whatever its state, in one statement.
    its_own = " ".join(its_own.split())
    assert its_own.count("em.emotional_valence FROM") == 1 and its_own.endswith(
        "WHERE m.id = ANY($1) AND m.archived_at IS NULL")
    assert " ".join(statement.split()) == its_own.replace(
        "em.emotional_valence FROM", "em.emotional_valence, m.archived_at FROM").removesuffix(
        " AND m.archived_at IS NULL")

    # With an archived memory among them it says which, returns nothing and counts nothing, where
    # recall_batch leaves the archived ones out and counts the rest.
    store.asked, client.counted = [], []
    assert await client.recall_batch_unless_archived([FIRST, ARCHIVED_ALONE, ABSENT, TWIN_A, ARCHIVED_ALONE]) == (
        [], {ARCHIVED_ALONE, TWIN_A})
    assert client.counted == [] and len(store.asked) == 1
    # No ids: nothing is asked.
    assert await client.recall_batch_unless_archived([]) == ([], set()) and len(store.asked) == 1


# --- a store failure that happens to be a ValueError --------------------------------------------

@pytest.mark.asyncio
async def test_a_store_failure_that_is_a_value_error_is_not_taken_for_a_refused_id(client):
    # asyncpg raises this one, a ValueError, each time it is asked for a connection with settings it cannot
    # use (an `sslmode` it does not know, say), before it connects to anything. Since v0.3.2 no connection
    # is asked for until a question needs one, so the first question is where it is raised. Taken for a
    # refusal, it would be neither a resolved id nor a refused one, and a batch of short ids alone would be
    # answered with an empty list.
    failure = asyncpg.ClientConfigurationError("synthetic: these settings cannot be used")
    assert isinstance(failure, ValueError)
    client.store.fail, client.store.fail_when = failure, "BETWEEN"
    for ids in (["ffffffff"], ["ffffffff", "0dd5a1ad"], [str(FIRST), "ffffffff"]):
        with pytest.raises(asyncpg.ClientConfigurationError):
            await server._dispatch_tool(client, "recall_batch", {"memory_ids": ids})
    with pytest.raises(asyncpg.ClientConfigurationError):
        await server._dispatch_tool(client, "recall_by_id", {"memory_id": "ffffffff"})
    client.recall_batch_unless_archived.assert_not_awaited()
    client.recall_by_id.assert_not_awaited()


# --- the batch tool's first operation ----------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("operation, words", [
    ({"name": "forget", "arguments": {}}, "Missing required argument 'memory_id' for tool 'forget'"),
    ({"name": "recall", "arguments": {}}, "Missing required argument 'query' for tool 'recall'"),
    ({"name": "connect_batch", "arguments": {"relationships": [{"to_id": "ab123456-0000-0000-0000-000000000000"}]}},
     "Missing required argument 'from_id' of relationship 1 for tool 'connect_batch'"),
    ({"name": "recall_batch", "arguments": {"memory_ids": []}}, "recall_batch takes from 1 to 20 ids in one call and got 0."),
    ({"name": "recall_batch", "arguments": {"memory_ids": "ffffffff"}}, "memory_ids must be an array of strings"),
    ({"name": 5}, "operation.name must be a string"),
])
async def test_only_an_id_that_is_refused_is_given_the_first_operations_place(client, operation, words):
    # What is wrong here is not an id: a first operation refused for another reason keeps its own words and kind.
    with pytest.raises(ValueError) as refused:
        await server._dispatch_tool(client, "batch", {"operations": [operation]})
    assert str(refused.value) == words and type(refused.value) is ValueError


@pytest.mark.asyncio
async def test_an_id_refused_in_the_first_operation_is_an_id_refusal_of_the_general_kind(client):
    # The words are those of the operation's refusal with its place before them; `facts` and `archived`
    # belong to a refusal of one id by a fetch tool, and this is neither.
    with pytest.raises(IdRefused) as wrapped:
        await server._dispatch_tool(client, "batch", {"operations": [
            {"name": "recall_by_id", "arguments": {"memory_id": "0dd5a1ad"}}]})
    assert type(wrapped.value) is IdRefused
    assert str(wrapped.value) == (
        f"operation 1 of 1 (recall_by_id): {ARCHIVED_ONE.format('0dd5a1ad', ARCHIVED_ALONE)} {ARCHIVED_ADVICE}")


# --- words -------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_words_for_a_memory_that_keeps_changing_are_these_and_no_more(client):
    client.recall_by_id = AsyncMock(return_value=None)
    with pytest.raises(RuntimeError) as raised:
        await server._dispatch_tool(client, "recall_by_id", {"memory_id": str(FIRST)})
    assert str(raised.value) == f"Memory {FIRST} changed while it was being read. Try again."
    assert server._error_words(raised.value) == str(raised.value)


@pytest.mark.asyncio
async def test_a_list_nested_too_deep_to_show_is_named_by_its_type(client):
    # repr() gives up on a list nested deep enough, with an error that is not a ValueError (a Python
    # caller only). How deep that is depends on the Python: 3.14 follows a hundred thousand levels
    # where 3.13 stops. So this list gives up by itself, and the really deep one only has to come
    # back cut short.
    class GivesUp(list):
        def __repr__(self):
            raise RecursionError("maximum recursion depth exceeded while getting the repr of an object")
    GivesUp.__name__ = "list"
    deep = GivesUp([[]])
    shown = api.shown_argument(deep)
    assert shown == "<a list that cannot be shown>"
    nested = []
    for _ in range(100_000):
        nested = [nested]
    assert len(api.shown_argument(nested)) <= 110
    said = await _refusal(client, "recall_by_id", {"memory_id": deep})
    assert said == INVALID.format("<a list that cannot be shown>")
    said = await _refusal(client, "forget", {"memory_id": deep})
    assert said.startswith("forget needs a full UUID in 'memory_id' and got <a list that cannot be shown>.")


# --- beside the change: the id a tool answers with ---------------------------------------------

@pytest.mark.asyncio
async def test_update_importance_answers_with_the_id_in_its_usual_form(client):
    client.update_importance = AsyncMock(return_value=True)
    assert await server._dispatch_tool(client, "update_importance", {"memory_id": FIRST.hex.upper(), "importance": 0.4}) == {
        "updated": True, "memory_id": str(FIRST), "new_importance": 0.4}
    client.update_importance.assert_awaited_once_with(FIRST, 0.4, reason="")
