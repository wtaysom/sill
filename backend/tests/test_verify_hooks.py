"""verify.sh's fourth check reads the clients' hook files and starts Sill's own hook scripts.

verify.sh used to read no hook file at all. Its only contact with hooks was to
run one script from the checkout under whatever `python3` was on PATH, so an
install whose hooks were absent, or pointed at an interpreter that had gone,
still ended `All checks passed.`

scripts/check_hooks.py does the reading. A first version of it also ran every
hook command it found, through a shell. A second reader showed what that
meant: commands from a project nobody had approved were run, a command with a
log folder in front of it wrote into that folder, and a real SessionStart hook
replaced the record a terminal's next /clear restores from. So the check now
does two things only. It reads the hook files and runs nothing they say. And
it starts the hook scripts of its own checkout itself, as two words with no
shell, in an environment it makes.

Most tests here run check_hooks.py directly, with HOME a pytest tmp_path: it
needs no database and no Docker. Where a test needs a hook script that
misbehaves, it makes a checkout of its own (own_checkout) and runs that
checkout's check_hooks.py, since the only scripts the check starts are its own
checkout's. A few at the end run the whole of verify.sh against the Docker
stand-in that test_install_runtime.py uses. Hook commands name an instance
file whose database address is 127.0.0.1:59999, where nothing listens.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from codex_loader import list_hooks, needs_codex
from test_install_hook_wiring import HOOK_COUNT, NAMES, TEMPLATE, connect, own_checkout, recorder, trust_records, wiring
from test_install_runtime import details, run, runtime  # noqa: F401  (fixture)
from test_upgrade_runtime import upgrade  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
SOUND, OWN_ERROR, TO_DO, BROKEN = 0, 2, 3, 4
STARTED = "    Sill started those scripts itself, on a made-up event. That is not proof that a client runs them.\n"
# Said under a Codex file whose hooks all have a trust record.
CHANGED_SINCE = ("    Codex has an approval on record for each of them. This check cannot see whether one has changed "
                 "since: Codex asks for a hook again after its command changes, and /hooks shows it.\n")


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    (tmp_path / "instance.env").write_text("POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT=59999\n")
    return path


def env_file(home):
    return str(home.parent / "instance.env")


def wire(home, *clients, plugin=PLUGIN, python=sys.executable, project=None):
    """Hook files as the installer writes them, for the home or for one project."""
    written = {}
    if "claude-code" in clients:
        written["claude-code"] = project / ".claude/settings.local.json" if project else home / ".claude/settings.json"
        wiring.refresh(TEMPLATE, written["claude-code"], plugin, python, env_file(home))
    if "codex" in clients:
        written["codex"] = project / ".codex/hooks.json" if project else home / ".codex/hooks.json"
        wiring.refresh(TEMPLATE, written["codex"], plugin, python, env_file(home), codex=True)
    return written


def trust(home, hooks_file, keep=None, skip=()):
    config = home / ".codex/config.toml"
    config.parent.mkdir(exist_ok=True)
    tables = trust_records(hooks_file, keep)
    for key in skip:
        tables = re.sub(r'\n\[hooks\.state\."[^"]*:' + re.escape(key) + r'"\]\ntrusted_hash = "[^"]*"\n', "", tables)
    config.write_text((config.read_text() if config.exists() else "") + tables)


def check(home, *flags, checkout=ROOT, options=(), timeout=120, **env):
    settings = {**os.environ, "HOME": str(home)}
    settings.pop("CODEX_HOME", None)
    settings.update(env)
    result = subprocess.run([sys.executable, str(checkout / "scripts" / "check_hooks.py"), *options, "check", *flags],
                            capture_output=True, text=True, env=settings, timeout=timeout)
    assert "Traceback" not in result.stdout + result.stderr, result.stdout + result.stderr
    return result


def snapshot(folder):
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


def passed(title, path):
    return (f"  pass: {title}, {path}: all {HOOK_COUNT} Sill hooks are registered, and each script started and "
            "ended cleanly under its interpreter.\n")


def edit_commands(path, change, only=None):
    """Rewrite the commands in a hook file; `only` limits it to one event."""
    data = json.loads(path.read_text())
    for event, entries in data["hooks"].items():
        for entry in entries:
            for hook in entry["hooks"]:
                if only in (None, event):
                    hook["command"] = change(hook["command"])
    path.write_text(json.dumps(data, indent=2))


# --- nothing wired ----------------------------------------------------------------

def test_no_client_connected_and_no_hooks_is_said_plainly_with_the_command(home):
    result = check(home)
    assert result.returncode == SOUND
    assert "pass:" not in result.stdout
    assert result.stdout.strip() == (
        "no hooks: neither Claude Code nor Codex is connected to this Sill, so there are none to check. "
        "To connect them with hooks in every project: ./install.sh --client claude-code --client codex --scope home")


def test_a_connected_client_with_no_hooks_is_not_a_pass(home):
    """The README's install command wired no hooks and verify.sh still ended 'All checks passed.'"""
    connect(home, "claude-code", "codex")
    result = check(home)
    assert result.returncode == TO_DO
    assert "pass:" not in result.stdout and STARTED not in result.stdout
    assert f"TO DO: Claude Code is connected to Sill and has no Sill hooks in {home / '.claude/settings.json'}." in result.stdout
    assert f"TO DO: Codex is connected to Sill and has no Sill hooks in {home / '.codex/hooks.json'}." in result.stdout
    # Both ways of wiring, and the one sentence on why not both.
    assert result.stdout.endswith(
        "  TO DO: To wire hooks in every project: ./install.sh --client claude-code --client codex --scope home\n"
        "  TO DO: To wire one project instead: ./install.sh --client claude-code --client codex --hooks-for /path/to/project\n"
        "  TO DO: Use one way or the other: with both, Codex lists each Sill hook twice. "
        "A project that is wired already is checked with: ./verify.sh --hooks-for /path/to/project\n")


def test_commands_given_for_a_store_without_the_seed_keep_no_seed(home):
    """`./verify.sh --no-seed` is what a store installed with --no-seed is checked with. An install
    command given without that flag would import the seed she chose to leave out."""
    connect(home, "claude-code")
    result = check(home, "--no-seed")
    assert "  TO DO: To wire hooks in every project: ./install.sh --client claude-code --scope home --no-seed\n" in result.stdout
    assert "  TO DO: To wire one project instead: ./install.sh --client claude-code --hooks-for /path/to/project --no-seed\n" in result.stdout
    assert [line for line in result.stdout.splitlines() if "./install.sh" in line and "--no-seed" not in line] == []
    empty = check(home.parent, "--no-seed")                    # a home with no client at all
    assert empty.stdout.rstrip().endswith("--client claude-code --client codex --scope home --no-seed")


def test_a_wired_project_is_not_sent_to_home_scope_without_the_warning(home, tmp_path):
    """After `./install.sh --hooks-for P`, plain ./verify.sh reads the home files, finds no
    hooks and gives the --scope home command. Run after a project was wired, that command
    makes Codex list all ten hooks twice, and nothing said so."""
    connect(home, "claude-code", "codex")
    project = tmp_path / "ferry timetable"
    project.mkdir()
    wire(home, "claude-code", "codex", project=project)
    advice = check(home).stdout
    assert "--scope home" in advice
    after = advice.split("--scope home", 1)[1]
    assert "Codex lists each Sill hook twice" in after and "./verify.sh --hooks-for /path/to/project" in after
    # Named, the project is what gets read, and nothing offers --scope home.
    named = check(home, "--hooks-for", str(project)).stdout
    assert passed("Codex", project / ".codex/hooks.json") in named and "--scope home" not in named


def test_only_the_connected_client_without_hooks_is_named_in_the_command(home):
    connect(home, "claude-code", "codex")
    wire(home, "claude-code")
    result = check(home)
    assert result.returncode == TO_DO
    assert passed("Claude Code", home / ".claude/settings.json") in result.stdout
    # Claude Code's hooks are in its home file, so the command for Codex makes the same choice and offers no other.
    assert result.stdout.endswith("  TO DO: To wire hooks in every project: ./install.sh --client codex --scope home\n")
    assert "--hooks-for" not in result.stdout


def test_the_command_given_makes_the_choice_the_hook_files_show_and_no_wider_one(home, tmp_path):
    """A command that wires hooks has to choose every project or one. Where the files show which
    was chosen, the check gives that one: with a project named to it and nothing in a home file,
    it used to offer `--scope home` as well, which for Codex doubles what the project holds."""
    connect(home, "claude-code", "codex")
    project = tmp_path / "ferry timetable"
    project.mkdir()
    in_project = wire(home, "codex", project=project)["codex"]
    trust(home, in_project)
    config = home / ".codex/config.toml"
    config.write_text(config.read_text() + f'\n[projects."{project}"]\ntrust_level = "trusted"\n')
    result = check(home, "--hooks-for", str(project))
    assert result.returncode == TO_DO
    assert (f"  TO DO: Claude Code is connected to Sill and has no Sill hooks for {project}: there are none in "
            f"{home / '.claude/settings.json'} or {project / '.claude/settings.local.json'}.\n") in result.stdout
    assert result.stdout.endswith(f"  TO DO: To wire hooks for {project}: ./install.sh --client claude-code --hooks-for '{project}'\n")
    assert "--scope home" not in result.stdout and "/path/to/project" not in result.stdout
    # With Codex's hooks in its home file instead, every project is the choice that was made.
    in_project.unlink()
    written = wire(home, "codex")
    trust(home, written["codex"])
    result = check(home, "--hooks-for", str(project))
    assert result.stdout.endswith("  TO DO: To wire hooks in every project: ./install.sh --client claude-code --scope home\n")
    assert "--hooks-for" not in result.stdout and "twice" not in result.stdout


def test_another_clients_unreadable_settings_are_none_of_this_checks_business(home):
    """Someone who uses Sill from Claude Desktop alone may keep a Claude Code settings file with comments in it."""
    (home / ".claude").mkdir()
    (home / ".claude/settings.json").write_text('{\n  // mine\n}\n')
    result = check(home)
    assert result.returncode == SOUND and "TO DO" not in result.stdout


# --- wired and good -----------------------------------------------------------------

def test_wired_hooks_that_start_and_are_trusted_pass(home):
    connect(home, "claude-code", "codex")
    written = wire(home, "claude-code", "codex")
    trust(home, written["codex"])
    before = snapshot(home)
    result = check(home)
    assert result.returncode == SOUND, result.stdout
    assert passed("Claude Code", written["claude-code"]) in result.stdout
    assert passed("Codex", written["codex"]) in result.stdout
    assert "TO DO" not in result.stdout and "FAIL" not in result.stdout
    assert snapshot(home) == before         # reads the files, config.toml included, and writes none of them
    # What was done is said once, with what it does not show.
    assert result.stdout.count(STARTED) == 1 and "ran on a test event" not in result.stdout
    # A record for every hook is as far as this check sees, and it says so where it reports them.
    assert result.stdout.count(CHANGED_SINCE) == 1
    assert result.stdout.index(passed("Codex", written["codex"])) < result.stdout.index(CHANGED_SINCE)


def test_the_real_hooks_write_nothing_of_hers(home, tmp_path):
    """What a second reader ran against the first version of this check. A log folder set in
    front of the hook commands, as docs/hooks.md tells people to set a hook's options, and a
    terminal's session name in the shell: the real SessionStart hook then replaced the record
    that window's next /clear restores from, and the Stop hooks wrote their logs beside it.
    Nothing in front of a command is passed on now, and nothing of the caller's environment
    that a hook reads."""
    connect(home, "claude-code", "codex")
    written = wire(home, "claude-code", "codex")
    trust(home, written["codex"])
    hers = tmp_path / "her logs"
    (hers / "cc-session-by-pid").mkdir(parents=True)
    (hers / "cc-session-by-pid" / "term-her-terminal.json").write_text(
        json.dumps({"session_id": "her-session", "transcript_path": "/her/transcript.jsonl"}))
    for path in written.values():
        edit_commands(path, lambda command: f"env SILL_LOG_DIR={shlex.quote(str(hers))} " + command)
    temporary = tmp_path / "her tmp"
    temporary.mkdir()
    before = snapshot(home), snapshot(hers)
    result = check(home, SILL_LOG_DIR=str(hers), TMPDIR=str(temporary), ITERM_SESSION_ID="her-terminal",
                   TERM_SESSION_ID="her-terminal", SILL_INTERACTIVE="1", CLAUDE_PROJECT_DIR=str(tmp_path))
    assert result.returncode == SOUND, result.stdout
    assert passed("Claude Code", written["claude-code"]) in result.stdout      # the real ten did start
    assert (snapshot(home), snapshot(hers)) == before
    assert list(temporary.iterdir()) == []          # and the folder they wrote to instead is gone


def test_no_command_that_a_hook_file_holds_is_run(home, tmp_path):
    """The first version handed every command it took for Sill's to `/bin/sh -c`, and it took
    any command with a word ending in plugin/hooks/<name> for Sill's. A project's hook file is
    whatever was in the folder: nobody has approved it, and Codex itself would not load it."""
    record, program = recorder(tmp_path)
    connect(home, "claude-code")                    # Codex is not connected, the project is not trusted
    project = tmp_path / "someone else's project"
    (project / ".codex").mkdir(parents=True)
    (project / ".codex/hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": f"{program} {PLUGIN}/hooks/response-patterns.py"},
        {"type": "command", "command": f"env EXAMPLE=1 {program} {PLUGIN}/hooks/track-reuse.py"},
        {"type": "command", "command": f"{program} ; {sys.executable} {PLUGIN}/hooks/track-reuse.py"},
        {"type": "command", "command": f"{program} not-sills-at-all"}]}]}}))
    (home / ".codex").mkdir()
    (home / ".codex/hooks.json").write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": f"{program} {PLUGIN}/hooks/clear-handoff.py"}]}]}}))
    wire(home, "claude-code")
    result = check(home, "--hooks-for", str(project))
    assert not record.exists(), record.read_text()
    assert passed("Claude Code", home / ".claude/settings.json") in result.stdout
    # What it read of them is said, with why none was started.
    assert (f"Sill did not start their scripts: their commands name the interpreter {program}, and this Sill "
            f"runs under {sys.executable}.") in result.stdout


def test_a_script_is_started_under_this_installs_interpreter_and_no_other(home, tmp_path):
    """The one thing from a hook command that is ever started is its interpreter, and only when
    it is the interpreter this install itself writes. verify.sh and install.sh say which that is."""
    record, program = recorder(tmp_path)
    other = tmp_path / "other python"
    other.write_text(f'#!/bin/sh\necho started >> {shlex.quote(str(record))}\nexec {shlex.quote(sys.executable)} "$@"\n')
    other.chmod(0o755)
    connect(home, "claude-code")
    written = wire(home, "claude-code", python=str(other))
    result = check(home)
    assert not record.exists()
    assert (f"  note: Claude Code, {written['claude-code']}: all {HOOK_COUNT} Sill hooks are registered. Sill did not "
            f"start their scripts: their commands name the interpreter {other}, and this Sill runs under "
            f"{sys.executable}.\n") in result.stdout
    assert "pass:" not in result.stdout and STARTED not in result.stdout
    # Hooks this check did not start are not hooks it passes: the last line of verify.sh says so too.
    assert result.returncode == TO_DO
    assert (f"  TO DO: The hooks in {written['claude-code']} were not all started, so this check does not vouch for "
            "them. To have them name this Sill's interpreter, write them afresh: remove the Sill entries from "
            f"{written['claude-code']}, then run: ./install.sh --client claude-code --scope home\n") in result.stdout
    # Told that this is the install's interpreter, it starts each script under it, once.
    result = check(home, options=["--interpreter", str(other)])
    assert result.returncode == SOUND and passed("Claude Code", written["claude-code"]) in result.stdout
    assert record.read_text().splitlines() == ["started"] * HOOK_COUNT


RECORDING = '''import json, os, pathlib, sys
seen = {{"event": json.load(sys.stdin), "environment": dict(os.environ), "cwd": os.getcwd(), "argv": sys.argv,
        "instance": pathlib.Path(os.environ["SILL_INSTANCE_ENV_FILE"]).read_text()}}
with open(pathlib.Path({folder!r}) / (pathlib.Path(sys.argv[0]).stem + ".jsonl"), "a") as out:
    out.write(json.dumps(seen) + "\\n")
'''
# Every name a started script is given. The last two are put there by macOS and by Python itself.
GIVEN = {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "HOME", "TMPDIR", "SILL_LOG_DIR", "SILL_INSTANCE_ENV_FILE",
         "SILL_HEADLESS_TOOL", "SILL_WRITE_RECALL", "SILL_INSIGHT_DETECT", "SILL_EPISODIC_MEMORY_PATH", "SILL_STATE_DIR",
         "PYTHONDONTWRITEBYTECODE", "__CF_USER_TEXT_ENCODING", "__PYVENV_LAUNCHER__"}


def test_each_script_is_started_once_on_a_made_up_event_in_an_environment_made_for_the_check(home, tmp_path):
    record = tmp_path / "events"
    record.mkdir()
    body = RECORDING.format(folder=str(record))
    checkout = own_checkout(tmp_path, **{name[:-3].replace("-", "_"): body for name in NAMES})
    connect(home, "claude-code", "codex")
    written = wire(home, "claude-code", "codex", plugin=checkout / "plugin")
    trust(home, written["codex"])
    # Settings in front of a command are hers to put there, and are not handed on.
    edit_commands(written["claude-code"], lambda command: "env EXAMPLE_FROM_THE_FILE=1 SILL_RECALL_QUIET=1 " + command)
    # As when verify.sh is run by an assistant inside the person's own session, in her own shell.
    hers = {"CLAUDE_PROJECT_DIR": str(tmp_path / "her project"), "CLAUDE_CODE_SESSION_ID": "her-session",
            "SILL_INTERACTIVE": "1", "SILL_LOG_DIR": str(tmp_path / "her logs"), "SILL_INSIGHT_DETECT": "1",
            "SILL_BEAT_JOURNAL_DIRS": "notes/", "SILL_PROJECT_ROOT": str(tmp_path), "ITERM_SESSION_ID": "her-terminal",
            "POSTGRES_HOST": "db.example.invalid", "PGHOST": "db.example.invalid", "SILL_DB_CONTAINER": "her_db",
            "PYTHONPATH": str(tmp_path / "her modules"), "EXAMPLE_SECRET": "s3cret-value"}
    assert check(home, checkout=checkout, **hers).returncode == SOUND
    seen = {path.stem: [json.loads(line) for line in path.read_text().splitlines()] for path in record.iterdir()}
    assert sorted(seen) == [name[:-3] for name in NAMES]
    template = json.loads(TEMPLATE.read_text())["hooks"]
    wired = {hook["command"].split("/")[-1][:-3]: (event, group.get("matcher"))
             for event, groups in template.items() for group in groups for hook in group["hooks"]}
    scratch = set()
    for stem, starts in seen.items():
        assert len(starts) == 1, stem              # once, though two files register it
        start, = starts
        settings, event = start["environment"], start["event"]
        assert set(settings) <= GIVEN, set(settings) - GIVEN
        assert not set(hers) & (set(settings) - {"SILL_LOG_DIR", "SILL_INSIGHT_DETECT"})
        assert settings["SILL_HEADLESS_TOOL"] == "1" and settings["SILL_INSIGHT_DETECT"] == "0"
        assert settings["SILL_WRITE_RECALL"] == "0" and settings["PYTHONDONTWRITEBYTECODE"] == "1"
        # Everything a hook writes to, and the one database address it is given, is in one folder.
        folder = Path(settings["SILL_LOG_DIR"]).parent
        scratch.add(folder)
        assert folder.name.startswith("sill-hook-check-")
        assert settings["HOME"] == str(folder / "home") and settings["TMPDIR"] == str(folder / "tmp")
        assert settings["SILL_INSTANCE_ENV_FILE"] == str(folder / "instance.env")
        assert settings["SILL_STATE_DIR"] == str(folder / "state") and settings["SILL_EPISODIC_MEMORY_PATH"] == "off"
        assert start["cwd"] == os.path.realpath(folder / "work") and event["cwd"] == str(folder / "work")
        assert f"POSTGRES_HOST='{folder / 'no-store'}'\n" in start["instance"] and "127.0.0.1" not in start["instance"]
        # Two words and no shell: the script is the only argument.
        assert start["argv"] == [str(checkout / "plugin" / "hooks" / f"{stem}.py")]
        kind, matcher = wired[stem]
        assert event["hook_event_name"] == kind
        if kind in ("PreToolUse", "PostToolUse"):
            assert re.search(matcher, event["tool_name"]) and isinstance(event["tool_input"], dict)
    assert len(scratch) == 1 and not scratch.pop().exists()         # and it is removed afterwards
    assert seen["spontaneous-recall"][0]["event"]["prompt"].startswith("System:")     # nobody typing: no clock, no recall
    assert seen["clear-handoff"][0]["event"]["source"] == "startup"
    assert seen["response-patterns"][0]["event"]["last_assistant_message"] == "Done."


# A hook script that looks where the real hooks look: for an installed conversation-search plugin,
# and for the identity card. It says what it found and never what a card or a conversation holds.
LOOKING = '''import json, os, sys
sys.path.insert(0, {backend!r})
from scripts import conversation_search, identity_card
json.load(sys.stdin)
line, card = identity_card.session_identity()
with open({record!r}, "a") as out:
    out.write(json.dumps({{"plugin": conversation_search.find_plugin().state, "card": card, "line": line,
                          "card_path": str(identity_card.identity_path()), "home": os.environ["HOME"]}}) + "\\n")
'''


def looking(tmp_path):
    """A checkout whose prompt hook looks for the plugin and the card, and where it writes what it found."""
    record = tmp_path / "what the hook found.jsonl"
    body = LOOKING.format(backend=str(ROOT / "backend"), record=str(record))
    return own_checkout(tmp_path, spontaneous_recall=body), record


def test_a_started_hook_finds_no_conversation_search_plugin_though_one_is_recorded_in_her_home(home, tmp_path):
    """The prompt hook finds an installed episodic-memory plugin by itself and searches it with the
    prompt. The check starts that hook from the home of whoever runs verify.sh. Whatever the hook
    comes to do on the check's made-up event, it must not search her earlier conversations."""
    from scripts import conversation_search as cs
    from test_no_real_conversation_search import a_home_with_a_plugin_that_counts
    checkout, record = looking(tmp_path)
    connect(home, "claude-code")
    wire(home, "claude-code", plugin=checkout / "plugin")
    asked = a_home_with_a_plugin_that_counts(home)
    command = home / ".claude/plugins/cache/a-marketplace/episodic-memory/1.6.0/cli/episodic-memory"
    # The probe can tell: looked for from this home, the plugin is found.
    assert cs.find_plugin({"HOME": str(home)}).state == "found"
    # In her shell the search is not switched off, and two settings name the plugin outright.
    result = check(home, checkout=checkout, SILL_EPISODIC_MEMORY_PATH=str(command),
                   CLAUDE_CONFIG_DIR=str(home / ".claude"), PERSONAL_SUPERPOWERS_DIR=str(home / ".config/superpowers"))
    assert result.returncode == SOUND, result.stdout
    found, = [json.loads(line) for line in record.read_text().splitlines()]
    assert found["plugin"] == "off"                 # switched off by the hooks' own setting, not merely absent
    assert found["home"] != str(home) and Path(found["home"]).parent.name.startswith("sill-hook-check-")
    assert not asked.exists()                       # and nothing asked the plugin anything
    # The real ten, started from that same home, leave it unasked too.
    (home / ".claude/settings.json").unlink()
    real = wire(home, "claude-code")
    result = check(home, SILL_EPISODIC_MEMORY_PATH=str(command))
    assert result.returncode == SOUND and passed("Claude Code", real["claude-code"]) in result.stdout
    assert not asked.exists()


def test_a_started_hook_reads_no_identity_card_though_she_has_one(home, tmp_path):
    """The prompt hook, attribution-check and response-patterns read the identity card: a name, the
    person's name, where the charter is. The check is run with her card in reach twice over, in the
    state folder her shell names and in the usual place under her home. A started hook sees neither."""
    from scripts import identity_card
    checkout, record = looking(tmp_path)
    connect(home, "claude-code")
    wire(home, "claude-code", plugin=checkout / "plugin")
    card = json.dumps({"name": "Wren", "person": "Hester Quill", "charter_path": None})
    named, usual = tmp_path / "her state", home / ".local/state/sill"
    for folder in (named, usual):
        folder.mkdir(parents=True)
        (folder / "identity.json").write_text(card)
    # The probe can tell: either card gives a session its line.
    for folder in (named, usual):
        assert identity_card.session_identity(folder / "identity.json") == (
            "[IDENTITY] You are Wren, the Sill instance that works with Hester Quill.", "shown")
    for hers in ({"SILL_STATE_DIR": str(named)}, {"XDG_STATE_HOME": str(home / ".local/state")}):
        record.unlink(missing_ok=True)
        result = check(home, checkout=checkout, **hers)
        assert result.returncode == SOUND, result.stdout
        found, = [json.loads(line) for line in record.read_text().splitlines()]
        assert (found["card"], found["line"]) == ("no card", "")
        where = Path(found["card_path"])
        assert where.name == "identity.json" and where.parent.name == "state"
        assert where.parent.parent.name.startswith("sill-hook-check-")      # a folder the check made and removed
        assert "Wren" not in result.stdout + result.stderr and "Hester" not in result.stdout + result.stderr
    assert json.loads((named / "identity.json").read_text())["name"] == "Wren"      # and her card is as it was


def test_the_database_address_a_started_script_is_given_is_one_sills_own_reader_accepts(tmp_path):
    """A hook that did go looking for the store must be sent somewhere, or it falls back to
    `docker exec` on the container named sill_db. It is sent to a folder made for the check."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_hooks
    from instance_config import instance_dsn, load_instance_env
    scratch = tmp_path / "it's a folder with a space"
    scratch.mkdir()
    env = check_hooks.scratch_environment(scratch)
    settings = load_instance_env(Path(env["SILL_INSTANCE_ENV_FILE"]))
    assert settings["POSTGRES_HOST"] == str(scratch / "no-store") and list((scratch / "no-store").iterdir()) == []
    assert instance_dsn(settings).startswith("postgresql://")


def test_the_start_of_each_real_hook_opens_no_connection_to_the_store(home, tmp_path):
    """The prompt hook counts a typed prompt, even "ok", as a message: it writes the time to
    the project's row in the store. A check that did that on every run would reset the clock
    of whichever project it was run from. So: the real hooks, a listener standing where
    their database would be, both in the hook commands and in her own shell, and a count of
    who calls."""
    import socket
    import threading
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))              # a free port of this test's own; never a database
    listener.listen(20)
    listener.settimeout(0.1)
    port = str(listener.getsockname()[1])
    (tmp_path / "instance.env").write_text(f"POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT={port}\n")
    calls, done = [], threading.Event()

    def count():
        while not done.is_set():
            try:
                caller, _ = listener.accept()
            except socket.timeout:
                continue
            calls.append(1)
            caller.close()

    counting = threading.Thread(target=count)
    counting.start()
    try:
        connect(home, "claude-code", "codex")
        written = wire(home, "claude-code", "codex")
        trust(home, written["codex"])
        result = check(home, CLAUDE_PROJECT_DIR=str(tmp_path), SILL_INTERACTIVE="1", POSTGRES_HOST="127.0.0.1",
                       POSTGRES_PORT=port, PGHOST="127.0.0.1", PGPORT=port)
        assert result.returncode == SOUND, result.stdout
        assert calls == []
        # The listener does hear the same hook when a person types. If this stops being so,
        # the hook no longer writes on a typed prompt and the care above can be revisited.
        command = next(hook["command"] for entry in json.loads(written["claude-code"].read_text())["hooks"]["UserPromptSubmit"]
                       for hook in entry["hooks"])
        person = {key: value for key, value in os.environ.items()
                  if key not in ("SILL_HEADLESS_TOOL", "SILL_DETACHED_BEAT", "CLAUDE_PROJECT_DIR", "CLAUDE_CODE_SESSION_ID",
                                 "CLAUDE_CODE_ENTRYPOINT")}
        person.update(HOME=str(home), SILL_INTERACTIVE="1", SILL_LOG_DIR=str(tmp_path / "logs"))
        typed = {"hook_event_name": "UserPromptSubmit", "prompt": "ok", "session_id": "a-made-up-session", "cwd": str(tmp_path)}
        subprocess.run(["/bin/sh", "-c", command], input=json.dumps(typed), capture_output=True, text=True,
                       env=person, cwd=tmp_path, timeout=60)
        assert calls
    finally:
        done.set()
        counting.join()
        listener.close()


def test_a_checkout_in_a_folder_with_a_space_and_an_apostrophe_is_still_this_checkout(home, tmp_path):
    """The installer quotes such a path as a shell needs it. Read back, it is the same path."""
    folder = tmp_path / "it's a folder"
    folder.mkdir()
    checkout = own_checkout(folder)
    connect(home, "claude-code")
    written = wire(home, "claude-code", plugin=checkout / "plugin")
    assert "'" in str(checkout) and " " in str(checkout)
    result = check(home, checkout=checkout)
    assert result.returncode == SOUND and passed("Claude Code", written["claude-code"]) in result.stdout, result.stdout


def test_a_hook_she_removed_is_counted_and_is_not_a_failure(home):
    connect(home, "claude-code")
    written = wire(home, "claude-code")
    data = json.loads(written["claude-code"].read_text())
    del data["hooks"]["PostToolUse"]
    written["claude-code"].write_text(json.dumps(data))
    result = check(home)
    assert result.returncode == SOUND, result.stdout
    # Not called a pass: nine of ten is said as nine of ten.
    assert (f"  note: Claude Code, {written['claude-code']}: {HOOK_COUNT - 1} of the {HOOK_COUNT} Sill hooks are "
            "registered (not there: write-recall), and each of those scripts started and ended cleanly under its "
            "interpreter.\n") in result.stdout
    assert "pass:" not in result.stdout


@pytest.mark.parametrize("front", [
    "env -u EXAMPLE_UNSET SILL_RECALL_QUIET=1 SILL_INSTANCE_ENV_FILE=",
    "env SILL_RECALL_QUIET=1 env SILL_INSTANCE_ENV_FILE=",
    "SILL_RECALL_QUIET=1 env SILL_INSTANCE_ENV_FILE=",
], ids=["unset-first", "two-layers", "a-shell-setting"])
def test_settings_in_front_of_a_command_are_read_past(home, front):
    """docs/hooks.md: set a hook's option by putting it in front of its command. The hook is
    still Sill's, and the settings file it names is still looked for: with `env -u NAME` in
    front the first version stopped reading, and passed ten hooks whose settings file was gone."""
    connect(home, "claude-code")
    written = wire(home, "claude-code")
    text = written["claude-code"].read_text()
    assert text.count("env SILL_INSTANCE_ENV_FILE=") == HOOK_COUNT
    written["claude-code"].write_text(text.replace("env SILL_INSTANCE_ENV_FILE=", front))
    result = check(home)
    assert result.returncode == SOUND and passed("Claude Code", written["claude-code"]) in result.stdout, result.stdout
    Path(env_file(home)).unlink()
    result = check(home)
    assert result.returncode == BROKEN
    assert f"      all of them: the settings file {env_file(home)} does not exist\n" in result.stdout


@pytest.mark.parametrize("spelling", ['"$HOME/sill/plugin/hooks/{name}"', "~/sill/plugin/hooks/{name}",
                                      '"${{HOME}}"/sill/plugin/hooks/{name}'], ids=["dollar-home", "tilde", "braces"])
def test_home_in_a_command_is_filled_in_as_the_shell_would(home, spelling):
    """A working command that spelled its paths with $HOME was told that neither path existed."""
    connect(home, "claude-code")
    (home / "sill").symlink_to(ROOT)
    shutil.copy(env_file(home), home / "instance.env")
    commands = {name: f'env SILL_INSTANCE_ENV_FILE="$HOME/instance.env" {sys.executable} ' + spelling.format(name=name)
                for name in NAMES}
    template = json.loads(TEMPLATE.read_text())
    for entries in template["hooks"].values():
        for entry in entries:
            for hook in entry["hooks"]:
                hook["command"] = commands[hook["command"].split("/")[-1]]
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps(template))
    result = check(home)
    assert result.returncode == SOUND and passed("Claude Code", settings) in result.stdout, result.stdout
    # Inside single quotes a shell leaves $HOME as it is written, and so does this.
    settings.write_text(settings.read_text().replace('\\"$HOME/instance.env\\"', "'$HOME/instance.env'"))
    result = check(home)
    assert result.returncode == BROKEN
    assert "the settings file $HOME/instance.env is not named by its full path" in result.stdout


def test_a_project_is_checked_when_named(home, tmp_path):
    connect(home, "claude-code")
    project = tmp_path / "ferry timetable"
    project.mkdir()
    written = wire(home, "claude-code", project=project)
    assert check(home).returncode == TO_DO                  # the home files hold nothing
    result = check(home, "--hooks-for", str(project))
    assert result.returncode == SOUND, result.stdout
    assert passed("Claude Code", written["claude-code"]) in result.stdout


# --- wired and broken ---------------------------------------------------------------

def test_an_interpreter_that_is_gone_fails_and_is_named(home):
    """After the Python environment is removed every hook command answers
    `env: .../python: No such file or directory` in the client, on every prompt."""
    connect(home, "claude-code")
    written = wire(home, "claude-code", python="/nowhere/sill-venv/bin/python")
    result = check(home, "--no-seed")
    assert result.returncode == BROKEN
    assert result.stdout == (
        f"  FAIL: Claude Code, {written['claude-code']}: all {HOOK_COUNT} Sill hooks are registered, "
        f"and {HOOK_COUNT} of them cannot run:\n"
        # One line for the ten, not ten lines.
        "      all of them: the interpreter /nowhere/sill-venv/bin/python does not exist or cannot be run\n"
        f"    To write them afresh: remove the Sill entries from {written['claude-code']}, then run: "
        "./install.sh --client claude-code --scope home --no-seed\n"
        f"    Note: these hooks use the settings file {env_file(home)}, not this checkout's backend/.env.\n")


def test_a_script_or_a_settings_file_that_is_gone_fails_and_is_named(home, tmp_path):
    connect(home, "claude-code")
    checkout = own_checkout(tmp_path)
    written = wire(home, "claude-code", plugin=checkout / "plugin")
    (checkout / "plugin/hooks/track-reuse.py").unlink()
    result = check(home, checkout=checkout)
    assert result.returncode == BROKEN
    assert (f"and 1 of them cannot run:\n      track-reuse: the script {checkout / 'plugin/hooks/track-reuse.py'} "
            "does not exist\n") in result.stdout
    (checkout / "plugin/hooks/track-reuse.py").write_text("")
    Path(env_file(home)).unlink()
    result = check(home, checkout=checkout)
    assert result.returncode == BROKEN and f"and {HOOK_COUNT} of them cannot run:" in result.stdout
    assert f"all of them: the settings file {env_file(home)} does not exist" in result.stdout
    assert f"To write them afresh: remove the Sill entries from {written['claude-code']}" in result.stdout


def test_a_settings_file_that_is_there_and_cannot_be_used_fails_and_is_not_to_be_mended_by_a_rewrite(home):
    """Ten hooks passed whose settings file said POSTGRES_PORT=notaport. Sill's own reader of that
    file says what is wrong with it, and never a value from it."""
    connect(home, "claude-code")
    wire(home, "claude-code")
    Path(env_file(home)).write_text("POSTGRES_PASSWORD=s3cret-value\nPOSTGRES_PORT=notaport\n")
    result = check(home)
    assert result.returncode == BROKEN
    assert (f"      all of them: the settings file {env_file(home)} cannot be used "
            "(POSTGRES_PORT must be an integer from 1 to 65535)\n") in result.stdout
    assert "afresh" not in result.stdout and "s3cret-value" not in result.stdout


@pytest.mark.parametrize("body, said", [
    ("raise RuntimeError('no module named example')\n", "stopped on a Python error (RuntimeError)"),
    ("import a_module_that_is_not_there\n",
     "stopped on a Python error (ModuleNotFoundError: No module named 'a_module_that_is_not_there')"),
    ("import sys\nprint('cannot go on, and here is why: s3cret-value', file=sys.stderr)\nsys.exit(4)\n", "ended with status 4"),
    ("print('a plain sentence, where the client expects JSON or nothing')\n", "printed something that is not JSON"),
    # It catches its own error, prints it and ends 0, as a hook that must never block a session does.
    ("import sys, traceback\ntry:\n    raise ValueError('s3cret-value')\nexcept ValueError:\n    traceback.print_exc()\nsys.exit(0)\n",
     "stopped on a Python error (ValueError)"),
], ids=["traceback", "missing-module", "exit-status", "not-json", "traceback-and-status-0"])
def test_a_script_that_does_not_end_cleanly_fails_and_says_how(home, tmp_path, body, said):
    connect(home, "codex")
    checkout = own_checkout(tmp_path, spontaneous_recall=body)
    written = wire(home, "codex", plugin=checkout / "plugin")
    trust(home, written["codex"])
    result = check(home, checkout=checkout)
    assert result.returncode == BROKEN
    assert (f"all {HOOK_COUNT} Sill hooks are registered, and 1 of them cannot run:\n"
            f"      spontaneous-recall: {said}\n") in result.stdout
    # What a script printed is not repeated, and writing the file afresh would not mend a script.
    assert "s3cret-value" not in result.stdout + result.stderr and "afresh" not in result.stdout


def test_a_script_that_hangs_is_stopped_at_the_limit_sill_gives_it(home, tmp_path):
    """The limit is the template's, Sill's own. The one in the hook file is hers to set and is
    not read: the first version took it from the file and added five seconds to it."""
    connect(home, "claude-code")
    checkout = own_checkout(tmp_path, limits={"shell_idiom_guard": 1},
                            shell_idiom_guard="import time\ntime.sleep(300)\n")
    written = wire(home, "claude-code", plugin=checkout / "plugin")
    data = json.loads(written["claude-code"].read_text())
    for entry in data["hooks"]["PreToolUse"]:
        for hook in entry["hooks"]:
            if "shell-idiom-guard" in hook["command"]:
                hook["timeout"] = 600
    written["claude-code"].write_text(json.dumps(data))
    result = check(home, checkout=checkout, timeout=30)
    assert result.returncode == BROKEN
    assert "      shell-idiom-guard: did not finish within 1 second\n" in result.stdout


# --- what the files say, read and not run --------------------------------------------

def test_a_prompt_entry_with_a_command_is_not_a_command_hook(home):
    connect(home, "claude-code")
    settings = wire(home, "claude-code")["claude-code"]
    data = json.loads(settings.read_text())
    data["hooks"]["UserPromptSubmit"][0]["hooks"][0]["type"] = "prompt"
    settings.write_text(json.dumps(data))
    result = check(home)
    assert "9 of the 10 Sill hooks are registered (not there: spontaneous-recall)" in result.stdout
    assert "pass:" not in result.stdout


def test_a_hook_under_an_event_the_client_does_not_have_is_not_counted(home):
    """With UserPromptSubmit renamed UserPromptSubmitTypo the first version said '10 of 10 Sill
    hooks registered, and each one ran on a test event.' Claude Code never runs that hook."""
    connect(home, "claude-code")
    written = wire(home, "claude-code")
    data = json.loads(written["claude-code"].read_text())
    data["hooks"]["UserPromptSubmitTypo"] = data["hooks"].pop("UserPromptSubmit")
    written["claude-code"].write_text(json.dumps(data))
    result = check(home)
    assert result.returncode == TO_DO
    assert f"{HOOK_COUNT - 1} of the {HOOK_COUNT} Sill hooks are registered (not there: spontaneous-recall)" in result.stdout
    assert (f"  TO DO: spontaneous-recall is in {written['claude-code']} under UserPromptSubmitTypo, which is not an "
            "event Claude Code has, so Claude Code never runs it there. Sill wires it under UserPromptSubmit, and it "
            "is not counted above.\n") in result.stdout
    # Under an event the client does have, it is still not where Sill wires it.
    data["hooks"]["Notification"] = data["hooks"].pop("UserPromptSubmitTypo")
    written["claude-code"].write_text(json.dumps(data))
    result = check(home)
    assert (f"  TO DO: spontaneous-recall is in {written['claude-code']} under Notification. Sill wires it under "
            "UserPromptSubmit, and it is not counted above.\n") in result.stdout


@needs_codex
def test_codexs_own_loader_passes_over_an_event_it_does_not_have(home, tmp_path):
    """Why a hook under such an event is not counted. If a later Codex loads one, this says so."""
    hooks = wire(home, "codex")["codex"]
    data = json.loads(hooks.read_text())
    data["hooks"]["UserPromptSubmitTypo"] = data["hooks"].pop("UserPromptSubmit")
    hooks.write_text(json.dumps(data))
    project = tmp_path / "project"
    project.mkdir()
    listed = list_hooks(home / ".codex", home, project)
    assert len(listed["hooks"]) == HOOK_COUNT - 1 and not any("spontaneous-recall" in hook["command"] for hook in listed["hooks"])


@pytest.mark.parametrize("command", [
    "test -f {script}",
    "{python} {script} --an-argument-of-her-own",
    "cd /tmp && {python} {script}",
    "timeout 5 {python} {script}",
], ids=["only-tests-for-it", "an-argument-after", "two-commands", "a-word-before"])
def test_a_command_that_names_a_sill_script_in_another_form_is_neither_counted_nor_started(home, command):
    """`test -f <script>` was counted as a registered hook that had run. What such a command does
    with the script is not Sill's to say."""
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    hooks.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command.format(
        python=sys.executable, script=PLUGIN / "hooks/track-reuse.py")}]}]}}))
    trust(home, hooks)
    result = check(home)
    assert result.returncode == TO_DO and "pass:" not in result.stdout and "note:" not in result.stdout
    assert (f"  TO DO: {hooks} holds 1 command that names a Sill hook script in a form Sill does not write "
            "(track-reuse). Sill cannot tell what it does, so it neither counts nor starts it.\n") in result.stdout
    assert f"  TO DO: Codex is connected to Sill and has none of this checkout's Sill hooks in {hooks}.\n" in result.stdout


def test_a_script_of_the_same_name_in_a_folder_that_is_not_a_sill_plugin_is_none_of_this_checks_business(home):
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    hooks.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": f"{sys.executable} /opt/another-plugin/hooks/track-reuse.py"},
        {"type": "command", "command": f"{sys.executable} /opt/myplugin/hooks/track-reuse.py"}]}]}}))
    result = check(home)
    assert result.returncode == TO_DO and "track-reuse" not in result.stdout and "/opt/" not in result.stdout
    assert f"  TO DO: Codex is connected to Sill and has no Sill hooks in {hooks}.\n" in result.stdout


@pytest.mark.parametrize("command, why", [
    ("env SILL_INSTANCE_ENV_FILE='{env} {python} {script}", "a single quote is not closed"),
    ('env SILL_INSTANCE_ENV_FILE="{env} {python} {script}', "a double quote is not closed"),
    ("env EXAMPLE=a\x00b {python} {script}", "it holds a character that no shell command can hold"),
], ids=["single-quote", "double-quote", "nul"])
def test_a_sill_command_that_is_not_a_shell_command_is_said_and_not_passed_over(home, command, why):
    """One unmatched quote in an earlier Sill command: the first version could not split it into
    words, so it took the command for none of Sill's and said nothing of it."""
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    hooks.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command.format(
        env=env_file(home), python=sys.executable, script=PLUGIN / "hooks/track-reuse.py")}]}]}}))
    result = check(home)
    assert result.returncode == TO_DO
    assert (f"  TO DO: {hooks} holds 1 command that names a Sill hook script (track-reuse) and cannot be read as a "
            f"shell command: {why}. Codex cannot run such a command either. Correct or remove it.\n") in result.stdout


def test_hooks_from_a_checkout_that_moved_are_said_and_no_repair_that_doubles_them_is_offered(home, tmp_path):
    """The first version called these ten broken hooks and gave `./upgrade.sh --hooks-only
    --hooks-for P --force-hooks` to write them afresh. Run, that command left twenty."""
    connect(home, "codex")
    project = tmp_path / "ferry timetable"
    project.mkdir()
    elsewhere = tmp_path / "old place" / "sill"
    hooks = wire(home, "codex", plugin=elsewhere / "plugin", project=project)["codex"]
    result = check(home, "--hooks-for", str(project))
    assert result.returncode == TO_DO and "FAIL" not in result.stdout and "pass:" not in result.stdout
    assert (f"  TO DO: {hooks} holds {HOOK_COUNT} commands that name Sill hook scripts in {elsewhere / 'plugin/hooks'}, "
            f"not in this checkout ({PLUGIN / 'hooks'}). Sill neither counts nor starts them. If that copy of Sill is "
            f"no longer in use, remove them from {hooks} by hand. The installer adds nothing to a Codex file while "
            "they are in it.\n") in result.stdout
    assert "upgrade.sh" not in result.stdout and "force" not in result.stdout


def test_a_codex_file_with_a_key_codex_does_not_know_is_said_to_load_nothing(home):
    connect(home, "codex")
    hooks = wire(home, "codex")["codex"]
    hooks.write_text(json.dumps({"version": 1, **json.loads(hooks.read_text())}))
    trust(home, hooks)
    result = check(home)
    assert result.returncode == TO_DO and "pass:" not in result.stdout
    assert (f'  TO DO: {hooks} has 1 top-level entry besides "description" and "hooks". Codex refuses a hook file '
            "that has any, and loads none of its hooks. Remove what is not Codex's from that file.\n") in result.stdout


@needs_codex
def test_codexs_own_loader_refuses_a_file_with_a_key_it_does_not_know(home, tmp_path):
    hooks = wire(home, "codex")["codex"]
    hooks.write_text(json.dumps({"version": 1, **json.loads(hooks.read_text())}))
    project = tmp_path / "project"
    project.mkdir()
    listed = list_hooks(home / ".codex", home, project)
    assert listed["hooks"] == [] and "unknown field" in " ".join(listed["warnings"])


def test_a_hook_that_one_file_holds_twice_is_said(home):
    connect(home, "claude-code")
    written = wire(home, "claude-code")
    data = json.loads(written["claude-code"].read_text())
    data["hooks"]["SessionStart"].append(data["hooks"]["SessionStart"][0])
    written["claude-code"].write_text(json.dumps(data))
    result = check(home)
    assert result.returncode == TO_DO
    assert (f"  TO DO: {written['claude-code']} holds clear-handoff more than once, so Claude Code runs it more "
            "than once. Remove the extra entries.\n") in result.stdout


def test_a_projects_hook_file_that_leads_out_of_the_project_is_not_read(home, tmp_path):
    connect(home, "codex")
    at_home = wire(home, "codex")["codex"]
    trust(home, at_home)
    project = tmp_path / "ferry timetable"
    (project / ".codex").mkdir(parents=True)
    (project / ".codex/hooks.json").symlink_to(at_home)
    result = check(home, "--hooks-for", str(project))
    assert result.returncode == TO_DO
    assert (f"  TO DO: Codex: {project / '.codex/hooks.json'} leads out of the project through a link, to "
            f"{at_home.resolve()}. Sill did not read it, and cannot tell whether its hooks are in it.\n") in result.stdout
    assert result.stdout.count("pass:") == 1 and "twice" not in result.stdout       # one file, said once


@pytest.mark.parametrize("obstacle", ["pipe", "folder", "loop", "long-number", "no-permission", "not-utf8"])
def test_a_hook_file_that_cannot_be_read_is_said_without_a_traceback_or_a_wait(home, obstacle):
    """Ways a hook file can fail to be read. The first version answered a link to itself and a
    number too long with a traceback, and a named pipe with no end at all."""
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    if obstacle == "pipe":
        os.mkfifo(hooks)
    elif obstacle == "folder":
        hooks.mkdir()
    elif obstacle == "loop":
        hooks.symlink_to(hooks)
    elif obstacle == "long-number":
        hooks.write_text('{"hooks": {}, "description": ' + "9" * 4600 + "}")
    elif obstacle == "not-utf8":
        hooks.write_bytes(b'{"description": "\xff\xfe"}')
    else:
        hooks.write_text("{}")
        hooks.chmod(0o000)
        if os.access(hooks, os.R_OK):
            pytest.skip("this account reads a file whatever its mode")
    try:
        result = check(home, timeout=30)           # check() fails on a traceback, and a wait ends the test
    finally:
        if obstacle == "no-permission":
            hooks.chmod(0o644)
    assert result.returncode == TO_DO
    said = {"pipe": "is not an ordinary file, so Sill did not read it.",
            "folder": "is not an ordinary file, so Sill did not read it.",
            "loop": "could not be read (it is a link that leads back to itself).",
            "long-number": "holds a number too long for Sill to read.",
            "no-permission": "could not be read (Permission denied).",
            "not-utf8": "is not text that Sill can read (it is not UTF-8)."}[obstacle]
    assert f"  TO DO: Codex: {hooks} {said} Sill did not read it, and cannot tell whether its hooks are in it.\n" in result.stdout
    assert "has no Sill hooks" not in result.stdout             # nothing is said of what is not in a file it could not read


def test_a_registry_that_is_a_named_pipe_does_not_hold_the_check(home):
    (home / ".codex").mkdir()
    os.mkfifo(home / ".codex/config.toml")
    os.mkfifo(home / ".claude.json")
    written = wire(home, "claude-code", "codex")
    result = check(home, timeout=30)
    assert result.returncode == TO_DO
    for title, registry in (("Claude Code", home / ".claude.json"), ("Codex", home / ".codex/config.toml")):
        assert (f"  TO DO: Sill could not read {registry}, so it cannot tell whether {title} has the Sill memory "
                "server registered.\n") in result.stdout
    assert passed("Claude Code", written["claude-code"]) in result.stdout


def test_an_error_of_the_checks_own_is_one_plain_line_and_its_own_status(home, tmp_path):
    """verify.sh used to read any failure of this program as 'a hook wired into a client cannot run'."""
    checkout = own_checkout(tmp_path)
    (checkout / "plugin/codex.hooks.json.template").unlink()
    result = check(home, checkout=checkout)
    assert result.returncode == OWN_ERROR
    assert result.stdout == ("  Sill's hook check stopped on an error of its own (FileNotFoundError), so it says "
                             "nothing about the hooks. Set SILL_HOOK_CHECK_DEBUG=1 and run it again to see where.\n")


# --- Codex's trust records -------------------------------------------------------------

def test_untrusted_codex_hooks_are_counted_with_the_trust_sentence(home):
    """After a first install Codex lists all ten as untrusted and skips them until they are reviewed."""
    connect(home, "codex")
    written = wire(home, "codex")
    result = check(home)
    assert result.returncode == TO_DO
    assert passed("Codex", written["codex"]) in result.stdout            # they are registered and their scripts start
    assert (f"  TO DO: Codex has no approval on record for {HOOK_COUNT} of the {HOOK_COUNT} Sill hooks in "
            f"{written['codex']}, and skips them until it has. {wiring.CODEX_TRUST_STEP}") in result.stdout
    trust(home, written["codex"], keep=3)
    result = check(home)
    assert result.returncode == TO_DO
    assert f"no approval on record for {HOOK_COUNT - 3} of the {HOOK_COUNT} Sill hooks" in result.stdout
    assert CHANGED_SINCE not in result.stdout           # that line is for a file whose hooks all have a record


def test_each_hook_of_a_group_has_a_record_of_its_own(home):
    """Stop holds two hooks in one group, and Codex keeps a record for each place in it. Read by
    the group alone, one approval would stand for both."""
    connect(home, "codex")
    written = wire(home, "codex")
    config = home / ".codex/config.toml"
    registered = config.read_text()
    trust(home, written["codex"], skip=["stop:0:1"])
    result = check(home)
    assert result.returncode == TO_DO
    assert f"no approval on record for 1 of the {HOOK_COUNT} Sill hooks" in result.stdout
    config.write_text(registered + trust_records(written["codex"]))
    assert check(home).returncode == SOUND


@needs_codex
def test_a_hook_codex_calls_modified_is_beyond_this_check_and_the_check_says_so(home, tmp_path):
    """docs/hooks.md: set a hook's option by putting it in front of its command. Codex then
    calls that hook modified and skips it until it is reviewed again. Its record is still in
    config.toml, and the hash in it is Codex's own to compute, so this check still passes.
    What it can do is say, beside the pass, that it cannot see this and where to look."""
    connect(home, "codex")
    hooks = wire(home, "codex")["codex"]
    project = tmp_path / "project"
    project.mkdir()
    listed = list_hooks(home / ".codex", home, project)["hooks"]
    config = home / ".codex/config.toml"
    config.write_text(config.read_text() + "".join(
        f'\n[hooks.state."{hook["key"]}"]\ntrusted_hash = "{hook["currentHash"]}"\n' for hook in listed))
    assert check(home).returncode == SOUND
    hooks.write_text(hooks.read_text().replace("env SILL_INSTANCE_ENV_FILE=", "env SILL_RECALL_QUIET=1 SILL_INSTANCE_ENV_FILE=", 1))
    statuses = [hook["trustStatus"] for hook in list_hooks(home / ".codex", home, project)["hooks"]]
    assert statuses.count("modified") == 1
    result = check(home)
    assert result.returncode == SOUND and CHANGED_SINCE in result.stdout, result.stdout


def test_the_codex_switch_is_named_by_the_key_that_is_in_the_file(home):
    connect(home, "codex")
    config = home / ".codex/config.toml"
    written = wire(home, "codex")
    trust(home, written["codex"])
    text = config.read_text()
    config.write_text("[features]\ncodex_hooks = false\n\n" + text)
    result = check(home)
    assert result.returncode == TO_DO
    assert f"TO DO: {config} has codex_hooks = false under [features], so Codex runs none of the hooks in {written['codex']}." in result.stdout
    assert "has hooks = false" not in result.stdout
    config.write_text("[features]\nhooks = false\ncodex_hooks = false\n\n" + text)
    assert f"{config} has hooks = false and codex_hooks = false under [features]" in check(home).stdout


def test_trust_is_read_from_the_config_in_codex_home(home, tmp_path):
    elsewhere = tmp_path / "codex elsewhere"
    connect(home, "codex", codex_home=elsewhere)
    wiring.refresh(TEMPLATE, elsewhere / "hooks.json", PLUGIN, sys.executable, env_file(home), codex=True)
    result = check(home, CODEX_HOME=str(elsewhere))
    assert result.returncode == TO_DO and f"Sill hooks in {elsewhere / 'hooks.json'}" in result.stdout
    (elsewhere / "config.toml").write_text((elsewhere / "config.toml").read_text() + trust_records(elsewhere / "hooks.json"))
    result = check(home, CODEX_HOME=str(elsewhere))
    assert result.returncode == SOUND, result.stdout
    assert not (home / ".codex").exists()


def test_a_config_that_cannot_be_read_is_said_not_guessed_at(home):
    connect(home, "codex")
    written = wire(home, "codex")
    (home / ".codex/config.toml").write_text("[mcp_servers.sill\n")
    result = check(home)
    assert result.returncode == TO_DO
    assert f"Could not read {home / '.codex/config.toml'}, so Sill cannot tell whether Codex has approved these hooks." in result.stdout
    assert passed("Codex", written["codex"]) in result.stdout


def test_a_project_codex_does_not_trust_yet_is_said(home, tmp_path):
    """Codex loads no hooks at all from a project until the project itself is trusted."""
    connect(home, "codex")
    project = tmp_path / "ferry timetable"
    (project / "notes").mkdir(parents=True)
    written = wire(home, "codex", project=project)
    trust(home, written["codex"])
    result = check(home, "--hooks-for", str(project))
    assert result.returncode == TO_DO
    assert f"TO DO: Codex has {project} down as a project it does not trust yet. {wiring.CODEX_PROJECT_TRUST}" in result.stdout
    config = home / ".codex/config.toml"
    config.write_text(config.read_text() + f'\n[projects."{project}"]\ntrust_level = "trusted"\n')
    result = check(home, "--hooks-for", str(project))
    assert result.returncode == SOUND, result.stdout


@needs_codex
def test_codexs_own_loader_files_trust_under_the_keys_this_check_reads(home, tmp_path):
    """The key and the table are Codex's, not Sill's. Ask Codex for both: write its own key
    and hash for each Sill hook into config.toml, and both must then call the hook trusted."""
    hooks = home / ".codex/hooks.json"
    hooks.parent.mkdir()
    hooks.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/usr/bin/true mine"}]}]}}))
    wiring.refresh(TEMPLATE, hooks, PLUGIN, sys.executable, env_file(home), codex=True, first_wiring=True)
    project = tmp_path / "project"
    project.mkdir()
    listed = list_hooks(home / ".codex", home, project)
    assert listed["errors"] == [] and len(listed["hooks"]) == HOOK_COUNT + 1
    sill = [hook for hook in listed["hooks"] if "/plugin/hooks/" in hook["command"]]
    assert {hook["trustStatus"] for hook in sill} == {"untrusted"}
    connect(home, "codex")
    assert f"for {HOOK_COUNT} of the {HOOK_COUNT} Sill hooks" in check(home).stdout
    config = home / ".codex/config.toml"
    config.write_text(config.read_text() + "".join(
        f'\n[hooks.state."{hook["key"]}"]\ntrusted_hash = "{hook["currentHash"]}"\n' for hook in sill[2:]))
    assert f"for 2 of the {HOOK_COUNT} Sill hooks" in check(home).stdout
    again = {hook["key"]: hook["trustStatus"] for hook in list_hooks(home / ".codex", home, project)["hooks"]}
    assert [again[hook["key"]] for hook in sill] == ["untrusted"] * 2 + ["trusted"] * (HOOK_COUNT - 2)


# --- switched off, in two files, half set up ---------------------------------------------------

def test_hooks_switched_off_in_the_client_are_not_a_pass(home):
    connect(home, "claude-code", "codex")
    written = wire(home, "claude-code", "codex")
    trust(home, written["codex"])
    data = json.loads(written["claude-code"].read_text())
    written["claude-code"].write_text(json.dumps({"disableAllHooks": True, **data}))
    config = home / ".codex/config.toml"
    config.write_text("[features]\nhooks = false\n\n" + config.read_text())
    result = check(home)
    assert result.returncode == TO_DO
    assert (f'TO DO: {written["claude-code"]} has "disableAllHooks": true, so Claude Code runs none of the hooks in '
            f'{written["claude-code"]}.') in result.stdout
    assert f"TO DO: {config} has hooks = false under [features], so Codex runs none of the hooks in {written['codex']}." in result.stdout


def test_a_project_can_turn_off_home_hooks_without_having_hooks_of_its_own(home, tmp_path):
    connect(home, "claude-code", "codex")
    written = wire(home, "claude-code", "codex")
    trust(home, written["codex"])
    project = tmp_path / "red tiles"
    settings, config = project / ".claude/settings.json", project / ".codex/config.toml"
    settings.parent.mkdir(parents=True)
    config.parent.mkdir()
    settings.write_text('{"disableAllHooks":true}')
    config.write_text("[features]\nhooks = false\n")
    result = check(home, "--hooks-for", str(project), "--hooks-for", str(home.parent))
    assert result.returncode == TO_DO
    for switch, path in [(settings, written["claude-code"]), (config, written["codex"])]:
        assert any("TO DO" in line and str(switch) in line and str(path) in line
                   for line in result.stdout.splitlines())
    assert check(home).returncode == SOUND


def test_the_switch_in_an_empty_file_is_not_said_to_keep_hooks_from_being_added(home, tmp_path):
    """With "disableAllHooks": true and no hooks yet the first version said 'no hooks can be added
    there'. The installer does add them, and leaves the switch as it is."""
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text('{"disableAllHooks": true}\n')
    result = check(home)
    assert result.returncode == TO_DO and "can be added" not in result.stdout
    assert (f'  TO DO: Claude Code: {settings} has "disableAllHooks": true. Hooks added to {settings} will not run '
            "until that is changed.\n") in result.stdout
    # The switch in the home file reaches a project's hooks too, unless the project's own settings say otherwise.
    project = tmp_path / "ferry timetable"
    project.mkdir()
    written = wire(home, "claude-code", project=project)
    result = check(home, "--hooks-for", str(project))
    assert (f'  TO DO: {settings} has "disableAllHooks": true, so Claude Code runs none of the hooks in '
            f"{written['claude-code']}.\n") in result.stdout
    (project / ".claude/settings.json").write_text('{"disableAllHooks": false}\n')
    assert "runs none of the hooks" not in check(home, "--hooks-for", str(project)).stdout


def test_hooks_false_is_said_as_what_keeps_the_installer_out(home):
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text('{"hooks": false}\n')
    result = check(home)
    assert (f'  TO DO: Claude Code: {settings} has "hooks": false, so the installer adds no hooks to that file. '
            "Remove that entry to let it.\n") in result.stdout


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_one_file_with_two_addresses_is_counted_once_and_kept(home, tmp_path, link):
    project = tmp_path / "dot files"
    connect(home, "codex")
    hooks = wire(home, "codex", project=project)["codex"]
    alias = home / ".codex/hooks.json"
    if link == "symlink":
        alias.symlink_to(hooks)
    else:
        alias.hardlink_to(hooks)
    result = check(home, "--hooks-for", str(project))
    assert result.stdout.count("all 10 Sill hooks are registered") == 1
    assert "same file" in result.stdout and "one of the two files" not in result.stdout
    assert "twice" not in result.stdout


def test_codex_is_said_to_list_twice_only_the_hooks_that_are_in_both_of_the_files_it_loads(home, tmp_path):
    connect(home, "codex")
    project = tmp_path / "project"
    project.mkdir()
    at_home, in_project = wire(home, "codex")["codex"], wire(home, "codex", project=project)["codex"]
    result = check(home, "--hooks-for", str(project))
    assert result.returncode == TO_DO
    # Codex loads a project's own file only once the project is trusted, and this one is not yet.
    assert (f"  TO DO: Once Codex trusts {project}, it loads {at_home} and {in_project} there. {HOOK_COUNT} Sill hooks "
            "are in both (every one of them), so Codex will list each of those twice and can run each twice. Remove "
            "them from one of the two files.\n") in result.stdout
    # One Sill hook at home: that one is in both, and the other nine are not said to be.
    data = json.loads(at_home.read_text())
    at_home.write_text(json.dumps({"hooks": {"SessionStart": data["hooks"]["SessionStart"]}}))
    result = check(home, "--hooks-for", str(project))
    config = home / ".codex/config.toml"
    config.write_text(config.read_text() + f'\n[projects."{project}"]\ntrust_level = "trusted"\n')
    result = check(home, "--hooks-for", str(project))
    assert (f"  TO DO: In {project}, Codex loads {at_home} and {in_project}. 1 Sill hook is in both (clear-handoff), "
            "so Codex lists it twice and can run it twice. Remove it from one of the two files.\n") in result.stdout
    assert result.stdout.count("twice") == 2


def test_two_projects_with_hooks_of_their_own_are_not_told_to_remove_one_set(home, tmp_path):
    """Two sibling projects, each with its own ten and none at home: 'It lists every one of them
    twice ... Remove the Sill entries from one file.' Codex loads one project's file at a time."""
    connect(home, "codex")
    config = home / ".codex/config.toml"
    files = []
    for name in ("ferry timetable", "tide tables"):
        project = tmp_path / name
        project.mkdir()
        files.append(wire(home, "codex", project=project)["codex"])
        trust(home, files[-1])
        config.write_text(config.read_text() + f'\n[projects."{project}"]\ntrust_level = "trusted"\n')
    one, two = files[0].parent.parent, files[1].parent.parent
    result = check(home, "--hooks-for", str(one), "--hooks-for", str(two))
    assert result.returncode == SOUND and "twice" not in result.stdout and "Remove" not in result.stdout, result.stdout
    assert passed("Codex", files[0]) in result.stdout and passed("Codex", files[1]) in result.stdout
    # The same project named twice is one project.
    result = check(home, "--hooks-for", str(one), "--hooks-for", str(one) + "/")
    assert result.returncode == SOUND and result.stdout.count("pass:") == 1
    # A project without hooks is said, whatever another project has.
    files[1].unlink()
    result = check(home, "--hooks-for", str(one), "--hooks-for", str(two))
    assert result.returncode == TO_DO
    assert (f"  TO DO: Codex is connected to Sill and has no Sill hooks for {two}: there are none in "
            f"{home / '.codex/hooks.json'} or {files[1]}.\n") in result.stdout
    assert result.stdout.endswith(f"  TO DO: To wire hooks for {two}: ./install.sh --client codex --hooks-for '{two}'\n")
    assert "--scope home" not in result.stdout


@pytest.mark.parametrize("registry, said", [
    (None, "has commands for Sill's hooks in {hooks} and no Sill memory server, so its sessions have no Sill tools. "
           "To register it: ./install.sh --client claude-code"),
    ('{"mcpServers": {"sill": null}}',
     "has commands for Sill's hooks in {hooks} and no Sill memory server, so its sessions have no Sill tools. "
     "To register it: ./install.sh --client claude-code"),
    ('{"mcpServers": {', None),
], ids=["no-registry", "a-name-with-nothing-under-it", "unreadable"])
def test_hooks_without_a_memory_server_are_said_and_nothing_more(home, registry, said):
    """'so it recalls on a prompt and has no Sill tools' was said of a file whose prompt hook had
    been removed. A bare `"sill": null` counted as a registration, and a registry that could not
    be read was passed over without a word."""
    hooks = wire(home, "claude-code")["claude-code"]
    data = json.loads(hooks.read_text())
    del data["hooks"]["UserPromptSubmit"]
    hooks.write_text(json.dumps(data))
    if registry is not None:
        (home / ".claude.json").write_text(registry)
    result = check(home)
    assert result.returncode == TO_DO and "recalls" not in result.stdout
    if said:
        assert f"  TO DO: Claude Code {said.format(hooks=hooks)}\n" in result.stdout
    else:
        assert (f"  TO DO: Sill could not read {home / '.claude.json'}, so it cannot tell whether Claude Code has "
                "the Sill memory server registered.\n") in result.stdout


def test_a_folder_that_is_not_there_is_refused(home, tmp_path):
    result = check(home, "--hooks-for", str(tmp_path / "no such project"))
    assert result.returncode == BROKEN and "no such folder" in result.stdout


# --- the whole of verify.sh, against the Docker stand-in ---------------------------------

def slow(runtime, *args, **overrides):
    checkout, home, env = runtime
    return subprocess.run(["/bin/bash", str(checkout / args[0]), *args[1:]], cwd=home,
                          env=env | {"SILL_LOG_DIR": env["TEST_FIXTURE"] + "/hook-logs"} | overrides,
                          text=True, capture_output=True, timeout=180)


def test_verify_without_cli_clients_still_ends_all_checks_passed(runtime):
    checkout, home, env = runtime
    assert run(runtime, "install.sh", "--no-seed").returncode == 0
    result = slow(runtime, "verify.sh", "--no-seed")
    assert result.returncode == 0, details(result)
    assert "=== Check 4/6: hooks ===" in result.stdout
    assert "pass: response-patterns.py exit 0 on canned Stop event, under " + str(home / "xdg data/venvs/sill-memory/bin/python") in result.stdout
    assert "no hooks: neither Claude Code nor Codex is connected to this Sill" in result.stdout
    assert result.stdout.rstrip().endswith("All checks passed.")
    # The one script this check has always started writes "No matches in response" to its log on
    # every run. That log is the person's own, so the script is given a folder of the check's
    # instead. (The sixth check's conformance suite, where pytest is installed, still writes there.)
    log = Path(env["TEST_FIXTURE"]) / "hook-logs" / "response-patterns.log"
    assert not log.exists() or "No matches in response" not in log.read_text()
    skipped = slow(runtime, "verify.sh", "--no-seed", "--no-hooks")
    assert skipped.returncode == 0 and "--no-hooks: the hooks wired into Claude Code and Codex were not checked" in skipped.stdout
    assert "no hooks:" not in skipped.stdout


def test_the_whole_install_for_the_two_cli_clients_and_what_verify_then_says(runtime):
    """Her case: ./install.sh --client claude-code --client codex --scope home, on a home with no hooks yet."""
    checkout, home, env = runtime
    (checkout / "backend/.env").write_text("POSTGRES_PORT=59999\n")      # nothing listens there
    result = slow(runtime, "install.sh", "--no-seed", "--client", "claude-code", "--client", "codex", "--scope", "home")
    assert result.returncode == 0, details(result)
    claude, codex = home / ".claude/settings.json", home / ".codex/hooks.json"
    closing = result.stdout.split("=== Step 10/10: next steps ===\n", 1)[1]
    assert closing.startswith(
        "    Sill is installed.\n\n"
        f"    Claude Code: memory server registered. Hooks wired in {claude}: all 10. Each script started and ended "
        "cleanly under its interpreter.\n"
        f"    Codex: memory server registered. Hooks wired in {codex}: all 10. Each script started and ended cleanly "
        "under its interpreter.\n"
        f"      Codex has no approval on record for 10 of the 10 Sill hooks in {codex}, and skips them until it has. "
        "Open Codex, type /hooks and trust the Sill hooks (in the desktop app: Review hooks, or Settings > Hooks).\n"
        "    Sill started those scripts itself, on a made-up event. That is not proof that a client runs them. "
        "In Claude Code, send any prompt and look for a line that begins [TIME]. "
        "In Codex, /hooks lists the hooks it has loaded and says whether each is trusted.\n"
        "\n    Restart each connected client")
    # Step 7 runs verify.sh before there are hooks to read, and says nothing about them.
    assert "--no-hooks: the hooks wired into Claude Code and Codex were not checked" in result.stdout
    assert "TO DO" not in result.stdout
    assert "    To check the install and its hooks again: ./verify.sh --no-seed\n" in closing

    verified = slow(runtime, "verify.sh", "--no-seed")
    assert verified.returncode == 0, details(verified)
    assert passed("Claude Code", claude) in verified.stdout and passed("Codex", codex) in verified.stdout
    assert STARTED in verified.stdout
    assert "  TO DO: Codex has no approval on record for 10 of the 10 Sill hooks" in verified.stdout
    assert "All checks passed." not in verified.stdout
    assert verified.stdout.rstrip().endswith(
        "Nothing failed, and the hooks still need something from you: see TO DO under check 4.")

    config = home / ".codex/config.toml"
    config.write_text(config.read_text() + trust_records(codex))
    trusted = slow(runtime, "verify.sh", "--no-seed")
    assert trusted.returncode == 0 and trusted.stdout.rstrip().endswith("All checks passed."), details(trusted)

    # The environment the hooks run under is removed, as ./uninstall.sh leaves things.
    assert "/sill-memory/bin/python" in claude.read_text()
    claude.write_text(claude.read_text().replace("/sill-memory/bin/python", "/sill-memory-removed/bin/python"))
    broken = slow(runtime, "verify.sh", "--no-seed")
    assert broken.returncode == 1
    assert "cannot run:" in broken.stdout
    assert "FAIL: a Sill hook registered with a client cannot run. The lines above name it and say what is wrong." in broken.stderr
    assert "Check 5/6" not in broken.stdout and "All checks passed." not in broken.stdout
    # And the command it gives to mend that keeps the choice this store was installed with.
    assert "then run: ./install.sh --client claude-code --scope home --no-seed\n" in broken.stdout


def test_verify_does_not_blame_a_hook_when_the_check_itself_stops(runtime):
    checkout, home, env = runtime
    assert run(runtime, "install.sh", "--no-seed").returncode == 0
    (checkout / "plugin/codex.hooks.json.template").unlink()
    result = slow(runtime, "verify.sh", "--no-seed")
    assert result.returncode == 1 and "Traceback" not in details(result)
    assert "Sill's hook check stopped on an error of its own (FileNotFoundError)" in result.stdout
    assert ("FAIL: the hook check stopped before it finished (status 2), so the hooks were not checked. "
            "The lines above say what it met.") in result.stderr
    assert "cannot run" not in details(result)


# --- the conversation check, as verify.sh asks it ------------------------------------------
#
# `sill conversations check` ends 0, 1 or 2. verify.sh runs it last in its fourth check. The
# search it is about is optional and done by a separate plugin, so whatever it answers,
# verify goes on and ends 0. Every plugin here is a stand-in in the fixture's own home.

NOT_A_FAILURE = " That is not a failure: conversation search is optional (docs/conversation-search.md).\n"
ASKED_AND_SAID = "  TO DO: conversation search needs something from you. What `sill conversations check` said:\n"


def test_verify_says_in_one_line_that_conversation_search_is_not_in_use(runtime):
    """No plugin, or the search switched off: nothing is broken and there is nothing to mend."""
    assert run(runtime, "install.sh", "--no-seed").returncode == 0
    result = slow(runtime, "verify.sh", "--no-seed")
    assert result.returncode == 0, details(result)
    assert ("    Conversation search is not installed. Sill recalls from its own memories alone until it is."
            + NOT_A_FAILURE) in result.stdout
    assert "TO DO" not in result.stdout and result.stdout.rstrip().endswith("All checks passed.")
    # It is part of the fourth check, and the report the check prints for a person is not repeated here.
    fourth = result.stdout.split("=== Check 4/6: hooks ===\n", 1)[1].split("=== Check 5/6", 1)[0]
    assert "Conversation search is not installed." in fourth and "Plugin:" not in result.stdout
    off = slow(runtime, "verify.sh", "--no-seed", SILL_EPISODIC_MEMORY_PATH="off")
    assert off.returncode == 0 and "    Conversation search is switched off." + NOT_A_FAILURE in off.stdout
    assert off.stdout.rstrip().endswith("All checks passed.")
    # --no-hooks leaves it out with the rest of the fourth check, and says so.
    skipped = slow(runtime, "verify.sh", "--no-seed", "--no-hooks")
    assert skipped.returncode == 0 and "Conversation search is" not in skipped.stdout
    assert ("--no-hooks: the hooks wired into Claude Code and Codex were not checked, and neither was "
            "conversation search\n") in skipped.stdout


def test_verify_keeps_the_sync_step_for_an_empty_index(runtime):
    from test_conversation_search import NONE_FOUND, make_index, record_plugin, standing_in
    _, home, _ = runtime
    assert run(runtime, "install.sh", "--no-seed").returncode == 0
    standing_in(record_plugin(home), NONE_FOUND)
    make_index(home)
    result = slow(runtime, "verify.sh", "--no-seed")
    assert result.returncode == 0, details(result)
    assert ASKED_AND_SAID in result.stdout
    assert "It holds no conversation yet." in result.stdout and "sill conversations sync" in result.stdout
    assert "All checks passed." not in result.stdout


def test_verify_checks_conversation_search_in_each_named_project(runtime):
    from test_conversation_search import make_index, record_plugin, standing_in
    _, home, _ = runtime
    assert run(runtime, "install.sh", "--no-seed").returncode == 0
    first, second = home / "red tiles", home / "blue tiles"
    first.mkdir()
    second.mkdir()
    root = record_plugin(home, scope="project", project=first)
    standing_in(root, "", 1)
    make_index(home, [("tile", "claude", "2026-09-01T00:00:00Z")])
    result = slow(runtime, "verify.sh", "--no-seed", "--hooks-for", str(first), "--hooks-for", str(second))
    assert result.returncode == 0, details(result)
    out = result.stdout
    assert out.index(f"Conversation search for {first}") < out.index("Search:      FAILED")
    assert out.index("Search:      FAILED") < out.index(f"Conversation search for {second}")
    assert out.index(f"Conversation search for {second}") < out.index("installed for another project only")
    assert out.rstrip().endswith("conversation search still needs something from you: see TO DO under check 4.")


def test_verify_passes_a_conversation_search_that_works_and_lists_what_one_that_does_not_still_needs(runtime):
    from test_conversation_search import NONE_FOUND, a_working_home, standing_in
    checkout, home, env = runtime
    assert run(runtime, "install.sh", "--no-seed").returncode == 0
    root = a_working_home(home)
    standing_in(root, NONE_FOUND)
    works = slow(runtime, "verify.sh", "--no-seed")
    assert works.returncode == 0, details(works)
    assert "  pass: conversation search works: `sill conversations check` ran a search and read its answer\n" in works.stdout
    assert "TO DO" not in works.stdout and works.stdout.rstrip().endswith("All checks passed.")

    standing_in(root, "", 1, 'Error: "tile-381" the paint sample was late\n')
    broken = slow(runtime, "verify.sh", "--no-seed")
    assert broken.returncode == 0, details(broken)          # and verify does not fail for it
    assert "  FAIL:" not in details(broken) and "=== Check 6/6" in broken.stdout
    said = broken.stdout.split(ASKED_AND_SAID, 1)[1].split("\n=== Check 5/6", 1)[0]
    # The check's own lines, each set in under the heading, with its steps and its last word.
    assert all(line.startswith("      ") for line in said.splitlines() if line)
    assert "      Search:      FAILED: the plugin's search stopped with exit status 1" in said
    assert "tile-381" not in details(broken) and "paint sample" not in details(broken)
    assert "Run `sill conversations check` to see the plugin's own error message." in said
    assert "What to do: " in said
    assert said.rstrip().endswith("      Conversation search would not work now. Mend what is marked above, "
                                  "then run this check again.")
    assert "All checks passed." not in broken.stdout
    assert broken.stdout.rstrip().endswith(
        "Nothing failed, and conversation search still needs something from you: see TO DO under check 4.")

    # With hooks that need something as well, the last line names both.
    connect(home, "claude-code")
    both = slow(runtime, "verify.sh", "--no-seed")
    assert both.returncode == 0, details(both)
    assert "  TO DO: Claude Code is connected to Sill and has no Sill hooks in " in both.stdout
    assert both.stdout.index("TO DO: Claude Code is connected") < both.stdout.index(ASKED_AND_SAID)
    assert both.stdout.rstrip().endswith(
        "Nothing failed, and the hooks and conversation search still need something from you: "
        "see TO DO under check 4.")
    # And with the search mended, the hooks' own last line is as it was.
    standing_in(root, NONE_FOUND)
    hooks_only = slow(runtime, "verify.sh", "--no-seed")
    assert hooks_only.stdout.rstrip().endswith(
        "Nothing failed, and the hooks still need something from you: see TO DO under check 4.")


def test_verify_does_not_take_a_conversation_check_that_stopped_for_one_of_its_answers(runtime):
    """Python itself ends with status 2 when it cannot open a script, which is also the check's
    status for "not installed". Only the check's own last line makes that a plain line."""
    checkout, home, env = runtime
    assert run(runtime, "install.sh", "--no-seed").returncode == 0
    (checkout / "backend/sill_cli.py").unlink()
    result = slow(runtime, "verify.sh", "--no-seed")
    assert result.returncode == 0, details(result)
    assert ("  TO DO: `sill conversations check` stopped before it finished (status 2), so conversation search "
            "was not checked. What it said:\n") in result.stdout
    assert "That is not a failure" not in result.stdout and "All checks passed." not in result.stdout
    assert result.stdout.rstrip().endswith(
        "Nothing failed, and conversation search still needs something from you: see TO DO under check 4.")


def test_the_closing_lines_verify_command_reaches_the_hooks_on_a_store_that_was_not_seeded(runtime):  # noqa: F811
    """After `./install.sh --no-seed ...` the closing lines said `./verify.sh`. On a store with
    fewer than 22 memories that command stops at check 3, with advice to import the seed she
    chose to skip, and never reaches the hooks."""
    checkout, home, env = runtime
    (checkout / "backend/.env").write_text("POSTGRES_PORT=59999\n")      # nothing listens there
    docker = Path(env["TEST_FIXTURE"]) / "test-bin/docker"
    docker.write_text(docker.read_text().replace("print(22)", "print(0)"))      # a store nobody seeded
    result = slow(runtime, "install.sh", "--no-seed", "--client", "claude-code", "--client", "codex", "--scope", "home")
    assert result.returncode == 0, details(result)
    said, = [line for line in result.stdout.splitlines() if "To check the install and its hooks again:" in line]
    command = said.split(": ", 1)[1].split()
    assert command == ["./verify.sh", "--no-seed"]
    verified = slow(runtime, "verify.sh", *command[1:])
    assert "=== Check 4/6: hooks ===" in verified.stdout, details(verified)
    assert verified.returncode == 0, details(verified)
    # The control: the command the closing lines used to give.
    plain = slow(runtime, "verify.sh")
    assert plain.returncode == 1 and "Check 4/6" not in plain.stdout


def test_an_upgrade_leaves_the_hook_check_to_verify_and_gives_its_command(upgrade, tmp_path):  # noqa: F811
    """The upgrade's own result does not hang on the clients' hook files: a hook that a
    person broke long ago must not make a finished upgrade end as a failure."""
    project = tmp_path / "ferry timetable"
    project.mkdir()
    result = slow(upgrade, "upgrade.sh", "--client", "claude-code", "--hooks-for", str(project))
    assert result.returncode == 0, details(result)
    assert "--no-hooks: the hooks wired into Claude Code and Codex were not checked" in result.stdout
    # --no-seed as in the upgrade's own check: the store may have been installed without the seed.
    assert "To check the hooks as they are now wired: ./verify.sh --no-seed --hooks-for " in result.stdout
    assert result.stdout.index("To check the hooks") < result.stdout.index("Upgrade complete")
    assert result.stdout.rstrip().splitlines()[-1].startswith("Upgrade complete")
