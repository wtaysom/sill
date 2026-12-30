"""Run the installed hook code with both child transports replaced at the pipe."""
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


class Store:
    def __init__(self, mode, selected=False):
        self.mode, self.selected = mode, selected
        self.queries, self.failed = [], 0
        self.lock = threading.Lock()

    def __call__(self, argv, **kwargs):
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 1, "", "")
        if self.selected:
            assert argv[0] == sys.executable
            sql = json.loads(kwargs["input"])["sql"]
        else:
            assert argv[0] == "docker"
            sql = argv[-1]
        if not any(part in sql for part in ("fast_recall(", "hybrid_recall(", "plainto_tsquery")):
            return subprocess.CompletedProcess(argv, 0, "", "")
        with self.lock:
            self.queries.append(sql)
            fail = (self.mode in ("refused", "missing", "timeout", "invalid", "silent")
                    or self.mode.startswith("alternate") and len(self.queries) % 2
                    or self.mode == "phrase" and "ILIKE" in sql
                    or self.mode == "name" and "plainto_tsquery" in sql and "ILIKE" not in sql)
            self.failed += bool(fail)
        if not fail:
            return subprocess.CompletedProcess(argv, 0, "" if "empty" in self.mode else ROWS, "")
        if self.mode == "missing":
            raise FileNotFoundError("missing transport")
        if self.mode == "timeout":
            raise subprocess.TimeoutExpired(argv, 3)
        if self.mode == "invalid":
            return subprocess.CompletedProcess(argv, 0, "corrupt stream", "")
        if self.mode == "silent":
            return subprocess.CompletedProcess(argv, 137, "", "")
        error = "FATAL: private diagnostic " + "x" * 600 + "\nLINE 1: SELECT 'private statement'"
        return subprocess.CompletedProcess(argv, 2, "", error)


def exercise(prompt_hook, monkeypatch, store, prompt=SHORT, codex=False, cap=9500, pattern=""):
    if store.selected:
        instance = prompt_hook.log_dir / "target.env"
        instance.write_text("SILL_DB_DSN=postgresql://reader@localhost:6123/garden\n")
        monkeypatch.setenv("SILL_INSTANCE_ENV_FILE", str(instance))
    monkeypatch.setenv("SILL_RECALL_QUIET", "1")
    hook = prompt_hook.head()
    hook.CONTEXT_CAP = cap
    if pattern:
        key = hook.hook_session_path_key("seed-test")
        (prompt_hook.log_dir / f"response-patterns-last-{key}.json").write_text(
            json.dumps({"warnings": [pattern]}))
    hook.search_episodic_memory = lambda q: []
    monkeypatch.setattr(subprocess, "run", store)
    payload = dict(prompt=prompt, session_id="seed-test")
    if codex:
        payload["turn_id"] = "turn-6"
    out = prompt_hook.run(hook, payload)
    return out["hookSpecificOutput"]["additionalContext"], out["systemMessage"], hook.LOG_FILE


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("prompt", [SHORT, pytest.param(LONG, id="passages")])
@pytest.mark.parametrize("mode", ["refused", "alternate", "empty", "rows", "missing", "timeout",
                                  "invalid", "silent", "alternate-empty", "phrase"])
def test_prompt_retrievals(prompt_hook, monkeypatch, selected, prompt, mode):
    store = Store(mode, selected)
    context, person, path = exercise(prompt_hook, monkeypatch, store, prompt, codex=selected)
    n, k = len(store.queries), store.failed
    assert n >= 2 and context.startswith("[TIME]")
    log = path.read_text()
    if mode in ("empty", "rows"):
        assert "[RECALL " not in context + log and "Store recall" not in person
        assert ("[SPONTANEOUS RECALL]" in context) == (mode == "rows")
        return
    assert k
    assert "Found 0 memories" not in log
    if k == n:
        head = f"[RECALL UNAVAILABLE] All {n} of this message's memory queries failed"
        line = "[sill] Store recall failed."
        assert "absence of memories here says nothing about what is stored" in context
        assert "[SPONTANEOUS RECALL]" not in context
    else:
        head = f"[RECALL INCOMPLETE] {k} of this message's {n} memory queries failed."
        line = f"[sill] Store recall incomplete: {k} of {n} queries failed."
        if mode == "alternate-empty":
            assert "The other queries found nothing" in context
        else:
            assert ("The memories shown are what the other queries found; any that only the failed queries "
                    "would have found are not here.") in context
            assert context.index(head) < context.index("[SPONTANEOUS RECALL]")
    assert context.split("\n\n")[1].startswith(head)
    assert f"Log: {path}" in context
    assert f"{line} See {path} for details." in person.splitlines()
    assert "private diagnostic" not in context + person and "private statement" not in context + person
    entries = [entry for entry in log.splitlines() if head in entry]
    assert len(entries) == 1 and str(path) in entries[0]
    assert "private statement" not in log and "LINE 1" not in log
    reason = {"silent": "exit 137", "missing": "missing transport", "timeout": "timed out",
              "invalid": "invalid JSON"}.get(mode, "private diagnostic")
    assert reason in log


@pytest.mark.parametrize("selected", [False, True])
def test_query_text_is_encodable(prompt_hook, monkeypatch, selected):
    store = Store("name", selected)
    context, _, _ = exercise(prompt_hook, monkeypatch, store, SHORT + " soil\x00 sample \ud834")
    assert store.failed and "[RECALL INCOMPLETE]" in context
    assert f"{store.failed} of this message's {len(store.queries)} memory queries failed" in context
    for query in store.queries:
        assert b"\0" not in query.encode()


@pytest.mark.parametrize("cap", [2320, 1050])
def test_trim_with_warning_and_pattern(prompt_hook, monkeypatch, cap):
    context, _, _ = exercise(prompt_hook, monkeypatch, Store("alternate"), cap=cap,
                             pattern="[PATTERN CHECK] " + "🌱" * 165)
    assert "[RECALL INCOMPLETE]" in context and "[PATTERN CHECK]" in context
    assert len(context.encode("utf-16-le")) // 2 <= cap
    if cap == 1050:
        assert "did not fit here" in context and "id=" not in context
    else:
        assert 0 < context.count("id=") < 5


PREVIEW_NOTE = ("The full text of these memories could not be fetched, so each is shown as a preview "
                "of its opening and may be cut short. A memory that only a name or phrase lookup found "
                "may be missing.")


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("mode", ["rows", "alternate"])
def test_prompt_reports_previews_with_any_query_failures(prompt_hook, monkeypatch, selected, mode):
    store = Store(mode, selected)

    def unavailable(ids, **kwargs):
        raise core.RecallUnavailable("private fetch detail")

    monkeypatch.setattr(core, "full_contents", unavailable)
    context, person, path = exercise(prompt_hook, monkeypatch, store, "Which seedlings survived the heavy rain?")
    k, n = store.failed, len(store.queries)
    assert (0 < k < n) if mode == "alternate" else (k == 0)
    queries = (f"{k} of this message's {n} memory queries failed. The memories shown are what the other "
               "queries found; any that only the failed queries would have found are not here. " if k else "")
    block = f"[RECALL INCOMPLETE] {queries}{PREVIEW_NOTE}\nLog: {path}"
    assert context.split("\n\n")[1] == block
    assert context.count("[RECALL INCOMPLETE]") == 1 and context.startswith("[TIME]")
    assert context.split("\n\n")[2].startswith("[SPONTANEOUS RECALL]") and "planters held basil" in context
    reason = f"{k} of {n} queries failed. Full" if k else "full"
    assert person.splitlines()[1:] == [
        f"[sill] Store recall incomplete: {reason} text could not be fetched; previews are shown. See {path} for details."]
    log = path.read_text()
    assert "Full content fetch failed" in log and log.count("[RECALL INCOMPLETE]") == 1
    assert "private fetch detail" not in context + person + log
    assert ("First error:" in log) == bool(k)


@pytest.mark.parametrize("mode", ["rows", "alternate"])
def test_preview_notice_counts_toward_cap_but_disappears_with_last_memory(prompt_hook, monkeypatch, mode):
    def unavailable(ids, **kwargs):
        raise core.RecallUnavailable("no text")

    monkeypatch.setattr(core, "full_contents", unavailable)
    exposed = []
    monkeypatch.setattr(core, "record_exposure", lambda ids, **kw: exposed.extend(ids))
    context, person, _ = exercise(prompt_hook, monkeypatch, Store(mode), cap=750)
    assert len(context.encode("utf-16-le")) // 2 <= 750
    assert "[SPONTANEOUS RECALL]" not in context and not exposed
    assert "previews are shown" not in person and "full text" not in context + person
    if mode == "alternate":
        assert "did not fit here" in context and "queries failed." in person
    else:
        assert "[RECALL " not in context and "Store recall" not in person


@pytest.mark.parametrize("success", [False, True])
def test_prompt_reports_when_a_name_only_match_can_be_missing(prompt_hook, monkeypatch, success):
    named = dict(id=str(UUID(int=8 << 96)), content="The west tray needs shade.",
                 type="procedural", score=.9, matches=1, importance=.8)
    fetched, exposed = [], []

    def contents(ids, **kwargs):
        fetched.extend(ids)
        if not success:
            raise core.RecallUnavailable("no text")
        return {mid: "Move the trays before midday." for mid in ids}

    monkeypatch.setattr(core, "word_rows", lambda *a, **kw: [named])
    monkeypatch.setattr(core, "full_contents", contents)
    monkeypatch.setattr(core, "record_exposure", lambda ids, **kw: exposed.extend(ids))
    context, person, path = exercise(prompt_hook, monkeypatch, Store("rows"),
                                     "Did Leda Brindle mark the trays for transplanting?")
    assert named["id"] in fetched
    if success:
        assert exposed == fetched and "Move the trays before midday." in context
        assert "[RECALL " not in context + path.read_text() and "Store recall" not in person
    else:
        assert PREVIEW_NOTE in context and "previews are shown" in person
        assert named["content"] not in context and named["id"] not in exposed
        assert exposed == [json.loads(row)["id"] for row in ROWS.splitlines()]


def test_expired_retrieval_counts_each_lane_but_no_blank_query(monkeypatch):
    tally = core.QueryTally()
    monkeypatch.setattr(core.time, "monotonic", lambda: 0)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("started late"))
    assert core.fused_recall(" ", deadline=0, tally=tally) == []
    assert tally.asked == 0

    def late(fn, query):
        pytest.fail("a lane started at the deadline")

    with pytest.raises(core.RecallUnavailable):
        core.fused_recall(SHORT, deadline=0, tally=tally, fetch=late)
    assert tally.asked == tally.failed == len(core.fused_subqueries(SHORT)) * 2
    assert "deadline" in tally.first


def test_one_failure_without_a_clock(prompt_hook, monkeypatch):
    hook = prompt_hook.head()
    hook.build_time_header = lambda *a, **k: ("", "")
    hook.search_episodic_memory = lambda q: []
    monkeypatch.setattr(hook.recall_passages, "_queries", lambda text: [(True, "Mira Kestrel")])
    monkeypatch.setattr(subprocess, "run", Store("refused"))
    result = prompt_hook.run(hook, {"prompt": LONG, "session_id": "sprouts"})
    assert result["hookSpecificOutput"]["additionalContext"].startswith(
        "[RECALL UNAVAILABLE] This message's one memory query failed")


def test_the_tally_keeps_the_first_diagnostic(monkeypatch):
    monkeypatch.delenv("SILL_INSTANCE_ENV_FILE", raising=False)
    tally = core.QueryTally()
    for error in ("first", "later"):
        monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 1, "", error))
        with pytest.raises(core.RecallUnavailable):
            core.fused_recall(SHORT, tally=tally)
    assert tally.first == "first"


def test_deadline_after_ordinary_results_counts_unstarted_names_and_phrases(prompt_hook, monkeypatch):
    hook = prompt_hook.head()
    now = [100.]
    monkeypatch.setattr(hook.time, "monotonic", lambda: now[0])
    hook._SUBPROCESS_DEADLINE = 140.
    hook.input_data = {}
    real = core.fused_recall

    def fused(*args, **kwargs):
        def lane(fn, query):
            now[0] = 120.
            return []
        return real(*args, fetch=lane, **kwargs)

    monkeypatch.setattr(core, "fused_recall", fused)
    monkeypatch.setattr(core, "word_rows", lambda *a, **k: pytest.fail("lookup started late"))
    assert hook.query_memories_vector(SHORT) == []
    assert hook.queries.failed == 3  # full name, surname and quoted phrase
    assert hook.queries.asked == 2 * len(core.fused_subqueries(SHORT)) + 3


def test_selected_child_reports_store_words_without_dumping_input(monkeypatch, capsys):
    import asyncpg

    async def fail(payload):
        raise asyncpg.TooManyConnectionsError("no free slots")

    monkeypatch.setattr(core, "_selected_query", fail)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"sql":"synthetic statement"}'))
    with pytest.raises(SystemExit) as failed:
        core._selected_main()
    assert failed.value.code == 1
    assert capsys.readouterr().err.strip() == "no free slots"
