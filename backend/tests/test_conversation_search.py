"""Conversation search through the episodic-memory plugin.

What is held here: where the plugin's command is found, and how Claude Code's
record of it is kept to; when a search is made and when it is not; how the
plugin's printed answer is read (against a fixture in the shape version 1.6.0
prints) and what is left out of it; which results are shown; what the prompt
hook says when a search that is switched on cannot run; what it does after a
search that was too slow; the small files it keeps beside its log; and what
`sill conversations check` reports and prints.

Nothing here needs the plugin, `node`, a database or a network. A few tests
start small programs of their own (`/bin/sh`, `sleep`, this interpreter) and
stop only those. Every person, path and sentence is invented. No test here can
reach a plugin that is really installed: see the top of conftest.py.
"""
import hashlib
import json
import os
import shlex
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import sill_cli
from scripts import conversation_check as check
from scripts import conversation_search as cs

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "episodic-memory"
VECTOR = (FIXTURES / "search-1.6.0-vector.txt").read_text(encoding="utf-8")
TEXT_ONLY = (FIXTURES / "search-1.6.0-text.txt").read_text(encoding="utf-8")
NONE_FOUND = (FIXTURES / "search-1.6.0-none.txt").read_text(encoding="utf-8")
GLAZE = "What temperature did we settle on for the stoneware glaze firing, and how long was the soak at the top?"
KILN_ID = "3f2a9c1e-7b64-4d0a-9e51-0c8d2b6a4f17"
LEDGER_ID = "8c1d5e2f-3a47-4b90-a6d3-1e9f0b7c2d58"
ARCHIVE = "/home/robin/.config/superpowers/conversation-archive"
KILN_FILE = f"{ARCHIVE}/-home-robin-kiln/{KILN_ID}.jsonl"
BACKEND = Path(__file__).resolve().parents[1]
NOT_ROOT = not hasattr(os, "geteuid") or os.geteuid() != 0      # root may read and write whatever its mode
PROMPT = "Which cone did we fire the stoneware glaze to?"
SECRET = "Dear Maud, the glaze recipe is in the blue tin"


# ---------------------------------------------------------------------------
# A home with, or without, the plugin
# ---------------------------------------------------------------------------

def record_plugin(home, version="1.6.0", *, with_command=True, key=cs.MARKETPLACE_KEY, updated="2026-11-01T00:00:00Z",
                  first_line="#!/bin/sh\n", scope="user", project=None):
    """Write what Claude Code records for an installed plugin; return the plugin's folder.

    The fields are the ones Claude Code was seen to write for an install: one for
    everyone ("scope": "user"), or one for a project ("scope": "project", and that
    project's folder).
    """
    root = home / ".claude" / "plugins" / "cache" / "a-marketplace" / "episodic-memory" / version
    if with_command:
        (root / "cli").mkdir(parents=True, exist_ok=True)
        (root / "cli" / "episodic-memory").write_text(first_line)
    listing = home / ".claude" / "plugins" / "installed_plugins.json"
    listing.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(listing.read_text()) if listing.exists() else {"version": 2, "plugins": {}}
    entry = {"scope": scope, "installPath": str(root), "version": version, "lastUpdated": updated}
    if project is not None:
        entry["projectPath"] = str(project)
    data["plugins"].setdefault(key, []).append(entry)
    listing.write_text(json.dumps(data))
    return root


def make_index(home, rows=()):
    """An index where the plugin keeps it by default, holding only what the check reads."""
    index = home / ".config" / "superpowers" / "conversation-index" / "db.sqlite"
    index.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(index) as db:
        db.execute("CREATE TABLE exchanges (id TEXT PRIMARY KEY, harness TEXT NOT NULL DEFAULT 'claude', "
                   "timestamp TEXT NOT NULL)")
        db.executemany("INSERT INTO exchanges VALUES (?, ?, ?)", rows)
    return index


def env_for(home, **extra):
    """A clean environment. The log folder is the test's own: the check reads what the hook
    left beside its log, and the real hook's log is in /tmp."""
    return {"HOME": str(home), "PATH": "/nowhere", "SILL_LOG_DIR": str(home / "sill-log"), **extra}


def answering(stdout, returncode=0, stderr=""):
    """A stand-in for subprocess.run that records its calls."""
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    run.calls = calls
    return run


def must_not_run(command, **kwargs):
    raise AssertionError(f"no search should have been made: {command[:2]}")


def printed(*results):
    """An answer in the shape the plugin prints. Each result is its lines from the header on,
    without the number."""
    if not results:
        return NONE_FOUND
    blocks = [f"{number}. " + "\n".join(lines) + "\n" for number, lines in enumerate(results, 1)]
    return (f"Found {len(results)} relevant conversation{'s' if len(results) != 1 else ''}:\n\n"
            + "\n".join(blocks) + "\n")


def one(match, quote, name="b1d6f0a2-5c3e-4a7b-9d8c-2e1f0a9b8c7d", *, date="2026-12-01", start=3, end=4,
        summary=None, project="-home-robin-kiln"):
    """The lines of one printed result: its header, a summary if given, the quoted line, the `Lines` line."""
    return ([f"[{project}, {date}] - {match}% match"] + ([f"   {summary}"] if summary else [])
            + [f'   "{quote}"', f"   Lines {start}-{end} in {ARCHIVE}/{project}/{name}.jsonl (4.2KB, 12 lines)"])


SHELF = "Before I forget: the kiln shelf cracked again on the second firing, so which supplier do we try next?"
BELT = "Where did the invoice for the pottery wheel belt end up?"
THREE = printed(one(83, GLAZE, KILN_ID, date="2026-11-14", start=41, end=44),
                one(74, SHELF, f"rollout-2026-12-02T09-15-00-{LEDGER_ID}", date="2026-12-02", project="ledger"),
                one(41, BELT, "a90b4d77-1c2e-4f38-8b05-6d3e7f1a2c94", date="2026-10-30"))


def standing_in(root, stdout, returncode=0, stderr=""):
    """Make the recorded command a real program that prints `stdout` (and `stderr` to its error stream)."""
    cli = root / "cli" / "episodic-memory"
    cli.write_text(f"#!{sys.executable}\nimport sys\nsys.stdout.write({stdout!r})\nsys.stderr.write({stderr!r})\n"
                   f"sys.exit({returncode})\n")
    cli.chmod(0o755)
    return cli


def a_working_home(tmp_path):
    root = record_plugin(tmp_path)
    standing_in(root, VECTOR)
    make_index(tmp_path, [("a", "claude", "2026-12-30T08:15:00.000Z"), ("b", "claude", "2026-12-31T09:30:00.000Z"),
                          ("c", "codex", "2026-12-29T07:00:00.000Z")])
    claude = tmp_path / ".claude" / "projects" / "-home-robin-kiln"
    claude.mkdir(parents=True)
    (claude / f"{KILN_ID}.jsonl").write_text("{}\n")
    codex = tmp_path / ".codex" / "sessions" / "2026" / "12" / "29"
    codex.mkdir(parents=True)
    (codex / f"rollout-2026-12-29T07-00-00-{LEDGER_ID}.jsonl").write_text("{}\n")
    log = tmp_path / ".config" / "superpowers" / "logs" / "episodic-memory.log"
    log.parent.mkdir(parents=True)
    log.write_text("2026-12-30T01:00:00.000Z [info] Starting background sync from pid 4101\n"
                   "Syncing conversations...\n\n\u2705 Sync complete!\n  Copied: 2\n  Skipped: 0\n  Indexed: 2\n"
                   "2026-12-31T02:00:00.000Z [info] Starting background sync from pid 4102\n"
                   "Syncing conversations...\n\n\u2705 Sync complete!\n  Copied: 0\n  Skipped: 2\n  Indexed: 0\n"
                   "2027-01-01T03:00:00.000Z [info] Starting background sync from pid 4103\n"
                   "Syncing conversations...\n")
    return root


def lines_of(report):
    return "\n".join(report.lines)


def check_in(tmp_path, **extra):
    return check.build_report(env_for(tmp_path, **extra), fallback_dirs=())


def context_of(payload):
    return payload["hookSpecificOutput"]["additionalContext"]


@pytest.fixture
def her_terminal(monkeypatch, tmp_path):
    """The environment of a terminal whose home is tmp_path, for `sill conversations ...` run in-process."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SILL_LOG_DIR", str(tmp_path / "sill-log"))
    monkeypatch.delenv("SILL_EPISODIC_MEMORY_PATH")
    for name in ("EPISODIC_MEMORY_CONFIG_DIR", "PERSONAL_SUPERPOWERS_DIR", "XDG_CONFIG_HOME", "EPISODIC_MEMORY_DB_PATH",
                 "TEST_DB_PATH", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "SILL_RECALL_MAX_CONVERSATIONS",
                 "SILL_RECALL_CONVERSATION_SECONDS", "EPISODIC_MEMORY_SKIP_SUMMARIES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)         # the check looks from the folder it is run in
    return tmp_path


def hook_in(prompt_hook, monkeypatch, home, **payload):
    """The hook's own definitions, in a home of this test's, for a prompt from a session that has an id."""
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SILL_EPISODIC_MEMORY_PATH")
    for name in ("EPISODIC_MEMORY_CONFIG_DIR", "PERSONAL_SUPERPOWERS_DIR", "XDG_CONFIG_HOME",
                 "EPISODIC_MEMORY_DB_PATH", "TEST_DB_PATH", "CLAUDE_CONFIG_DIR", "CLAUDE_PROJECT_DIR",
                 "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    hook = prompt_hook.head()
    hook.input_data = {"prompt": PROMPT, "session_id": "a-session", **payload}
    return hook


# ---------------------------------------------------------------------------
# Finding the plugin
# ---------------------------------------------------------------------------

def test_with_no_setting_the_plugin_is_found_where_claude_code_records_it(tmp_path):
    root = record_plugin(tmp_path)
    plugin = cs.find_plugin(env_for(tmp_path))
    assert (plugin.state, plugin.source, plugin.version, plugin.scope) == ("found", "claude-code", "1.6.0", "user")
    assert plugin.cli == root / "cli" / "episodic-memory"


def test_an_update_needs_no_change_on_sills_side(tmp_path):
    """The record is read at every call, and the newest record wins."""
    record_plugin(tmp_path, "1.6.0", updated="2026-11-01T00:00:00Z")
    assert cs.find_plugin(env_for(tmp_path)).version == "1.6.0"
    newer = record_plugin(tmp_path, "1.7.2", updated="2026-12-20T00:00:00Z")
    plugin = cs.find_plugin(env_for(tmp_path))
    assert plugin.version == "1.7.2" and plugin.cli == newer / "cli" / "episodic-memory"


def test_the_plugin_is_found_under_another_marketplace_name(tmp_path):
    record_plugin(tmp_path, key="episodic-memory@some-other-marketplace")
    assert cs.find_plugin(env_for(tmp_path)).state == "found"


def test_claude_codes_own_folder_setting_is_followed(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    record_plugin(elsewhere)
    (elsewhere / ".claude").rename(tmp_path / "profile")
    assert cs.find_plugin(env_for(tmp_path)).state == "absent"
    # the record's installPath still names the old place, so the command is gone from it
    assert cs.find_plugin(env_for(tmp_path, CLAUDE_CONFIG_DIR=str(tmp_path / "profile"))).state == "gone"


@pytest.mark.parametrize("listing", [None, "{}", '{"version": 2}', '{"plugins": {}}',
                                     '{"plugins": {"another-plugin@superpowers-marketplace": [{"installPath": "/x"}]}}'])
def test_no_record_means_not_installed_which_is_not_a_fault(tmp_path, listing):
    if listing is not None:
        path = tmp_path / ".claude" / "plugins" / "installed_plugins.json"
        path.parent.mkdir(parents=True)
        path.write_text(listing)
    assert cs.find_plugin(env_for(tmp_path)).state == "absent"
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run)
    assert (outcome.skipped, outcome.fault) == ("absent", "")


def test_a_record_whose_command_is_not_there_is_a_fault(tmp_path):
    root = record_plugin(tmp_path, with_command=False)
    make_index(tmp_path)
    plugin = cs.find_plugin(env_for(tmp_path))
    assert (plugin.state, plugin.source, plugin.root) == ("gone", "claude-code", root)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run)
    assert outcome.fault == "gone" and "Claude Code recorded" in cs.fault_reason(outcome)


def test_the_setting_wins_and_may_name_the_file_or_the_plugins_folder(tmp_path):
    record_plugin(tmp_path, "1.6.0")
    other = tmp_path / "other"
    (other / "cli").mkdir(parents=True)
    (other / "cli" / "episodic-memory").write_text("#!/bin/sh\n")
    (other / "package.json").write_text('{"name": "episodic-memory", "version": "9.9.9"}')
    for value in (other / "cli" / "episodic-memory", other):
        plugin = cs.find_plugin(env_for(tmp_path, SILL_EPISODIC_MEMORY_PATH=f"  {value} "))
        assert (plugin.state, plugin.source, plugin.version) == ("found", "setting", "9.9.9")
        assert plugin.cli == other / "cli" / "episodic-memory"


def test_a_setting_that_names_nothing_is_a_fault_even_with_the_plugin_installed(tmp_path):
    """She set it, so she is told: the installed plugin is not used behind her back."""
    record_plugin(tmp_path)
    make_index(tmp_path)
    env = env_for(tmp_path, SILL_EPISODIC_MEMORY_PATH=str(tmp_path / "old" / "1.5.0" / "cli" / "episodic-memory"))
    outcome = cs.search("kiln shelves", limit=2, env=env, run=must_not_run)
    assert outcome.fault == "gone" and "SILL_EPISODIC_MEMORY_PATH" in cs.fault_reason(outcome)


def test_a_setting_that_cannot_be_followed_is_a_fault_and_not_a_missing_plugin(tmp_path):
    """A setting names the plugin outright. One that leads nowhere is a search that cannot run."""
    make_index(tmp_path)
    for value, why in (("~no-such-user-zz/plugin/cli/episodic-memory", "home folder could not be worked out"),
                       (str(tmp_path / ("x" * 300) / "episodic-memory"), "file name too long")):
        env = env_for(tmp_path, SILL_EPISODIC_MEMORY_PATH=value)
        plugin = cs.find_plugin(env)
        assert (plugin.state, plugin.source) == ("gone", "setting")
        outcome = cs.search("kiln shelves", limit=2, env=env, run=must_not_run)
        assert outcome.fault == "gone" and not outcome.skipped
        assert "names a command Sill could not look at" in cs.fault_reason(outcome) and why in cs.fault_reason(outcome)
        report, works = check.build_report(env, fallback_dirs=())
        assert not works and "Plugin:      CANNOT BE LOOKED AT: SILL_EPISODIC_MEMORY_PATH names" in lines_of(report)


@pytest.mark.parametrize("value", ["off", "OFF", " 0 ", "no", "none", "false", "disabled"])
def test_the_setting_can_switch_the_search_off(tmp_path, value):
    record_plugin(tmp_path)
    make_index(tmp_path)
    env = env_for(tmp_path, SILL_EPISODIC_MEMORY_PATH=value)
    assert cs.find_plugin(env).state == "off"
    outcome = cs.search("kiln shelves", limit=2, env=env, run=must_not_run)
    assert (outcome.skipped, outcome.fault) == ("off", "")


def test_the_version_is_read_only_from_a_package_that_names_the_plugin(tmp_path):
    """A command standing by itself may have a folder two levels up that is some other package."""
    (tmp_path / "package.json").write_text('{"name": "something-else", "version": "5.6.7"}')
    alone = tmp_path / "bin" / "episodic-memory"
    alone.parent.mkdir()
    alone.write_text("#!/bin/sh\n")
    plugin = cs.find_plugin(env_for(tmp_path / "home", SILL_EPISODIC_MEMORY_PATH=str(alone)))
    assert (plugin.state, plugin.version) == ("found", "")
    (tmp_path / "package.json").write_text('{"name": "episodic-memory", "version": "5.6.7"}')
    assert cs.find_plugin(env_for(tmp_path / "home", SILL_EPISODIC_MEMORY_PATH=str(alone))).version == ""  # not in cli/
    # and a recorded command that is missing keeps the version Claude Code recorded
    root = record_plugin(tmp_path / "home", with_command=False)
    plugin = cs.find_plugin(env_for(tmp_path / "home"))
    assert (plugin.state, plugin.version) == ("gone", "1.6.0")
    report, _ = check.build_report(env_for(tmp_path / "home"), fallback_dirs=())
    assert f"Claude Code records it (version 1.6.0) at {root}" in lines_of(report)


# ---------------------------------------------------------------------------
# Claude Code's record is kept to: one project's install, and what is switched off
# ---------------------------------------------------------------------------

def test_an_install_for_one_project_is_used_only_from_that_project(tmp_path):
    kiln, ledger = tmp_path / "kiln", tmp_path / "ledger"
    kiln.mkdir(), ledger.mkdir()
    root = record_plugin(tmp_path, scope="project", project=kiln)
    make_index(tmp_path)
    for project in (ledger, None, kiln / "glazes", tmp_path):
        plugin = cs.find_plugin(env_for(tmp_path), project)
        assert (plugin.state, plugin.project) == ("elsewhere", str(kiln)), project
        outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run, project=project)
        assert (outcome.skipped, outcome.fault) == ("elsewhere", "")
    run = answering(NONE_FOUND)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=run, project=kiln)
    assert run.calls and (outcome.plugin.state, outcome.plugin.scope, outcome.plugin.root) == ("found", "project", root)
    (tmp_path / "link").symlink_to(kiln)            # the same folder by another name
    assert cs.find_plugin(env_for(tmp_path), tmp_path / "link").state == "found"


def test_a_project_install_and_one_for_everyone(tmp_path):
    """From the project, the project's own is used; from anywhere else, the one for everyone."""
    kiln = tmp_path / "kiln"
    kiln.mkdir()
    everyone = record_plugin(tmp_path, "1.6.0", updated="2026-12-20T00:00:00Z")
    own = record_plugin(tmp_path, "1.7.0", scope="project", project=kiln, updated="2026-11-01T00:00:00Z")
    assert cs.find_plugin(env_for(tmp_path), kiln).root == own
    assert cs.find_plugin(env_for(tmp_path), tmp_path / "ledger").root == everyone
    assert cs.find_plugin(env_for(tmp_path)).root == everyone


def switch_in_claude_code(home, value, key=cs.MARKETPLACE_KEY, *, project=None, name="settings.json"):
    """Write what Claude Code keeps in its settings when a plugin is switched on or off:
    in the user's settings, or in one of a project's two files."""
    settings = (Path(project) / ".claude" / name) if project else home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"theme": "dark", "enabledPlugins": {key: value, "another-plugin@somewhere": True}}))
    return settings


def test_a_plugin_switched_off_in_claude_code_is_not_searched(tmp_path):
    root = record_plugin(tmp_path)
    make_index(tmp_path)
    settings = switch_in_claude_code(tmp_path, False)
    plugin = cs.find_plugin(env_for(tmp_path))
    assert (plugin.state, plugin.enabled, plugin.key, plugin.root) == ("disabled", False, cs.MARKETPLACE_KEY, root)
    assert plugin.where == str(settings)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run)
    assert (outcome.skipped, outcome.fault) == ("disabled", "")


def test_the_settings_of_the_hooks_project_apply_over_the_users(tmp_path):
    """Claude Code reads a project's settings over the user's, and the project's local file over both."""
    kiln, ledger = tmp_path / "kiln", tmp_path / "ledger"
    kiln.mkdir(), ledger.mkdir()
    record_plugin(tmp_path)
    make_index(tmp_path)
    env = env_for(tmp_path)
    switched_off = switch_in_claude_code(tmp_path, False, project=kiln)          # the project opts out
    assert cs.find_plugin(env).state == "found" and cs.find_plugin(env, ledger).state == "found"
    plugin = cs.find_plugin(env, kiln)
    assert (plugin.state, plugin.where) == ("disabled", str(switched_off))
    outcome = cs.search("kiln shelves", limit=2, env=env, run=must_not_run, project=kiln)
    assert outcome.skipped == "disabled"
    switch_in_claude_code(tmp_path, True, project=kiln, name="settings.local.json")    # her own file for it wins
    assert cs.find_plugin(env, kiln).state == "found"
    switch_in_claude_code(tmp_path, False)                                       # off for her, on for this project
    assert cs.find_plugin(env, ledger).state == "disabled" and cs.find_plugin(env, kiln).state == "found"
    assert cs.settings_files(env, kiln) == [kiln / ".claude" / "settings.local.json", kiln / ".claude" / "settings.json",
                                            tmp_path / ".claude" / "settings.json"]


@pytest.mark.parametrize("settings", [
    None, "{}", '{"enabledPlugins": {}}',
    '{"enabledPlugins": {"episodic-memory@superpowers-marketplace": true}}',
    '{"enabledPlugins": {"another-plugin@superpowers-marketplace": false}}',
])
def test_settings_that_do_not_switch_it_off_leave_it_on(tmp_path, settings):
    record_plugin(tmp_path)
    if settings is not None:
        (tmp_path / ".claude" / "settings.json").write_text(settings)
    assert cs.find_plugin(env_for(tmp_path)).state == "found"


@pytest.mark.parametrize("settings,why", [
    ("not json", "not valid JSON"), ("", "not valid JSON"), ("[]", "does not hold a JSON object"),
    ('{"enabledPlugins": {"other": false}, "enabledPlugins": {}}', "same key twice"),
    ('{"other": {"nested": 1, "nested": 2}}', "same key twice"),
    ('{"enabledPlugins": null}', "enabledPlugins is not in a shape Sill knows"),
    ('{"enabledPlugins": {"other": 1}}', "enabledPlugins is not in a shape Sill knows"),
    ('{"other": NaN}', "not valid JSON"),
    ('{"enabledPlugins": []}', "enabledPlugins is not in a shape Sill knows"),
    ('{"enabledPlugins": {"episodic-memory@superpowers-marketplace": "false"}}', "enabledPlugins is not in a shape Sill knows"),
    ('{"enabledPlugins": {"episodic-memory@superpowers-marketplace": null}}', "enabledPlugins is not in a shape Sill knows"),
])
def test_settings_that_cannot_be_read_for_certain_leave_the_search_off(tmp_path, settings, why):
    """The file may be the one that switches the plugin off. Nothing is guessed from it."""
    record_plugin(tmp_path)
    make_index(tmp_path)
    path = tmp_path / ".claude" / "settings.json"
    path.write_text(settings)
    plugin = cs.find_plugin(env_for(tmp_path))
    assert (plugin.state, plugin.where) == ("unreadable", str(path)) and why in cs.why_words(plugin.why)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run)
    assert (outcome.skipped, outcome.fault) == ("unreadable", "")
    report, works = check.build_report(env_for(tmp_path), fallback_dirs=())
    said = lines_of(report)
    assert not works and f"Plugin:      CANNOT TELL: {path} is there and could not be read for certain" in said
    assert why in said and "Search:      not tried: there is no plugin command to ask" in said


@pytest.mark.parametrize("payload", [{}, {"turn_id": "turn-1"}], ids=["claude", "codex"])
def test_neither_client_sends_a_prompt_through_ambiguous_settings(prompt_hook, monkeypatch, tmp_path, payload):
    project = tmp_path / "kiln"
    record_plugin(tmp_path)
    make_index(tmp_path)
    settings = switch_in_claude_code(tmp_path, False)
    settings.write_text(settings.read_text().rstrip()[:-1] + ', "enabledPlugins": {}}')
    hook = hook_in(prompt_hook, monkeypatch, tmp_path, cwd=str(project), **payload)
    runner = answering(NONE_FOUND)
    monkeypatch.setattr(cs, "run_stopping_all", runner)
    for override in (False, True):
        if override:
            switch_in_claude_code(tmp_path, True, project=project)
        assert hook.search_episodic_memory(PROMPT) == []
        assert not runner.calls and hook.conversation_fault is None
        assert cs.find_plugin(env_for(tmp_path), project).where == str(settings)


def test_a_relative_install_path_is_never_resolved_from_the_hooks_folder(tmp_path, monkeypatch):
    root = record_plugin(tmp_path)
    listing = cs.installed_plugins_file(env_for(tmp_path))
    listing.write_text(listing.read_text().replace(str(root), str(root.relative_to(tmp_path))))
    make_index(tmp_path)
    for folder in (tmp_path, root):
        monkeypatch.chdir(folder)
        runner = answering(NONE_FOUND)
        report, works = check.build_report(env_for(tmp_path), run=runner)
        assert not works and not runner.calls
        assert f"CANNOT TELL: {listing}" in lines_of(report)
        assert "installPath is not a full path" in lines_of(report)


@pytest.mark.skipif(not NOT_ROOT, reason="root reads a file whatever its mode")
def test_settings_this_user_may_not_read_leave_the_search_off(tmp_path):
    record_plugin(tmp_path)
    make_index(tmp_path)
    settings = switch_in_claude_code(tmp_path, False)
    settings.chmod(0)
    try:
        plugin = cs.find_plugin(env_for(tmp_path))
        assert (plugin.state, cs.why_words(plugin.why)) == ("unreadable", "permission denied")
        assert cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run).skipped == "unreadable"
        report, works = check.build_report(env_for(tmp_path), fallback_dirs=())
        assert not works and "To mend it: give this user the right to read that file." in lines_of(report)
    finally:
        settings.chmod(0o644)


@pytest.mark.parametrize("listing", [
    "", "not json", "{", "[]", '{"plugins": []}',
    '{"plugins": {"episodic-memory@superpowers-marketplace": "1.6.0"}}',
    '{"plugins": {"episodic-memory@superpowers-marketplace": [{"scope": "user"}]}}',                         # no folder
    '{"plugins": {"episodic-memory@superpowers-marketplace": [{"installPath": "/x"}]}}',                     # no scope
    '{"plugins": {"episodic-memory@superpowers-marketplace": [{"scope": "galaxy", "installPath": "/x"}]}}',  # not one Sill knows
    '{"plugins": {"episodic-memory@superpowers-marketplace": [{"scope": "project", "installPath": "/x"}]}}',  # for which project?
])
def test_a_record_that_cannot_be_read_for_certain_leaves_the_search_off(tmp_path, listing):
    path = tmp_path / ".claude" / "plugins" / "installed_plugins.json"
    path.parent.mkdir(parents=True)
    path.write_text(listing)
    make_index(tmp_path)
    plugin = cs.find_plugin(env_for(tmp_path))
    assert (plugin.state, plugin.where) == ("unreadable", str(path))
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run)
    assert (outcome.skipped, outcome.fault) == ("unreadable", "")
    report, works = check.build_report(env_for(tmp_path), fallback_dirs=())
    assert not works and f"Plugin:      CANNOT TELL: {path} is there and could not be read for certain" in lines_of(report)
    assert "not installed" not in lines_of(report)


def test_the_earlier_format_of_the_record_is_an_install_for_everyone(tmp_path):
    root = record_plugin(tmp_path)
    listing = tmp_path / ".claude" / "plugins" / "installed_plugins.json"
    listing.write_text(json.dumps({"version": 1, "plugins": {cs.MARKETPLACE_KEY: {"installPath": str(root), "version": "1.2.0"}}}))
    plugin = cs.find_plugin(env_for(tmp_path), tmp_path / "anywhere")
    assert (plugin.state, plugin.scope, plugin.version) == ("found", "user", "1.2.0")


def test_the_setting_uses_a_plugin_that_claude_code_has_switched_off(tmp_path):
    """She named it outright, so it is used."""
    root = record_plugin(tmp_path)
    make_index(tmp_path)
    switch_in_claude_code(tmp_path, False)
    run = answering(VECTOR)
    outcome = cs.search("kiln shelves", limit=2, run=run,
                        env=env_for(tmp_path, SILL_EPISODIC_MEMORY_PATH=str(root)))
    assert run.calls and not outcome.skipped and not outcome.fault


def test_of_two_installs_the_one_that_is_switched_on_is_used(tmp_path):
    record_plugin(tmp_path, "1.7.0", updated="2026-12-20T00:00:00Z")          # the newer one, and switched off
    other = record_plugin(tmp_path, "1.6.0", key="episodic-memory@another-marketplace", updated="2026-11-01T00:00:00Z")
    switch_in_claude_code(tmp_path, False)
    plugin = cs.find_plugin(env_for(tmp_path))
    assert (plugin.state, plugin.key, plugin.root) == ("found", "episodic-memory@another-marketplace", other)


def test_the_hook_makes_no_search_with_a_plugin_switched_off_and_says_nothing(prompt_hook, monkeypatch, tmp_path):
    record_plugin(tmp_path)
    make_index(tmp_path)
    switch_in_claude_code(tmp_path, False)
    hook = hook_in(prompt_hook, monkeypatch, tmp_path)
    monkeypatch.setattr(cs, "run_stopping_all", must_not_run)
    assert hook.search_episodic_memory(PROMPT) == [] and hook.conversation_fault is None
    assert hook.conversation_search_note("a-session") == ("", "")


def test_the_hook_keeps_to_the_project_its_client_was_started_in(prompt_hook, monkeypatch, tmp_path):
    """Claude Code names the project in CLAUDE_PROJECT_DIR; Codex sends only the folder it is in."""
    kiln, ledger = tmp_path / "kiln", tmp_path / "ledger"
    kiln.mkdir(), ledger.mkdir()
    record_plugin(tmp_path, scope="project", project=kiln)
    make_index(tmp_path)
    asked = []

    def run(command, **kwargs):
        asked.append(command)
        return types.SimpleNamespace(returncode=0, stdout=THREE, stderr="")

    hook = hook_in(prompt_hook, monkeypatch, tmp_path, cwd=str(ledger))
    monkeypatch.setattr(cs, "run_stopping_all", run)
    assert hook.search_episodic_memory(PROMPT) == [] and not asked          # another project's plugin
    assert hook.conversation_fault is None and "installed for another project only" in hook.LOG_FILE.read_text()
    hook.input_data["cwd"] = str(kiln)
    assert len(hook.search_episodic_memory(PROMPT)) == 2 and len(asked) == 1
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(kiln))                      # started in kiln, now working in ledger
    hook.input_data["cwd"] = str(ledger)
    assert len(hook.search_episodic_memory(PROMPT)) == 2 and len(asked) == 2
    # a Codex session that inherited Claude Code's project folder is not in that project
    hook.input_data.update(turn_id="turn-1", cwd=str(ledger))
    assert hook.search_episodic_memory(PROMPT) == [] and len(asked) == 2


# ---------------------------------------------------------------------------
# Her index is hers: found by the plugin's own order, and never created
# ---------------------------------------------------------------------------

def test_the_index_is_looked_for_where_the_plugin_keeps_it(tmp_path):
    home = env_for(tmp_path)
    default = tmp_path / ".config" / "superpowers" / "conversation-index" / "db.sqlite"
    assert cs.index_path(home) == default
    assert cs.index_path({**home, "XDG_CONFIG_HOME": "/x"}) == Path("/x/superpowers/conversation-index/db.sqlite")
    assert cs.index_path({**home, "XDG_CONFIG_HOME": "/x", "PERSONAL_SUPERPOWERS_DIR": "/p"}) \
        == Path("/p/conversation-index/db.sqlite")
    assert cs.index_path({**home, "PERSONAL_SUPERPOWERS_DIR": "/p", "EPISODIC_MEMORY_CONFIG_DIR": "/e"}) \
        == Path("/e/conversation-index/db.sqlite")
    assert cs.index_path({**home, "EPISODIC_MEMORY_CONFIG_DIR": "/e", "EPISODIC_MEMORY_DB_PATH": "/d/i.sqlite"}) \
        == Path("/d/i.sqlite")
    assert cs.sync_log_path({**home, "XDG_CONFIG_HOME": "/x"}) == Path("/x/superpowers/logs/episodic-memory.log")


def test_no_search_is_made_where_there_is_no_index_and_none_is_created(tmp_path):
    """The plugin's search creates an index where it finds none. Sill does not cause that."""
    record_plugin(tmp_path)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run)
    assert (outcome.skipped, outcome.fault) == ("no-index", "")
    assert not (tmp_path / ".config").exists()


def test_an_empty_file_is_not_an_index(tmp_path):
    """The plugin's search would write its tables into it, and that would be an index of Sill's making."""
    root = record_plugin(tmp_path)
    index = tmp_path / ".config" / "superpowers" / "conversation-index" / "db.sqlite"
    index.parent.mkdir(parents=True)
    index.touch()
    assert not cs.has_index(env_for(tmp_path)) and cs.index_state(env_for(tmp_path)) == ("none", "empty")
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run)
    assert (outcome.skipped, outcome.fault) == ("no-index", "")
    assert index.stat().st_size == 0
    standing_in(root, VECTOR)
    report, works = check_in(tmp_path)
    assert not works and "Index:       NONE at" in lines_of(report) and "a file is there with nothing in it" in lines_of(report)
    assert "Search:      not tried: there is no index" in lines_of(report) and index.stat().st_size == 0


def test_the_plugin_finds_its_folder_by_its_own_settings_and_sill_sets_none_of_them(tmp_path):
    """The plugin reads all three by itself, in the order config_dir() follows to find the index."""
    record_plugin(tmp_path)
    make_index(tmp_path)
    run = answering(NONE_FOUND)
    cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=run)
    given = run.calls[0][1]["env"]
    assert "EPISODIC_MEMORY_CONFIG_DIR" not in given
    assert "EPISODIC_MEMORY_READONLY" not in given       # the plugin never read it: it protected nothing

    base = env_for(tmp_path)
    folder_settings = ("EPISODIC_MEMORY_CONFIG_DIR", "PERSONAL_SUPERPOWERS_DIR", "XDG_CONFIG_HOME")
    for set_by_her in ({}, {"XDG_CONFIG_HOME": "/x"}, {"PERSONAL_SUPERPOWERS_DIR": "/p"},
                       {"PERSONAL_SUPERPOWERS_DIR": "/p", "EPISODIC_MEMORY_CONFIG_DIR": "/e"}):
        child = cs.child_env({**base, **set_by_her})
        assert {name: child[name] for name in folder_settings if name in child} == set_by_her
    assert "EPISODIC_MEMORY_SUMMARIZER_GUARD" not in cs.child_env({**base, "EPISODIC_MEMORY_SUMMARIZER_GUARD": "1"})


# ---------------------------------------------------------------------------
# An index, or a folder on the way to it, that cannot be read
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not NOT_ROOT, reason="root enters a folder whatever its mode")
def test_an_index_whose_folder_may_not_be_entered_is_a_fault_that_is_said(prompt_hook, monkeypatch, tmp_path):
    """Whether there is an index is then not known. That is not "no index yet"."""
    root = record_plugin(tmp_path)
    standing_in(root, NONE_FOUND)
    index = make_index(tmp_path)
    index.parent.chmod(0)
    try:
        assert cs.index_state(env_for(tmp_path)) == ("unreadable", "EACCES") and not cs.has_index(env_for(tmp_path))
        outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run)
        assert (outcome.fault, outcome.skipped, outcome.detail) == ("index", "", str(index))
        assert cs.fault_reason(outcome) == f"the plugin's index could not be read ({index}: permission denied)"

        report, works = check_in(tmp_path)                         # it does not raise
        said = lines_of(report)
        assert not works and f"Index:       CANNOT BE READ at {index} (permission denied)" in said
        assert "To mend it: give this user the right to read that file and to enter each folder on the way" in said
        assert "Search:      not tried: the index could not be read" in said

        hook = hook_in(prompt_hook, monkeypatch, tmp_path)
        monkeypatch.setattr(cs, "run_stopping_all", must_not_run)
        assert hook.search_episodic_memory(PROMPT) == []
        block, line = hook.conversation_search_note("a-session")
        assert line.startswith("[sill] Conversation search could not run: the plugin's index could not be read (")
        assert "[CONVERSATION SEARCH UNAVAILABLE]" in block
        record, = cs.read_hook_records(prompt_hook.log_dir)
        assert (record["fault"], record["why"], record["detail"]) == ("index", "EACCES", str(index))
    finally:
        index.parent.chmod(0o755)
    report, works = check.build_report(env_for(tmp_path, SILL_LOG_DIR=str(prompt_hook.log_dir)), fallback_dirs=())
    assert "To mend it: give this user the right to read that file" in lines_of(report).split("Plugin:")[0]


def test_the_check_does_not_raise_over_a_path_the_system_will_not_take(tmp_path):
    root = record_plugin(tmp_path)
    standing_in(root, NONE_FOUND)
    for path, why in ((tmp_path / ("x" * 300) / "db.sqlite", "file name too long"),
                      (tmp_path, "it is not a file")):
        report, works = check_in(tmp_path, EPISODIC_MEMORY_DB_PATH=str(path))
        assert not works and f"Index:       CANNOT BE READ at {cs.one_line(path)} ({why})" in lines_of(report)
        outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path, EPISODIC_MEMORY_DB_PATH=str(path)),
                            run=must_not_run)
        assert outcome.fault == "index" and "\n" not in cs.fault_reason(outcome)


def test_the_check_says_what_it_could_not_work_out_and_goes_on(her_terminal, monkeypatch, capsys):
    a_working_home(her_terminal)

    def broken(*args, **kwargs):
        raise PermissionError(13, "Permission denied: a path with Dear Maud in it")

    monkeypatch.setattr(check, "newest_transcript", broken)
    report, works = check_in(her_terminal)
    said = lines_of(report)
    assert not works and "Maud" not in said
    assert "Claude Code: COULD NOT BE WORKED OUT: the check itself met an error here (PermissionError)" in said
    assert "Search:      a search for a nonsense phrase ran and was read" in said       # the rest is still said
    monkeypatch.setattr(check, "build_report", broken)
    assert sill_cli.main(["conversations", "check"]) == 1
    captured = capsys.readouterr()
    assert "the check itself failed (PermissionError)" in captured.err and "Maud" not in captured.err + captured.out


def test_no_index_where_the_log_has_a_finished_sync_is_not_called_never_synced(tmp_path):
    root = a_working_home(tmp_path)
    standing_in(root, NONE_FOUND)
    (tmp_path / ".config" / "superpowers" / "conversation-index" / "db.sqlite").unlink()
    said = lines_of(check_in(tmp_path)[0])
    assert "has not synced" not in said and "Index:       NONE at" in said
    assert "The log has a sync that finished, and there is no index at the path above." in said


# ---------------------------------------------------------------------------
# Reading the plugin's answer (fixture: what 1.6.0 prints)
# ---------------------------------------------------------------------------

def test_the_quoted_line_is_the_snippet_never_the_summary_line():
    answer = cs.read_answer(VECTOR)
    first, second = answer.results
    assert first == cs.Result(project="-home-robin-kiln", date="2026-11-14", match=83, snippet=GLAZE,
                              start=41, end=44, path=KILN_FILE)
    assert "settled a firing schedule" not in first.snippet
    # no summary line at all, and the quoted line cut by the plugin at 200 characters
    assert (second.project, second.date, second.match) == ("ledger", "2026-12-02", 74)
    assert second.snippet.startswith("Before I forget: the kiln shelf cracked") and second.snippet.endswith("...")
    assert (second.start, second.end) == (7, 9) and second.path.endswith(f"{LEDGER_ID}.jsonl")
    # The third has a summary that is itself in quotation marks, and then her line. Two lines begin a
    # quotation, and this reader cannot tell for certain which is hers: it is left out, not guessed at.
    assert answer.unread == 1 and cs.parse_results(VECTOR) == [first, second]
    assert all("summary happened to be" not in result.snippet for result in answer.results)


def test_a_text_only_result_has_no_match_figure():
    result, = cs.parse_results(TEXT_ONLY)
    assert result.match is None and result.snippet == GLAZE and (result.start, result.end) == (41, 44)


def test_the_plugins_own_nothing_found_is_an_empty_answer():
    assert cs.parse_results(NONE_FOUND) == [] and cs.read_answer(NONE_FOUND) == cs.Answer([])
    assert cs.parse_results("Loading embedding model (first run may take time)...\n" + NONE_FOUND) == []
    assert cs.parse_results("\n" + NONE_FOUND + "\n\n") == []


HEADER = "1. [-home-robin-kiln, 2026-11-14] - 83% match"
WHERE = f"   Lines 1-2 in {KILN_FILE} (1KB, 2 lines)"


@pytest.mark.parametrize("stdout", [
    "", "\n\n", "Segmentation fault", '{"results": []}',
    "Found 1 relevant conversation:\n\n",                                      # a count and no result
    f"Found 1 relevant conversation:\n\n{HEADER}\n{WHERE}\n",                  # a result with no quoted line: none read
    "1. [-home-robin-kiln, 14 November] - 83% match\n   \"a question\"\n",     # a header this reader does not know
    f'{HEADER}\n   "a question that is long enough to be shown to anyone"\n{WHERE}\n',      # no count line before it
    f'Found 2 relevant conversations:\n\n{HEADER}\n   "a question that is long enough"\n{WHERE}\n',   # one short of its count
    f'Found 1 relevant conversation:\n\n2. {HEADER[3:]}\n   "a question that is long enough"\n{WHERE}\n',  # numbered from 2
    f'Found 1 relevant conversation:\nsomething else\n{HEADER}\n   "a question that is long enough"\n{WHERE}\n',
    "Search failed!\nNo results found.\n",                                     # the empty answer beside something else
    "No results found.\nbut see the log\n",
    "No results found. Try other words.\n",
])
def test_an_answer_that_cannot_be_read_is_not_an_empty_answer(stdout):
    assert cs.parse_results(stdout) is None


def test_a_project_name_with_brackets_and_commas_is_read_whole():
    result, = cs.parse_results(printed(one(91, "where is the ledger kept now", project="notes [old], drafts",
                                           date="2026-09-09")))
    assert (result.project, result.date, result.match) == ("notes [old], drafts", "2026-09-09", 91)
    assert result.path == f"{ARCHIVE}/notes [old], drafts/b1d6f0a2-5c3e-4a7b-9d8c-2e1f0a9b8c7d.jsonl"


def test_a_result_is_read_with_or_without_its_tools_line():
    """The plugin prints which tools the assistant used in an exchange, when it used any."""
    tools = "   Tools: Read(2), mcp__sill__recall(1), Bash(14)"
    with_tools = one(90, GLAZE, summary="They went over the firing log together.")
    with_tools.insert(-1, tools)
    result, = cs.parse_results(printed(with_tools))
    assert result.snippet == GLAZE and result.path.startswith(ARCHIVE) and (result.start, result.end) == (3, 4)
    assert cs.parse_results(printed(one(90, GLAZE)))[0].snippet == GLAZE
    # only the one line the plugin prints there is taken for it, and only in its place
    for line in ("   Tools: none", "   Tools:", "   Tools used: Read(2)", "   Tools: Read(2) and more", "   Notes: Read(2)"):
        odd = one(90, GLAZE)
        odd.insert(-1, line)
        assert cs.read_answer(printed(odd)) == cs.Answer([], 1), line
    twice = one(90, GLAZE)
    twice[-1:-1] = [tools, tools]
    assert cs.read_answer(printed(twice)) == cs.Answer([], 1)
    first = one(90, GLAZE)
    first.insert(1, tools)                                  # before her line, where a summary goes: not used, not hers
    assert cs.parse_results(printed(first))[0].snippet == GLAZE


def test_her_line_is_one_line():
    """The plugin makes every line break in what she typed a space. A quotation over two lines is not its shape."""
    broken = one(90, "Two things about the glaze firing.\nFirst, did we ever write down the soak?")
    assert cs.read_answer(printed(broken)) == cs.Answer([], 1)


@pytest.mark.parametrize("notice", [
    "Loading embedding model (first run may take time)...\n",
    "Migrating schema: adding harness column...\nMigration complete.\n",
    "Migrating tool_calls to ON DELETE CASCADE schema...\n  Removing 3 orphaned tool_calls row(s)\n"
    "  tool_calls migration complete.\n",
])
def test_the_plugins_own_notices_may_stand_before_its_answer(notice):
    """Opening an index made by an older version, the plugin says that it is bringing it up to date."""
    assert cs.parse_results(notice + NONE_FOUND) == []
    assert len(cs.parse_results(notice + "\n" + THREE)) == 3
    assert cs.parse_results(NONE_FOUND + notice) is None            # before it, not after
    assert cs.parse_results(notice) is None                          # and a notice is not an answer


SUMMARY_IN_QUOTES = '   "A plain note in quotation marks that a summary happened to be."'
HERS = f'   "{BELT}"'
ITS_FILE = f"   Lines 3-4 in {ARCHIVE}/-home-robin-kiln/a90b4d77-1c2e-4f38-8b05-6d3e7f1a2c94.jsonl (0.9KB, 4 lines)"


def damaged(*body):
    return printed(["[-home-robin-kiln, 2026-10-30] - 94% match", *body])


@pytest.mark.parametrize("body,read", [
    ([SUMMARY_IN_QUOTES, HERS, ITS_FILE], None),                                   # two lines begin a quotation
    ([SUMMARY_IN_QUOTES, HERS[:30], HERS[30:], ITS_FILE], None),                   # the same, her line broken in two
    (["   A summary.", HERS[:30], HERS[30:], ITS_FILE], None),                     # her line broken in two
    (["   A summary.", "", HERS, "   Tools: Read(2)", ITS_FILE], BELT),            # with the line for the tools used
    (["   A summary.", "over two lines.", HERS, ITS_FILE], BELT),                  # a summary of two lines
    (["   A summary.", HERS], None),                                               # no `Lines` line
    (["   A summary.", HERS, ITS_FILE.replace("0.9KB", "0.9MB")], BELT),           # another unit of size is still a size
    (["   A summary.", HERS, ITS_FILE.replace("0.9KB", "large")], None),           # not a size
    (["   A summary.", HERS, ITS_FILE.replace("Lines 3-4", "Lines 9-4")], None),   # lines that run backwards
    (["   A summary.", HERS, ITS_FILE.replace(" in /", " in ")], None),            # not a path from the root
    (["   A summary.", HERS.rstrip('"'), ITS_FILE], None),                         # a quotation that never closes
    (["   A summary.", ITS_FILE], None),                                           # no quoted line at all
    ([ITS_FILE], None),
    ([HERS, ITS_FILE, "   and a line after it"], None),                            # something after the `Lines` line
])
def test_a_result_that_does_not_have_the_shape_is_left_out_and_never_read_another_way(body, read):
    answer = cs.read_answer(damaged(*body))
    if read is None:
        assert answer == cs.Answer([], 1) and cs.parse_results(damaged(*body)) is None
    else:
        result, = answer.results
        assert result.snippet == read and result.path.endswith("a90b4d77-1c2e-4f38-8b05-6d3e7f1a2c94.jsonl")
    # whatever it was, the summary is never what is shown
    shown, _ = cs.select(answer.results, limit=5, floor=0)
    assert all("summary" not in item["content"] for item in shown)


def test_a_result_without_its_file_cannot_pass_for_an_earlier_conversation():
    """The file's name is what tells the conversation in progress from an earlier one."""
    own = "a90b4d77-1c2e-4f38-8b05-6d3e7f1a2c94"
    for body in (["   A summary.", HERS], ["   A summary.", HERS, ITS_FILE.replace("0.9KB", "large")]):
        answer = cs.read_answer(damaged(*body))
        assert answer.results == [] and cs.select(answer.results, limit=5, floor=0, session_ids=(own,))[0] == []
    # with another unit of size the line is still read, so the file is known and the result is left out as her own
    answer = cs.read_answer(damaged("   A summary.", HERS, ITS_FILE.replace("0.9KB", "0.9MB")))
    assert cs.select(answer.results, limit=5, floor=0, session_ids=(own,)) == ([], {"this-conversation": 1})


def test_one_result_that_cannot_be_read_does_not_take_the_others_with_it():
    answer = cs.read_answer(printed(one(83, GLAZE), ["[ledger, 2026-12-02] - 74% match", SUMMARY_IN_QUOTES, HERS, ITS_FILE],
                                    one(72, SHELF, "c0ffee00-1111-4222-8333-444455556666")))
    assert [result.match for result in answer.results] == [83, 72] and answer.unread == 1


def test_what_no_reader_of_the_printed_answer_can_tell():
    """A result printed with a summary in quotation marks and no line of hers at all is, letter for
    letter, a result with no summary. Version 1.6.0 prints her line for every result. This pins what
    the reader does if a plugin ever prints otherwise, so that nobody takes the case for covered."""
    result, = cs.parse_results(damaged(SUMMARY_IN_QUOTES, ITS_FILE))
    assert result.snippet == SUMMARY_IN_QUOTES[4:-1]
    assert damaged(SUMMARY_IN_QUOTES, ITS_FILE) == damaged(f'   "{result.snippet}"', ITS_FILE)     # the same text


def test_a_quoted_line_that_is_the_conversations_own_summary_is_not_shown(tmp_path):
    """The one place outside the printed answer that can tell: the summary the plugin keeps on file."""
    record_plugin(tmp_path)
    make_index(tmp_path)
    archive = tmp_path / "archive" / "-home-robin-kiln"
    archive.mkdir(parents=True)
    kept = archive / "a90b4d77-1c2e-4f38-8b05-6d3e7f1a2c94-summary.txt"
    where = f"   Lines 3-4 in {archive}/a90b4d77-1c2e-4f38-8b05-6d3e7f1a2c94.jsonl (0.9KB, 4 lines)"
    summary = SUMMARY_IN_QUOTES.strip()
    only_the_summary = damaged(SUMMARY_IN_QUOTES, where)             # her line is not there at all
    search = lambda stdout: cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=answering(stdout))

    assert [result.snippet for result in search(only_the_summary).results] == [summary[1:-1]]    # nothing on file to go by
    kept.write_text(summary + "\n")
    outcome = search(only_the_summary)
    assert (outcome.results, outcome.fault, outcome.detail) == ([], "unparsable", "1 of 1")
    outcome = search(printed(one(83, GLAZE), ["[-home-robin-kiln, 2026-10-30] - 94% match", SUMMARY_IN_QUOTES, where]))
    assert [result.snippet for result in outcome.results] == [GLAZE] and outcome.unread == 1
    # her own line beside that summary is hers, and is shown
    kept.write_text("They looked for the invoice for the pottery wheel belt.\n")
    assert search(damaged("   They looked for the invoice for the pottery wheel belt.", HERS, where)).results[0].snippet == BELT
    assert search(only_the_summary).results[0].snippet == summary[1:-1]          # not that conversation's summary
    kept.write_text(summary + "\n" + "x" * cs.MAX_SUMMARY_BYTES)                 # far too long to be one it prints
    assert len(search(only_the_summary).results) == 1


# ---------------------------------------------------------------------------
# Which results are shown
# ---------------------------------------------------------------------------

def result(match=80, snippet="Which supplier did we pick for the kiln shelves in the end?",
           path="/archive/proj/aaaaaaaa-0000-4000-8000-000000000001.jsonl", start=1, end=2, date="2026-12-01"):
    return cs.Result(project="proj", date=date, match=match, snippet=snippet, start=start, end=end, path=path)


def test_a_match_under_the_floor_is_left_out():
    chosen, dropped = cs.select(cs.parse_results(THREE), limit=5)
    assert [item["match"] for item in chosen] == [83, 74] and dropped == {"under-floor": 1}
    assert cs.DEFAULT_FLOOR == 70
    chosen, _ = cs.select(cs.parse_results(THREE), limit=5, floor=80)
    assert [item["match"] for item in chosen] == [83]
    chosen, _ = cs.select(cs.parse_results(THREE), limit=5, floor=0)
    assert len(chosen) == 3


def test_a_match_at_the_floor_is_shown():
    rows = [result(70), result(69, snippet="Did the second glaze test come out of the kiln crazed or clear?",
                               path="/archive/proj/b.jsonl")]
    assert [item["match"] for item in cs.select(rows, limit=5)[0]] == [70]
    assert [item["match"] for item in cs.select(rows, limit=5, floor=69)[0]] == [70, 69]
    assert cs.select(rows, limit=5, floor=71) == ([], {"under-floor": 2})


def test_a_result_with_no_match_figure_cannot_clear_a_floor():
    assert cs.select(cs.parse_results(TEXT_ONLY), limit=5) == ([], {"under-floor": 1})
    chosen, _ = cs.select(cs.parse_results(TEXT_ONLY), limit=5, floor=0)
    assert chosen == [{"content": GLAZE, "date": "2026-11-14", "path": KILN_FILE, "start": 41, "end": 44}]


def test_the_model_is_given_the_date_and_where_the_exchange_is():
    (item, *_), _ = cs.select(cs.parse_results(VECTOR), limit=5)
    assert item == {"content": GLAZE, "date": "2026-11-14", "match": 83, "path": KILN_FILE, "start": 41, "end": 44}


@pytest.mark.parametrize("session_ids,transcript", [
    ((KILN_ID,), ""),                                                          # Claude Code: the file is named for it
    ((), f"/home/robin/.claude/projects/-home-robin-kiln/{KILN_ID}.jsonl"),
    ((None, LEDGER_ID), ""),                                                   # Codex: the name ends with it
])
def test_the_conversation_in_progress_is_left_out(session_ids, transcript):
    chosen, dropped = cs.select(cs.parse_results(THREE), limit=5, floor=0,
                                session_ids=session_ids, transcript_path=transcript)
    assert dropped == {"this-conversation": 1} and len(chosen) == 2
    assert all(name not in item["path"] for item in chosen for name in session_ids if name)


def test_which_file_is_the_conversation_in_progress():
    own = cs.own_conversation
    assert own(KILN_FILE, [KILN_ID]) and own(KILN_FILE, [], f"/anywhere/{KILN_ID}.jsonl")
    assert own(f"{ARCHIVE}/2026/12/02/rollout-2026-12-02T09-15-00-{LEDGER_ID}.jsonl", [LEDGER_ID])
    assert own(f"{ARCHIVE}/proj/{KILN_ID}/subagents/agent-7.jsonl", [KILN_ID])     # a folder named for the session
    # a short id counts when the file is named for it exactly
    assert own(f"{ARCHIVE}/proj/s1.jsonl", ["s1"]) and not own(f"{ARCHIVE}/proj/s12.jsonl", ["s1"])
    # part of a name does not count, and neither does an id somewhere else in the path
    assert not own(KILN_FILE, [KILN_ID[:18]]) and not own(KILN_FILE, ["robin"]) and not own(KILN_FILE, ["-home-rob"])
    assert not own(f"{ARCHIVE}/proj/x{KILN_ID}.jsonl", [KILN_ID]) and not own(f"{ARCHIVE}/proj/{KILN_ID}x.jsonl", [KILN_ID])
    assert not own(f"{ARCHIVE}/notes-about-{KILN_ID}-here/other.jsonl", [KILN_ID])
    assert not own(f"{ARCHIVE}/proj/rollout-x-s1.jsonl", ["s1"])                    # too short to be known by an ending
    assert not own(KILN_FILE, [None, "", 7]) and not own("", [KILN_ID])


def test_a_short_session_id_cannot_match_by_accident():
    chosen, dropped = cs.select([result()], limit=5, session_ids=("a", "proj", ""))
    assert len(chosen) == 1 and not dropped


def test_repeats_short_snippets_and_the_limit():
    rows = [result(90), result(88),                                   # the same exchange twice
            result(86, path="/archive/proj/b.jsonl"),                 # the same words from another file
            result(84, snippet="ok then", path="/archive/proj/c.jsonl"),
            result(82, snippet="Did the second glaze test come out of the kiln crazed or clear?", path="/archive/proj/d.jsonl"),
            result(80, snippet="How many cones did we order for the January firings, and of which number?", path="/archive/proj/e.jsonl")]
    chosen, dropped = cs.select(rows, limit=2)
    assert [item["match"] for item in chosen] == [90, 82]
    assert dropped == {"repeat": 2, "short": 1, "over-limit": 1}


# ---------------------------------------------------------------------------
# A search that runs, and the ways it cannot
# ---------------------------------------------------------------------------

def test_a_search_asks_the_recorded_command_by_meaning_with_a_few_to_spare(tmp_path):
    root = record_plugin(tmp_path)
    make_index(tmp_path)
    run = answering(THREE)
    outcome = cs.search("which kiln shelves did we choose", limit=2, env=env_for(tmp_path), run=run, timeout=9)
    (command, kwargs), = run.calls
    # three more than will be shown: two, here, so five
    assert command == [str(root / "cli" / "episodic-memory"), "search", "which kiln shelves did we choose",
                       "--limit", "5", "--vector", "--exclude-sidechains"]
    assert cs.SPARE_RESULTS == 3
    assert kwargs["timeout"] == 9 and kwargs["capture_output"] and kwargs["text"]
    assert (outcome.fault, outcome.skipped, len(outcome.results)) == ("", "", 3)


@pytest.mark.parametrize("version,asked", [("1.6.0", True), ("1.5.0", True), ("2.0.1", True), ("v1.10.0", True),
                                           ("1.4.9", False), ("0.9", False), ("", True), ("unknown", True)])
def test_only_peoples_conversations_are_asked_for_where_the_plugin_can_be_asked(tmp_path, version, asked):
    """From 1.5.0 the plugin's search takes in an assistant's conversations with its helpers, where the
    "user's message" is the assistant's. Before 1.5.0 it does not, and does not know the option."""
    root = record_plugin(tmp_path, "1.6.0")
    listing = tmp_path / ".claude" / "plugins" / "installed_plugins.json"
    listing.write_text(listing.read_text().replace('"version": "1.6.0"', f'"version": "{version}"'))
    make_index(tmp_path)
    run = answering(NONE_FOUND)
    cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=run)
    assert ("--exclude-sidechains" in run.calls[0][0]) is asked and run.calls[0][0][-1 - asked] == "--vector"


def test_node_off_the_path_is_looked_for_in_the_usual_places(tmp_path):
    record_plugin(tmp_path, first_line="#!/usr/bin/env node\n")
    make_index(tmp_path)
    usual = tmp_path / "usual" / "bin"
    usual.mkdir(parents=True)
    (usual / "node").write_text("#!/bin/sh\n")
    (usual / "node").chmod(0o755)
    run = answering(NONE_FOUND)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=run, fallback_dirs=(str(usual),))
    assert not outcome.fault
    assert run.calls[0][1]["env"]["PATH"].split(os.pathsep) == ["/nowhere", str(usual)]


def test_no_node_anywhere_is_a_fault_and_nothing_is_started(tmp_path):
    record_plugin(tmp_path, first_line="#!/usr/bin/env node\n")
    make_index(tmp_path)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run, fallback_dirs=())
    assert outcome.fault == "node" and "`node` is not on the PATH" in cs.fault_reason(outcome)


def timing_out(command, **kwargs):
    raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 30))


def crashing(command, **kwargs):
    raise OSError(8, f"Exec format error: {command}")


@pytest.mark.parametrize("run,fault", [
    (timing_out, "timeout"),
    (answering("", 1, f"Error searching: no such table for '{SECRET}'"), "exit"),
    (answering("", 127, "env: node: No such file or directory"), "exit"),
    (answering(""), "unparsable"),
    (answering(f"Results for {SECRET}: none that this reader knows how to read"), "unparsable"),
    (answering(NONE_FOUND, 0, f"Error searching: could not rank '{SECRET}'\n"), "complaint"),
    (crashing, "error"),
])
def test_each_way_a_search_cannot_run_is_named_without_the_message(tmp_path, run, fault):
    record_plugin(tmp_path)
    make_index(tmp_path)
    outcome = cs.search(SECRET, limit=2, env=env_for(tmp_path), run=run)
    assert outcome.fault == fault and outcome.results == [] and not outcome.skipped
    block, line = cs.fault_lines(outcome, "/tmp/the.log")
    for said in (block, line):
        assert "blue tin" not in said and "Maud" not in said
        assert "sill conversations check" in said and "\n" not in said
    assert block.startswith("[CONVERSATION SEARCH UNAVAILABLE]") and "/tmp/the.log" in block
    assert line.startswith("[sill] Conversation search could not run:")


# ---------------------------------------------------------------------------
# An answer that is not a list of results and not "nothing found"
# ---------------------------------------------------------------------------

NO_FIGURES = THREE.replace(" - 83% match", "").replace(" - 74% match", "").replace(" - 41% match", "")
LOCKED = "Error searching: SqliteError: database is locked\n"


@pytest.mark.parametrize("stdout,stderr,fault,reason", [
    ("Search failed!\nNo results found.\n", "", "unparsable", "the plugin's answer could not be read"),
    (NONE_FOUND, LOCKED, "complaint",
     "the plugin reported an error and gave no result: its index was in use by another program"),
    (NO_FIGURES, "", "unparsable", "none of the results in the plugin's answer could be read (3 of 3)"),
    (damaged(SUMMARY_IN_QUOTES, HERS, ITS_FILE), "", "unparsable",
     "none of the results in the plugin's answer could be read (1 of 1)"),
])
def test_a_failed_answer_is_a_failure_whatever_status_the_command_ended_with(tmp_path, stdout, stderr, fault, reason):
    root = record_plugin(tmp_path)
    make_index(tmp_path)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=answering(stdout, 0, stderr))
    assert (outcome.fault, outcome.results, cs.fault_reason(outcome)) == (fault, [], reason)
    standing_in(root, stdout, stderr=stderr)
    report, works = check_in(tmp_path)
    assert not works and f"Search:      FAILED: {reason}" in lines_of(report)
    assert "ran and was read" not in lines_of(report)


def test_an_error_beside_results_that_were_read_does_not_hide_them(tmp_path):
    record_plugin(tmp_path)
    make_index(tmp_path)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=answering(THREE, 0, LOCKED))
    assert (outcome.fault, len(outcome.results)) == ("", 3)


def test_a_failed_answer_does_not_mark_an_earlier_failure_as_past(recall_hook, tmp_path):
    recall_hook(prompt=PROMPT, episodes="this reader cannot read it")
    for failed in ("Search failed!\nNo results found.\n", NO_FIGURES):
        payload, calls = recall_hook(prompt=PROMPT, episodes=failed, payload={"session_id": f"another-{len(failed)}"})
        assert calls["episodes"] and "[CONVERSATION SEARCH UNAVAILABLE]" in context_of(payload)
        assert "CONVERSATION HISTORY" not in context_of(payload)
        assert not (tmp_path / "conversation-search-ran-claude-code.json").exists()
        record, = cs.read_hook_records(tmp_path)
        assert record["fault"] == "unparsable" and "later" not in record
    report, works = check.build_report(env_for(tmp_path, SILL_LOG_DIR=str(tmp_path)), fallback_dirs=())
    assert not works and report.hook_failed


# ---------------------------------------------------------------------------
# The prompt hook
# ---------------------------------------------------------------------------

def test_the_hook_gives_the_model_her_words_the_date_and_the_place(recall_hook):
    payload, calls = recall_hook(prompt=PROMPT, episodes=VECTOR)
    context = context_of(payload)
    assert calls["episodes"] == [5]                            # two to show, and three to spare
    assert "[CONVERSATION HISTORY]" in context
    assert f'  1. [past conversation, 2026-11-14, 83% match, lines 41-44 in {KILN_FILE}] "{GLAZE}"' in context
    assert "  2. [past conversation, 2026-12-02, 74% match, lines 7-9 in " in context
    assert "settled a firing schedule" not in context          # the summary line
    assert "pottery wheel belt" not in context and "summary happened to be" not in context     # the one left out
    assert "CONVERSATION SEARCH UNAVAILABLE" not in context
    visible = payload["systemMessage"]
    assert f"conv (2026-11-14) {GLAZE[:80]}" in visible and "pottery wheel belt" not in visible


def test_the_floor_is_a_setting(recall_hook):
    shown = lambda value: context_of(recall_hook(
        prompt=PROMPT, episodes=THREE,
        settings={"SILL_RECALL_MIN_CONVERSATION_MATCH": value, "SILL_RECALL_MAX_CONVERSATIONS": "3"})[0])
    assert "pottery wheel belt" in shown("40") and "Before I forget" in shown("40")
    assert "Before I forget" not in shown("80") and GLAZE in shown("80")
    assert "Before I forget" in shown("74") and "Before I forget" not in shown("75")     # at the floor, and just over it
    assert "CONVERSATION HISTORY" not in shown("90")
    assert "pottery wheel belt" not in shown("nonsense")        # an invalid value means the default


def test_the_hook_shows_no_more_than_it_was_set_to(recall_hook):
    """The plugin is asked for a few to spare, and may send them all back."""
    many = printed(*(one(90 - number, f"Which cone did we use for glaze test number {number}, and who logged it?",
                         f"{number:08d}-1111-4222-8333-444455556666") for number in range(5)))
    for setting, shown in (("1", 1), ("2", 2), ("4", 4)):
        payload, calls = recall_hook(prompt=PROMPT, episodes=many, settings={"SILL_RECALL_MAX_CONVERSATIONS": setting})
        assert calls["episodes"] == [int(setting) + 3]
        assert context_of(payload).count("[past conversation, ") == shown
        assert payload["systemMessage"].count("  conv (") == shown


def test_the_hook_leaves_out_the_conversation_in_progress(recall_hook):
    payload, _ = recall_hook(prompt=PROMPT, episodes=THREE, payload={"session_id": KILN_ID})
    context = context_of(payload)
    assert GLAZE not in context and "Before I forget" in context


def test_the_hook_knows_its_own_conversation_by_its_transcript_and_by_claude_codes_own_id(recall_hook):
    """The payload's id is not the only name a session's file can have."""
    transcript = f"/home/robin/.claude/projects/-home-robin-kiln/{KILN_ID}.jsonl"
    payload, _ = recall_hook(prompt=PROMPT, episodes=THREE, payload={"transcript_path": transcript})
    assert GLAZE not in context_of(payload) and "Before I forget" in context_of(payload)
    payload, _ = recall_hook(prompt=PROMPT, episodes=THREE, settings={"CLAUDE_CODE_SESSION_ID": KILN_ID})
    assert GLAZE not in context_of(payload) and "Before I forget" in context_of(payload)
    payload, _ = recall_hook(prompt=PROMPT, episodes=THREE)
    assert GLAZE in context_of(payload)                            # and with neither, it is an earlier one


def test_a_codex_prompt_is_not_filtered_by_a_claude_code_session_id(recall_hook):
    """Codex started from inside Claude Code inherits that session's id. It names another conversation."""
    codex = {"turn_id": "turn-1", "session_id": "an-unrelated-codex-session"}
    payload, _ = recall_hook(prompt=PROMPT, episodes=THREE, payload=codex, settings={"CLAUDE_CODE_SESSION_ID": KILN_ID})
    assert GLAZE in context_of(payload) and "Before I forget" in context_of(payload)
    payload, _ = recall_hook(prompt=PROMPT, episodes=THREE, payload={**codex, "session_id": LEDGER_ID})
    assert GLAZE in context_of(payload) and "Before I forget" not in context_of(payload)      # its own is left out


def test_a_search_that_cannot_run_says_so_once_a_session(recall_hook, tmp_path):
    for attempt in (1, 2, 3):
        payload, calls = recall_hook(prompt=PROMPT, episodes="this reader cannot read it")
        visible, context = payload["systemMessage"], context_of(payload)
        assert calls["episodes"]                                # the search is tried each time
        if attempt == 1:
            assert visible.count("[sill] Conversation search could not run: the plugin's answer could not be read. "
                                 "Run `sill conversations check` to see what to do. "
                                 "(A failure is said once a session.)") == 1
            assert context.count("[CONVERSATION SEARCH UNAVAILABLE]") == 1
            assert "A failure is said once a session; if a later search is too slow, the pause it begins is said " \
                   "once as well." in context
            assert str(tmp_path / "spontaneous-recall.log") in context
            # after the time line, before anything recalled: where the store's own failure line goes
            assert context.index("[TIME]") < context.index("[CONVERSATION SEARCH UNAVAILABLE]")
        else:
            assert "Conversation search" not in visible and "CONVERSATION SEARCH" not in context
        assert visible.startswith("[TIME]")
    logged = (tmp_path / "spontaneous-recall.log").read_text()
    assert logged.count("Episodic search could not run (unparsable)") == 3     # the log keeps every one
    # another session is told in its turn
    payload, _ = recall_hook(prompt=PROMPT, episodes="this reader cannot read it", payload={"session_id": "another-one"})
    assert "[CONVERSATION SEARCH UNAVAILABLE]" in context_of(payload)


def test_the_store_line_and_the_search_line_can_stand_together(recall_hook):
    payload, _ = recall_hook(prompt=PROMPT, settings={"SILL_RECALL_QUIET": "1"}, delays={"episodes": 31},
                             store_response=subprocess.CompletedProcess([], 1, "", "private detail"))
    visible = payload["systemMessage"].splitlines()
    assert visible[0].startswith("[TIME]") and "Store recall failed" in visible[1]
    assert visible[2].startswith("[sill] Conversation search is paused for this session: "
                                 "the plugin's search did not finish in 10 seconds.")
    context = context_of(payload)
    assert context.index("[RECALL UNAVAILABLE]") < context.index("[CONVERSATION SEARCH UNAVAILABLE]")


@pytest.mark.parametrize("settings", [
    {"SILL_EPISODIC_MEMORY_PATH": ""},          # no setting, and no plugin recorded: simply not installed
    {"SILL_EPISODIC_MEMORY_PATH": "off"},
    {"SILL_RECALL_MAX_CONVERSATIONS": "0"},
])
def test_no_plugin_or_a_search_switched_off_gets_no_line_and_no_search(recall_hook, tmp_path, settings):
    payload, calls = recall_hook(prompt=PROMPT, episodes="this reader cannot read it", settings=settings)
    assert calls["episodes"] == []
    assert "onversation" not in payload["systemMessage"] and "CONVERSATION" not in context_of(payload)
    assert not list(tmp_path.glob("conversation-search-*"))         # and it writes nothing down


def test_a_setting_that_names_nothing_is_said_by_the_hook(recall_hook, tmp_path):
    gone = tmp_path / "plugin" / "1.5.0" / "cli" / "episodic-memory"
    payload, calls = recall_hook(prompt=PROMPT, settings={"SILL_EPISODIC_MEMORY_PATH": str(gone)})
    assert calls["episodes"] == []
    assert f"SILL_EPISODIC_MEMORY_PATH names a command that is not there ({gone})" in payload["systemMessage"]


@pytest.mark.parametrize("payload", [{}, {"turn_id": "turn-1"}], ids=["claude", "codex"])
def test_the_hook_finds_the_plugin_by_itself_and_makes_no_search_without_an_index(
        prompt_hook, monkeypatch, tmp_path, payload):
    root = record_plugin(tmp_path)
    hook = hook_in(prompt_hook, monkeypatch, tmp_path, **payload)
    asked = []

    def run(command, **kwargs):
        asked.append(command)
        return types.SimpleNamespace(returncode=0, stdout=VECTOR, stderr="")

    monkeypatch.setattr(cs, "run_stopping_all", run)
    assert hook.search_episodic_memory(PROMPT) == [] and not asked      # no index yet: nothing is started
    assert "no index yet" in hook.LOG_FILE.read_text()
    model, visible = hook.conversation_search_note("a-session")
    for line in (model, visible):
        assert "no index yet" in line and "sill conversations check" in line
    assert hook.search_episodic_memory(PROMPT) == [] and not asked
    assert hook.conversation_search_note("a-session") == ("", "")
    assert not cs.read_hook_records(prompt_hook.log_dir)   # no failed command to report after a sync
    make_index(tmp_path)
    found = hook.search_episodic_memory(PROMPT)
    assert asked[0][0] == str(root / "cli" / "episodic-memory")
    assert [item["match"] for item in found] == [83, 74]
    assert "left out: {'unread': 1}" in hook.LOG_FILE.read_text()       # the one this reader would not take


def test_a_prompt_that_names_no_session_gets_no_search(recall_hook, tmp_path):
    """Nothing could remember a pause for it, or tell its own conversation from an earlier one."""
    for _ in (1, 2):
        payload, calls = recall_hook(prompt=PROMPT, episodes=THREE, payload={"session_id": None})
        assert calls["episodes"] == []
        assert "onversation" not in payload["systemMessage"] and "CONVERSATION" not in context_of(payload)
    assert "Episodic search skipped: this prompt names no session" in (tmp_path / "spontaneous-recall.log").read_text()
    assert not list(tmp_path.glob("conversation-search-*"))


def test_an_error_of_the_hooks_own_after_a_search_was_begun_is_said(prompt_hook, monkeypatch, tmp_path):
    record_plugin(tmp_path)
    make_index(tmp_path)
    hook = hook_in(prompt_hook, monkeypatch, tmp_path)
    monkeypatch.setattr(cs, "run_stopping_all", answering(THREE))

    def broken(*args, **kwargs):
        raise KeyError(f"a fault with {SECRET} in it")

    monkeypatch.setattr(cs, "select", broken)
    assert hook.search_episodic_memory(PROMPT) == []
    block, line = hook.conversation_search_note("a-session")
    assert line.startswith("[sill] Conversation search could not run: the plugin's search could not be started (KeyError)")
    assert "Maud" not in block + line + hook.LOG_FILE.read_text()
    assert not list(prompt_hook.log_dir.glob("conversation-search-asking-*"))      # and its note is taken away


HOOKS = Path(__file__).resolve().parents[2] / "plugin" / "hooks"


@pytest.mark.parametrize("hook,payload", [
    ("spontaneous-recall.py", {"prompt": "a long enough question about the kiln shelves and the cones"}),
    ("write-recall.py", {"hook_event_name": "PostToolUse", "session_id": "session-A", "cwd": "/tmp/synthetic",
                         "tool_name": "Write",
                         "tool_input": {"file_path": "notes.md", "content": "Cedar meadow survey records. " * 30}}),
])
def test_the_plugins_own_summary_run_gets_nothing_from_these_hooks(hook, payload, tmp_path):
    """The plugin sets this variable on the model session that writes a summary."""
    env = {**os.environ, "SILL_LOG_DIR": str(tmp_path), "SILL_DB_CONTAINER": "sill_test_absent",
           "EPISODIC_MEMORY_SUMMARIZER_GUARD": "1", "SILL_INTERACTIVE": "1"}
    for name in ("SILL_DETACHED_BEAT", "SILL_HEADLESS_TOOL", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(name, None)
    ran = subprocess.run([sys.executable, str(HOOKS / hook)], input=json.dumps(payload),
                         capture_output=True, text=True, env=env, timeout=60)
    assert (ran.returncode, ran.stdout.strip(), ran.stderr.strip()) == (0, "", "")
    assert not list(tmp_path.iterdir())         # not even a log line: nothing was looked at


def test_many_conversations_do_not_cost_every_memory(prompt_hook):
    """A conversation's line carries a file's whole path. Past the second, conversations go before memories."""
    hook = prompt_hook.head()
    conversations = [{"content": f"Which shelf was glaze test {number:02d} on when the cone went over? ".ljust(197, "."),
                      "date": "2026-12-01", "match": 92, "start": 1, "end": 2,
                      "path": f"{ARCHIVE}/-home-robin-kiln/{number:08d}-0000-4000-8000-000000000000.jsonl"}
                     for number in range(30)]
    memories = [{"id": f"{number:08d}-0000-4000-8000-000000000000", "type": "semantic", "importance": 0.5,
                 "content": ("A memory about the kiln shelves and the cones. " * 8)[:300]} for number in range(5)]
    kept_memories, kept_conversations = hook.fit_to_cap(memories, conversations, overhead=50)
    assert len(kept_memories) == 5 and 2 <= len(kept_conversations) < 30
    assert hook._units(hook.format_results(kept_memories, kept_conversations, log_ids=False)) + 50 <= hook.CONTEXT_CAP
    # with the two conversations a default setting shows, memories go first, as they always did
    long_memories = [dict(memory, content="A long memory about the kiln. " * 80) for memory in memories]
    kept_memories, kept_conversations = hook.fit_to_cap(long_memories, conversations[:2], overhead=50)
    assert len(kept_conversations) == 2 and len(kept_memories) < 5


WIDE = "\U00020000"         # one character, and two of the units the hook's cap counts


@pytest.mark.parametrize("wide", ["W", WIDE], ids=["a-latin-card", "a-card-outside-the-basic-plane"])
@pytest.mark.parametrize("most", [None, "50"], ids=["the-default-counts", "fifty-of-each"])
def test_the_longest_identity_line_full_memories_and_full_conversations_fit_the_cap_together(
        recall_hook, tmp_path, wide, most):
    """Three things share what a client lets a hook say: the [IDENTITY] line, the memories and the
    earlier conversations. Each is counted, and the line is never what gives way: it stays whole
    and first, the [TIME] line after it. At the default counts everything fits beside the longest
    line a card can give. Set to fifty of each, the rest is cut to fit."""
    from scripts import identity_card as ic
    state = tmp_path / "sill-state"             # where the fixture has the hook look for a card
    state.mkdir()
    (state / "identity.json").write_text(json.dumps(
        dict(name=wide * 200, person=wide * 200, charter_path="/" + wide * (ic.PATH_CAP - 1))), encoding="utf-8")
    line = ic.session_line(state / "identity.json")
    units = lambda text: len(text.encode("utf-16-le")) // 2
    assert wide * ic.NAME_CAP in line and line.endswith(wide + ".")     # the longest line a card can give
    count, asked = int(most or 5), int(most or 2) + 3       # the defaults: five memories, two conversations
    rows = "\n".join(json.dumps(dict(
        id=f"{number:08d}-0000-4000-8000-000000000000", type="semantic", score=round(0.9 - number / 100, 4),
        importance=0.5, content=(f"Glaze note {number:02d}: the stoneware fires to cone six with a slow soak. " * 9)[:500]))
        for number in range(count))
    offered = printed(*(one(95 - number % 20, f"Which cone did we use for glaze test {number:02d}, and who logged it? ".ljust(197, "."),
                            f"{number:08d}-1111-4222-8333-444455556666") for number in range(asked)))
    settings = {"SILL_RECALL_MAX_MEMORIES": most, "SILL_RECALL_MAX_CONVERSATIONS": most} if most else {}
    payload, calls = recall_hook(prompt=PROMPT, episodes=offered, settings=settings,
                                 store_response=subprocess.CompletedProcess([], 0, rows, ""))
    context = context_of(payload)
    lines = context.split("\n")
    assert lines[0] == line and context.count("[IDENTITY]") == 1        # whole, first, once
    assert lines[1].startswith("[TIME] ")
    assert units(context) <= 9500 < 10_000                              # the hook's cap, under the client's
    memories = [row for row in lines if row.startswith("  ") and ". [semantic, " in row]
    conversations = [row for row in lines if row.startswith("  ") and "[past conversation, " in row]
    assert calls["episodes"] == [asked] and len(calls["store"]) == 1    # a full set of each was there to show
    if most:
        assert 0 < len(memories) < count        # memories gave way,
        assert units(context) + units(memories[-1]) > 9500              # with no room left over for one more,
        assert len(conversations) == 2          # after every conversation past the second had gone
    else:
        assert (len(memories), len(conversations)) == (5, 2)            # nothing had to give way
    assert "[IDENTITY]" not in payload["systemMessage"] and wide * 10 not in payload["systemMessage"]


@pytest.mark.parametrize("prompt", [PROMPT, "hello"])
def test_fixed_prompt_lines_fit_even_with_long_paths_and_wide_text(prompt_hook, monkeypatch, prompt):
    from scripts import identity_card as ic

    prompt_hook.state_dir.mkdir()
    card = prompt_hook.state_dir / "identity.json"
    card.write_text(json.dumps(dict(name=WIDE * ic.NAME_CAP, person=WIDE * ic.NAME_CAP,
                                    charter_path="/" + WIDE * (ic.PATH_CAP - 1))))
    hook = prompt_hook.head()
    key = hook.hook_session_path_key("long-lines")
    (prompt_hook.log_dir / f"response-patterns-last-{key}.json").write_text(
        json.dumps({"warnings": [WIDE * 4000]}))
    hook.build_time_header = lambda *a, **kw: ("[TIME] " + WIDE * 5000, "[TIME]")
    hook.LOG_FILE = prompt_hook.log_dir / ("x" * 12000)
    monkeypatch.setenv("SILL_EPISODIC_MEMORY_PATH", "/" + WIDE * 500)
    monkeypatch.setattr(cs, "doc_place", lambda: "/" + WIDE * 5000)

    def failed(*args, **kwargs):
        hook.queries = types.SimpleNamespace(asked=1, failed=1, first="unavailable")
        return []

    hook.query_memories_vector = failed
    result = prompt_hook.run(hook, dict(prompt=prompt, turn_id="turn-1", session_id="long-lines"))
    context = context_of(result)
    assert context.startswith(ic.session_line(card) + "\n[PATTERN CHECK")
    assert "[TIME]" in context
    if prompt == PROMPT:
        assert "[RECALL UNAVAILABLE]" in context and "[CONVERSATION SEARCH UNAVAILABLE]" in context
        assert "Do not open" in context
    assert len(context.encode("utf-16-le")) // 2 <= hook.CONTEXT_CAP
    pattern = context.split("\n", 1)[1].split("\n\n[TIME]", 1)[0]
    assert hook._units(pattern) <= hook.NOTICE_ROOM


# ---------------------------------------------------------------------------
# sill conversations check
# ---------------------------------------------------------------------------

def test_the_check_reports_a_working_setup_and_none_of_its_content(her_terminal, capsys):
    root = a_working_home(her_terminal)
    local = lambda stamp: check._stamp(check._parse_iso(stamp))     # the check prints local time

    assert sill_cli.main(["conversations", "check"]) == 0
    out = capsys.readouterr().out
    assert f"for the project at {Path.cwd()}." in out
    assert f"found, version 1.6.0, command at {root / 'cli' / 'episodic-memory'}" in out
    assert "Claude Code's record of installed plugins" in out
    assert "node:" in out
    assert f"Index:       found at {her_terminal / '.config/superpowers/conversation-index/db.sqlite'}" in out
    assert "Claude Code: newest transcript file on disk " in out
    assert f"newest indexed exchange {local('2026-12-31T09:30:00Z')} (2 indexed)" in out
    assert "Codex:       newest session file on disk " in out
    assert f"newest indexed exchange {local('2026-12-29T07:00:00Z')} (1 indexed)" in out
    assert f"the last background sync to finish started {local('2026-12-31T02:00:00Z')}" in out
    assert f"one started {local('2027-01-01T03:00:00Z')} has not reported finishing" in out
    assert "a search for a nonsense phrase ran and was read" in out and "the hook waits 10 s" in out
    assert "1 of the results it printed did not have the shape Sill reads, and would be left out." in out
    assert "Conversation search works." in out and "sill conversations sync" in out
    assert "To mend it" not in out
    for content in ("stoneware", "Before I forget", "pottery wheel", "settled a firing schedule", "summary happened"):
        assert content not in out


def test_the_check_compares_small_summaries_but_prints_no_results(her_terminal, monkeypatch, capsys):
    a_working_home(her_terminal)
    reads = []
    read = cs.read_small

    def observe(path, limit, **kwargs):
        if str(path).endswith("-summary.txt"):
            reads.append(limit)
            return "The paint sample was late", ""
        return read(path, limit, **kwargs)

    monkeypatch.setattr(cs, "read_small", observe)
    assert sill_cli.main(["conversations", "check"]) == 0
    assert reads == [4096, 4096]
    out = capsys.readouterr().out
    assert "paint sample" not in out and GLAZE not in out
    assert "4,096 bytes" in PAGE and "reads no conversation and no archived file" not in PAGE


def test_the_check_with_no_plugin_gives_the_two_lines_to_type(tmp_path):
    report, works = check_in(tmp_path)
    said = lines_of(report)
    assert not works and "Plugin:      not installed" in said and "To add it: in Claude Code" in said
    before = said.split("To add it:", 1)[0]
    for phrase in ("The short version", "docs/conversation-search.md", "without asking", "Codex", "summaries"):
        assert phrase in before
    assert "/plugin marketplace add obra/superpowers-marketplace" in said
    assert "/plugin install episodic-memory@superpowers-marketplace" in said
    assert "in a session you do not need to keep" in said and "docs/conversation-search.md" in said
    assert "Search:      not tried" in said
    assert not (tmp_path / ".config").exists()                  # looking made nothing


def test_an_empty_index_needs_a_sync_even_if_the_probe_succeeds(her_terminal, capsys):
    standing_in(record_plugin(her_terminal), NONE_FOUND)
    make_index(her_terminal)
    assert sill_cli.main(["conversations", "check"]) == 1
    out = capsys.readouterr().out
    assert "a search for a nonsense phrase ran and was read" in out
    assert "It holds no conversation yet." in out and "sill conversations sync" in out
    assert "Conversation search works." not in out


def test_the_check_with_no_index_names_the_sync(tmp_path):
    standing_in(record_plugin(tmp_path), VECTOR)
    report, works = check_in(tmp_path)
    said = lines_of(report)
    assert not works and "Index:       NONE at" in said and "To mend it: sill conversations sync" in said
    assert "indexed" not in said and "Search:      not tried: there is no index" in said
    assert not (tmp_path / ".config").exists()


def test_the_check_with_no_node(tmp_path):
    record_plugin(tmp_path, first_line="#!/usr/bin/env node\n")
    make_index(tmp_path)
    report, works = check_in(tmp_path)
    said = lines_of(report)
    assert not works and "node:        NOT FOUND on this PATH" in said and "brew install node" in said
    assert "Search:      not tried: the plugin's command cannot start without node" in said


def test_the_check_when_the_setting_names_nothing_or_switches_it_off(tmp_path):
    a_working_home(tmp_path)
    report, works = check_in(tmp_path, SILL_EPISODIC_MEMORY_PATH="/old/1.5.0/cli/episodic-memory")
    assert not works and "names /old/1.5.0/cli/episodic-memory, and no such command exists" in lines_of(report)
    assert "To mend it: unset SILL_EPISODIC_MEMORY_PATH" in lines_of(report)
    report, works = check_in(tmp_path, SILL_EPISODIC_MEMORY_PATH="off")
    assert not works and 'switched off: SILL_EPISODIC_MEMORY_PATH is "off"' in lines_of(report)


def test_the_check_says_when_the_setting_hides_the_installed_plugin(tmp_path):
    """An old copy named by the setting goes on answering after the plugin is updated."""
    newer = a_working_home(tmp_path)
    old = tmp_path / "old-copy"
    (old / "cli").mkdir(parents=True)
    standing_in(old, VECTOR)
    report, works = check_in(tmp_path, SILL_EPISODIC_MEMORY_PATH=str(old))
    said = lines_of(report)
    assert works and f"Claude Code has version 1.6.0 installed at {newer}" in said
    assert "unset SILL_EPISODIC_MEMORY_PATH unless you mean to use this one" in said
    report, _ = check_in(tmp_path, SILL_EPISODIC_MEMORY_PATH=str(newer))      # the same one: nothing to say
    assert "instead of it" not in lines_of(report)


def test_the_check_when_the_recorded_folder_is_gone(tmp_path):
    root = record_plugin(tmp_path, with_command=False)
    report, works = check_in(tmp_path)
    assert not works and f"Claude Code records it (version 1.6.0) at {root}" in lines_of(report)
    assert "/plugin install episodic-memory@superpowers-marketplace" in lines_of(report)


def test_the_check_for_a_plugin_installed_for_another_project(her_terminal, capsys):
    kiln = her_terminal / "kiln"
    kiln.mkdir()
    root = record_plugin(her_terminal, scope="project", project=kiln)
    standing_in(root, NONE_FOUND)
    make_index(her_terminal, [("kiln", "claude", "2026-09-01T00:00:00Z")])
    report, works = check.build_report(env_for(her_terminal), fallback_dirs=(), project=her_terminal / "ledger")
    said = lines_of(report)
    assert not works and (f"Plugin:      installed for another project only: Claude Code records it for the "
                          f"project at {kiln}, and this check is about {her_terminal / 'ledger'}.") in said
    assert "To use it here: install the plugin for yourself and not for one project" in said
    assert "Search:      not tried: there is no plugin command to ask" in said
    assert sill_cli.main(["conversations", "check"]) == 2                   # run from her home: not that project
    assert "installed for another project only, and is not used from here." in capsys.readouterr().out
    assert sill_cli.main(["conversations", "check", "--project", str(kiln)]) == 0
    out = capsys.readouterr().out
    assert "where it is installed for this project" in out and "Conversation search works." in out


@pytest.mark.parametrize("stdout,code,said", [
    ("", 1, "FAILED: the plugin's search stopped with exit status 1"),
    ("nothing this reader knows", 0, "FAILED: the plugin's answer could not be read"),
])
def test_the_check_when_the_search_fails(tmp_path, stdout, code, said):
    root = a_working_home(tmp_path)
    standing_in(root, stdout, code)
    report, works = check_in(tmp_path)
    assert not works and said in lines_of(report) and report.wrong == 1


def test_the_check_exits_zero_only_when_a_search_would_work(her_terminal, monkeypatch, capsys):
    """1 for something wrong; 2 where the plugin is not installed or is switched off, which is not wrong."""
    assert sill_cli.main(["conversations", "check"]) == 2
    assert "Conversation search is not installed." in capsys.readouterr().out
    root = record_plugin(her_terminal)
    standing_in(root, VECTOR)
    assert sill_cli.main(["conversations", "check"]) == 1            # installed, and no index yet
    assert "Conversation search would not work now." in capsys.readouterr().out
    make_index(her_terminal, [("kiln", "claude", "2026-09-01T00:00:00Z")])
    assert sill_cli.main(["conversations", "check"]) == 0
    monkeypatch.setenv("SILL_EPISODIC_MEMORY_PATH", "off")
    assert sill_cli.main(["conversations", "check"]) == 2
    assert "Conversation search is switched off." in capsys.readouterr().out


def test_the_hooks_own_off_switch_is_looked_at(her_terminal, capsys, monkeypatch):
    """SILL_RECALL_MAX_CONVERSATIONS=0 is the documented way to switch the hook's search off."""
    root = a_working_home(her_terminal)
    cli = root / "cli" / "episodic-memory"
    cli.write_text(f"#!{sys.executable}\nraise SystemExit('no search should have been made')\n")
    report, works = check_in(her_terminal, SILL_RECALL_MAX_CONVERSATIONS="0")
    said = lines_of(report)
    assert not works and report.switched_off
    assert "Setting:     SILL_RECALL_MAX_CONVERSATIONS is 0 in this environment." in said
    assert "Search:      not tried: the search is switched off" in said
    monkeypatch.setenv("SILL_RECALL_MAX_CONVERSATIONS", " 0 ")
    assert sill_cli.main(["conversations", "check"]) == 2
    assert "Conversation search is switched off." in capsys.readouterr().out
    for value in ("2", "nonsense", ""):                              # only zero is the switch
        assert not check.build_report(env_for(her_terminal, SILL_RECALL_MAX_CONVERSATIONS=value),
                                      run=answering(NONE_FOUND), fallback_dirs=())[0].switched_off


def test_a_search_slower_than_the_hook_waits_does_not_count_as_working(tmp_path, monkeypatch):
    """The check waits two minutes for its own search. The hook waits ten seconds."""
    a_working_home(tmp_path)
    clock = [1000.0]

    def slow(seconds):
        def run(command, **kwargs):
            clock[0] += seconds
            return subprocess.CompletedProcess(command, 0, NONE_FOUND, "")
        return run

    monkeypatch.setattr(check.time, "monotonic", lambda: clock[0])
    report, works = check.build_report(env_for(tmp_path), run=slow(37), fallback_dirs=())
    said = lines_of(report)
    assert not works and ("Search:      a search for a nonsense phrase ran and was read, and took 37.0 s. "
                          "The hook waits 10 s, so for the hook this search would not finish.") in said
    assert "To mend it: run this check once more" in said and "SILL_RECALL_CONVERSATION_SECONDS" in said
    report, works = check.build_report(env_for(tmp_path), run=slow(9), fallback_dirs=())
    assert works
    report, works = check.build_report(env_for(tmp_path, SILL_RECALL_CONVERSATION_SECONDS="30"), run=slow(25),
                                       fallback_dirs=())
    assert works and "the hook waits 30 s" in lines_of(report)
    report, works = check.build_report(env_for(tmp_path, SILL_RECALL_CONVERSATION_SECONDS="3"), run=slow(5),
                                       fallback_dirs=())
    assert not works and "The hook waits 3 s" in lines_of(report)


def test_an_index_from_before_the_plugin_recorded_the_client(tmp_path):
    index = tmp_path / "old.sqlite"
    with sqlite3.connect(index) as db:
        db.execute("CREATE TABLE exchanges (id TEXT PRIMARY KEY, timestamp TEXT NOT NULL)")
        db.execute("INSERT INTO exchanges VALUES ('a', '2026-08-01T10:00:00.000Z')")
    found, why = check.indexed_by_harness(index)
    assert why == "" and list(found) == ["all"] and found["all"][1] == 1
    empty = tmp_path / "empty.sqlite"
    empty.touch()
    assert check.indexed_by_harness(empty) == ({}, "")
    (tmp_path / "broken.sqlite").write_text("this is not a database, whatever its name says " * 40)
    assert check.indexed_by_harness(tmp_path / "broken.sqlite")[0] is None


def test_a_figure_for_a_client_is_printed_only_when_the_index_gives_one(tmp_path):
    """An index that does not say which client a conversation came from has one figure, for all of it."""
    root = record_plugin(tmp_path)
    standing_in(root, NONE_FOUND)
    index = tmp_path / ".config" / "superpowers" / "conversation-index" / "db.sqlite"
    index.parent.mkdir(parents=True)
    with sqlite3.connect(index) as db:
        db.execute("CREATE TABLE exchanges (id TEXT PRIMARY KEY, timestamp TEXT NOT NULL)")
        db.executemany("INSERT INTO exchanges VALUES (?, '2026-10-01T00:00:00.000Z')", [(str(n),) for n in range(17)])
    said = lines_of(check_in(tmp_path)[0])
    claude, codex = (next(line for line in said.splitlines() if line.startswith(label)) for label in ("Claude Code:", "Codex:"))
    assert "indexed" not in claude and "indexed" not in codex
    assert ("Indexed:     17 exchanges in all, the newest " in said
            and "This index does not say which client each came from, so no figure is given" in said)
    # one that does say gives a figure for each client it holds, and says when it holds none for one
    index.unlink()
    make_index(tmp_path, [("a", "claude", "2026-12-30T08:15:00.000Z")])
    said = lines_of(check_in(tmp_path)[0])
    assert "(1 indexed)" in said and "Codex:       no session file on disk" in said and "nothing indexed for it" in said
    assert "Indexed:" not in said


def test_only_a_clients_own_session_files_are_counted(tmp_path):
    a_working_home(tmp_path)
    sessions = tmp_path / ".codex" / "sessions"
    (sessions / "auxiliary.jsonl").write_text("{}\n")
    (sessions / "2026" / "12" / "29" / "notes.jsonl").write_text("{}\n")
    (sessions / "2026" / "12" / "29" / "rollout-2026-12-29T08-00-00-unfinished.json").write_text("{}\n")
    codex = next(line for line in check_in(tmp_path)[0].lines if line.startswith("Codex:"))
    assert "newest session file on disk " in codex and "(1 file)" in codex
    (sessions / "2026" / "12" / "29" / f"rollout-2026-12-29T07-00-00-{LEDGER_ID}.jsonl").unlink()
    assert "Codex:       no session file on disk under" in lines_of(check_in(tmp_path)[0])


def test_the_sync_log_is_read_for_times_only(tmp_path):
    assert check.last_sync(tmp_path / "none.log") is None
    log = tmp_path / "episodic-memory.log"
    log.write_text("Syncing conversations...\n")
    assert check.last_sync(log) == {"started": None, "finished": None, "completed": 0, "cut": False}
    log.write_text("\u2705 Sync complete!\n")          # its start is further back than the part that is read
    assert check.last_sync(log)["completed"] == 1 and check.last_sync(log)["finished"] is None


def test_a_sync_further_back_than_the_part_of_the_log_that_is_read_is_not_called_none(tmp_path):
    root = a_working_home(tmp_path)
    standing_in(root, NONE_FOUND)
    log = tmp_path / ".config" / "superpowers" / "logs" / "episodic-memory.log"
    with open(log, "a") as handle:
        handle.write("indexing a conversation, one line of very many\n" * 12000)
    assert log.stat().st_size > check.LOG_TAIL_BYTES
    assert check.last_sync(log) == {"started": None, "finished": None, "completed": 0, "cut": True}
    said = lines_of(check_in(tmp_path)[0])
    assert "Last sync:   none in the last 512 KiB of the log, which is all of it that is read; an earlier one may be " \
           "further back" in said
    assert "the log records none" not in said


def test_sync_runs_the_plugins_sync_without_summaries_unless_asked(her_terminal, monkeypatch, capsys):
    root = record_plugin(her_terminal)
    seen = her_terminal / "seen.json"
    cli = root / "cli" / "episodic-memory"
    cli.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                   f"json.dump([sys.argv[1:], os.environ.get('EPISODIC_MEMORY_SKIP_SUMMARIES')], open({str(seen)!r}, 'w'))\n")
    cli.chmod(0o755)
    assert sill_cli.main(["conversations", "sync"]) == 0
    assert json.loads(seen.read_text()) == [["sync"], "1"]
    assert sill_cli.main(["conversations", "sync", "--summaries"]) == 0
    assert json.loads(seen.read_text()) == [["sync"], None]
    monkeypatch.setenv("EPISODIC_MEMORY_SKIP_SUMMARIES", "1")       # set in her shell: asking for them still gets them
    assert sill_cli.main(["conversations", "sync", "--summaries"]) == 0
    assert json.loads(seen.read_text()) == [["sync"], None]
    assert sill_cli.main(["conversations", "sync"]) == 0
    assert json.loads(seen.read_text()) == [["sync"], "1"]
    monkeypatch.setenv("SILL_EPISODIC_MEMORY_PATH", "off")
    assert sill_cli.main(["conversations", "sync"]) == 1
    error = capsys.readouterr().err
    assert "conversation search is switched off by SILL_EPISODIC_MEMORY_PATH" in error and "sill conversations check" in error


def test_the_check_does_not_send_her_to_a_sync_that_cannot_run(her_terminal, capsys):
    """Installed, switched off in Claude Code, and an index with nothing in it yet."""
    record_plugin(her_terminal)
    make_index(her_terminal)
    switch_in_claude_code(her_terminal, False)
    said = lines_of(check_in(her_terminal)[0])
    assert "It holds no conversation yet." in said and "sill conversations sync" not in said
    assert "To switch it on: switch the plugin on again in Claude Code" in said
    assert sill_cli.main(["conversations", "sync"]) == 1
    error = capsys.readouterr().err
    assert "the episodic-memory plugin is installed and switched off in Claude Code, so there is no sync to run" in error
    assert "was not found" not in error


def test_the_check_says_whether_claude_code_has_the_plugin_switched_on(her_terminal, capsys):
    home = her_terminal
    a_working_home(home)
    report, works = check_in(home)
    assert works and "no settings file lists it as switched off" in lines_of(report)
    settings = switch_in_claude_code(home, True)
    report, works = check_in(home)
    assert works and "switched on in Claude Code's settings" in lines_of(report)

    switch_in_claude_code(home, False)
    report, works = check_in(home)
    said = lines_of(report)
    assert not works and "Plugin:      switched off in Claude Code: version 1.6.0 is installed at" in said
    assert f'"enabledPlugins" in {settings} has {cs.MARKETPLACE_KEY} set to false' in said
    assert "To switch it on: switch the plugin on again in Claude Code" in said
    assert "Search:      not tried: the search is switched off" in said and "/plugin install" not in said    # it is installed
    assert sill_cli.main(["conversations", "check"]) == 2                            # switched off is not broken
    assert "Conversation search is switched off." in capsys.readouterr().out

    report, works = check_in(home, SILL_EPISODIC_MEMORY_PATH=str(home / ".claude/plugins/cache/a-marketplace/episodic-memory/1.6.0"))
    assert works and "The setting names it outright, so Sill's hook searches all the same." in lines_of(report)


# ---------------------------------------------------------------------------
# A search that is too slow, and the notes the hook keeps for a session
# ---------------------------------------------------------------------------

def hook_records(folder):
    return {path.name: json.loads(path.read_text()) for path in Path(folder).glob("conversation-search-hook-*.json")}


def notes_in(folder):
    """Which kinds of session note are in a folder: "asking", "paused", "said"."""
    return sorted(path.name.split("-")[2] for path in Path(folder).glob("conversation-search-*") if path.suffix != ".json")


def test_a_search_that_used_its_whole_allowance_is_the_last_the_session_makes(recall_hook, tmp_path):
    payload, calls = recall_hook(prompt=PROMPT, delays={"episodes": 90})
    visible, context = payload["systemMessage"], context_of(payload)
    assert calls["episodes"] == [5]
    assert calls["elapsed"] == cs.DEFAULT_SEARCH_SECONDS == 10           # ten seconds, where it was thirty
    assert visible.count(
        "[sill] Conversation search is paused for this session: the plugin's search did not finish in 10 seconds. "
        "Later prompts will not wait for it, and a new session tries again. "
        "Run `sill conversations check` to see what to do.") == 1
    assert context.count("[CONVERSATION SEARCH UNAVAILABLE]") == 1
    assert "because the plugin's search did not finish in 10 seconds. Conversation search is paused for the rest " \
           "of this session" in context
    assert "once a session" not in visible.lower() and "once a session" not in context.lower()

    for _ in (2, 3):
        payload, calls = recall_hook(prompt=PROMPT, episodes=VECTOR, delays={"episodes": 90})
        assert calls["episodes"] == [] and calls["elapsed"] == 0         # not asked, and nothing waited for
        assert "onversation search" not in payload["systemMessage"] and "CONVERSATION" not in context_of(payload)
    logged = (tmp_path / "spontaneous-recall.log").read_text()
    assert logged.count("Episodic search timed out") == 1 and logged.count("Episodic search skipped: paused") == 2
    record = hook_records(tmp_path)["conversation-search-hook-claude-code.json"]
    assert (record["fault"], record["detail"], record["paused"]) == ("timeout", "10", True)
    assert notes_in(tmp_path) == ["paused"]

    # another session is not paused by this one
    payload, calls = recall_hook(prompt=PROMPT, episodes=VECTOR, payload={"session_id": "another-one"})
    assert calls["episodes"] and "[CONVERSATION HISTORY]" in context_of(payload)


def test_a_long_allowance_cut_short_after_ten_seconds_is_still_a_slow_search(recall_hook):
    """Allowed 30 seconds, the search had the 17 the hook had left, and did not finish. That is slow enough."""
    elsewhere = {"project": 3, "clock": 5, "store": 15, "episodes": 90}
    payload, calls = recall_hook(prompt=PROMPT, delays=elsewhere, settings={"SILL_RECALL_CONVERSATION_SECONDS": "30"})
    assert "[sill] Conversation search is paused for this session: the plugin's search did not finish in 17 seconds." \
        in payload["systemMessage"]
    _, calls = recall_hook(prompt=PROMPT, delays=elsewhere, settings={"SILL_RECALL_CONVERSATION_SECONDS": "30"})
    assert calls["episodes"] == []


def test_a_session_hears_of_a_failure_once_and_of_a_pause_once(recall_hook):
    """The first line says so, so that the second does not make it untrue."""
    first, _ = recall_hook(prompt=PROMPT, episodes="this reader cannot read it")
    assert "could not run: the plugin's answer could not be read" in first["systemMessage"]
    assert "(A failure is said once a session.)" in first["systemMessage"]
    assert "the pause it begins is said once as well" in context_of(first)
    second, _ = recall_hook(prompt=PROMPT, delays={"episodes": 90})
    assert "Conversation search is paused for this session" in second["systemMessage"]
    third, calls = recall_hook(prompt=PROMPT, delays={"episodes": 90})
    assert calls["episodes"] == [] and "onversation search" not in third["systemMessage"]


@pytest.mark.parametrize("value,seconds", [("3", 3), (" 30 ", 30), ("0", 10), ("31", 10), ("-2", 10), ("soon", 10)])
def test_the_allowance_is_a_setting(recall_hook, value, seconds):
    payload, calls = recall_hook(prompt=PROMPT, delays={"episodes": 90},
                                 settings={"SILL_RECALL_CONVERSATION_SECONDS": value})
    assert calls["elapsed"] == seconds
    assert f"did not finish in {seconds} seconds" in payload["systemMessage"]


def test_the_hooks_default_allowance_is_the_one_the_module_explains(prompt_hook):
    assert prompt_hook.head().CONVERSATION_SECONDS == cs.DEFAULT_SEARCH_SECONDS


def test_less_time_than_the_allowance_is_not_a_slow_search(tmp_path):
    record_plugin(tmp_path)
    make_index(tmp_path)

    def cut_short(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 4)         # the caller's own deadline left it four seconds

    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=cut_short, timeout=10)
    assert (outcome.fault, outcome.detail) == ("no-time", "4")
    assert cs.fault_reason(outcome) == "the hook's own time ran out before the search could finish"
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=timing_out, timeout=10)
    assert (outcome.fault, outcome.detail) == ("timeout", "10")
    assert cs.fault_reason(outcome) == "the plugin's search did not finish in 10 seconds"
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=timing_out, timeout=1)
    assert cs.fault_reason(outcome) == "the plugin's search did not finish in 1 second"

    def seventeen(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 17)        # less than it was allowed, and longer than ten seconds

    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=seventeen, timeout=30)
    assert (outcome.fault, outcome.detail) == ("timeout", "17")         # slow by the measure the default rests on
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=cut_short, timeout=3)
    assert outcome.fault == "timeout"                                   # it had more than the three it was allowed


def test_a_search_cut_short_by_the_hooks_own_deadline_does_not_pause_the_session(recall_hook, tmp_path):
    """The store took the hook's time, so the search had four of its ten seconds. Nothing shows it to be slow."""
    row = json.dumps(dict(id="7e40b444-12ba-40a5-9215-cc1340bbbe25", type="semantic", score=.5, importance=.2,
                          content="The kiln shelves are kept in the dry store"))
    # 3 + 5 + 14 seconds, then 14 more waiting for the memory's full text: 36 of the hook's 40 are gone
    elsewhere = {"project": 3, "clock": 5, "store": 14, "contents": 20, "episodes": 90}
    for attempt in (1, 2):
        payload, calls = recall_hook(prompt=PROMPT, delays=elsewhere,
                                     store_response=subprocess.CompletedProcess([], 0, row, ""))
        assert calls["episodes"], "asked again: the session is not paused"
        assert calls["elapsed"] <= 40
        if attempt == 1:
            assert "[sill] Conversation search could not run: the hook's own time ran out before the search " \
                   "could finish. Run `sill conversations check` to see what to do. " \
                   "(A failure is said once a session.)" in payload["systemMessage"]
        else:
            assert "onversation search" not in payload["systemMessage"]
    record = hook_records(tmp_path)["conversation-search-hook-claude-code.json"]
    assert (record["fault"], record["paused"]) == ("no-time", False)
    assert "Episodic search had no time left" in (tmp_path / "spontaneous-recall.log").read_text()
    assert notes_in(tmp_path) == ["said"]                   # no asking note left behind, and no pause


SESSION = "5e0c3a9b-1d2f-4a6b-8c7d-9e0f1a2b3c4d"


def test_the_notes_a_session_leaves(tmp_path):
    """Asking, then nothing; or asking, then paused. Empty files, found by name and never read."""
    assert cs.begin_search(tmp_path, SESSION) == ("go", "")
    asking = cs.session_note(tmp_path, "asking", SESSION)
    assert asking.name == f"conversation-search-asking-{SESSION}" and asking.stat().st_size == 0
    assert stat.S_IMODE(asking.stat().st_mode) == 0o600
    assert cs.begin_search(tmp_path, SESSION) == ("busy", "")           # another prompt of the session, meanwhile
    assert cs.end_search(tmp_path, SESSION, slow=False) is False and not asking.exists()

    assert cs.begin_search(tmp_path, SESSION) == ("go", "")
    assert cs.end_search(tmp_path, SESSION, slow=True) is True
    assert not asking.exists() and cs.session_note(tmp_path, "paused", SESSION).exists()
    assert cs.begin_search(tmp_path, SESSION) == ("paused", "") and not asking.exists()
    assert cs.begin_search(tmp_path, "another-session-key") == ("go", "")    # a pause is one session's
    assert cs.begin_search(tmp_path, None) == ("no-session", "") and cs.begin_search(tmp_path, "") == ("no-session", "")
    assert cs.begin_search(tmp_path / "not" / "made" / "yet", SESSION) == ("go", "")     # the folder is made


def test_a_pause_and_having_been_told_last_twelve_hours_at_most(tmp_path):
    """A session resumed the next day tries again, and is told again."""
    now = time.time()
    cs.begin_search(tmp_path, SESSION)
    cs.end_search(tmp_path, SESSION, slow=True)
    assert cs.say_once(tmp_path, SESSION) is True and cs.say_once(tmp_path, SESSION) is False
    assert cs.begin_search(tmp_path, SESSION, now=now + 11 * 3600) == ("paused", "")
    assert cs.say_once(tmp_path, SESSION, now=now + 11 * 3600) is False
    assert cs.begin_search(tmp_path, SESSION, now=now + 13 * 3600) == ("go", "")
    assert not cs.session_note(tmp_path, "paused", SESSION).exists()
    assert cs.say_once(tmp_path, SESSION, now=now + 13 * 3600) is True
    assert cs.say_once(tmp_path, SESSION) is False                      # and that is noted from then
    assert cs.say_once(tmp_path, None) is None


def test_a_search_that_never_came_back_pauses_the_session_and_is_said_once(recall_hook, tmp_path):
    """Its client stopped the hook, so nothing was said and nothing written after the search began."""
    key = "sha256-" + hashlib.sha256(b"test-session").hexdigest()       # how the hook names the session's files
    assert cs.begin_search(tmp_path, key) == ("go", "")
    asking = cs.session_note(tmp_path, "asking", key)
    payload, calls = recall_hook(prompt=PROMPT, episodes=THREE)
    assert calls["episodes"] == [] and "onversation" not in payload["systemMessage"]   # it may be asking this moment
    assert "another prompt of this session is searching now" in (tmp_path / "spontaneous-recall.log").read_text()
    old = time.time() - cs.STALE_SECONDS - 5
    os.utime(asking, (old, old))
    payload, calls = recall_hook(prompt=PROMPT, episodes=THREE)
    assert calls["episodes"] == []
    assert ("[sill] Conversation search is paused for this session: an earlier search in this session never "
            "came back.") in payload["systemMessage"]
    assert not asking.exists() and cs.session_note(tmp_path, "paused", key).exists()
    record, = cs.read_hook_records(tmp_path)
    assert (record["fault"], record["paused"]) == ("lost", True)
    payload, calls = recall_hook(prompt=PROMPT, episodes=THREE)
    assert calls["episodes"] == [] and "onversation" not in payload["systemMessage"]   # said once


@pytest.mark.skipif(not NOT_ROOT, reason="root writes in a folder whatever its mode")
def test_where_nothing_can_be_written_down_no_search_is_made_and_that_is_said(recall_hook, tmp_path):
    """A hook that cannot note a pause cannot know at the next prompt that it has already waited."""
    tmp_path.chmod(0o555)
    try:
        for _ in (1, 2):
            payload, calls = recall_hook(prompt=PROMPT, episodes=THREE, delays={"episodes": 90})
            assert calls["episodes"] == [] and calls["elapsed"] == 0        # not one slow search, and no wait
            visible, context = payload["systemMessage"], context_of(payload)
            assert visible.count(f"[sill] Conversation search could not run: the hook could not write its own "
                                 f"notes in {tmp_path} (permission denied), and without them it cannot hold a slow "
                                 "search to one prompt a session. Run `sill conversations check` to see what to do.") == 1
            assert "once a session" not in visible and "once a session" not in context   # it cannot keep to that
            assert context.count("[CONVERSATION SEARCH UNAVAILABLE]") == 1
    finally:
        tmp_path.chmod(0o755)
    assert not list(tmp_path.glob("conversation-search-*"))
    assert cs.begin_search(tmp_path, SESSION) == ("go", "")                 # writable again: it searches again


@pytest.mark.skipif(not NOT_ROOT, reason="root writes in a folder whatever its mode")
def test_the_check_sees_for_itself_that_the_hooks_folder_cannot_be_written(tmp_path):
    """A hook that can write nothing leaves no record of that either."""
    a_working_home(tmp_path)
    log = tmp_path / "sill-log"
    log.mkdir()
    log.chmod(0o555)
    try:
        report, works = check_in(tmp_path)
    finally:
        log.chmod(0o755)
    said = lines_of(report)
    assert not works and report.hook_failed and report.search_works
    assert f"Hook:        CANNOT KEEP ITS NOTES: this user may not write in {log}, where the hook logs." in said
    assert f"To mend it: let this user write in {log}, or give the hook another folder with SILL_LOG_DIR" in said
    assert "CANNOT KEEP ITS NOTES" not in lines_of(check_in(tmp_path)[0])           # writable again


def test_old_notes_are_swept_and_nothing_else_is(tmp_path):
    week = time.time() - cs.SWEEP_SECONDS - 60
    old = [cs.session_note(tmp_path, kind, SESSION) for kind in ("asking", "paused", "said")]
    not_empty = tmp_path / f"conversation-search-paused-{SESSION[:-1]}0"
    kept = [cs.session_note(tmp_path, "said", "6f1d4b0c-2e3a-4b7c-9d8e-0f1a2b3c4d5e"),          # young
            tmp_path / "conversation-search-said-not-a-session-key",                             # not named by the hook
            tmp_path / f"conversation-search-said-{SESSION}.txt",
            tmp_path / "conversation-search-hook-claude-code.json", tmp_path / "spontaneous-recall.log",
            not_empty]                                                                            # old, and not empty
    for path in old + kept:
        path.write_text("something of her own" if path == not_empty else "")
    for path in old + kept[1:]:
        os.utime(path, (week, week))
    a_folder = tmp_path / f"conversation-search-said-{SESSION[:-1]}1"
    a_folder.mkdir()
    os.utime(a_folder, (week, week))
    assert cs.sweep_notes(tmp_path) == 3
    assert not any(path.exists() for path in old) and all(path.exists() for path in kept) and a_folder.is_dir()
    assert cs.sweep_notes(tmp_path / "no-such-folder") == 0
    # the hook sweeps when it writes a note of a failure, which is seldom
    for path in old:
        path.write_text("")
        os.utime(path, (week, week))
    assert cs.say_once(tmp_path, "7a2e5c1d-3f4b-4c8d-ae9f-1a2b3c4d5e6f") is True
    assert not any(path.exists() for path in old)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def gone_within(pids, seconds=5):
    patience = time.monotonic() + seconds            # a stopped child is gone once it is collected
    while any(alive(pid) for pid in pids) and time.monotonic() < patience:
        time.sleep(0.05)
    return not any(alive(pid) for pid in pids)


def a_command_with_a_child(tmp_path):
    """A command that starts a child and waits for it, and writes down both their ids."""
    pids = tmp_path / "pids"
    command = tmp_path / "command"
    command.write_text(f"#!/bin/sh\nsleep 60 &\necho $$ $! > {shlex.quote(str(pids))}\nwait\n")
    command.chmod(0o755)
    return command, pids


def test_the_runner_stops_everything_the_command_started(tmp_path):
    """The plugin's command is a parent that starts the real search as its child. Both are stopped."""
    command, pids = a_command_with_a_child(tmp_path)
    started = []
    try:
        with pytest.raises(subprocess.TimeoutExpired) as expired:
            cs.run_stopping_all([str(command)], timeout=1.5)
        assert expired.value.timeout == 1.5
        started = [int(pid) for pid in pids.read_text().split()]
        assert len(started) == 2                                     # the command, and the child it started
        assert gone_within(started)
    finally:
        for pid in started:              # only what this test started, by the ids it wrote down
            if alive(pid):
                os.kill(pid, signal.SIGKILL)


def test_a_hook_told_to_stop_takes_its_search_with_it(tmp_path):
    """A client that has waited too long for a hook may send it SIGTERM. The search must not outlive it."""
    command, pids = a_command_with_a_child(tmp_path)
    runner = ("import sys\nsys.path.insert(0, sys.argv[1])\nfrom scripts import conversation_search as cs\n"
              "cs.run_stopping_all([sys.argv[2]], timeout=60)\n")
    hook = subprocess.Popen([sys.executable, "-c", runner, str(BACKEND), str(command)])
    started = []
    try:
        patience = time.monotonic() + 20
        while time.monotonic() < patience and not (pids.exists() and len(pids.read_text().split()) == 2):
            time.sleep(0.05)
        started = [int(pid) for pid in pids.read_text().split()]
        hook.send_signal(signal.SIGTERM)
        assert hook.wait(timeout=10) == -signal.SIGTERM                 # it ends as that signal ends a process
        assert gone_within(started)
    finally:
        if hook.poll() is None:          # only what this test started, by the ids it has
            hook.kill()
        for pid in started:
            if alive(pid):
                os.kill(pid, signal.SIGKILL)


def test_the_runner_hands_back_what_the_command_printed_and_its_status(tmp_path):
    command = tmp_path / "command"
    command.write_text("#!/bin/sh\necho one\necho two >&2\nread line && echo \"$line\"\nexit 3\n")
    command.chmod(0o755)
    before = signal.getsignal(signal.SIGTERM)
    done = cs.run_stopping_all([str(command)], timeout=30, env={"PATH": os.defpath, "HOME": str(tmp_path)})
    assert (done.returncode, done.stdout, done.stderr) == (3, "one\n", "two\n")      # and it read nothing: no input
    assert signal.getsignal(signal.SIGTERM) is before                  # its own watch for SIGTERM is taken off again


def test_the_runner_reads_back_no_more_than_a_megabyte(tmp_path):
    command = tmp_path / "command"
    command.write_text(f"#!{sys.executable}\nimport sys\nsys.stdout.write('x' * 3_000_000)\nsys.stderr.write('y' * 3_000_000)\n")
    command.chmod(0o755)
    done = cs.run_stopping_all([str(command)], timeout=30, env={"PATH": os.defpath, "HOME": str(tmp_path)})
    assert len(done.stdout) == len(done.stderr) == cs.MAX_OUTPUT_CHARS == 1024 * 1024


def test_a_command_that_cannot_be_started_is_told_from_one_that_failed(tmp_path):
    record_plugin(tmp_path)                 # its command is a file nobody may run
    make_index(tmp_path)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path))
    assert (outcome.fault, outcome.detail, outcome.cause) == ("error", "PermissionError", "not-runnable")
    assert (cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=crashing).cause) == "not-runnable"

    def too_long(command, **kwargs):
        raise OSError(7, "Argument list too long")

    assert cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=too_long).cause == ""


def test_nowhere_to_keep_the_answer_is_said_for_what_it_is(tmp_path, monkeypatch):
    """A full disk when the search starts is not a fault in Sill's code, and is not called one."""
    root = a_working_home(tmp_path)
    standing_in(root, NONE_FOUND)

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tempfile, "TemporaryFile", full)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path))
    assert (outcome.fault, outcome.why) == ("no-room", "ENOSPC")
    assert cs.fault_reason(outcome) == ("there was nowhere to keep the plugin's answer while it ran "
                                        "(no space left on device)")
    said = lines_of(check_in(tmp_path)[0])
    assert "Search:      FAILED: there was nowhere to keep the plugin's answer while it ran (no space left on device)" in said
    assert "To mend it: make room in the system's temporary folder" in said
    assert "Sill's own code" not in said and "not in your setup" not in said


@pytest.mark.parametrize("stderr,cause", [
    ("Error searching: Error: The module 'better_sqlite3.node'\nwas compiled against a different Node.js version "
     "using\nNODE_MODULE_VERSION 131. This version of Node.js requires\nNODE_MODULE_VERSION 127.\n", "node-version"),
    ("Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'better-sqlite3' imported from /x/dist/db.js\n", "missing-part"),
    ("Error: Cannot find module '/x/dist/search-cli.js'\n  code: 'MODULE_NOT_FOUND'\n", "missing-part"),
    ("Error searching: SqliteError: database is locked\n", "busy"),
    ("env: node: No such file or directory\n", "no-node"),
    ("Error searching: TypeError: something nobody has seen before\n", ""),
    ("", ""),
])
def test_the_cause_is_one_word_from_a_short_list_and_never_the_plugins_text(tmp_path, stderr, cause):
    record_plugin(tmp_path)
    make_index(tmp_path)
    outcome = cs.search(SECRET, limit=2, env=env_for(tmp_path),
                        run=answering("", 1, stderr + f"while asking for: {SECRET}\nError: Command failed with exit code 1\n"))
    assert (outcome.fault, outcome.cause) == ("exit", cause)
    cs.record_hook_fault(tmp_path / "log", "codex", outcome, env=env_for(tmp_path))
    kept = (tmp_path / "log" / "conversation-search-hook-codex.json").read_text()
    assert "Maud" not in kept and "blue tin" not in kept and "while asking" not in kept
    assert "Maud" not in cs.fault_reason(outcome)


@pytest.mark.parametrize("stderr", [
    'Error: invalid query "why is the database is locked message shown"\n',
    "Error: invalid query why is the database is locked message shown\n",
    "Error: no results for: database is locked\n",
    "Looking for: NODE_MODULE_VERSION 131. This version of Node.js requires\n",
    "asked: Cannot find module 'x'\n",
    "  user: \"env: node: No such file or directory\"\n",
])
def test_a_message_that_repeats_the_query_is_not_taken_for_a_cause(stderr):
    """She asked about a locked database. The plugin's complaint about her query says nothing of its index."""
    assert cs.failure_cause("exit", stderr) == ""


def test_a_path_with_a_line_break_in_it_does_not_split_what_is_said():
    gone = cs.Plugin("gone", Path("/old/plug\nin/cli/episodic\tmemory"), "setting")
    outcome = cs.Outcome(fault="gone", detail=str(gone.cli), plugin=gone)
    block, line = cs.fault_lines(outcome, "/tmp/the\n.log")
    assert "\n" not in block + line and "(/old/plug?in/cli/episodic?memory)" in line
    assert "\n" not in cs.fault_reason(cs.Outcome(fault="index", detail="/a\nb/db.sqlite", why="EACCES"))


# ---------------------------------------------------------------------------
# What the hook leaves beside its log, and what the check makes of it
# ---------------------------------------------------------------------------

def test_a_failed_search_leaves_a_record_beside_the_log_and_never_the_message(recall_hook, tmp_path):
    gone = tmp_path / "plugin" / "1.5.0" / "cli" / "episodic-memory"
    recall_hook(prompt="Dear Maud, which cone did we fire the stoneware glaze to?",
                settings={"SILL_EPISODIC_MEMORY_PATH": str(gone)})
    kept = tmp_path / "conversation-search-hook-claude-code.json"
    record = json.loads(kept.read_text())
    assert (record["client"], record["fault"], record["source"], record["command"]) == \
        ("claude-code", "gone", "setting", str(gone))
    assert set(record) == {"version", "client", "at", "fault", "cause", "detail", "why", "command", "source",
                           "plugin_version", "node", "node_on_path", "path", "paused", "claude_dir", "project"}
    assert record["paused"] is False and record["project"] == str(tmp_path)
    assert check._parse_iso(record["at"]) is not None
    assert "Maud" not in kept.read_text() and "stoneware" not in kept.read_text()
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600                   # hers alone, like the log
    read, = cs.read_hook_records(tmp_path)
    assert cs.record_reason(read) == f"SILL_EPISODIC_MEMORY_PATH names a command that is not there ({gone})"


def test_a_record_with_a_line_break_in_a_path_can_still_be_read(tmp_path):
    gone = cs.Plugin("gone", Path("/old/plug\nin/cli/episodic-memory"), "setting")
    cs.record_hook_fault(tmp_path, "codex", cs.Outcome(fault="gone", detail=str(gone.cli), plugin=gone),
                         env={"PATH": "/usr/bin", "HOME": str(tmp_path)}, project="/her/pro\nject")
    record, = cs.read_hook_records(tmp_path)
    assert (record["detail"], record["command"], record["project"]) == \
        ("/old/plug?in/cli/episodic-memory", "/old/plug?in/cli/episodic-memory", "/her/pro?ject")
    assert "\n" not in cs.record_reason(record)


def test_the_record_says_whether_node_was_found_and_on_what_path(tmp_path):
    record_plugin(tmp_path, first_line="#!/usr/bin/env node\n")
    make_index(tmp_path)
    env = env_for(tmp_path, PATH="/nowhere:/nowhere-else")
    outcome = cs.search(SECRET, limit=2, env=env, run=must_not_run, fallback_dirs=())
    cs.record_hook_fault(tmp_path / "log", "codex", outcome, env=env)
    record, = cs.read_hook_records(tmp_path / "log")
    assert (record["client"], record["fault"], record["node"], record["node_on_path"], record["path"]) == \
        ("codex", "node", "", False, "/nowhere:/nowhere-else")
    assert record["claude_dir"] == str(tmp_path / ".claude")

    usual = tmp_path / "usual" / "bin"
    usual.mkdir(parents=True)
    (usual / "node").write_text("#!/bin/sh\n")
    (usual / "node").chmod(0o755)
    outcome = cs.search(SECRET, limit=2, env=env, run=answering("", 1, "Error searching: something"),
                        fallback_dirs=(str(usual),))
    cs.record_hook_fault(tmp_path / "log", "codex", outcome, env=env)
    record, = cs.read_hook_records(tmp_path / "log")                    # one file for each client, replaced
    assert (record["fault"], record["detail"], record["node"], record["node_on_path"]) == \
        ("exit", "1", str(usual / "node"), False)


def test_a_search_that_ran_after_a_failure_is_noted_in_a_file_of_its_own(recall_hook, tmp_path):
    failed, ran = tmp_path / "conversation-search-hook-claude-code.json", tmp_path / "conversation-search-ran-claude-code.json"
    recall_hook(prompt=PROMPT, episodes=VECTOR)
    assert not failed.exists() and not ran.exists()                     # no failure: nothing is written
    recall_hook(prompt=PROMPT, episodes="this reader cannot read it")
    before = failed.read_bytes()
    assert not ran.exists() and "later" not in cs.read_hook_records(tmp_path)[0]
    recall_hook(prompt=PROMPT, episodes=VECTOR)
    assert failed.read_bytes() == before                                # the failure's record is never rewritten
    note = json.loads(ran.read_text())
    assert set(note) == {"version", "client", "at", "command"} and note["command"] == str(tmp_path / "episodic-memory")
    record, = cs.read_hook_records(tmp_path)
    assert record["later"] == {"at": note["at"], "command": note["command"]}
    assert stat.S_IMODE(ran.stat().st_mode) == 0o600
    noted = ran.read_bytes()
    recall_hook(prompt=PROMPT, episodes=VECTOR)
    assert ran.read_bytes() == noted                                    # noted once, not written at every prompt

    # Codex has a record of its own, and one client's search that runs says nothing of the other's
    recall_hook(prompt=PROMPT, episodes="this reader cannot read it",
                payload={"turn_id": "turn-1", "session_id": "a-codex-session"})
    records = {record["client"]: record for record in cs.read_hook_records(tmp_path)}
    assert "later" not in records["codex"] and "later" in records["claude-code"]
    recall_hook(prompt=PROMPT, episodes=VECTOR, payload={"session_id": "a-third-session"})
    assert "later" not in {record["client"]: record for record in cs.read_hook_records(tmp_path)}["codex"]
    assert not (tmp_path / "conversation-search-ran-codex.json").exists()


@pytest.mark.parametrize("settings", [{"SILL_RECALL_MAX_CONVERSATIONS": "0"}, {"SILL_EPISODIC_MEMORY_PATH": "off"}])
def test_only_a_search_that_ran_ends_the_record(recall_hook, tmp_path, settings):
    """Switched off after a failure, the hook makes no search. That shows nothing about the failure."""
    recall_hook(prompt=PROMPT, episodes="this reader cannot read it")
    recall_hook(prompt=PROMPT, settings=settings)
    assert not (tmp_path / "conversation-search-ran-claude-code.json").exists()
    assert "later" not in cs.read_hook_records(tmp_path)[0]


FAILED_AT = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)


def failure(folder, client="claude-code", when=FAILED_AT, **met):
    """Leave a failure record as the hook would, for a plugin found through Claude Code's record."""
    root = Path(folder).parent / ".claude" / "plugins" / "cache" / "a-marketplace" / "episodic-memory" / "1.6.0"
    met = {"fault": "exit", "detail": "1", **met}
    plugin = met.pop("plugin", cs.Plugin("found", root / "cli" / "episodic-memory", "claude-code", "1.6.0", root))
    cs.record_hook_fault(folder, client, cs.Outcome(plugin=plugin, **met), now=when,
                         env={"PATH": "/usr/bin", "HOME": str(Path(folder).parent)})


def test_a_newer_failure_is_not_lost_to_an_older_search_that_ran(tmp_path, monkeypatch):
    """A search that ran at 9:01 is written down after a failure at 9:05. The failure stands."""
    root = a_working_home(tmp_path)
    standing_in(root, NONE_FOUND)
    log = tmp_path / "sill-log"
    failure(log, when=FAILED_AT)
    real_write, done = cs._write_private, []

    def write_after_a_newer_failure(path, text):
        if not done:
            done.append(True)
            failure(log, when=FAILED_AT + timedelta(minutes=5), fault="node")
        return real_write(path, text)

    monkeypatch.setattr(cs, "_write_private", write_after_a_newer_failure)
    cs.record_hook_ran(log, "claude-code", now=FAILED_AT + timedelta(minutes=1))
    monkeypatch.setattr(cs, "_write_private", real_write)
    record, = cs.read_hook_records(log)
    assert (record["fault"], "later" in record) == ("node", False)
    report, works = check_in(tmp_path)
    assert not works and report.hook_failed and "its last search FAILED" in report.lines[0]
    # a search that is known to have come back before the failure is not written down at all
    ran = log / "conversation-search-ran-claude-code.json"
    before = ran.read_bytes()
    cs.record_hook_ran(log, "claude-code", now=FAILED_AT + timedelta(minutes=2))
    assert ran.read_bytes() == before
    # and the next search that really runs after it is: the record mends itself
    cs.record_hook_ran(log, "claude-code", now=FAILED_AT + timedelta(minutes=9))
    assert "later" in cs.read_hook_records(log)[0] and check_in(tmp_path)[1]


def test_the_newest_failure_comes_first(tmp_path):
    a_working_home(tmp_path)
    log = tmp_path / "sill-log"
    failure(log, "claude-code", FAILED_AT + timedelta(microseconds=1), fault="node")
    failure(log, "codex", FAILED_AT + timedelta(microseconds=2))            # the same second, and later
    assert [record["client"] for record in cs.read_hook_records(log)] == ["codex", "claude-code"]
    report, _ = check_in(tmp_path)
    assert report.lines[0].startswith("Hook:        its last search FAILED (") and ", in Codex): " in report.lines[0]
    failure(log, "claude-code", FAILED_AT + timedelta(hours=1), fault="node")
    assert [record["client"] for record in cs.read_hook_records(log)] == ["claude-code", "codex"]
    assert ", in Claude Code): " in check_in(tmp_path)[0].lines[0]


def test_records_that_cannot_be_read_are_passed_over_and_left_alone(tmp_path):
    (tmp_path / "conversation-search-hook-codex.json").write_text("not json")
    (tmp_path / "conversation-search-hook-claude-code.json").write_text('["a", "list"]')
    assert cs.read_hook_records(tmp_path) == [] and cs.read_hook_records(tmp_path / "no-such-folder") == []
    cs.record_hook_ran(tmp_path, "codex")                               # nothing it can make sense of: nothing is done
    assert (tmp_path / "conversation-search-hook-codex.json").read_text() == "not json"
    assert not (tmp_path / "conversation-search-ran-codex.json").exists()
    report, works = check.build_report(env_for(tmp_path, SILL_LOG_DIR=str(tmp_path)), fallback_dirs=())
    assert f"Hook:        no failed search on record in {tmp_path}" in lines_of(report)


def test_the_check_tells_of_a_failure_the_hook_met_in_its_own_environment(recall_hook, tmp_path):
    """The hook had a setting her terminal does not have. Looking from the terminal, everything works."""
    gone = tmp_path / "plugin" / "1.5.0" / "cli" / "episodic-memory"
    payload, _ = recall_hook(prompt=PROMPT, settings={"SILL_EPISODIC_MEMORY_PATH": str(gone)})
    assert "Run `sill conversations check`" in payload["systemMessage"]      # what she is told to run
    a_working_home(tmp_path)                                                  # her terminal: the setting is not there
    report, works = check.build_report(env_for(tmp_path, SILL_LOG_DIR=str(tmp_path)), fallback_dirs=())
    said = lines_of(report)
    assert not works and report.hook_failed and report.search_works
    assert report.lines[0].startswith("Hook:        its last search FAILED (") and ", in Claude Code): " in report.lines[0]
    assert f"SILL_EPISODIC_MEMORY_PATH names a command that is not there ({gone})" in report.lines[0]
    assert "To mend it: take SILL_EPISODIC_MEMORY_PATH out of the place that hook gets it from" in said
    assert "It is not set in this terminal." in said
    assert "a search for a nonsense phrase ran and was read" in said          # from here it works, and that is said too
    assert "That hook read Claude Code's folder" not in said                  # it had the setting: it read no record
    assert f"This is the hook's own record, from the environment it ran in ({tmp_path / 'conversation-search-hook-claude-code.json'})" in said


def test_the_check_after_the_hook_could_not_find_node(her_terminal, capsys):
    home = her_terminal
    root = a_working_home(home)
    met = cs.Outcome(fault="node", node="", node_on_path=False,
                     plugin=cs.Plugin("found", root / "cli" / "episodic-memory", "claude-code", "1.6.0", root))
    when = datetime(2026, 12, 31, 9, 30, tzinfo=timezone.utc)
    cs.record_hook_fault(home / "sill-log", "codex", met, env={"PATH": "/usr/bin:/bin", "HOME": str(home)}, now=when)

    report, works = check_in(home)
    assert not works and report.search_works
    assert report.lines[:4] == [
        f"Hook:        its last search FAILED ({check._stamp(when)}, in Codex): "
        "`node` is not on the PATH this hook runs with",
        f"             The command: {root / 'cli' / 'episodic-memory'}",
        "             It looked for `node` on its PATH, and found none.",
        "             The hook's PATH: /usr/bin:/bin",
    ]
    assert report.lines[4] == ("             To mend it: install Node.js (with Homebrew: brew install node), "
                               "then quit Codex and start it again.")

    usual = home / "bin"                        # a terminal that has node, somewhere the hook does not look
    usual.mkdir()
    (usual / "node").write_text("#!/bin/sh\n")
    (usual / "node").chmod(0o755)
    report, works = check.build_report(env_for(home, PATH=str(usual)), fallback_dirs=("/opt/somewhere/bin",))
    said = lines_of(report)
    assert not works and "It looked for `node` on its PATH, and in /opt/somewhere/bin, and found none." in said
    assert (f"To mend it: make `node` reachable for the hook. In this terminal it is at {usual / 'node'}: start Codex "
            "from a terminal like this one, or put Node.js where the hook also looks") in said
    # node in a place the hook looks in too, and the hook did not find it: nothing to install
    said = lines_of(check.build_report(env_for(home, PATH=str(usual)), fallback_dirs=(str(usual),))[0])
    assert f"To mend it: `node` is at {usual / 'node'}, which is a place the hook looks in too" in said
    assert "brew install" not in said.split("Plugin:")[0]

    assert sill_cli.main(["conversations", "check"]) == 1
    out = capsys.readouterr().out
    assert "Conversation search works." not in out
    assert "From this terminal a search works. The hook's last search did not: see Hook, at the top." in out
    assert "When that is dealt with, send a message in a new session and run this check again." in out

    cs.record_hook_ran(home / "sill-log", "codex", now=datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc))
    assert sill_cli.main(["conversations", "check"]) == 0
    out = capsys.readouterr().out
    assert "Conversation search works." in out
    assert "in Codex, and its search has run since" in out and "Nothing to mend there." in out


@pytest.mark.parametrize("met,step", [
    (dict(fault="timeout", detail="10"), "What to do: start a new session in Claude Code: the pause ends with the session."),
    (dict(fault="lost"), "What to do: start a new session in Claude Code: the pause ends with the session."),
    (dict(fault="no-time", detail="4"), "What to do: nothing in conversation search. The hook's time went on something else first"),
    (dict(fault="exit", detail="1", cause="node-version", node="/opt/two/bin/node", node_on_path=True),
     "To mend it: run the plugin with the Node.js its parts were built for. That hook ran the plugin with /opt/two/bin/node."),
    (dict(fault="exit", detail="1", cause="missing-part"),
     "To mend it: quit Claude Code and start it again, so that the plugin finishes installing its own parts"),
    (dict(fault="exit", detail="1", cause="busy"), "What to do: nothing to mend. Another program had the index in use"),
    (dict(fault="complaint", cause="busy"), "What to do: nothing to mend. Another program had the index in use"),
    (dict(fault="exit", detail="1"), "What to do: the hook keeps none of the plugin's own words, because they can repeat your message."),
    (dict(fault="complaint"), "What to do: the hook keeps none of the plugin's own words, because they can repeat your message."),
    (dict(fault="unparsable"), "To mend it: update Sill (docs/UPGRADING.md)."),
    (dict(fault="unparsable", detail="3 of 3"), "To mend it: update Sill (docs/UPGRADING.md)."),
    (dict(fault="index", detail="/her/index/db.sqlite", why="EACCES"),
     "To mend it: give this user the right to read that file and to enter each folder on the way to it"),
    (dict(fault="index", detail="/her/index/db.sqlite", why="not-a-file"),
     "To mend it: something that is not a file stands where the index should be."),
    (dict(fault="index", detail="/her/index/db.sqlite", why="ENAMETOOLONG"),
     "To mend it: that path comes from the plugin's own settings"),
    (dict(fault="notes", detail="/her/logs", why="EROFS"),
     "To mend it: let this user write in /her/logs, or give the hook another folder with SILL_LOG_DIR"),
    (dict(fault="no-room", why="ENOSPC"), "To mend it: make room in the temporary folder that hook uses"),
    (dict(fault="error", detail="PermissionError", cause="not-runnable"),
     "To mend it: the plugin's command is there and cannot be run, so the install is broken: install it again."),
    (dict(fault="error", detail="ValueError"),
     "What to do: run this check again. Sill met an error of a kind it has no step for (ValueError)"),
])
def test_the_check_gives_the_step_that_mends_what_the_hook_met(tmp_path, met, step):
    root = a_working_home(tmp_path)
    plugin = cs.Plugin("found", root / "cli" / "episodic-memory", "claude-code", "1.6.0", root)
    paused = met["fault"] in ("timeout", "lost")
    cs.record_hook_fault(tmp_path / "sill-log", "claude-code", cs.Outcome(plugin=plugin, **met),
                         env={"PATH": "/opt/two/bin:/usr/bin", "HOME": str(tmp_path)}, paused=paused)
    report, works = check_in(tmp_path)
    said = lines_of(report)
    assert not works and step in said
    # "install it again" only for an install that is missing or broken
    assert ("/plugin install" in said) is (met.get("cause") in ("missing-part", "not-runnable"))
    assert ("That session makes no further search." in said) is paused
    assert "fault in Sill's own code" not in said and "passing thing" not in said
    if met in (dict(fault="exit", detail="1"), dict(fault="complaint")):
        assert "PATH=/opt/two/bin:/usr/bin " in said and said.count("conversations check") >= 1
        assert "It does not give it the hook's other settings, or the message the hook was asking with." in said
    if met.get("cause") == "node-version":
        assert "The hook's PATH: /opt/two/bin:/usr/bin" in said
        assert "It ran the plugin with `node` at /opt/two/bin/node (on its PATH)." in said
    assert "That is not the command this terminal finds" not in said     # it is the same one


def test_the_line_that_runs_the_check_as_the_hook_ran_can_be_pasted(tmp_path):
    """A folder with a space in its name, and a terminal that has no `sill` on its PATH."""
    a_working_home(tmp_path)
    failure(tmp_path / "sill-log")
    tools = tmp_path / "my tools"
    tools.mkdir()
    (tools / "sill").write_text("#!/bin/sh\n")
    (tools / "sill").chmod(0o755)
    line = next(line.strip() for line in check_in(tmp_path, PATH=str(tools))[0].lines if line.strip().startswith("PATH="))
    assert line == f"PATH=/usr/bin {shlex.quote(str(tools / 'sill'))} conversations check"
    assert shlex.split(line)[1:] == [str(tools / "sill"), "conversations", "check"]
    line = next(line.strip() for line in check_in(tmp_path)[0].lines if line.strip().startswith("PATH="))
    words = shlex.split(line)                                       # no `sill` to be found: this interpreter, by its path
    assert words[1] == sys.executable and words[2] == str(BACKEND / "sill_cli.py") and words[3:] == ["conversations", "check"]
    assert Path(words[2]).is_file()


def test_the_check_says_when_the_hook_ran_a_command_this_terminal_does_not_find(tmp_path):
    """The hook had the setting, naming an old copy that is still there. Her terminal finds the installed one."""
    a_working_home(tmp_path)
    old = tmp_path / "old-copy"
    (old / "cli").mkdir(parents=True)
    standing_in(old, VECTOR)
    hooks_plugin = cs.Plugin("found", old / "cli" / "episodic-memory", "setting", "1.5.0", old)
    cs.record_hook_fault(tmp_path / "sill-log", "codex", cs.Outcome(fault="exit", detail="1", plugin=hooks_plugin),
                         env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    said = lines_of(check_in(tmp_path)[0])
    assert f"The command: {old / 'cli' / 'episodic-memory'}" in said
    assert ("That is not the command this terminal finds (the hook had SILL_EPISODIC_MEMORY_PATH naming it): "
            "the lines under Plugin and Search are about another.") in said
    # the plugin stopped and the hook kept none of its words: the check gives the line that shows them
    assert "To see them, run this check with the hook's PATH and its setting:" in said
    assert f"SILL_EPISODIC_MEMORY_PATH={old / 'cli' / 'episodic-memory'} PATH=/usr/bin:/bin " in said


def test_a_failure_is_past_once_the_plugin_is_switched_off_or_taken_out(her_terminal, capsys):
    """She switched the plugin off because its search was failing. The check then says switched off, not broken."""
    home = her_terminal
    a_working_home(home)
    failure(home / "sill-log")
    assert sill_cli.main(["conversations", "check"]) == 1
    capsys.readouterr()
    switch_in_claude_code(home, False)
    assert sill_cli.main(["conversations", "check"]) == 2
    out = capsys.readouterr().out
    assert "Hook:        its last search failed (" in out and "FAILED" not in out
    assert "The plugin is switched off in Claude Code now, so that hook makes no search. Nothing to mend there." in out
    assert "Conversation search is switched off." in out
    (home / ".claude" / "plugins" / "installed_plugins.json").unlink()
    assert sill_cli.main(["conversations", "check"]) == 2
    assert "The plugin is no longer installed now, so that hook makes no search." in capsys.readouterr().out

    # a hook that had the setting is another matter: it still names its command, whatever Claude Code records
    named = cs.Plugin("gone", home / "old" / "cli" / "episodic-memory", "setting")
    failure(home / "sill-log", "codex", fault="gone", detail=str(named.cli), plugin=named)
    assert sill_cli.main(["conversations", "check"]) == 1
    assert "Hook:        its last search FAILED (" in capsys.readouterr().out


def test_a_failure_is_not_called_past_from_a_terminal_that_reads_another_claude_code_folder(tmp_path):
    """Her terminal has CLAUDE_CONFIG_DIR set to another profile. It cannot say what that hook would find now."""
    a_working_home(tmp_path)
    failure(tmp_path / "sill-log")
    report, works = check_in(tmp_path, CLAUDE_CONFIG_DIR=str(tmp_path / "another-profile"))
    said = lines_of(report)
    assert not works and report.hook_failed and "its last search FAILED" in report.lines[0]
    assert "Nothing to mend there" not in said and "no longer installed" not in said
    assert (f"That hook read Claude Code's folder at {tmp_path / '.claude'}. This terminal reads "
            f"{tmp_path / 'another-profile'}, so the Plugin line below is about another record.") in said


def test_whether_a_failure_is_past_is_looked_up_for_the_project_the_hook_ran_in(tmp_path):
    kiln = tmp_path / "kiln"
    kiln.mkdir()
    root = a_working_home(tmp_path)
    plugin = cs.Plugin("found", root / "cli" / "episodic-memory", "claude-code", "1.6.0", root)
    cs.record_hook_fault(tmp_path / "sill-log", "claude-code", cs.Outcome(fault="exit", detail="1", plugin=plugin),
                         env={"PATH": "/usr/bin", "HOME": str(tmp_path)}, project=kiln)
    switch_in_claude_code(tmp_path, False, project=kiln)                 # switched off for that project only
    report, works = check.build_report(env_for(tmp_path), fallback_dirs=(), project=tmp_path / "ledger")
    assert "its last search failed (" in report.lines[0] and "is switched off in Claude Code now" in report.lines[0]
    switch_in_claude_code(tmp_path, True, project=kiln)
    switch_in_claude_code(tmp_path, False)                               # off for her, and still on for that project
    report, works = check.build_report(env_for(tmp_path), fallback_dirs=(), project=tmp_path / "ledger")
    assert report.hook_failed and "its last search FAILED (" in report.lines[0]


def test_a_plugin_whose_recorded_command_is_gone_is_the_hooks_to_have_reinstalled(tmp_path):
    root = a_working_home(tmp_path)
    gone = cs.Plugin("gone", root / "old" / "cli" / "episodic-memory", "claude-code", root=root / "old")
    cs.record_hook_fault(tmp_path / "sill-log", "claude-code",
                         cs.Outcome(fault="gone", detail=str(gone.cli), plugin=gone),
                         env={"PATH": "/usr/bin", "HOME": str(tmp_path)})
    said = lines_of(check_in(tmp_path)[0])
    assert "To mend it: install it again. In Claude Code, in a session you do not need to keep" in said
    assert "The command:" not in said.split("Plugin:")[0]              # the reason already names it


# ---------------------------------------------------------------------------
# A file that is not what it should be: nothing waits on it, and nothing is printed from it
# ---------------------------------------------------------------------------

PIPES = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from scripts import conversation_check as check, conversation_search as cs
home, log = sys.argv[2], sys.argv[2] + "/sill-log"
env = {"HOME": home, "PATH": "/nowhere", "SILL_LOG_DIR": log}
cs.record_hook_ran(log, "claude-code")
records = cs.read_hook_records(log)
cs.record_hook_fault(log, "claude-code", cs.Outcome(fault="node"), env=env)
plugin = cs.find_plugin(env)
report, works = check.build_report(env, fallback_dirs=())
print(json.dumps([records, plugin.state, plugin.why, cs.begin_search(log, sys.argv[3]), cs.say_once(log, sys.argv[3]),
                  works, check.last_sync(cs.sync_log_path(env)), os.path.isfile(cs.hook_record_path(log, "claude-code")),
                  cs.index_state(env)]))
"""


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_pipe_where_a_file_should_be_holds_nothing_up(tmp_path):
    """A pipe with nobody writing to it makes an ordinary read wait for ever. A prompt must not."""
    log = tmp_path / "sill-log"
    for path in (log / "conversation-search-hook-claude-code.json", log / "conversation-search-ran-claude-code.json",
                 log / "conversation-search-hook-codex.json", log / f"conversation-search-paused-{SESSION}",
                 log / f"conversation-search-said-{SESSION}",
                 tmp_path / ".claude" / "plugins" / "installed_plugins.json", tmp_path / ".claude" / "settings.json",
                 tmp_path / ".config" / "superpowers" / "logs" / "episodic-memory.log",
                 tmp_path / ".config" / "superpowers" / "conversation-index" / "db.sqlite"):
        path.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(path)
    ran = subprocess.run([sys.executable, "-c", PIPES, str(BACKEND), str(tmp_path), SESSION],
                         capture_output=True, text=True, timeout=60, env={**os.environ, "HOME": str(tmp_path)})
    assert ran.returncode == 0, ran.stderr
    records, state, why, begun, told, works, synced, replaced, index = json.loads(ran.stdout)
    assert records == [] and (state, why) == ("unreadable", "not-a-file")
    assert begun == ["paused", ""] and told is False      # a note is known by its name: whatever is there counts
    assert works is False and synced is None and index == ["unreadable", "not-a-file"]
    assert replaced                                       # and a failure is still written down, over the pipe


def test_a_record_of_the_wrong_shape_is_no_record(tmp_path):
    """Only the fields the hook writes, each in the shape the hook gives it. Anything else: no record."""
    root = a_working_home(tmp_path)
    standing_in(root, NONE_FOUND)
    log = tmp_path / "sill-log"
    failure(log)
    path = log / "conversation-search-hook-claude-code.json"
    good = json.loads(path.read_text())
    assert len(cs.read_hook_records(log)) == 1
    for change in ({"later": True}, {"said": SECRET}, {"example": SECRET}):             # fields the hook does not write
        path.write_text(json.dumps({**good, **change}))
        record, = cs.read_hook_records(log)
        assert "later" not in record and SECRET not in json.dumps(record, default=str)
        assert SECRET not in lines_of(check_in(tmp_path)[0])                            # and the check does not raise
    for change in ({"version": 2}, {"client": "codex"}, {"at": "yesterday"}, {"at": SECRET}, {"fault": SECRET},
                   {"fault": "exit", "detail": SECRET}, {"fault": "timeout", "detail": "a while"},
                   {"cause": SECRET}, {"why": SECRET}, {"why": "two words"}, {"source": SECRET},
                   {"plugin_version": SECRET}, {"command": "/a/path\nwith a second line"}, {"command": ["a", "list"]},
                   {"node": 7}, {"path": "/usr/bin\n" + SECRET}, {"paused": "yes"}, {"node_on_path": "no"},
                   {"project": "x" * 5000}):
        path.write_text(json.dumps({**good, **change}))
        assert cs.read_hook_records(log) == [], change
        report, works = check_in(tmp_path)
        assert works and SECRET not in lines_of(report) and "no failed search on record" in report.lines[0]
    path.write_text(json.dumps(good) + " " * cs.MAX_RECORD_BYTES)                       # far larger than a record is
    assert cs.read_hook_records(log) == []
    path.unlink()
    (log / "elsewhere.json").write_text(json.dumps(good))
    path.symlink_to(log / "elsewhere.json")                                             # a link is not followed
    assert cs.read_hook_records(log) == []


def test_only_the_two_records_the_hook_writes_are_read(tmp_path):
    root = a_working_home(tmp_path)
    standing_in(root, NONE_FOUND)
    log = tmp_path / "sill-log"
    failure(log)
    good = (log / "conversation-search-hook-claude-code.json").read_text()
    (log / "conversation-search-hook-claude-code.json").unlink()
    for name in ("conversation-search-hook-old.json", "conversation-search-hook-claude-code.json.bak",
                 "conversation-search-hook-.json", "conversation-search-hook-cursor.json"):
        (log / name).write_text(good.replace('"detail": "1"', f'"said": "{SECRET}", "detail": "1"'))
    report, works = check_in(tmp_path)
    assert cs.read_hook_records(log) == [] and works
    assert "no failed search on record" in report.lines[0] and SECRET not in lines_of(report)


def test_a_search_that_ran_rewrites_nothing_it_did_not_write(tmp_path):
    """Something else stands where the record would be. It is not a record, and it is not made into one."""
    log = tmp_path / "sill-log"
    log.mkdir()
    path = log / "conversation-search-hook-claude-code.json"
    path.write_text(json.dumps({"example": SECRET}))
    cs.record_hook_ran(log, "claude-code")
    assert json.loads(path.read_text()) == {"example": SECRET}
    assert not (log / "conversation-search-ran-claude-code.json").exists()


# ---------------------------------------------------------------------------
# The check's own search, when it fails
# ---------------------------------------------------------------------------

CLOSING = "Error: Command failed with exit code 1\n"       # the plugin's wrapper adds this after any failure


def failing_with(root, stderr, code=1):
    cli = root / "cli" / "episodic-memory"
    cli.write_text(f"#!{sys.executable}\nimport sys\nsys.stderr.write({stderr!r})\nsys.exit({code})\n")
    cli.chmod(0o755)


@pytest.mark.parametrize("stderr,shown,step,reinstall", [
    ("Error searching: Error: The module '{home}/.claude/plugins/cache/a-marketplace/episodic-memory/1.6.0/"
     "node_modules/better-sqlite3/build/Release/better_sqlite3.node'\nwas compiled against a different Node.js version "
     "using\nNODE_MODULE_VERSION 131. This version of Node.js requires\nNODE_MODULE_VERSION 127.\n",
     "The plugin's own words: Error searching: Error: The module '~/…/better_sqlite3.node' was compiled against a "
     "different Node.js version using NODE_MODULE_VERSION 131. This version of Node.js requires NODE_MODULE_VERSION 127.",
     "To mend it: run the plugin with the Node.js its parts were built for.", False),
    ("node:internal/modules/esm/resolve:1\n  throw err;\n\nError [ERR_MODULE_NOT_FOUND]: Cannot find package "
     "'better-sqlite3' imported from {home}/plugin/dist/db.js\n    at packageResolve (node:internal/modules/esm/resolve:857:9)\n"
     "    at moduleResolve (node:internal/modules/esm/resolve:926:18)\n",
     "The plugin's own words: Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'better-sqlite3' imported from ~/…/db.js",
     "To mend it: quit Claude Code and start it again, so that the plugin finishes installing its own parts", True),
    ("Loading embedding model (first run may take time)...\nError searching: SqliteError: database is locked\n",
     "The plugin's own words: Error searching: SqliteError: database is locked",
     "What to do: nothing to mend. Another program had the index in use", False),
    ("Error searching: TypeError: something nobody has seen before\n",
     "The plugin's own words: Error searching: TypeError: something nobody has seen before",
     "What to do: Sill does not know this cause, so it has no step of its own to give.", False),
])
def test_the_check_gives_the_plugins_own_reason_and_a_step_for_that_cause(tmp_path, stderr, shown, step, reinstall):
    root = a_working_home(tmp_path)
    failing_with(root, stderr.replace("{home}", str(tmp_path)) + CLOSING)
    report, works = check_in(tmp_path)
    said = lines_of(report)
    assert not works and report.wrong == 1 and shown in said and step in said
    assert "Command failed with exit code" not in said           # the wrapper's closing line names no cause
    assert ("/plugin install" in said) is reinstall              # "install it again" only for an install that is broken
    assert "    at " not in said and "Loading embedding model" not in said


def test_the_plugins_words_are_cut_and_paths_under_her_home_shortened(tmp_path):
    home = str(tmp_path)
    assert check.plugin_words("") == "" and check.plugin_words("\n\n") == ""
    assert check.plugin_words(CLOSING) == "Error: Command failed with exit code 1"       # all there was
    assert check.plugin_words(f"Error: cannot open {home}/.config/superpowers/conversation-index/db.sqlite, "
                              f"nor {home}/a/b, nor {home}\n" + CLOSING, home) \
        == "Error: cannot open ~/…/db.sqlite, nor ~/a/b, nor ~"
    long = check.plugin_words("Error: " + "kiln " * 300 + "\n" + CLOSING)
    assert len(long) <= check.PLUGIN_WORDS_CHARS + 2 and long.endswith(" …")


EXCHANGE = ('Error: could not rank the results\n'
            f'  user: "{SECRET}"\n'
            '  assistant: "Noted, Maud: the blue tin."\n'
            f"{SECRET}\n"
            f'Error: while reading the exchange "{SECRET}" from {{ text: \'{SECRET}\' }} in `{SECRET}`\n'
            f"TypeError: cannot read 'node_modules/better-sqlite3' of \"{SECRET}\n")


def test_of_the_plugins_error_output_only_lines_that_are_error_messages_are_printed(tmp_path):
    """A failing search may print the exchange it was working on. None of that is the check's to show."""
    assert cs.error_lines(EXCHANGE) == [
        "Error: could not rank the results",
        "Error: while reading the exchange \"…\" from { text: '…' } in `…`",
        "TypeError: cannot read 'node_modules/better-sqlite3' of \"…",
    ]
    assert "Maud" not in check.plugin_words(EXCHANGE) and "blue tin" not in check.plugin_words(EXCHANGE)
    root = a_working_home(tmp_path)
    failing_with(root, EXCHANGE + CLOSING)
    said = lines_of(check_in(tmp_path)[0])
    assert "The plugin's own words: Error: could not rank the results Error: while reading the exchange" in said
    assert "Maud" not in said and "blue tin" not in said and "assistant:" not in said
    # it keeps a word that is plainly a path or a module, and a word's own apostrophe
    assert cs.error_lines("Error: can't open 'db.sqlite' for 'Robin and Maud'") == ["Error: can't open 'db.sqlite' for '…'"]
    assert cs.error_lines("Warning: something\n   at a stack line\nsome words\n") == []


def test_an_answer_sill_cannot_read_is_sills_to_mend_not_the_plugins(tmp_path):
    root = a_working_home(tmp_path)
    standing_in(root, "nothing this reader knows")
    said = lines_of(check_in(tmp_path)[0])
    assert "To mend it: update Sill (docs/UPGRADING.md)." in said and "/plugin install" not in said
    (root / "package.json").write_text('{"name": "episodic-memory", "version": "2.0.0"}')
    listing = tmp_path / ".claude" / "plugins" / "installed_plugins.json"
    listing.write_text(listing.read_text().replace('"version": "1.6.0"', '"version": "2.0.0"'))
    assert "Sill reads what episodic-memory 1.6.0 prints, and this is version 2.0.0" in lines_of(check_in(tmp_path)[0])


def test_an_answer_from_an_older_plugin_is_the_plugins_to_update(tmp_path):
    root = a_working_home(tmp_path)
    standing_in(root, "nothing this reader knows")
    listing = tmp_path / ".claude" / "plugins" / "installed_plugins.json"
    listing.write_text(listing.read_text().replace('"version": "1.6.0"', '"version": "1.4.2"'))
    said = lines_of(check_in(tmp_path)[0])
    assert ("To mend it: update the plugin in Claude Code (/plugin). Sill reads what episodic-memory 1.6.0 prints, "
            "and this is version 1.4.2, which is older.") in said
    assert "update Sill" not in said


def test_the_check_does_not_call_the_installed_copy_an_older_one(tmp_path):
    """The setting may name the plugin's other command file. It is the same copy."""
    root = a_working_home(tmp_path)
    other_file = root / "cli" / "episodic-memory.js"
    other_file.write_text((root / "cli" / "episodic-memory").read_text())
    other_file.chmod(0o755)
    report, works = check_in(tmp_path, SILL_EPISODIC_MEMORY_PATH=str(other_file))
    assert works and "instead of it" not in lines_of(report)


def test_the_reinstall_step_reads_as_a_sentence(tmp_path):
    record_plugin(tmp_path, with_command=False)
    said = lines_of(check_in(tmp_path)[0])
    assert "again. in Claude Code" not in said
    assert "To mend it: install it again. In Claude Code, in a session you do not need to keep, type these two lines" in said
    said = lines_of(check_in(tmp_path / "another-home")[0])
    assert "To add it: in Claude Code, in a session you do not need to keep, type these two lines" in said


# ---------------------------------------------------------------------------
# The lines the hook says
# ---------------------------------------------------------------------------

def test_the_models_line_warns_it_off_the_plugins_own_files_and_the_persons_does_not(tmp_path):
    """The model reads this line at the moment it is likeliest to go and open them."""
    record_plugin(tmp_path, with_command=False)
    outcome = cs.search("kiln shelves", limit=2, env=env_for(tmp_path), run=must_not_run)
    for paused in (False, True):
        block, line = cs.fault_lines(outcome, "/tmp/the.log", paused=paused)
        assert "Do not open the plugin's README, source or summaries in this conversation to find out why" in block
        assert "left out of the index for good" in block
        assert "`sill conversations check` and " in block and "docs/conversation-search.md are the places to look." in block
        assert "README" not in line and "\n" not in block and block.endswith("Log: /tmp/the.log")


def test_the_heading_on_every_prompt_carries_no_warning(recall_hook):
    context = context_of(recall_hook(prompt=PROMPT, episodes=VECTOR)[0])
    assert "[CONVERSATION HISTORY] The opening of the user's message in earlier exchanges, each with the file and " \
           "lines the plugin found it in:" in context
    assert "README" not in context and "Do not open" not in context and "whole exchange" not in context


def test_a_session_with_no_id_is_not_told_once_a_session_each_time(recall_hook, tmp_path):
    """Nothing is searched for it. A fault that is plain before any search is still said, each time."""
    gone = tmp_path / "plugin" / "1.5.0" / "cli" / "episodic-memory"
    said = [recall_hook(prompt=PROMPT, payload={"session_id": None}, settings={"SILL_EPISODIC_MEMORY_PATH": str(gone)})[0]
            for _ in (1, 2)]
    for payload in said:                                                   # said again: nothing remembers
        assert f"Conversation search could not run: SILL_EPISODIC_MEMORY_PATH names a command that is not there ({gone}). " \
               "Run `sill conversations check` to see what to do." in payload["systemMessage"]
        assert "once a session" not in payload["systemMessage"].lower()
        assert "once a session" not in context_of(payload).lower()


# ---------------------------------------------------------------------------
# The page for people
# ---------------------------------------------------------------------------

PAGE = (Path(__file__).resolve().parents[2] / "docs" / "conversation-search.md").read_text(encoding="utf-8")


def section(title):
    return PAGE.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]


def test_the_page_names_every_client_the_plugin_copies_from():
    opening = PAGE.split("\n## ", 1)[0]
    for client in ("Claude Code", "Codex", "Cursor", "OpenCode", "Oh My Pi"):
        assert client in opening, client


def test_the_page_gives_the_few_steps_a_person_takes_before_anything_else():
    """A person who only wants it working reads one short section, and it comes first."""
    short = section("The short version")
    for step in ("node --version", "/plugin marketplace add obra/superpowers-marketplace",
                 "/plugin install episodic-memory@superpowers-marketplace", "sill conversations check",
                 "sill conversations sync", "(#before-you-install-one-hazard)", "(#summaries)",
                 "(#leaving-a-project-out)", "does not ask first"):
        assert step in short, step
    assert PAGE.index("\n## ") == PAGE.index("\n## The short version\n")
    assert len(short.splitlines()) <= 48
    # The notes on how each statement was checked are explained once, at the end.
    assert "(#how-this-page-was-checked)" in short and PAGE.rstrip().rsplit("\n## ", 1)[1].startswith("How this page was checked\n")


def test_the_page_says_what_leaving_a_project_out_reaches_and_what_it_does_not():
    leaving = " ".join(section("Leaving a project out").split())
    assert "~/.claude/projects" in leaving and "-Users-" in leaving       # the spelling that matches, for Claude Code
    assert "Codex" in leaving and "cannot" in leaving                     # and the plain statement about Codex


def test_the_page_and_the_hook_give_the_same_figures(prompt_hook):
    page = " ".join(PAGE.split())
    hook = prompt_hook.head()
    assert f"{cs.DEFAULT_SEARCH_SECONDS} seconds" in page and "SILL_RECALL_CONVERSATION_SECONDS" in page
    assert f"{cs.DEFAULT_FLOOR} per cent" in page
    assert hook.MAX_CONVERSATIONS == 2 and "from 0 to 50" in page and "two by default" in page
    assert f"{cs.MIN_SNIPPET_CHARS} characters" in page and f"{cs.SNIPPET_CHARS} characters" in page
    assert "twelve hours" in page and cs.FORGET_SECONDS == 12 * 3600


def test_the_page_marks_what_was_run_what_was_read_and_what_is_not_established():
    """Each section about the plugin's own behaviour ends by saying where its claims come from."""
    for title in ("Install it in Claude Code", "Codex", "When a conversation becomes searchable", "Summaries",
                  "Leaving a project out", "Switching it off", "When the search cannot run"):
        assert "*Where this comes from.*" in section(title), title
    assert PAGE.count("**Not established") >= 4
