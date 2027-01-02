"""The use half of the v0.3 rehearsal, offline: its invented text and its graders.

The CI job runs the installed prompt hook on a real store. From five runs
of one message, v03_hook_use.judge_twin checks that a lookup added a memory
or marked a phrase match. These tests check the controls, the failure cases
and the invented messages against the hook's own rules for names and phrases.
"""
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys

import pytest

import _harness
import _recall_passages as passages
import _recall_phrases as phrases
import _session_clock
from scripts import recall_core as core

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github/scripts"
HEADER = "[TIME] Sat 2026-12-26 10:00 UTC · typed user message #2 this session · 9h 0m since the previous typed message."
TERMINAL = "[TIME] Sat 2026-12-26 10:00 UTC · msg #2 this session · 9h 0m since your last message."


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


use = load("v03_hook_use")
MESSAGES = use.load_messages()
MEMORIES = [json.loads(line) for line in (SCRIPTS / "v03_rehearsal_memories.jsonl").read_text().splitlines()]
TWINS = {case["case"]: case for case in MESSAGES["twins"]}
SINGLES = {case["case"]: case for case in MESSAGES["singles"]}
SUBJECT = ("flower", "rota", "arranger", "allowance")


def holders(label):
    return {row["k"] for row in MEMORIES if use.holds(label, row["content"])}


# --- the invented text, against the design ---------------------------------------------------

def test_the_messages_cover_the_ordinary_cases_the_job_names():
    assert list(TWINS) == ["name-in-passing", "name-in-passing-limit-2", "name-in-a-short-question",
                           "two-people-one-surname", "title-in-passing", "title-in-passing-limit-2",
                           "quoted-title", "paste-then-request"]
    assert list(SINGLES) == ["long-message", "two-keywords-name", "two-keywords-phrase", "long-note"]
    assert {case["kind"] for case in TWINS.values()} == {"name", "phrase"}


@pytest.mark.parametrize("case", MESSAGES["twins"], ids=lambda case: case["case"])
def test_the_hook_finds_in_each_message_exactly_the_names_and_phrases_its_case_expects(case):
    """Asked of the code under test, not of a copy of its rule."""
    message = case["message"]
    typed = _harness.typed_text(_harness.own_words(message))
    assert typed is not None and len(message) <= 2000
    assert len(core.extract_keywords(message)) >= 3, "a message with fewer keywords is not recalled for at all"
    tries = core.extract_rare_names(message, core.SHORT_NAME_CALLS, ())
    found = phrases.extract_quoted_phrases(typed, phrases.QUOTED_CALLS)
    if case["kind"] == "name":
        full = [term for term, name in tries if term == name]
        assert full == case["labels"] and found == []
        assert [term for term, name in tries if term != name] == case.get("fallback", [])
    else:
        assert [phrase for phrase, _ in found] == case["labels"] and tries == []
    for label in case.get("forbidden", ()):
        assert label not in [term for term, _ in tries] + [phrase for phrase, _ in found]


def test_each_name_and_title_is_held_by_the_few_memories_the_lookup_rules_need():
    assert holders("Ignatius Bream") == {"b01", "b02"}
    assert holders("Orla Pettifer") == {"p01", "p02"} and holders("Dunstan Pettifer") == {"p03", "p04"}
    assert holders("winter coal reckoning") == {"c01", "c02"}       # the note, and the words apart
    assert holders("bell frame faculty") == {"t01"}
    assert holders("quinquennial inspection") == {"q01", "q02"}     # only the pasted letter quotes it
    for case in MESSAGES["twins"]:
        for label in case["labels"]:
            limit = core.NAME_KEY if case["kind"] == "name" else 2  # a phrase one or two hold brings both
            assert 1 <= len(holders(label)) <= limit, label
    # A title is also found as written, whatever its case.
    assert sum("winter coal reckoning" in row["content"].lower() for row in MEMORIES) == 1


def test_the_subject_the_messages_are_about_fills_a_recall_lane_and_the_holders_are_not_part_of_it():
    """Sixteen memories on one subject, more than the fifteen rows a lane returns, so that recall
    without the lookups has no room for a memory that only shares a name or a title."""
    about = {row["k"] for row in MEMORIES if "flower" in row["content"].lower()}
    assert len(about) == 16 > core.FUSED_POOL
    for case in MESSAGES["twins"]:
        if case["case"] == "quoted-title":      # the one message that is about its note
            continue
        assert "flower" in case["message"].lower(), case["case"]
        for label in case["labels"]:
            for row in MEMORIES:
                if row["k"] in holders(label):
                    assert not any(word in row["content"].lower() for word in SUBJECT), (label, row["k"])


def test_the_pasted_letter_quotes_a_phrase_that_would_show_if_it_were_taken():
    case = TWINS["paste-then-request"]
    paste, request = case["message"].split("</pasted_content>")
    assert '"quinquennial inspection"' in paste and '"bell frame faculty"' in request
    assert case["forbidden"] == ["quinquennial inspection"]
    assert 1 <= len(holders("quinquennial inspection")) <= phrases.QUOTED_KEY


def test_two_people_with_one_surname_leave_the_surname_alone():
    case = TWINS["two-people-one-surname"]
    assert case["forbidden"] == ["Pettifer"]
    assert [term for term, _ in core.extract_rare_names(case["message"])] == ["Orla Pettifer", "Dunstan Pettifer"]


def test_the_limit_two_cases_are_the_same_messages_with_one_setting_changed():
    for name in ("name-in-passing", "title-in-passing"):
        other = TWINS[name + "-limit-2"]
        assert other["message"] == TWINS[name]["message"] and TWINS[name]["settings"] == {}
        assert other["settings"] == {"SILL_RECALL_MAX_MEMORIES": "2"}


def test_the_single_messages_are_what_their_cases_say():
    long = SINGLES["long-message"]["message"]
    assert len(long) > 2000 and _harness.typed_text(long) is not None
    assert [text for names, text in passages._queries(long) if names] == [use.LONG_NAMES]
    assert len(NOTE) > 406  # The complete note cannot pass the excerpt size check.
    for name in ("two-keywords-name", "two-keywords-phrase"):
        message = SINGLES[name]["message"]
        assert len(message) >= 20 and len(core.extract_keywords(message)) == 2
        assert SINGLES[name]["expect"] == "header-only"


def test_nothing_in_the_invented_text_is_a_path_or_an_address():
    text = (SCRIPTS / "v03_rehearsal_memories.jsonl").read_text() + (SCRIPTS / "v03_rehearsal_messages.json").read_text()
    for forbidden in ("/Users/", "/home/", "@", "http"):
        assert forbidden not in text


# --- what the hook is handed -------------------------------------------------------------------

def test_the_two_payloads_are_told_apart_as_the_hooks_tell_them(tmp_path):
    session = MESSAGES["history"]["session"]
    claude = use.payload_for("claude", session, tmp_path / "t.jsonl", tmp_path, "A question about the rota.")
    codex = use.payload_for("codex", session, tmp_path / "t.jsonl", tmp_path, "A question about the rota.")
    assert _harness.detect(claude) == "unknown" and _harness.detect(codex) == "codex"
    for payload in (claude, codex):
        assert payload["hook_event_name"] == "UserPromptSubmit" and payload["prompt"] == "A question about the rota."
        assert payload["cwd"] == str(tmp_path) and payload["transcript_path"] == str(tmp_path / "t.jsonl")
    assert set(codex) - set(claude) == {"turn_id", "model"}
    assert set(claude) - set(codex) == {"prompt_id"}
    assert claude["prompt_id"] and claude["prompt_id"] != session
    assert claude["prompt_id"] == use.payload_for("claude", session, tmp_path / "t.jsonl", tmp_path,
                                                  claude["prompt"])["prompt_id"]
    assert claude["prompt_id"] != use.payload_for("claude", session, tmp_path / "t.jsonl", tmp_path,
                                                  "A different question.")["prompt_id"]
    with pytest.raises(RuntimeError):
        use.payload_for("bridge", session, tmp_path, tmp_path, "x")


def test_the_environment_is_the_installs_own_plus_what_each_harness_sets(tmp_path):
    base = {"HOME": "/home/rehearsal", "PATH": "/tools", "LANG": "C.UTF-8"}
    claude = use.environment_for("claude", base, "s-1", tmp_path, tmp_path / "log", {"SILL_RECALL_NAME_LOOKUPS": "0"})
    codex = use.environment_for("codex", base, "s-1", tmp_path, tmp_path / "log", {})
    assert claude["CLAUDE_CODE_SESSION_ID"] == "s-1" and claude["CLAUDE_PROJECT_DIR"] == str(tmp_path)
    assert claude["CLAUDE_CODE_ENTRYPOINT"] == "cli" and claude["SILL_RECALL_NAME_LOOKUPS"] == "0"
    assert set(codex) == set(base) | {"SILL_LOG_DIR"} and base == {"HOME": "/home/rehearsal", "PATH": "/tools", "LANG": "C.UTF-8"}
    # Nothing of the calling process leaks in: no setting of the developer's own shell.
    assert not set(claude) & (set(os.environ) - set(base) - {"CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
                                                             "CLAUDE_PROJECT_DIR", "CLAUDE_CODE_SESSION_ID",
                                                             "SILL_LOG_DIR", "SILL_RECALL_NAME_LOOKUPS"})


def test_the_frozen_history_is_one_exchange_each_harness_can_read_and_nobody_can_write(tmp_path):
    history = MESSAGES["history"]
    paths = use.freeze_history(tmp_path / "history", history)
    again = use.freeze_history(tmp_path / "again", history)
    for shape in use.SHAPES:
        assert stat.S_IMODE(paths[shape].stat().st_mode) == 0o444
        assert paths[shape].read_bytes() == again[shape].read_bytes(), "the same bytes every time"
        (when, text), = _session_clock.typed_messages(str(paths[shape]))
        assert text == history["question"] and when.isoformat() == "2026-12-26T01:00:00+00:00"
    # Recall asks with the previous turn as well; Claude Code's transcript is the one it reads it from.
    assert history["reply"] in core.previous_turn(str(paths["claude"]))
    assert core.previous_turn(str(paths["codex"])) == ""
    assert "Only the Claude Code payload exercises previous-turn recall" in use.table([])


def test_the_prompt_command_is_the_one_the_installer_wrote():
    text = (ROOT / "plugin/codex.hooks.json.template").read_text()
    assert use.prompt_command(text) == "{{SILL_PYTHON}} {{SILL_PLUGIN_DIR}}/hooks/spontaneous-recall.py"
    with pytest.raises(RuntimeError, match="found 0"):
        use.prompt_command('{"hooks": {"UserPromptSubmit": [{"hooks": [{"command": "my-own-hook"}]}]}}')
    twice = {"hooks": {"UserPromptSubmit": [{"hooks": [{"command": "a/spontaneous-recall.py"},
                                                       {"command": "b/spontaneous-recall.py"}]}]}}
    with pytest.raises(RuntimeError, match="found 2"):
        use.prompt_command(json.dumps(twice))


# --- reading what the hook printed -------------------------------------------------------------

ORDINARY_HEADING = "[SPONTANEOUS RECALL] Ordinary recall uses this message and the previous exchange."
LOOKUP_HEADING = ("[SPONTANEOUS RECALL] on= marks a name or phrase lookup. For unmarked rows, "
                  "ordinary recall uses this message and the previous exchange.")
LONG_HEADING = ("[SPONTANEOUS RECALL] Up to 5 rows total for this long message. "
                "on= quotes the part, name or phrase for each row. Parts without rows may still have memories.")


def line(n, memory_id, text, label=None, extra=""):
    on = f' on="{label}"' if label else ""
    return f"  {n}. [semantic, imp=0.6, id={memory_id} stored=2026-12-26 speaker=Hester{extra}{on}] {text}"


def context(*memories, heading=None):
    if not memories:
        return HEADER
    if heading is None:
        heading = LOOKUP_HEADING if any(len(m) > 2 and m[2] for m in memories) else ORDINARY_HEADING
    body = [line(n, *memory) for n, memory in enumerate(memories, 1)]
    return "\n".join([HEADER, "", heading, *body, "[Consider how these connect to the current conversation.]"])


def raw(text=HEADER, **changes):
    """A run as run_hook records it before it is read."""
    summary = [TERMINAL]
    for memory in use.memories_in(text):
        if len(summary) == 1:
            summary.append("[sill] Recalled:")
        sentence = re.split(r"[.!?]", memory["content"], 1)[0].strip()
        if len(sentence) > 100:
            sentence = sentence[:97] + "..."
        summary.append("  sema (today) " + sentence)
    stdout = json.dumps({"systemMessage": "\n".join(summary),
                         "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}})
    return dict(dict(command="hook", shape="claude", payload={"prompt": "p"}, seconds=2.5, exit_code=0, timed_out=False,
                     stdout=stdout, stderr="", log="2026-12-26 10:00:00 | Found 3 memories\n",
                     transcript_sha256="same", transcript_sha256_after="same"), **changes)


def good(*memories, **changes):
    return use.read_output(raw(context(*memories), **changes))


def test_memory_lines_are_read_with_their_labels():
    text = context(("aaaaaaaa", "Edith Marrable keeps the flower rota."),
                   ("bbbbbbbb", "Ignatius Bream is the organist.", "Ignatius Bream"),
                   ("cccccccc", 'Note titled "Winter coal reckoning": 38 bags.', "winter coal reckoning",
                    " production={'made': [{'who': 'Hester'}]}"))
    assert use.memories_in(text) == [
        {"id": "aaaaaaaa", "type": "semantic", "imp": "0.6", "stored": "2026-12-26", "on": [],
         "content": "Edith Marrable keeps the flower rota."},
        {"id": "bbbbbbbb", "type": "semantic", "imp": "0.6", "stored": "2026-12-26", "on": ["Ignatius Bream"],
         "content": "Ignatius Bream is the organist."},
        {"id": "cccccccc", "type": "semantic", "imp": "0.6", "stored": "2026-12-26", "on": ["winter coal reckoning"],
         "content": 'Note titled "Winter coal reckoning": 38 bags.'}]
    assert use.memories_in(HEADER) == [] and use.memories_in(None) == []


def test_a_good_run_is_read_whole():
    run = good(("aaaaaaaa", "Edith Marrable keeps the flower rota."))
    assert run["ok"] and run["failures"] == []
    assert run["additional_context"].startswith(HEADER) and run["system_message"].startswith(TERMINAL + "\n[sill] Recalled:")
    assert [memory["id"] for memory in run["memories"]] == ["aaaaaaaa"] and run["context_chars"] > 100


def test_the_before_picture_still_reads_v030_rows_but_the_upgrade_must_drop_the_score():
    old = TERMINAL + "\n\n[SPONTANEOUS RECALL] Relevant memories:\n" + (
        "  1. [semantic, score=0.4021, imp=0.6, id=aaaaaaaa speaker=Hester] The rota.")
    run = use.read_output(raw(old))
    assert run["ok"] and run["memories"][0]["score"] == "0.4021"
    assert "score" in use.evidence_error(run, lambda _: "The rota.")
    assert len(use.before_picture(Canned(lambda *_: run), MESSAGES)) == 2
    missing = use.read_output(raw(old.replace(", score=0.4021", "")))
    with pytest.raises(RuntimeError, match="without a score"):
        use.before_picture(Canned(lambda *_: missing), MESSAGES)


@pytest.mark.parametrize("changes, said", [
    (dict(stdout=""), "printed nothing"),
    (dict(stdout="  \n"), "printed nothing"),
    (dict(stdout="Traceback (most recent call last):"), "not one JSON object"),
    (dict(stdout='{"systemMessage": "x"}'), "not one JSON object"),
    (dict(stdout="[1, 2]"), "not one JSON object"),
    (dict(stdout=raw()["stdout"] * 2), "not one JSON object"),
    (dict(exit_code=1), "exit code 1"),
    (dict(exit_code=-9, timed_out=True), "did not finish"),
    (dict(seconds=45.0), "the host stops the hook at 45"),
    (dict(stderr="Traceback (most recent call last):\n  ..."), "traceback"),
    (dict(transcript_sha256_after="other"), "the transcript changed"),
    (dict(log="2026-12-26 10:00:00 | Recall store unavailable\n"), "Recall store unavailable"),
    (dict(log="2026-12-26 10:00:00 | Name lookups error: TypeError\n"), "Name lookups error"),
    (dict(log="2026-12-26 10:00:00 | Quoted-phrase lookup error: KeyError\n"), "lookup error"),
    (dict(log="2026-12-26 10:00:00 | Name lookup could not complete\n"), "lookup could not complete"),
    (dict(log="2026-12-26 10:00:00 | Quoted-phrase lookup could not complete\n"), "lookup could not complete"),
    (dict(log="2026-12-26 10:00:00 | Passage recall ran out of time\n"), "ran out of time"),
    (dict(log="2026-12-26 10:00:00 | Quoted-phrase module not loaded: ImportError\n"), "module not loaded"),
    (dict(log="2026-12-26 10:00:00 | Full content fetch failed (RecallUnavailable). Using ordinary recall previews.\n"),
     "Full content fetch failed"),
])
def test_a_run_that_went_wrong_is_never_a_good_run(changes, said):
    run = use.read_output(raw(context(("aaaaaaaa", "Edith Marrable keeps the flower rota.")), **changes))
    assert not run["ok"] and any(said in failure for failure in run["failures"]), run["failures"]


@pytest.mark.parametrize("text, said", [
    (HEADER + " · [sill] Selected store unavailable; timing unchecked.", "Selected store unavailable"),
    ("Relevant memories:\n" + line(1, "aaaaaaaa", "No time line."), "does not open with the [TIME] line"),
    (HEADER + "\n\n[SPONTANEOUS RECALL] Relevant memories:\n[Consider how these connect to the current conversation.]",
     "no memory under it"),
    (HEADER + "\n\n[SPONTANEOUS RECALL] Relevant memories:\n  1. [semantic, imp=0.6] No id.", "without an id"),
    (HEADER + "\n\n[SPONTANEOUS RECALL] Relevant memories:\n  1. [semantic, id=aaaaaaaa] No value.", "importance"),
    (HEADER + "\n" + "x" * 9500, "over 9500"),
])
def test_output_that_is_malformed_or_reports_an_outage_is_never_a_good_run(text, said):
    run = use.read_output(raw(text))
    assert not run["ok"] and any(said in failure for failure in run["failures"]), run["failures"]


def test_a_store_failure_named_only_in_the_visible_message_fails_too():
    out = json.loads(raw()["stdout"])
    out["systemMessage"] = TERMINAL + "\n[sill] Store recall failed. See /tmp/spontaneous-recall.log for details."
    run = use.read_output(raw(stdout=json.dumps(out)))
    assert not run["ok"] and any("Store recall failed" in failure for failure in run["failures"])


def test_the_wrong_event_name_is_not_a_good_run():
    out = json.loads(raw()["stdout"])
    out["hookSpecificOutput"]["hookEventName"] = "PostToolUse"
    assert not use.read_output(raw(stdout=json.dumps(out)))["ok"]


# --- the reader against the hook's own code, with no store behind it ----------------------------

FULL = {"aaaaaaaa": "aaaaaaaa-0000-4000-8000-000000000001", "bbbbbbbb": "bbbbbbbb-0000-4000-8000-000000000002",
        "cccccccc": "cccccccc-0000-4000-8000-000000000003"}


def stored(prefix, text, **more):
    return dict(id=FULL[prefix], type="semantic", score=0.4021, importance=0.6, content=text, speaker="Hester",
                created_at="2026-12-26 10:00:00.16+00", **more)


def test_the_reader_agrees_with_the_hooks_own_printer(prompt_hook):
    module = prompt_hook.head()
    rows = [stored("aaaaaaaa", "Edith Marrable keeps the flower rota."),
            stored("bbbbbbbb", "Ignatius Bream is the organist.", name="Ignatius Bream",
                   production={"made": [{"kind": "person", "who": "Hester"}]}, phrases=["the organist"])]
    printed = HEADER + "\n\n" + module.format_results(rows, [], log_ids=False)
    assert [(m["id"], m["on"], m["content"]) for m in use.memories_in(printed)] == [
        ("aaaaaaaa", [], "Edith Marrable keeps the flower rota."),
        ("bbbbbbbb", ["Ignatius Bream", "the organist"], "Ignatius Bream is the organist.")]
    assert all(m["imp"] == "0.6" for m in use.memories_in(printed))
    assert LOOKUP_HEADING.replace(" and the previous exchange", "") in printed


def test_the_treasurers_rows_point_past_the_bells_in_the_same_passage(prompt_hook):
    case = SINGLES["long-message"]
    part, = [p for p in passages.passage_queries(case["message"]) if p.startswith("What notice does he need")]
    texts = [m["content"] for m in MEMORIES if m["k"] in ("w01", "w02")]
    rows = [stored(key, text, passage_text=part) for key, text in zip(FULL, texts)]
    printed = HEADER + "\n\n" + prompt_hook.head().format_results(rows, [], log_ids=False)
    run = use.read_output(raw(printed))
    assert LONG_HEADING in printed
    assert [m["content"] for m in run["memories"]] == texts
    assert [m["on"] for m in run["memories"]] == [[TREASURER_HINT]] * 2
    assert use.judge_single(case, run, dict(zip(FULL, texts)).get)[0] == "PASS"


@pytest.mark.parametrize("shape", use.SHAPES)
def test_the_hook_reads_each_payload_and_its_frozen_transcript(prompt_hook, monkeypatch, tmp_path, shape):
    """The hook's own entry code, handed what the job hands it. Recall is stood in for; the payload,
    the transcript, the gates and the printing are the hook's."""
    history = MESSAGES["history"]
    transcript = use.freeze_history(tmp_path / "history", history)[shape]
    env = use.environment_for(shape, {}, history["session"], tmp_path, prompt_hook.log_dir, {})
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    asked = []

    def recall(prompt, previous, **kwargs):
        asked.append((prompt, previous))
        rows = [stored("aaaaaaaa", "Edith Marrable keeps the flower rota."),
                stored("bbbbbbbb", "Ignatius Bream is the organist.", name="Ignatius Bream")]
        for row in rows:
            row["created_at"] = datetime.now(timezone.utc).isoformat()
        return rows

    def run(message):
        module = prompt_hook.head()
        monkeypatch.setattr(core, "fused_recall", recall)
        module.track_session_time = lambda *args, **kwargs: None
        module.record_shown = lambda sid, rows, source, emit=None: emit(rows)
        out = prompt_hook.run(module, use.payload_for(shape, history["session"], transcript, tmp_path, message))
        return use.read_output(raw(stdout=json.dumps(out), shape=shape))

    named = run(TWINS["name-in-passing"]["message"])
    assert named["ok"], named["failures"]
    assert "typed user message #2 this session" in named["additional_context"], "the frozen exchange was not read as this session's"
    assert "msg #2 this session" in named["system_message"]
    assert use.evidence_error(named, {"aaaaaaaa": "Edith Marrable keeps the flower rota.",
                                      "bbbbbbbb": "Ignatius Bream is the organist."}.get) is None
    assert [(m["id"], m["on"]) for m in named["memories"]] == [("aaaaaaaa", []), ("bbbbbbbb", ["Ignatius Bream"])]
    assert asked == [(TWINS["name-in-passing"]["message"], core.previous_turn(str(transcript)))]
    assert ("and the previous exchange" in named["additional_context"]) == (shape == "claude")
    for case in (SINGLES["two-keywords-name"], SINGLES["two-keywords-phrase"]):
        assert use.judge_single(case, run(case["message"]), STORE.get) == ("PASS", "the [TIME] line alone")
    assert len(asked) == 1, "a two-keyword question reached recall"


# --- the judge -------------------------------------------------------------------------------

ROTA = [("f0000001", "Edith Marrable keeps the flower rota."), ("f0000002", "The flower rota allowance is 15 pounds."),
        ("f0000003", "The flower rota has no arrangers in Lent."), ("f0000004", "Lilies are not used on the flower rota."),
        ("f0000005", "The flower rota is suspended at harvest.")]
TREASURER_HINT = "Wilfreda Sorrel is away soon and I do not want invoices sitt…"
TREASURER = [(mid, next(m["content"] for m in MEMORIES if m["k"] == key), TREASURER_HINT)
             for mid, key in (("aa000001", "w01"), ("aa000002", "w02"))]
STORE = dict(ROTA, **{"b0000001": "Ignatius Bream is the organist at St Averil's.",
                      "b0000002": "Ignatius Bream practises on Wednesday evenings.",
                      "c0000001": 'Note titled "Winter coal reckoning": 38 bags.',
                      "c0000002": "Reckoning for the hall heating: no coal is burned there now; through the winter.",
                      "e0000001": "Orla Pettifer is one of the two churchwardens.",
                      "d0000001": "The last quinquennial inspection was signed in June 2023.",
                      "a0000001": 'Note titled "Bell frame faculty": the petition went to the registry.'})
NAME, PHRASE = TWINS["name-in-passing"], TWINS["title-in-passing"]
STORE.update((mid, text) for mid, text, _ in TREASURER)
BREAM = ("b0000001", STORE["b0000001"], "Ignatius Bream")
COAL = ("c0000001", STORE["c0000001"], "winter coal reckoning")
NOTE_CASE = SINGLES["long-note"]
NOTE = next(m["content"] for m in MEMORIES if m["k"] == "s01")
STORE["50000001"] = NOTE
LONG_NOTE = ("50000001", core.focus_snippet(NOTE, core.extract_keywords(NOTE_CASE["message"])), NOTE_CASE["title"])


def runs_for(case, on1, off, on2):
    return {"on-1": on1, "off": off, "on-2": on2,
            "name-only": on1 if case["kind"] == "name" else off,
            "phrase-only": on1 if case["kind"] == "phrase" else off}


def judge(case, on1, off, on2):
    return use.judge_twin(case, runs_for(case, on1, off, on2), STORE.get)


@pytest.mark.parametrize("which", use.LOOKUP_RUNS)
@pytest.mark.parametrize("replacement", ["", " stored=2026-02-29", " stored=yesterday"])
def test_each_upgraded_row_needs_a_calendar_date_even_in_controls(which, replacement):
    on = good(*ROTA[:4], BREAM)
    runs = runs_for(NAME, on, good(*ROTA), on)
    changed = runs[which]["additional_context"].replace(" stored=2026-12-26", replacement, 1)
    runs[which] = use.read_output(raw(changed))
    result, why = use.judge_twin(NAME, runs, STORE.get)
    assert result == "FAIL" and which in why and "stored=" in why


@pytest.mark.parametrize("day, passes", [(24, False), (25, True), (26, True), (27, True), (28, False)])
def test_the_storage_date_is_within_a_day_of_the_run_not_the_grading_day(day, passes):
    on = good(*ROTA, BREAM)
    text = context(*ROTA).replace("stored=2026-12-26", f"stored=2026-12-{day}", 1)
    result, why = judge(NAME, on, use.read_output(raw(text)), on)
    assert result == (use.BROUGHT_IN if passes else "FAIL")
    if not passes:
        assert "stored=" in why


@pytest.mark.parametrize("change", ["no rows", "missing", "extra", "score", "wrong type", "wrong text", "no age"])
def test_each_shown_memory_needs_its_own_scoreless_terminal_row(change):
    on, off = good(*ROTA, BREAM), good(*ROTA)
    lines = off["system_message"].splitlines()
    assert lines[2] == "  sema (today) Edith Marrable keeps the flower rota"
    if change == "no rows":
        lines = lines[:1]
    elif change == "missing":
        lines.pop()
    elif change == "extra":
        lines.append(lines[-1])
    else:
        old, new = {"score": ("(today)", "(0.0147, today)"), "wrong type": ("sema", "epis"),
                    "wrong text": ("Edith", "Orla"), "no age": (" (today)", "")}[change]
        lines[2] = lines[2].replace(old, new)
    result, why = judge(NAME, on, dict(off, system_message="\n".join(lines)), on)
    assert result == "FAIL" and "summary" in why


@pytest.mark.parametrize("display, line, said", [
    ("additionalContext", HEADER + " score=unknown", "score"),
    ("systemMessage", TERMINAL + " score=unknown", "score"),
    ("additionalContext", TERMINAL, "typed user message"),
    ("systemMessage", HEADER, "msg #2"),
    ("additionalContext", HEADER.replace("the previous typed", "your last"), "typed user message"),
    ("systemMessage", TERMINAL.replace("your last", "the previous typed"), "msg #2"),
    ("systemMessage", TERMINAL.replace("10:00", "10:01"), "same clock"),
    ("systemMessage", TERMINAL.replace("9h", "8h"), "gap"),
    ("systemMessage", TERMINAL.replace("#2", "#3"), "msg #2"),
])
def test_even_a_time_only_run_checks_both_displays(display, line, said):
    out = json.loads(raw()["stdout"])
    target = out if display == "systemMessage" else out["hookSpecificOutput"]
    target[display] = line
    run = use.read_output(raw(stdout=json.dumps(out)))
    result, why = use.judge_single(SINGLES["two-keywords-name"], run, STORE.get)
    assert result == "FAIL" and said in why


@pytest.mark.parametrize("which", use.LOOKUP_RUNS)
@pytest.mark.parametrize("shape", use.SHAPES)
def test_the_heading_explains_the_inputs_with_or_without_labels(which, shape):
    def sample(*rows):
        text = context(*rows)
        if shape == "codex":
            text = text.replace(" and the previous exchange", "")
        return use.read_output(raw(text, shape=shape))

    on = sample(*ROTA, COAL)
    runs = runs_for(PHRASE, on, sample(*ROTA), on)
    assert use.judge_twin(PHRASE, runs, STORE.get)[0] == use.BROUGHT_IN
    runs[which] = dict(runs[which], shape="claude" if shape == "codex" else "codex")
    result, why = use.judge_twin(PHRASE, runs, STORE.get)
    assert result == "FAIL" and which in why and "heading" in why


def test_a_label_needs_the_lookup_heading():
    on = use.read_output(raw(context(*ROTA, COAL, heading=ORDINARY_HEADING)))
    result, why = judge(PHRASE, on, good(*ROTA), on)
    assert result == "FAIL" and "heading" in why


def test_a_valid_last_label_cannot_hide_a_spurious_first_one():
    on = good((*COAL, ' on="Ignatius Bream"'))
    assert on["memories"][0]["on"] == ["Ignatius Bream", "winter coal reckoning"]
    table = use.table([dict(on, case="quoted-title", shape="codex", run="on-1")])
    assert 'c0000001 "Ignatius Bream"' in table and 'c0000001 "winter coal reckoning"' in table
    result, why = judge(PHRASE, on, good(*ROTA), on)
    assert result == "FAIL" and "Ignatius Bream" in why


def test_a_name_passes_when_its_memory_is_labelled_both_times_and_absent_without_the_lookups():
    on, off = good(*ROTA[:4], BREAM), good(*ROTA)
    result, why = judge(NAME, on, off, good(*ROTA[:4], BREAM))
    assert result == "PASS (brought in)" and "b0000001" in why and 'on="Ignatius Bream"' in why


def test_a_phrase_passes_when_its_memory_is_added_both_times_and_absent_without_the_lookups():
    on = good(*ROTA, COAL)
    assert judge(PHRASE, on, good(*ROTA), good(*ROTA, COAL))[0] == "PASS (brought in)"


@pytest.mark.parametrize("which", ["on-1", "name-only", "on-2", "off", "phrase-only"])
def test_the_right_id_cannot_vouch_for_the_wrong_text(which):
    on = good(*ROTA, BREAM)
    runs = runs_for(NAME, on, good(*ROTA), on)
    wrong = (BREAM[0], STORE["b0000002"], BREAM[2]) if which in ("on-1", "on-2", "name-only") else (
        ROTA[0][0], ROTA[1][1])
    runs[which] = good(wrong)
    result, why = use.judge_twin(NAME, runs, STORE.get)
    assert result == "FAIL" and which in why and "text" in why


@pytest.mark.parametrize("which", ["off", "phrase-only"])
def test_either_control_with_only_the_time_line_fails(which):
    on = good(*ROTA, BREAM)
    runs = runs_for(NAME, on, good(*ROTA), on)
    runs[which] = good()
    result, why = use.judge_twin(NAME, runs, STORE.get)
    assert result == "FAIL" and "ordinary recall" in why and which in why


def test_control_text_is_checked_as_the_hook_displays_it_including_long_seed_excerpts():
    short = "Flowers\n  on the    rota."
    long = "Check the register. " * 20 + "Count the flower vases before Sunday. " * 4
    store = dict(STORE, aaaaaaaa=short, bbbbbbbb=long)
    snippet = core.focus_snippet(long, core.extract_keywords(NAME["message"]))
    on = good(*ROTA, BREAM)
    for shown, expected in ((snippet, "PASS (brought in)"), (snippet[:-1] + "!", "FAIL"), (snippet[:120], "FAIL")):
        off = good(("aaaaaaaa", "Flowers on the rota."), ("bbbbbbbb", shown))
        assert use.judge_twin(NAME, runs_for(NAME, on, off, on), store.get)[0] == expected


def test_the_hooks_ordinary_snippets_match_the_fixtures_and_seed_pack():
    seeds = [json.loads(line) for line in (ROOT / "seed/methodology.jsonl").read_text().splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    for case in MESSAGES["twins"]:
        terms = core.extract_keywords(case["message"])
        for row in MEMORIES + seeds:
            text = row["content"]
            assert use.matches_snippet(core.focus_snippet(text, terms), text)


@pytest.mark.parametrize("case, memory, enabled, disabled", [
    (NAME, BREAM, "name-only", "phrase-only"), (PHRASE, COAL, "phrase-only", "name-only"),
])
def test_each_lookup_must_work_alone_and_stop_when_only_it_is_disabled(case, memory, enabled, disabled):
    on, off = good(*ROTA, memory), good(*ROTA)
    runs = runs_for(case, on, off, on)
    assert use.judge_twin(case, {key: run for key, run in runs.items() if key != enabled}, STORE.get)[0] == "FAIL"
    assert use.judge_twin(case, {**runs, enabled: off}, STORE.get)[0] == "INCONCLUSIVE"
    assert use.judge_twin(case, {**runs, disabled: on}, STORE.get)[0] == "FAIL"
    ordinary = good(*ROTA, memory[:2])
    assert use.judge_twin(case, {**runs, disabled: ordinary}, STORE.get)[0] == "INCONCLUSIVE"


def test_a_name_recall_shows_anyway_is_inconclusive_and_never_a_pass():
    """Recall found the memory too; the lookup only put its label on it."""
    on = good(*ROTA[:4], BREAM)
    off = good(*ROTA[:4], ("b0000001", STORE["b0000001"]))
    result, why = judge(NAME, on, off, on)
    assert result == "INCONCLUSIVE" and "added nothing" in why


def test_a_title_already_shown_passes_on_the_label_alone():
    plain, marked = good(*ROTA[:4], COAL[:2]), good(*ROTA[:4], COAL)
    result, why = judge(TWINS["quoted-title"], marked, plain, marked)
    assert result == "PASS (labelled)" and 'c0000001 on="winter coal reckoning"' in why
    assert "unlabelled in both controls" in why


@pytest.mark.parametrize("broken", use.SHAPES)
def test_labels_without_additions_do_not_prove_the_phrase_lookup_on_either_harness(broken):
    def answers(case, shape, run, settings):
        if case == "quoted-title":
            return good(*ROTA[:4], COAL[:2] if settings.get("SILL_RECALL_QUOTED_LOOKUPS") == "0" else COAL)
        if case == NAME["case"] and settings.get("SILL_RECALL_NAME_LOOKUPS") != "0":
            return good(*ROTA[:4], BREAM)
        if case == PHRASE["case"] and shape != broken and settings.get("SILL_RECALL_QUOTED_LOOKUPS") != "0":
            return good(*ROTA, COAL)
        return good(*ROTA)

    cases = [NAME, PHRASE, TWINS["quoted-title"]]
    ok, lines, report = use.use(Canned(answers), {"twins": cases, "singles": []}, STORE.get)
    assert not ok and not report["passed"]
    assert all(row["verdict"] != "FAIL" for row in report["twins"])
    assert "not proved" in lines[-1]
    assert any(line.startswith(broken) and "labelled" in line and "quoted-title" in line for line in lines)
    assert any(line.startswith(broken) and "NOT shown" in line and "phrase" in line for line in lines)
    assert any("quoted-phrase lookup brought in" in line and "title-in-passing" in line for line in lines)


@pytest.mark.parametrize("which", ["on-1", "phrase-only", "on-2"])
@pytest.mark.parametrize("missing", ["label", "note"])
def test_quoted_title_cannot_pass_by_labelling_only_the_weaker_added_match(which, missing):
    case = TWINS["quoted-title"]
    apart = ("c0000002", STORE["c0000002"], COAL[2])
    marked = good(COAL, apart)
    runs = runs_for(case, marked, good(COAL[:2]), marked)
    assert use.judge_twin(case, runs, STORE.get)[0] == "PASS (brought in)"
    runs[which] = good(COAL[:2], apart) if missing == "label" else good(apart)
    result, why = use.judge_twin(case, runs, STORE.get)
    assert result == "FAIL" and which in why and COAL[0] in why


@pytest.mark.parametrize("which", use.LOOKUP_RUNS)
def test_the_label_on_an_existing_match_must_follow_the_phrase_switch_every_time(which):
    plain, marked = good(*ROTA[:4], COAL[:2]), good(*ROTA[:4], COAL)
    runs = runs_for(PHRASE, marked, plain, marked)
    control = which in use.controls_for(PHRASE)
    runs[which] = marked if control else plain
    result, _ = use.judge_twin(PHRASE, runs, STORE.get)
    assert result == ("FAIL" if control else "INCONCLUSIVE")


def test_the_label_must_stay_on_the_same_memory_across_runs():
    apart = ("c0000002", STORE["c0000002"], COAL[2])
    marked = good(COAL, apart[:2])
    runs = runs_for(PHRASE, marked, good(COAL[:2], apart[:2]), marked)
    runs["phrase-only"] = good(COAL[:2], apart)
    assert use.judge_twin(PHRASE, runs, STORE.get)[0] == "INCONCLUSIVE"


def test_a_title_always_shown_without_its_label_cannot_pass():
    shown = good(*ROTA[:4], ("c0000001", STORE["c0000001"]))
    result, why = judge(PHRASE, shown, shown, shown)
    assert result == "INCONCLUSIVE" and "already showed" in why


def test_both_lookups_broken_cannot_pass():
    """Nothing labelled anywhere: every case is inconclusive, and the job's verdict is no."""
    plain = good(*ROTA)
    name, phrase = judge(NAME, plain, plain, plain), judge(PHRASE, plain, plain, plain)
    assert name[0] == phrase[0] == "INCONCLUSIVE" and "nothing was shown under the label" in name[1]
    ok, lines = use.verdict([("name-in-passing", "name", "claude", *name), ("title-in-passing", "phrase", "claude", *phrase)], [])
    assert not ok and sum("NOT shown" in text for text in lines) == 4


def test_a_memory_labelled_only_once_is_inconclusive():
    result, why = judge(NAME, good(*ROTA[:4], BREAM), good(*ROTA), good(*ROTA))
    assert result == "INCONCLUSIVE" and "different memories" in why


@pytest.mark.parametrize("log", [
    "Name lookup could not complete",
    "Quoted-phrase lookup could not complete",
    "Name lookup error: KeyError",
    "Quoted-phrase lookup error: TypeError",
    "",
])
@pytest.mark.parametrize("which", ["on-1", "name-only", "off", "phrase-only", "on-2"])
def test_log_problems_prevent_an_otherwise_passing_gain(which, log):
    on = good(*ROTA, BREAM)
    runs = runs_for(NAME, on, good(*ROTA), on)
    runs[which] = use.read_output(raw(runs[which]["additional_context"], log=log))
    result, why = use.judge_twin(NAME, runs, STORE.get)
    assert result == "FAIL" and which in why


def test_only_the_surname_fallback_is_inconclusive():
    fallback = good(*ROTA[:4], ("b0000001", STORE["b0000001"], "Bream"))
    result, why = judge(NAME, fallback, good(*ROTA), fallback)
    assert result == "INCONCLUSIVE" and 'fallback on="Bream"' in why


@pytest.mark.parametrize("bad", [
    dict(stdout=""), dict(exit_code=1), dict(stdout="not json"),
    dict(log="2026-12-26 10:00:00 | Recall store unavailable\n"),
])
@pytest.mark.parametrize("position", ["on-1", "name-only", "off", "phrase-only", "on-2"])
def test_a_bad_run_anywhere_in_the_five_fails_the_case(bad, position):
    """Above all in the control: with the store down nothing is shown, which would look like absence."""
    runs = runs_for(NAME, good(*ROTA[:4], BREAM), good(*ROTA), good(*ROTA[:4], BREAM))
    runs[position] = use.read_output(raw(context(*ROTA), **bad))
    result, why = use.judge_twin(NAME, runs, STORE.get)
    assert result == "FAIL" and "not a good run" in why


def test_a_store_outage_notice_in_the_control_fails_the_case():
    down = use.read_output(raw(HEADER + " · [sill] Selected store unavailable; timing unchecked."))
    assert judge(NAME, good(*ROTA[:4], BREAM), down, good(*ROTA[:4], BREAM))[0] == "FAIL"


def test_a_label_with_the_lookups_off_fails():
    result, why = judge(NAME, good(*ROTA[:4], BREAM), good(*ROTA[:4], BREAM), good(*ROTA[:4], BREAM))
    assert result == "FAIL" and "switched off" in why


@pytest.mark.parametrize("case, memory, said", [
    (NAME, ("f0000001", STORE["f0000001"], "Ignatius Bream"), "does not hold those words"),
    (NAME, ("99999999", "Ignatius Bream is the organist.", "Ignatius Bream"), "is not in the store"),
    (NAME, ("e0000001", STORE["e0000001"], "Orla Pettifer"), "not a name or phrase of this message"),
    (PHRASE, ("b0000001", STORE["b0000001"], "Ignatius Bream"), "not a name or phrase of this message"),
    (TWINS["two-people-one-surname"], ("e0000001", STORE["e0000001"], "Pettifer"), "not looked up here"),
    (TWINS["paste-then-request"], ("d0000001", STORE["d0000001"], "quinquennial inspection"), "not looked up here"),
])
def test_a_label_that_should_not_be_there_fails(case, memory, said):
    on = good(*ROTA[:4], memory)
    result, why = judge(case, on, good(*ROTA), on)
    assert result == "FAIL" and said in why


def test_a_phrase_found_with_its_words_apart_is_a_holder_too():
    apart = ("c0000002", STORE["c0000002"], "winter coal reckoning")
    assert judge(PHRASE, good(*ROTA, apart), good(*ROTA), good(*ROTA, apart))[0] == "PASS (brought in)"


def test_a_phrase_excerpt_must_keep_a_title_that_the_memory_holds_intact():
    text = "Winter followed the coal reckoning."
    note = text + " The stove was cold." * 30 + " Winter coal reckoning."
    on = good((COAL[0], text, COAL[2]))
    verdict, why = use.judge_twin(PHRASE, runs_for(PHRASE, on, good(*ROTA), on), {**STORE, COAL[0]: note}.get)
    assert verdict == "FAIL" and "intact" in why


def test_the_grader_checks_each_piece_of_a_phrase_excerpt(prompt_hook):
    gap = "The vestry reviewed the accounts. " * 20
    note = gap.join(["Opening. Reckoning. ", "Winter. ", "Coal. ", "End."])
    store = {**STORE, COAL[0]: note}
    excerpt = prompt_hook.head()._phrase_snippet(note, [COAL[2]])
    assert use.holds(COAL[2], excerpt)
    for shown, expected in [(excerpt, "PASS (brought in)"), (excerpt.replace("Winter", "Winter!"), "FAIL")]:
        on = good((COAL[0], shown, COAL[2]))
        assert use.judge_twin(PHRASE, runs_for(PHRASE, on, good(*ROTA), on), store.get)[0] == expected


def test_runs_on_different_transcripts_fail():
    other = good(*ROTA, transcript_sha256="other", transcript_sha256_after="other")
    result, why = judge(NAME, good(*ROTA[:4], BREAM), other, good(*ROTA[:4], BREAM))
    assert result == "FAIL" and "same transcript" in why


def test_holding_a_name_or_a_phrase_is_every_word_in_any_case():
    assert use.holds("winter coal reckoning", 'Note titled "Winter coal reckoning"')
    assert use.holds("Pettifer", "The Pettifers give the tree.") and not use.holds("Orla Pettifer", "Dunstan Pettifer")
    assert not use.holds("", "anything") and not use.holds("Ignatius Bream", None)


# --- messages that need one run ----------------------------------------------------------------

def test_two_keywords_must_get_the_time_line_alone():
    case = SINGLES["two-keywords-name"]
    assert use.judge_single(case, use.read_output(raw()), STORE.get) == ("PASS", "the [TIME] line alone")
    assert use.judge_single(case, good(*ROTA), STORE.get)[0] == "FAIL"
    assert use.judge_single(case, use.read_output(raw(stdout="")), STORE.get)[0] == "FAIL"


@pytest.mark.parametrize("message, answers", [
    (NOTE_CASE["message"], ["six swift boxes"]),
    ('In "swift nesting survey" what did the slaters find in the cavities, and what goes under the eaves?',
     ["the slaters found feathers and scraps of straw in six cavities", "six swift boxes under the shaded eaves"]),
])
@pytest.mark.parametrize("already_shown", [True, False])
def test_the_hook_excerpts_the_long_note_for_its_title_and_answer(prompt_hook, monkeypatch, already_shown,
                                                                 message, answers):
    hook = prompt_hook.head()
    hook.input_data = {}
    title = NOTE_CASE["title"]
    assert holders(title) == {"s01"} and NOTE.index(NOTE_CASE["answer"]) > 400
    row = stored("aaaaaaaa", NOTE[:500], matches=1)
    monkeypatch.setattr(core, "fused_recall", lambda *a, **k: [row] if already_shown else [])
    monkeypatch.setattr(core, "word_rows", lambda *a, **k: [row])
    monkeypatch.setattr(core, "full_contents", lambda *a, **k: {row["id"]: NOTE})
    assert core.extract_rare_names(message) == []
    rows = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    printed = HEADER + "\n\n" + hook.format_results(rows, [], log_ids=False)
    run = use.read_output(raw(printed, shape="codex"))
    shown = run["memories"][0]["content"]
    assert all(answer in shown for answer in answers)
    assert shown.startswith(NOTE[:120]) and title in shown.lower() and len(shown) <= 406
    assert use.judge_single(NOTE_CASE, run, {"aaaaaaaa": NOTE}.get)[0] == "PASS"


@pytest.mark.parametrize("missing", ["note", "label", "title", "intact", "answer", "excerpt"])
def test_the_long_note_needs_its_label_title_and_answer_in_one_excerpt(missing):
    mid, excerpt, title = LONG_NOTE
    assert use.judge_single(NOTE_CASE, good(LONG_NOTE), STORE.get)[0] == "PASS"
    row = {"note": ROTA[0], "label": (mid, excerpt), "title": (mid, NOTE[-150:], title),
           "intact": (mid, "Swift … nesting survey. … " + NOTE[-150:], title),
           "answer": (mid, NOTE[:260], title), "excerpt": (mid, NOTE, title)}[missing]
    assert use.judge_single(NOTE_CASE, good(row), STORE.get)[0] == "FAIL"


def test_a_long_message_must_be_recalled_for_passage_by_passage():
    case = SINGLES["long-message"]
    heading = LONG_HEADING
    part = ("f0000001", STORE["f0000001"], "Fifth, the flowers.")
    shown = context(*TREASURER, part, heading=heading)
    assert use.judge_single(case, use.read_output(raw(shown)), STORE.get)[0] == "PASS"
    assert use.judge_single(case, use.read_output(raw(shown, log="")), STORE.get)[0] == "FAIL"
    assert use.judge_single(case, use.read_output(raw(shown)), lambda _: "Different text.")[0] == "FAIL"
    assert use.judge_single(case, use.read_output(raw(shown, log="Name lookup could not complete")), STORE.get)[0] == "FAIL"
    unmarked = use.read_output(raw(context(*TREASURER, part, ROTA[1], heading=heading)))
    assert use.judge_single(case, unmarked, STORE.get)[0] == "FAIL"
    over_limit = context(*TREASURER, *[(*r, "Fifth, the flowers.") for r in ROTA[:4]], heading=heading)
    assert use.judge_single(case, use.read_output(raw(over_limit)), STORE.get)[0] == "FAIL"
    assert use.judge_single(case, good(*ROTA), STORE.get) == ("FAIL", "missing or incorrect long message heading")
    assert use.judge_single(case, use.read_output(raw()), STORE.get)[0] == "FAIL"


@pytest.mark.parametrize("missing", ["Up to 5 rows", "total ", "for this long message",
                                    "on= quotes the part, name or phrase for each row.",
                                    "Parts without rows may still have memories."])
def test_long_heading_must_explain_how_the_parts_share_the_actual_limit(missing):
    heading = LONG_HEADING.replace(missing, "Up to 50 rows" if missing == "Up to 5 rows" else "")
    run = use.read_output(raw(context(*TREASURER, heading=heading)))
    assert use.judge_single(SINGLES["long-message"], run, STORE.get)[0] == "FAIL"


@pytest.mark.parametrize("index", [0, 1])
def test_each_treasurer_row_shown_must_point_past_the_bells(index):
    def grade(*rows):
        run = use.read_output(raw(context(*rows, heading=LONG_HEADING)))
        return use.judge_single(SINGLES["long-message"], run, STORE.get)[0]

    assert grade(TREASURER[index]) == "PASS"
    assert grade((*ROTA[0], "Fifth, the flowers.")) == "PASS"
    assert grade((*TREASURER[index][:2], "I need both for the treasurer's sheet.")) == "PASS"
    rows = TREASURER.copy()
    rows[index] = (*rows[index][:2], "What notice does he need, what does a band cost the couple, …")
    assert grade(*rows) == "FAIL"


@pytest.mark.parametrize("text, label", [
    ("Thursdays suit the Pettifers.", "Pettifer"),
    ("The rota changed.", "Thursday Pettifer Monday Sorrel Marrable"),
])
def test_the_names_passage_can_label_a_plural_or_fall_back_to_its_list(text, label):
    shown = context(("aaaaaaaa", text, label), heading=LONG_HEADING)
    run = use.read_output(raw(shown))
    assert use.judge_single(SINGLES["long-message"], run, {"aaaaaaaa": text}.get)[0] == "PASS"


@pytest.mark.parametrize("label, passes", [
    ("Fifth, the flowers.", True), ("Edith Marrable asked me whether a new volunteer can be added…", True),
    ("Marrable", True), ("Sorrel", False), ("Thursday Pettifer Monday Sorrel Marrable", False),
    ("A sentence about the flower rota.", False), ("…", False),
])
def test_every_label_on_a_long_row_must_come_from_the_message(label, passes):
    row = (*ROTA[0], label, ' on="Fifth, the flowers."')
    run = use.read_output(raw(context(*TREASURER, row, heading=LONG_HEADING)))
    result, _ = use.judge_single(SINGLES["long-message"], run, STORE.get)
    assert result == ("PASS" if passes else "FAIL")


# --- the job's verdict ---------------------------------------------------------------------------

P, I, F = ("PASS (brought in)", "shown"), ("INCONCLUSIVE", "recall showed it anyway"), ("FAIL", "exit code 1")
PROVED = [("n", "name", "claude", *P), ("p", "phrase", "claude", *P),
          ("n", "name", "codex", *P), ("p", "phrase", "codex", *P)]


@pytest.mark.parametrize("twins, singles, ok", [
    (PROVED, [("long", "claude", "PASS", "shown")], True),
    (PROVED + [("n2", "name", "claude", *I)], [], True),
    (PROVED + [("n2", "name", "claude", *F)], [], False),
    (PROVED, [("long", "codex", *F)], False),
    ([("n", "name", "claude", *P), ("p", "phrase", "codex", *P)], [("long", "claude", "PASS", "shown")], False),
    ([("n", "name", "claude", *P), ("n2", "name", "claude", *I), ("p", "phrase", "claude", *P)], [], False),
    ([("n", "name", "claude", *P), ("p", "phrase", "claude", *I)], [], False),       # no phrase shown
    ([("n", "name", "claude", *I), ("p", "phrase", "claude", *P)], [], False),       # no name shown
    ([("n", "name", "claude", *P), ("n2", "name", "codex", *P)], [], False),         # two names are not a phrase
    ([("n", "name", "claude", *P), ("p", "phrase", "claude", *P), ("p2", "phrase", "codex", *F)], [], False),
    ([("n", "name", "claude", *P), ("p", "phrase", "claude", *P)], [("long", "codex", *F)], False),
    ([], [], False),
])
def test_the_job_passes_only_with_a_name_and_a_phrase_shown_and_nothing_failed(twins, singles, ok):
    passed, lines = use.verdict(twins, singles)
    assert passed is ok and lines
    assert any("FAILED" in text for text in lines) == any(row[-2] == "FAIL" for row in twins + singles)


@pytest.mark.parametrize("missing", range(4))
def test_each_payload_needs_both_kinds_of_gain(missing):
    twins = PROVED.copy()
    name, kind, shape, *_ = twins[missing]
    twins[missing] = (name, kind, shape, *I)
    ok, lines = use.verdict(twins, [])
    assert not ok
    absent, = [line for line in lines if "NOT shown" in line]
    assert shape in absent and kind in absent


# --- running it ----------------------------------------------------------------------------------

class Canned(use.Hooks):
    """The orchestration with the process left out: every run answers from a table."""

    def __init__(self, answers):
        self.answers, self.rows, self.calls = answers, [], []

    def run(self, case, shape, run, message, settings):
        self.calls.append((case, shape, run, dict(settings)))
        record = self.answers(case, shape, run, settings)
        if shape == "codex" and record["ok"]:
            record["additional_context"] = record["additional_context"].replace(" and the previous exchange", "")
        record.update(state="upgraded", case=case, shape=shape, run=run, settings=settings)
        self.rows.append(record)
        return record


def test_every_case_runs_with_both_switches_together_and_separately_under_both_payloads(monkeypatch):
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: True)
    key = "3d0e10d3-1187-4fbc-822b-615c1583200f"

    def psql(sql):
        assert key in sql
        return [key] if "json_agg" in sql else 1

    def answers(case, shape, run, settings):
        if case == "empty-store":
            return use.read_output(raw(log="Found 0 memories"))
        if case == "store-refused":
            return refused_run("none")
        if case in SINGLES:
            if SINGLES[case]["expect"] == "header-only":
                return use.read_output(raw())
            if SINGLES[case]["expect"] == "excerpt":
                return good(LONG_NOTE)
            return use.read_output(raw(context(*TREASURER, heading=LONG_HEADING)))
        if case == "name-in-passing" and settings.get("SILL_RECALL_NAME_LOOKUPS") != "0":
            return good(*ROTA[:4], BREAM)
        if case == "title-in-passing" and settings.get("SILL_RECALL_QUOTED_LOOKUPS") != "0":
            return good(*ROTA, COAL)
        return good(*ROTA)

    hooks = Canned(answers)
    ok, lines, report = use.use(hooks, MESSAGES, STORE.get, psql=psql, fixture_ids=[key])
    assert ok and report["passed"] and report["runs"] == len(hooks.calls) == 2 * (8 * 5 + 6)
    for shape in use.SHAPES:
        for case in MESSAGES["twins"]:
            runs = [(run, settings) for name, s, run, settings in hooks.calls if (name, s) == (case["case"], shape)]
            assert runs == [
                ("on-1", case["settings"]),
                ("name-only", dict(case["settings"], SILL_RECALL_QUOTED_LOOKUPS="0")),
                ("off", dict(case["settings"], SILL_RECALL_NAME_LOOKUPS="0", SILL_RECALL_QUOTED_LOOKUPS="0")),
                ("phrase-only", dict(case["settings"], SILL_RECALL_NAME_LOOKUPS="0")),
                ("on-2", case["settings"]),
            ]
    verdicts = {(item["case"], item["payload"]): item["verdict"] for item in report["twins"]}
    assert verdicts[("name-in-passing", "claude")] == verdicts[("name-in-passing", "codex")] == "PASS (brought in)"
    assert verdicts[("title-in-passing", "codex")] == verdicts[("title-in-passing", "claude")] == "PASS (brought in)"
    assert all(item["verdict"] == "PASS" for item in report["singles"])
    shown = hooks.shown()
    assert len(shown) == report["runs"] and shown[0]["additional_context"].startswith("[TIME] ")
    for shape in use.SHAPES:
        refused, = [row for row in shown if row["case"] == "store-refused" and row["shape"] == shape]
        empty, = [row for row in shown if row["case"] == "empty-store" and row["shape"] == shape]
        assert "[RECALL UNAVAILABLE]" in refused["additional_context"]
        assert empty["additional_context"] == HEADER
    text = use.table(hooks.rows) + use.summary(report["twins"], report["singles"], lines)
    assert "seconds" in text and 'b0000001 "Ignatius Bream"' in text and "INCONCLUSIVE" in text


def test_incomplete_lookups_fail_the_job_even_when_other_cases_prove_both_gains():
    def answers(case, shape, run, settings):
        if case == NAME["case"] and run in ("on-1", "on-2", "name-only"):
            return good(*ROTA, BREAM)
        if case == PHRASE["case"] and run in ("on-1", "on-2", "phrase-only"):
            return good(*ROTA, COAL)
        if case == "two-people-one-surname" and run == "name-only":
            return good(*ROTA, log="Name lookup could not complete")
        if case == "paste-then-request" and run == "phrase-only":
            return good(*ROTA, log="Quoted-phrase lookup could not complete")
        return good(*ROTA)

    cases = [NAME, PHRASE, TWINS["two-people-one-surname"], TWINS["paste-then-request"]]
    ok, _, report = use.use(Canned(answers), {"twins": cases, "singles": []}, STORE.get)
    assert not ok
    for shape in use.SHAPES:
        results = [item["verdict"] for item in report["twins"] if item["payload"] == shape]
        assert results == ["PASS (brought in)", "PASS (brought in)", "FAIL", "FAIL"]


def test_inconclusive_cases_print_exact_ordinary_recall_for_each_payload_and_control():
    def answers(case, shape, run, settings):
        first = ROTA[0 if shape == "claude" else 1]
        return good(first, ROTA[2 if run == "off" else 3], BREAM[:2])

    hooks = Canned(answers)
    ok, lines, report = use.use(hooks, {"twins": [NAME], "singles": []}, STORE.get)
    assert not ok and all(item["verdict"] == "INCONCLUSIVE" for item in report["twins"])
    log = use.summary(report["twins"], report["singles"], lines)
    for row in hooks.rows:
        if row["run"] in ("off", "phrase-only"):
            assert f'{row["case"]} ({row["shape"]}, {row["run"]})' in log
            assert row["additional_context"] in log


def test_crossed_switches_fail_even_when_both_on_and_both_off_work():
    def answers(case, shape, run, settings):
        if case == NAME["case"]:
            return good(*ROTA) if settings.get("SILL_RECALL_QUOTED_LOOKUPS") == "0" else good(*ROTA, BREAM)
        return good(*ROTA) if settings.get("SILL_RECALL_NAME_LOOKUPS") == "0" else good(*ROTA, COAL)

    ok, _, report = use.use(Canned(answers), {"twins": [NAME, PHRASE], "singles": []}, STORE.get)
    assert not ok and all(item["verdict"] == "FAIL" for item in report["twins"])


def test_a_store_that_is_down_for_the_whole_use_fails_the_job():
    down = lambda *_: use.read_output(raw(HEADER + " · [sill] Selected store unavailable; timing unchecked."))
    hooks = Canned(down)
    ok, lines, report = use.use(hooks, MESSAGES, STORE.get)
    assert not ok and not report["passed"] and any(line.startswith("FAILED") for line in lines)
    assert "NOT GOOD" in use.table(hooks.rows)


def test_the_hook_is_never_started_off_a_hosted_runner(tmp_path, monkeypatch):
    """The installed command reads its store's address from the install; off a runner that could be anyone's."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    marker = tmp_path / "ran"
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("")
    with pytest.raises(RuntimeError, match="GitHub-hosted runner"):
        use.run_hook(f"touch '{marker}'", {}, {}, tmp_path, transcript, tmp_path / "log")
    assert not marker.exists()


def test_a_run_keeps_everything_the_command_printed(tmp_path, monkeypatch):
    """With a harmless stand-in for the hook: the mechanics of starting it and reading it."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("{}\n")
    program = tmp_path / "stand-in.py"
    program.write_text(
        "import json, os, sys\n"
        "payload = json.load(sys.stdin)\n"
        "open(os.path.join(os.environ['SILL_LOG_DIR'], 'spontaneous-recall.log'), 'w').write('2026 | Found 0 memories\\n')\n"
        "print(json.dumps({'systemMessage': 'ok', 'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',\n"
        "      'additionalContext': '[TIME] now · asked: ' + payload['prompt'] + ' · ' + os.environ.get('SILL_RECALL_NAME_LOOKUPS', 'default')}}))\n"
        "print('a note', file=sys.stderr)\n")
    # A home of its own: a process started with none asks the system for the real one (see conftest.py).
    base = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    env = use.environment_for("codex", base, "s", tmp_path, tmp_path / "log-1", use.OFF)
    command = f"'{sys.executable}' '{program}'"
    run = use.run_hook(command, {"prompt": "What about the rota?"}, env, tmp_path, transcript, tmp_path / "log-1")
    assert run["ok"] and run["exit_code"] == 0 and run["stderr"] == "a note\n"
    assert run["additional_context"] == "[TIME] now · asked: What about the rota? · 0"
    assert "Found 0 memories" in run["log"] and run["transcript_sha256"] == run["transcript_sha256_after"]
    silent = use.run_hook(f"'{sys.executable}' -c 'import sys; sys.exit(3)'", {}, env, tmp_path, transcript,
                          tmp_path / "log-2")
    assert not silent["ok"] and "exit code 3" in silent["failures"] and "printed nothing" in silent["failures"]


def test_the_workflow_job_says_it_uses_the_install_and_keeps_what_the_hook_printed():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    job = workflow.split("  v03-upgrade:", 1)[1]
    assert "name: v0.3.0 install upgraded in place, then used" in job
    assert "hook/shown.json" in job and "if: always()" in job
    rehearsal = (SCRIPTS / "v03_upgrade_rehearsal.py").read_text()
    assert 'sibling("v03_hook_use")' in rehearsal and "hook_use.use(" in rehearsal and "hook/shown.json" in rehearsal


@pytest.mark.parametrize("change", ["none", "missing", "no-log", "wrong-log", "wrong-line",
                                    "incomplete", "crash", "timeout"])
def test_refusal_needs_a_block_and_both_log_pointers(change):
    assert refused_run(change)["ok"] == (change == "none")


def refused_run(change):
    path = "/logs/prompt/spontaneous-recall.log"
    block = "[RECALL UNAVAILABLE] All 4 of this message's memory queries failed."
    notice = f"[sill] Store recall failed. See {path} for details."
    if change == "incomplete":
        block = "[RECALL INCOMPLETE]"
    text = HEADER if change == "missing" else HEADER + "\n\n" + block
    if change != "no-log":
        text += "\nLog: " + ("/elsewhere" if change == "wrong-log" else path)
    record = raw(text, log=f"Recall store unavailable\n{block} Log: {path} First error: refused")
    printed = json.loads(record["stdout"])
    if change != "wrong-line":
        printed["systemMessage"] += "\n" + notice
    record.update(stdout=json.dumps(printed), timed_out=change == "timeout", exit_code=int(change == "crash"))
    assert not use.read_output(record.copy())["ok"]
    return use.read_output(record, expected_refusal=Path(path))


@pytest.mark.parametrize("block,log,passes", [
    ("", "Found 0 memories", True), ("", "Skipping recall", False),
    ("[RECALL UNAVAILABLE]", "Found 0 memories", False),
    ("[RECALL INCOMPLETE]", "Found 0 memories", False),
])
def test_no_match_needs_a_search_without_any_failure(block, log, passes):
    run = use.read_output(raw(HEADER + block, log=log))
    verdict, _ = use.judge_single({"expect": "empty-store"}, run, STORE.get)
    assert (verdict == "PASS") == passes


def test_refusal_retargets_only_one_installed_command(tmp_path):
    import shlex

    command = "env SILL_INSTANCE_ENV_FILE=/normal.env /installed/python /hooks/spontaneous-recall.py"
    changed = use.refusal_command(command, tmp_path / "other instance.env", 6137)
    assert shlex.split(changed)[2:] == shlex.split(command)[2:]
    assert shlex.split(changed)[1] == f"SILL_INSTANCE_ENV_FILE={tmp_path / 'other instance.env'}"
    assert (tmp_path / "other instance.env").read_text() == "POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT=6137\n"


def test_no_match_control_restores_the_fixture_even_on_failure(monkeypatch):
    monkeypatch.setattr(use, "on_a_hosted_runner", lambda: True)
    sql = []
    key = "8d054f4d-2154-4d93-b0c6-4812419c73b2"

    def psql(statement):
        sql.append(statement)
        return [key] if len(sql) == 1 else 1

    with pytest.raises(RuntimeError, match="interrupted"):
        with use.empty_store(psql, [key]):
            raise RuntimeError("interrupted")
    assert len(sql) == 2 and "archived_at IS NULL" in sql[0] and key in sql[0]
    assert key in sql[1] and "archived_at = NULL" in sql[1]
