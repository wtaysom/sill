"""What the rehearsal's refusal and no-match cases must hold, beyond test_v03_hook_use.py."""
import json
import socket
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import test_v03_hook_use as base
from test_v03_hook_use import HEADER, MESSAGES, SCRIPTS, STORE, Canned, good, raw, refused_run, use

LOG = "/logs/prompt/spontaneous-recall.log"
BLOCK = "[RECALL UNAVAILABLE] All 4 of this message's memory queries failed."
KEY = "5b1e7c0a-6f0e-4c58-9d0b-3c2f8f4a9e11"


def with_system(record, line):
    printed = json.loads(record["stdout"])
    printed["systemMessage"] += "\n" + line
    return dict(record, stdout=json.dumps(printed))


# --- an ordinary run must show none of the failure words, one at a time ---------

@pytest.mark.parametrize("record, said", [
    (with_system(raw(), f"[sill] Store recall incomplete: 2 of 4 queries failed. See {LOG} for details."),
     "says: Store recall incomplete"),
    (raw(HEADER + "\n\n[RECALL UNAVAILABLE] All 4 of this message's memory queries failed."),
     "says: [RECALL UNAVAILABLE]"),
    (raw(HEADER + "\n\n[RECALL INCOMPLETE] 2 of this message's 4 memory queries failed."),
     "says: [RECALL INCOMPLETE]"),
    (raw(log="2026-12-26 10:00:00 | Recall queries failed\n"), "its log says: Recall queries failed"),
])
def test_an_ordinary_run_fails_on_each_failure_word_alone(record, said):
    run = use.read_output(record)
    assert not run["ok"] and run["failures"] == [said]


# --- the refusal ---------------------------------------------------------------

def refused(context_extra="", log_extra=""):
    record = raw(HEADER + "\n\n" + BLOCK + "\nLog: " + LOG + context_extra,
                 log=f"Recall store unavailable\nRecall queries failed\n{BLOCK} Log: {LOG} First error: refused\n" + log_extra)
    record = with_system(record, f"[sill] Store recall failed. See {LOG} for details.")
    return use.read_output(record, expected_refusal=Path(LOG))


def test_the_refusal_as_built_here_passes():
    run = refused()
    assert run["ok"], run["failures"]


@pytest.mark.parametrize("context_extra", [
    "\n\n[RECALL INCOMPLETE] 2 of this message's 4 memory queries failed.",
    "\n\n[SPONTANEOUS RECALL] Ordinary recall uses this message.\n  1. [sema] f0000001 A memory that no query can have found.",
])
def test_a_refusal_shows_no_partial_block_and_no_memories(context_extra):
    run = refused(context_extra)
    assert not run["ok"]
    assert "the failed search needs an unavailable block pointing to this run's log" in run["failures"]


@pytest.mark.parametrize("line", ["Full content fetch failed", "Passage recall error", "ran out of time"])
def test_a_refusal_excuses_only_its_own_two_log_lines(line):
    run = refused(log_extra=f"2026-12-26 10:00:01 | {line}\n")
    assert not run["ok"] and run["failures"] == [f"its log says: {line}"]


def test_the_refusal_is_made_only_from_a_command_that_names_its_instance(tmp_path):
    for command in ("/installed/python /hooks/spontaneous-recall.py",
                    "env SILL_LOG_DIR=/elsewhere /installed/python /hooks/spontaneous-recall.py"):
        with pytest.raises(RuntimeError, match="missing installed selector"):
            use.refusal_command(command, tmp_path / "refusal.env", 6137)
    assert not (tmp_path / "refusal.env").exists()


def hooks_on_disk(tmp_path):
    command = "env SILL_INSTANCE_ENV_FILE=/installed/instance.env /installed/python /hooks/spontaneous-recall.py"
    settings, transcripts = {}, {}
    for shape in use.SHAPES:
        settings[shape] = tmp_path / f"{shape}-settings.json"
        settings[shape].write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"command": command}]}]}}))
        transcripts[shape] = tmp_path / f"{shape}.jsonl"
        transcripts[shape].write_text("")
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    return use.Hooks("upgraded", evidence, {}, tmp_path, settings, transcripts,
                     "0d9f2b55-3f0c-4d0e-8a51-7f7f1f0c2a10"), command


def test_the_refused_run_is_pointed_at_a_held_port_and_graded_as_a_refusal(tmp_path, monkeypatch):
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: True)
    hooks, installed = hooks_on_disk(tmp_path)
    seen = []
    # Still exercise Hooks.run and the lifetime of the reservation when bind is forbidden.
    reserved = None
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
    except PermissionError:
        sockets = MagicMock()
        reserved = sockets.socket.return_value
        reserved.__enter__.return_value = reserved
        reserved.getsockname.return_value = ("127.0.0.1", 6137)
        monkeypatch.setattr(use, "socket", sockets)

    def run_hook(command, payload, env, project, transcript, log_dir, *, refused=False, identity=False):
        held = None
        if refused:
            target = Path(command.split()[1].split("=", 1)[1])
            host, port = (line.split("=", 1)[1] for line in target.read_text().splitlines())
            assert host == "127.0.0.1"
            if reserved is not None:
                reserved.bind.assert_called_once_with((host, 0))
                reserved.__exit__.assert_not_called()
                assert int(port) == 6137
            with socket.socket() as probe:       # the port is still held while the hook runs
                try:
                    probe.bind((host, int(port)))
                    held = False
                except PermissionError:
                    pass                         # a sandbox that forbids bind() cannot tell
                except OSError:
                    held = True
        seen.append((command, refused, held))
        return use.read_output(raw())

    monkeypatch.setattr(use, "run_hook", run_hook)
    hooks.run("store-refused", "claude", "once", "Which pigment did the painters choose?", {})
    hooks.run("empty-store", "claude", "once", "Which pigment did the painters choose?", {})
    (refusing, was_refused, held), (ordinary, ordinary_refused, _) = seen
    if reserved is not None:
        reserved.__exit__.assert_called_once()
    assert was_refused is True and held in (True, None)
    assert refusing != installed and refusing.split()[2:] == installed.split()[2:]
    assert str(tmp_path / "evidence") in refusing
    assert ordinary == installed and ordinary_refused is False


def test_the_refusal_holds_its_port_without_listening_on_it(tmp_path, monkeypatch):
    """A port that listens accepts the connection and never answers: the hook would
    wait out its time limits, which is a different case from a refusal."""
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: True)
    hooks, _ = hooks_on_disk(tmp_path)
    sockets = MagicMock()
    reserved = sockets.socket.return_value
    reserved.__enter__.return_value = reserved
    reserved.getsockname.return_value = ("127.0.0.1", 6137)
    monkeypatch.setattr(use, "socket", sockets)
    monkeypatch.setattr(use, "run_hook", lambda *args, **kwargs: use.read_output(raw()))
    hooks.run("store-refused", "claude", "once", "Which pigment did the painters choose?", {})
    reserved.bind.assert_called_once_with(("127.0.0.1", 0))
    reserved.listen.assert_not_called()


def test_the_refused_run_is_never_started_off_a_hosted_runner(tmp_path, monkeypatch):
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: False)
    hooks, _ = hooks_on_disk(tmp_path)
    started = []
    monkeypatch.setattr(use, "run_hook", lambda *a, **kw: started.append(a))
    with pytest.raises(RuntimeError, match="the refusal requires a disposable GitHub-hosted runner"):
        hooks.run("store-refused", "claude", "once", "Which pigment did the painters choose?", {})
    assert not started and not list((tmp_path / "evidence").glob("*.env"))


# --- the no-match control --------------------------------------------------------

def test_the_no_match_control_needs_the_log_to_say_a_search_ran_and_found_nothing():
    found_nothing = use.read_output(raw(log="2026-12-26 10:00:00 | Found 0 memories\n"))
    never_searched = use.read_output(raw(log="2026-12-26 10:00:00 | Skipping recall: only 1 topical keywords\n"))
    assert use.judge_single({"expect": "empty-store"}, found_nothing, {}.get)[0] == "PASS"
    assert use.judge_single({"expect": "empty-store"}, never_searched, {}.get) == (
        "FAIL", "no evidence that a search ran and found nothing")


def test_the_control_never_archives_off_a_hosted_runner(monkeypatch):
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: False)
    statements = []
    with pytest.raises(RuntimeError, match="the empty control requires a disposable GitHub-hosted runner"):
        with use.empty_store(statements.append, [KEY]):
            pytest.fail("the control ran")
    assert not statements


@pytest.mark.parametrize("ids, hidden, restored, why", [
    ([], [KEY], 1, "missing rehearsal fixture ids"),
    ([KEY], None, 1, "no live rehearsal memories to set aside"),
    ([KEY], [], 1, "no live rehearsal memories to set aside"),
    ([KEY], [KEY], 0, "could not restore every rehearsal memory"),
])
def test_the_control_stops_when_it_cannot_set_aside_or_restore(monkeypatch, ids, hidden, restored, why):
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: True)
    statements = []

    def psql(sql):
        statements.append(sql)
        return hidden if "json_agg" in sql else restored

    ran = []
    with pytest.raises(RuntimeError, match=why):
        with use.empty_store(psql, ids):
            ran.append(True)
    assert len(statements) == {"missing rehearsal fixture ids": 0, "no live rehearsal memories to set aside": 1,
                               "could not restore every rehearsal memory": 2}[why]
    assert bool(ran) == (why == "could not restore every rehearsal memory")


def answers(refusal="none", empty_log="Found 0 memories"):
    def answer(case, shape, run, settings):
        if case == "empty-store":
            return use.read_output(raw(log=empty_log))
        if case == "store-refused":
            return refused_run(refusal)
        if case in base.SINGLES:
            if base.SINGLES[case]["expect"] == "header-only":
                return use.read_output(raw())
            if base.SINGLES[case]["expect"] == "excerpt":
                return good(base.LONG_NOTE)
            return use.read_output(raw(base.context(*base.TREASURER, heading=base.LONG_HEADING)))
        if case == "name-in-passing" and settings.get("SILL_RECALL_NAME_LOOKUPS") != "0":
            return good(*base.ROTA[:4], base.BREAM)
        if case == "title-in-passing" and settings.get("SILL_RECALL_QUOTED_LOOKUPS") != "0":
            return good(*base.ROTA, base.COAL)
        return good(*base.ROTA)
    return answer


def test_the_control_runs_between_setting_aside_and_restoring(monkeypatch):
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: True)
    events = []

    class Ordered(Canned):
        def run(self, case, shape, run, message, settings):
            if case in ("store-refused", "empty-store"):
                events.append(f"{case}/{shape}")
            return super().run(case, shape, run, message, settings)

    def psql(sql):
        events.append("set aside" if "json_agg" in sql else "restore")
        return [KEY] if "json_agg" in sql else 1

    ok, _, report = use.use(Ordered(answers()), MESSAGES, STORE.get, psql=psql, fixture_ids=[KEY])
    assert ok and events == ["store-refused/claude", "store-refused/codex", "set aside",
                             "empty-store/claude", "empty-store/codex", "restore"]


@pytest.mark.parametrize("change", [dict(refusal="missing"), dict(empty_log="Skipping recall")])
def test_a_failed_refusal_or_control_fails_the_whole_use(monkeypatch, change):
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: True)
    psql = lambda sql: [KEY] if "json_agg" in sql else 1
    ok, lines, report = use.use(Canned(answers(**change)), MESSAGES, STORE.get, psql=psql, fixture_ids=[KEY])
    case = "store-refused" if "refusal" in change else "empty-store"
    verdicts = {item["verdict"] for item in report["singles"] if item["case"] == case}
    assert not ok and not report["passed"] and verdicts == {"FAIL"}


def test_the_rehearsal_hands_the_use_its_database_and_its_fixture():
    """A pin of text: rehearse() runs only on a hosted runner."""
    rehearsal = (SCRIPTS / "v03_upgrade_rehearsal.py").read_text()
    call = rehearsal[rehearsal.index("hook_use.use("):]
    call = call[:call.index("finally:")]
    assert "psql=psql" in call and "fixture_ids=[row[\"id\"] for row in by_prefix.values()]" in call


def test_control_with_no_live_rows_still_returns_json(monkeypatch):
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: True)

    def psql(sql):
        # psql prints SQL NULL as an empty line. The rehearsal decodes every result.
        return json.loads("[]" if "coalesce(json_agg(id), '[]'::json)" in sql.lower() else "")

    with pytest.raises(RuntimeError, match="no live rehearsal memories to set aside"):
        with use.empty_store(psql, [KEY]):
            pytest.fail("the control ran")
