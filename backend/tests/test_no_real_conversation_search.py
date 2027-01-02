"""No test reaches a conversation-search plugin that is really installed.

Sill's prompt hook finds an installed episodic-memory plugin by itself, in the
home folder. How the suite is kept out of the home of whoever runs it is told
at the top of conftest.py: the suite has a home of its own, with nothing in
it, and every test is looked at when its body has run. These tests hold both
halves. Everything here is invented, and the one plugin that is run is a
stand-in that counts how often it is asked.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from scripts import conversation_search as cs
from test_write_recall import callback  # noqa: F401  (the fixture two tests once searched through)

HOOK = Path(__file__).resolve().parents[2] / "plugin" / "hooks" / "spontaneous-recall.py"
PROMPT = "Cedar meadow survey records and water retention in the spring"


def test_the_suite_inherits_no_state_folder_from_whoever_runs_it():
    """An identity card is looked for in SILL_STATE_DIR and then in XDG_STATE_HOME. A fixture that
    strips every SILL_ setting leaves the second, so the suite starts without one: a hook under test
    would otherwise read the names and the charter path of whoever runs the suite."""
    assert "XDG_STATE_HOME" not in os.environ
    text = (Path(__file__).resolve().parent / "conftest.py").read_text(encoding="utf-8")
    assert 'os.environ.pop("XDG_STATE_HOME", None)' in text.split("@pytest.fixture", 1)[0]


def test_the_suite_has_a_home_of_its_own(suite_home):
    home = os.environ["HOME"]
    assert home == suite_home.home and os.path.realpath(home) not in suite_home.own_homes
    assert Path.home() == Path(home) and os.path.expanduser("~") == home
    assert not any(name in os.environ for name in suite_home.folder_settings)
    assert not {".claude", ".codex", ".config"} & set(os.listdir(home))      # nothing in it to find
    assert os.environ["SILL_EPISODIC_MEMORY_PATH"] == "off" and cs.find_plugin().state == "off"


def must_not_run(command, **kwargs):
    raise AssertionError(f"no search should have been made: {command[:2]}")


def test_with_every_setting_stripped_there_is_still_nothing_to_find(monkeypatch):
    """Several fixtures take every SILL_ and CLAUDE_ variable out. The switch goes with them; the home does not."""
    for name in tuple(os.environ):
        if name.startswith(("SILL_", "CLAUDE_", "EPISODIC_MEMORY_")):
            monkeypatch.delenv(name)
    assert cs.find_plugin().state == "absent" and cs.index_state() == ("none", "")
    outcome = cs.search(PROMPT, limit=2, run=must_not_run)
    assert (outcome.skipped, outcome.fault) == ("absent", "")


def test_the_shared_callback_fixture_leaves_nothing_to_find(callback, monkeypatch, tmp_path):  # noqa: F811
    """Two tests ran the prompt hook through this fixture and searched whatever was installed."""
    run, _calls, _exposed = callback
    import _store
    monkeypatch.setattr(_store, "query", lambda *args, **kwargs: [])
    monkeypatch.setattr(cs, "run_stopping_all", must_not_run)
    assert "SILL_EPISODIC_MEMORY_PATH" not in os.environ            # the fixture has taken the switch out
    assert cs.find_plugin().state == "absent"
    out = run({"prompt": PROMPT, "session_id": "a-session", "hook_event_name": "UserPromptSubmit"},
              "spontaneous-recall.py")
    assert "CONVERSATION" not in out["hookSpecificOutput"]["additionalContext"]
    assert "Found 0 conversations" in (tmp_path / "spontaneous-recall.log").read_text()


def a_home_with_a_plugin_that_counts(home):
    """A home as the hook would find a really installed plugin in: a record, an index, and a command."""
    root = home / ".claude" / "plugins" / "cache" / "a-marketplace" / "episodic-memory" / "1.6.0"
    (root / "cli").mkdir(parents=True)
    asked = home / "asked.txt"
    command = root / "cli" / "episodic-memory"
    command.write_text(f"#!/bin/sh\necho \"$1\" >> '{asked}'\necho 'No results found.'\n")
    command.chmod(0o755)
    (home / ".claude" / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        cs.MARKETPLACE_KEY: [{"scope": "user", "installPath": str(root), "version": "1.6.0"}]}}))
    index = home / ".config" / "superpowers" / "conversation-index" / "db.sqlite"
    index.parent.mkdir(parents=True)
    index.write_bytes(b"SQLite format 3\x00 and the rest of a stand-in")
    return asked


def run_the_hook(tmp_path, **extra):
    """The real hook, as a process, with every SILL_ and CLAUDE_ variable taken out of its environment."""
    env = {name: value for name, value in os.environ.items() if not name.startswith(("SILL_", "CLAUDE_"))}
    env.update(SILL_DB_CONTAINER="sill_test_absent", SILL_LOG_DIR=str(tmp_path / "log"), **extra)
    ran = subprocess.run([sys.executable, str(HOOK)], capture_output=True, text=True, env=env, timeout=120,
                         input=json.dumps({"prompt": PROMPT, "session_id": "a-session", "cwd": str(tmp_path)}))
    assert ran.returncode == 0 and "Traceback" not in ran.stderr, ran.stderr
    return (tmp_path / "log" / "spontaneous-recall.log").read_text()


def test_a_hook_process_with_its_settings_stripped_searches_nothing_from_the_suites_home(tmp_path):
    """The same run in a home that does hold a plugin shows that this run would have searched one."""
    log = run_the_hook(tmp_path)
    assert "Found 0 conversations" in log and "Episodic search" not in log
    decoy = tmp_path / "a-home-with-the-plugin"
    asked = a_home_with_a_plugin_that_counts(decoy)
    run_the_hook(tmp_path, HOME=str(decoy))
    assert asked.read_text().split() == ["search"]       # it was asked, once: the probe can tell


GUARDED = '''
import os, subprocess, sys
STARTED_IN = os.environ["HOME"]         # before the suite's own conftest gives the run another
sys.path.insert(0, {tests!r})
from conftest import stays_in_the_stand_in_home     # every test in this file is looked at


def test_keeps_to_a_home_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    subprocess.run([sys.executable, "-c", "pass"], env={{"HOME": str(tmp_path), "PATH": os.defpath}}, check=True)
    subprocess.run([sys.executable, "-c", "pass"], check=True)


def test_starts_a_process_with_no_home():
    subprocess.run([sys.executable, "-c", "pass"], env={{"PATH": os.defpath}}, check=True)


def test_puts_the_home_it_was_started_in_back(monkeypatch):
    monkeypatch.setenv("HOME", STARTED_IN)


def test_points_a_setting_into_that_home(monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", os.path.join(STARTED_IN, ".claude"))
'''


def test_a_test_that_could_reach_the_real_home_fails(tmp_path, suite_home):
    """The check that every test in the suite gets, run on four tests written for it."""
    file = tmp_path / "test_written_for_the_check.py"
    file.write_text(GUARDED.format(tests=str(suite_home.conftest.parent)))
    ran = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rE", str(file)],
                         capture_output=True, text=True, cwd=tmp_path, timeout=300)
    said = ran.stdout + ran.stderr
    assert ran.returncode == 1 and "4 passed, 3 errors" in said, said
    for name in ("test_starts_a_process_with_no_home", "test_puts_the_home_it_was_started_in_back",
                 "test_points_a_setting_into_that_home"):
        assert f"ERROR at teardown of {name}" in said, name
    assert "ERROR at teardown of test_keeps_to_a_home_of_its_own" not in said
    assert said.count("This test could have reached a conversation-search plugin installed in the real home") >= 3
    assert "has no HOME, so a program in it would ask the system for the real one" in said


def test_what_the_check_looks_at(suite_home, tmp_path):
    left, own = suite_home.left, sorted(suite_home.own_homes)[0]
    assert left({"HOME": suite_home.home}) == [] and left({"HOME": str(tmp_path)}) == []
    assert left({}) and left({"HOME": ""}) and left({"HOME": own})
    assert left({"HOME": suite_home.home, "CLAUDE_CONFIG_DIR": os.path.join(own, ".claude")})
    assert left({"HOME": suite_home.home, "EPISODIC_MEMORY_CONFIG_DIR": os.path.join(own, ".config", "superpowers")})
    assert left({"HOME": suite_home.home, "SILL_EPISODIC_MEMORY_PATH": os.path.join(own, ".claude", "plugins", "x")})
    assert left({"HOME": suite_home.home, "SILL_EPISODIC_MEMORY_PATH": "off", "XDG_CONFIG_HOME": str(tmp_path)}) == []
    here = {"HOME": suite_home.home}
    assert left(here, [("python", None), ("sh", {"HOME": str(tmp_path)})]) == []
    assert "the process it started (python)" in left(here, [("python", {"PATH": "/bin"})])[0]
    assert left(here, [("python", {"HOME": own})])


def test_every_process_a_test_starts_is_noted(suite_home, tmp_path):
    before = len(suite_home.children)
    subprocess.run([sys.executable, "-c", "pass"], env={"HOME": str(tmp_path), "PATH": os.defpath}, check=True)
    subprocess.Popen([sys.executable, "-c", "pass"]).wait()
    (what, given), (_what, inherited) = suite_home.children[before:]
    assert what == os.path.basename(sys.executable) and given["HOME"] == str(tmp_path) and inherited is None
