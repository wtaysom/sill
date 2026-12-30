"""Check the two checkpoint transports, their queries and the farewell triggers."""
import csv
import io
import json
import subprocess
import sys

import pytest

from test_hook_store_selection import load

LONG_MEMORY = "kiln log line. " * 9000  # 135,000 characters, above csv's default limit of 131,072
MULTILINE = 'Pack the  lenses,\r\nincluding "amber".\n- Check the seals.'
ONE_BULLET = 'Pack the  lenses, including "amber". - Check the seals.'
ONE_LINE = "Wrap the\tfilters  in pairs, labels out."


class Store:
    """A stand-in for the child process of either transport. `answers` maps a
    fragment of SQL to the rows it returns; anything else returns no rows."""

    def __init__(self, selected):
        self.selected, self.answers, self.raw = selected, {}, {}
        self.calls, self.snapshots = [], []

    def __call__(self, argv, **kw):
        if argv[-1].endswith("precompact-snapshot.py"):
            self.snapshots.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0, '{"status":"updated"}', "")
        sql = json.loads(kw["input"])["sql"] if self.selected else argv[-1]
        self.calls.append((argv, kw, sql))
        for fragment, text in self.raw.items():
            if fragment in sql:
                return subprocess.CompletedProcess(argv, 0, text, "")
        rows = next((rows for fragment, rows in self.answers.items() if fragment in sql), [])
        if self.selected:
            body = "\n".join(json.dumps(row) for row in rows)
        else:
            stream = io.StringIO()
            csv.writer(stream, lineterminator="\n").writerows(rows)
            body = stream.getvalue()
        return subprocess.CompletedProcess(argv, 0, body, "")

    def sql(self, fragment):
        return [sql for _, _, sql in self.calls if fragment in sql]


@pytest.fixture(params=[False, True], ids=["legacy", "selected"])
def store(request, monkeypatch, tmp_path):
    for key in ("SILL_INSTANCE_ENV_FILE", "SILL_PLUGIN_DIR", "SILL_ORIENTATION_OUTPUT", "SILL_RULES_DIR",
                "SILL_GOODNIGHT_FOCUS_DRIVE", "SILL_DB_CONTAINER", "SILL_DB_USER", "SILL_DB_NAME", "SILL_RESEARCH_MANIFEST"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SILL_PROJECT_ROOT", str(tmp_path))
    if request.param:
        instance = tmp_path / "workshop.env"
        instance.write_text("SILL_DB_DSN=postgresql://reader@localhost:6588/workshop\n")
        monkeypatch.setenv("SILL_INSTANCE_ENV_FILE", str(instance))
    stand_in = Store(request.param)
    monkeypatch.setattr(subprocess, "run", stand_in)
    return stand_in


def run_snapshot(capsys, previous="Earlier outline"):
    hook = load("precompact-snapshot")
    if previous is not None:
        hook.OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
        hook.OUTPUT_FILE.write_text(previous)
    hook.main()
    out = capsys.readouterr()
    return hook.OUTPUT_FILE, json.loads(out.out), out.err


def run_night(monkeypatch, capsys, prompt="Goodnight!"):
    hook = load("goodnight-checkpoint")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": prompt})))
    hook.main()
    out = capsys.readouterr()
    result = json.loads(out.out)
    return result["systemMessage"], result["hookSpecificOutput"]["additionalContext"], out.err


# --- the reader -----------------------------------------------------------------

def test_legacy_reader_asks_psql_for_csv_without_headers_and_bounds_the_wait(store):
    if store.selected:
        pytest.skip("the legacy transport only")
    import _store
    store.raw["FROM bench"] = '"A chisel, a mallet\nand a ""bench"" hook|1",7\n'
    assert _store.checkpoint_rows("SELECT note, n FROM bench", columns=2) == [
        ['A chisel, a mallet\nand a "bench" hook|1', "7"]]
    argv, kw, _ = store.calls[0]
    assert argv[:3] == ["docker", "exec", "sill_db"] and argv[3] == "psql"
    flags = argv[4:argv.index("-U")]
    assert "--csv" in flags and any(f.startswith("-") and not f.startswith("--") and "t" in f for f in flags)
    assert argv[argv.index("-U") + 1] == "sill" and argv[argv.index("-d") + 1] == "sill"
    assert kw["timeout"] == 5


def test_legacy_reader_uses_the_configured_container_user_and_database(store, monkeypatch):
    if store.selected:
        pytest.skip("the legacy transport only")
    import _store
    monkeypatch.setenv("SILL_DB_CONTAINER", "workshop_db")
    monkeypatch.setenv("SILL_DB_USER", "joiner")
    monkeypatch.setenv("SILL_DB_NAME", "workshop")
    _store.checkpoint_rows("SELECT 1")
    argv = store.calls[0][0]
    assert argv[2] == "workshop_db"
    assert argv[argv.index("-U") + 1] == "joiner" and argv[argv.index("-d") + 1] == "workshop"


def test_selected_reader_bounds_the_wait(store, monkeypatch):
    if not store.selected:
        pytest.skip("the selected transport only")
    import _store
    seen = {}

    def wire(sql, **kwargs):
        seen.update(kwargs)
        return ""

    monkeypatch.setattr(_store.core, "_run_sql", wire)
    assert _store.checkpoint_rows("SELECT 1", timeout=3) == []
    assert seen == {"timeout": 3, "row_arrays": True}


def test_an_answer_that_is_not_csv_is_a_failed_query(store):
    if store.selected:
        pytest.skip("the legacy transport only")
    import _store
    store.raw["FROM bench"] = 'plane,"unfinished\n'
    with pytest.raises(_store.core.RecallUnavailable, match="Checkpoint query failed") as failure:
        _store.checkpoint_rows("SELECT tool, note FROM bench")
    assert failure.value.diagnostic == "Error"      # csv.Error, by its type name


@pytest.mark.parametrize("before", [131_072, 60, 500_000], ids=["default", "lowered", "raised"])
def test_csv_limit_restored_after_success_and_failure(store, before):
    if store.selected:
        pytest.skip("the legacy transport only")
    import _store

    original = csv.field_size_limit(before)
    try:
        note = "Lens check. " * 12_000
        store.answers["FROM optics"] = [[note, "7"]]
        assert _store.checkpoint_rows("SELECT note, n FROM optics", columns=2) == [[note, "7"]]
        assert csv.field_size_limit() == before
        store.raw["FROM filters"] = '"unfinished ' + note + "\n"
        with pytest.raises(_store.core.RecallUnavailable, match="Checkpoint query failed"):
            _store.checkpoint_rows("SELECT note FROM filters")
        assert csv.field_size_limit() == before
    finally:
        csv.field_size_limit(original)


def test_an_empty_selector_is_not_a_reason_to_use_the_default_container(monkeypatch, tmp_path):
    import _store
    calls = []
    monkeypatch.setenv("SILL_INSTANCE_ENV_FILE", "")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: calls.append(a))
    with pytest.raises(_store.core.RecallUnavailable):
        _store.checkpoint_rows("SELECT 1")
    assert not calls


# --- the snapshot ---------------------------------------------------------------

def test_a_skip_says_why_in_its_result(store, capsys):
    path, status, warning = run_snapshot(capsys)
    assert status == {"status": "skipped", "reason": "The store returned no orientation data", "path": str(path)}
    assert warning == f"WARNING: The store returned no orientation data. {path.name} left unchanged.\n"


def test_a_focus_alone_is_something_to_write(store, capsys):
    store.answers = {"current_focus": [["Glaze the autumn series"]]}
    path, status, warning = run_snapshot(capsys)
    assert status["status"] == "updated" and status["sections"]["focus"] is True and not warning
    assert "## Current Focus\n\nGlaze the autumn series\n" in path.read_text()


def test_a_long_memory_among_the_recent_ones_is_an_answer_not_a_failed_query(store, capsys):
    store.answers = {"importance >= 0.6": [[LONG_MEMORY, "semantic", 0.9, "2026-12-29"],
                                           ["Use the thicker slip on test tiles.", "procedural", 0.7, "2026-12-28"]]}
    path, status, warning = run_snapshot(capsys)
    assert not warning and status["status"] == "updated", (status, warning)
    assert "- [semantic] kiln log line." in path.read_text() and "thicker slip" in path.read_text()


def test_snapshot_reads_a_memory_several_times_the_csv_limit(store, capsys):
    memory = "Filter record. " * 30_000
    store.answers["importance >= 0.6"] = [[memory, "semantic", 0.9, "2026-12-29"]]
    path, status, warning = run_snapshot(capsys)
    assert not warning and status["status"] == "updated"
    assert "- [semantic] " + memory[:200] + "..." in path.read_text()


def test_snapshot_keeps_one_bullet_per_memory(store, capsys):
    store.answers["importance >= 0.6"] = [[MULTILINE, "semantic", 0.9, "2026-12-29"],
                                          [ONE_LINE, "procedural", 0.7, "2026-12-28"]]
    path, status, warning = run_snapshot(capsys)
    assert status["status"] == "updated" and status["sections"]["memories"] == 2 and not warning
    bullets = path.read_text().split("## Recent High-Value Memories\n\n")[1].split("\n")
    assert bullets == [f"- [semantic] {ONE_BULLET}", f"- [procedural] {ONE_LINE}", ""]


def test_snapshot_keeps_one_bullet_per_decision_and_goal(store, capsys):
    store.answers["importance >= 0.7"] = [["Use the  blue case.\r\n- Leave the latch open.", "2026-12-28"],
                                          [ONE_LINE, "2026-12-27"]]
    store.answers["FROM goals"] = [["Test the\tlens.\n## Record the aperture."], [ONE_LINE]]
    path, status, warning = run_snapshot(capsys)
    assert status["status"] == "updated" and not warning
    assert path.read_text().split("## Active Goals\n\n")[1] == (
        "- Test the\tlens. ## Record the aperture.\n"
        f"- {ONE_LINE}\n\n## Recent Decisions\n\n"
        "- [2026-12-28] Use the  blue case. - Leave the latch open.\n"
        f"- [2026-12-27] {ONE_LINE}\n"
    )


def test_focus_is_read_from_the_curiosity_drive_even_when_goodnight_uses_another(store, monkeypatch, capsys):
    run_snapshot(capsys)
    focus, = store.sql("current_focus")
    assert "name = 'curiosity'" in focus
    monkeypatch.setenv("SILL_GOODNIGHT_FOCUS_DRIVE", "joiner's bench")
    store.calls.clear()
    run_snapshot(capsys)
    focus, = store.sql("current_focus")
    assert "name = 'curiosity'" in focus and "bench" not in focus


def test_snapshot_statements_fit_the_stock_schema(store, capsys):
    """Pins of text: only a database can show the statements run."""
    run_snapshot(capsys)
    goals, = store.sql("FROM goals")
    assert "SELECT description FROM goals" in goals and "priority = 'active'" in goals
    assert not store.sql("find_contradictions") and not store.sql("memory_relationships")
    assert len(store.calls) == 4


def test_blank_descriptions_are_skipped(store, capsys):
    store.answers = {"FROM goals": [[""], ["   "], ["Make a drawer"]]}
    path, status, warning = run_snapshot(capsys, previous=None)
    assert status["sections"]["goals"] == 1 and not warning
    assert "## Active Goals\n\n- Make a drawer" in path.read_text()


@pytest.mark.parametrize("manifest", [
    None, {"stats": {"total_sources": 0}}, {"stats": {"total_sources": None}},
    {"stats": {"total_sources": 3, "completed": None}},
])
def test_no_first_file_without_content(store, tmp_path, capsys, monkeypatch, manifest):
    if manifest:
        path = tmp_path / "report.json"
        path.write_text(json.dumps(manifest))
        monkeypatch.setenv("SILL_RESEARCH_MANIFEST", str(path))
    store.answers = {"FROM goals": [[""], ["  "]]}
    path, status, warning = run_snapshot(capsys, previous=None)
    assert not path.exists() and not warning
    assert status == {"status": "skipped", "reason": "no content"}


def test_unexpected_reader_exception_skips_both_hooks(store, monkeypatch, capsys):
    def fault(*args, **kwargs):
        raise RecursionError("private detail")

    monkeypatch.setattr(subprocess, "run", fault)
    path, status, warning = run_snapshot(capsys)
    assert status["status"] == "skipped" and path.read_text() == "Earlier outline"
    assert "RecursionError" in warning and "private detail" not in warning
    message, context, warning = run_night(monkeypatch, capsys)
    assert "not done" in message and "RecursionError" in warning
    assert "private detail" not in context + message + warning


def test_blank_record_is_a_null_field_on_either_transport(store):
    import _store
    store.raw["FROM bench"] = "[null]\n" if store.selected else "\n"
    assert _store.checkpoint_rows("SELECT note FROM bench", columns=1) == [[""]]


def test_warning_collapses_whitespace(store, monkeypatch, capsys):
    import _store
    def refused(*args, **kwargs):
        raise _store.core.RecallUnavailable("failure", diagnostic="first\n  second\tthird")

    monkeypatch.setattr(_store, "checkpoint_rows", refused)
    _, _, warning = run_snapshot(capsys)
    assert "first second third" in warning and len(warning.splitlines()) == 1


@pytest.mark.parametrize("fragment, rows", [
    ("current_focus", [["Plane the lid", "extra"]]),
    ("FROM goals", [["Finish the dovetails", "extra"]]),
    ("type = 'strategic'", [["Use hide glue from now on"]]),
])
def test_an_answer_of_the_wrong_width_keeps_the_last_file(store, capsys, fragment, rows):
    store.answers = {fragment: rows}
    path, status, warning = run_snapshot(capsys)
    assert status["status"] == "skipped" and status["reason"] == "Orientation query failed"
    assert path.read_text() == "Earlier outline" and "left unchanged" in warning


# --- the goodnight checkpoint ---------------------------------------------------

def test_the_persons_line_is_marked_as_sills_and_the_assistants_is_not(store, monkeypatch, capsys):
    message, context, _ = run_night(monkeypatch, capsys)
    assert message == "[sill] " + context
    assert context.startswith("Goodnight checkpoint complete. Logged to ")


def test_a_long_memory_made_today_does_not_stop_the_checkpoint(store, monkeypatch, capsys):
    store.answers = {"COUNT(*)": [["semantic", 1]], "SELECT content, type, importance": [[LONG_MEMORY, "semantic", 0.9]]}
    message, context, warning = run_night(monkeypatch, capsys)
    assert "checkpoint complete" in message and not warning, (message, warning)
    log, = load("goodnight-checkpoint").LOGS_DIR.glob("*.md")
    assert "- semantic: 1" in log.read_text() and "kiln log line." in log.read_text()


def test_daily_log_keeps_one_bullet_per_memory(store, monkeypatch, capsys):
    store.answers["COUNT(*)"] = [["semantic", 1], ["procedural", 1]]
    store.answers["SELECT content, type, importance"] = [[MULTILINE, "semantic", 0.9], [ONE_LINE, "procedural", 0.7]]
    message, _, warning = run_night(monkeypatch, capsys)
    assert "checkpoint complete" in message and not warning
    log, = load("goodnight-checkpoint").LOGS_DIR.glob("*.md")
    highlights = log.read_text().split("## Highlights\n\n")[1].split("\n")
    assert highlights == [f"- [semantic, importance 0.9] {ONE_BULLET}...",
                          f"- [procedural, importance 0.7] {ONE_LINE}...", ""]


def test_a_count_that_is_not_a_number_is_not_a_day_that_was_read(store, monkeypatch, capsys):
    store.answers = {"COUNT(*)": [["semantic", "several"]]}
    message, context, warning = run_night(monkeypatch, capsys)
    assert "not done" in message and "No daily log" in context and "ValueError" in warning
    assert not (load("goodnight-checkpoint").LOGS_DIR).exists() and not store.snapshots


def test_a_failed_focus_update_is_not_said_to_have_changed_no_row(store, monkeypatch, capsys):
    monkeypatch.setenv("SILL_GOODNIGHT_FOCUS_DRIVE", "bench")
    store.raw["UPDATE drives"] = "not a count\n" if not store.selected else '["not a count"]\n'
    message, context, _ = run_night(monkeypatch, capsys)
    assert "incomplete" in message and "Could not confirm" in context and "no row" not in context
    assert not store.snapshots


def test_a_focus_count_that_python_will_not_read_is_incomplete_not_a_traceback(store, monkeypatch, capsys):
    monkeypatch.setenv("SILL_GOODNIGHT_FOCUS_DRIVE", "bench")
    # str.isdigit() accepts a superscript two and int() does not.
    store.raw["UPDATE drives"] = "\u00b2\n" if not store.selected else '["\u00b2"]\n'
    message, context, _ = run_night(monkeypatch, capsys)
    assert "incomplete" in message and "Could not confirm" in context and "no row" not in context


def test_the_focus_drive_is_quoted_into_the_statement(store, monkeypatch, capsys):
    monkeypatch.setenv("SILL_GOODNIGHT_FOCUS_DRIVE", "joiner's bench")
    store.answers = {"UPDATE drives": [[1]]}
    message, _, _ = run_night(monkeypatch, capsys)
    update, = store.sql("UPDATE drives")
    assert "WHERE name = 'joiner''s bench'" in update and "checkpoint complete" in message


def test_two_focus_counts_cannot_confirm_one_update(store, monkeypatch, capsys):
    monkeypatch.setenv("SILL_GOODNIGHT_FOCUS_DRIVE", "bench")
    store.answers = {"UPDATE drives": [[1], [1]]}
    message, context, _ = run_night(monkeypatch, capsys)
    assert "incomplete" in message and "Could not confirm" in context and not store.snapshots


@pytest.mark.parametrize("text", [
    "<system-reminder>The desktop app's note.</system-reminder>\nGoodnight, see you at the bench.",
])
def test_a_farewell_behind_the_apps_notes_is_a_farewell(text):
    hook = load("goodnight-checkpoint")
    assert hook.is_goodnight_message(text, hook.load_triggers())


@pytest.mark.parametrize("text", [
    "Please rename goodnight.md before lunch.",                  # a file's name
    "Open notes/goodnight.txt and tidy it.",
    'The phrase "goodnight and thanks" is in the sample.',       # an opening quotation mark only
    "She ended with 'ok, goodnight' and left.",                  # a closing quotation mark only
    "The curly ones too: “see you tomorrow at nine” and ‘all done, signing off’.",
])
def test_a_named_file_or_a_quoted_phrase_still_triggers_the_hook(text):
    hook = load("goodnight-checkpoint")
    assert hook.is_goodnight_message(text, hook.load_triggers())


def test_the_packaged_trigger_file_and_the_builtin_list_agree(monkeypatch, tmp_path):
    hook = load("goodnight-checkpoint")
    assert hook.TRIGGERS_FILE.is_file() and hook.load_triggers() == hook.DEFAULT_TRIGGERS
    monkeypatch.setenv("SILL_PLUGIN_DIR", str(tmp_path))          # no config file here
    bare = load("goodnight-checkpoint")
    assert bare.load_triggers() == hook.DEFAULT_TRIGGERS
    assert hook.DEFAULT_TRIGGERS == [
        "goodnight", "good night", "going to sleep", "going to bed", "off to bed",
        "calling it a night", "signing off", "see you tomorrow",
    ]
    for phrase in hook.DEFAULT_TRIGGERS:
        assert bare.is_goodnight_message(f"Right, {phrase} now.", bare.load_triggers()), phrase
