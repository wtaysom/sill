"""Exercise both optional hooks at the child process boundary."""
import io
import json
import subprocess
import sys
from datetime import date

import pytest

from test_hook_store_selection import load


class Children:
    def __init__(self, selected):
        self.selected = selected
        self.sql = []
        self.snapshots = []
        self.failure = ""
        self.fault = "refused"
        self.updated = 1
        self.empty = False

    def __call__(self, argv, **kw):
        if argv[-1].endswith("precompact-snapshot.py"):
            self.snapshots.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0, '{"status":"updated"}', "")
        if self.selected:
            assert argv[0] == sys.executable
            sql = json.loads(kw["input"])["sql"]
        else:
            assert argv[0] == "docker"
            sql = argv[-1]
        self.sql.append(sql)
        if self.failure and self.failure in sql:
            if self.fault == "timeout":
                raise subprocess.TimeoutExpired(argv, 5)
            if self.fault == "missing":
                raise FileNotFoundError("transport")
            if self.fault == "malformed":
                return subprocess.CompletedProcess(argv, 0, '["partial"]' if self.selected else "partial", "")
            message = {"refused": "FATAL: slots taken " + "x" * 600,
                       "rejected": "ERROR: invalid column", "silent": ""}[self.fault]
            return subprocess.CompletedProcess(argv, 125, "", message)
        if self.empty and "current_focus" in sql:
            # The stock drives row has no focus field. psql emits one blank CSV record.
            return subprocess.CompletedProcess(argv, 0, "[null]\n" if self.selected else "\n", "")
        rows = []
        if "UPDATE drives" in sql:
            rows = [[self.updated]]
        elif not self.empty:
            if "COUNT(*)" in sql:
                rows = [["semantic", 2]]
            elif "SELECT content, type, importance" in sql:
                rows = [["The mural needs a blue border.", "semantic", .81]]
                if "created_at::date" in sql.partition("FROM")[0]:
                    rows[0].append("2026-02-05")
            elif "current_focus" in sql:
                rows = [["Sketch the west wall"]]
        body = "\n".join(json.dumps(row) if self.selected else ",".join(map(str, row)) for row in rows)
        return subprocess.CompletedProcess(argv, 0, body, "")


@pytest.fixture(params=[False, True], ids=["legacy", "selected"])
def children(request, monkeypatch, tmp_path):
    for key in ("SILL_INSTANCE_ENV_FILE", "SILL_PLUGIN_DIR", "SILL_ORIENTATION_OUTPUT", "SILL_RULES_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SILL_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("SILL_GOODNIGHT_FOCUS_DRIVE", "painting")
    if request.param:
        instance = tmp_path / "studio.env"
        instance.write_text("SILL_DB_DSN=postgresql://reader@localhost:6588/studio\n")
        monkeypatch.setenv("SILL_INSTANCE_ENV_FILE", str(instance))
    child = Children(request.param)
    monkeypatch.setattr(subprocess, "run", child)
    return child


def snapshot(monkeypatch, capsys, previous=True):
    hook = load("precompact-snapshot")
    path = hook.OUTPUT_FILE
    if previous:
        path.parent.mkdir(parents=True)
        path.write_text("Earlier outline")
    monkeypatch.setattr(hook, "get_research_progress", lambda: dict(total=4, completed=2, memories=7))
    hook.main()
    out = capsys.readouterr()
    return path, json.loads(out.out), out.err


@pytest.mark.parametrize("stage,fault,count", [
    ("current_focus", "refused", 1), ("current_focus", "timeout", 1),
    ("current_focus", "missing", 1), ("current_focus", "silent", 1),
    ("SELECT content, type", "refused", 2), ("FROM goals", "rejected", 3),
    ("SELECT content, type", "malformed", 2), ("type = 'strategic'", "rejected", 4), ("", "empty", 4),
])
def test_snapshot_keeps_the_last_file(children, monkeypatch, capsys, stage, fault, count):
    children.failure, children.fault, children.empty = stage, fault, fault == "empty"
    path, status, warning = snapshot(monkeypatch, capsys)
    assert path.read_text() == "Earlier outline"
    assert status["status"] == "skipped" and status["path"] == str(path)
    assert len(warning.splitlines()) == 1 and "left" in warning and len(warning) < 500
    assert "did not answer" not in warning and len(children.sql) == count
    if fault == "refused":
        assert "slots taken" in warning
    if fault == "silent":
        assert "exit 125" in warning


@pytest.mark.parametrize("empty", [False, True])
def test_snapshot_writes_fresh_sections_or_first_file(children, monkeypatch, capsys, empty):
    children.empty = empty
    path, status, err = snapshot(monkeypatch, capsys, previous=not empty)
    assert status["status"] == "updated" and not err
    assert "Research Progress" in path.read_text()
    if not empty:
        assert "Sketch the west wall" in path.read_text() and "blue border" in path.read_text()
    assert "contradictions" not in status["sections"] and "Open Tensions" not in path.read_text()
    assert "to_jsonb(d)" in children.sql[0] and "curiosity" in children.sql[0]


def test_first_snapshot_stops_at_failure_even_with_research(children, monkeypatch, capsys):
    children.failure = "FROM goals"
    path, status, warning = snapshot(monkeypatch, capsys, previous=False)
    assert not path.exists() and len(children.sql) == 3
    assert status["status"] == "skipped" and status["reason"] == "Orientation query failed"
    assert "No orientation file was written." in warning and "unchanged" not in warning
    assert len(warning.splitlines()) == 1 and "slots taken" in warning


def night(monkeypatch, capsys):
    hook = load("goodnight-checkpoint")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": "Goodnight!"})))
    hook.main()
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    context = result["hookSpecificOutput"]["additionalContext"]
    assert all(detail not in captured.out for detail in ("slots taken", "did not answer", "exit 125", "invalid column"))
    assert "orientation" not in captured.out.lower()
    assert len(captured.err) < 500
    return hook.LOGS_DIR / f"{date.today()}.md", result["systemMessage"], context, captured.err


@pytest.mark.parametrize("stage,fault", [
    ("COUNT(*)", "refused"), ("SELECT content", "refused"), ("COUNT(*)", "timeout"),
    ("COUNT(*)", "missing"), ("SELECT content", "rejected"), ("COUNT(*)", "silent"),
    ("COUNT(*)", "malformed"), ("SELECT content", "malformed"),
])
def test_no_checkpoint_without_both_reads(children, monkeypatch, capsys, stage, fault):
    children.failure, children.fault = stage, fault
    path, message, context, warning = night(monkeypatch, capsys)
    assert "not done" in message and "could not be read" in context and "No daily log" in context
    if fault in ("silent", "refused", "rejected", "timeout"):
        assert {"silent": "exit 125", "refused": "slots taken", "rejected": "invalid column",
                "timeout": "time"}[fault] in warning.lower()
    assert not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Earlier entry")
    night(monkeypatch, capsys)
    assert path.read_text() == "Earlier entry"
    assert not children.snapshots and not any("UPDATE" in sql for sql in children.sql)


@pytest.mark.parametrize("fault", ["refused", "timeout", "zero", "multiple"])
def test_uncertain_focus_is_incomplete(children, monkeypatch, capsys, fault):
    if fault == "zero":
        children.updated = 0
    elif fault == "multiple":
        children.updated = 2
    else:
        children.failure, children.fault = "UPDATE drives", fault
    path, message, context, warning = night(monkeypatch, capsys)
    assert "incomplete" in message and str(path) in context and "confirm" in context and "focus" in context
    if fault == "zero":
        assert "no row" in context
    if fault == "refused":
        assert "slots taken" in warning
    assert "blue border" in path.read_text() and not children.snapshots
    assert "RETURNING" in children.sql[-1]


@pytest.mark.parametrize("drive", [True, False])
def test_complete_checkpoint(children, monkeypatch, capsys, drive):
    if not drive:
        monkeypatch.delenv("SILL_GOODNIGHT_FOCUS_DRIVE")
    path, message, context, warning = night(monkeypatch, capsys)
    assert not warning
    assert "checkpoint complete" in message and str(path) in context
    assert "blue border" in path.read_text()
    assert any("UPDATE drives" in sql for sql in children.sql) == drive
    assert not children.snapshots and len(children.sql) == 2 + drive
    assert not (path.parents[2] / ".claude").exists()


@pytest.mark.parametrize("text", ["heading to bed", "heading to sleep", "Let's call it a night.",
                                  "How should we frame the mural?", "goodnights", "foresigning off"])
def test_unmatched_message_does_nothing(text, children, monkeypatch, capsys):
    hook = load("goodnight-checkpoint")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": text})))
    with pytest.raises(SystemExit) as stop:
        hook.main()
    assert stop.value.code == 0
    assert not children.sql and not capsys.readouterr().out


@pytest.mark.parametrize("text", ["going to bed/sleep now", "going to bed/", "see you tomorrow/later",
                                  "Run the goodnight checkpoint now", "Review goodnight-checkpoint.py",
                                  "<3 goodnight", "System: goodnight", "Is `GOING TO SLEEP` a trigger?",
                                  "<task-notification>goodnight</task-notification>"])
def test_farewell_survives_punctuation(text):
    hook = load("goodnight-checkpoint")
    assert hook.is_goodnight_message(text, hook.load_triggers())
