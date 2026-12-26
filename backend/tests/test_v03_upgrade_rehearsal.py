"""The v0.3 upgrade rehearsal's own judgments, offline.

The rehearsal itself needs a disposable runner: it installs v0.3.0 on the
default names and ports. These tests hold the parts that decide pass or fail
from what it observed, the invented memories it stores, and the guard that
keeps it off anyone's machine.
"""
import json
from pathlib import Path
import runpy
import shlex

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/v03_upgrade_rehearsal.py"
PLUGIN, PYTHON, ENV_FILE = Path("/checkout/plugin"), Path("/home/venv/bin/python"), Path("/checkout/backend/.env")


@pytest.fixture(scope="module")
def rehearsal():
    return runpy.run_path(str(SCRIPT))


def row(memory_id, **changes):
    return dict(dict(id=memory_id, content_md5="c-" + memory_id, type="semantic", status="active", live=True,
                     created_at="2026-12-26T00:00:00+00:00", vector_md5="v-" + memory_id), **changes)


def test_a_store_that_came_through_unchanged_passes(rehearsal):
    rows = [row("aaaa"), row("bbbb"), row("cccc", status="archived", live=False)]
    rehearsal["compare_memories"](rows, [dict(r) for r in reversed(rows)])


@pytest.mark.parametrize("after, message", [
    ([row("aaaa")], "lost or added"),
    ([row("aaaa"), row("bbbb"), row("dddd")], "lost or added"),
    ([row("aaaa"), row("bbbb", status="archived", live=False)], "memory bbbb changed"),
    ([row("aaaa"), row("bbbb", vector_md5="re-embedded")], "vector_md5"),
    ([row("aaaa"), row("bbbb", content_md5="rewritten")], "content_md5"),
    ([row("aaaa"), row("bbbb", created_at="2026-12-27T00:00:00+00:00")], "created_at"),
    ([row("aaaa"), row("bbbb", type="episodic")], "type"),
    ([row("aaaa"), row("bbbb"), row("bbbb")], "not unique"),
])
def test_any_change_to_the_store_fails(rehearsal, after, message):
    with pytest.raises(RuntimeError, match=message):
        rehearsal["compare_memories"]([row("aaaa"), row("bbbb")], after)


def sent(k="m1", memory_id="aaaa", **changes):
    return dict(dict(k=k, id=memory_id, content="The ladder is kept in the hall store.", type="semantic",
                     speaker="Hester", importance=0.5), **changes)


def held(memory_id="aaaa", **changes):
    return dict(dict(id=memory_id, content="The ladder is kept in the hall store.", type="semantic",
                     speaker="Hester"), **changes)


def test_every_stored_memory_is_checked_by_id_and_content(rehearsal):
    rehearsal["check_contents"]([sent(), sent("m2", "bbbb", content="Other words.")],
                                [held("bbbb", content="Other words."), held(), held("cccc", content="A seed.")])


@pytest.mark.parametrize("rows, message", [
    ([], "is not in the store"),
    ([held("bbbb")], "is not in the store"),
    ([held(content="The ladder is kept in the hall store")], "does not hold the content"),
    ([held(content="the ladder is kept in the hall store.")], "does not hold the content"),
    ([held(speaker="assistant")], "does not hold the speaker"),
    ([held(speaker=None)], "does not hold the speaker"),
    ([held(type="episodic")], "does not hold the type"),
])
def test_a_memory_that_is_missing_or_altered_fails(rehearsal, rows, message):
    with pytest.raises(RuntimeError, match=message):
        rehearsal["check_contents"]([sent()], rows)


def test_two_memories_under_one_id_fail(rehearsal):
    with pytest.raises(RuntimeError, match="one id"):
        rehearsal["check_contents"]([sent(), sent("m2", content="Other words.")], [held()])


def settings(*commands, event="UserPromptSubmit"):
    return json.dumps({"hooks": {event: [{"hooks": [{"type": "command", "command": c} for c in commands]}]}})


def installed(name="spontaneous-recall.py", python=PYTHON, env_file=ENV_FILE, plugin=PLUGIN):
    return shlex.join(["env", f"SILL_INSTANCE_ENV_FILE={env_file}", str(python), str(plugin / "hooks" / name)])


def test_the_installers_own_hook_commands_are_read_by_script_and_event(rehearsal):
    text = json.dumps({"hooks": {
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": installed()}]}],
        "Stop": [{"hooks": [{"type": "command", "command": installed("track-reuse.py")},
                            {"type": "command", "command": installed("response-patterns.py")}]}]}})
    assert rehearsal["hook_scripts"](text, PLUGIN, PYTHON, ENV_FILE) == {
        "spontaneous-recall.py": {"UserPromptSubmit"}, "track-reuse.py": {"Stop"}, "response-patterns.py": {"Stop"}}


@pytest.mark.parametrize("command", [
    installed(python="/usr/bin/python3"),                       # another interpreter
    installed(env_file="/other/checkout/backend/.env"),         # another instance
    installed(plugin=Path("/other/checkout/plugin")),           # another checkout's scripts
    f"{PYTHON} {PLUGIN}/hooks/spontaneous-recall.py",           # no instance named at all
    "env SILL_RECALL_QUIET=1 " + installed(),                   # edited by hand
    "my-own-hook --flag",
])
def test_a_hook_command_that_is_not_this_installs_own_is_refused(rehearsal, command):
    with pytest.raises(RuntimeError, match="not the installer's own"):
        rehearsal["hook_scripts"](settings(command), PLUGIN, PYTHON, ENV_FILE)


@pytest.mark.parametrize("text", ['{}', '{"hooks": {}}', '{"hooks": false}'])
def test_a_settings_file_without_hooks_is_refused(rehearsal, text):
    with pytest.raises(RuntimeError, match="no hooks"):
        rehearsal["hook_scripts"](text, PLUGIN, PYTHON, ENV_FILE)


def test_an_installed_script_must_be_the_commits_own_bytes(rehearsal):
    assert rehearsal["stale_hooks"]({"a.py": "1", "b.py": "2"}, {"a.py": "1", "b.py": "2", "c.py": "3"}) == []
    assert rehearsal["stale_hooks"]({"a.py": "1", "b.py": "old"}, {"a.py": "1", "b.py": "2"}) == ["b.py"]
    assert rehearsal["stale_hooks"]({"a.py": "1"}, {}) == ["a.py"]


def test_the_template_names_the_hooks_that_are_wired_by_default(rehearsal):
    names = rehearsal["template_hooks"]((ROOT / "plugin/codex.hooks.json.template").read_text())
    assert {"spontaneous-recall.py", "write-recall.py", "track-reuse.py"} <= names and len(names) == 10
    assert all((ROOT / "plugin/hooks" / name).is_file() for name in names)


def test_the_invented_memories_are_forty_distinct_and_storable(rehearsal):
    rows = rehearsal["load_memories"]()
    assert len(rows) == 40
    for item in rows:
        assert set(item) == {"k", "type", "importance", "speaker", "content"}
        assert item["type"] in {"episodic", "semantic", "procedural", "strategic"}
        assert 0 <= item["importance"] <= 1 and item["speaker"] in {"Hester", "assistant"}
        assert 40 <= len(item["content"]) <= 400 and "/Users/" not in item["content"]


def test_memories_that_repeat_a_key_or_a_text_are_refused(rehearsal, tmp_path):
    one = dict(k="a", type="semantic", importance=0.5, speaker="Hester", content="The ladder is in the store.")
    for other in (dict(one, content="Other words."), dict(one, k="b")):
        path = tmp_path / "memories.jsonl"
        path.write_text(json.dumps(one) + "\n" + json.dumps(other) + "\n")
        with pytest.raises(RuntimeError, match="distinct"):
            rehearsal["load_memories"](path)


def test_it_refuses_to_run_anywhere_but_a_hosted_runner(rehearsal, tmp_path, monkeypatch):
    """On a personal machine the default names are somebody's real store."""
    called = tmp_path / "a-command-was-called"
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("docker", "git", "bash"):
        (tools / name).write_text(f"#!/bin/sh\ntouch '{called}'\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    evidence = tmp_path / "evidence"
    assert rehearsal["main"](evidence) == 1
    report = json.loads((evidence / "evidence.json").read_text())
    assert report["result"] == "failed" and report["phase"] == "guard"
    assert "GitHub-hosted runner" in report["failure"]
    assert not called.exists()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    assert rehearsal["main"](tmp_path / "evidence-2") == 1 and not called.exists()


def test_its_script_runner_refuses_off_a_hosted_runner_too(rehearsal, tmp_path, monkeypatch):
    """A second lock: no script of the checkout is started unless the first guard would also pass."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    marker = tmp_path / "ran"
    program = tmp_path / "install.sh"
    program.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    program.chmod(0o755)
    with pytest.raises(RuntimeError, match="GitHub-hosted runner"):
        rehearsal["script"](program, tmp_path, {}, tmp_path, "log", tmp_path, 5)
    assert not marker.exists()


def test_the_workflow_runs_it_with_the_tag_it_starts_from():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    job = workflow.split("  v03-upgrade:", 1)[1]
    assert "fetch-depth: 0" in job and ".github/scripts/v03_upgrade_rehearsal.py" in job
    assert "if: always()" in job and "sill-v03-upgrade-evidence" in job and "if-no-files-found: error" in job
