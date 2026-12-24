"""One name or one phrase, looked up by itself: the statement and its call.

hybrid_recall builds its full-text half with plainto_tsquery, which wants every
word of a query. A message's words asked together match almost nothing by text,
so a name in it is left to the vector. recall_core.word_rows() asks for the
memories that hold one name (or, with `literal`, one phrase letter for letter)
and orders them by nearness to the text round it.

No database and no subprocess: the transport is replaced.
backend/tests/integration/test_name_phrase_recall.py runs the statement on the
real schema.
"""
import json
import subprocess
import time

import pytest

from scripts import recall_core as core

ROW = {"id": "5a1e0f6c-0000-4000-8000-000000000001", "type": "semantic", "score": 0.41, "matches": 2,
       "importance": 0.5, "content": "Ambrose Fenn fell out with the water bailiff over the eel traps."}


def transport(monkeypatch, stdout="", returncode=0):
    """Replace the child process; returns the list of (args, kwargs) it was started with."""
    started = []

    def run(args, **kwargs):
        started.append((args, kwargs))
        return subprocess.CompletedProcess(args, returncode, stdout, "private error detail")

    monkeypatch.delenv("SILL_INSTANCE_ENV_FILE", raising=False)
    monkeypatch.setattr(subprocess, "run", run)
    return started


# --- the statement ----------------------------------------------------------------------

@pytest.mark.parametrize("name, context", [
    ("", "context"), ("   ", "context"), ("Fenn", ""), ("Fenn", " \n "), (None, "context"), ("Fenn", 5), (7, 7)])
def test_nothing_to_ask_is_no_statement_and_no_call(monkeypatch, name, context):
    started = transport(monkeypatch)
    assert core.word_sql(name, context) is None
    assert core.word_rows(name, context) == []
    assert started == []


def test_a_name_is_asked_as_search_reads_it_and_a_phrase_letter_for_letter_as_well():
    plain = core.word_sql("Ambrose Fenn", "some context")
    literal = core.word_sql("cheap for you", "some context", literal=True)
    assert "ILIKE" not in plain
    assert "m.content_tsv @@ q.t" in plain
    assert "m.content ILIKE '%cheap for you%' ESCAPE '\\'" in literal
    # Search alone counts for a phrase only when more than one of its words is kept.
    assert "numnode(q.t) > 1 AND m.content_tsv @@ q.t" in literal


def test_quotes_and_like_wildcards_are_written_out():
    plain = core.word_sql("O'Brien", "the miller's ledger")
    assert "plainto_tsquery('english', 'O''Brien')" in plain
    assert "get_embedding('the miller''s ledger', 'query')" in plain
    literal = core.word_sql("100% of O'Brien's a_b \\ c", "context", literal=True)
    assert "ILIKE '%100\\% of O''Brien''s a\\_b \\\\ c%' ESCAPE '\\'" in literal


def test_the_statement_embeds_the_context_once_and_counts_the_holders():
    sql = core.word_sql("Ambrose Fenn", "what did the miller say about the weir", 3)
    assert sql.count("get_embedding(") == 1 and "'query'" in sql
    assert sql.count("MATERIALIZED") == 2           # get_embedding is volatile: once, not once per row
    assert " AS score" in sql and "(SELECT count(*) FROM hits) AS matches" in sql
    assert "superseded_by" not in sql
    assert "FROM public.memories m" in sql
    assert "m.status = 'active' AND m.archived_at IS NULL" in sql
    assert "h.embedding IS NOT NULL" in sql and "<> 'NaN'::float8" in sql
    assert "LIMIT 3" in sql
    assert not sql.rstrip().endswith(";")           # the transport adds its own COMMIT after it


def test_name_and_context_are_cut_as_a_query_is():
    sql = core.word_sql("n" * 500, "c" * 5000)
    assert "n" * 200 in sql and "n" * 201 not in sql
    assert "c" * 1000 in sql and "c" * 1001 not in sql


# --- the call ---------------------------------------------------------------------------

def test_rows_come_back_with_their_count_and_their_nearness(monkeypatch):
    started = transport(monkeypatch, json.dumps(ROW) + "\n" + json.dumps(dict(ROW, id=ROW["id"][:-1] + "2", score=0.3)))
    rows = core.word_rows("Ambrose Fenn", "what did the miller say")
    assert [(row["matches"], row["score"]) for row in rows] == [(2, 0.41), (2, 0.3)]
    assert len(started) == 1
    assert "plainto_tsquery('english', 'Ambrose Fenn')" in started[0][0][-1]
    assert "ILIKE" not in started[0][0][-1]


def test_literal_reaches_the_statement(monkeypatch):
    started = transport(monkeypatch, json.dumps(ROW))
    core.word_rows("eel traps below", "what did the miller say", literal=True)
    assert "m.content ILIKE '%eel traps below%'" in started[0][0][-1]


def test_a_lookup_waits_the_smaller_of_its_own_limit_and_what_the_deadline_leaves(monkeypatch):
    started = transport(monkeypatch, json.dumps(ROW))
    core.word_rows("Ambrose Fenn", "context")
    assert started[-1][1]["timeout"] == core.NAME_SECONDS == 4
    core.word_rows("Ambrose Fenn", "context", deadline=time.monotonic() + 1.5)
    assert 0 < started[-1][1]["timeout"] <= 1.5
    core.word_rows("Ambrose Fenn", "context", timeout=2, deadline=time.monotonic() + 30)
    assert started[-1][1]["timeout"] == 2


def test_past_the_deadline_nothing_is_started_and_the_lookup_says_it_could_not_answer(monkeypatch):
    started = transport(monkeypatch, json.dumps(ROW))
    with pytest.raises(core.RecallUnavailable):
        core.word_rows("Ambrose Fenn", "context", deadline=time.monotonic() - 1)
    assert started == []


def test_a_failed_call_is_not_an_empty_answer(monkeypatch):
    transport(monkeypatch, "", returncode=1)
    with pytest.raises(core.RecallUnavailable) as failure:
        core.word_rows("Ambrose Fenn", "context")
    assert "private error detail" not in str(failure.value)
    transport(monkeypatch, "")
    assert core.word_rows("Ambrose Fenn", "context") == []


@pytest.mark.parametrize("row", [
    {k: v for k, v in ROW.items() if k != "matches"},
    dict(ROW, matches="2"), dict(ROW, matches=True), dict(ROW, matches=0), dict(ROW, matches=1.5),
    {k: v for k, v in ROW.items() if k != "score"}, dict(ROW, score=float("nan")), dict(ROW, score=None),
])
def test_a_row_without_a_count_or_a_finite_nearness_fails_the_call(monkeypatch, row):
    transport(monkeypatch, json.dumps(row))
    with pytest.raises(core.RecallUnavailable):
        core.word_rows("Ambrose Fenn", "context")
