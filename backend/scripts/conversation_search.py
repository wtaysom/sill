"""conversation_search — the episodic-memory plugin as Sill uses it.

Sill keeps distilled memories. Whole past conversations are kept and searched by
a separate plugin, episodic-memory, which Sill does not ship. The prompt hook
(plugin/hooks/spontaneous-recall.py) asks that plugin for a few lines of earlier
conversations, and `sill conversations check` (scripts/conversation_check.py)
tells a person whether that can work. Both go through this module, so that they
agree on where the plugin is, where its index is, and how its answer is read.

What is decided here:

* Where the plugin's command is (`find_plugin`). `SILL_EPISODIC_MEMORY_PATH`
  wins when set (a file, the plugin's folder, or "off"). Otherwise Claude
  Code's own record of installed plugins is read at every call, so a plugin
  update needs no change on Sill's side and nothing is tied to a version
  number. That record is kept to: an install recorded for one project is used
  only from that project's folder, and a plugin that the settings which apply
  there have switched off is not used. A record or a settings file that is
  there and cannot be read for certain leaves the search off.
* Whether a search is made at all. Not when the plugin is absent, switched off,
  or has no index yet: the plugin's search creates an index where it finds
  none, and that file is the person's, not Sill's to create.
* How the plugin's command is run (`run_stopping_all`): for a set time, after
  which it is stopped together with everything it started.
* What counts as a search that could not run (`Outcome.fault`), as opposed to
  one that ran and found nothing. The caller shows the first and stays quiet
  about the second. An answer that is not a list of results and not the
  plugin's own "nothing found" is a search that could not run, whatever status
  the command ended with.
* How the plugin's printed answer is read (`read_answer`: one shape, and
  anything else is left out, never read another way) and which results are
  worth showing (`select`).
* The small files the hook keeps beside its log: what a session has been told
  and whether it is paused (`begin_search`, `end_search`, `say_once`), and what
  the hook's search last met, for the check, which runs in a terminal and not
  in the hook's environment (`record_hook_fault`, `record_hook_ran`).

Nothing here raises for a missing file, a bad setting or a plugin that
misbehaves. Nothing here prints, logs or records a query, a snippet or the
plugin's error text: a query is the person's message. Every file this module
reads is opened without waiting and looked at before it is read, so a pipe or a
device put where a file should be cannot hold a prompt up.
"""
from __future__ import annotations

import errno
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

PLUGIN_NAME = "episodic-memory"
MARKETPLACE_KEY = "episodic-memory@superpowers-marketplace"
SETTING = "SILL_EPISODIC_MEMORY_PATH"
OFF_VALUES = frozenset({"off", "0", "no", "none", "false", "disabled"})

# The lowest match, in the plugin's own per cent, that is shown. Under it the
# nearest conversation is simply the nearest one there is, whatever it is about.
DEFAULT_FLOOR = 70
# Asked for beyond what will be shown, because some results are left out after
# the search: the conversation in progress, repeats, and matches under the floor.
SPARE_RESULTS = 3
SNIPPET_CHARS = 300
MIN_SNIPPET_CHARS = 30
# How many seconds the prompt hook waits for one search. Measured with version
# 1.6.0 of the plugin on one Mac: 0.3 to 0.6 seconds for a search, a cold one
# included, and 1.1 seconds with two 150 MB conversations behind the results.
# Ten is about ten times the slowest of those. That leaves room for a cold disk
# or a busy machine. A search that uses the whole allowance is the last one its
# session makes, so a session loses that long to a search that does not finish
# once at most; a search that finishes just inside the allowance can recur.
# The hook's setting SILL_RECALL_CONVERSATION_SECONDS changes it.
DEFAULT_SEARCH_SECONDS = 10
# Where `node` usually is when a client started from the Dock gives hooks a
# short PATH. Looked at only after the PATH itself.
NODE_FALLBACK_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")
CHECK_COMMAND = "sill conversations check"
DOC = "docs/conversation-search.md"
CLIENTS = {"claude-code": "Claude Code", "codex": "Codex"}
# What the prompt hook leaves beside its log, one of each for a client: what its
# search last met when it failed, and when its search last ran after a failure.
HOOK_RECORD_PREFIX = "conversation-search-hook-"
HOOK_RAN_PREFIX = "conversation-search-ran-"
# The most that is read of a file: Claude Code's record and settings, one of
# Sill's own small records, and what the plugin's command printed.
MAX_SETTINGS_BYTES = 4 * 1024 * 1024
MAX_RECORD_BYTES = 64 * 1024
MAX_OUTPUT_CHARS = 1024 * 1024
MAX_SUMMARY_BYTES = 4 * 1024        # the plugin prints a summary only when it is under 300 characters
# Claude Code records an install for everywhere, or for one project's folder.
SCOPES_EVERYWHERE = frozenset({"user", "managed"})
SCOPES_ONE_PROJECT = frozenset({"project", "local"})
# No search is made for these, and it is no fault: see Plugin.state.
QUIET_STATES = frozenset({"off", "absent", "disabled", "elsewhere", "unreadable"})


@dataclass(frozen=True)
class Plugin:
    """Where the plugin's command is, or why there is none.

    state: "found"; "absent" (not installed, which is not a fault); "off" (the
    setting says so); "disabled" (installed, and switched off in the Claude Code
    settings that apply, which is not a fault either); "elsewhere" (installed
    for another project only); "unreadable" (Claude Code's record, or a settings
    file that applies, is there and cannot be read for certain: no search, and
    the check says why); "gone" (a setting or an install record names a command
    that is not there).
    source: "setting" or "claude-code".
    key: the name Claude Code records it under, when that is where it was found.
    enabled: what the settings that apply say of that name: True, False, or None
    when none lists it, which counts as switched on.
    scope, project: as Claude Code recorded the install ("user", "project", ...;
    and the folder of the project a project install is for).
    where: the file that decided it: the settings file that switches the plugin
    off, or the file that could not be read.
    why: one word for what was wrong with that file or path (see why_words).
    """
    state: str
    cli: Path | None = None
    source: str = ""
    version: str = ""
    root: Path | None = None
    key: str = ""
    enabled: bool | None = None
    scope: str = ""
    project: str = ""
    where: str = ""
    why: str = ""


@dataclass(frozen=True)
class Result:
    """One result as the plugin printed it."""
    project: str
    date: str
    match: int | None       # per cent; None when the plugin printed none (a text-only search)
    snippet: str            # the quoted text: what the person typed, never a summary
    start: int = 0          # where the whole exchange is: these lines of `path`
    end: int = 0
    path: str = ""


@dataclass(frozen=True)
class Answer:
    """What the plugin printed, as far as it had the shape read_answer() knows."""
    results: list
    unread: int = 0         # results that were there and did not have that shape


@dataclass
class Outcome:
    results: list[Result] = field(default_factory=list)
    # "" when the search ran. Otherwise one of FAULTS: see fault_reason().
    fault: str = ""
    # An exit status, a path, a number of seconds, "N of M", or an exception's class name; never its text.
    detail: str = ""
    # One word for why the plugin's own command failed, from the short list in
    # failure_cause(), or "" when Sill cannot tell.
    cause: str = ""
    # One word for what was wrong with a file or a folder (see why_words), where the fault is about one.
    why: str = ""
    # No search and no fault: one of QUIET_STATES, or "no-index", "paused", "busy", "no-session".
    skipped: str = ""
    plugin: Plugin | None = None
    node: str = ""                      # the `node` found for the command, when it needs one
    node_on_path: bool | None = None    # whether that was on the PATH; None when `node` was not looked for
    unread: int = 0                     # results the plugin printed that could not be read, and were left out
    # What the plugin wrote to its error stream when it failed. It can repeat the
    # query, so the hook never shows, logs or records it; `sill conversations
    # check` shows the error messages in it, for a query that is a nonsense
    # phrase of Sill's own.
    stderr: str = ""


FAULTS = frozenset({"gone", "node", "index", "notes", "timeout", "no-time", "lost", "exit", "complaint",
                    "unparsable", "no-room", "error"})
CAUSES = frozenset({"", "node-version", "missing-part", "busy", "no-node", "not-runnable"})


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def home_dir(env: Mapping[str, str] | None = None) -> Path:
    home = _env(env).get("HOME")
    return Path(home) if home else Path.home()


def claude_dir(env: Mapping[str, str] | None = None) -> Path:
    """Claude Code's own folder, as the plugin finds it."""
    return Path(_env(env).get("CLAUDE_CONFIG_DIR") or home_dir(env) / ".claude")


def codex_dir(env: Mapping[str, str] | None = None) -> Path:
    return Path(_env(env).get("CODEX_HOME") or home_dir(env) / ".codex")


def installed_plugins_file(env: Mapping[str, str] | None = None) -> Path:
    return claude_dir(env) / "plugins" / "installed_plugins.json"


def claude_settings_file(env: Mapping[str, str] | None = None) -> Path:
    """Where Claude Code keeps a user's settings; `enabledPlugins` in it says which plugins are on."""
    return claude_dir(env) / "settings.json"


def settings_files(env: Mapping[str, str] | None = None, project: object = None) -> list[Path]:
    """The Claude Code settings files that apply in `project`, the one that wins first.

    A project's own two files come before the user's, as Claude Code reads
    them. Settings an organisation manages for Claude Code are kept somewhere
    else again and are not read here.
    """
    files = []
    if project:
        files += [Path(str(project)) / ".claude" / "settings.local.json",
                  Path(str(project)) / ".claude" / "settings.json"]
    return files + [claude_settings_file(env)]


# ---------------------------------------------------------------------------
# Reading a file without being held up by it
# ---------------------------------------------------------------------------

# What can be wrong with a file or a path, as one word, and as the few words a
# person is shown. A word is kept in the hook's record; the words never are, so
# the check prints nothing from a record but what this table holds.
_WHY = {
    "missing": "it is not there",
    "empty": "a file is there with nothing in it",
    "not-a-file": "it is not a file",
    "not-own": "it belongs to another user",
    "not-readable": "this user may not read it",
    "too-large": "it is too large to be what it should be",
    "not-text": "it is not text",
    "not-json": "it is not valid JSON",
    "duplicate-key": "it has the same key twice in one object",
    "not-object": "it does not hold a JSON object",
    "bad-plugins": "its list of plugins is not in a shape Sill knows",
    "bad-entry": "its entry for the plugin is not in a shape Sill knows",
    "relative-install": "installPath is not a full path",
    "bad-switch": "enabledPlugins is not in a shape Sill knows. It must be an object with only true or false values",
    "no-home": "its home folder could not be worked out",
    "bad-path": "it is not a path",
}
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,60}")
# A version as it is recorded and printed: "1.6.0", "2.0.0-beta.1". Anything else is not taken for one.
_VERSION = re.compile(r"[0-9A-Za-z.+_-]{1,40}")


def why_words(why: str) -> str:
    """The few words for one of the words this module uses for what was wrong with a file."""
    if why in _WHY:
        return _WHY[why]
    number = getattr(errno, why, None) if why.isupper() else None
    if isinstance(number, int):
        return os.strerror(number).lower()
    return why if _WORD.fullmatch(why or "") else "unknown"


def _os_why(error: BaseException) -> str:
    """One word for an error from the system: its own name for it (EACCES), or the error's kind."""
    number = getattr(error, "errno", None)
    return (errno.errorcode.get(number) if isinstance(number, int) else None) or type(error).__name__


def read_small(path: object, limit: int, *, own: bool = False) -> tuple[str | None, str]:
    """(the text of a regular file of at most `limit` bytes, ""), or (None, one word for why not).

    "missing" when there is no such file. The file is opened without waiting,
    and looked at before anything is read from it, so a named pipe or a device
    where a file should be costs nothing. `own` is for Sill's own small files,
    which by default are kept in a folder everyone can write to: the file must
    also belong to this user and must not be a link.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    if own:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(str(path), flags)
    except (FileNotFoundError, NotADirectoryError):
        return None, "missing"
    except OSError as error:
        return None, _os_why(error)
    except ValueError:
        return None, "bad-path"
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            return None, "not-a-file"
        if own and hasattr(os, "getuid") and status.st_uid != os.getuid():
            return None, "not-own"
        if status.st_size > limit:
            return None, "too-large"
        data = b""
        while len(data) <= limit:
            piece = os.read(descriptor, limit + 1 - len(data))
            if not piece:
                break
            data += piece
        if len(data) > limit:
            return None, "too-large"
        return data.decode("utf-8"), ""
    except UnicodeDecodeError:
        return None, "not-text"
    except OSError as error:
        return None, _os_why(error)
    finally:
        os.close(descriptor)


class _DuplicateKey(ValueError):
    pass


def _unique_keys(pairs: list) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise _DuplicateKey
    return data


def _invalid_constant(value: str):
    raise ValueError  # NaN and Infinity are not JSON


def _read_object(path: object, limit: int = MAX_SETTINGS_BYTES, *, own: bool = False) -> tuple[dict | None, str]:
    """(the JSON object in a file, ""), or (None, one word for why not)."""
    text, why = read_small(path, limit, own=own)
    if text is None:
        return None, why
    try:
        data = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)
    except _DuplicateKey:
        return None, "duplicate-key"
    except (ValueError, RecursionError):
        return None, "not-json"
    return (data, "") if isinstance(data, dict) else (None, "not-object")


def _kind(path: object) -> tuple[str, str]:
    """("file" | "dir" | "missing" | "other", one word for why it could not be looked at, else "")."""
    try:
        mode = os.stat(str(path)).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "missing", ""
    except OSError as error:
        return "other", _os_why(error)
    except ValueError:
        return "other", "bad-path"
    if stat.S_ISREG(mode):
        return "file", ""
    if stat.S_ISDIR(mode):
        return "dir", ""
    return "other", "not-a-file"


def one_line(text: object, limit: int = 400) -> str:
    """`text` as it can stand inside one line: what does not print (a line break in a path) becomes "?"."""
    text = "".join(mark if mark.isprintable() else "?" for mark in str(text))
    return text if len(text) <= limit else text[:limit] + "…"


def same_folder(one: object, other: object) -> bool:
    """Whether two paths are one folder, links followed."""
    try:
        return bool(one) and bool(other) and os.path.realpath(str(one)) == os.path.realpath(str(other))
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Finding the plugin
# ---------------------------------------------------------------------------

def install_records(env: Mapping[str, str] | None = None) -> tuple[list[dict], str]:
    """(Claude Code's records of an installed episodic-memory, one word for why they could not be read).

    ([], "") when there is no record file, or it lists no such plugin: not
    installed. ([], why) when the file is there and cannot be read for certain:
    it is not a regular file, it is not the JSON Claude Code writes, or an
    entry for the plugin has a shape this does not know. Nothing is guessed
    from a file like that.

    Each record: `key` (the name Claude Code files the plugin under),
    `installPath` (the plugin's command is under it), `scope` and, for an
    install made for one project, `projectPath`; `version` and `lastUpdated` as
    recorded. The marketplace's own name comes first, then any other that
    offers a plugin of this name; under one name, the newest first.
    """
    data, why = _read_object(installed_plugins_file(env))
    if data is None:
        return [], "" if why == "missing" else why
    plugins = data.get("plugins")
    if plugins is None:
        return [], ""
    if not isinstance(plugins, dict):
        return [], "bad-plugins"
    keys = [MARKETPLACE_KEY] + sorted(
        key for key in plugins
        if isinstance(key, str) and key.split("@")[0] == PLUGIN_NAME and key != MARKETPLACE_KEY)
    records = []
    for key in keys:
        entries = plugins.get(key)
        if entries is None:
            continue
        old_format = isinstance(entries, dict)     # an earlier format held one record, with no scope
        if old_format:
            entries = [entries]
        if not isinstance(entries, list):
            return [], "bad-entry"
        found = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("installPath"), str):
                return [], "bad-entry"
            if not Path(entry["installPath"]).is_absolute():
                return [], "relative-install"
            scope = "user" if old_format and "scope" not in entry else entry.get("scope")
            project = entry.get("projectPath")
            if scope in SCOPES_ONE_PROJECT:
                if not isinstance(project, str) or not project.strip():
                    return [], "bad-entry"
            elif scope not in SCOPES_EVERYWHERE:
                return [], "bad-entry"
            found.append({"key": key, "installPath": entry["installPath"], "scope": scope,
                          "projectPath": project if scope in SCOPES_ONE_PROJECT else "",
                          "version": entry.get("version"), "lastUpdated": entry.get("lastUpdated")})
        found.sort(key=lambda entry: str(entry.get("lastUpdated") or ""), reverse=True)     # stable
        records.extend(found)
    return records, ""


def plugin_switch(key: str, env: Mapping[str, str] | None = None,
                  project: object = None) -> tuple[bool | None, str, str]:
    """(what the settings that apply in `project` say of a plugin, the file that says it, why not).

    True for on, False for off, as the first file that lists the plugin has it
    (see settings_files); None when none lists it, which counts as on. When a
    file that is there cannot be read for certain (it is not a regular file, it
    is not JSON, or its `enabledPlugins` is not a table of booleans) the
    answer is (None, that file, one word for why). The caller then makes no
    search, because the file may be the one that switches the plugin off.
    """
    # Keep the first explicit switch, but check every applicable file for ambiguity.
    choice = None, "", ""
    for path in settings_files(env, project):
        data, why = _read_object(path)
        if data is None:
            if why == "missing":
                continue
            return None, str(path), why
        listed = data.get("enabledPlugins", {})
        if not isinstance(listed, dict) or not all(isinstance(value, bool) for value in listed.values()):
            return None, str(path), "bad-switch"
        if choice[0] is None and key in listed:
            choice = listed[key], str(path), ""
    return choice


def _version(root: Path, recorded: object = None) -> str:
    """The plugin's version: as Claude Code recorded it, else from the plugin's own package file.

    The package file is believed only if it names this plugin. A command that
    stands somewhere else (a copy named by the setting) may have a folder two
    levels up that is some other package, and that one's version is not this
    plugin's.
    """
    if isinstance(recorded, str) and _VERSION.fullmatch(recorded.strip()):
        return recorded.strip()
    package, _ = _read_object(root / "package.json", 1024 * 1024)
    if not package or package.get("name") != PLUGIN_NAME:
        return ""
    version = package.get("version")
    return version.strip() if isinstance(version, str) and _VERSION.fullmatch(version.strip()) else ""


def _from_setting(setting: str) -> Plugin:
    try:
        given = Path(setting).expanduser()
    except Exception:       # "~someone" for a user the system does not know
        return Plugin("gone", Path(setting), "setting", why="no-home")
    kind, why = _kind(given)
    cli = given
    if kind == "dir":
        cli = given / "cli" / PLUGIN_NAME
        kind, why = _kind(cli)
    if kind == "file":
        root = cli.parent.parent
        return Plugin("found", cli, "setting", _version(root) if cli.parent.name == "cli" else "", root)
    return Plugin("gone", cli, "setting", why=why)


def find_plugin(env: Mapping[str, str] | None = None, project: object = None) -> Plugin:
    """The plugin's command, looked up now. Never raises.

    `project` is the folder of the project the caller is working in (for the
    hook: where its client was started), or None when there is none to name.

    With no setting, Claude Code's record is followed and kept to. An install
    recorded for one project is used only when `project` is that folder. A
    plugin that the settings which apply there have switched off is not used:
    someone who switches it off means conversation search to stop, and its
    index is no longer kept up. Where the record or one of those settings
    files is there and cannot be read for certain, nothing is used ("unreadable").
    The setting says otherwise by naming the plugin outright.
    """
    env = _env(env)
    try:
        setting = (env.get(SETTING) or "").strip()
        if setting.lower() in OFF_VALUES:
            return Plugin("off", source="setting")
        if setting:
            return _from_setting(setting)
        records, why = install_records(env)
        if why:
            return Plugin("unreadable", source="claude-code", where=str(installed_plugins_file(env)), why=why)
        here = [record for record in records if record["scope"] in SCOPES_ONE_PROJECT
                and same_folder(record["projectPath"], project)]
        everywhere = [record for record in records if record["scope"] in SCOPES_EVERYWHERE]
        missing = switched_off = None
        for record in here + everywhere:
            root = Path(record["installPath"])
            cli = root / "cli" / PLUGIN_NAME
            described = dict(source="claude-code", version=_version(root, record.get("version")), root=root,
                             key=record["key"], scope=record["scope"], project=record["projectPath"])
            enabled, where, why = plugin_switch(record["key"], env, project)
            if why:
                return Plugin("unreadable", cli, where=where, why=why, **described)
            if enabled is False:
                switched_off = switched_off or Plugin("disabled", cli, enabled=False, where=where, **described)
                continue
            kind, why = _kind(cli)
            if kind == "file":
                return Plugin("found", cli, enabled=enabled, **described)
            missing = missing or Plugin("gone", cli, enabled=enabled, why=why, **described)
        if missing or switched_off:
            return missing or switched_off
        for record in records:          # installed, and for some other project only
            root = Path(record["installPath"])
            return Plugin("elsewhere", root / "cli" / PLUGIN_NAME, "claude-code",
                          _version(root, record.get("version")), root, record["key"],
                          scope=record["scope"], project=record["projectPath"])
        return Plugin("absent")
    except Exception as error:
        return Plugin("unreadable", source="claude-code", why=type(error).__name__)


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    """The folder the plugin keeps its archive, index and log in, by its own order."""
    env = _env(env)
    for name in ("EPISODIC_MEMORY_CONFIG_DIR", "PERSONAL_SUPERPOWERS_DIR"):
        if env.get(name):
            return Path(env[name])
    if env.get("XDG_CONFIG_HOME"):
        return Path(env["XDG_CONFIG_HOME"]) / "superpowers"
    return home_dir(env) / ".config" / "superpowers"


def index_path(env: Mapping[str, str] | None = None) -> Path:
    env = _env(env)
    direct = env.get("EPISODIC_MEMORY_DB_PATH") or env.get("TEST_DB_PATH")
    return Path(direct) if direct else config_dir(env) / "conversation-index" / "db.sqlite"


def index_state(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """("ok", "") when the plugin has an index to search; ("none", why) when it has none yet;
    ("unreadable", one word for why) when Sill cannot tell, or cannot read the one that is there.

    A file with nothing in it is none: the plugin's search would write its
    tables into it, and that would be an index made by Sill's asking. A folder
    on the way that may not be entered, or a name the system will not take, is
    not "none": whether there is an index is then unknown, and that is said.
    """
    try:
        index = str(index_path(env))
        try:
            status = os.stat(index)
        except (FileNotFoundError, NotADirectoryError):
            return "none", ""
        except OSError as error:
            return "unreadable", _os_why(error)
        if not stat.S_ISREG(status.st_mode):
            return "unreadable", "not-a-file"
        if status.st_size == 0:
            return "none", "empty"
        if not os.access(index, os.R_OK):
            return "unreadable", "not-readable"
        return "ok", ""
    except Exception as error:
        return "unreadable", type(error).__name__


def has_index(env: Mapping[str, str] | None = None) -> bool:
    """Whether the plugin has an index that can be searched (see index_state)."""
    return index_state(env)[0] == "ok"


def sync_log_path(env: Mapping[str, str] | None = None) -> Path:
    return config_dir(env) / "logs" / "episodic-memory.log"


def needs_node(cli: Path) -> bool:
    """Whether the command is a script that `node` runs (its first line says so)."""
    try:
        descriptor = os.open(str(cli), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    except (OSError, ValueError):
        return False
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return False
        first = os.read(descriptor, 200).split(b"\n", 1)[0]
    except OSError:
        return False
    finally:
        os.close(descriptor)
    return first.startswith(b"#!") and b"node" in first


def find_node(env: Mapping[str, str] | None = None,
              fallback_dirs: Sequence[str] = NODE_FALLBACK_DIRS) -> tuple[str | None, bool]:
    """(`node`, whether it is on the PATH). Off the PATH it is looked for in the usual places."""
    found = shutil.which("node", path=_env(env).get("PATH") or os.defpath)
    if found:
        return found, True
    for folder in fallback_dirs:
        candidate = os.path.join(folder, "node")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate, False
    return None, False


def child_env(env: Mapping[str, str] | None = None, node: str | None = None) -> dict:
    """The environment the plugin's command is given.

    It is the caller's own. The plugin finds its folder by its own settings
    (`config_dir` follows the same order to find the index), so none of them is
    set or changed here. One thing may be added: when `node` was found off the
    PATH, its folder is put at the end of the PATH. One is taken out, below.
    """
    env = _env(env)
    child = dict(env)
    if node:
        folder = os.path.dirname(node)
        parts = [part for part in (child.get("PATH") or "").split(os.pathsep) if part]
        if folder not in parts:
            child["PATH"] = os.pathsep.join(parts + [folder])
    # The plugin sets this for its own summariser runs. A search made from inside
    # one must not look like one.
    child.pop("EPISODIC_MEMORY_SUMMARIZER_GUARD", None)
    return child


# ---------------------------------------------------------------------------
# Running the plugin's command
# ---------------------------------------------------------------------------

class NoTemporaryFile(Exception):
    """There is nowhere to keep a command's output while it runs. `why` is the system's word for it."""

    def __init__(self, error: BaseException | None = None):
        super().__init__()
        self.why = _os_why(error) if error is not None else ""


class _Stopped(BaseException):
    """This process was told to stop while it waited for a command."""

    def __init__(self, number: int):
        super().__init__()
        self.number = number


# What a client may send a hook it has waited too long for. Ctrl-C already
# arrives as an exception; these two otherwise end the process on the spot, and
# whatever it had started would go on without it.
_STOP_SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name))


def _stop_group(process: subprocess.Popen) -> None:
    """Stop the process started here and everything still in the group it leads.

    Only by the id of that one process, which is also the id of its group
    (`start_new_session` made it the leader of a new one), and only while that
    process has not been collected, so the id cannot have passed to anything
    else. Nothing is looked up by name, and nothing outside that group is
    touched.
    """
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        pass        # all of it has already gone
    except OSError:
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=1)     # a stopped process is collected at once; this is the most that is waited
    except Exception:
        pass


def run_stopping_all(command: Sequence[str], *, timeout: float, env: Mapping[str, str] | None = None,
                     capture_output: bool = True, text: bool = True) -> subprocess.CompletedProcess:
    """Run a command to its end, or stop it with everything it started.

    The plugin's command is a parent that starts the real search as its child
    (and that child another). subprocess.run() stops only the one process it
    started when the time is up, and the rest go on running with nobody waiting
    for them. Here the command leads a process group of its own. When the time
    is up the whole group is stopped by that one id. The same is done when this
    process is interrupted, or is told to stop by SIGTERM or SIGHUP while it
    waits in its main thread (after which it ends as that signal would have
    ended it).

    What this does not reach: a process that left the group on purpose (the
    plugin's search starts none); a child still running after the command
    itself has ended in time, which is left to finish, because once the command
    has been collected its id is no longer this command's to signal (the
    plugin's own two wrappers, in 1.6.0, end only when their child has); and
    anything at all if this process is killed outright.

    The command's output goes to plain files, not pipes, so that nothing here
    waits on a pipe some straggler still holds, and at most MAX_OUTPUT_CHARS of
    each is read back. Raises subprocess.TimeoutExpired like subprocess.run().
    `capture_output` and `text` are accepted so that this and subprocess.run()
    can stand in for each other; output is always captured, as text.
    """
    del capture_output, text
    try:
        out = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    except OSError as error:
        raise NoTemporaryFile(error) from None
    with out:
        try:
            err = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
        except OSError as error:
            raise NoTemporaryFile(error) from None
        with err:
            previous = {}
            if threading.current_thread() is threading.main_thread():
                def stopped(number, frame):
                    raise _Stopped(number)

                for number in _STOP_SIGNALS:
                    try:
                        previous[number] = signal.signal(number, stopped)
                    except (OSError, ValueError):
                        pass
            process = None
            try:
                try:
                    process = subprocess.Popen(list(command), env=None if env is None else dict(env),
                                               stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                               start_new_session=True)
                    returncode = process.wait(timeout=timeout)
                except BaseException:
                    if process is not None and process.returncode is None:      # started, and not yet collected
                        _stop_group(process)
                    raise
                finally:
                    for number, handler in previous.items():
                        try:
                            signal.signal(number, handler if handler is not None else signal.SIG_DFL)
                        except (OSError, ValueError):
                            pass
            except _Stopped as stop:
                os.kill(os.getpid(), stop.number)       # now end as the signal would have ended this process
                raise subprocess.TimeoutExpired(list(command), 0) from None     # only if something else caught it
            out.seek(0)
            err.seek(0)
            return subprocess.CompletedProcess(list(command), returncode,
                                               out.read(MAX_OUTPUT_CHARS), err.read(MAX_OUTPUT_CHARS))


# ---------------------------------------------------------------------------
# Reading the plugin's answer
# ---------------------------------------------------------------------------

_FOUND = re.compile(r"^Found (?P<count>\d+) relevant conversations?:\s*$")
_HEADER = re.compile(r"^(?P<number>\d+)\. \[(?P<project>.*), (?P<date>\d{4}-\d{2}-\d{2})\]"
                     r"(?: - (?P<match>-?\d+)% (?:avg )?match)?\s*$")
_QUOTED = re.compile(r'^   "(?P<text>.*)"\s*$')
_TOOLS = re.compile(r"^   Tools: [^\s,()]+\(\d+\)(?:, [^\s,()]+\(\d+\))*\s*$")
_WHERE = re.compile(r"^   Lines (?P<start>\d+)-(?P<end>\d+) in (?P<path>/.*\S) "
                    r"\(\d+(?:\.\d+)? ?(?:B|KB|MB|GB), \d+ lines?\)\s*$")
# What the plugin may print before its answer: that it is loading its model, and,
# the first time an index made by an older version is opened, that it is bringing
# the index up to date.
_NOTICE = re.compile(r"^(?:Loading embedding model\b.*|Embedding model loaded|Migrating \S.*|Migration complete\.|"
                     r"\s+Removing \d+ orphaned \S.*|\s+\S+ migration complete\.)\s*$")
_QUOTE_OPENS = '   "'
NO_RESULTS = "No results found."


def _read_result(header: re.Match, body: list[str]) -> Result | None:
    while body and not body[-1].strip():
        body = body[:-1]
    where = _WHERE.match(body[-1]) if len(body) >= 2 else None
    if not where or int(where["start"]) > int(where["end"]):
        return None
    before = body[:-1]
    if len(before) >= 2 and _TOOLS.match(before[-1]):
        before = before[:-1]
    quoted = _QUOTED.match(before[-1])
    if not quoted or any(line.startswith(_QUOTE_OPENS) for line in before[:-1]):
        return None
    return Result(project=header["project"], date=header["date"],
                  match=int(header["match"]) if header["match"] is not None else None,
                  snippet=quoted["text"], start=int(where["start"]), end=int(where["end"]), path=where["path"])


def read_answer(stdout: str) -> Answer | None:
    """What `episodic-memory search` printed, read against the one shape this reader knows.

    None when the answer as a whole is not that shape. The caller reports None
    as a search that could not run, whatever status the command ended with.

    Exactly this is accepted. It is what version 1.6.0 prints: its formatter
    was read for this (with the plugin's marker strings masked), and the
    fixtures in backend/tests/fixtures/episodic-memory hold the shape. Either

        No results found.

    and nothing else, which is the plugin's own "nothing found". Or

        Found N relevant conversations:          ("conversation:" when N is 1)

        1. [project, YYYY-MM-DD] - NN% match     (" - NN% match" is absent only in a search by text alone)
           a summary, if the plugin has a short one
           "the opening of what the person typed"
           Tools: Read(2), Bash(1)               (see below: 1.6.0 has this line and does not print it)
           Lines A-B in /a/path.jsonl (12.3KB, 45 lines)

        2. [...

    with as many numbered headers as the first line says, numbered from 1 in
    order. Before either, empty lines and the plugin's own notices may stand
    (that it is loading its model, that it is bringing an older index up to
    date); nothing else may.

    Every line after a header, up to the next header, belongs to that result.
    Its last line that is not empty must be the `Lines` line: three spaces,
    "Lines", two whole numbers that do not run backwards, "in", a path that
    starts with "/", and a size and a count of lines in brackets. The line
    before that may be a `Tools` line: the formatter has one, for an exchange
    that carries the tools the assistant used, though in 1.6.0 no result of a
    search carries them and a run printed none; it is accepted so that a
    version that prints it is still read. The line before that must be the
    quoted line: three spaces, a double quotation mark, the text, a double
    quotation mark, all on one line. (The plugin prints the first 200
    characters of what was typed with every line break made a space, so it is
    always one line.) Whatever stands before the quoted line is the plugin's
    summary and is never used.

    A result that does not fit is counted (`unread`) and left out. It is never
    read some other way. Two cases are left out on purpose. A result in which
    some line before the quoted line also begins with three spaces and a
    quotation mark, which is a summary that itself opens with one: 1.6.0
    prints the person's line last, and if a later version printed it first,
    the summary would stand where the person's words are looked for. And a
    result with no `Lines` line: without the file's name it cannot be told
    from the conversation in progress.

    What no reader of this text can tell: a result printed with a summary in
    quotation marks and no line of the person's at all is, letter for letter,
    a result with no summary. Version 1.6.0 prints the person's line for every
    result, so that would take a plugin that prints something else. search()
    looks once more, at the one place outside this text that can tell: the
    summary the plugin keeps of that conversation (own_summary).
    """
    lines = (stdout or "").splitlines()
    first = 0
    while first < len(lines) and (not lines[first].strip() or _NOTICE.match(lines[first])):
        first += 1
    if first == len(lines):
        return None
    if lines[first].strip() == NO_RESULTS:
        return Answer([]) if not any(line.strip() for line in lines[first + 1:]) else None
    found = _FOUND.match(lines[first])
    if not found:
        return None
    blocks: list[tuple[re.Match, list[str]]] = []
    for line in lines[first + 1:]:
        header = _HEADER.match(line)
        if header:
            blocks.append((header, []))
        elif blocks:
            blocks[-1][1].append(line)
        elif line.strip():
            return None
    count = int(found["count"])
    if count < 1 or [int(header["number"]) for header, _ in blocks] != list(range(1, count + 1)):
        return None
    read = [_read_result(header, body) for header, body in blocks]
    results = [result for result in read if result is not None]
    return Answer(results, len(read) - len(results))


def parse_results(stdout: str) -> list[Result] | None:
    """The results in what the plugin printed: [] for its "nothing found", None when it cannot be read.

    None too when it printed results and not one of them could be read: that
    is an answer nobody read, not an empty one.
    """
    answer = read_answer(stdout)
    if answer is None or (answer.unread and not answer.results):
        return None
    return answer.results


def own_summary(result: Result) -> bool:
    """Whether a result's quoted text is, word for word, the summary the plugin keeps of that conversation.

    The plugin keeps a conversation's summary in a file beside the archived
    conversation, with `-summary.txt` where that has `.jsonl`, and prints it
    above the quoted line when it is short. If the quoted line of a result is
    that summary, in its quotation marks, then what stands where the person's
    words should be is the summary, and the result is not shown. Only a small
    file is read, it is compared and nothing else, and none of it is kept.
    """
    if not result.path.endswith(".jsonl"):
        return False
    text, _ = read_small(result.path[:-len(".jsonl")] + "-summary.txt", MAX_SUMMARY_BYTES)
    return text is not None and text.strip() == f'"{result.snippet}"'


def own_conversation(path: str, session_ids: Sequence[object] = (), transcript_path: str = "") -> bool:
    """Whether an archived file belongs to the conversation in progress.

    It does when its name, without the ending, is one of the session's ids or
    the name of the session's transcript; when that name ends with a hyphen and
    a session id of eight characters or more (Codex names a session's file
    `rollout-<time>-<id>`); or when one of the folders on the way to it is
    named for such an id. Part of a name does not count, and neither does an id
    found somewhere else in the path.
    """
    names = {name.strip() for name in session_ids if isinstance(name, str) and name.strip()}
    parts = [part for part in str(path).split("/") if part]
    if transcript_path:
        own_file = os.path.basename(str(transcript_path))
        names.add(own_file.rsplit(".", 1)[0] if "." in own_file else own_file)
    if not parts or not names:
        return False
    stem = parts[-1].rsplit(".", 1)[0] if "." in parts[-1] else parts[-1]
    long_names = [name for name in names if len(name) >= 8]
    return (stem in names or any(stem.endswith("-" + name) for name in long_names)
            or any(folder in long_names for folder in parts[:-1]))


def select(results: Sequence[Result], *, limit: int, floor: int = DEFAULT_FLOOR,
           session_ids: Sequence[object] = (), transcript_path: str = "") -> tuple[list[dict], dict]:
    """The results worth showing, as the hook's items, and a count of each reason for leaving one out.

    Left out, in this order: a match under the floor (one at the floor is
    shown; a result with no match figure cannot be shown to clear a floor, so
    it goes too unless the floor is zero); a result from the conversation in
    progress (own_conversation); a snippet too short to say anything; a repeat
    of one already kept; and whatever is over the limit.
    """
    chosen: list[dict] = []
    dropped: dict = {}
    seen_places, seen_text = set(), set()

    def drop(reason):
        dropped[reason] = dropped.get(reason, 0) + 1

    for result in results:
        if floor > 0 and (result.match is None or result.match < floor):
            drop("under-floor")
            continue
        if own_conversation(result.path, session_ids, transcript_path):
            drop("this-conversation")
            continue
        if len(result.snippet) <= MIN_SNIPPET_CHARS:
            drop("short")
            continue
        place = (result.path, result.start)
        opening = result.snippet[:50]
        if place in seen_places or opening in seen_text:
            drop("repeat")
            continue
        seen_places.add(place)
        seen_text.add(opening)
        if len(chosen) >= limit:
            drop("over-limit")
            continue
        item = {"content": result.snippet[:SNIPPET_CHARS], "date": result.date,
                "path": result.path, "start": result.start, "end": result.end}
        if result.match is not None:
            item["match"] = result.match
        chosen.append(item)
    return chosen, dropped


# ---------------------------------------------------------------------------
# The plugin's error stream
# ---------------------------------------------------------------------------

# A line that is an error message: it opens with the name of an error.
_ERROR_LINE = re.compile(r"^(?:Uncaught )?(?:[A-Za-z_][A-Za-z0-9_]*)?Error\b")
# The rest of the two messages Sill has a step for, which run over several lines.
_MESSAGE_LINES = (
    re.compile(r"^was compiled against a different Node\.js version using$"),
    re.compile(r"^NODE_MODULE_VERSION \d+\. This version of Node\.js requires$"),
    re.compile(r"^NODE_MODULE_VERSION \d+\.(?: Please try re-compiling or re-installing)?$"),
    re.compile(r"^(?:env|sh|bash|zsh|dash): (?:\S+: )?node: (?:No such file or directory|command not found|not found)$"),
)
# The plugin's command is a wrapper round the program that does the work. When
# that program fails, the wrapper adds a last line of its own that says only so.
_WRAPPER_CLOSING = re.compile(r"^Error: Command failed with exit code (?:\d+|null)$")
# Between quotation marks, only something that is plainly a path, a module's name or a code is kept.
_PLAIN_NAME = re.compile(r"(?=\S*[/._@:\d-])[\w@./~+:-]{1,1024}")


def _without_quoted_text(line: str) -> str:
    """`line` with whatever stands between quotation marks taken out, unless it is one plain name."""
    out, at = [], 0
    while at < len(line):
        mark = line[at]
        if mark not in "\"'`" or (mark == "'" and 0 < at < len(line) - 1
                                  and line[at - 1].isalnum() and line[at + 1].isalnum()):
            out.append(mark)
            at += 1
            continue
        closing = line.find(mark, at + 1)
        inside = line[at + 1:closing] if closing != -1 else line[at + 1:]
        out.append(mark + (inside if closing != -1 and _PLAIN_NAME.fullmatch(inside) else "…")
                   + (mark if closing != -1 else ""))
        if closing == -1:
            break
        at = closing + 1
    return "".join(out)


def error_lines(stderr: str) -> list[str]:
    """The lines of the plugin's error stream that are error messages, with quoted text taken out.

    A line is kept when it opens with the name of an error ("Error ...",
    "SqliteError: ...", "Error [ERR_MODULE_NOT_FOUND]: ..."), or is one of the
    few further lines of a message Sill knows. Everything else is dropped:
    stack lines, notices, and above all anything that might be an exchange the
    plugin was quoting. Inside a kept line, whatever stands between quotation
    marks is dropped too unless it is one plain name (a path, a module). The
    wrapper's closing line is kept only when it is all there is.
    """
    kept, closing = [], []
    for line in (stderr or "").splitlines():
        line = line.strip()
        if _WRAPPER_CLOSING.match(line):
            closing.append(line)
        elif _ERROR_LINE.match(line) or any(known.match(line) for known in _MESSAGE_LINES):
            kept.append(_without_quoted_text(line))
    return kept or closing[-1:]


# What in those lines shows each cause. Each pattern is the whole of a message
# the plugin or `node` prints, so a query that a message happens to repeat is
# not taken for the message. The hook keeps the word and never the stream.
_CAUSES = (
    ("node-version", re.compile(r"^NODE_MODULE_VERSION \d+\. This version of Node\.js requires$"
                                r"|^was compiled against a different Node\.js version using$")),
    ("missing-part", re.compile(r"^(?:Error searching: )?Error(?: \[ERR_MODULE_NOT_FOUND\])?: "
                                r"Cannot find (?:module|package) '")),
    ("busy", re.compile(r"^(?:Error searching: )?(?:SqliteError|Error): database is locked$")),
    ("no-node", _MESSAGE_LINES[3]),
)


def failure_cause(fault: str, stderr: str = "") -> str:
    """One word for why the plugin's own command failed, or "" when Sill cannot tell.

    "node-version": its parts were built for a different Node.js than the one
    that ran it. "missing-part": one of its own parts is not installed. "busy":
    another program had its index. "no-node": it could not find `node`. (A
    fifth word, "not-runnable", is not read from the stream: search() gives it
    to a command that could not be started at all.)
    """
    if fault not in ("exit", "complaint"):
        return ""
    lines = error_lines(stderr)
    for cause, shown in _CAUSES:
        if any(shown.search(line) for line in lines):
            return cause
    return ""


# The first version of the plugin whose search takes in an assistant's conversations with its
# helpers unless told not to, and has the option that tells it not to.
MAIN_THREAD_ONLY_SINCE = (1, 5, 0)


def older_than(version: str, than: tuple) -> bool:
    """Whether a version is known to be older than another. A version that cannot be read is not."""
    found = re.match(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?", version or "")
    if not found:
        return False
    return tuple(int(part or 0) for part in found.groups()) < tuple(than)


def _seconds(value: object) -> str:
    """A number of seconds as it is said: "10", "2.5"."""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return ""


# ---------------------------------------------------------------------------
# One search
# ---------------------------------------------------------------------------

def search(query: str, *, limit: int, env: Mapping[str, str] | None = None,
           timeout: float = DEFAULT_SEARCH_SECONDS, run: Callable | None = None, plugin: Plugin | None = None,
           fallback_dirs: Sequence[str] = NODE_FALLBACK_DIRS, project: object = None,
           gate: Callable | None = None) -> Outcome:
    """Ask the plugin for conversations near `query`. Never raises.

    `run` is something with the shape of subprocess.run; without one the command
    is run by run_stopping_all(). The hook passes a runner that also keeps to
    the hook's own deadline, and so can give the search less than `timeout`.
    A search that was stopped after less time than both `timeout` and
    DEFAULT_SEARCH_SECONDS has not been shown to be slow: its fault is
    "no-time", not "timeout", and the hook does not pause a session for it.

    `project` is the folder the caller works in (see find_plugin). `gate` is
    asked once everything else says a search can be made, just before the
    command is started: it returns None to go on, or (fault, detail, why) or
    ("", skipped) to stop here. The hook uses it to write down that its session
    is asking.

    The search is by meaning only (`--vector`): every result then carries a
    measured match, which the floor in select() needs. In the plugin's default
    mode a result found by its words alone is printed as a 100% match that
    nothing measured. A result that comes back without a match figure is
    therefore not one this search can use, and counts as unread. So does one
    whose quoted line turns out to be the conversation's summary (own_summary).

    It is also of people's conversations only (`--exclude-sidechains`). From
    version 1.5.0 the plugin's search takes in, unless told otherwise, the
    conversations an assistant has with the helpers it starts, and in those
    the "user's message" is what the assistant wrote to its helper. Shown
    under a prompt as the user's words, that would be someone else's. Versions
    before 1.5.0 do not search those and do not know the option, so it is
    left off for a plugin known to be older.
    """
    env = _env(env)
    outcome = Outcome()
    try:
        plugin = plugin or find_plugin(env, project)
        outcome.plugin = plugin
        if plugin.state in QUIET_STATES:
            outcome.skipped = plugin.state
            return outcome
        if plugin.state != "found" or plugin.cli is None:
            outcome.fault, outcome.detail, outcome.why = "gone", str(plugin.cli or ""), plugin.why
            return outcome
        state, why = index_state(env)
        if state == "none":
            outcome.skipped = "no-index"
            return outcome
        if state != "ok":
            outcome.fault, outcome.detail, outcome.why = "index", str(index_path(env)), why
            return outcome
        node = None
        if needs_node(plugin.cli):
            node, on_path = find_node(env, fallback_dirs)
            outcome.node, outcome.node_on_path = node or "", on_path
            if node is None:
                outcome.fault = "node"
                return outcome
            node = None if on_path else node
        stop = gate() if gate is not None else None
        if stop:
            if stop[0]:
                outcome.fault, outcome.detail, outcome.why = (tuple(stop) + ("", ""))[:3]
            else:
                outcome.skipped = stop[1]
            return outcome
        command = [str(plugin.cli), "search", query, "--limit", str(limit + SPARE_RESULTS), "--vector"]
        if not older_than(plugin.version, MAIN_THREAD_ONLY_SINCE):
            command.append("--exclude-sidechains")
        completed = (run or run_stopping_all)(
            command, capture_output=True, text=True, timeout=timeout, env=child_env(env, node))
        stderr = completed.stderr if isinstance(completed.stderr, str) else ""
        if completed.returncode != 0:
            outcome.fault, outcome.detail, outcome.stderr = "exit", str(completed.returncode), stderr
            outcome.cause = failure_cause("exit", stderr)
            return outcome
        answer = read_answer(completed.stdout if isinstance(completed.stdout, str) else "")
        if answer is None:
            outcome.fault, outcome.stderr = "unparsable", stderr
            return outcome
        usable = [result for result in answer.results if result.match is not None and not own_summary(result)]
        outcome.unread = answer.unread + len(answer.results) - len(usable)
        if outcome.unread and not usable:
            outcome.fault, outcome.stderr = "unparsable", stderr
            outcome.detail = f"{outcome.unread} of {outcome.unread}"
            return outcome
        if not usable and error_lines(stderr):
            # It ended well and said "nothing found", and it also said that something went wrong.
            outcome.fault, outcome.stderr = "complaint", stderr
            outcome.cause = failure_cause("complaint", stderr)
            return outcome
        outcome.results = usable
        return outcome
    except subprocess.TimeoutExpired as expired:
        given = expired.timeout if isinstance(expired.timeout, (int, float)) else timeout
        outcome.fault = "no-time" if given < min(timeout, DEFAULT_SEARCH_SECONDS) else "timeout"
        outcome.detail = _seconds(given)
        return outcome
    except NoTemporaryFile as error:
        outcome.fault, outcome.why = "no-room", error.why
        return outcome
    except Exception as exc:
        # By kind only. An exception's text can hold the command, and the command holds the query.
        outcome.fault, outcome.detail = "error", type(exc).__name__
        if isinstance(exc, OSError) and exc.errno in _NOT_RUNNABLE:
            outcome.cause = "not-runnable"      # the command was there and is not a program that can be started
        return outcome


# The ways starting a command fails when its file is there and is not a program
# that can be run: not found (its interpreter), not allowed, not a program.
_NOT_RUNNABLE = frozenset({errno.ENOENT, errno.EACCES, errno.ENOEXEC})

_CAUSE_WORDS = {
    "node-version": "its parts were built for a different Node.js than the one that ran it",
    "missing-part": "one of its own parts is missing",
    "busy": "its index was in use by another program",
    "no-node": "it could not find `node`",
}


def fault_reason(outcome: Outcome) -> str:
    """Why the search could not run, as a clause that follows "because". Always one line."""
    plugin = outcome.plugin
    why = why_words(outcome.why) if outcome.why else ""
    cause = _CAUSE_WORDS.get(outcome.cause)
    if outcome.skipped == "no-index":
        return "the plugin has no index yet"
    if outcome.fault == "gone":
        where = one_line(outcome.detail) or "the recorded place"
        if plugin is not None and plugin.source == "setting":
            if why:
                return f"{SETTING} names a command Sill could not look at ({where}: {why})"
            return f"{SETTING} names a command that is not there ({where})"
        return ("the episodic-memory plugin's command is not where Claude Code recorded it "
                f"({where}{': ' + why if why else ''})")
    if outcome.fault == "node":
        return "`node` is not on the PATH this hook runs with"
    if outcome.fault == "index":
        return f"the plugin's index could not be read ({one_line(outcome.detail)}{': ' + why if why else ''})"
    if outcome.fault == "notes":
        return (f"the hook could not write its own notes in {one_line(outcome.detail)}{' (' + why + ')' if why else ''}"
                ", and without them it cannot hold a slow search to one prompt a session")
    if outcome.fault == "timeout":
        if outcome.detail:
            return f"the plugin's search did not finish in {outcome.detail} second{'' if outcome.detail == '1' else 's'}"
        return "the plugin's search did not finish in time"
    if outcome.fault == "no-time":
        return "the hook's own time ran out before the search could finish"
    if outcome.fault == "lost":
        return "an earlier search in this session never came back"
    if outcome.fault == "exit":
        return f"the plugin's search stopped with exit status {one_line(outcome.detail, 12)}" + (f": {cause}" if cause else "")
    if outcome.fault == "complaint":
        return "the plugin reported an error and gave no result" + (f": {cause}" if cause else "")
    if outcome.fault == "unparsable":
        if outcome.detail:
            return f"none of the results in the plugin's answer could be read ({one_line(outcome.detail, 40)})"
        return "the plugin's answer could not be read"
    if outcome.fault == "no-room":
        return f"there was nowhere to keep the plugin's answer while it ran{' (' + why + ')' if why else ''}"
    return f"the plugin's search could not be started ({one_line(outcome.detail, 80) or 'unknown error'})"


def doc_place() -> str:
    """The page about conversation search: its full path in this checkout, or its name where there is none."""
    try:
        page = Path(__file__).resolve().parents[2] / DOC
        return str(page) if page.is_file() else DOC
    except Exception:
        return DOC


def fault_lines(outcome: Outcome, log_file: object = "", *, once: bool = True,
                paused: bool = False) -> tuple[str, str]:
    """(the line for the model, the line for the person) for a search that could not run.

    `once`: whether the caller can keep to saying it once a session (it cannot
    where a session has no id to remember it by, or nothing can be written
    down, and then the lines do not claim it). `paused`: the search used its
    whole allowance, or an earlier one never came back, and the caller makes no
    further search in this session.

    A session can hear of conversation search twice: once of a failure, and
    once more if a later search begins a pause. The lines say so.

    The model's line also warns it off the plugin's own files. It is read at the
    moment an assistant is most likely to go and open them to find out why, and a
    conversation that holds certain strings from them is left out of the
    plugin's index for good.
    """
    reason = fault_reason(outcome)
    log = f" Log: {one_line(log_file)}" if log_file else ""
    keep_out = ("Do not open the plugin's README, source or summaries in this conversation to find out why, "
                "because a conversation that contains certain strings from them is left out of the index for "
                f"good; `{CHECK_COMMAND}` and {doc_place()} are the places to look.")
    ask = f"The person can run `{CHECK_COMMAND}` in a terminal to see what is wrong and how to mend it."
    if paused:
        block = (f"[CONVERSATION SEARCH UNAVAILABLE] Earlier conversations could not be searched for this "
                 f"message, because {reason}. Conversation search is paused for the rest of this session, so "
                 "that no later prompt waits as long; a new session tries again. That none are shown, now or "
                 f"later in this session, says nothing about what was discussed before. {ask} {keep_out}{log}")
        line = (f"[sill] Conversation search is paused for this session: {reason}. Later prompts will not "
                f"wait for it, and a new session tries again. Run `{CHECK_COMMAND}` to see what to do.")
        return block, line
    said = (" A failure is said once a session; if a later search is too slow, the pause it begins is said "
            "once as well.") if once else ""
    block = (f"[CONVERSATION SEARCH UNAVAILABLE] Earlier conversations could not be searched for this "
             f"message, because {reason}. That none are shown says nothing about what was discussed "
             f"before. {ask} {keep_out}{said}{log}")
    line = (f"[sill] Conversation search could not run: {reason}. "
            f"Run `{CHECK_COMMAND}` to see what to do.{' (A failure is said once a session.)' if once else ''}")
    return block, line


# ---------------------------------------------------------------------------
# What a session has been told, and whether it is paused
# ---------------------------------------------------------------------------
#
# Three kinds of empty file beside the hook's log, each named for a session:
#
#   conversation-search-asking-<session>   a search is being made for this session
#   conversation-search-paused-<session>   this session makes no further search
#   conversation-search-said-<session>     this session has been told of a failure
#
# The first is written before a search and taken away after it, so a search
# whose hook never came back (its client stopped it) is known by the note it
# left. A search is made only when that note could be written: a hook that can
# write nothing down cannot know at the next prompt that it has already waited,
# so it does not wait at all. Nothing is ever read from these files. They are
# found by name, and only their age is looked at.

STALE_SECONDS = 120             # no hook lives this long: its client stops it well before
FORGET_SECONDS = 12 * 60 * 60   # a pause, and having been told, last no longer than this
SWEEP_SECONDS = 7 * 24 * 60 * 60
_NOTE_NAME = re.compile(r"^conversation-search-(?:asking|paused|said)-"
                        r"(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|sha256-[0-9a-f]{64})$")


def session_note(folder: object, kind: str, key: str) -> Path:
    return Path(str(folder)) / f"conversation-search-{kind}-{key}"


def _age(path: Path, now: float | None = None) -> float | None:
    """Seconds since a note was written, or None when it is not there."""
    try:
        return (time.time() if now is None else now) - os.lstat(path).st_mtime
    except (OSError, ValueError):
        return None


def _write_note(path: Path) -> None:
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600))


def _touch(path: Path) -> None:
    """Date a note from now. A note that cannot be dated keeps the date it has."""
    try:
        os.utime(path, follow_symlinks=False) if os.utime in os.supports_follow_symlinks else os.utime(path)
    except OSError:
        pass


def begin_search(folder: object, key: str | None, *, now: float | None = None) -> tuple[str, str]:
    """Write down that this session is asking, before it asks. Never raises.

    ("go", ""): the note is written, and the search can be made.
    ("paused", ""): this session makes no further search.
    ("busy", ""): another prompt of this session is asking at this moment.
    ("lost", ""): a search this session made never came back. The session is
    paused from now on, and the caller says so.
    ("no-session", ""): there is no session to write it down for.
    ("no-notes", one word for why): nothing can be written in the folder, so no search is made.
    """
    if not key:
        return "no-session", ""
    try:
        asking, paused = session_note(folder, "asking", key), session_note(folder, "paused", key)
        age = _age(paused, now)
        if age is not None:
            if age <= FORGET_SECONDS:
                return "paused", ""
            os.unlink(paused)           # a pause does not outlast twelve hours: a session resumed later tries again
        for attempt in (1, 2):
            try:
                _write_note(asking)
                return "go", ""
            except FileExistsError:
                age = _age(asking, now)
                if age is None:
                    continue            # it went away as this looked: try once more
                if age <= STALE_SECONDS:
                    return "busy", ""
                try:
                    os.rename(asking, paused)
                except OSError:
                    return "paused", ""
                _touch(paused)
                sweep_notes(folder, now=now)
                return "lost", ""
            except FileNotFoundError:
                if attempt == 2:
                    raise
                Path(str(folder)).mkdir(parents=True, exist_ok=True)
        return "busy", ""
    except Exception as error:
        return "no-notes", _os_why(error)


def end_search(folder: object, key: str | None, *, slow: bool, now: float | None = None) -> bool:
    """After a search: take the asking note away, or turn it into the session's pause when the
    search used its whole allowance. True when a pause was written down. Never raises."""
    if not key:
        return False
    try:
        asking = session_note(folder, "asking", key)
        if not slow:
            os.unlink(asking)
            return False
        paused = session_note(folder, "paused", key)
        os.rename(asking, paused)
        _touch(paused)
        sweep_notes(folder, now=now)
        return True
    except Exception:
        return False


def say_once(folder: object, key: str | None, *, now: float | None = None) -> bool | None:
    """Whether a failure is to be said now. Never raises.

    True the first time in a session, and again once twelve hours have gone by;
    False when this session has been told; None when it cannot be written down
    (no session id, or a folder that cannot be written): the caller then says
    it, and does not claim to say it once.
    """
    if not key:
        return None
    try:
        said = session_note(folder, "said", key)
        try:
            _write_note(said)
        except FileExistsError:
            age = _age(said, now)
            if age is not None and age <= FORGET_SECONDS:
                return False
            _touch(said)
            return True
        sweep_notes(folder, now=now)
        return True
    except Exception:
        return None


def sweep_notes(folder: object, *, now: float | None = None, most: int = 500) -> int:
    """Take away the notes of sessions long over; how many went. Never raises.

    Only what this module wrote: an empty regular file, this user's own, named
    as session_note() names one, and a week old or more. Called when a note of
    a failure or a pause is written, which is seldom.
    """
    gone = 0
    try:
        moment = time.time() if now is None else now
        with os.scandir(str(folder)) as entries:
            for entry in entries:
                if gone >= most:
                    break
                if not _NOTE_NAME.match(entry.name):
                    continue
                try:
                    status = entry.stat(follow_symlinks=False)
                    if (stat.S_ISREG(status.st_mode) and status.st_size == 0
                            and (not hasattr(os, "getuid") or status.st_uid == os.getuid())
                            and moment - status.st_mtime > SWEEP_SECONDS):
                        os.unlink(entry.path)
                        gone += 1
                except OSError:
                    continue
    except Exception:
        pass
    return gone


# ---------------------------------------------------------------------------
# What the hook leaves for the check
# ---------------------------------------------------------------------------

def _client(client: object) -> str:
    return client if client in CLIENTS else "claude-code"


def hook_record_path(log_dir: object, client: object) -> Path:
    return Path(str(log_dir)) / f"{HOOK_RECORD_PREFIX}{_client(client)}.json"


def hook_ran_path(log_dir: object, client: object) -> Path:
    return Path(str(log_dir)) / f"{HOOK_RAN_PREFIX}{_client(client)}.json"


def _write_private(path: Path, text: str) -> None:
    """Replace `path` with `text`, whole or not at all, readable by its owner alone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _stamp(now: datetime | None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="microseconds")


def _moment(text: object) -> datetime | None:
    if not isinstance(text, str) or not 10 <= len(text) <= 40:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _path_text(value: object, most: int = 4096) -> bool:
    """Whether a value is a path as the hook writes one: text of one line, and not a long one."""
    return isinstance(value, str) and len(value) <= most and value.isprintable()


_DETAIL = {
    "exit": re.compile(r"-?\d{1,6}"), "timeout": re.compile(r"\d{1,4}(?:\.\d{1,3})?"),
    "no-time": re.compile(r"\d{1,4}(?:\.\d{1,3})?"), "unparsable": re.compile(r"\d{1,4} of \d{1,4}"),
    "error": _WORD,
}


def _shaped_record(data: object, client: str) -> dict | None:
    """A failure record as the hook writes one, field by field, or None.

    Only the fields the hook writes are taken, each only in the shape the hook
    gives it: a time, words from this module's short lists, numbers, and paths
    of one line. Nothing else in the file is kept, so whatever was put there,
    the check has no sentence of it to print.
    """
    if not isinstance(data, dict) or data.get("version") != 1 or data.get("client") != client:
        return None
    at, fault, cause, detail = _moment(data.get("at")), data.get("fault"), data.get("cause", ""), data.get("detail", "")
    why, source, version = data.get("why", ""), data.get("source", ""), data.get("plugin_version", "")
    if at is None or fault not in FAULTS or cause not in CAUSES or not isinstance(detail, str):
        return None
    if fault in _DETAIL:
        if detail and not _DETAIL[fault].fullmatch(detail):
            return None
    elif not _path_text(detail):
        return None
    if not (isinstance(why, str) and (why == "" or _WORD.fullmatch(why))):
        return None
    if source not in ("", "setting", "claude-code"):
        return None
    if not (isinstance(version, str) and (version == "" or _VERSION.fullmatch(version))):
        return None
    paths = {name: data.get(name, "") for name in ("command", "node", "claude_dir", "project")}
    hook_path = data.get("path", "")
    if not all(_path_text(value) for value in paths.values()):
        return None
    if not (isinstance(hook_path, str) and len(hook_path) <= 32768 and hook_path.isprintable()):
        return None
    if data.get("node_on_path") not in (True, False, None) or not isinstance(data.get("paused", False), bool):
        return None
    return {"version": 1, "client": client, "at": data["at"], "when": at, "fault": fault, "cause": cause,
            "detail": detail, "why": why, "source": source, "plugin_version": version, **paths,
            "node_on_path": data.get("node_on_path"), "path": hook_path, "paused": data.get("paused", False)}


def _read_record(log_dir: object, client: str) -> dict | None:
    data, _ = _read_object(hook_record_path(log_dir, client), MAX_RECORD_BYTES, own=True)
    return _shaped_record(data, client)


def _read_ran(log_dir: object, client: str) -> dict | None:
    data, _ = _read_object(hook_ran_path(log_dir, client), MAX_RECORD_BYTES, own=True)
    if not isinstance(data, dict) or data.get("version") != 1 or data.get("client") != client:
        return None
    at = _moment(data.get("at"))
    if at is None or not _path_text(data.get("command", "")):
        return None
    return {"at": data["at"], "when": at, "command": data.get("command", "")}


def record_reason(record: dict) -> str:
    """What a failure record says happened, in the hook's own words for it, made again from its fields."""
    plugin = Plugin("found" if record["fault"] != "gone" else "gone",
                    Path(record["command"]) if record["command"] else None, record["source"])
    return fault_reason(Outcome(fault=record["fault"], detail=record["detail"], cause=record["cause"],
                                why=record["why"], plugin=plugin))


def record_hook_fault(log_dir: object, client: str, outcome: Outcome, *, env: Mapping[str, str] | None = None,
                      paused: bool = False, now: datetime | None = None, project: object = None) -> None:
    """Leave beside the hook's log what its search just met. Never raises.

    `sill conversations check` runs in a terminal, whose PATH and settings are
    not the hook's, so by looking for itself it cannot see a fault that lies in
    the hook's environment. This is what it reads instead: when, which kind of
    failure, the command, whether `node` was found and on what PATH, which
    Claude Code folder was looked in and from which project. One file for each
    client, replaced whole at each failure and never read back to be changed.
    Never the query, the plugin's error text or anything from a conversation.
    """
    try:
        plugin = outcome.plugin
        client = _client(client)
        record = {
            "version": 1,
            "client": client,
            "at": _stamp(now),
            "fault": outcome.fault,
            "cause": outcome.cause,
            "detail": one_line(outcome.detail, 4096),
            "why": outcome.why,
            "command": one_line(plugin.cli, 4096) if plugin is not None and plugin.cli is not None else "",
            "source": plugin.source if plugin is not None else "",
            "plugin_version": plugin.version if plugin is not None else "",
            "node": one_line(outcome.node, 4096),
            "node_on_path": outcome.node_on_path,
            "path": one_line(_env(env).get("PATH") or "", 32768),
            "paused": bool(paused),
            "claude_dir": one_line(claude_dir(env), 4096),
            "project": one_line(project, 4096) if project else "",
        }
        _write_private(hook_record_path(log_dir, client), json.dumps(record, indent=1) + "\n")
    except Exception:
        pass


def record_hook_ran(log_dir: object, client: str, *, command: object = "", now: datetime | None = None) -> None:
    """Note, where a failure is on record, that the client's search has run since. Never raises.

    Called only when the hook's search has run. A search that was not made
    (switched off, no plugin, no index, a paused session) shows nothing about
    the failure. With no failure on record, which is the usual case, nothing
    is written and one look at the folder is all this costs.

    The note is a file of its own and carries the time the search came back.
    The failure record is never rewritten from here, so a search that ran
    before a newer failure, and is written down after it, cannot take that
    failure away: the check goes by the two times.
    """
    try:
        client = _client(client)
        if not os.path.lexists(hook_record_path(log_dir, client)):
            return
        failure = _read_record(log_dir, client)
        if failure is None:
            return
        moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ran = _read_ran(log_dir, client)
        if moment <= failure["when"] or (ran is not None and ran["when"] >= moment):
            return
        if ran is not None and ran["when"] > failure["when"]:
            return          # already noted: nothing is written at every prompt
        note = {"version": 1, "client": client, "at": _stamp(moment), "command": str(command or "")}
        _write_private(hook_ran_path(log_dir, client), json.dumps(note, indent=1) + "\n")
    except Exception:
        pass


def read_hook_records(log_dir: object) -> list[dict]:
    """Each client's failure record in `log_dir`, the newest failure first. [] when there is none. Never raises.

    Two files are looked for by name, one for each client, and no other. A
    record carries `later` (when, and with which command) if that client's
    search has run since the failure.
    """
    records = []
    try:
        for client in CLIENTS:
            record = _read_record(log_dir, client)
            if record is None:
                continue
            ran = _read_ran(log_dir, client)
            if ran is not None and ran["when"] > record["when"]:
                record["later"] = {"at": ran["at"], "command": ran["command"]}
            records.append(record)
    except Exception:
        return []
    records.sort(key=lambda record: record["when"], reverse=True)
    return records
