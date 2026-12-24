"""A name or a quoted phrase looked up by itself, on the real schema.

recall_core.word_rows() is one statement over memories.content_tsv and
memories.embedding; it goes through neither fast_recall nor hybrid_recall. The
unit tests check how the statement is written. These check what the store
answers: which memories count as holding a name or a phrase, and how many it
says hold it.

Synthetic text, in a transaction that is rolled back.
"""
import json
import math
from uuid import uuid4

from test_passage_recall import mint


def lookups_through(db, monkeypatch):
    """Send recall_core's SQL down the fixture's own connection; returns (recall_core, errors).

    As test_passage_recall.recall_through, and taking the wait and the deadline that
    word_rows and a deadline-bound recall_rows hand the transport.
    """
    from scripts import recall_core as core

    errors = []

    def query(sql, **kwargs):
        try:
            with db.cursor() as cur:
                cur.execute(sql)
                return "\n".join(json.dumps(row[0]) for row in cur.fetchall())
        except Exception as exc:
            errors.append(exc)
            raise

    monkeypatch.setattr(core, "_run_sql", query)
    return core, errors


def test_the_memory_that_holds_a_name_comes_back_with_the_count_and_archiving_removes_both(db, monkeypatch):
    core, errors = lookups_through(db, monkeypatch)
    name = "Marguerite" + uuid4().hex[:10]
    holds, other, _ = mint(
        db,
        f"{name} kept the tide tables for thirty years.",
        "The ferry ran on market days only.",
        "Nobody wrote back about the orchard grafts.")
    rows = core.word_rows(name, "Who kept the tide tables?")
    assert [row["id"] for row in rows] == [holds]
    assert rows[0]["matches"] == 1
    assert isinstance(rows[0]["score"], (int, float)) and math.isfinite(rows[0]["score"])
    assert rows[0]["type"] == "semantic" and name in rows[0]["content"]
    # The possessive is the same word to full-text search.
    assert [row["id"] for row in core.word_rows(name + "'s", "Who kept the tide tables?")] == [holds]
    with db.cursor() as cur:
        cur.execute("UPDATE memories SET status='invalidated' WHERE id=%s", (holds,))
    assert core.word_rows(name, "Who kept the tide tables?") == []
    with db.cursor() as cur:
        cur.execute("UPDATE memories SET status='active', archived_at=now() WHERE id=%s", (holds,))
    assert core.word_rows(name, "Who kept the tide tables?") == []
    assert not errors


def test_every_holder_is_counted_and_only_the_nearest_are_returned(db, monkeypatch):
    core, errors = lookups_through(db, monkeypatch)
    name = "Hartwell" + uuid4().hex[:10]
    held = mint(db, *[f"{name} wrote letter number {k} to the directors." for k in range(4)])
    rows = core.word_rows(name, "the contractor's letters")
    assert len(rows) == 2 and {row["id"] for row in rows} <= set(held)
    assert {row["matches"] for row in rows} == {4}
    assert len(core.word_rows(name, "the contractor's letters", limit=10)) == 4
    assert not errors


def test_a_phrase_is_found_letter_for_letter(db, monkeypatch):
    core, errors = lookups_through(db, monkeypatch)
    tag = uuid4().hex[:10]
    hyphen, capitals, apart, one_word, cheap, percent, lookalike, slash = mint(
        db,
        f"She called it tide-table arithmetic in her note {tag}.",
        f"TIDE-TABLE ARITHMETIC was the heading {tag}.",
        f"The arithmetic of a tide table is simple {tag}.",
        f"It is cheap for you {tag}, said the ferryman.",
        f"A cheap ticket for the Tuesday crossing {tag}.",
        f"The yield was 100% a_b in the ledger {tag}.",
        f"The yield was 1000 axb in the ledger {tag}.",
        f"She filed it under back\\slash here {tag}.")
    context = f"what the note {tag} said"

    def ids(phrase, **kwargs):
        return {row["id"] for row in core.word_rows(phrase, context, limit=10, **kwargs)}

    assert ids("tide-table arithmetic", literal=True) == {hyphen, capitals}
    # One word that search keeps ("cheap"): as a name it matches every memory with that
    # word; as a phrase only the memory that holds the phrase itself.
    assert ids("cheap for you") == {one_word, cheap}
    assert ids("cheap for you", literal=True) == {one_word}
    assert core.word_rows("cheap for you", context, literal=True)[0]["matches"] == 1
    # LIKE's wildcards and its escape character match only themselves.
    assert ids("100% a_b", literal=True) == {percent}
    assert ids("back\\slash here", literal=True) == {slash}
    assert ids("O'Brien's ledger", literal=True) == set()
    assert not errors
