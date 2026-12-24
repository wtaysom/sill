"""A name or a quoted phrase looked up by itself, on the real schema.

recall_core.word_rows() is one statement over memories.content_tsv and
memories.embedding; it goes through neither fast_recall nor hybrid_recall. The
unit tests check how the statement is written. These check what the store
answers: which memories count as holding a name or a phrase, how many it says
hold it, and that a holder too far from the text round the name brings nothing
through fused_recall.

Synthetic text, in a transaction that is rolled back.
"""
import json
import math
from uuid import uuid4

from test_passage_recall import TOPICAL_EMBEDDING, mint

# The topical stand-in gives two texts on one topic a cosine near 0.64 and two on
# different topics one near zero. A text marked "aside" sits further out on its
# topic: near 0.40 from an ordinary text on the same topic, which is over the
# floor for a name few memories hold and under every ordinary neighbour.
ASIDE_EMBEDDING = TOPICAL_EMBEDDING + """
CREATE OR REPLACE FUNCTION public.fixture_embedding(text_content text) RETURNS vector LANGUAGE sql IMMUTABLE AS $$
  SELECT (SELECT array_agg(weight.topic * t.v + weight.own * w.v ORDER BY t.i)
          FROM unnest(public.fixture_hash_vec(COALESCE(substring(text_content from 'topic[0-9]+'), 'none'))) WITH ORDINALITY AS t(v, i)
          JOIN unnest(public.fixture_hash_vec(text_content)) WITH ORDINALITY AS w(v, i) USING (i)
          CROSS JOIN (SELECT CASE WHEN text_content LIKE '%aside%' THEN 0.5 ELSE 0.8 END AS topic,
                             CASE WHEN text_content LIKE '%aside%' THEN 0.866 ELSE 0.6 END AS own) weight)::vector
$$;
"""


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
    with db.cursor() as cur:
        cur.execute(ASIDE_EMBEDDING)
    name = "Hartwell"
    context = "topic01 The contractor's letters to the directors."
    _, aside, _, nearest = mint(
        db,
        "topic02 Hartwell drew a map of the orchard.",
        "topic01 aside Hartwell copied the first letter.",
        "topic03 Hartwell sold his fishing boat.",
        "topic01 Hartwell wrote to the directors.")
    rows = core.word_rows(name, context)
    assert [row["id"] for row in rows] == [nearest, aside]
    assert {row["matches"] for row in rows} == {4}
    assert len(core.word_rows(name, context, limit=10)) == 4
    assert not errors


def test_a_phrase_is_found_letter_for_letter(db, monkeypatch):
    core, errors = lookups_through(db, monkeypatch)
    tag = uuid4().hex[:10]
    hyphen, capitals, apart, one_word, late, percent, lookalike, slash = mint(
        db,
        f"She called it tide-table arithmetic in her note {tag}.",
        f"TIDE-TABLE ARITHMETIC was the heading {tag}.",
        f"The arithmetic of a tide table is simple {tag}.",
        f"The last ferry is too late for you {tag}, said the miller.",
        f"The ferry ran late on market day {tag}.",
        f"The yield was 100% a_b in the ledger {tag}.",
        f"The yield was 1000 axb in the ledger {tag}.",
        f"She filed it under back\\slash here {tag}.")
    context = f"what the note {tag} said"

    def ids(phrase, **kwargs):
        return {row["id"] for row in core.word_rows(phrase, context, limit=10, **kwargs)}

    assert ids("tide-table arithmetic", literal=True) == {hyphen, capitals}
    # One word that search keeps ("late"): as a name it matches every memory with that
    # word; as a phrase only the memory that holds the phrase itself.
    assert ids("late for you") == {one_word, late}
    assert ids("late for you", literal=True) == {one_word}
    assert core.word_rows("late for you", context, literal=True)[0]["matches"] == 1
    # LIKE's wildcards and its escape character match only themselves.
    assert ids("100% a_b", literal=True) == {percent}
    assert ids("back\\slash here", literal=True) == {slash}
    assert ids("O'Brien's ledger", literal=True) == set()
    assert not errors


def test_a_holder_too_far_from_the_message_brings_nothing_and_a_near_one_takes_the_last_place(db, monkeypatch):
    core, errors = lookups_through(db, monkeypatch)
    tag = uuid4().hex[:10]
    near_name, far_name = "Marguerite" + tag, "Septimus" + tag
    with db.cursor() as cur:
        cur.execute(ASIDE_EMBEDDING)
    crowd = mint(db, *[f"topic01 {tag} minute {k}: the harbour board met about the ledgers again."
                       for k in range(20)])
    with db.cursor() as cur:
        cur.execute("SELECT memory_id FROM public.mint_memory('semantic',%s)",
                    (f"topic01 aside {tag}: {near_name} copied the tide tables out by hand.",))
        near = str(cur.fetchone()[0])
        cur.execute("SELECT memory_id FROM public.mint_memory('semantic',%s)",
                    (f"topic02 {tag}: {far_name} resigned as treasurer at Michaelmas.",))
        far = str(cur.fetchone()[0])
        cur.execute("SELECT count(*) FROM (SELECT public.recompute_neighborhood(id) FROM memories "
                    "WHERE archived_at IS NULL) done")
    message = f"What did the topic01 {tag} minutes say when {near_name} and {far_name} met the harbour board?"

    [near_row] = core.word_rows(near_name, message)
    [far_row] = core.word_rows(far_name, message)
    assert near_row["id"] == near and core.NAME_FLOOR <= near_row["score"] < 0.55
    assert far_row["id"] == far and far_row["score"] < core.NAME_FLOOR

    plain = core.fused_recall(message, limit=5)
    assert len(plain) == 5 and {row["id"] for row in plain} <= set(crowd)     # the crowd outranks both
    shown = core.fused_recall(message, limit=5, words=lambda name, context="": core.word_rows(name, context))
    assert [row["id"] for row in shown[:4]] == [row["id"] for row in plain[:4]]
    assert shown[4]["id"] == near and shown[4]["name"] == near_name
    assert far not in [row["id"] for row in shown]
    assert not errors
