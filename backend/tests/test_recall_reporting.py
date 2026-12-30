"""Behaviours of the recall failure report that no other test held."""
import io
import json
import subprocess
import sys
import threading
from uuid import UUID

import pytest

from scripts import recall_core as core

SHORT = 'Did Mira Kestrel label the "winter seed trays" before moving the planters?'
LONG = SHORT + "\n\n" + "\n\n".join(
    f"Plot {n} had basil, chives and dwarf tomatoes. How many weeks passed between sowing and planting? "
    "The gardeners measured soil moisture and counted the seedlings at dawn."
    for n in range(15))
ROWS = "\n".join(json.dumps(dict(id=str(UUID(int=n << 96)), content="The planters held basil. " * 18,
                                 type="semantic", score=.82, matches=5, importance=.7))
                 for n in range(1, 6))
RECALL = ("fast_recall(", "hybrid_recall(", "plainto_tsquery")


def stand_in(answer):
    """subprocess.run for the container transport. `answer(n, sql)` is called for the
    n-th recall query and returns a CompletedProcess or raises."""
    seen, lock = [], threading.Lock()

    def run(argv, **kwargs):
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 1, "", "")
        assert argv[0] == "docker"
        sql = argv[-1]
        if not any(part in sql for part in RECALL):
            return subprocess.CompletedProcess(argv, 0, "", "")
        with lock:
            seen.append(sql)
            n = len(seen)
        return answer(n, argv)

    return run, seen


def whole_hook(prompt_hook, monkeypatch, run, prompt=SHORT, cap=None, pattern=""):
    monkeypatch.setenv("SILL_RECALL_QUIET", "1")
    hook = prompt_hook.head()
    if cap is not None:
        hook.CONTEXT_CAP = cap
    if pattern:
        key = hook.hook_session_path_key("seed-test")
        (prompt_hook.log_dir / f"response-patterns-last-{key}.json").write_text(
            json.dumps({"warnings": [pattern]}))
    hook.search_episodic_memory = lambda q: []
    monkeypatch.setattr(subprocess, "run", run)
    out = prompt_hook.run(hook, dict(prompt=prompt, session_id="seed-test"))
    return out["hookSpecificOutput"]["additionalContext"], out["systemMessage"], hook


# --- the tally -------------------------------------------------------------------------

def test_a_wordless_error_is_named_by_its_type():
    tally = core.QueryTally()
    tally.record(TimeoutError())
    assert (tally.asked, tally.failed, tally.first) == (1, 1, "TimeoutError")


@pytest.mark.parametrize("answer", [
    pytest.param(({"id": "a"},), id="not-a-list"),
    pytest.param([["not", "a", "row"]], id="row-not-a-dict"),
    pytest.param([{"content": "no id"}], id="row-without-id"),
    pytest.param([{"id": ""}], id="row-with-blank-id"),
])
def test_an_answer_that_is_not_rows_is_a_failed_query(answer):
    tally = core.QueryTally()
    with pytest.raises(core.RecallUnavailable):
        tally.query(lambda: answer)
    assert (tally.asked, tally.failed) == (1, 1)
    assert tally.query(lambda: [{"id": "a"}]) == [{"id": "a"}]
    assert (tally.asked, tally.failed) == (2, 1)


def test_the_tally_counts_under_its_lock():
    """Lanes record from worker threads. On CPython 3.12 the counts came out right
    without the lock, so this holds the lock itself, not a race."""
    tally = core.QueryTally()
    held = []

    class Watch:
        def __enter__(self):
            held.append((tally.asked, tally.failed))

        def __exit__(self, *exc):
            return False

    tally.lock = Watch()
    tally.record()
    tally.record(RuntimeError("x"))
    assert held == [(0, 0), (1, 0)] and (tally.asked, tally.failed) == (2, 1)


# --- what the transports hand to the private log ---------------------------------------

def test_selected_child_names_a_fault_that_is_not_the_stores_by_type_only(monkeypatch, capsys):
    async def fail(payload):
        raise ValueError("invalid DSN: postgresql://reader:orchard-gate@localhost:6123/garden")

    monkeypatch.setattr(core, "_selected_query", fail)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"sql":"synthetic statement"}'))
    with pytest.raises(SystemExit) as failed:
        core._selected_main()
    assert failed.value.code == 1
    assert capsys.readouterr().err.strip() == "ValueError"


def test_selected_child_keeps_a_refused_connections_own_words(monkeypatch, capsys):
    async def fail(payload):
        raise ConnectionRefusedError(61, "Connect call failed ('127.0.0.1', 6123)")

    monkeypatch.setattr(core, "_selected_query", fail)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"sql":"synthetic statement"}'))
    with pytest.raises(SystemExit):
        core._selected_main()
    assert "Connect call failed ('127.0.0.1', 6123)" in capsys.readouterr().err


def run_sql_failure(monkeypatch, run):
    monkeypatch.delenv("SILL_INSTANCE_ENV_FILE", raising=False)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(core.RecallUnavailable) as failed:
        core._run_sql("SELECT 'a sentence the person typed'")
    return failed.value


def test_a_rejected_statements_diagnostic_is_one_line_without_the_statement(monkeypatch):
    error = "ERROR:  first line\nDETAIL:  second line\nLINE 1: SELECT 'a sentence the person typed'\n   ^"
    failure = run_sql_failure(monkeypatch, lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", error))
    assert failure.diagnostic == "ERROR: first line DETAIL: second line"
    assert "person typed" not in str(failure)


def test_a_timed_out_requests_diagnostic_leaves_out_the_command(monkeypatch):
    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 3)

    failure = run_sql_failure(monkeypatch, run)
    assert failure.diagnostic == "timed out"
    assert "person typed" not in str(failure)


def test_an_answer_that_will_not_decode_is_a_store_that_could_not_answer(monkeypatch):
    def run(argv, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    assert run_sql_failure(monkeypatch, run).diagnostic == "UnicodeDecodeError"


def test_a_timed_out_query_puts_no_statement_in_the_hooks_log(prompt_hook, monkeypatch):
    def answer(n, argv):
        raise subprocess.TimeoutExpired(argv, 3)

    run, seen = stand_in(answer)
    context, person, hook = whole_hook(prompt_hook, monkeypatch, run)
    log = hook.LOG_FILE.read_text()
    assert f"All {len(seen)} of this message's memory queries failed" in context
    assert "First error: timed out" in log
    for private in ("fast_recall(", "hybrid_recall(", "SELECT", "docker"):
        assert private not in log and private not in context + person


def test_a_first_error_of_several_lines_is_logged_on_one(prompt_hook, monkeypatch):
    def answer(n, argv):
        raise OSError("first line\nsecond line")

    run, _ = stand_in(answer)
    context, _, hook = whole_hook(prompt_hook, monkeypatch, run)
    entries = [line for line in hook.LOG_FILE.read_text().splitlines() if "[RECALL UNAVAILABLE]" in line]
    assert len(entries) == 1 and entries[0].endswith("First error: first line second line")
    assert "second line" not in context


# --- the block ---------------------------------------------------------------------------

def test_two_failures_of_two_are_not_called_one(prompt_hook, monkeypatch):
    hook = prompt_hook.head()
    hook.build_time_header = lambda *a, **k: ("", "")
    hook.search_episodic_memory = lambda q: []
    monkeypatch.setattr(hook.recall_passages, "_queries", lambda text: [(False, "Mira Kestrel")])
    run, seen = stand_in(lambda n, argv: subprocess.CompletedProcess(argv, 2, "", "FATAL: no"))
    monkeypatch.setattr(subprocess, "run", run)
    result = prompt_hook.run(hook, {"prompt": LONG, "session_id": "sprouts"})
    assert len(seen) == 2
    assert result["hookSpecificOutput"]["additionalContext"].startswith(
        "[RECALL UNAVAILABLE] All 2 of this message's memory queries failed")


def test_a_failure_nothing_counted_is_still_said(prompt_hook, monkeypatch):
    """A caller's fault outside the counted queries must not turn into silence."""
    monkeypatch.setenv("SILL_RECALL_QUIET", "1")
    hook = prompt_hook.head()
    hook.search_episodic_memory = lambda q: []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", ""))

    def uncounted(*args, **kwargs):
        raise core.RecallUnavailable("offline")

    monkeypatch.setattr(core, "fused_recall", uncounted)
    out = prompt_hook.run(hook, dict(prompt=SHORT, session_id="seed-test"))
    assert "[RECALL UNAVAILABLE]" in out["hookSpecificOutput"]["additionalContext"]
    assert "[sill] Store recall failed." in out["systemMessage"]
    assert "First error: offline" in hook.LOG_FILE.read_text()


@pytest.mark.parametrize("found", [5, 0])
def test_an_answering_store_still_logs_what_it_found(prompt_hook, monkeypatch, found):
    run, _ = stand_in(lambda n, argv: subprocess.CompletedProcess(argv, 0, ROWS if found else "", ""))
    context, person, hook = whole_hook(prompt_hook, monkeypatch, run)
    assert f"Found {found} memories" in hook.LOG_FILE.read_text()
    assert "[RECALL " not in context and "Store recall" not in person


def test_the_block_and_its_separators_fit_under_a_cap_one_short(prompt_hook, monkeypatch):
    """Lower the cap one unit at a time from an exact fit: every blank line between the
    pattern check, the time header, the block and the memories is counted."""
    pattern = "[PATTERN CHECK] " + "🌱" * 40

    def measure(cap):
        def answer(n, argv):
            if n % 2:
                return subprocess.CompletedProcess(argv, 2, "", "FATAL: no")
            return subprocess.CompletedProcess(argv, 0, ROWS, "")
        run, _ = stand_in(answer)
        context, _, hook = whole_hook(prompt_hook, monkeypatch, run, cap=cap, pattern=pattern)
        return len(context.encode("utf-16-le", "surrogatepass")) // 2, context.count("id=")

    full, shown = measure(9500)
    assert shown == 5
    assert measure(full) == (full, 5)
    for short in range(1, 8):
        size, kept = measure(full - short)
        assert size <= full - short and kept == 4


# --- the standalone diagnostic's library --------------------------------------------------

def test_the_library_keeps_partial_results_even_when_asked_to_raise(monkeypatch):
    from scripts import recall_lib
    row = json.loads(ROWS.splitlines()[0])

    def answer(sql, **kwargs):
        if "fast_recall(" in sql:
            raise core.RecallUnavailable("offline")
        return json.dumps(row)

    monkeypatch.setattr(core, "_run_sql", answer)
    assert [r["id"] for r in recall_lib.query_memories("What size was the brass fitting?")] == [row["id"]]
    found, rank, rows = recall_lib.memory_in_recall(row["id"], "What size was the brass fitting?")
    assert (found, rank, len(rows)) == (True, 1, 1)
    tally = core.QueryTally()
    partial = recall_lib.query_memories("What size was the brass fitting?", raise_on_error=True, tally=tally)
    assert partial == rows and 0 < tally.failed < tally.asked
    assert recall_lib.memory_in_recall(row["id"], "What size was the brass fitting?", raise_on_error=True) == (
        found, rank, rows)


def test_the_librarys_lookup_by_id_does_not_raise_by_default(monkeypatch):
    from scripts import recall_lib

    def refuse(sql, **kwargs):
        raise core.RecallUnavailable("offline")

    monkeypatch.setattr(core, "_run_sql", refuse)
    assert recall_lib.memory_in_recall(str(UUID(int=1)), "What size was the brass fitting?") == (False, None, [])
    with pytest.raises(core.RecallUnavailable):
        recall_lib.memory_in_recall(str(UUID(int=1)), "What size was the brass fitting?", raise_on_error=True)
