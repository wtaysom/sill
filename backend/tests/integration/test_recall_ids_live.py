"""The fetch tools' questions about an id, asked of a real store.

tests/test_mcp_recall_ids.py runs the same statements on sqlite with ids as
bytes. These run them on Postgres, through the real fetches: which memories a
prefix names among active and archived rows together, which of a list of ids
are archived, what state one id is in, the one statement that answers a batch,
and the two ways a refusal gives of reading an archived memory: what
follow_supersedes returns for one, and `sill show`, which prints it whole.

Synthetic rows with chosen ids, in a transaction that is rolled back. The one
test that runs the `sill show` command commits its row and deletes it after.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest

import cognitive_memory_api as api
from cognitive_memory_api import ARCHIVED_ADVICE
import sill_mcp_server as mcp
from test_perspective_recall import client_in_transaction

WHEN = datetime(2026, 12, 25, tzinfo=timezone.utc)
OLD = datetime(2001, 1, 1, tzinfo=timezone.utc)
ACTIVE_ONE = UUID("5a17ed00-aaaa-4bbb-8ccc-000000000001")
ARCHIVED_ONE = UUID("c10ced00-aaaa-4bbb-8ccc-000000000002")
SHARED_ARCHIVED = UUID("ba5e1e55-0000-4000-8000-00000000000a")   # sorts first by id
SHARED_ACTIVE = UUID("ba5e1e55-0000-4000-8000-00000000000b")
PAIR = [UUID(f"dab1e000-0000-4000-8000-00000000000{n}") for n in (1, 2)]
CROWD = [UUID(f"c0de0000-0000-4000-8000-00000000000{n}") for n in range(1, 6)]
ACTIVE_AFTER_CROWD = UUID("c0de0000-ffff-4000-8000-000000000000")
ALL_F = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
RESTATES_ONE = UUID("4e57a7e5-aaaa-4bbb-8ccc-000000000003")      # the words of ACTIVE_ONE from another speaker
ABSENT = UUID("0b5e0000-aaaa-4bbb-8ccc-0000000000ff")            # never inserted
ALIKE = ("They are different memories whose ids happen to start alike. Pass the full id of the one you mean; "
         "only an active one can be fetched.")


async def put(conn, memory_id, *, archived=False, content=None, reason=None, speaker=None, restates=None):
    # Live rows are unique by speaker and content, so each row gets words of its own, unless it is given
    # another row's words under another speaker, as a restatement is.
    content = content or f"recall id fixture {uuid4().hex}"
    await conn.execute(
        "INSERT INTO memories(id, type, content, embedding, archived_at, archive_reason, speaker, restates_id) "
        "VALUES ($1, 'semantic', $2, public.get_embedding($2), $3, $4, $5, $6)",
        memory_id, content, WHEN if archived else None, reason, speaker, restates)
    return content


async def refusal(client, name, args):
    with pytest.raises(ValueError) as refused:
        await mcp._dispatch_tool(client, name, args)
    return str(refused.value)


async def access_count(conn, memory_id):
    return await conn.fetchval("SELECT access_count FROM memories WHERE id = $1", memory_id)


@pytest.mark.asyncio
async def test_a_prefix_fetches_its_one_active_memory_and_an_all_f_prefix_reaches_the_last_id(migrated_dsn):
    async with client_in_transaction(migrated_dsn) as (client, conn):
        words = await put(conn, ACTIVE_ONE)
        await put(conn, ALL_F)
        for given in ("5a17ed00", "5A17ED00-aaaa", str(ACTIVE_ONE), f" {ACTIVE_ONE.hex}\n"):
            memory = await mcp._dispatch_tool(client, "recall_by_id", {"memory_id": given})
            assert (memory.id, memory.content) == (ACTIVE_ONE, words)
        # Inclusive bounds: the upper bound of this range is the id itself.
        assert (await mcp._dispatch_tool(client, "recall_by_id", {"memory_id": "ffffffff"})).id == ALL_F
        both = await mcp._dispatch_tool(client, "recall_batch", {
            "memory_ids": ["FFFFFFFF-ffff", "5a17ed00", ABSENT.hex, str(ACTIVE_ONE)]})
        assert sorted(memory.id for memory in both) == [ACTIVE_ONE, ALL_F]
        # An id no memory has: null from one tool, left out by the other, refused as a prefix.
        assert await mcp._dispatch_tool(client, "recall_by_id", {"memory_id": str(ABSENT)}) is None
        assert await refusal(client, "recall_by_id", {"memory_id": "0b5e0000"}) == (
            "No memory, active or archived, has an id that starts with 0b5e0000. Check the id: an "
            "eight-character id in a file can also be a goal's or a git commit's.")


@pytest.mark.asyncio
async def test_an_archived_memory_is_called_archived_by_its_prefix_and_by_its_whole_id(migrated_dsn):
    async with client_in_transaction(migrated_dsn) as (client, conn):
        await put(conn, ACTIVE_ONE)
        await put(conn, ARCHIVED_ONE, archived=True)
        by_whole = f"Memory {ARCHIVED_ONE} is archived, so the fetch tools do not return it."
        assert await refusal(client, "recall_by_id", {"memory_id": "c10ced00"}) == (
            f"Prefix c10ced00 names one memory, {ARCHIVED_ONE}, and it is archived, so the fetch tools do not "
            f"return it. {ARCHIVED_ADVICE}")
        for whole in (str(ARCHIVED_ONE), ARCHIVED_ONE.hex.upper()):
            assert await refusal(client, "recall_by_id", {"memory_id": whole}) == f"{by_whole} {ARCHIVED_ADVICE}"
            assert await refusal(client, "recall_batch", {"memory_ids": [whole]}) == f"{by_whole} {ARCHIVED_ADVICE}"

        # A batch with one archived id returns nothing, and the active memory beside it is not counted as used.
        before = await access_count(conn, ACTIVE_ONE)
        assert await refusal(client, "recall_batch", {"memory_ids": [str(ACTIVE_ONE), str(ARCHIVED_ONE)]}) == (
            f"Nothing is returned: 1 of the 2 ids was refused. {by_whole} {ARCHIVED_ADVICE}")
        assert await refusal(client, "recall_batch", {"memory_ids": ["5a17ed00", "c10ced00", "0b5e0000"]}) == "\n".join([
            "Nothing is returned: 2 of the 3 ids were refused.",
            f"- Prefix c10ced00 names one memory, {ARCHIVED_ONE}, and it is archived, so the fetch tools do not "
            "return it.",
            "- No memory, active or archived, has an id that starts with 0b5e0000. Check the id: an "
            "eight-character id in a file can also be a goal's or a git commit's.",
            ARCHIVED_ADVICE])
        assert await access_count(conn, ACTIVE_ONE) == before
        # The same memory alone is fetched, and that is counted.
        (fetched,) = await mcp._dispatch_tool(client, "recall_batch", {"memory_ids": ["5a17ed00"]})
        assert fetched.id == ACTIVE_ONE and await access_count(conn, ACTIVE_ONE) == before + 1

        # Archived through the store's own function, it is called archived from then on.
        assert await mcp._dispatch_tool(client, "forget", {"memory_id": str(ACTIVE_ONE), "reason": "fixture"}) == {
            "archived": True, "memory_id": str(ACTIVE_ONE)}
        assert await refusal(client, "recall_by_id", {"memory_id": "5a17ed00"}) == (
            f"Prefix 5a17ed00 names one memory, {ACTIVE_ONE}, and it is archived, so the fetch tools do not "
            f"return it. {ARCHIVED_ADVICE}")


@pytest.mark.asyncio
async def test_a_batch_is_answered_from_one_statement_that_reads_every_id_whatever_its_state(migrated_dsn):
    async with client_in_transaction(migrated_dsn) as (client, conn):
        words = await put(conn, ACTIVE_ONE)
        await put(conn, ALL_F)
        await put(conn, ARCHIVED_ONE, archived=True)
        # One memory restates another: the same words from another speaker, with a link to the first. A
        # reader that dropped the link would not show among rows whose links are all null.
        await put(conn, RESTATES_ONE, content=words, speaker="Inez", restates=ACTIVE_ONE)

        async def counts():
            return [await access_count(conn, memory_id)
                    for memory_id in (ACTIVE_ONE, ALL_F, ARCHIVED_ONE, RESTATES_ONE)]

        def by_id(memories):
            return sorted(memories, key=lambda memory: memory.id)

        # No archived memory among them: what recall_batch returns for the same ids, field for field. Each
        # memory comes once however often its id was given, and an id no memory has is left out.
        ids = [ALL_F, ACTIVE_ONE, ABSENT, RESTATES_ONE, ACTIVE_ONE]
        before = await counts()
        fetched, archived = await client.recall_batch_unless_archived(ids)
        assert archived == set()
        assert [memory.id for memory in by_id(fetched)] == sorted([ACTIVE_ONE, ALL_F, RESTATES_ONE])
        original, restating = (next(memory for memory in fetched if memory.id == memory_id)
                               for memory_id in (ACTIVE_ONE, RESTATES_ONE))
        assert (original.content, original.speaker, original.restates_id) == (words, None, None)
        assert (restating.content, restating.speaker, restating.restates_id) == (words, "Inez", ACTIVE_ONE)
        assert by_id(fetched) == by_id(await client.recall_batch(ids))
        # Each of the two fetches counted one use of each memory it returned.
        assert await counts() == [before[0] + 2, before[1] + 2, before[2], before[3] + 2]

        # An archived memory among them: which one, no memory, and no use counted of any of them.
        assert await client.recall_batch_unless_archived(
            [ACTIVE_ONE, ARCHIVED_ONE, ABSENT, ALL_F, RESTATES_ONE]) == ([], {ARCHIVED_ONE})
        assert await client.recall_batch_unless_archived([]) == ([], set())
        assert await counts() == [before[0] + 2, before[1] + 2, before[2], before[3] + 2]


class _ArchivesAfterTheFirstListIsAnswered:
    """The test's connection. Just after the store has answered the first statement about a list of ids,
    it archives one memory, as another session could at that moment."""

    def __init__(self, conn, memory_id):
        self._conn, self._memory_id, self.lists_asked = conn, memory_id, 0

    def __getattr__(self, name):
        return getattr(self._conn, name)

    async def fetch(self, sql, *args, **kwargs):
        rows = await self._conn.fetch(sql, *args, **kwargs)
        if "ANY(" in sql:
            self.lists_asked += 1
            if self.lists_asked == 1:
                await self._conn.execute("UPDATE memories SET archived_at = now() WHERE id = $1", self._memory_id)
        return rows


@pytest.mark.asyncio
async def test_a_memory_archived_while_a_batch_is_answered_is_returned_or_refused_and_never_left_out(migrated_dsn):
    async with client_in_transaction(migrated_dsn) as (_, conn):
        await put(conn, ACTIVE_ONE)
        words = await put(conn, SHARED_ACTIVE)
        racing = _ArchivesAfterTheFirstListIsAnswered(conn, SHARED_ACTIVE)

        class Pool:
            @asynccontextmanager
            async def acquire(self):
                yield racing

        client = api.CognitiveMemory(Pool())
        ids = [str(ACTIVE_ONE), str(SHARED_ACTIVE)]
        for memory_id in (ACTIVE_ONE, SHARED_ACTIVE):
            await conn.execute("UPDATE memories SET last_accessed = $2, access_count = 0 WHERE id = $1", memory_id, OLD)

        async def uses():
            """For the memory that stays active and then for the one that is archived meanwhile: how often
            it was counted as used, and whether that made it recent."""
            rows = [await conn.fetchrow("SELECT access_count, last_accessed FROM memories WHERE id = $1", memory_id)
                    for memory_id in (ACTIVE_ONE, SHARED_ACTIVE)]
            return [(row["access_count"], row["last_accessed"] > OLD) for row in rows]

        assert await uses() == [(0, False), (0, False)]
        # The one statement about the list read both memories before the second was archived, so both are
        # returned and both are counted, the one that is archived by then as much as the one beside it: it
        # was returned, and the write that counts a use is by id alone. Two statements, one to ask which
        # were archived and one to fetch, returned the first alone and counted it.
        found = await mcp._dispatch_tool(client, "recall_batch", {"memory_ids": ids})
        assert sorted(memory.id for memory in found) == sorted([ACTIVE_ONE, SHARED_ACTIVE])
        assert next(memory.content for memory in found if memory.id == SHARED_ACTIVE) == words
        assert racing.lists_asked == 1 and await uses() == [(1, True), (1, True)]
        assert await conn.fetchval("SELECT archived_at IS NOT NULL FROM memories WHERE id = $1", SHARED_ACTIVE)
        # It is archived now. The same batch is refused whole, and neither memory is counted again.
        assert await refusal(client, "recall_batch", {"memory_ids": ids}) == (
            f"Nothing is returned: 1 of the 2 ids was refused. Memory {SHARED_ACTIVE} is archived, so the fetch "
            f"tools do not return it. {ARCHIVED_ADVICE}")
        assert racing.lists_asked == 2 and await uses() == [(1, True), (1, True)]


@pytest.mark.asyncio
async def test_a_prefix_two_rows_share_is_refused_with_both_ids_and_active_ones_first(migrated_dsn):
    async with client_in_transaction(migrated_dsn) as (client, conn):
        await put(conn, SHARED_ARCHIVED, archived=True)
        await put(conn, SHARED_ACTIVE)
        for memory_id in PAIR:
            await put(conn, memory_id)
        for memory_id in CROWD:
            await put(conn, memory_id, archived=True)
        await put(conn, ACTIVE_AFTER_CROWD)

        # The archived row sorts first by id and is named second: the active one is never meant quietly.
        before = await access_count(conn, SHARED_ACTIVE)
        for given in ("ba5e1e55", "BA5E1E55-0000-4000", str(SHARED_ACTIVE)[:-1]):
            assert await refusal(client, "recall_by_id", {"memory_id": given}) == (
                f"Prefix {given} is shared by more than one memory: {SHARED_ACTIVE} (active), "
                f"{SHARED_ARCHIVED} (archived). {ALIKE} {ARCHIVED_ADVICE}")
        assert await access_count(conn, SHARED_ACTIVE) == before
        # The whole id the refusal gave reaches the active one, and the other is called archived.
        assert (await mcp._dispatch_tool(client, "recall_by_id", {"memory_id": str(SHARED_ACTIVE)})).id == SHARED_ACTIVE
        assert (await refusal(client, "recall_by_id", {"memory_id": str(SHARED_ARCHIVED)})).startswith(
            f"Memory {SHARED_ARCHIVED} is archived")

        # Two active rows: both named, and nothing said about archived memories.
        assert await refusal(client, "recall_by_id", {"memory_id": "dab1e000"}) == (
            f"Prefix dab1e000 is shared by more than one memory: {PAIR[0]} (active), {PAIR[1]} (active). {ALIKE}")
        # Six rows: four named, the active one first though its id sorts last, and "and more".
        assert await refusal(client, "recall_batch", {"memory_ids": ["c0de0000"]}) == (
            f"Prefix c0de0000 is shared by more than one memory: {ACTIVE_AFTER_CROWD} (active), {CROWD[0]} (archived), "
            f"{CROWD[1]} (archived), {CROWD[2]} (archived) and more. {ALIKE} {ARCHIVED_ADVICE}")
        # A longer prefix that only the active one has is enough.
        assert (await mcp._dispatch_tool(client, "recall_by_id", {"memory_id": "c0de0000-f"})).id == ACTIVE_AFTER_CROWD


@pytest.mark.asyncio
async def test_the_two_helper_questions(migrated_dsn):
    async with client_in_transaction(migrated_dsn) as (client, conn):
        await put(conn, ACTIVE_ONE)
        await put(conn, ARCHIVED_ONE, archived=True)
        await put(conn, SHARED_ARCHIVED, archived=True)
        # Which of these ids are archived: each once, however often it was given, and never an id no memory has.
        assert await client.archived_among([ACTIVE_ONE, ARCHIVED_ONE, ABSENT, ARCHIVED_ONE, SHARED_ARCHIVED]) == {
            ARCHIVED_ONE, SHARED_ARCHIVED}
        assert await client.archived_among([ACTIVE_ONE, ABSENT]) == set()
        assert await client.archived_among([]) == set()
        # What state is this id in.
        assert [await client.memory_state(memory_id) for memory_id in (ACTIVE_ONE, ARCHIVED_ONE, ABSENT)] == [
            "active", "archived", None]
        # "Archived" is the column the fetches filter on, whatever the status column says.
        await conn.execute("UPDATE memories SET status = 'invalidated' WHERE id = $1", ACTIVE_ONE)
        assert await client.memory_state(ACTIVE_ONE) == "active"
        assert (await client.recall_by_id(ACTIVE_ONE)).id == ACTIVE_ONE
        assert (await mcp._dispatch_tool(client, "recall_by_id", {"memory_id": "5a17ed00"})).id == ACTIVE_ONE


@pytest.mark.asyncio
async def test_the_prefix_statement_can_be_answered_from_the_primary_key(migrated_dsn):
    async with client_in_transaction(migrated_dsn) as (client, conn):
        await put(conn, SHARED_ACTIVE)
        low, high = UUID("ba5e1e55-0000-0000-0000-000000000000"), UUID("ba5e1e55-ffff-ffff-ffff-ffffffffffff")
        statement = api._PREFIX_ROWS_SQL.replace("$1", f"'{low}'::uuid").replace("$2", f"'{high}'::uuid")
        assert "$" not in statement
        assert [tuple(row) for row in await conn.fetch(statement)] == [(SHARED_ACTIVE, True)]
        # A small fixture table is cheapest to read whole. With that plan set aside, the range on the bare id
        # column is one the primary key can serve, which is what keeps the lookup quick in a large store.
        await conn.execute("SET LOCAL enable_seqscan = off")
        plan = "\n".join(row[0] for row in await conn.fetch("EXPLAIN " + statement))
        assert "memories_pkey" in plan and "Seq Scan" not in plan


@pytest.mark.asyncio
async def test_follow_supersedes_gives_what_the_refusal_says_it_gives_for_an_archived_memory(migrated_dsn):
    async with client_in_transaction(migrated_dsn) as (client, conn):
        long = "archived fixture " + uuid4().hex + " " + "lorem " * 80
        assert len(long) > 400
        await put(conn, ACTIVE_ONE)
        await put(conn, ARCHIVED_ONE, archived=True, content=long, reason=f"superseded by {ACTIVE_ONE}")
        await put(conn, SHARED_ARCHIVED, archived=True, reason="retired in a fixture")
        rows = await mcp._dispatch_tool(client, "follow_supersedes", {"memory_id": str(ARCHIVED_ONE)})
        by_id = {row["id"]: row for row in rows}
        own = by_id[str(ARCHIVED_ONE)]
        # The first 400 characters of it, its archive reason, and its possible successors.
        assert own["direction"] == "self" and own["content"] == long[:400]
        assert own["archive_reason"] == f"superseded by {ACTIVE_ONE}" and own["archived_at"]
        assert by_id[str(ACTIVE_ONE)]["direction"] == "successor" and own["successor_id"] == str(ACTIVE_ONE)
        # An archived memory that nothing replaced still answers for itself.
        (alone,) = await mcp._dispatch_tool(client, "follow_supersedes", {"memory_id": str(SHARED_ARCHIVED)})
        assert (alone["id"], alone["direction"], alone["archive_reason"]) == (
            str(SHARED_ARCHIVED), "self", "retired in a fixture")
        # The importance column takes a null. A row on the chain without one does not cost the answer.
        await conn.execute("UPDATE memories SET importance = NULL WHERE id = $1", ARCHIVED_ONE)
        rows = await mcp._dispatch_tool(client, "follow_supersedes", {"memory_id": str(ARCHIVED_ONE)})
        by_id = {row["id"]: row for row in rows}
        assert by_id[str(ARCHIVED_ONE)]["importance"] is None and by_id[str(ARCHIVED_ONE)]["content"] == long[:400]
        assert by_id[str(ACTIVE_ONE)]["direction"] == "successor" and by_id[str(ACTIVE_ONE)]["importance"] == 0.5


@pytest.mark.asyncio
async def test_the_read_of_an_archived_memory_gives_it_whole_and_counts_nothing(migrated_dsn):
    async with client_in_transaction(migrated_dsn) as (client, conn):
        long = "archived fixture " + uuid4().hex + "\n" + "lorem " * 120
        assert len(long) > 400
        await put(conn, ACTIVE_ONE)
        await put(conn, ARCHIVED_ONE, archived=True, content=long, reason="retired in a fixture")
        await conn.execute("UPDATE memories SET last_accessed = $2, access_count = 0 WHERE id = $1", ARCHIVED_ONE, OLD)
        assert await client.archived_memory(ARCHIVED_ONE) == api.ArchivedMemory(
            id=ARCHIVED_ONE, content=long, archived_at=WHEN, archive_reason="retired in a fixture")
        # Reading it wrote nothing to its row.
        assert tuple(await conn.fetchrow(
            "SELECT last_accessed, access_count FROM memories WHERE id = $1", ARCHIVED_ONE)) == (OLD, 0)
        # It returns no active memory, and nothing for an id no memory has; the fetch still leaves an
        # archived memory out.
        assert await client.archived_memory(ACTIVE_ONE) is None and await client.archived_memory(ABSENT) is None
        assert await client.recall_by_id(ARCHIVED_ONE) is None
        # Its short id: a whole id for a reader that prints archived memories, a refusal for the fetch tools.
        assert await client.resolve_recall_id("c10ced00", archived_too=True) == ARCHIVED_ONE
        assert (await refusal(client, "recall_by_id", {"memory_id": "c10ced00"})).startswith(
            f"Prefix c10ced00 names one memory, {ARCHIVED_ONE}, and it is archived")
        # Archived by the store's own function with no reason given, its reason comes back empty.
        await mcp._dispatch_tool(client, "forget", {"memory_id": str(ACTIVE_ONE)})
        forgotten = await client.archived_memory(ACTIVE_ONE)
        assert forgotten.archive_reason == "" and forgotten.archived_at is not None


def test_sill_show_prints_an_archived_memory_whole_from_a_real_store(migrated_dsn, monkeypatch, tmp_path, capsys):
    import psycopg2
    import sill_cli
    selected = tmp_path / "selected.env"
    selected.write_text("SILL_DB_DSN=" + migrated_dsn + "\n")
    monkeypatch.setenv("SILL_INSTANCE_ENV_FILE", str(selected))
    monkeypatch.setenv("SILL_DB_DSN", "postgresql://stale:unused@localhost:1/wrong")
    content = "archived fixture for the command " + uuid4().hex + "\n" + "lorem " * 120 + "\n  its last line "
    with psycopg2.connect(migrated_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT memory_id FROM public.mint_memory('semantic', %s)", (content,))
            mid = str(cur.fetchone()[0])
            cur.execute("UPDATE memories SET archived_at = now(), archive_reason = %s, last_accessed = %s, "
                        "access_count = 0 WHERE id = %s", ("replaced in a fixture", OLD, mid))
    try:
        # By its whole id, by the eight characters a recall block would print, and by its digits alone.
        for given in (mid, mid[:8], mid.replace("-", "").upper()):
            assert sill_cli.main(["show", given]) == 0
            marked, _, text = capsys.readouterr().out.partition("\n")
            assert text == content + "\n"
            assert marked.startswith(f"Memory {mid} is archived (since ")
            assert marked.endswith("; reason: 'replaced in a fixture'). Its text:")
        # Nothing was counted as a use of it.
        with conn.cursor() as cur:
            cur.execute("SELECT last_accessed, access_count FROM memories WHERE id = %s", (mid,))
            assert cur.fetchone() == (OLD, 0)
    finally:
        with conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM memories WHERE id = %s", (mid,))
        conn.close()
