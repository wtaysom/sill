"""install.sh ends with hooks wired for the selected clients, or says why not.

A reader ran the v0.3.2 installer against a throwaway home. The hook files it
wrote were good. What went wrong was around them: an install could finish with
the hooks absent or not running, print "Sill is installed." and say nothing.

- The closing lines never mentioned hooks.
- An existing ~/.codex/hooks.json, even `{}`, meant no Sill hooks for Codex
  and one indented note.
- Hooks were written for both clients whatever --client said.
- A settings file with a comment in it stopped the installer with a traceback.
- Nothing said that Codex skips every new hook until it is trusted in /hooks.

A second reader then ran what was built to mend that. The closing lines ran
every hook command they found, a project's hook file that was a link wrote the
home file, a file with the same key twice lost the hooks under the first, and
several sentences said more than the files showed. Those have tests here too.

Most tests wire into a pytest tmp_path with HOME pointed at it, by sourcing
install.sh under /bin/bash and calling its own step functions (its main section
is guarded). A few at the end run the whole of install.sh against the Docker
stand-in of test_install_runtime.py, because what an unwritable folder does to
an install starts long before the step that writes hooks. The hook commands
name an instance file whose database address is 127.0.0.1:59999, where nothing
listens; the scripts the closing lines start are given an address of their own.
"""
import importlib.util
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from codex_loader import list_hooks, needs_codex
from test_install_runtime import details, run, runtime  # noqa: F401  (fixture)
from test_install_scope import REPO_ROOT, isolated_scope_docker, run_upgrade  # noqa: F401  (autouse fixture)

TEMPLATE = REPO_ROOT / "plugin" / "codex.hooks.json.template"
HOOK_COUNT = 10
HOME_COMMAND = "./install.sh --client claude-code --client codex --scope home"
STARTED = "Each script started and ended cleanly under its interpreter."
QUIET = "import sys\nsys.stdin.read()\n"


def load(name):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


wiring = load("install_hooks")
NAMES = sorted(wiring.template_names(TEMPLATE))


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    (tmp_path / "instance.env").write_text("POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT=59999\n")
    return path


def install(home, clients, scope="project", hooks_for="", steps="step_hook_wiring\nstep_banner\n", checkout=REPO_ROOT,
            timeout=120, **env):
    """Steps 9 and 10 of install.sh as it would run them for these flags, under the Mac's own bash."""
    body = (f'set -euo pipefail\nsource {shlex.quote(str(checkout / "install.sh"))}\n'
            f'SILL_ENV_FILE={shlex.quote(str(home.parent / "instance.env"))}\n'
            f'CLIENTS=({" ".join(clients)})\nSCOPE={scope}\nHOOKS_FOR={shlex.quote(str(hooks_for))}\n{steps}')
    settings = {**os.environ, "HOME": str(home), "SILL_PYTHON": sys.executable,
                "SILL_LOG_DIR": str(home.parent / "hook-logs"), "TMPDIR": str(home.parent)}
    settings.pop("CODEX_HOME", None)
    settings.update(env)
    result = subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True, env=settings, timeout=timeout)
    assert "Traceback" not in result.stdout + result.stderr, result.stdout + result.stderr
    return result


def own_checkout(tmp_path, limits=None, **bodies):
    """A Sill checkout of a test's own: the real scripts, and a plugin folder whose ten hook
    scripts do nothing, except the ones given a body here. The only scripts the hook check
    starts are its own checkout's, so a test that needs one to misbehave makes a checkout.
    `limits` sets a script's time limit in that checkout's template."""
    checkout = tmp_path / "stub checkout"
    shutil.copytree(REPO_ROOT / "scripts", checkout / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    for script in ("install.sh", "upgrade.sh", "verify.sh"):
        shutil.copy2(REPO_ROOT / script, checkout / script)
    (checkout / "plugin" / "hooks").mkdir(parents=True)
    (checkout / "backend").mkdir()
    shutil.copy2(REPO_ROOT / "plugin" / "claude.home.md.template", checkout / "plugin" / "claude.home.md.template")
    template = json.loads(TEMPLATE.read_text())
    for entries in template["hooks"].values():
        for entry in entries:
            for hook in entry["hooks"]:
                key = hook["command"].split("/")[-1][:-3].replace("-", "_")
                if key in (limits or {}):
                    hook["timeout"] = limits[key]
    (checkout / "plugin" / "codex.hooks.json.template").write_text(json.dumps(template, indent=2))
    for name in NAMES:
        (checkout / "plugin" / "hooks" / name).write_text(bodies.get(name[:-3].replace("-", "_"), QUIET))
    return checkout


def connect(home, *clients, codex_home=None):
    """What `sill connect` leaves in each client's own settings."""
    if "claude-code" in clients:
        (home / ".claude.json").write_text(json.dumps({"mcpServers": {"sill": {"type": "stdio", "command": "/opt/sill-mcp"}}}))
    if "codex" in clients:
        directory = codex_home or home / ".codex"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "config.toml").write_text('model = "example"\n\n[mcp_servers.sill]\ncommand = "/opt/sill-mcp"\n')


def sill_commands(path):
    data = json.loads(path.read_text())
    return [hook["command"] for entries in data["hooks"].values() for entry in entries
            for hook in entry["hooks"] if "/plugin/hooks/" in hook["command"]]


def line_for(result, client):
    found = [line for line in result.stdout.splitlines() if line.startswith(f"    {client}: ")]
    assert len(found) == 1, result.stdout
    return found[0]


def closing_of(result):
    return result.stdout.split("=== Step 10/10", 1)[1]


def recorder(tmp_path, label="ran"):
    """A program that leaves a line in a record each time it is started, and then does nothing."""
    record = tmp_path / "invocations"
    program = tmp_path / f"records-{label}"
    program.write_text(f'#!/bin/sh\necho "{label}" >> {shlex.quote(str(record))}\ncat >/dev/null\n')
    program.chmod(0o755)
    return record, program


# --- 1. one line for each client ------------------------------------------------

def test_both_clients_at_home_scope_get_a_line_each_saying_where_the_hooks_are(home):
    connect(home, "claude-code", "codex")
    result = install(home, ["claude-code", "codex"], scope="home")
    assert result.returncode == 0, result.stderr
    claude, codex = home / ".claude/settings.json", home / ".codex/hooks.json"
    assert len(sill_commands(claude)) == len(sill_commands(codex)) == HOOK_COUNT
    assert line_for(result, "Claude Code") == (
        f"    Claude Code: memory server registered. Hooks wired in {claude}: all {HOOK_COUNT}. {STARTED}")
    assert line_for(result, "Codex") == (
        f"    Codex: memory server registered. Hooks wired in {codex}: all {HOOK_COUNT}. {STARTED}")
    assert "NOT" not in result.stdout
    assert result.stdout.index("Sill is installed.") < result.stdout.index("    Claude Code: ") < result.stdout.index("Restart each")
    # What was done to find that out is said once, with what it does not show and where to look for the rest.
    assert closing_of(result).count(
        "    Sill started those scripts itself, on a made-up event. That is not proof that a client runs them. "
        "In Claude Code, send any prompt and look for a line that begins [TIME]. "
        "In Codex, /hooks lists the hooks it has loaded and says whether each is trusted.\n") == 1
    assert "ran on a test event" not in result.stdout


def test_a_second_run_changes_nothing_and_says_the_same(home):
    connect(home, "claude-code", "codex")
    first = install(home, ["claude-code", "codex"], scope="home")
    files = [home / ".claude/settings.json", home / ".codex/hooks.json", home / ".claude/CLAUDE.md"]
    before = [path.read_bytes() for path in files]
    second = install(home, ["claude-code", "codex"], scope="home")
    assert [path.read_bytes() for path in files] == before
    assert second.stdout.count("already up to date") == 2
    for client in ("Claude Code", "Codex"):
        assert line_for(second, client) == line_for(first, client)


@pytest.mark.parametrize("client, title, written, untouched", [
    ("claude-code", "Claude Code", ".claude/settings.json", ".codex"),
    ("codex", "Codex", ".codex/hooks.json", ".claude"),
])
def test_hooks_are_wired_for_the_selected_client_only(home, client, title, written, untouched):
    """Step 9 used to write both clients' files whatever --client said: a Claude Code install
    created ~/.codex, and a Codex one edited ~/.claude/settings.json and ~/.claude/CLAUDE.md."""
    connect(home, client)
    other = "Codex" if client == "claude-code" else "Claude Code"
    if client == "codex":
        (home / ".codex/config.toml").unlink()      # so that the installer's own write is what creates .codex
        (home / ".codex").rmdir()
    result = install(home, [client], scope="home")
    assert result.returncode == 0, result.stderr
    assert len(sill_commands(home / written)) == HOOK_COUNT
    assert not (home / untouched).exists()
    assert f"Hooks wired in {home / written}" in line_for(result, title)
    assert f"    {other}: " not in result.stdout


@pytest.mark.parametrize("client, title, written, untouched", [
    ("claude-code", "Claude Code", ".claude/settings.local.json", ".codex"),
    ("codex", "Codex", ".codex/hooks.json", ".claude"),
])
def test_a_project_gets_the_selected_clients_file_only(home, tmp_path, client, title, written, untouched):
    """The same for --hooks-for: the project of a Claude Code install gets no .codex folder."""
    connect(home, client)
    project = tmp_path / "ferry timetable"
    project.mkdir()
    result = install(home, [client], hooks_for=project)
    assert result.returncode == 0, result.stderr
    assert len(sill_commands(project / written)) == HOOK_COUNT
    assert not (project / untouched).exists() and sorted(path.name for path in project.iterdir()) == [written.split("/")[0]]
    assert f"Hooks wired in {project / written}" in line_for(result, title)


def test_no_hooks_asked_for_is_said_with_the_command_that_wires_them(home):
    """The README's own install command wired no hooks, and the closing lines did not mention hooks."""
    connect(home, "claude-code", "codex")
    result = install(home, ["claude-code", "codex"])
    assert result.returncode == 0, result.stderr
    assert not (home / ".claude/settings.json").exists() and not (home / ".codex/hooks.json").exists()
    for title in ("Claude Code", "Codex"):
        assert line_for(result, title) == (
            f"    {title}: memory server registered. Hooks NOT wired. To wire them in every project: {HOME_COMMAND}")


def test_one_selected_client_is_given_a_command_that_names_only_it(home):
    connect(home, "codex")
    result = install(home, ["codex"])
    assert line_for(result, "Codex").endswith("To wire them in every project: ./install.sh --client codex --scope home")
    assert "    Claude Code: " not in result.stdout


def test_project_scope_names_the_projects_files_and_codexs_project_trust(home, tmp_path):
    connect(home, "claude-code", "codex")
    project = tmp_path / "ferry timetable"
    project.mkdir()
    result = install(home, ["claude-code", "codex"], hooks_for=project)
    assert result.returncode == 0, result.stderr
    assert f"Hooks wired in {project / '.claude/settings.local.json'}" in line_for(result, "Claude Code")
    assert f"Hooks wired in {project / '.codex/hooks.json'}" in line_for(result, "Codex")
    assert not (home / ".claude/settings.json").exists() and not (home / ".codex/hooks.json").exists()
    # Said at the write and again in the closing lines.
    assert result.stdout.count(wiring.CODEX_PROJECT_TRUST) == 2
    assert result.stdout.count(wiring.CODEX_TRUST_STEP) == 2


def test_claude_desktop_alone_gets_no_hooks_and_is_told_why(home):
    desktop = home / "Library/Application Support/Claude"
    desktop.mkdir(parents=True)
    (desktop / "claude_desktop_config.json").write_text(json.dumps({"mcpServers": {"sill": {"command": "/opt/sill-mcp"}}}))
    result = install(home, ["claude-desktop"], scope="home")
    assert result.returncode == 0, result.stderr
    assert "NOT WIRED: hooks are for Claude Code and Codex" in result.stdout
    assert not (home / ".claude").exists() and not (home / ".codex").exists()
    assert line_for(result, "Claude Desktop") == (
        "    Claude Desktop: memory server registered. It has no hooks: it uses memory when you ask it to.")
    assert "    Codex: " not in result.stdout and "    Claude Code: " not in result.stdout


def test_hooks_asked_for_with_no_cli_client_is_said_in_the_closing_lines_too(home):
    """Step 9 said NOT WIRED, and the closing lines, which are what is still on the screen, said nothing."""
    result = install(home, [], scope="home")
    assert result.returncode == 0, result.stderr
    assert list(home.iterdir()) == []
    assert ("    Hooks NOT wired: hooks are for Claude Code and Codex, and neither was selected or found on PATH. "
            "Run this again with --client claude-code or --client codex (or both).\n") in closing_of(result)
    assert "Hooks NOT wired" not in closing_of(install(home, []))       # nothing asked for, nothing to report


def test_a_client_left_half_set_up_by_an_earlier_run_still_gets_its_line(home):
    """Hooks from before and no memory server, or the reverse: nothing used to report which."""
    connect(home, "claude-code", "codex")
    install(home, ["claude-code", "codex"], scope="home")
    (home / ".codex/config.toml").unlink()                       # Codex: hooks, and no memory server
    result = install(home, ["claude-code"], scope="home")
    codex = line_for(result, "Codex")
    assert "memory server NOT registered (to register it: ./install.sh --client codex)." in codex
    assert f"Hooks wired in {home / '.codex/hooks.json'}" in codex


def test_a_selected_client_whose_registration_is_missing_is_not_called_registered(home):
    result = install(home, ["claude-code"], scope="home")
    assert "    Claude Code: memory server NOT registered. Hooks wired in" in result.stdout


def test_a_name_with_nothing_under_it_is_not_a_registration(home):
    (home / ".claude.json").write_text('{"mcpServers": {"sill": null}}')
    result = install(home, ["claude-code"], scope="home")
    assert "    Claude Code: memory server NOT registered. Hooks wired in" in result.stdout


def test_a_dry_run_writes_nothing_and_prints_no_closing_lines(home):
    result = install(home, ["claude-code", "codex"], scope="home", DRY_RUN="1",
                     steps="DRY_RUN=1\nstep_hook_wiring\nstep_banner\n")
    assert result.returncode == 0, result.stderr
    assert list(home.iterdir()) == []
    assert result.stdout.count("DRY: would refresh") == 2 and "Sill is installed" not in result.stdout


def test_a_run_that_was_not_asked_for_hooks_promises_nothing_about_the_closing_lines(home):
    """Step 9 used to say 'The closing lines give the command that wires them.' On a home
    that already had hooks the closing lines gave none, and a dry run has no closing lines."""
    connect(home, "claude-code")
    install(home, ["claude-code"], scope="home")
    result = install(home, ["claude-code"])                 # the plain command again, no scope flag
    step_nine, closing = result.stdout.split("=== Step 10/10", 1)
    assert step_nine == ("\n=== Step 9/10: hook wiring (scope: project) ===\n"
                         "    No hooks were asked for, so this run wired none.\n\n")
    assert f"Hooks wired in {home / '.claude/settings.json'}" in line_for(result, "Claude Code")
    assert "--scope home" not in closing


# --- the closing lines run nothing that a hook file says ----------------------------

def test_the_closing_lines_run_no_command_that_a_hook_file_holds(home, tmp_path):
    """With only Claude Code selected, two commands in a project's Codex file were run by the
    closing lines, which in the same breath said that Codex 'does not load its hooks at all'
    from a project it does not trust. A Claude Desktop install that asked for no hooks ran
    two commands from a Codex home file whose hooks were switched off."""
    record, program = recorder(tmp_path)
    connect(home, "claude-code")
    project = tmp_path / "someone else's project"
    (project / ".codex").mkdir(parents=True)
    (project / ".codex/hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": f"{program} {REPO_ROOT}/plugin/hooks/response-patterns.py"},
        {"type": "command", "command": f"{program} {REPO_ROOT}/plugin/hooks/track-reuse.py"}]}]}}))
    result = install(home, ["claude-code"], hooks_for=project)
    assert result.returncode == 0 and not record.exists(), result.stdout
    assert f"Hooks wired in {project / '.claude/settings.local.json'}: all {HOOK_COUNT}. {STARTED}" in line_for(result, "Claude Code")
    assert (f"Sill did not start their scripts: their commands name the interpreter {program}, and this Sill runs "
            f"under {sys.executable}.") in line_for(result, "Codex")

    desktop = home / "Library/Application Support/Claude"
    desktop.mkdir(parents=True)
    (desktop / "claude_desktop_config.json").write_text(json.dumps({"mcpServers": {"sill": {"command": "/opt/sill-mcp"}}}))
    (home / ".codex").mkdir()
    shutil.copy(project / ".codex/hooks.json", home / ".codex/hooks.json")
    (home / ".codex/config.toml").write_text("[features]\nhooks = false\n")
    result = install(home, ["claude-desktop"])
    assert result.returncode == 0 and not record.exists(), result.stdout


def test_a_script_that_stops_is_said_in_the_closing_lines(home, tmp_path):
    """The closing lines start Sill's own scripts. If that were left out, a script that cannot
    start would be reported as wired and nothing more."""
    checkout = own_checkout(tmp_path, track_reuse="raise RuntimeError('an error of its own')\n")
    connect(home, "claude-code", "codex")
    result = install(home, ["claude-code", "codex"], scope="home", checkout=checkout)
    assert result.returncode == 0, result.stderr
    for title, path in (("Claude Code", home / ".claude/settings.json"), ("Codex", home / ".codex/hooks.json")):
        assert line_for(result, title) == (f"    {title}: memory server registered. Hooks wired in {path}: "
                                           f"all {HOOK_COUNT}, but 1 of them CANNOT RUN:")
    closing = closing_of(result)
    assert closing.count("      track-reuse: stopped on a Python error (RuntimeError)\n") == 2
    assert "started and ended cleanly" not in closing
    # Who started the other nine is still said, and nothing sends her to look for hooks that cannot all run.
    assert "    Sill started those scripts itself, on a made-up event. That is not proof that a client runs them.\n" in closing
    assert "afresh" not in closing              # writing the hook file again would not mend a script


# --- every command repeats what this install chose -----------------------------------

def verify_command(result):
    said, = [line for line in result.stdout.splitlines() if line.startswith("    To check the install and its hooks again: ")]
    return shlex.split(said.split(": ", 1)[1])


@pytest.mark.parametrize("no_seed", [False, True], ids=["seeded", "no-seed"])
@pytest.mark.parametrize("scope", ["none", "home", "project"])
def test_the_closing_lines_give_the_verify_command_that_fits_this_install(home, tmp_path, no_seed, scope):
    """The line was a fixed `./verify.sh`. After `--no-seed` that command stops at the seed
    check and never reaches the hooks. After `--hooks-for` it reads the home files only,
    reports no hooks and offers `--scope home`."""
    connect(home, "claude-code", "codex")
    project = tmp_path / "ferry timetable"
    project.mkdir()
    result = install(home, ["claude-code", "codex"], scope="home" if scope == "home" else "project",
                     hooks_for=project if scope == "project" else "",
                     steps=f"NO_SEED={int(no_seed)}\nstep_hook_wiring\nstep_banner\n")
    assert result.returncode == 0, result.stderr
    expected = ["./verify.sh"] + (["--no-seed"] if no_seed else []) + (["--hooks-for", str(project)] if scope == "project" else [])
    assert verify_command(result) == expected


def test_an_install_command_keeps_no_seed_when_this_install_had_it(home):
    """The verify command kept --no-seed and the install commands beside it did not. Run as
    given, they would have imported the seed she chose to leave out."""
    connect(home, "claude-code", "codex")
    result = install(home, ["claude-code", "codex"], steps="NO_SEED=1\nstep_hook_wiring\nstep_banner\n")
    for title in ("Claude Code", "Codex"):
        assert line_for(result, title).endswith(f"To wire them in every project: {HOME_COMMAND} --no-seed")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text("{ // mine\n}\n")
    result = install(home, ["claude-code"], scope="home", steps="NO_SEED=1\nstep_hook_wiring\nstep_banner\n")
    assert line_for(result, "Claude Code").endswith(
        "Correct that file, then run: ./install.sh --client claude-code --scope home --no-seed")


def test_a_client_this_install_did_not_name_is_offered_the_same_hooks_and_no_wider(home, tmp_path):
    """Claude Code was registered earlier without hooks, and this install was `--client codex
    --hooks-for P`. Its line offered `--client claude-code --client codex --scope home`: run,
    that gave Codex a second set of hooks, which the check then said to remove."""
    connect(home, "claude-code", "codex")
    project = tmp_path / "ferry timetable"
    project.mkdir()
    result = install(home, ["codex"], hooks_for=project)
    assert line_for(result, "Claude Code") == (
        "    Claude Code: memory server registered. Hooks NOT wired: this install was not asked to wire Claude Code. "
        f"To give it the same hooks: ./install.sh --client claude-code --hooks-for '{project}'")
    assert "--scope home" not in result.stdout and "--client claude-code --client codex" not in result.stdout


def test_a_broken_hook_file_is_given_the_command_that_writes_that_file_and_names_its_client_only(home):
    """'remove the Sill entries ... then run the install again', after an install that asked for
    no hooks: run again, that install writes none."""
    connect(home, "claude-code", "codex")
    settings = home / ".claude/settings.json"
    wiring.refresh(TEMPLATE, settings, REPO_ROOT / "plugin", "/nowhere/sill-venv/bin/python", str(home.parent / "instance.env"))
    result = install(home, ["claude-code", "codex"])            # no scope asked for
    closing = closing_of(result)
    assert line_for(result, "Claude Code") == (
        f"    Claude Code: memory server registered. Hooks wired in {settings}: all {HOOK_COUNT}, but {HOOK_COUNT} of them CANNOT RUN:")
    # One line for the ten, and a command that would not give Codex hooks it was never asked to have.
    assert ("      all of them: the interpreter /nowhere/sill-venv/bin/python does not exist or cannot be run\n"
            f"      To write the hooks in {settings} afresh: remove the Sill entries from {settings}, then run: "
            "./install.sh --client claude-code --scope home\n") in closing
    assert "run the install again" not in closing


# --- 2. Codex's trust step ------------------------------------------------------

def test_codex_is_told_to_trust_the_hooks_at_the_write_and_in_the_closing_lines(home):
    """After a first install Codex lists all ten as untrusted and skips them (`hooks/list`, 0.180)."""
    connect(home, "claude-code", "codex")
    result = install(home, ["claude-code", "codex"], scope="home")
    step_nine, closing = result.stdout.split("=== Step 10/10", 1)
    assert wiring.CODEX_TRUST in step_nine
    hooks = home / ".codex/hooks.json"
    assert (f"      Codex has no approval on record for {HOOK_COUNT} of the {HOOK_COUNT} Sill hooks in {hooks}, "
            f"and skips them until it has. {wiring.CODEX_TRUST_STEP}") in closing
    assert wiring.CODEX_PROJECT_TRUST not in result.stdout          # a home install has no project to trust
    for words in ("/hooks", "Review hooks", "Settings > Hooks"):
        assert words in wiring.CODEX_TRUST_STEP


def test_the_trust_reminder_stops_once_codex_has_a_record_for_every_hook(home):
    connect(home, "codex")
    install(home, ["codex"], scope="home")
    hooks = home / ".codex/hooks.json"
    config = home / ".codex/config.toml"
    config.write_text(config.read_text() + trust_records(hooks))
    result = install(home, ["codex"], scope="home")
    assert "no approval on record" not in result.stdout and wiring.CODEX_TRUST_STEP not in result.stdout
    assert f"all {HOOK_COUNT}. {STARTED}" in line_for(result, "Codex")


def test_a_run_that_wrote_a_codex_file_says_to_trust_the_hooks_whatever_is_on_record(home):
    """Records from before, under the same places, and a hook file this run wrote afresh: step 9
    gave the instruction and the closing lines, which are what is still on the screen, did not.
    Codex holds a hash beside each record, and asks again when the command no longer matches it."""
    connect(home, "codex")
    install(home, ["codex"], scope="home")
    hooks = home / ".codex/hooks.json"
    config = home / ".codex/config.toml"
    config.write_text(config.read_text() + trust_records(hooks))
    hooks.unlink()
    result = install(home, ["codex"], scope="home")
    assert f"Wrote {hooks}\n" in result.stdout
    assert (f"      This run wrote {hooks}. Codex holds approvals from before under the same places, and asks again "
            f"for any hook whose command is new or has changed. {wiring.CODEX_TRUST_STEP}\n") in closing_of(result)


def trust_records(hooks_file, keep=None):
    """config.toml tables of the kind Codex writes when a hook is trusted in /hooks."""
    data = json.loads(hooks_file.read_text())
    events = {"PreToolUse": "pre_tool_use", "PostToolUse": "post_tool_use", "UserPromptSubmit": "user_prompt_submit",
              "Stop": "stop", "SessionStart": "session_start"}
    tables = []
    for event, entries in data["hooks"].items():
        for group, entry in enumerate(entries):
            for index, hook in enumerate(entry["hooks"]):
                if "/plugin/hooks/" in hook["command"]:
                    tables.append(f'\n[hooks.state."{hooks_file}:{events[event]}:{group}:{index}"]\n'
                                  f'trusted_hash = "sha256:{"0" * 64}"\n')
    return "".join(tables[:keep])


# --- 3. an existing Codex hooks.json ---------------------------------------------

OWN_HOOKS = {
    "description": "kept by hand",      # with hooks, the only top-level key Codex's loader accepts
    "hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "/usr/bin/true my-own-stop-hook", "timeout": 5}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/bin/true my-own-guard"}]}],
    },
}
ADDED = "  Sill's hooks were added to it. What that file already held is still there, unchanged.\n"


@pytest.mark.parametrize("existing", ["{}", "", "  \n", '{"hooks": {}}'], ids=["empty-object", "empty-file", "blank", "no-hooks"])
def test_an_empty_codex_hooks_file_gets_sills_hooks(home, existing):
    """Any existing file, even `{}`, used to mean no Sill hooks for Codex, exit 0 and 'Sill is installed.'"""
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    hooks.write_text(existing)
    result = install(home, ["codex"], scope="home")
    assert result.returncode == 0, result.stderr
    assert len(sill_commands(hooks)) == HOOK_COUNT
    assert f"Hooks wired in {hooks}" in line_for(result, "Codex") and "already exists" not in result.stdout
    assert "already held" not in result.stdout          # it held nothing, so nothing is said to be kept


def test_her_own_codex_hooks_are_kept_exactly_and_sills_are_added(home):
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    hooks.write_text(json.dumps(OWN_HOOKS, indent=4))
    result = install(home, ["codex"], scope="home")
    assert result.returncode == 0, result.stderr
    assert f"Wrote {hooks}\n{ADDED}" in result.stdout
    assert "STALE" not in result.stdout and "force-hooks" not in result.stdout
    merged = json.loads(hooks.read_text())
    assert merged["description"] == "kept by hand" and list(merged) == ["description", "hooks"]
    for event, entries in OWN_HOOKS["hooks"].items():
        assert merged["hooks"][event][:len(entries)] == entries      # hers first, unchanged, in her order
    assert len(sill_commands(hooks)) == HOOK_COUNT
    assert f"all {HOOK_COUNT}. {STARTED}" in line_for(result, "Codex")
    before = hooks.read_bytes()
    again = install(home, ["codex"], scope="home")
    assert hooks.read_bytes() == before and "already up to date" in again.stdout


def test_sills_earlier_codex_hooks_are_left_and_the_closing_lines_say_so(home):
    """The gate stays where Sill's own entries would change: Codex would ask for each to be trusted again."""
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    wiring.refresh(TEMPLATE, hooks, REPO_ROOT / "plugin", "/old/venv/bin/python", str(home.parent / "instance.env"), codex=True)
    before = hooks.read_bytes()
    result = install(home, ["codex"], scope="home")
    assert result.returncode == 0, result.stderr
    assert hooks.read_bytes() == before
    assert f"NOT UPDATED: the Sill hooks in {hooks} are the earlier ones." in result.stdout
    assert "force-hooks" not in result.stdout            # install.sh has no such flag to offer
    closing = closing_of(result)
    assert f"The Sill hooks in {hooks} are from an earlier install and were NOT updated." in closing
    assert f"all {HOOK_COUNT}, but {HOOK_COUNT} of them CANNOT RUN" in line_for(result, "Codex")      # /old/venv is not there
    # One file, one instruction, with the command that writes that file.
    assert closing.count(f"remove the Sill entries from {hooks}, then run: ./install.sh --client codex --scope home") == 1
    assert "afresh" not in closing and "run the install again" not in closing


def test_hooks_left_by_a_checkout_that_moved_are_not_doubled_and_no_repair_that_doubles_them_is_offered(home, tmp_path):
    connect(home, "codex")
    project = tmp_path / "ferry timetable"
    project.mkdir()
    hooks = project / ".codex/hooks.json"
    elsewhere = home.parent / "old place" / "sill"
    wiring.refresh(TEMPLATE, hooks, elsewhere / "plugin", sys.executable, str(elsewhere / "backend/.env"), codex=True)
    before = hooks.read_bytes()
    result = install(home, ["codex"], hooks_for=project)
    assert hooks.read_bytes() == before and len(sill_commands(hooks)) == HOOK_COUNT
    assert (f"Leaving {hooks} untouched: it holds commands that name Sill's hook scripts and are not the ones this "
            f"version writes.\nNOT UPDATED: Sill added nothing to {hooks}, so that no hook would be in it twice.\n") in result.stdout
    assert "the earlier ones" not in result.stdout and "STALE" not in result.stdout
    assert line_for(result, "Codex") == (
        f"    Codex: memory server registered. Hooks NOT wired: {hooks} holds commands that name Sill's hook scripts "
        "and are not the ones this version writes, so Sill added nothing to it. To have this version's hooks there, "
        f"remove those commands by hand, then run: ./install.sh --client codex --hooks-for '{project}'")
    # `./upgrade.sh --hooks-only --hooks-for P --force-hooks` was the repair offered. Run, it left twenty.
    assert "upgrade.sh" not in result.stdout and "force" not in result.stdout


def test_upgrade_does_not_offer_force_hooks_for_commands_it_would_leave_in_place(home, tmp_path):
    """upgrade.sh said of any Codex file that differed: 'use --force-hooks to apply the diff'. For
    ten commands from a checkout that has moved, --force-hooks leaves the ten and adds ten more."""
    project = tmp_path / "ferry timetable"
    project.mkdir()
    hooks = project / ".codex/hooks.json"
    elsewhere = home.parent / "old place" / "sill"
    wiring.refresh(TEMPLATE, hooks, elsewhere / "plugin", sys.executable, str(elsewhere / "backend/.env"), codex=True)
    before = hooks.read_bytes()
    result = run_upgrade(["--hooks-for", str(project), "--hooks-only"], extra_env={"HOME": str(home)})
    assert result.returncode == 0 and hooks.read_bytes() == before
    assert "use --force-hooks" not in result.stdout
    assert (f"Leaving {hooks} untouched. It holds commands that name Sill's hook scripts in another folder, or that "
            "are not shell commands. --force-hooks would leave those where they are and add this version's hooks "
            "beside them, so a hook could be in the file twice. Remove them by hand first.\n") in result.stdout


def test_hooks_added_beside_a_moved_checkouts_commands_are_said_to_be_in_the_file_twice(home):
    """Known and left: Claude Code's file is written whatever it holds, so the ten from a checkout
    that has moved get ten more beside them. What is new is that this is said, at the write and
    in the closing lines, and that no repair which repeats it is offered."""
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    elsewhere = home.parent / "old place" / "sill"
    wiring.refresh(TEMPLATE, settings, elsewhere / "plugin", sys.executable, str(elsewhere / "backend/.env"))
    result = install(home, ["claude-code"], scope="home")
    assert len(sill_commands(settings)) == 2 * HOOK_COUNT
    step_nine, closing = result.stdout.split("=== Step 10/10", 1)
    assert (f"  {settings} also holds commands that name Sill's hook scripts in another folder, or that are not shell "
            "commands. They were left as they are, so a hook may now be in that file twice. Remove them by hand if "
            "that copy of Sill is no longer in use.\n") in step_nine
    assert "already held" not in step_nine
    assert f"Hooks wired in {settings}: all {HOOK_COUNT}. {STARTED}" in line_for(result, "Claude Code")
    assert (f"      {settings} holds {HOOK_COUNT} commands that name Sill hook scripts in {elsewhere / 'plugin/hooks'}, "
            f"not in this checkout ({REPO_ROOT / 'plugin/hooks'}). Sill neither counts nor starts them. If that copy "
            f"of Sill is no longer in use, remove them from {settings} by hand.\n") in closing
    assert "upgrade.sh" not in result.stdout and "force" not in result.stdout


@pytest.mark.parametrize("command", ["test -f {script}", "env SILL_INSTANCE_ENV_FILE='{env} {python} {script}"],
                         ids=["only-tests-for-the-script", "an-unmatched-quote"])
def test_a_command_that_only_names_a_sill_script_is_not_called_an_earlier_install_and_gets_no_second_set(home, command):
    """`test -f <script>` was 'the Sill hooks ... are the earlier ones', with a list of what a
    refresh would do to it. An earlier Sill command with one quote left open was taken for none
    of Sill's, and ten more were added beside it."""
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    hooks.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command.format(
        script=REPO_ROOT / "plugin/hooks/track-reuse.py", env=home.parent / "instance.env", python=sys.executable)}]}]}}))
    before = hooks.read_bytes()
    result = install(home, ["codex"], scope="home")
    assert hooks.read_bytes() == before
    step_nine = result.stdout.split("=== Step 10/10", 1)[0]
    assert "earlier" not in result.stdout and "Refresh" not in step_nine and "STALE" not in step_nine
    assert f"NOT UPDATED: Sill added nothing to {hooks}, so that no hook would be in it twice.\n" in step_nine
    assert "Hooks NOT wired" in line_for(result, "Codex") and "each script started" not in result.stdout.lower()


def test_a_codex_hooks_file_that_is_not_json_is_named_with_its_line_and_left(home):
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    text = '{\n  "hooks": {\n    // my note\n  }\n}\n'
    hooks.write_text(text)
    result = install(home, ["codex"], scope="home")
    assert result.returncode == 0, result.stderr
    assert hooks.read_text() == text
    said = f"{hooks} is not valid JSON: line 3, column 5"
    step_nine, closing = result.stdout.split("=== Step 10/10", 1)
    assert f"NOT WIRED: {said}" in step_nine and "Nothing in it was changed." in step_nine
    codex = line_for(result, "Codex")
    assert f"Hooks NOT wired: {said}" in codex and "Nothing in it was changed." in codex
    assert codex.endswith("Correct that file, then run: ./install.sh --client codex --scope home")


@needs_codex
def test_codexs_own_loader_accepts_the_merged_file(home, tmp_path):
    hooks = home / ".codex/hooks.json"
    hooks.parent.mkdir()
    hooks.write_text(json.dumps(OWN_HOOKS))
    install(home, ["codex"], scope="home")
    project = tmp_path / "project"
    project.mkdir()
    listed = list_hooks(home / ".codex", home, project)
    assert listed["errors"] == [] and listed["warnings"] == []
    assert len(listed["hooks"]) == HOOK_COUNT + 2
    assert {hook["trustStatus"] for hook in listed["hooks"]} == {"untrusted"}
    assert sum("my-own" in hook["command"] for hook in listed["hooks"]) == 2


# --- a file that holds the same key twice, or is saved while Sill works ----------------

@pytest.mark.parametrize("client, title, file", [("codex", "Codex", ".codex/hooks.json"),
                                                 ("claude-code", "Claude Code", ".claude/settings.json")])
@pytest.mark.parametrize("text, where", [
    ('{\n  "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/usr/bin/true my-own-stop-hook"}]}]},\n'
     '  "hooks": {}\n}\n', '"hooks", line 3'),
    ('{"hooks": {\n  "Stop": [{"hooks": [{"type": "command", "command": "/usr/bin/true my-own-stop-hook"}]}],\n'
     '  "Stop": []}}\n', '"Stop", line 3'),
    ('{"hooks": {},\n "env": {"EXAMPLE_TOKEN": "s3cret-value",\n\n  "EXAMPLE_TOKEN": "another"}}\n', "line 4"),
], ids=["hooks-twice", "an-event-twice", "a-key-of-her-own-twice"])
def test_a_file_with_the_same_key_twice_is_refused_and_nothing_is_changed(home, client, title, file, text, where):
    """Two `hooks` members, the first holding her Stop hook. Read, the second wins and the first
    is gone without a word; written back, so was her hook, under a line that said 'What is
    already in that file is kept as it is.' Codex itself refuses such a file."""
    connect(home, client)
    path = home / file
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    result = install(home, [client], scope="home")
    assert result.returncode == 0, result.stderr
    assert path.read_text() == text
    said = f"{path} has the same key twice in one object ({where}), so it can be read two ways."
    assert f"NOT WIRED: {said} Nothing in it was changed.\n" in result.stdout
    assert line_for(result, title) == (f"    {title}: memory server registered. Hooks NOT wired: {said} Nothing in it "
                                       f"was changed. Correct that file, then run: ./install.sh --client {client} --scope home")
    # A key that is hers is pointed to by its line and not repeated, and nothing is said to be kept.
    assert "EXAMPLE_TOKEN" not in result.stdout and "s3cret-value" not in result.stdout
    assert "already held" not in result.stdout and "kept" not in result.stdout
    assert not (home / ".claude/CLAUDE.md").exists()


@needs_codex
def test_codexs_own_loader_refuses_a_file_with_the_same_key_twice(home, tmp_path):
    hooks = home / ".codex/hooks.json"
    hooks.parent.mkdir()
    hooks.write_text('{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/usr/bin/true one"}]}]}, "hooks": {}}')
    project = tmp_path / "project"
    project.mkdir()
    listed = list_hooks(home / ".codex", home, project)
    assert listed["hooks"] == [] and "duplicate field" in " ".join(listed["warnings"])


def test_a_file_saved_by_something_else_while_sill_works_is_not_written_over(home, monkeypatch, capsys):
    """An editor saves the file between Sill's reading of it and its writing. Written then, the
    file would hold what Sill read, and what the editor saved would be gone."""
    hooks = home / ".codex/hooks.json"
    hooks.parent.mkdir()
    hooks.write_text("{}\n")
    saved = json.dumps({"description": "saved by an editor", "hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "/usr/bin/true saved-late"}]}]}})
    real = wiring.write_through

    def late(dst, output, *rest):
        Path(dst).write_text(saved)
        return real(dst, output, *rest)

    monkeypatch.setattr(wiring, "write_through", late)
    with pytest.raises(wiring.Unwritable) as refused:
        wiring.refresh(TEMPLATE, hooks, REPO_ROOT / "plugin", sys.executable, str(home.parent / "instance.env"),
                       codex=True, first_wiring=True)
    assert str(refused.value) == f"{hooks} was changed by something else while Sill was working on it, so Sill did not write it."
    assert hooks.read_text() == saved
    assert [path.name for path in hooks.parent.iterdir()] == ["hooks.json"]         # no temporary file left beside it
    assert "Wrote" not in capsys.readouterr().out
    # The same for a file that was not there when Sill looked.
    hooks.unlink()
    with pytest.raises(wiring.Unwritable):
        wiring.refresh(TEMPLATE, hooks, REPO_ROOT / "plugin", sys.executable, str(home.parent / "instance.env"),
                       codex=True, first_wiring=True)
    assert hooks.read_text() == saved


def test_the_closing_lines_say_to_run_again_after_a_file_was_saved_meanwhile(home, tmp_path):
    connect(home, "codex")
    report = tmp_path / "report"
    hooks = home / ".codex/hooks.json"
    detail = f"{hooks} was changed by something else while Sill was working on it, so Sill did not write it."
    report.write_text("\t".join(["changed", "codex", "home", str(hooks), detail]) + "\n")
    result = install(home, ["codex"], scope="home", steps=f"HOOK_REPORT={shlex.quote(str(report))}\nstep_banner\n")
    assert line_for(result, "Codex") == (f"    Codex: memory server registered. Hooks NOT wired: {detail} Nothing was "
                                         "changed. Run the install again: ./install.sh --client codex --scope home")
    assert not report.exists()


# --- a file that is already there, a link, a folder that cannot be written -------

def test_a_first_install_into_existing_claude_settings_is_one_plain_sentence(home):
    """Nearly everyone who uses Claude Code has a ~/.claude/settings.json, and a first install
    finds nothing of Sill's in it. Step 9 called the file STALE and printed a line of diff for
    each of the ten hooks. This is the whole of step 9 for that home, with no Codex hooks yet."""
    connect(home, "claude-code", "codex")
    settings, hooks = home / ".claude/settings.json", home / ".codex/hooks.json"
    settings.parent.mkdir()
    settings.write_text('{\n  "permissions": {\n    "allow": ["Bash(ls:*)"]\n  }\n}\n')
    result = install(home, ["claude-code", "codex"], scope="home")
    assert result.returncode == 0, result.stderr
    assert result.stdout.split("=== Step 10/10", 1)[0] == (
        "\n=== Step 9/10: hook wiring (scope: home) ===\n"
        "    home scope: every prompt in every project will pay the recall hook's latency, "
        "and any project's work can reach this one store.\n"
        f"Wrote {hooks}\n"
        f"{wiring.CODEX_TRUST}\n"
        f"Wrote {settings}\n"
        f"{ADDED}"
        f"  appended Sill ambient block -> {home / '.claude/CLAUDE.md'}\n\n")
    written = json.loads(settings.read_text())
    assert written["permissions"] == {"allow": ["Bash(ls:*)"]} and list(written) == ["permissions", "hooks"]
    assert len(sill_commands(settings)) == HOOK_COUNT
    # And the whole of the closing lines for that install.
    assert closing_of(result) == (
        ": next steps ===\n"
        "    Sill is installed.\n"
        "\n"
        f"    Claude Code: memory server registered. Hooks wired in {settings}: all 10. Each script started and ended "
        "cleanly under its interpreter.\n"
        f"    Codex: memory server registered. Hooks wired in {hooks}: all 10. Each script started and ended cleanly "
        "under its interpreter.\n"
        f"      Codex has no approval on record for 10 of the 10 Sill hooks in {hooks}, and skips them until it has. "
        "Open Codex, type /hooks and trust the Sill hooks (in the desktop app: Review hooks, or Settings > Hooks).\n"
        "    Sill started those scripts itself, on a made-up event. That is not proof that a client runs them. "
        "In Claude Code, send any prompt and look for a line that begins [TIME]. "
        "In Codex, /hooks lists the hooks it has loaded and says whether each is trusted.\n"
        "\n"
        "    Restart each connected client, then approve the Sill tool calls if\n"
        "    prompted for permission.\n"
        "    To check the install and its hooks again: ./verify.sh\n"
        "    That also runs `sill conversations check`, for search over your past\n"
        "    conversations, which a separate plugin adds: docs/conversation-search.md\n"
        "    Then go on in docs/onboarding/first-evening.md, which has the rest in\n"
        "    order: see a hook run in each client, remember a test preference and\n"
        "    recall it in a fresh session, then the first reading\n"
        "    (onboarding/first-reading.md), in which the new instance reads some of\n"
        "    your work and the two of you settle its name.\n"
        "\n"
        "    Optional follow-ups, in docs/onboarding/README.md: backfill with\n"
        "    consent, or schedule beats.\n"
        "\n"
        "    To remove Sill: ./uninstall.sh, which says what it leaves for you to remove by hand.\n"
        "    To wipe the db and re-seed: ./reset.sh\n")


def test_uninstall_names_what_the_person_still_has_to_remove(runtime):
    result = run(runtime, "uninstall.sh", "--yes", "--keep-data")
    assert result.returncode == 0, details(result)
    for item in ("mcpServers.sill", "mcp_servers.sill", "claude_desktop_config.json",
                 "~/.claude/settings.json", ".claude/settings.local.json", "$CODEX_HOME/hooks.json",
                 "~/.codex/hooks.json", ".codex/hooks.json", "plugin/hooks/", "interpreter", "every prompt",
                 "~/.claude/CLAUDE.md", "<!-- sill:home-scope-ambient -->", "plugin/claude.home.md.template",
                 "$SILL_STATE_DIR/identity.json", "$XDG_STATE_HOME/sill/identity.json",
                 "~/.local/state/sill/identity.json"):
        assert item in result.stdout


def test_what_a_file_held_is_said_to_be_kept_only_of_the_file_as_it_was_written(home, monkeypatch, capsys):
    """The sentence used to be printed before the write, of a file whose first `hooks` member the
    reading had already dropped. It is said after the write now, of what is on disk."""
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"permissions": {"allow": []}, **OWN_HOOKS}))
    real = wiring.write_through

    def lossy(dst, output, *rest):
        data = json.loads(output)
        data["hooks"]["Stop"] = data["hooks"]["Stop"][1:]           # a write that drops her Stop hook
        return real(dst, json.dumps(data), *rest)

    monkeypatch.setattr(wiring, "write_through", lossy)
    wiring.refresh(TEMPLATE, settings, REPO_ROOT / "plugin", sys.executable, str(home.parent / "instance.env"), first_wiring=True)
    said = capsys.readouterr().out
    assert f"Wrote {settings}\n" in said and "already held" not in said and "kept" not in said


def test_claude_hooks_from_an_earlier_install_still_show_what_would_change(home):
    """The plain sentence is for a file that holds none of Sill's hooks. One that holds its
    earlier ones is still shown the difference."""
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    wiring.refresh(TEMPLATE, settings, REPO_ROOT / "plugin", "/old/venv/bin/python", str(home.parent / "instance.env"))
    result = install(home, ["claude-code"], scope="home")
    assert f"STALE: {settings} differs from the current template" in result.stdout
    assert "Sill's hooks were added" not in result.stdout


LINKS = [("codex", "Codex", ".codex/hooks.json"), ("claude-code", "Claude Code", ".claude/settings.json")]


@pytest.mark.parametrize("client, title, link", LINKS)
@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
def test_a_home_hook_file_kept_as_a_link_stays_a_link(home, tmp_path, client, title, link, relative):
    """A settings file linked from a dotfiles folder was replaced by a plain file, and the
    copy she keeps was left without the hooks."""
    connect(home, client)
    kept = home / "dotfiles" / "kept.json"
    kept.parent.mkdir()
    kept.write_text("{}\n")
    kept.chmod(0o640)               # not the mode a new temporary file gets, so that keeping it shows
    (home / link).parent.mkdir(exist_ok=True)
    (home / link).symlink_to("../dotfiles/kept.json" if relative else kept)
    points_to = os.readlink(home / link)
    result = install(home, [client], scope="home")
    assert result.returncode == 0, result.stderr
    assert (home / link).is_symlink() and os.readlink(home / link) == points_to
    assert len(sill_commands(kept)) == HOOK_COUNT
    assert stat.S_IMODE(kept.stat().st_mode) == 0o640
    assert [path.name for path in kept.parent.iterdir()] == ["kept.json"]          # no temporary file left beside it
    assert (f"Wrote {home / link}\n  It is a link to {kept.resolve()}. The link was kept, and that file now "
            "holds the hooks.\n") in result.stdout
    assert f"Hooks wired in {home / link}: all {HOOK_COUNT}. {STARTED}" in line_for(result, title)
    before = kept.read_bytes()
    again = install(home, [client], scope="home")
    assert kept.read_bytes() == before and "already up to date" in again.stdout and (home / link).is_symlink()


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644])
def test_a_hook_file_keeps_the_mode_it_had(home, mode):
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    hooks.write_text(json.dumps(OWN_HOOKS))
    hooks.chmod(mode)
    install(home, ["codex"], scope="home")
    assert len(sill_commands(hooks)) == HOOK_COUNT and stat.S_IMODE(hooks.stat().st_mode) == mode


def test_a_link_to_a_file_that_is_not_there_yet_is_written_through(home):
    connect(home, "codex")
    kept = home / "dotfiles" / "hooks.json"
    kept.parent.mkdir()
    (home / ".codex/hooks.json").symlink_to(kept)
    result = install(home, ["codex"], scope="home")
    assert result.returncode == 0, result.stderr
    assert (home / ".codex/hooks.json").is_symlink() and len(sill_commands(kept)) == HOOK_COUNT


@pytest.mark.parametrize("client, title, file", [("codex", "Codex", ".codex/hooks.json"),
                                                 ("claude-code", "Claude Code", ".claude/settings.local.json")])
@pytest.mark.parametrize("linked", ["the-file", "its-folder"])
def test_a_projects_hook_file_is_not_written_through_a_link_that_leads_out_of_the_project(home, tmp_path, client, title, file, linked):
    """A project's .codex/hooks.json that was a link to the home file, which was not there yet.
    `--client codex --hooks-for P` said 'only this project gets the recall hook and the guards',
    made the home file, and so wired every project."""
    connect(home, client)
    project = tmp_path / "ferry timetable"
    project.mkdir()
    outside = home / Path(file).parent.name / "hooks.json"        # the client's own folder in the home
    outside.parent.mkdir(exist_ok=True)
    if linked == "the-file":
        (project / file).parent.mkdir()
        (project / file).symlink_to(outside)
        leads_to = outside
    else:
        (project / file).parent.symlink_to(outside.parent)
        leads_to = outside.parent / Path(file).name
    before = sorted(str(path) for path in home.rglob("*"))
    result = install(home, [client], hooks_for=project)
    assert result.returncode == 0, result.stderr
    assert sorted(str(path) for path in home.rglob("*")) == before and not leads_to.exists()      # nothing made in the home
    said = (f"{project / file} leads out of the project through a link, to {leads_to.resolve()}. Sill writes a "
            "project's hooks inside that project only, so it wrote nothing there.")
    assert f"NOT WRITTEN: {said}\n" in result.stdout
    assert line_for(result, title) == (
        f"    {title}: memory server registered. Hooks NOT wired: {said} Replace that link with a file of the "
        f"project's own, or remove it, then run: ./install.sh --client {client} --hooks-for '{project}'")
    assert (project / file).parent.is_symlink() or (project / file).is_symlink()           # the link is as it was


@pytest.mark.parametrize("client,project_file,home_file", [
    ("codex", ".codex/hooks.json", ".codex/hooks.json"),
    ("claude-code", ".claude/settings.local.json", ".claude/settings.json"),
])
def test_a_home_link_into_the_project_cannot_turn_project_wiring_into_home_wiring(
        home, tmp_path, client, project_file, home_file):
    project = tmp_path / "dot files"
    project.mkdir()
    connect(home, client)
    link = home / home_file
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(project / project_file)
    result = install(home, [client], hooks_for=project)
    assert result.returncode == 0 and link.is_symlink() and not link.exists()
    assert "only this project" not in result.stdout
    assert "same file" in closing_of(result) and "Hooks NOT wired" in closing_of(result)
    result = run_upgrade(["--hooks-for", str(project), "--hooks-only", "--force-hooks"],
                         extra_env={"HOME": str(home)})
    assert result.returncode != 0 and "same file" in result.stdout and not link.exists()


def test_codex_home_at_the_project_is_never_a_project_only_destination(home, tmp_path):
    project = tmp_path / "dot files"
    folder = project / ".codex"
    connect(home, "codex", codex_home=folder)
    result = install(home, ["codex"], hooks_for=project, CODEX_HOME=str(folder))
    assert not (folder / "hooks.json").exists() and "same file" in closing_of(result)
    assert "only this project" not in result.stdout
    install(home, ["codex"], scope="home", CODEX_HOME=str(folder))
    before = (folder / "hooks.json").read_bytes()
    result = install(home, ["codex"], hooks_for=project, CODEX_HOME=str(folder))
    assert (folder / "hooks.json").read_bytes() == before
    assert "same file" in closing_of(result) and "twice" not in result.stdout
    assert "one of the two files" not in result.stdout
    assert line_for(result, "Codex").count(str(folder / "hooks.json")) == 1


def test_a_link_that_stays_inside_the_project_is_written_through(home, tmp_path):
    connect(home, "codex")
    project = tmp_path / "ferry timetable"
    (project / ".codex").mkdir(parents=True)
    (project / "settings").mkdir()
    (project / ".codex/hooks.json").symlink_to(project / "settings/codex-hooks.json")
    result = install(home, ["codex"], hooks_for=project)
    assert (project / ".codex/hooks.json").is_symlink() and len(sill_commands(project / "settings/codex-hooks.json")) == HOOK_COUNT
    assert f"Hooks wired in {project / '.codex/hooks.json'}" in line_for(result, "Codex")


def test_upgrade_does_not_write_a_projects_hooks_through_a_link_out_of_it_or_into_the_home_folder(home, tmp_path):
    project = tmp_path / "ferry timetable"
    (project / ".codex").mkdir(parents=True)
    (project / ".codex/hooks.json").symlink_to(home / "hooks.json")
    result = run_upgrade(["--hooks-for", str(project), "--hooks-only"], extra_env={"HOME": str(home)})
    assert result.returncode != 0 and not (home / "hooks.json").exists()
    assert f"NOT WRITTEN: {project / '.codex/hooks.json'} leads out of the project through a link" in result.stdout
    # The home folder is not a project: its .codex is the folder Codex keeps its own hooks.json in.
    result = run_upgrade(["--hooks-for", str(home), "--hooks-only"], extra_env={"HOME": str(home)})
    assert result.returncode != 0 and list(home.iterdir()) == []
    assert "--hooks-for names your home folder, which is not a project. Nothing was changed." in result.stderr


def locked(folder):
    """Make a folder one that cannot be written to; skip where this account writes anyway (root)."""
    folder.chmod(0o555)
    if os.access(folder, os.W_OK):
        folder.chmod(0o755)
        pytest.skip("this account can write to a folder whatever its mode")


def test_a_hook_file_marked_read_only_is_not_written(home):
    """A new file can be renamed over a read-only one wherever the folder can be written. That
    would be a way round what the mark says."""
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    hooks.write_text("{}\n")
    hooks.chmod(0o444)
    if os.access(hooks, os.W_OK):
        pytest.skip("this account can write to a file whatever its mode")
    result = install(home, ["codex"], scope="home")
    assert hooks.read_text() == "{}\n" and stat.S_IMODE(hooks.stat().st_mode) == 0o444
    said = f"{hooks} could not be written (the file is marked read-only). Nothing was changed."
    assert f"NOT WIRED: {said}\n" in result.stdout
    assert line_for(result, "Codex") == (f"    Codex: memory server registered. Hooks NOT wired: {said} Once that file "
                                         "can be written, run: ./install.sh --client codex --scope home")


def test_a_project_file_that_could_not_be_used_is_given_the_project_command_to_run_again(home, tmp_path):
    """The command to run again said --scope home whichever file it was about. For a
    project's file that wires every project instead of the one she asked for."""
    connect(home, "claude-code", "codex")
    project = tmp_path / "ferry timetable"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude/settings.local.json").write_text("{ // mine\n}\n")
    (project / ".codex").mkdir()
    locked(project / ".codex")
    try:
        result = install(home, ["claude-code", "codex"], hooks_for=project)
    finally:
        (project / ".codex").chmod(0o755)
    again = f"./install.sh --client claude-code --client codex --hooks-for '{project}'"
    assert line_for(result, "Claude Code").endswith(f"Nothing in it was changed. Correct that file, then run: {again}")
    assert line_for(result, "Codex").endswith(f"Nothing was changed. Once that file can be written, run: {again}")
    assert "--scope home" not in result.stdout


def test_a_link_into_a_folder_that_cannot_be_written_names_both_and_changes_neither(home):
    connect(home, "claude-code")
    kept = home / "dotfiles" / "settings.json"
    kept.parent.mkdir()
    kept.write_text('{"model": "example"}\n')
    (home / ".claude").mkdir()
    link = home / ".claude/settings.json"
    link.symlink_to(kept)
    locked(kept.parent)
    try:
        result = install(home, ["claude-code"], scope="home")
    finally:
        kept.parent.chmod(0o755)
    assert result.returncode == 0, result.stderr
    assert (f"NOT WIRED: {link}, a link to {kept.resolve()}, could not be written (Permission denied). "
            "Nothing was changed.") in result.stdout
    assert link.is_symlink() and kept.read_text() == '{"model": "example"}\n'
    assert "Hooks NOT wired" in line_for(result, "Claude Code")


def test_a_claude_md_that_cannot_be_written_does_not_stop_the_install(home):
    """The hooks are written first and do not depend on the note in ~/.claude/CLAUDE.md."""
    connect(home, "claude-code")
    note = home / ".claude/CLAUDE.md"
    note.parent.mkdir()
    note.write_text("# Mine\n")
    note.chmod(0o444)
    if os.access(note, os.W_OK):
        pytest.skip("this account can write to a file whatever its mode")
    result = install(home, ["claude-code"], scope="home")
    assert result.returncode == 0, result.stderr
    assert f"  NOT ADDED: the Sill ambient block could not be written to {note} (Permission denied). The hooks work without it.\n" in result.stdout
    assert note.read_text() == "# Mine\n"
    assert f"Hooks wired in {home / '.claude/settings.json'}" in line_for(result, "Claude Code")


@pytest.mark.parametrize("existing", [b"# Mine\r\n\r\nA line of my own.\r\n", b"# Mine\n\nA line of my own.", b"# Mine\n\n\n"],
                         ids=["crlf", "no-final-newline", "blank-lines"])
def test_the_note_is_added_after_what_claude_md_holds_and_changes_none_of_it(home, existing):
    """'without touching what is already there': the file was read as text and written back whole,
    and a file with CRLF line endings came back with LF."""
    connect(home, "claude-code")
    note = home / ".claude/CLAUDE.md"
    note.parent.mkdir()
    note.write_bytes(existing)
    install(home, ["claude-code"], scope="home")
    body = note.read_bytes()
    assert body.startswith(existing) and b"<!-- sill:home-scope-ambient -->" in body[len(existing):]
    assert b"\n\n<!-- sill" in body.replace(b"\r\n", b"\n")                  # one empty line between hers and Sill's
    again = note.read_bytes()
    install(home, ["claude-code"], scope="home")
    assert note.read_bytes() == again


# --- 5. both scopes ---------------------------------------------------------------

def test_a_project_is_not_given_codex_hooks_when_the_home_file_holds_them_all(home, tmp_path):
    """Home hooks first and a project later has the same result as both at once: twenty in Codex."""
    connect(home, "claude-code", "codex")
    install(home, ["claude-code", "codex"], scope="home")
    project = tmp_path / "project"
    project.mkdir()
    result = install(home, ["claude-code", "codex"], hooks_for=project)
    assert result.returncode == 0, result.stderr
    assert not (project / ".codex").exists()
    assert len(sill_commands(project / ".claude/settings.local.json")) == HOOK_COUNT     # Claude Code runs one handler once
    step_nine, closing = result.stdout.split("=== Step 10/10", 1)
    at_home = home / ".codex/hooks.json"
    said = (f"{at_home} already holds all {HOOK_COUNT} of Sill's hooks, and Codex loads that file in every project. "
            "With a second set here Codex would list each hook twice.")
    assert f"    NOT WRITTEN: {project}/.codex/hooks.json. {said}\n" in step_nine
    assert f"      {project}/.codex/hooks.json was NOT written: {said}\n" in closing
    assert f"Hooks wired in {at_home}" in line_for(result, "Codex")


def test_a_home_file_that_codex_refuses_whole_does_not_keep_a_project_from_its_hooks(home, tmp_path):
    """All ten of Sill's hooks in a home file with a top-level key Codex does not know: Codex loads
    none of them, so that file covers no project."""
    connect(home, "codex")
    at_home = home / ".codex/hooks.json"
    wiring.refresh(TEMPLATE, at_home, REPO_ROOT / "plugin", sys.executable, str(home.parent / "instance.env"), codex=True)
    at_home.write_text(json.dumps({"version": 1, **json.loads(at_home.read_text())}))
    project = tmp_path / "ferry timetable"
    project.mkdir()
    result = install(home, ["codex"], hooks_for=project)
    assert len(sill_commands(project / ".codex/hooks.json")) == HOOK_COUNT and "NOT WRITTEN" not in result.stdout
    closing = closing_of(result)
    assert (f'      {at_home} has 1 top-level entry besides "description" and "hooks". Codex refuses a hook file that '
            "has any, and loads none of its hooks. Remove what is not Codex's from that file.\n") in closing
    assert "twice" not in result.stdout and "/hooks lists" not in closing


def test_one_sill_hook_in_the_home_file_does_not_keep_the_other_nine_out_of_a_project(home, tmp_path):
    """With clear-handoff alone in the home file the project's file was skipped, with 'already
    covers every project' and 'with both Codex lists each hook twice'. There was then no prompt
    recall and no guard in either file."""
    connect(home, "codex")
    at_home = home / ".codex/hooks.json"
    wiring.refresh(TEMPLATE, at_home, REPO_ROOT / "plugin", sys.executable, str(home.parent / "instance.env"), codex=True)
    data = json.loads(at_home.read_text())
    at_home.write_text(json.dumps({"hooks": {"SessionStart": data["hooks"]["SessionStart"]}}))
    project = tmp_path / "ferry timetable"
    project.mkdir()
    result = install(home, ["codex"], hooks_for=project)
    in_project = project / ".codex/hooks.json"
    assert len(sill_commands(in_project)) == HOOK_COUNT and "NOT WRITTEN" not in result.stdout
    assert f"Hooks wired in {at_home} and {in_project}: all {HOOK_COUNT}. {STARTED}" in line_for(result, "Codex")
    # What is doubled is said of the one hook that is, and only in the project where it is.
    assert (f"      Once Codex trusts {project}, it loads {at_home} and {in_project} there. 1 Sill hook is in both "
            "(clear-handoff), so Codex will list it twice and can run it twice. Remove it from one of the two "
            "files.\n") in closing_of(result)
    assert result.stdout.count("twice") == 2


@needs_codex
def test_codex_lists_every_hook_twice_when_both_files_hold_them(home, tmp_path):
    """Why the installer refuses the pair. If a later Codex merges the two, this test says so."""
    project = tmp_path / "project"
    project.mkdir()
    for destination in (home / ".codex/hooks.json", project / ".codex/hooks.json"):
        wiring.refresh(TEMPLATE, destination, REPO_ROOT / "plugin", sys.executable, str(home.parent / "instance.env"), codex=True)
    (home / ".codex/config.toml").write_text(f'[projects."{project}"]\ntrust_level = "trusted"\n')
    listed = list_hooks(home / ".codex", home, project)
    assert len(listed["hooks"]) == 2 * HOOK_COUNT
    assert sorted({hook["source"] for hook in listed["hooks"]}) == ["project", "user"]


# --- 6. a settings file Sill cannot parse, or with hooks switched off ---------------

@pytest.mark.parametrize("number", ["0.1234567890123456789012345", "1e309", "-1e-400", "NaN"])
def test_wiring_leaves_a_number_it_cannot_write_back_alone(home, number):
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    before = ('{"unrelated": [' + number + ']}\n').encode()
    settings.write_bytes(before)
    result = install(home, ["claude-code"], scope="home")
    assert result.returncode == 0 and settings.read_bytes() == before
    assert result.stdout.count("NOT WIRED:") == 1
    assert f"NOT WIRED: {settings} holds a number Sill cannot write back" in result.stdout
    assert "Hooks NOT wired" in closing_of(result)
    settings.write_text('{"unrelated": [0.1, 1.25e-6]}')
    install(home, ["claude-code"], scope="home")
    assert json.loads(settings.read_text())["unrelated"] == [0.1, 1.25e-6]
    assert len(sill_commands(settings)) == HOOK_COUNT


def test_claude_settings_with_a_comment_are_named_with_the_line_and_left(home):
    """docs/hooks.md suggested commenting an entry out. The installer then stopped at step 9
    of 10 with a JSONDecodeError traceback, after everything else had succeeded."""
    connect(home, "claude-code", "codex")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    text = '{\n  "permissions": {},\n  // "hooks": {}\n  "model": "example"\n}\n'
    settings.write_text(text)
    result = install(home, ["claude-code", "codex"], scope="home")
    assert result.returncode == 0, result.stderr
    assert settings.read_text() == text
    assert not (home / ".claude/CLAUDE.md").exists()       # no note about hooks that are not there
    said = f"{settings} is not valid JSON: line 3, column 3"
    assert f"NOT WIRED: {said}" in result.stdout
    assert f"Hooks NOT wired: {said}" in line_for(result, "Claude Code")
    assert f"Hooks wired in {home / '.codex/hooks.json'}" in line_for(result, "Codex")    # the other client still is


@pytest.mark.parametrize("text, said", [
    ('["not", "an", "object"]', "does not hold a JSON object"),
    ('{"hooks": ["a list"]}', 'has a "hooks" entry that is not an object'),
    ('{"hooks": {"Stop": null}}', 'has hooks under "Stop" that are not in the shape Sill reads'),
    ('{"hooks": {"Stop": [{"hooks": [{"command": 7}]}]}}', 'has hooks under "Stop" that are not in the shape Sill reads'),
    ('{"hooks": {"AnEventOfHerOwn": null}}', "has hooks under one of its events that are not in the shape Sill reads"),
    ('{"cleanupPeriodDays": ' + "9" * 4600 + "}", "holds a number too long for Sill to read"),
], ids=["not-an-object", "hooks-a-list", "event-null", "command-a-number", "an-event-of-her-own", "a-long-number"])
def test_settings_in_a_shape_sill_does_not_read_are_left_without_a_traceback(home, text, said):
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(text)
    result = install(home, ["claude-code"], scope="home")
    assert result.returncode == 0, result.stderr
    assert settings.read_text() == text
    assert f"NOT WIRED: {settings} {said}" in result.stdout and "Hooks NOT wired" in line_for(result, "Claude Code")
    assert "AnEventOfHerOwn" not in result.stdout           # a name from her file is not repeated


@pytest.mark.parametrize("obstacle, said, then", [
    ("pipe", "is not an ordinary file, so Sill did not read it.", "Correct that file, then run"),
    ("loop", "could not be read (it is a link that leads back to itself).", "Once it can be read, run"),
    ("no-permission", "could not be read (Permission denied).", "Once it can be read, run"),
])
def test_a_home_file_that_cannot_be_read_is_said_and_the_closing_lines_still_print(home, obstacle, said, then):
    """A link to itself got a good line at step 9 and a traceback in the closing lines. A named
    pipe held the installer, closing lines and all, until it was stopped."""
    connect(home, "claude-code", "codex")
    hooks = home / ".codex/hooks.json"
    if obstacle == "pipe":
        os.mkfifo(hooks)
    elif obstacle == "loop":
        hooks.symlink_to(hooks)
    else:
        hooks.write_text("{}")
        hooks.chmod(0o000)
        if os.access(hooks, os.R_OK):
            pytest.skip("this account reads a file whatever its mode")
    try:
        result = install(home, ["claude-code", "codex"], scope="home", timeout=60)
    finally:
        if obstacle == "no-permission":
            hooks.chmod(0o644)
    assert result.returncode == 0, result.stderr
    assert f"NOT WIRED: {hooks} {said} Nothing in it was changed.\n" in result.stdout
    assert line_for(result, "Codex") == (f"    Codex: memory server registered. Hooks NOT wired: {hooks} {said} Nothing "
                                         f"in it was changed. {then}: {HOME_COMMAND}")
    assert "Hooks wired in" in line_for(result, "Claude Code") and "./uninstall.sh" in closing_of(result)


def test_a_project_folder_that_cannot_be_searched_is_said_and_the_closing_lines_still_print(home, tmp_path):
    """Step 9 said it plainly, and the closing lines then ended in a PermissionError traceback."""
    connect(home, "claude-code")
    project = tmp_path / "ferry timetable"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude").chmod(0o000)
    try:
        if os.access(project / ".claude", os.X_OK):
            pytest.skip("this account searches a folder whatever its mode")
        result = install(home, ["claude-code"], hooks_for=project)
    finally:
        (project / ".claude").chmod(0o755)
    settings = project / ".claude/settings.local.json"
    assert result.returncode == 0, result.stderr
    assert line_for(result, "Claude Code") == (
        f"    Claude Code: memory server registered. Hooks NOT wired: {settings} could not be read (Permission denied). "
        f"Nothing in it was changed. Once it can be read, run: ./install.sh --client claude-code --hooks-for '{project}'")
    assert "Could not read back" not in result.stdout


def test_a_setting_no_shell_command_can_hold_does_not_end_the_install(home):
    """A NUL in a setting put in front of one of Sill's commands: step 9 ended in 'ValueError:
    Cannot write an invalid hook command', and there were no closing lines."""
    connect(home, "codex")
    hooks = home / ".codex/hooks.json"
    wiring.refresh(TEMPLATE, hooks, REPO_ROOT / "plugin", "/old/venv/bin/python", str(home.parent / "instance.env"), codex=True)
    data = json.loads(hooks.read_text())
    first = data["hooks"]["Stop"][0]["hooks"][0]
    first["command"] = "env EXAMPLE=a\x00b " + first["command"][len("env "):]
    hooks.write_text(json.dumps(data))
    before = hooks.read_bytes()
    result = install(home, ["codex"], scope="home")
    assert result.returncode == 0 and hooks.read_bytes() == before
    assert (f"NOT WIRED: {hooks} holds one of Sill's hook commands with a setting in front that cannot be written "
            "back as a shell command. Nothing in it was changed.\n") in result.stdout
    assert "Sill is installed." in result.stdout and "    Codex: " in closing_of(result)


def test_a_claude_md_that_is_a_named_pipe_does_not_hold_the_install(home):
    connect(home, "claude-code")
    (home / ".claude").mkdir()
    os.mkfifo(home / ".claude/CLAUDE.md")
    result = install(home, ["claude-code"], scope="home", timeout=60)
    assert result.returncode == 0, result.stderr
    assert "NOT ADDED: the Sill ambient block could not be written to" in result.stdout and "it is not an ordinary file" in result.stdout
    assert f"Hooks wired in {home / '.claude/settings.json'}" in line_for(result, "Claude Code")


def test_a_second_file_sill_cannot_read_does_not_unsay_the_hooks_that_are_wired(home, tmp_path):
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text("{ // mine\n}\n")
    project = tmp_path / "project"
    project.mkdir()
    result = install(home, ["claude-code"], hooks_for=project)
    line = line_for(result, "Claude Code")
    assert f"Hooks wired in {project / '.claude/settings.local.json'}: all {HOOK_COUNT}. {STARTED}" in line
    assert "NOT wired" not in line
    # Said beneath, about that file, and with no command: this install was not asked to write it.
    assert (f"      {settings} is not valid JSON: line 1, column 3 (Expecting property name enclosed in double quotes). "
            "This install left that file alone.\n") in result.stdout
    assert settings.read_text() == "{ // mine\n}\n" and "--scope home" not in result.stdout


def test_the_parse_error_repeats_nothing_from_the_file(home):
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text('{"env": {"EXAMPLE_TOKEN": "s3cret-value"},}\n')
    result = install(home, ["claude-code"], scope="home")
    assert "NOT WIRED" in result.stdout and "s3cret-value" not in result.stdout + result.stderr


def test_hooks_switched_off_in_claude_settings_are_written_and_warned_about_and_the_note_is_not_added(home):
    """`"disableAllHooks": true` used to get the ten hooks and a plain 'Wrote'. Then it got a
    warning, and beside it a note in ~/.claude/CLAUDE.md telling every session that the hooks run."""
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text('{"disableAllHooks": true}\n')
    result = install(home, ["claude-code"], scope="home")
    data = json.loads(settings.read_text())
    assert data["disableAllHooks"] is True and len(sill_commands(settings)) == HOOK_COUNT
    step_nine, closing = result.stdout.split("=== Step 10/10", 1)
    assert f'WARNING: {settings} has "disableAllHooks": true, so Claude Code runs none of the hooks in it.' in step_nine
    assert (f"    The Sill note was NOT added to {home / '.claude/CLAUDE.md'}: it says the hooks run, and {settings} "
            "switches them off.\n") in step_nine
    assert not (home / ".claude/CLAUDE.md").exists()
    assert f'{settings} has "disableAllHooks": true, so Claude Code runs none of these hooks until that is changed.' in closing
    again = install(home, ["claude-code"], scope="home")             # and on a run that writes nothing
    assert "already up to date" in again.stdout and "WARNING" in again.stdout and not (home / ".claude/CLAUDE.md").exists()
    # Switched on again, the next run adds the note.
    settings.write_text(json.dumps({**data, "disableAllHooks": False}))
    install(home, ["claude-code"], scope="home")
    assert (home / ".claude/CLAUDE.md").exists()


def test_the_switch_in_the_home_file_is_said_of_a_projects_hooks_too(home, tmp_path):
    """With the switch in ~/.claude/settings.json and hooks in a project only, the closing lines
    said the ten were wired and nothing else."""
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text('{"disableAllHooks": true}\n')
    project = tmp_path / "ferry timetable"
    project.mkdir()
    result = install(home, ["claude-code"], hooks_for=project)
    assert f'      {settings} has "disableAllHooks": true, so Claude Code runs none of these hooks until that is changed.\n' in closing_of(result)
    assert settings.read_text() == '{"disableAllHooks": true}\n'
    # And she is not then told to look for a line that the prompt hook will not print.
    assert "[TIME]" not in closing_of(result)
    assert "    Sill started those scripts itself, on a made-up event. That is not proof that a client runs them.\n" in closing_of(result)


def test_the_note_is_not_added_beside_a_file_that_registers_none_of_this_versions_hooks(home):
    """A Claude Code file left as it was because its one Sill command is in a form Sill does not
    write: nothing in it is a hook Sill can vouch for, and the note would say that they run."""
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command":
        f"{sys.executable} {REPO_ROOT / 'plugin/hooks/track-reuse.py'} --an-argument-of-her-own"}]}]}}))
    before = settings.read_bytes()
    result = install(home, ["claude-code"], scope="home")
    assert settings.read_bytes() == before and not (home / ".claude/CLAUDE.md").exists()
    assert (f"    The Sill note was NOT added to {home / '.claude/CLAUDE.md'}: it says the hooks are registered, and "
            f"{settings} registers none of this version's.\n") in result.stdout
    assert "Hooks NOT wired" in line_for(result, "Claude Code")


def test_hooks_false_is_left_alone_and_said_and_the_note_is_not_added(home):
    """The file was left alone, said to be NOT WIRED, and the note that says the hooks are
    registered was added to ~/.claude/CLAUDE.md all the same."""
    connect(home, "claude-code")
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text('{"hooks": false}\n')
    result = install(home, ["claude-code"], scope="home")
    assert settings.read_text() == '{"hooks": false}\n'
    assert f'NOT WIRED: {settings} has "hooks": false' in result.stdout
    assert f'Hooks NOT wired: {settings} has "hooks": false.' in line_for(result, "Claude Code")
    assert not (home / ".claude/CLAUDE.md").exists() and "ambient block" not in result.stdout


@pytest.mark.parametrize("setting", ["hooks = false", "codex_hooks = false"])
def test_hooks_switched_off_in_codex_config_are_said_in_the_closing_lines(home, setting):
    """Codex takes either name for the switch. It was reported as `hooks = false` whichever
    was written, which is a line she would not find in a file that says `codex_hooks`."""
    connect(home, "codex")
    config = home / ".codex/config.toml"
    config.write_text(config.read_text() + f"\n[features]\n{setting}\n")
    before = config.read_bytes()
    result = install(home, ["codex"], scope="home")
    assert len(sill_commands(home / ".codex/hooks.json")) == HOOK_COUNT
    assert f"{config} has {setting} under [features], so Codex runs none of these hooks until that is changed." in result.stdout
    assert config.read_bytes() == before                    # read, never written


# --- the whole install, from its first step ------------------------------------------

def whole(runtime, *args):  # noqa: F811
    checkout, home, env = runtime
    result = subprocess.run(["/bin/bash", str(checkout / "install.sh"), *args], cwd=home,
                            env=env | {"SILL_LOG_DIR": env["TEST_FIXTURE"] + "/hook-logs"},
                            text=True, capture_output=True, timeout=180)
    assert "Traceback" not in details(result), details(result)
    return result


BOTH = ("--no-seed", "--client", "claude-code", "--client", "codex", "--scope", "home")


def started_services(env):
    calls = Path(env["TEST_FIXTURE"]) / "docker-calls"
    return [call for call in (calls.read_text().splitlines() if calls.exists() else []) if '"up"' in call]


def test_an_install_into_a_claude_folder_that_cannot_be_written_goes_on_and_says_so(runtime):  # noqa: F811
    """The tests of an unwritable folder used to begin at step 9, with the clients registered by
    hand. Begun where an install begins, this one stopped at step 6 on `mkdir: ... Permission
    denied`, with no closing lines."""
    checkout, home, env = runtime
    (home / ".claude").mkdir()
    locked(home / ".claude")
    try:
        result = whole(runtime, *BOTH)
    finally:
        (home / ".claude").chmod(0o755)
    assert result.returncode == 0, details(result)
    settings = home / ".claude/settings.json"
    assert (f"    NOT LINKED: {home}/.claude/plugins/local/sill-plugin could not be made (Permission denied). "
            "Nothing in this install needs that link.\n") in result.stdout
    said = f"{settings} could not be written (Permission denied). Nothing was changed."
    assert f"NOT WIRED: {said}\n" in result.stdout
    closing = closing_of(result)
    assert (f"    Claude Code: memory server registered. Hooks NOT wired: {said} Once that file can be written, run: "
            f"{HOME_COMMAND} --no-seed\n") in closing
    assert f"    Codex: memory server registered. Hooks wired in {home / '.codex/hooks.json'}: all 10. {STARTED}\n" in closing
    assert list((home / ".claude").iterdir()) == [] and "./uninstall.sh" in closing      # nothing was made in it


def test_an_install_that_cannot_register_a_client_stops_before_it_starts_anything(runtime):  # noqa: F811
    """With ~/.codex not writable and no config.toml in it, the preview of the registrations
    passed, every service was started, Claude Code was registered, and the install stopped at
    step 8 with `could not read or update the config (PermissionError)`. The preview now fails
    where the registration would."""
    checkout, home, env = runtime
    (home / ".codex").mkdir()
    locked(home / ".codex")
    try:
        result = whole(runtime, *BOTH)
    finally:
        (home / ".codex").chmod(0o755)
    assert result.returncode != 0
    assert (f"sill connect: {home}/.codex/config.toml: the folder {home}/.codex cannot be written to, so the "
            "registration could not be saved there\n"
            "install.sh: a client could not be registered (see the line above), so the install stopped here. "
            "No service was started and no client's settings were changed.\n") in result.stderr
    assert started_services(env) == [] and "Step 3/10" not in result.stdout
    assert not (home / ".claude.json").exists() and not (home / ".claude").exists()      # nothing half done
    assert "Sill is installed" not in result.stdout


@pytest.mark.parametrize("folder, title, file", [(".codex", "Codex", ".codex/hooks.json"),
                                                 (".claude", "Claude Code", ".claude/settings.json")])
def test_a_folder_that_cannot_be_written_after_the_clients_are_registered_is_said_and_the_closing_lines_print(runtime, folder, title, file):  # noqa: F811
    """The whole install, twice: once to register the clients, then again with one client's
    folder read-only. A read-only ~/.codex used to end the second at step 9 of 10 with a
    PermissionError traceback and no closing lines."""
    checkout, home, env = runtime
    assert whole(runtime, "--no-seed", "--client", "claude-code", "--client", "codex").returncode == 0     # no hooks yet
    before = sorted(str(path.relative_to(home / folder)) for path in (home / folder).rglob("*")) if (home / folder).exists() else []
    (home / folder).mkdir(exist_ok=True)
    locked(home / folder)
    try:
        result = whole(runtime, *BOTH)
    finally:
        (home / folder).chmod(0o755)
    assert result.returncode == 0, details(result)
    target = home / file
    said = f"{target} could not be written (Permission denied). Nothing was changed."
    step_nine, closing = result.stdout.split("=== Step 9/10", 1)[1].split("=== Step 10/10", 1)
    assert f"NOT WIRED: {said}\n" in step_nine
    assert (f"    {title}: memory server registered. Hooks NOT wired: {said} Once that file can be written, run: "
            f"{HOME_COMMAND} --no-seed\n") in closing
    assert sorted(str(path.relative_to(home / folder)) for path in (home / folder).rglob("*")) == before      # nothing was changed
    assert not (home / ".claude/CLAUDE.md").exists() or folder == ".codex"          # no note about hooks that are not there
    other = "Codex" if title == "Claude Code" else "Claude Code"
    assert f"    {other}: memory server registered. Hooks wired in" in closing      # the other client still is
    assert "To check the install and its hooks again: ./verify.sh --no-seed\n" in closing and "./uninstall.sh" in closing


def test_the_plugin_link_is_made_where_it_can_be(runtime):  # noqa: F811
    checkout, home, env = runtime
    assert whole(runtime, "--no-seed", "--client", "claude-code").returncode == 0
    link = home / ".claude/plugins/local/sill-plugin"
    assert link.is_symlink() and link.resolve() == (checkout / "plugin").resolve()


# --- upgrade.sh --hooks-only and the interpreter it is given ---------------------------

def test_hooks_only_refuses_an_interpreter_that_cannot_carry_the_hooks(tmp_path):
    """A plain Python named with SILL_PYTHON, with none of Sill's packages: both files were
    written, the command ended 0, and four hooks in each then failed on `No module named 'dotenv'`."""
    project = tmp_path / "ferry timetable"
    project.mkdir()
    bare = tmp_path / "bare-python"
    bare.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -S "$@"\n')       # this Python, with no packages
    bare.chmod(0o755)
    result = run_upgrade(["--hooks-for", str(project), "--hooks-only"], extra_env={"SILL_PYTHON": str(bare)})
    assert result.returncode != 0 and list(project.iterdir()) == []
    assert (f"FAIL: {bare} cannot run Sill's hooks: it is older than Python 3.10 or has none of Sill's packages. "
            "Nothing was changed.") in result.stderr


# --- the words the documents share with the installer ------------------------------

def plain(text):
    return " ".join(text.replace("`", "").split())


@pytest.mark.parametrize("document", ["README.md", "docs/desktop-clients.md", "docs/onboarding/01-install.md"])
def test_the_documents_carry_the_installers_trust_sentences(document):
    text = plain((REPO_ROOT / document).read_text())
    assert plain(wiring.CODEX_TRUST) in text
    assert plain(wiring.CODEX_PROJECT_TRUST) in text


@pytest.mark.parametrize("document", ["README.md", "docs/onboarding/01-install.md"])
def test_the_one_command_for_the_two_cli_clients_is_written_down(document):
    assert HOME_COMMAND in (REPO_ROOT / document).read_text()


@pytest.mark.parametrize("document", ["README.md", "docs/onboarding/01-install.md", "docs/desktop-clients.md"])
def test_the_documents_say_of_the_hook_check_only_what_it_does(document):
    """'reads the hooks as they are wired ... and runs each once'. It runs nothing that a hook
    file says, and what it does start shows nothing about the client."""
    text = plain((REPO_ROOT / document).read_text())
    for claim in ("runs each once", "whether each one runs", "runs each command", "ran on a test event"):
        assert claim not in text
    assert "starts" in text and ("not show that a client runs" in text or "not proof that a client runs" in text)


def test_an_error_of_the_hook_writers_own_is_one_line_and_the_install_goes_on(home, tmp_path):
    """Whatever the writer meets that it did not foresee, the person an install is for is shown a
    sentence and the closing lines, not a traceback and a stop at step 9 of 10."""
    checkout = own_checkout(tmp_path)
    writer = checkout / "scripts/install_hooks.py"
    writer.write_text(writer.read_text().replace(
        "    rendered = render(template, plugin, python, env_file)\n",
        "    rendered = render(template, plugin, python, env_file)\n    raise KeyError('an error nobody foresaw')\n", 1))
    connect(home, "codex")
    result = install(home, ["codex"], scope="home", checkout=checkout)
    assert result.returncode == 0, result.stderr
    assert ("NOT WIRED: Sill stopped on an error of its own while working on a hook file (KeyError). Look at that "
            "file before running this again. Set SILL_HOOK_CHECK_DEBUG=1 to see where it stopped.\n") in result.stdout
    assert "nobody foresaw" not in result.stdout + result.stderr
    assert line_for(result, "Codex").startswith("    Codex: memory server registered. Hooks NOT wired.")


def test_the_note_for_every_session_does_not_tell_a_reader_to_leave_codex_without_hooks():
    """'re-run ./install.sh --hooks-for <path> for just the projects you want, then remove the
    home-scope entries'. While the home Codex file holds Sill's hooks the installer leaves a
    project's Codex file unwritten, so in that order Codex ends with no hooks at all."""
    text = plain((REPO_ROOT / "plugin" / "claude.home.md.template").read_text())
    assert "then remove the home-scope entries" not in text
    first, second = text.index("first remove the Sill entries"), text.index("./install.sh --hooks-for <path>")
    assert first < second and "leaves a project's Codex file unwritten" in text


def test_the_readme_no_longer_says_both_scopes_can_be_used_together():
    text = plain((REPO_ROOT / "README.md").read_text())
    assert "You can use both in the same install." not in text
    assert "Use one or the other" in text


@pytest.mark.parametrize("document", ["install.sh", "docs/extending.md"])
def test_project_scope_is_not_said_to_keep_one_projects_memories_from_another(document):
    """Both promised 'no cross-project mixing' for project scope. That holds for the hooks.
    The memory server is registered with each client as a whole, so the tools reach the one
    store from any project whichever scope the hooks have."""
    text = plain((REPO_ROOT / document).read_text().replace("#", " "))
    assert "no cross-project mixing" not in text
    assert "sessions in any project can read and write the one store" in text
