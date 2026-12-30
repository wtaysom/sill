"""Run the optional hooks in separate processes on the guarded PostgreSQL fixture."""
from contextlib import closing
from datetime import date
import json
import os
import shutil
import subprocess
import sys
from urllib.parse import quote
from uuid import uuid4

import psycopg2
from psycopg2.extensions import parse_dsn
import pytest

from bootstrap_fixture import temporary_fixture, verify_container_identity
from conftest import BACKEND

HOOKS = BACKEND.parent / "plugin" / "hooks"
SNAPSHOT = "precompact-snapshot.py"
CHECKPOINT = "goodnight-checkpoint.py"
PREVIOUS = b"# Kite inventory\r\n\r\nKeep the spare reel.\r\n"
MEMORY = 'The crate labelled "sails, small" is full.\n- Move the reels upstairs.'
ONE_LINE = MEMORY.replace("\n", " ")
DECISION = "Use the east field for the next launch.\n- Keep the lane clear."
GOAL = "Patch the green kite before the trial.\n## Inspect the seams."
DECISION_LINE = DECISION.replace("\n", " ")
GOAL_LINE = GOAL.replace("\n", " ")


@pytest.fixture(scope="module")
def docker_container(fixture_container):
    if not shutil.which("docker"):
        reason = "SILL_TEST_CONTAINER requires docker on PATH for docker exec"
        if os.environ.get("SILL_TEST_REQUIRED") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    return fixture_container


@pytest.fixture(params=["selected", "container"])
def transport(request, migrated_dsn, tmp_path):
    container = None
    if request.param == "container":
        container = request.getfixturevalue("docker_container")
        # Prove that exec sees the same bootstrap marker as the guarded DSN.
        with closing(psycopg2.connect(migrated_dsn)) as conn, conn.cursor() as cur:
            cur.execute("SELECT marker FROM public.fixture_identity")
            verify_container_identity(container, conn.info.dbname, cur.fetchone()[0])

    instance = tmp_path / "launch.env"

    def select(dsn=migrated_dsn, *, missing=None):
        db = parse_dsn(dsn)
        name = missing or db["dbname"]
        if container:
            return dict(SILL_DB_CONTAINER=container, SILL_DB_USER=db["user"], SILL_DB_NAME=name)
        # temporary_fixture returns libpq key/value syntax. The selector takes a URI.
        host = "[::1]" if db["host"] == "::1" else db["host"]
        password = quote(db.get("password", ""), safe="")
        instance.write_text(f"SILL_DB_DSN=postgresql://{db['user']}:{password}@{host}:"
                            f"{db['port']}/{quote(name, safe='')}\n")
        return dict(SILL_INSTANCE_ENV_FILE=str(instance))

    try:
        yield select
    finally:
        instance.unlink(missing_ok=True)


@pytest.fixture
def hooks(transport, tmp_path):
    """Pass only the chosen coordinates, even if the caller has a selected store."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SILL_", "PG", "POSTGRES_"))}
    env.update(SILL_PROJECT_ROOT=str(tmp_path), SILL_ORIENTATION_OUTPUT=str(tmp_path / "outline.md"))

    def run(script, *, focus=None, **target):
        settings = env | transport(**target)
        if focus is not None:
            settings["SILL_GOODNIGHT_FOCUS_DRIVE"] = focus
        payload = {"prompt": "The kites are packed. Signing off!"} if script == CHECKPOINT else {}
        result = subprocess.run([sys.executable, str(HOOKS / script)], cwd=tmp_path, env=settings,
                                input=json.dumps(payload), capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        if "missing" in target:
            assert target["missing"] in result.stderr  # The server refused the actual database name.
        return json.loads(result.stdout), result.stderr

    return run


@pytest.fixture
def activity(migrated_dsn):
    """Other connections need committed rows. Keep the episode trigger on our own episode."""
    with closing(psycopg2.connect(migrated_dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute("INSERT INTO public.episodes(started_at) VALUES(now()) RETURNING id")
            episode, = cur.fetchone()
            cur.execute("""
                INSERT INTO public.memories(type, content, importance, embedding) VALUES
                  ('semantic', %s, 0.91, public.get_embedding(%s)),
                  ('strategic', %s, 0.83, public.get_embedding(%s))
                RETURNING id, created_at::date
            """, (MEMORY, MEMORY, DECISION, DECISION))
            (first, day), (second, _) = cur.fetchall()
            # Keep later inserts from joining this episode while the hooks run.
            cur.execute("UPDATE public.episodes SET ended_at=now() WHERE id=%s", (episode,))
            cur.execute("""
                INSERT INTO public.goals(title, description, priority) VALUES
                  ('Mend a sail', %s, 'active'), ('Sort the tails', '   ', 'active')
                RETURNING id
            """, (GOAL,))
            (described,), (blank,) = cur.fetchall()
            # Concurrency tests also commit memories to this fixture.
            cur.execute("SELECT type, count(*) FROM public.memories "
                        "WHERE created_at::date = CURRENT_DATE GROUP BY type")
            counts = dict(cur.fetchall())
        try:
            yield day, counts
        finally:
            with conn:
                cur.execute("DELETE FROM public.goals WHERE id IN (%s, %s)", (described, blank))
                cur.execute("DELETE FROM public.memories WHERE id IN (%s, %s)", (first, second))
                cur.execute("DELETE FROM public.episodes WHERE id = %s", (episode,))


def test_reader_distinguishes_a_null_field_from_no_record(transport, monkeypatch):
    import _store

    monkeypatch.delenv("SILL_INSTANCE_ENV_FILE", raising=False)
    for key, value in transport().items():
        monkeypatch.setenv(key, value)
    # Both answers suppress the focus section, so also check the decoded records.
    query = "SELECT to_jsonb(d)->>'current_focus' FROM drives d WHERE name = 'curiosity'"
    assert _store.checkpoint_rows(query, columns=1) == [[""]]
    assert _store.checkpoint_rows(query + " AND false", columns=1) == []


def test_empty_snapshot_neither_creates_nor_replaces_a_file(hooks, tmp_path):
    path = tmp_path / "outline.md"
    result, warning = hooks(SNAPSHOT)
    assert result == {"status": "skipped", "reason": "no content"}
    assert not warning and not path.exists()

    path.write_bytes(PREVIOUS)
    result, warning = hooks(SNAPSHOT)
    assert result == {"status": "skipped", "reason": "The store returned no orientation data",
                      "path": str(path)}
    assert "left unchanged" in warning and "query failed" not in warning
    assert path.read_bytes() == PREVIOUS


def test_snapshot_keeps_one_bullet_per_memory_and_skips_blank_goals(hooks, activity, tmp_path):
    day, _ = activity
    result, warning = hooks(SNAPSHOT)
    assert result["status"] == "updated" and not warning
    assert result["sections"] == dict(focus=False, memories=2, goals=1, decisions=1, research=False)
    text = (tmp_path / "outline.md").read_text()
    assert "Open Tensions" not in text
    assert f"## Active Goals\n\n- {GOAL_LINE}\n\n## Recent Decisions\n\n- [{day}] {DECISION_LINE}\n" in text
    bullets = text.split("## Recent High-Value Memories\n\n")[1].splitlines()
    assert sorted(bullets) == [f"- [semantic] {ONE_LINE}", f"- [strategic] {DECISION_LINE}"]


def farewell(hooks, tmp_path, status, **kwargs):
    result, warning = hooks(CHECKPOINT, **kwargs)
    message = result["hookSpecificOutput"]["additionalContext"]
    assert message.startswith(f"Goodnight checkpoint {status}.")
    assert result["systemMessage"] == "[sill] " + message
    directory = tmp_path / "logs" / "daily-checkpoints"
    if status == "not done":
        assert "No daily log was written" in message and not list(directory.glob("*.md"))
        return message, warning, ""
    path = directory / f"{date.today()}.md"
    assert str(path) in message
    log = path.read_text()
    assert log.startswith(f"# Daily Checkpoint: {path.stem}\n")
    return message, warning, log


@pytest.mark.parametrize("drive", [None, "curiosity"], ids=["unset", "stock-rejection"])
def test_farewell_logs_the_day_on_stock_drives(hooks, activity, tmp_path, drive):
    _, counts = activity
    message, warning, log = farewell(hooks, tmp_path, "incomplete" if drive else "complete", focus=drive)
    if drive:
        assert "Checkpoint query failed" in warning and "current_focus" in warning
        assert "Could not confirm" in message and "changed no row" not in message
    else:
        # Any focus UPDATE on the stock schema would have been rejected.
        assert not warning
    recorded, highlights = log.split("## Highlights\n\n")
    lines = recorded.split("## Memories created today\n\n")[1].strip().splitlines()
    assert sorted(lines) == sorted(f"- {kind}: {n}" for kind, n in counts.items())
    assert f"- [semantic, importance 0.91] {ONE_LINE}..." in highlights.splitlines()
    assert f"- [strategic, importance 0.83] {DECISION_LINE}..." in highlights.splitlines()


def test_focus_update_distinguishes_one_row_from_none(hooks, tmp_path, fixture_dsn, docker_container):
    # Committed DDL is confined to a database we created and will drop.
    changed_drives = ("SELECT name, current_focus, focus_updated_at FROM public.drives "
                      "WHERE current_focus IS NOT NULL OR focus_updated_at IS NOT NULL")
    with temporary_fixture(fixture_dsn, docker_container, through="016") as dsn:
        with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
            with conn:
                cur.execute("ALTER TABLE public.drives ADD COLUMN current_focus text, "
                            "ADD COLUMN focus_updated_at timestamptz")
            _, warning, log = farewell(hooks, tmp_path, "complete", dsn=dsn, focus="curiosity")
            assert not warning and "No memory activity today" in log
            cur.execute(changed_drives)
            changed = cur.fetchall()
            (name, focus, stamp), = changed
            assert name == "curiosity" and stamp is not None
            assert focus == f"Last checkpoint: {date.today()}. Created 0 memories today."
            result, warning = hooks(SNAPSHOT, dsn=dsn)
            assert result["status"] == "updated" and result["sections"]["focus"] and not warning
            assert f"## Current Focus\n\n{focus}\n" in (tmp_path / "outline.md").read_text()

            # Require a new log from the second invocation, even though the drive is absent.
            (tmp_path / "logs" / "daily-checkpoints" / f"{date.today()}.md").unlink()
            message, warning, _ = farewell(hooks, tmp_path, "incomplete", dsn=dsn, focus="tailwind")
            assert "The update changed no row." in message and not warning
            cur.execute(changed_drives)
            assert cur.fetchall() == changed


def test_missing_database_preserves_snapshot_and_writes_no_log(hooks, tmp_path):
    missing = "sill_test_missing_" + uuid4().hex
    path = tmp_path / "outline.md"
    path.write_bytes(PREVIOUS)
    result, warning = hooks(SNAPSHOT, missing=missing)
    assert result["status"] == "skipped" and result["reason"] == "Orientation query failed"
    assert "left unchanged" in warning and path.read_bytes() == PREVIOUS
    _, warning, _ = farewell(hooks, tmp_path, "not done", missing=missing)
    assert "Checkpoint query failed" in warning
