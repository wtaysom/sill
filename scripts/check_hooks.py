#!/usr/bin/env python3
"""Say which of Sill's hooks Claude Code and Codex have, and whether Sill's hook scripts start.

verify.sh calls `check` for its fourth check, and install.sh calls `banner`
for its closing lines. Each does two things and nothing else.

It reads. The clients' hook files say which of Sill's hooks are registered and
under which event. Each such command names an interpreter, a script and a
settings file; these are looked for on disk, with `~` and `$HOME` filled in as
/bin/sh would. Codex's config.toml holds its trust records, and is never
written. A hook is Sill's when its command is an interpreter and a script from
this checkout's plugin/hooks, with or without settings in front. Nothing that
a hook file says is run or passed on: not a command, not a word in front of
one, not a setting, not a time limit.

It starts Sill's own scripts. Each hook script of this checkout that some file
registers is started once, by this program, as two words and no shell: the
interpreter this install writes into hook commands, and the script. That is
done only for a hook whose own command names that same interpreter. The script
gets a made-up event and an environment made here (scratch_environment): everything a
hook writes goes to a temporary folder that is removed afterwards, and the one
database address it is given is a folder of that temporary folder, where
nothing listens. Its home and its state folder are in that temporary folder
too and the conversation search is switched off, so no started script can
search a person's earlier conversations or read a person's identity card. A
command that is not Sill's is never started, and neither is any program that
only a hook file names.

That shows that each script, and everything it imports, loads under that
interpreter and ends cleanly. It does not show that a client runs the hook:
for that the client has to be restarted, and in Codex the hook approved.

`check` ends 0 when nothing is wrong and nothing is left to do, 3 when
something is left for the person to do (hooks not registered, not yet trusted
in Codex, switched off), and 4 when something a registered hook's command
names is missing or its script does not start and end cleanly. Any other
status means this program stopped on an error of its own, and says nothing
about the hooks.
"""
import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path

# This program writes nothing outside the temporary folder it makes: not even Python's own
# cache of the modules it imports from the checkout.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import install_hooks as wiring  # noqa: E402

CLI_CLIENTS = ("claude-code", "codex")
TITLES = {"claude-code": "Claude Code", "codex": "Codex", "claude-desktop": "Claude Desktop"}
SOUND, OWN_ERROR, TO_DO, BROKEN = 0, 2, 3, 4
CANNED_PROMPT = "System: Sill is checking that this hook starts."
# The events each client runs hooks on: Claude Code's as its 2.1 program lists them, Codex's as
# its 0.180 loader accepts them (it passes over any other name without a word). Used for one
# thing: to say, of a Sill hook found under some other event than the one Sill wires it under,
# whether the client has such an event at all.
EVENTS = {
    "claude-code": {
        "PreToolUse", "PostToolUse", "PostToolUseFailure", "PostToolBatch", "Notification", "UserPromptSubmit",
        "UserPromptExpansion", "SessionStart", "SessionEnd", "Stop", "StopFailure", "SubagentStart", "SubagentStop",
        "PreCompact", "PostCompact", "PreModelSwitch", "PostModelSwitch", "PermissionRequest", "PermissionDenied",
        "Setup", "TeammateIdle", "TaskCreated", "TaskCompleted", "Elicitation", "ElicitationResult", "ConfigChange",
        "WorktreeCreate", "WorktreeRemove", "InstructionsLoaded", "CwdChanged", "FileChanged", "DirectoryAdded",
        "MessageDisplay"},
    "codex": {"PreToolUse", "PermissionRequest", "PostToolUse", "PreCompact", "PostCompact", "SessionStart",
              "SessionEnd", "UserPromptSubmit", "SubagentStart", "SubagentStop", "Stop"},
}
# Said once wherever a script was started, so that "started and ended cleanly" is not read as
# something a client did.
STARTED = "Sill started those scripts itself, on a made-up event."


# --- reading what is on disk ---------------------------------------------------

def read_json(path):
    """A JSON file's object: {} when the file is absent, None when it cannot be read."""
    try:
        text = wiring.read_file(path)
    except wiring.Unreadable:
        return None
    if text is None:
        return {}
    try:
        data = json.loads(text) if text.strip() else {}
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def read_toml(path):
    """A TOML file's table: {} when absent, None when unreadable or this Python has no TOML reader."""
    try:
        text = wiring.read_file(path)
    except wiring.Unreadable:
        return None
    if text is None:
        return {}
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError:
            return None
    try:
        return tomllib.loads(text)
    except (ValueError, RecursionError):
        return None


def codex_config():
    return wiring.codex_home() / "config.toml"


def registry(client):
    """The file a client keeps its memory servers in, and the key they are under."""
    home = Path.home()
    if client == "codex":
        return codex_config(), "mcp_servers"
    if client == "claude-code":
        return home / ".claude.json", "mcpServers"
    return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json", "mcpServers"


def server_registered(client):
    """True or False for the Sill memory server in that client's settings; None when they cannot be read.

    An entry counts when it is a table of its own. A bare name with nothing
    under it (`"sill": null`) starts no server.
    """
    path, key = registry(client)
    data = read_toml(path) if client == "codex" else read_json(path)
    if data is None:
        return None
    servers = data.get(key)
    return isinstance(servers, dict) and isinstance(servers.get("sill"), dict)


def template_hooks(template):
    """For each script the template wires: the event it is wired under, its matcher and its time limit."""
    data = json.loads(Path(template).read_text())
    return {hook["command"].split("/")[-1]: (event, entry.get("matcher"), hook.get("timeout"))
            for event, entries in data["hooks"].items() for entry in entries for hook in entry["hooks"]}


@dataclass
class Entry:
    event: str
    group: int          # position of its matcher group under the event
    index: int          # position inside that group
    reading: object     # wiring.Reading: what the command says, read and not run

    @property
    def name(self):
        return self.reading.name


@dataclass
class HookFile:
    client: str
    path: Path
    scope: str                      # home or project
    project: object = None          # the project folder, for a project's file
    state: str = "absent"           # absent, unreadable, outside, shared with home, or read
    problem: str = ""               # why the file was skipped
    placed: list = field(default_factory=list)      # Sill's hooks, under the event Sill wires each under
    misplaced: list = field(default_factory=list)   # Sill's hooks, under some other event
    elsewhere: list = field(default_factory=list)   # the same form, for a Sill hook script in another folder
    reshaped: list = field(default_factory=list)    # names a Sill hook script in a form Sill does not write
    unreadable: list = field(default_factory=list)  # names one, and is not a shell command
    off: str = ""                   # the setting that stops the client running any of them
    refuses: bool = False           # the file says "hooks": false, so the installer adds none
    unloadable: str = ""            # why the client loads nothing at all from this file
    failures: list = field(default_factory=list)    # (script name, what is wrong), for placed hooks
    unstarted: dict = field(default_factory=dict)   # script name -> why Sill did not start it
    started: set = field(default_factory=set)       # script names that were started and ended cleanly

    @property
    def names(self):
        return sorted({entry.name for entry in self.placed})

    @property
    def any(self):
        return bool(self.placed or self.misplaced or self.elsewhere or self.reshaped or self.unreadable)


def read_hook_file(client, path, scope, template, plugin, project=None):
    found = HookFile(client, Path(path), scope, project)
    if project is not None:
        outside = wiring.leads_out(found.path, project)
        if outside is not None:
            found.state = "outside"
            found.problem = f"{found.path} leads out of the project through a link, to {outside}."
            return found
        found.problem = wiring.shared_home_file(found.path, client == "codex")
        if found.problem:
            found.state = "shared"   # counted at home, never a second set to remove
            return found
    try:
        text, data = wiring.read_settings(found.path)
    except wiring.Unreadable as exc:
        found.state, found.problem = "unreadable", str(exc)
        return found
    if text is None:
        return found
    found.state = "read"
    hooks = data.get("hooks")
    if hooks is False:
        found.off, found.refuses = f'{found.path} has "hooks": false', True
        return found
    names = set(template)
    for event, entries in (hooks or {}).items():
        for group, entry in enumerate(entries):
            for index, hook in enumerate(entry.get("hooks", [])):
                if hook.get("type") != "command":
                    continue
                reading = wiring.read_command(hook.get("command", ""), names, plugin)
                if reading is None:
                    continue
                kept = Entry(event, group, index, reading)
                if reading.kind == "ours":
                    (found.placed if event == template[reading.name][0] else found.misplaced).append(kept)
                else:
                    getattr(found, reading.kind).append(kept)
    if client == "codex":
        extra = [key for key in data if key not in ("description", "hooks")]
        if extra:
            # Asked of Codex 0.180's own loader: "unknown field ..., expected `description` or `hooks`",
            # and not one hook of the file is loaded.
            found.unloadable = (f"{found.path} has {len(extra)} top-level "
                                f"{'entry' if len(extra) == 1 else 'entries'} besides \"description\" and \"hooks\". "
                                "Codex refuses a hook file that has any, and loads none of its hooks")
    return found


def claude_switch(path):
    """What a Claude Code settings file says for disableAllHooks: True, False, or None when it does not say."""
    try:
        _, data = wiring.read_settings(Path(path))
    except wiring.Unreadable:
        return None
    value = data.get("disableAllHooks")
    return value if isinstance(value, bool) else None


def hook_files(template, projects, plugin):
    """Every file the installer can have wired: the two home files, then each project's two."""
    claude_home = Path.home() / ".claude" / "settings.json"
    files = [read_hook_file("claude-code", claude_home, "home", template, plugin),
             read_hook_file("codex", wiring.codex_home() / "hooks.json", "home", template, plugin)]
    for project in projects:
        files.append(read_hook_file("claude-code", project / ".claude" / "settings.local.json", "project",
                                    template, plugin, project))
        files.append(read_hook_file("codex", project / ".codex" / "hooks.json", "project", template, plugin, project))
    config = read_toml(codex_config())
    for found in files:
        if found.refuses or found.state in ("unreadable", "outside"):
            continue
        if found.client == "claude-code":
            # Claude Code takes the setting from the nearest file that has it: the project's
            # own two before the home one.
            nearest = [claude_home]
            if found.scope == "project":
                nearest = [found.path, found.project / ".claude" / "settings.json", claude_home]
            for path in nearest:
                value = claude_switch(path)
                if value is not None:
                    if value:
                        found.off = f'{path} has "disableAllHooks": true'
                    break
            continue
        tables = [(codex_config(), config)]
        if found.scope == "project":
            tables.append((found.path.parent / "config.toml", read_toml(found.path.parent / "config.toml")))
        for path, table in tables:
            features = (table or {}).get("features")
            # Codex takes either name for this switch. Say the one that is in the file,
            # so that the line can be found there.
            written = [key for key in ("hooks", "codex_hooks") if isinstance(features, dict) and features.get(key) is False]
            if written:
                found.off = f"{path} has " + " and ".join(f"{key} = false" for key in written) + " under [features]"
    return files


# --- Codex's trust records -----------------------------------------------------

def _same_file(one, other):
    try:
        return Path(one).resolve() == Path(other).resolve()
    except (OSError, RuntimeError):
        return False


def _snake(event):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def codex_untrusted(found, config):
    """The Sill hooks in a Codex file that config.toml holds no trust record for.

    Codex keeps one table per hook, [hooks.state."<hooks.json path>:<event>:<group>:<index>"],
    with the event in snake_case and a trusted_hash once the person has
    approved it. Returns None when config.toml cannot be read. A record whose
    hash no longer matches the command cannot be told from a good one here:
    Codex computes that hash, and shows such a hook for review again.
    """
    if config is None:
        return None
    state = config.get("hooks", {}).get("state", {}) if isinstance(config.get("hooks"), dict) else {}
    records = {}
    for key, value in (state.items() if isinstance(state, dict) else ()):
        parts = key.rsplit(":", 3)
        if len(parts) == 4 and _same_file(parts[0], found.path):
            records[tuple(parts[1:])] = value
    untrusted = []
    for entry in found.placed:
        record = records.get((_snake(entry.event), str(entry.group), str(entry.index)))
        if not isinstance(record, dict) or not record.get("trusted_hash"):
            untrusted.append(entry)
    return untrusted


def codex_project_trusted(project, config):
    """True when config.toml marks the project, or a folder above it, as trusted; None when unreadable."""
    if config is None:
        return None
    projects = config.get("projects")
    for path, entry in (projects.items() if isinstance(projects, dict) else ()):
        if not isinstance(entry, dict) or entry.get("trust_level") != "trusted":
            continue
        try:
            project.resolve().relative_to(Path(path).resolve())
            return True
        except (ValueError, OSError, RuntimeError):
            continue
    return False


# --- what a command names, looked for on disk ------------------------------------------------

def interpreter_path(word):
    """The program a command's interpreter word names, or None when there is none to run."""
    if "/" not in word:
        return shutil.which(word)
    return word if os.path.isabs(word) and os.path.isfile(word) and os.access(word, os.X_OK) else None


def settings_problem(path, plugin):
    """Why Sill's own reader refuses a hook's settings file, or None. None too where that reader is not to be had."""
    backend = str(Path(plugin).parent / "backend")
    try:
        if backend not in sys.path:
            sys.path.insert(0, backend)
        from instance_config import InstanceConfigError, load_instance_env
    except Exception:               # this interpreter has none of Sill's packages: existence is all it can say
        return None
    try:
        load_instance_env(Path(path))
    except InstanceConfigError as exc:
        # That reader's messages name the setting and the line, and never a value.
        return str(exc).removeprefix(f"{path}: ")
    return None


def static_problem(entry, plugin):
    """What this command names that is not there or cannot be used, or None."""
    reading, missing = entry.reading, []
    if "interpreter" not in reading.unknown and interpreter_path(reading.interpreter) is None:
        missing.append(f"the interpreter {reading.interpreter} does not exist or cannot be run")
    script = Path(plugin) / "hooks" / reading.name
    if not script.is_file():
        missing.append(f"the script {script} does not exist")
    if reading.instance and "instance" not in reading.unknown:
        if not os.path.isabs(reading.instance):
            # The hooks refuse one that is not, and where it would be looked for depends on the client.
            missing.append(f"the settings file {reading.instance} is not named by its full path")
        elif not os.path.isfile(reading.instance):
            missing.append(f"the settings file {reading.instance} does not exist")
        else:
            refused = settings_problem(reading.instance, plugin)
            if refused:
                missing.append(f"the settings file {reading.instance} cannot be used ({refused})")
    return "; ".join(missing) or None


def same_interpreter(one, other):
    """True when two paths start the same Python in the same environment.

    The same file is not enough: the `python` of every environment built on one
    Python is a link to that Python, and each finds its own packages from the
    folder it is started in.
    """
    if os.path.normpath(one) == os.path.normpath(other):
        return True
    try:
        return os.path.samefile(os.path.dirname(one), os.path.dirname(other)) and os.path.samefile(one, other)
    except OSError:
        return False


# --- starting one of Sill's own scripts ------------------------------------------------------
#
# Where the ten hooks write. Every file is under SILL_LOG_DIR, which is /tmp when it is not set:
#   attribution-check.log, state-language-check.log, spontaneous-recall.log, reuse-tracking.log,
#   response-patterns.log, response-patterns-data.jsonl, auto-stored-insights.jsonl      their logs
#   response-patterns-last-<session>.json       left by response-patterns for the next prompt,
#                                               read and removed by spontaneous-recall
#   recall-state-<session>.json and .lock, recall-sidecar-<session>.jsonl
#                                               what write-recall and spontaneous-recall have shown
#   cc-session-by-pid/<window>.json             clear-handoff: which session a terminal window
#                                               holds, which the next /clear restores from
# Python writes __pycache__ beside what it imports. And the store: spontaneous-recall moves the
# project's clock there and records what it showed, track-reuse records reuse, write-recall and
# stored-slot-guard read it, and response-patterns can mint a memory through the `sill` command.

def _dotenv(value):
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def scratch_environment(scratch):
    """Make the folders a started script may use, and return the environment it is given.

    The environment is built here, name by name. It is not the caller's with
    some names removed: a person's shell may hold a log folder, a database
    address or a terminal's session name, and a hook that read any of them
    would write to her files or reach her store.
    """
    scratch = Path(scratch)
    for name in ("work", "logs", "tmp", "home", "no-store", "state"):
        (scratch / name).mkdir()
    # A hook that did go looking for the store would be sent to a socket in this folder.
    (scratch / "instance.env").write_text(
        "# Written by Sill's hook check. Nothing listens in the folder named here.\n"
        f"POSTGRES_HOST={_dotenv(scratch / 'no-store')}\nPOSTGRES_PORT=1\n")
    env = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ") if name in os.environ}
    env.setdefault("PATH", os.defpath)
    env.update(
        HOME=str(scratch / "home"), TMPDIR=str(scratch / "tmp"),
        SILL_LOG_DIR=str(scratch / "logs"),                         # every file in the list above
        SILL_INSTANCE_ENV_FILE=str(scratch / "instance.env"),       # so that no hook falls back to `docker exec`
        SILL_HEADLESS_TOOL="1",         # the hooks' own switch for a caller that is a tool: no clock, no recall
        SILL_WRITE_RECALL="0", SILL_INSIGHT_DETECT="0",
        # Whatever the hooks come to do on such an event, a check can neither search a person's
        # earlier conversations nor read a person's identity card. The scratch home holds no
        # plugin and no card already; these two say so by the hooks' own settings as well.
        SILL_EPISODIC_MEMORY_PATH="off",
        SILL_STATE_DIR=str(scratch / "state"),
        PYTHONDONTWRITEBYTECODE="1")
    return env


def canned_event(name, template, workdir):
    """A made-up event of the kind the script is wired for, small enough that no hook has anything to do."""
    event, matcher, _ = template[name]
    payload = {"session_id": str(uuid.uuid4()), "cwd": str(workdir), "hook_event_name": event,
               "permission_mode": "default", "transcript_path": str(Path(workdir) / "no-transcript.jsonl")}
    tools = {"Bash": {"command": "ls"},
             "Write": {"file_path": str(Path(workdir) / "note.txt"), "content": "A short note."}}
    if event == "UserPromptSubmit":
        payload["prompt"] = CANNED_PROMPT       # it opens with "System:", which the prompt hook takes as nobody typing
    elif event in ("PreToolUse", "PostToolUse"):
        tool = next((tool for tool in tools if not matcher or re.search(matcher, tool)), "Bash")
        payload.update(tool_name=tool, tool_use_id="sill-hook-check", tool_input=tools[tool])
        if event == "PostToolUse":
            payload["tool_response"] = {"success": True}
    elif event == "Stop":
        payload.update(stop_hook_active=False, last_assistant_message="Done.")
    elif event == "SessionStart":
        payload["source"] = "startup"
    return payload


def python_error(err):
    """The kind of error a traceback ends with. Its words are left out, except for a missing module's name."""
    said = [line.strip() for line in err.splitlines() if line.strip()]
    kind = re.match(r"([A-Za-z_][\w.]*)(?::\s*(.*))?$", said[-1]) if said else None
    if not kind or not re.search(r"(Error|Exception|Exit|Interrupt|Warning)$", kind.group(1)):
        return ""
    if kind.group(1) in ("ModuleNotFoundError", "ImportError") and re.fullmatch(r"No module named '[\w.]+'", kind.group(2) or ""):
        return f"{kind.group(1)}: {kind.group(2)}"
    return kind.group(1)


def start_script(interpreter, script, payload, env, workdir, limit):
    """Start one of Sill's own scripts: two words, no shell. What went wrong, or None."""
    try:
        # Its own process group, so that a script that hangs is stopped together with anything it started.
        proc = subprocess.Popen([str(interpreter), str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, errors="replace", cwd=str(workdir),
                                env=env, start_new_session=True)
    except OSError as exc:
        return f"could not be started under {interpreter} ({exc.strerror or type(exc).__name__})"
    try:
        out, err = proc.communicate(json.dumps(payload), timeout=limit)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.communicate()
        return f"did not finish within {limit:g} second{'' if limit == 1 else 's'}"
    if "Traceback (most recent call last)" in err or "Traceback (most recent call last)" in out:
        kind = python_error(err)
        return "stopped on a Python error" + (f" ({kind})" if kind else "")
    if proc.returncode != 0:
        return f"ended with status {proc.returncode}"
    if out.strip():
        try:
            json.loads(out)
        except ValueError:
            return "printed something that is not JSON"
    return None


def examine(files, template, plugin, interpreter):
    """Fill in each file's failures: what its commands name that is missing, then one start of each script.

    A script is started once however many files register it, and only under
    `interpreter`, the one this install writes into hook commands.
    """
    results = {}
    with tempfile.TemporaryDirectory(prefix="sill-hook-check-") as scratch:
        env = scratch_environment(scratch)
        workdir = Path(scratch) / "work"
        for found in files:
            for entry in found.placed:
                name, reading = entry.name, entry.reading
                if name in found.started or name in found.unstarted or any(name == failed for failed, _ in found.failures):
                    continue
                problem = static_problem(entry, plugin)
                if problem:
                    found.failures.append((name, problem))
                elif "interpreter" in reading.unknown:
                    found.unstarted[name] = "their commands name an interpreter in a way only a shell can work out"
                elif not same_interpreter(interpreter_path(reading.interpreter), interpreter):
                    found.unstarted[name] = (f"their commands name the interpreter {reading.interpreter}, "
                                             f"and this Sill runs under {interpreter}")
                else:
                    if name not in results:
                        limit = template[name][2]
                        limit = limit if isinstance(limit, (int, float)) and not isinstance(limit, bool) and limit > 0 else 60
                        results[name] = start_script(interpreter, Path(plugin) / "hooks" / name,
                                                     canned_event(name, template, workdir), env, workdir, limit)
                    if results[name]:
                        found.failures.append((name, results[name]))
                    else:
                        found.started.add(name)
    return any(result is None for result in results.values())


# --- saying it -------------------------------------------------------------------

def install_command(clients, scope=None, project=None, no_seed=False):
    """An install command: for these clients, with hooks in every project, in the one named, or nowhere."""
    command = "./install.sh" + "".join(f" --client {client}" for client in clients)
    if scope == "home":
        command += " --scope home"
    elif project:
        command += f" --hooks-for {project}"
    return command + (" --no-seed" if no_seed else "")


def stems(names):
    return ", ".join(sorted({name[:-3] for name in names}))


def how_many(names, template):
    """How many of Sill's hooks are registered, and which are not: ("all 10", "") or ("9 of the 10", "write-recall")."""
    if len(names) == len(template):
        return f"all {len(template)}", ""
    return f"{len(names)} of the {len(template)}", stems(set(template) - set(names))


def registered_sentence(found, template):
    """"all 10 Sill hooks are registered", or "9 of the 10 Sill hooks are registered (not there: ...)"."""
    count, absent = how_many(found.names, template)
    return (f"{count} Sill hooks {'is' if len(found.names) == 1 else 'are'} registered"
            + (f" (not there: {absent})" if absent else ""))


def failure_lines(found, indent):
    """One line for each thing that is wrong, with the hooks it is wrong for."""
    by_problem = {}
    for name, problem in found.failures:
        by_problem.setdefault(problem, []).append(name)
    lines = []
    for problem, names in by_problem.items():
        who = "all of them" if len(names) == len(found.names) > 1 else stems(names)
        lines.append(f"{indent}{who}: {problem}")
    return lines


def names_something_missing(found):
    """True when a command in this file names an interpreter or a settings file that is not there.

    Writing the file afresh mends that, and mends nothing else: a script that
    stops, or a settings file that is there and cannot be used, is as it was.
    """
    return any("does not exist" in problem or "by its full path" in problem for _, problem in found.failures)


def unstarted_reason(unstarted, interpreter):
    reasons = sorted(set(unstarted.values()))
    if len(reasons) == 1:
        return reasons[0]
    return f"their commands name interpreters other than the one this Sill runs under ({interpreter})"


def started_sentence(started, unstarted, interpreter):
    """What Sill did with the scripts of registered hooks none of which failed: a sentence, without its full stop."""
    if not unstarted:
        return "Each script started and ended cleanly under its interpreter"
    reason = unstarted_reason(unstarted, interpreter)
    if not started:
        return f"Sill did not start their scripts: {reason}"
    return (f"Sill started {len(started)} of their scripts, and each ended cleanly. It did not start "
            f"{stems(unstarted)}: {reason}")


def side_notes(found, title, template, plugin):
    """Lines about commands in a file that name Sill's hook scripts and are not its registered hooks."""
    notes = []
    for entry in found.misplaced:
        wired = template[entry.name][0]
        known = entry.event in EVENTS[found.client]
        notes.append(f"{entry.name[:-3]} is in {found.path} under {entry.event}"
                     + ("" if known else f", which is not an event {title} has, so {title} never runs it there")
                     + f". Sill wires it under {wired}, and it is not counted above.")
    if found.elsewhere:
        folders = sorted({str(Path(entry.reading.script).parent) for entry in found.elsewhere})
        notes.append(f"{found.path} holds {plural(len(found.elsewhere), 'command')} that "
                     f"{'names a Sill hook script' if len(found.elsewhere) == 1 else 'name Sill hook scripts'} in "
                     f"{folders[0]}{' and elsewhere' if len(folders) > 1 else ''}, not in this checkout "
                     f"({Path(plugin) / 'hooks'}). Sill neither counts nor starts them. If that copy of Sill is no "
                     f"longer in use, remove them from {found.path} by hand."
                     + (" The installer adds nothing to a Codex file while they are in it." if found.client == "codex" else ""))
    if found.reshaped:
        notes.append(f"{found.path} holds {plural(len(found.reshaped), 'command')} that "
                     f"{'names' if len(found.reshaped) == 1 else 'name'} a Sill hook script in a form Sill does not "
                     f"write ({stems(entry.name for entry in found.reshaped)}). Sill cannot tell what "
                     f"{'it does' if len(found.reshaped) == 1 else 'they do'}, so it neither counts nor starts "
                     f"{'it' if len(found.reshaped) == 1 else 'them'}.")
    if found.unreadable:
        why = sorted({entry.reading.problem for entry in found.unreadable})[0]
        notes.append(f"{found.path} holds {plural(len(found.unreadable), 'command')} that "
                     f"{'names' if len(found.unreadable) == 1 else 'name'} a Sill hook script "
                     f"({stems(entry.name for entry in found.unreadable)}) and cannot be read as a shell command: "
                     f"{why}. {title} cannot run such a command either. Correct or remove it.")
    twice = sorted({entry.name for entry in found.placed
                    if sum(other.name == entry.name for other in found.placed) > 1})
    if twice:
        notes.append(f"{found.path} holds {stems(twice)} more than once, so {title} runs "
                     f"{'it' if len(twice) == 1 else 'each of them'} more than once. Remove the extra entries.")
    return notes


def plural(count, word):
    return f"{count} {word}" + ("" if count == 1 else "s")


def trust_notes(found, config, written=False):
    """Lines about what Codex still needs before it runs the hooks in this file.

    written says that this run wrote the file. Codex then asks for the hooks
    again whatever it has on record: its record holds a hash of the command it
    approved, and only Codex can tell whether a command still matches.
    """
    notes = []
    untrusted = codex_untrusted(found, config)
    if untrusted is None:
        notes.append(f"Could not read {codex_config()}, so Sill cannot tell whether Codex has approved these hooks. "
                     + wiring.CODEX_TRUST)
    elif untrusted:
        notes.append(f"Codex has no approval on record for {len(untrusted)} of the {len(found.placed)} Sill hooks in "
                     f"{found.path}, and skips them until it has. " + wiring.CODEX_TRUST_STEP)
    elif written and found.placed:
        notes.append(f"This run wrote {found.path}. Codex holds approvals from before under the same places, and asks "
                     "again for any hook whose command is new or has changed. " + wiring.CODEX_TRUST_STEP)
    if found.scope == "project" and codex_project_trusted(found.project, config) is False:
        notes.append(f"Codex has {found.project} down as a project it does not trust yet. "
                     + wiring.CODEX_PROJECT_TRUST)
    return notes


def overlap_note(home, found, config):
    """For Codex, which loads its home file in every project: the Sill hooks a project's file holds as well.

    Codex loads a project's own file only once the project is trusted, so what
    is said of the two files together is said as of then.
    """
    both = sorted(set(home.names) & set(found.names))
    if not both or home.unloadable or found.unloadable:
        return None
    one = len(both) == 1
    which = "every one of them" if both == home.names == found.names else stems(both)
    if codex_project_trusted(found.project, config):
        loads, lists = f"In {found.project}, Codex loads {home.path} and {found.path}.", "lists"
    else:
        loads, lists = f"Once Codex trusts {found.project}, it loads {home.path} and {found.path} there.", "will list"
    return (f"{loads} {plural(len(both), 'Sill hook')} {'is' if one else 'are'} in both ({which}), so Codex {lists} "
            f"{'it' if one else 'each of those'} twice and can run {'it' if one else 'each'} twice. "
            f"Remove {'it' if one else 'them'} from one of the two files.")


def unique_projects(paths):
    projects = []
    for path in paths:
        project = Path(path).resolve()
        if project not in projects:
            projects.append(project)
    return projects


def check(args):
    template = template_hooks(args.template)
    plugin = Path(args.checkout) / "plugin"
    projects = unique_projects(args.hooks_for)
    for project in projects:
        if not project.is_dir():
            print(f"  FAIL: --hooks-for {project}: no such folder")
            return BROKEN
    files = hook_files(template, projects, plugin)
    started = examine(files, template, plugin, args.interpreter)
    config = read_toml(codex_config())
    own_env = (Path(args.checkout) / "backend" / ".env").resolve()
    to_do, broken, unwired, lacking, in_play = [], False, [], {}, 0
    for client in CLI_CLIENTS:
        title, mine = TITLES[client], [found for found in files if found.client == client]
        home = mine[0]
        seen = [found for found in mine if found.any]
        registered = server_registered(client)
        if not seen and not registered:
            continue        # a client this Sill is not connected to: its files are none of our business
        in_play += 1
        if registered is None:
            to_do.append(f"Sill could not read {registry(client)[0]}, so it cannot tell whether {title} has the "
                         "Sill memory server registered.")
        elif registered is False:
            where = " and ".join(str(found.path) for found in seen)
            to_do.append(f"{title} has commands for Sill's hooks in {where} and no Sill memory server, so its "
                         f"sessions have no Sill tools. To register it: {install_command([client], no_seed=args.no_seed)}")
        for found in mine:
            if found.state in ("unreadable", "outside"):
                to_do.append(f"{title}: {found.problem} Sill did not read it, and cannot tell whether its hooks are in it.")
            elif found.state == "shared":
                to_do.append(f"{title}: {found.problem}")
            elif found.refuses:
                to_do.append(f"{title}: {found.off}, so the installer adds no hooks to that file. "
                             "Remove that entry to let it.")
            elif found.off and not found.placed and found.scope == "home":
                to_do.append(f"{title}: {found.off}. Hooks added to {found.path} will not run until that is changed.")
            if found.scope == "project" and found.off and not found.refuses and home.placed and not home.off:
                to_do.append(f"{found.off}, so in {found.project} {title} runs none of the hooks in {home.path}.")
        for found in mine:
            if not found.placed:
                to_do.extend(side_notes(found, title, template, plugin))
                continue
            where = f"{title}, {found.path}: {registered_sentence(found, template)}"
            rewrite = install_command([client], found.scope, shlex.quote(str(found.project)) if found.project else None,
                                      args.no_seed)
            if found.failures:
                broken = True
                failed = len({name for name, _ in found.failures})
                print(f"  FAIL: {where}, and {failed} of them cannot run:")
                for line in failure_lines(found, "      "):
                    print(line)
                if names_something_missing(found):
                    print(f"    To write them afresh: remove the Sill entries from {found.path}, then run: {rewrite}")
            elif found.unstarted:
                print(f"  note: {where}. {started_sentence(found.started, found.unstarted, args.interpreter)}.")
                # It could be the environment of an earlier install. Started or not, that is not this check's to pass.
                to_do.append(f"The hooks in {found.path} were not all started, so this check does not vouch for them. "
                             f"To have them name this Sill's interpreter, write them afresh: remove the Sill entries "
                             f"from {found.path}, then run: {rewrite}")
            elif len(found.names) == len(template) and not found.unloadable:
                print(f"  pass: {where}, and each script started and ended cleanly under its interpreter.")
            else:
                print(f"  note: {where}, and each of those scripts started and ended cleanly under its interpreter.")
            to_do.extend(side_notes(found, title, template, plugin))
            if found.unloadable:
                to_do.append(f"{found.unloadable}. Remove what is not Codex's from that file.")
            if found.off:
                to_do.append(f"{found.off}, so {title} runs none of the hooks in {found.path}.")
            if client == "codex":
                to_do.extend(trust_notes(found, config))
                if not found.failures and codex_untrusted(found, config) == []:
                    # A record is all this can see. Codex holds a hash of each command beside it,
                    # and only Codex can say whether the command still matches.
                    print("    Codex has an approval on record for each of them. This check cannot see whether one "
                          "has changed since: Codex asks for a hook again after its command changes, and /hooks shows it.")
                if found.scope == "project":
                    note = overlap_note(home, found, config)
                    if note:
                        to_do.append(note)
            elsewhere = sorted({entry.reading.instance for entry in found.placed
                                if entry.reading.instance and "instance" not in entry.reading.unknown
                                and Path(entry.reading.instance).resolve() != own_env})
            if elsewhere:
                print(f"    Note: these hooks use the settings file {elsewhere[0]}, not this checkout's backend/.env.")
        # Where this client has none of this checkout's hooks: the home file covers every project.
        others = any(found.elsewhere or found.reshaped or found.unreadable or found.misplaced for found in mine)
        none = "none of this checkout's Sill hooks" if others else "no Sill hooks"
        connected = f"{title} is connected to Sill and has" if registered else f"{title} has"
        # A file Sill could not read may hold them: nothing is said of what is not in it.
        if not home.placed and home.state in ("absent", "read"):
            bare = [found for found in mine[1:] if not found.placed and found.state in ("absent", "read")]
            if not projects:
                to_do.append(f"{connected} {none} in {home.path}.")
                unwired.append(client)
            elif bare:
                for found in bare:
                    to_do.append(f"{connected} {none} for {found.project}: there are none in {home.path} or {found.path}.")
                    lacking.setdefault(found.project, []).append(client)
                unwired.append(client)
    if unwired and any(found.scope == "home" and found.placed for found in files):
        # Another client has its hooks in its home file. The command for the one without makes the same choice.
        to_do.append(f"To wire hooks in every project: {install_command(unwired, 'home', no_seed=args.no_seed)}")
    elif unwired and projects:
        # A project was named to this check, so one project is what was chosen: nothing here offers every project.
        for project, clients in lacking.items():
            to_do.append(f"To wire hooks for {project}: "
                         + install_command(clients, project=shlex.quote(str(project)), no_seed=args.no_seed))
    elif unwired:
        # Nothing shows which way was chosen. Both ways, and why not both: someone who wired one project and
        # then ran this check without naming it must not be sent to --scope home as if nothing were wired.
        to_do.append(f"To wire hooks in every project: {install_command(unwired, 'home', no_seed=args.no_seed)}")
        to_do.append("To wire one project instead: "
                     + install_command(unwired, project="/path/to/project", no_seed=args.no_seed))
        caution = ["Use one way or the other: with both, Codex lists each Sill hook twice."] if "codex" in unwired else []
        caution.append("A project that is wired already is checked with: ./verify.sh --hooks-for /path/to/project")
        to_do.append(" ".join(caution))
    if started:
        print(f"    {STARTED} That is not proof that a client runs them.")
    for line in to_do:
        print(f"  TO DO: {line}")
    if broken:
        return BROKEN
    if to_do:
        return TO_DO
    if not in_play:
        print("  no hooks: neither Claude Code nor Codex is connected to this Sill, so there are none to check. "
              "To connect them with hooks in every project: "
              + install_command(CLI_CLIENTS, "home", no_seed=args.no_seed))
    return SOUND


def read_report(path):
    """What install_hooks.py and install.sh recorded: (outcome, detail) by client and scope.

    One run writes at most one file of each scope for a client. Keyed that
    way, a project's file that is a link to the home file is still its own
    line, where two paths would have come to one.
    """
    outcomes = {}
    if not path:
        return outcomes
    try:
        text = wiring.read_file(path)
    except wiring.Unreadable:
        return outcomes
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 4:             # outcome, client, home or project, file, and what was said of it
            outcomes[(parts[1], parts[2])] = (parts[0], parts[4] if len(parts) > 4 else "")
    return outcomes


def banner(args):
    """One line for each client: its memory server, its hooks and where, and what is left to do.

    Every command it gives repeats what this install chose: the same clients,
    the same scope or project, --no-seed when that was given. For a file of
    another scope, which an earlier install wired, the command is the one for
    that file's own scope and names that one client.
    """
    template = template_hooks(args.template)
    plugin = Path(args.checkout) / "plugin"
    project = Path(args.hooks_for).resolve() if args.hooks_for else None
    asked = "home" if args.scope == "home" else "project" if project else None
    files = hook_files(template, [project] if project else [], plugin)
    started = examine(files, template, plugin, args.interpreter)
    outcomes = read_report(args.report)
    config = read_toml(codex_config())
    selected = list(dict.fromkeys(args.client))
    quoted = shlex.quote(str(project)) if project else None

    def command(client, scope):
        """The install command that writes this client's file of that scope."""
        if client in selected and scope == (asked or "home"):
            # This install again. Where it asked for no hooks, with hooks in every project.
            return install_command(selected, scope, quoted, args.no_seed)
        return install_command([client], scope, quoted if scope == "project" else None, args.no_seed)

    def rewrite(client, scope):
        """The same, to write one file afresh: never a command that would wire a client it is not about."""
        if client in selected and scope == asked:
            return install_command(selected, scope, quoted, args.no_seed)
        return install_command([client], scope, quoted if scope == "project" else None, args.no_seed)

    seen_by = []
    for client in (*CLI_CLIENTS, "claude-desktop"):
        title, registered = TITLES[client], server_registered(client)
        mine = [found for found in files if found.client == client]
        wired = [found for found in mine if found.placed]
        if client not in selected and not registered and not any(found.any for found in mine):
            continue
        server = {True: "memory server registered.", False: "memory server NOT registered.",
                  None: "could not read its settings to see whether the memory server is registered."}[registered]
        if client == "claude-desktop":
            print(f"    {title}: {server} It has no hooks: it uses memory when you ask it to.")
            continue
        if client not in selected and registered is False:
            server = ("memory server NOT registered (to register it: "
                      f"{install_command([client], no_seed=args.no_seed)}).")
        extra, refused = [], []
        for found in mine:
            outcome, detail = outcomes.get((client, found.scope), ("", ""))
            again = rewrite(client, found.scope)
            if not outcome and found.scope != asked:
                # A file this install was not asked to write. Say what is so, and give no command.
                if found.state in ("unreadable", "outside"):
                    extra.append(f"{found.problem} This install left that file alone.")
                continue
            if found.state == "shared":
                refused.append(found.problem)
            elif found.state == "outside" or outcome == "outside":
                refused.append(f"{detail or found.problem} Replace that link with a file of the project's own, "
                               f"or remove it, then run: {again}")
            elif found.state == "unreadable":
                said = detail or found.problem
                then = "Once it can be read, run" if "could not be read" in said else "Correct that file, then run"
                refused.append(f"{said} Nothing in it was changed. {then}: {again}")
            elif found.refuses:
                refused.append(f"{found.off}. Remove that entry, then run: {again}")
            elif outcome == "changed":
                refused.append(f"{detail} Nothing was changed. Run the install again: {again}")
            elif outcome == "unwritable":
                refused.append(f"{detail} Nothing was changed. Once that file can be written, run: {again}")
            elif outcome == "skipped":
                extra.append(f"{found.path} was NOT written: {detail}")
            elif outcome == "held":
                extra.append(f"The Sill hooks in {found.path} are from an earlier install and were NOT updated. "
                             f"To replace them: remove the Sill entries from {found.path}, then run: {again}")
            elif outcome == "foreign":
                (extra if found.placed else refused).append(
                    f"{found.path} holds commands that name Sill's hook scripts and are not the ones this version "
                    "writes, so Sill added nothing to it. To have this version's hooks there, remove those commands "
                    f"by hand, then run: {again}")
        if wired:
            where = " and ".join(str(found.path) for found in wired)
            names = sorted({name for found in wired for name in found.names})
            counted, absent = how_many(names, template)
            counted += f" (not there: {absent})" if absent else ""
            failed = sorted({name for found in wired for name, _ in found.failures})
            unstarted = {name: why for found in wired for name, why in found.unstarted.items()}
            begun = {name for found in wired for name in found.started}
            if failed:
                hooks = f"Hooks wired in {where}: {counted}, but {len(failed)} of them CANNOT RUN:"
            else:
                hooks = f"Hooks wired in {where}: {counted}. {started_sentence(begun, unstarted, args.interpreter)}."
                # Where to look for them running, unless a line below says the client runs none of them.
                if not unstarted and not any(found.off or found.unloadable for found in wired):
                    seen_by.append(client)
            extra[:0] = refused         # about a second file; this client has its hooks
        elif refused:
            hooks = "Hooks NOT wired: " + " ".join(refused)
        elif client in selected and asked:
            hooks = f"Hooks NOT wired. To wire them: {command(client, asked)}"
        elif client in selected or not asked:
            hooks = f"Hooks NOT wired. To wire them in every project: {command(client, 'home')}"
        else:
            hooks = (f"Hooks NOT wired: this install was not asked to wire {title}. To give it the same hooks: "
                     f"{command(client, asked)}")
        print(f"    {title}: {server} {hooks}")
        for found in mine:
            outcome = outcomes.get((client, found.scope), ("", ""))[0]
            if found.placed:
                for line in failure_lines(found, "      "):
                    print(line)
                if (names_something_missing(found) or found.unstarted) and outcome not in ("held", "foreign"):
                    # Those two outcomes have given this instruction once already.
                    extra.append(f"To write the hooks in {found.path} afresh: remove the Sill entries from "
                                 f"{found.path}, then run: {rewrite(client, found.scope)}")
                if found.unloadable:
                    extra.append(f"{found.unloadable}. Remove what is not Codex's from that file.")
                if found.off:
                    extra.append(f"{found.off}, so {title} runs none of these hooks until that is changed.")
                if client == "codex":
                    extra.extend(trust_notes(found, config, written=outcome.startswith("written")))
                    if found.scope == "project":
                        note = overlap_note(mine[0], found, config)
                        if note:
                            extra.append(note)
            if outcome != "foreign":
                extra.extend(side_notes(found, title, template, plugin))
        for line in extra:
            print(f"      {line}")
    if asked and not any(client in selected for client in CLI_CLIENTS):
        print("    Hooks NOT wired: hooks are for Claude Code and Codex, and neither was selected or found on PATH. "
              "Run this again with --client claude-code or --client codex (or both).")
    if started:
        see = {"claude-code": "In Claude Code, send any prompt and look for a line that begins [TIME].",
               "codex": "In Codex, /hooks lists the hooks it has loaded and says whether each is trusted."}
        print(" ".join([f"    {STARTED} That is not proof that a client runs them.", *(see[client] for client in seen_by)]))
    return SOUND


def covers(args):
    """For install.sh: how many of Sill's hooks a client's hook file registers, and how many there are.

    None, for a Codex file that Codex refuses whole: what is in it covers nothing.
    """
    template = template_hooks(args.template)
    found = read_hook_file(args.client, Path(args.file), "home", template, Path(args.checkout) / "plugin")
    names = [] if found.unloadable else found.names
    print(len(names), len(template), stems(names) or "-")
    return SOUND


def main():
    checkout = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--checkout", default=str(checkout), help="the Sill checkout whose hook scripts are meant")
    parser.add_argument("--template", default="")
    parser.add_argument("--interpreter", default=sys.executable,
                        help="the interpreter this install writes into hook commands, and the only program started")
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("check", help="verify.sh's hook check")
    one.add_argument("--hooks-for", action="append", default=[], help="a project whose hook files to check as well")
    one.add_argument("--no-seed", action="store_true", help="the store has no seed: say so in any install command given")
    one.set_defaults(run=check)
    two = commands.add_parser("banner", help="install.sh's closing lines")
    two.add_argument("--client", action="append", default=[], help="a client this install selected")
    two.add_argument("--scope", default="", help="home when this install was asked for hooks in every project")
    two.add_argument("--hooks-for", default="", help="the project this install was asked to wire")
    two.add_argument("--no-seed", action="store_true")
    two.add_argument("--report", default="")
    two.set_defaults(run=banner)
    three = commands.add_parser("covers", help="how many of Sill's hooks a client's hook file registers")
    three.add_argument("--client", default="codex", choices=CLI_CLIENTS)
    three.add_argument("file")
    three.set_defaults(run=covers)
    args = parser.parse_args()
    args.template = args.template or str(Path(args.checkout) / "plugin" / "codex.hooks.json.template")
    sys.stdout.reconfigure(line_buffering=True)
    try:
        status = args.run(args)
    except Exception as exc:                    # never a traceback in front of the person this is for
        if os.environ.get("SILL_HOOK_CHECK_DEBUG"):
            raise
        print(f"  Sill's hook check stopped on an error of its own ({type(exc).__name__}), so it says nothing "
              "about the hooks. Set SILL_HOOK_CHECK_DEBUG=1 and run it again to see where.")
        status = OWN_ERROR
    raise SystemExit(status)


if __name__ == "__main__":
    main()
