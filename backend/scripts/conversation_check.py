#!/usr/bin/env python3
"""
conversation_check — `sill conversations check|sync`.

Sill's prompt hook can show a few lines of earlier conversations under the
memories it recalls. They come from a separate plugin, episodic-memory, which
keeps and searches whole conversations (docs/conversation-search.md). When
that search cannot run the hook says so and names this command.

    sill conversations check     # or: python3 -m scripts.conversation_check check
    sill conversations sync      # or: python3 -m scripts.conversation_check sync

`check` says first what the hook itself last met. It runs in a terminal, and a
terminal's PATH and settings are not the hook's, so a fault in the hook's own
environment cannot be seen by looking from here; the hook leaves a small
record beside its log when its search fails, and this reads it. Then, in
plain lines: whether the plugin is found (where, which version, and whether
the Claude Code settings that apply have it switched on), whether `node` is on
this PATH, whether the plugin has an index, how recent the newest conversation
file on disk is for Claude Code and for Codex, what the index holds, what the
plugin's log says of its background syncs, and whether a search for a nonsense
phrase runs and is quick enough for the hook. Under each thing that is wrong
it gives the step for that cause.

Exit status of `check`: 0 only if a search would work here, inside the time
the hook allows, and the hook's last search did not fail; 1 if something is
wrong; 2 if the plugin is not installed, is installed for another project
only, or the search is switched off, where nothing is broken and there is
nothing to mend unless the person wants the search.

What it prints. From the transcripts, file dates only. From the index, which
is a SQLite file opened read-only, the newest date and a count. From the
plugin's log, when syncs started and that they finished. From the hook's
record, only the fields the hook writes there, each checked for the shape the
hook gives it: a time, words from a short list, numbers, and paths. From the
search, whether it answered. The reader compares snippets with small summary
files beside the archived conversations. It prints neither. On failure the
standalone check can show filtered error messages. They can still contain
private text, so verify.sh asks for the report without them.

`sync` runs the plugin's own sync now, in the foreground, so that what was
said today can be found today. It leaves the plugin's summaries out (they are
not needed for search, and writing them asks a model); `--summaries` lets the
plugin write them as it would by itself.

No Sill database is involved: this reads files and runs the plugin's command.
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from scripts import conversation_search as cs

INSTALL_LINES = (
    "/plugin marketplace add obra/superpowers-marketplace",
    "/plugin install episodic-memory@superpowers-marketplace",
)
DOC = cs.DOC
SYNC_COMMAND = "sill conversations sync"
# Nothing anyone has said. The check wants to know that a search answers, not what it finds.
NONSENSE = "zyxqv wimblethrum quonset 7391 farrago"
# The check waits far longer than the hook does: a first search can have a model to load.
CHECK_SECONDS = 120
LOG_TAIL_BYTES = 512 * 1024
PLUGIN_WORDS_CHARS = 400
# The version whose printed answers Sill's reader was written against.
READS_VERSION = "1.6.0"
# The names the plugin's index files a conversation under, for the two clients Sill's hook runs in.
HARNESS = {"Claude Code": "claude", "Codex": "codex"}


def _stamp(moment: float | datetime | None) -> str:
    """A local date and time to the minute."""
    if moment is None:
        return "unknown"
    if isinstance(moment, (int, float)):
        moment = datetime.fromtimestamp(moment, timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


def _parse_iso(text: object) -> datetime | None:
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        parsed = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def newest_transcript(roots: Sequence[Path], named: Callable[[str], bool] | None = None) -> tuple[float | None, int]:
    """(the newest modification time among the conversation files under `roots`, how many there are).

    A conversation file is one whose name ends in .jsonl and that `named`
    accepts. File dates only. No file is opened.
    """
    newest, count = None, 0
    for root in roots:
        for folder, _dirs, files in os.walk(root, onerror=lambda error: None):
            for name in files:
                if not name.endswith(".jsonl") or (named is not None and not named(name)):
                    continue
                try:
                    modified = os.stat(os.path.join(folder, name)).st_mtime
                except OSError:
                    continue
                count += 1
                if newest is None or modified > newest:
                    newest = modified
    return newest, count


def indexed_by_harness(index: Path) -> tuple[dict[str, tuple[datetime | None, int]] | None, str]:
    """({harness: (time of its newest indexed exchange, how many exchanges)}, "") from the index.

    (None, why) when the index cannot be read. The file is opened read-only and
    only dates and counts are asked for. An index written before the plugin
    recorded which client a conversation came from answers under the one key
    "all": it holds no figure for a client, and the check gives none.
    """
    try:
        uri = index.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            try:
                rows = db.execute("SELECT harness, MAX(timestamp), COUNT(*) FROM exchanges GROUP BY harness").fetchall()
            except sqlite3.OperationalError as error:
                if "harness" not in str(error):
                    raise
                rows = [("all", *db.execute("SELECT MAX(timestamp), COUNT(*) FROM exchanges").fetchone())]
        return {str(name): (_parse_iso(latest), int(count or 0)) for name, latest, count in rows}, ""
    except sqlite3.Error as error:
        if "no such table" in str(error):
            return {}, ""
        return None, type(error).__name__
    except (OSError, ValueError) as error:
        return None, type(error).__name__


_SYNC_START = re.compile(r"^(\d{4}-\d{2}-\d{2}T\S+) \[\w+\] Starting background sync\b")


def last_sync(log: Path) -> dict | None:
    """What the end of the plugin's log says of its background syncs, or None when there is no log.

    The plugin stamps the line that starts a background sync and not the one
    that ends it, so a finished sync is known by when it started. A sync run in
    the foreground (`sync` below, or the plugin's own command in a terminal)
    writes nothing to this log. Only the last LOG_TAIL_BYTES are read; `cut`
    says that the log is longer than that, so "none" then means none in the
    part that was read.
    """
    try:
        descriptor = os.open(str(log), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    except (OSError, ValueError):
        return None
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            return None
        size = status.st_size
        os.lseek(descriptor, max(0, size - LOG_TAIL_BYTES), os.SEEK_SET)
        data = b""
        while len(data) < LOG_TAIL_BYTES:
            piece = os.read(descriptor, LOG_TAIL_BYTES - len(data))
            if not piece:
                break
            data += piece
    except OSError:
        return None
    finally:
        os.close(descriptor)
    started = finished = pending = None
    completed = 0
    for line in data.decode("utf-8", errors="replace").splitlines():
        start = _SYNC_START.match(line)
        if start:
            started = pending = _parse_iso(start.group(1))
        elif "Sync complete" in line:
            completed += 1
            finished, pending = pending or finished, None
    return {"started": started, "finished": finished, "completed": completed, "cut": size > LOG_TAIL_BYTES}


def _short_home_paths(text: str, home: str) -> str:
    """`text` with each path under `home` cut to `~`, or to `~/…/` and its last part."""
    home = home.rstrip("/")
    if not home:
        return text

    def shorten(match: re.Match) -> str:
        parts = [part for part in match.group(1).split("/") if part]
        if len(parts) <= 2:
            return "~" + "".join("/" + part for part in parts)
        return f"~/…/{parts[-1]}"

    return re.sub(re.escape(home) + r"((?:/[^\s'\"`,;:()\[\]/]+)*)/?", shorten, text)


def plugin_words(stderr: str, home: str = "", limit: int = PLUGIN_WORDS_CHARS) -> str:
    """The plugin's own reason, out of what it wrote to its error stream. "" when it gave none.

    Only lines that are error messages (conversation_search.error_lines): the
    line that names an error, and the few further lines of a message Sill
    knows. Stack lines and notices are left off, and so is anything else,
    which could be an exchange the plugin was quoting; whatever stands between
    quotation marks in a kept line is taken out unless it is one plain name.
    The lines are joined into one, each path under the person's home is
    shortened, and the whole is cut to a few hundred characters. If the
    wrapper's closing line is all there was, that line is given.
    """
    text = _short_home_paths(" ".join(cs.error_lines(stderr)), home)
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


WORKS, BROKEN, NOT_IN_USE = 0, 1, 2


class Report:
    def __init__(self):
        self.lines: list[str] = []
        self.wrong = 0
        self.plugin_state = ""
        self.switched_off = False       # a setting in this environment turns the hook's search off
        self.hook_failed = False        # the hook's last search failed, and none has run since
        self.search_works = False       # a search would work from the environment this ran in

    def say(self, label: str, text: str):
        self.lines.append(f"{label + ':':<13}{text}")

    def mend(self, *steps: str, lead: str = "To mend it"):
        self.wrong += 1
        first, *rest = steps
        self.lines.append(f"{'':<13}{lead}: {first}")
        self.lines.extend(f"{'':<17}{step}" for step in rest)

    def note(self, text: str):
        self.lines.append(f"{'':<13}{text}")


def _install_steps(before: str = "") -> tuple[str, ...]:
    """The steps that install the plugin. `before` is a whole sentence to put in front of them."""
    opening = "in Claude Code, in a session you do not need to keep, type these two lines, " \
              "then quit Claude Code and start it again:"
    if before:
        opening = f"{before} {opening[0].upper()}{opening[1:]}"
    return (opening, *INSTALL_LINES, f"(Why a session of its own, and what the plugin does: {DOC})")


def _restart_then_reinstall() -> tuple[str, ...]:
    return _install_steps("quit Claude Code and start it again, so that the plugin finishes installing its own "
                          "parts (it says up to a minute), then run this check again. If the same words come "
                          "back, the install is broken: install it again.")


def _sill_command(env: Mapping[str, str]) -> str:
    """`sill` as it can be typed after another PATH has been put in front of it: a full path, quoted.

    Where `sill` is not on this PATH, the program this check is part of is
    named through the interpreter that is running it.
    """
    found = shutil.which("sill", path=env.get("PATH") or os.defpath)
    if found:
        return shlex.quote(found)
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(Path(__file__).resolve().parents[1] / 'sill_cli.py'))}"


def _node_step(terminal_node: str | None, client: str = "", fallback_dirs: Sequence[str] = ()) -> str:
    if terminal_node and os.path.dirname(terminal_node) in fallback_dirs:
        return (f"`node` is at {terminal_node}, which is a place the hook looks in too, and the hook did not "
                f"find it there. Quit {client or 'the client'}, start it from a terminal like this one and send "
                "a message. If the hook still cannot find `node`, something keeps that hook from reading that "
                "folder.")
    if terminal_node:
        return (f"make `node` reachable for the hook. In this terminal it is at {terminal_node}: start "
                f"{client or 'the client'} from a terminal like this one, or put Node.js where the hook also "
                "looks (with Homebrew: brew install node).")
    again = f"quit {client} and start it again" if client else "start your client again"
    return f"install Node.js (with Homebrew: brew install node), then {again}."


def _index_step(why: str) -> tuple[str, ...]:
    """The step for an index that is there, or may be, and cannot be read."""
    if why in ("EACCES", "EPERM", "not-readable"):
        return ("give this user the right to read that file and to enter each folder on the way to it "
                "(ls -ld on each shows who may).",)
    if why == "not-a-file":
        return ("something that is not a file stands where the index should be. Move it aside, then: "
                f"{SYNC_COMMAND}",)
    return ("that path comes from the plugin's own settings (EPISODIC_MEMORY_DB_PATH, "
            "EPISODIC_MEMORY_CONFIG_DIR, PERSONAL_SUPERPOWERS_DIR, XDG_CONFIG_HOME) or from the home folder. "
            "Correct the one that gives a path the system will not take.",)


def _unread_step(version: str, was: str) -> tuple[str, ...]:
    """The step for an answer Sill could not read: which of the two is behind the other."""
    reads = tuple(int(part) for part in READS_VERSION.split("."))
    if cs.older_than(version, reads):
        return (f"update the plugin in Claude Code (/plugin). Sill reads what episodic-memory {READS_VERSION} "
                f"prints, and {was} version {version}, which is older.",)
    other = f", and {was} version {version}" if version and version != READS_VERSION else ""
    return (f"update Sill (docs/UPGRADING.md). Sill reads what episodic-memory {READS_VERSION} "
            f"prints{other}; a plugin that prints another shape needs a newer Sill.",)


def _unknown_error_step(kind: str) -> tuple[str, ...]:
    return (f"run this check again. Sill met an error of a kind it has no step for ({kind or 'unknown'}) before "
            "the plugin had answered, and cannot tell from here whether the cause is in Sill or in this "
            "machine. If it comes back, report it to the Sill project with this line.",)


def _search_steps(outcome: cs.Outcome, plugin: cs.Plugin) -> tuple[str, tuple[str, ...]]:
    """(the lead, the steps) for a search of the check's own that failed, by cause."""
    fault, cause = outcome.fault, outcome.cause
    mend, do = "To mend it", "What to do"
    if fault == "timeout":
        return mend, (f"run this check once more. The plugin's first search loads its model, which can take "
                      f"longer than the {CHECK_SECONDS} seconds this check waits.",)
    if fault == "no-room":
        return mend, (f"make room in the system's temporary folder ({tempfile.gettempdir()}), or make it "
                      "writable: Sill keeps the plugin's answer there while the search runs.",)
    if cause == "node-version":
        ran = f"This search ran with {outcome.node}" if outcome.node else "This search ran with the `node` on this PATH"
        return mend, ("run the plugin with the Node.js its parts were built for. "
                      f"{ran}; put the other one first on the PATH, here and where your clients are started.",)
    if cause == "missing-part":
        return mend, _restart_then_reinstall()
    if cause == "busy":
        return do, ("nothing to mend. Another program had the index in use, most likely a sync: "
                    "run this check again when it has finished.",)
    if cause == "no-node":
        return mend, (_node_step(None),)
    if cause == "not-runnable":
        if plugin.source == "setting":
            return mend, (f"point {cs.SETTING} at the file cli/episodic-memory inside the plugin, or unset it: "
                          "Sill then finds the plugin where Claude Code records it.",)
        return mend, _install_steps("the plugin's command is there and cannot be run, so the install is broken: "
                                    "install it again.")
    if fault == "unparsable":
        return mend, _unread_step(plugin.version, "this is")
    if fault == "error":
        return do, _unknown_error_step(outcome.detail)
    return do, ("Sill does not know this cause, so it has no step of its own to give. Run this check again: "
                "a fault that does not come back needs nothing.",)


def _hook_steps(record: dict, *, env: Mapping[str, str], terminal_node: str | None, log_dir: Path,
                fallback_dirs: Sequence[str] = ()) -> tuple[str, tuple[str, ...]]:
    """(the lead, the steps) for a failure the hook recorded, by cause."""
    fault, cause = record["fault"], record["cause"]
    client = cs.CLIENTS.get(record["client"], "the client")
    source, node, hook_path = record["source"], record["node"], record["path"]
    mend, do = "To mend it", "What to do"
    if fault == "gone" and source == "setting":
        here = "" if (env.get(cs.SETTING) or "").strip() else " It is not set in this terminal."
        return mend, (f"take {cs.SETTING} out of the place that hook gets it from: the hook's command in "
                      f"{client}'s hook settings, or the shell {client} was started from.{here} "
                      "Sill then finds the plugin where Claude Code records it.",)
    if fault == "gone":
        return mend, _install_steps("install it again.")
    if fault == "node" or cause == "no-node":
        return mend, (_node_step(terminal_node, client, fallback_dirs),)
    if fault == "index":
        return mend, _index_step(record["why"])
    if fault == "notes":
        return mend, (f"let this user write in {record['detail'] or 'the folder the hook logs to'}, or give the "
                      "hook another folder with SILL_LOG_DIR (docs/hooks.md). Until then that hook makes no "
                      "conversation search, and says so at every prompt because it cannot note that it has.",)
    if fault in ("timeout", "lost"):
        return do, (f"start a new session in {client}: the pause ends with the session. This check cannot see "
                    "why that search was slow; the Search line below says only how long one takes from this "
                    "terminal. If it happens again, give the hook longer with "
                    "SILL_RECALL_CONVERSATION_SECONDS (docs/hooks.md).",)
    if fault == "no-time":
        return do, ("nothing in conversation search. The hook's time went on something else first, usually "
                    f"a memory store that did not answer: {log_dir / 'spontaneous-recall.log'} shows what.",)
    if fault == "no-room":
        return mend, ("make room in the temporary folder that hook uses, or make it writable: Sill keeps the "
                      "plugin's answer there while the search runs. The hook's next search tries again.",)
    if cause == "node-version":
        ran = f"That hook ran the plugin with {node}. " if node else ""
        return mend, (f"run the plugin with the Node.js its parts were built for. {ran}Put the other one "
                      f"first on the PATH {client} is started with, or start {client} from a terminal "
                      "where this check passes.",)
    if cause == "missing-part":
        return mend, _restart_then_reinstall()
    if cause == "busy":
        return do, ("nothing to mend. Another program had the index in use, most likely a sync: "
                    "the hook's next search tries again.",)
    if cause == "not-runnable":
        if source == "setting":
            return mend, (f"point {cs.SETTING}, where that hook gets it from, at the file cli/episodic-memory "
                          "inside the plugin, or take it out: Sill then finds the plugin where Claude Code "
                          "records it.",)
        return mend, _install_steps("the plugin's command is there and cannot be run, so the install is broken: "
                                    "install it again.")
    if fault == "unparsable":
        return mend, _unread_step(record["plugin_version"], "that was")
    if fault == "error":
        return do, _unknown_error_step(record["detail"])
    # The plugin stopped, or complained, and the hook kept none of its words.
    setting = f"{cs.SETTING}={shlex.quote(record['command'])} " if source == "setting" and record["command"] else ""
    return do, ("the hook keeps none of the plugin's own words, because they can repeat your message. "
                "To see them, run this check with the hook's PATH" + (" and its setting" if setting else "") + ":",
                f"{setting}PATH={shlex.quote(hook_path)} {_sill_command(env)} conversations check",
                "(That gives this check the PATH the hook had. It does not give it the hook's other settings, "
                "or the message the hook was asking with.)")


def _hook_section(report: Report, env: Mapping[str, str], *, plugin: cs.Plugin, project: object,
                  terminal_node: str | None, fallback_dirs: Sequence[str]) -> None:
    """Say what the prompt hook last met, from the records it leaves beside its log."""
    log_dir = Path(env.get("SILL_LOG_DIR") or "/tmp")
    records = cs.read_hook_records(log_dir)
    unresolved = [record for record in records if not record.get("later")]
    del project     # what matters below is the project each hook ran in, which its record carries

    def quiet_now(record: dict) -> str:
        """Why the hook that left this record makes no search any more, or "" if it still would.

        A hook that found the plugin through Claude Code's record makes no
        search once that record no longer has the plugin for its project, or
        the settings that apply there have it switched off. That is looked up
        as the hook would look it up, which can be done only if this terminal
        reads the Claude Code folder the hook read.
        """
        if record["source"] != "claude-code" or not cs.same_folder(record["claude_dir"], cs.claude_dir(env)):
            return ""
        seen = cs.find_plugin({**env, cs.SETTING: ""}, record["project"] or None)
        return {"absent": "is no longer installed", "disabled": "is switched off in Claude Code",
                "elsewhere": "is installed for another project only"}.get(seen.state, "")

    moot = [(record, why) for record in unresolved for why in [quiet_now(record)] if why]
    current = [record for record in unresolved if all(record is not past for past, _why in moot)]
    # A hook that cannot write beside its log leaves no record either, so that much is looked at from here.
    if log_dir.is_dir() and not os.access(log_dir, os.W_OK | os.X_OK):
        report.hook_failed = True
        report.say("Hook", f"CANNOT KEEP ITS NOTES: this user may not write in {log_dir}, where the hook logs. A "
                           "hook that logs there makes no conversation search, and says so at every prompt.")
        report.mend(f"let this user write in {log_dir}, or give the hook another folder with SILL_LOG_DIR "
                    "(docs/hooks.md), and this check the same one.")
    if not current and report.hook_failed:
        return
    if not current:
        for record, why in moot:
            report.say("Hook", f"its last search failed ({_stamp(record['when'])}, in "
                               f"{cs.CLIENTS[record['client']]}): {cs.record_reason(record)}. The plugin "
                               f"{why} now, so that hook makes no search. Nothing to mend there.")
        if moot:
            return
        if records:
            later = records[0]["later"]
            report.say("Hook", f"its last failure was {_stamp(records[0]['when'])}, in "
                               f"{cs.CLIENTS[records[0]['client']]}, and its search has run "
                               f"since ({_stamp(_parse_iso(later['at']))}). Nothing to mend there.")
        else:
            report.say("Hook", f"no failed search on record in {log_dir}, where the hook leaves one when its "
                               "search fails")
        return
    report.hook_failed = True
    for record in current:
        client = cs.CLIENTS[record["client"]]
        report.say("Hook", f"its last search FAILED ({_stamp(record['when'])}, in {client}): "
                           f"{cs.record_reason(record)}")
        fault, cause = record["fault"], record["cause"]
        if record["command"] and fault != "gone":
            report.note(f"The command: {record['command']}")
            if plugin.cli is None or str(plugin.cli) != record["command"]:
                named = f" (the hook had {cs.SETTING} naming it)" if record["source"] == "setting" else ""
                report.note(f"That is not the command this terminal finds{named}: the lines under Plugin "
                            "and Search are about another.")
        if (record["source"] == "claude-code" and record["claude_dir"]
                and not cs.same_folder(record["claude_dir"], cs.claude_dir(env))):
            report.note(f"That hook read Claude Code's folder at {record['claude_dir']}. This terminal reads "
                        f"{cs.claude_dir(env)}, so the Plugin line below is about another record.")
        if fault == "node":
            also = " and ".join(fallback_dirs)
            report.note("It looked for `node` on its PATH" + (f", and in {also}" if also else "")
                        + ", and found none.")
        elif record["node"] and fault in ("exit", "complaint", "unparsable", "timeout"):
            how = "on its PATH" if record["node_on_path"] else "off its PATH, in a usual place"
            report.note(f"It ran the plugin with `node` at {record['node']} ({how}).")
        if fault == "node" or cause in ("node-version", "no-node"):
            report.note(f"The hook's PATH: {record['path'] or '(empty)'}")
        if record["paused"]:
            report.note("That session makes no further search. A new session tries again.")
        lead, steps = _hook_steps(record, env=env, terminal_node=terminal_node, log_dir=log_dir,
                                  fallback_dirs=fallback_dirs)
        report.mend(*steps, lead=lead)
        report.note(f"This is the hook's own record, from the environment it ran in "
                    f"({cs.hook_record_path(log_dir, record['client'])}). It counts as past once that "
                    "client's hook has made a search that ran.")


def _hook_seconds(env: Mapping[str, str]) -> int:
    """How long the hook waits for a search, by the setting in this environment (see the hook)."""
    try:
        seconds = int(env.get("SILL_RECALL_CONVERSATION_SECONDS") or cs.DEFAULT_SEARCH_SECONDS)
    except ValueError:
        return cs.DEFAULT_SEARCH_SECONDS
    return seconds if 1 <= seconds <= 30 else cs.DEFAULT_SEARCH_SECONDS


def _switched_off_here(env: Mapping[str, str]) -> bool:
    """Whether this environment has the hook's own count of conversations at zero, which is its off switch."""
    try:
        return int((env.get("SILL_RECALL_MAX_CONVERSATIONS") or "").strip() or "-1") == 0
    except ValueError:
        return False


def _plugin_section(report: Report, env: Mapping[str, str], plugin: cs.Plugin, project: object) -> bool:
    """The Plugin lines. True when there is a command to ask."""
    setting = (env.get(cs.SETTING) or "").strip()
    if plugin.state == "found":
        if plugin.source == "setting":
            where = f"{cs.SETTING}, set in this environment"
        else:
            scope = " for this project" if plugin.scope in cs.SCOPES_ONE_PROJECT else ""
            where = f"Claude Code's record of installed plugins, where it is installed{scope}"
            where += ("; no settings file lists it as switched off" if plugin.enabled is None
                      else "; switched on in Claude Code's settings")
        version = f"version {plugin.version}, " if plugin.version else ""
        report.say("Plugin", f"found, {version}command at {plugin.cli} (from {where})")
        if plugin.source == "setting":
            report.note("A hook sees this setting only if its client was started from this shell or the "
                        "setting is written on the hook's command. Without it Sill finds the plugin by itself.")
            recorded = cs.find_plugin({**env, cs.SETTING: ""}, project)
            same = (recorded.root is not None and plugin.root is not None
                    and cs.same_folder(recorded.root, plugin.root))
            if recorded.state == "found" and not same:
                version = f"version {recorded.version} " if recorded.version else "a copy "
                report.note(f"Claude Code has {version}installed at {recorded.root}, and the setting is used "
                            "instead of it. An older copy can search a newer index badly without any error: "
                            f"unset {cs.SETTING} unless you mean to use this one.")
            elif recorded.state == "disabled":
                report.note("Claude Code's settings have the plugin switched off. The setting names it "
                            "outright, so Sill's hook searches all the same.")
        return True
    if plugin.state == "off":
        report.say("Plugin", f"switched off: {cs.SETTING} is \"{cs.one_line(setting, 60)}\" in this environment")
        report.mend(f"unset {cs.SETTING} (Sill then finds the plugin by itself).", lead="To switch it on")
    elif plugin.state == "disabled":
        version = f"version {plugin.version} is " if plugin.version else "it is "
        report.say("Plugin", f"switched off in Claude Code: {version}installed at {plugin.root}, and "
                             f"\"enabledPlugins\" in {plugin.where or cs.claude_settings_file(env)} has "
                             f"{plugin.key} set to false. Sill's hook makes no search.")
        report.mend("switch the plugin on again in Claude Code (/plugin lists the installed ones).",
                    lead="To switch it on")
    elif plugin.state == "elsewhere":
        here = f"this check is about {project}" if project else "this check was given no project"
        report.say("Plugin", f"installed for another project only: Claude Code records it for the project at "
                             f"{cs.one_line(plugin.project)}, and {here}. Sill's hook makes no search from here.")
        report.mend("install the plugin for yourself and not for one project (in Claude Code, /plugin offers "
                    "the choice), or run this check from that project's folder, or with --project and its path.",
                    lead="To use it here")
    elif plugin.state == "unreadable":
        file = plugin.where or cs.installed_plugins_file(env)
        report.say("Plugin", f"CANNOT TELL: {file} is there and could not be read for certain "
                             f"({cs.why_words(plugin.why)}). Sill's hook makes no search while that is so: "
                             "the file may be the one that records the plugin for one project only, or "
                             "switches it off.")
        if plugin.why in ("EACCES", "EPERM"):
            report.mend("give this user the right to read that file.")
        else:
            report.mend("that file is Claude Code's, or yours for Claude Code. Put it right (it has to be the "
                        "JSON Claude Code writes, and under enabledPlugins a plugin is true or false), or move "
                        f"it aside and let Claude Code write it again. To use the plugin meanwhile, name it "
                        f"outright: set {cs.SETTING} to the file cli/episodic-memory inside it.")
    elif plugin.state == "gone" and plugin.source == "setting":
        if plugin.why:
            report.say("Plugin", f"CANNOT BE LOOKED AT: {cs.SETTING} names {cs.one_line(plugin.cli)} "
                                 f"({cs.why_words(plugin.why)})")
        else:
            report.say("Plugin", f"NOT THERE: {cs.SETTING} names {cs.one_line(plugin.cli)}, and no such command exists")
        report.mend(f"unset {cs.SETTING}. Sill then finds the plugin where Claude Code records it, "
                    "and a plugin update no longer breaks the setting.")
    elif plugin.state == "gone":
        version = f" (version {plugin.version})" if plugin.version else ""
        report.say("Plugin", f"NOT THERE: Claude Code records it{version} at {plugin.root}, "
                             "and its command is not in that folder"
                             + (f" ({cs.why_words(plugin.why)})" if plugin.why else ""))
        report.mend(*_install_steps("install it again."))
    else:
        report.say("Plugin", "not installed (Claude Code has no record of episodic-memory in "
                             f"{cs.installed_plugins_file(env)})")
        report.note(f'Before installing, read “The short version” in {DOC} to decide what to exclude '
                    'before the plugin copies conversations without asking (you cannot exclude a single '
                    'Codex project) and whether to turn off summaries that count against your Claude usage.')
        report.mend(*_install_steps(), lead="To add it")
    return False


def build_report(env: Mapping[str, str] | None = None, *, run=None,
                 fallback_dirs: Sequence[str] = cs.NODE_FALLBACK_DIRS, project: object = None,
                 show_plugin_errors: bool = True) -> tuple[Report, bool]:
    """The report, and whether conversation search works: here, and for the hook when it last tried.

    `project` is the folder of the project the check is about (the hook uses
    the folder its client was started in); None for no project. Never raises:
    a part that could not be worked out says so in a line of its own, and the
    answer is then that search does not work.
    """
    env = os.environ if env is None else env
    report = Report()
    works = True

    def part(label: str, make: Callable, otherwise=None):
        """One part of the report. Whatever goes wrong in making it is said, not raised."""
        nonlocal works
        try:
            return make()
        except Exception as error:
            works = False
            report.wrong += 1
            report.say(label, f"COULD NOT BE WORKED OUT: the check itself met an error here ({type(error).__name__})")
            return otherwise

    plugin = cs.find_plugin(env, project)
    report.plugin_state = plugin.state
    node, on_path = part("node", lambda: cs.find_node(env, fallback_dirs), (None, False))
    part("Hook", lambda: _hook_section(report, env, plugin=plugin, project=project, terminal_node=node,
                                       fallback_dirs=fallback_dirs))

    if not part("Plugin", lambda: _plugin_section(report, env, plugin, project), False):
        works = False
    if _switched_off_here(env):
        works = False
        report.switched_off = True
        report.say("Setting", "SILL_RECALL_MAX_CONVERSATIONS is 0 in this environment. A hook that has that "
                              "setting makes no conversation search, whatever else is so.")
        report.mend("unset SILL_RECALL_MAX_CONVERSATIONS, or set it to the number of conversations to show.",
                    lead="To switch it on")

    needs_node = plugin.state != "found" or plugin.cli is None or cs.needs_node(plugin.cli)
    if node and on_path:
        report.say("node", f"found on this PATH at {node}")
    elif node:
        report.say("node", f"not on this PATH, but found at {node}, where Sill's hook also looks")
    elif needs_node:
        works = False
        report.say("node", "NOT FOUND on this PATH" + (", nor in " + " or ".join(fallback_dirs) if fallback_dirs else ""))
        report.mend("install Node.js (with Homebrew: brew install node), then start your client again.")
    else:
        report.say("node", "not found, and this command does not need it")
    if node:
        report.note("This is the PATH of this terminal. A client started from the Dock can give hooks "
                    "a shorter one" + ("; the hook then looks in " + " and ".join(fallback_dirs) + " as well."
                                       if fallback_dirs else "."))

    index = cs.index_path(env)
    state, why = cs.index_state(env)
    indexed: dict | None = {}
    if state == "ok":
        report.say("Index", f"found at {index}")
        indexed, unread_why = part("Index", lambda: indexed_by_harness(index), (None, "an error of the check's own"))
        if indexed is None:
            report.note(f"Its dates could not be read ({unread_why}); the search below says whether it works.")
        elif not indexed or not any(count for _latest, count in indexed.values()):
            works = False
            report.note("It holds no conversation yet.")
            if plugin.state == "found":
                report.mend(SYNC_COMMAND, lead="To fill it now")
    elif state == "none":
        works = False
        empty = " (a file is there with nothing in it)" if why == "empty" else ""
        report.say("Index", f"NONE at {index}{empty}. Sill's hook makes no search without one: the plugin's "
                            "search would make an empty one, and Sill leaves the index to the plugin's sync.")
        if plugin.state == "found":
            report.mend(f"{SYNC_COMMAND}   (or start a new Claude Code session: the plugin syncs when one starts)")
        else:
            report.note("The plugin makes it at its first sync, once it is installed and switched on.")
    else:
        works = False
        report.say("Index", f"CANNOT BE READ at {cs.one_line(index)} ({cs.why_words(why)}). Whether an index "
                            "is there is not known. Sill's hook makes no search, and says so.")
        report.mend(*_index_step(why))

    by_client = indexed is not None and any(name != "all" for name in indexed)
    for label, what, roots, named in (
            ("Claude Code", "transcript", [cs.claude_dir(env) / "projects", cs.claude_dir(env) / "transcripts"], None),
            ("Codex", "session", [cs.codex_dir(env) / "sessions"], lambda name: name.startswith("rollout-"))):
        def client_line(label=label, what=what, roots=roots, named=named):
            newest, count = newest_transcript([root for root in roots if root.is_dir()], named)
            on_disk = (f"newest {what} file on disk {_stamp(newest)} ({count} file{'s' if count != 1 else ''})"
                       if newest is not None else f"no {what} file on disk under {roots[0]}")
            if state != "ok":
                in_index = ""
            elif indexed is None:
                in_index = "; newest indexed exchange unknown"
            elif by_client:
                latest, rows = indexed.get(HARNESS[label]) or (None, 0)
                in_index = (f"; newest indexed exchange {_stamp(latest)} ({rows} indexed)" if rows
                            else "; nothing indexed for it")
            else:
                in_index = ""
            report.say(label, on_disk + in_index)
        part(label, client_line)
    if state == "ok" and indexed and not by_client:
        latest, rows = indexed.get("all") or (None, 0)
        if rows:
            report.say("Indexed", f"{rows} exchange{'s' if rows != 1 else ''} in all, the newest {_stamp(latest)}. "
                                  "This index does not say which client each came from, so no figure is given "
                                  "for Claude Code or for Codex.")

    def sync_line():
        log = cs.sync_log_path(env)
        synced = last_sync(log)
        if synced is None:
            report.say("Last sync", f"no log at {log} (the plugin writes it at its first background sync)")
            return
        read = f"the last {LOG_TAIL_BYTES // 1024} KiB of the log" if synced["cut"] else "the log"
        if synced["finished"] is not None:
            line = f"the last background sync to finish started {_stamp(synced['finished'])}"
            if synced["started"] and synced["started"] > synced["finished"]:
                line += f"; one started {_stamp(synced['started'])} has not reported finishing"
        elif synced["completed"]:
            line = f"a background sync has finished; {read} does not show when it started"
        elif synced["started"] is not None:
            line = f"one started {_stamp(synced['started'])} and has not reported finishing"
        elif synced["cut"]:
            line = f"none in {read}, which is all of it that is read; an earlier one may be further back"
        else:
            line = "the log records none"
        report.say("Last sync", f"{line} (log: {log})")
        if state == "none" and (synced["finished"] is not None or synced["completed"]):
            report.note("The log has a sync that finished, and there is no index at the path above. The "
                        "plugin may keep its index somewhere this terminal's settings do not point to.")
    part("Last sync", sync_line)

    if plugin.state in ("off", "disabled") or report.switched_off:
        report.say("Search", "not tried: the search is switched off")
    elif plugin.state != "found":
        report.say("Search", "not tried: there is no plugin command to ask")
    elif state == "none":
        report.say("Search", "not tried: there is no index to search, and a search would create an empty one")
    elif state != "ok":
        report.say("Search", "not tried: the index could not be read")
    elif needs_node and not node:
        report.say("Search", "not tried: the plugin's command cannot start without node")
    else:
        def search_line():
            nonlocal works
            began = time.monotonic()
            outcome = cs.search(NONSENSE, limit=1, env=env, timeout=CHECK_SECONDS, run=run, plugin=plugin,
                                fallback_dirs=fallback_dirs, project=project)
            took = time.monotonic() - began
            waits = _hook_seconds(env)
            if outcome.fault:
                works = False
                report.say("Search", f"FAILED: {cs.fault_reason(outcome)} (after {took:.1f} s)")
                # The query was the nonsense phrase above. Only lines that are error messages are shown.
                words = plugin_words(outcome.stderr, str(cs.home_dir(env)))
                if words and show_plugin_errors:
                    report.note(f"The plugin's own words: {words}")
                elif words:
                    report.note("Run `sill conversations check` to see the plugin's own error message.")
                lead, steps = _search_steps(outcome, plugin)
                report.mend(*steps, lead=lead)
            elif outcome.skipped:
                works = False
                report.say("Search", f"not made ({outcome.skipped})")
            elif took > waits:
                works = False
                report.say("Search", f"a search for a nonsense phrase ran and was read, and took {took:.1f} s. "
                                     f"The hook waits {waits} s, so for the hook this search would not finish.")
                report.mend("run this check once more: the plugin's first search after an install loads its "
                            "model, and later ones are quicker. If it stays this slow, give the hook longer "
                            "with SILL_RECALL_CONVERSATION_SECONDS (docs/hooks.md).")
            else:
                report.say("Search", f"a search for a nonsense phrase ran and was read ({took:.1f} s; the hook "
                                     f"waits {waits} s)")
            if outcome.unread and not outcome.fault:
                report.note(f"{outcome.unread} of the results it printed did not have the shape Sill reads, "
                            "and would be left out.")
        part("Search", search_line)

    report.search_works = works
    return report, works and not report.hook_failed


def _cmd_check(args: argparse.Namespace) -> int:
    try:
        project = getattr(args, "project", None) or os.getcwd()
    except OSError:
        project = None
    try:
        report, works = build_report(project=project, show_plugin_errors=not args.no_plugin_errors)
    except Exception as error:      # build_report says what it can; this is for what it could not foresee
        print(f"sill conversations check: the check itself failed ({type(error).__name__}), so it can say "
              "nothing about conversation search. Report this to the Sill project.", file=sys.stderr)
        return BROKEN
    print("Conversation search: what Sill's prompt hook last met, and the episodic-memory plugin as this "
          "terminal finds it" + (f", for the project at {project}." if project else "."))
    print()
    print("\n".join(report.lines))
    print()
    if works:
        print("Conversation search works.")
        print("A conversation can be found once the plugin has synced after it. The plugin syncs when a "
              f"Claude Code session starts; to sync now: {SYNC_COMMAND}")
        return WORKS
    if report.hook_failed:
        if report.search_works:
            print("From this terminal a search works. The hook's last search did not: see Hook, at the top.")
        else:
            print("Conversation search would not work now, and the hook's last search failed: see Hook, at "
                  "the top, and what is marked below it.")
        print("When that is dealt with, send a message in a new session and run this check again.")
        return BROKEN
    if report.plugin_state == "absent":
        print("Conversation search is not installed. Sill recalls from its own memories alone until it is.")
        return NOT_IN_USE
    if report.plugin_state in ("off", "disabled") or report.switched_off:
        print("Conversation search is switched off.")
        return NOT_IN_USE
    if report.plugin_state == "elsewhere":
        print("Conversation search is installed for another project only, and is not used from here.")
        return NOT_IN_USE
    print("Conversation search would not work now. Mend what is marked above, then run this check again.")
    return BROKEN


_NO_SYNC = {
    "off": f"conversation search is switched off by {cs.SETTING} in this environment",
    "disabled": "the episodic-memory plugin is installed and switched off in Claude Code",
    "elsewhere": "the episodic-memory plugin is installed for another project only",
    "unreadable": "Claude Code's record of the plugin could not be read for certain",
    "absent": "the episodic-memory plugin is not installed",
    "gone": "the episodic-memory plugin's command is not where it is recorded or named",
}


def _cmd_sync(args: argparse.Namespace) -> int:
    env = os.environ
    try:
        project = getattr(args, "project", None) or os.getcwd()
    except OSError:
        project = None
    plugin = cs.find_plugin(env, project)
    if plugin.state != "found" or plugin.cli is None:
        print(f"sill conversations sync: {_NO_SYNC.get(plugin.state, 'the plugin was not found')}, so there is "
              f"no sync to run. Run `{cs.CHECK_COMMAND}` to see why and what to do.", file=sys.stderr)
        return 1
    node = None
    if cs.needs_node(plugin.cli):
        node, on_path = cs.find_node(env)
        if node is None:
            print(f"sill conversations sync: `node` was not found. Run `{cs.CHECK_COMMAND}` to see what to do.",
                  file=sys.stderr)
            return 1
        node = None if on_path else node
    child = cs.child_env(env, node)
    if args.summaries:
        child.pop("EPISODIC_MEMORY_SKIP_SUMMARIES", None)      # asked for: a setting that skips them does not win
    else:
        child["EPISODIC_MEMORY_SKIP_SUMMARIES"] = "1"
    try:
        return subprocess.run([str(plugin.cli), "sync"], env=child).returncode
    except OSError as error:
        print(f"sill conversations sync: the plugin's command could not be started ({type(error).__name__}). "
              f"Run `{cs.CHECK_COMMAND}` to see why.", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sill conversations",
        description="Search over whole past conversations, through the separate episodic-memory plugin "
                    f"(see {DOC}).",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True, metavar="<subcommand>")
    project_help = ("The project folder to look from: Claude Code can record the plugin, or switch it off, "
                    "for one project. Default: the folder this is run in.")
    check = sub.add_parser(
        "check",
        help="Say whether conversation search can work here and what the prompt hook last met, and how to "
             "mend what is wrong. It checks search results against small summary files and prints neither. "
             "Exits 0 only if a search would work, inside the time the hook allows, "
             "and the hook's last one did not fail; 1 if something is wrong; 2 if the plugin is not "
             "installed, is installed for another project only, or the search is switched off.")
    check.add_argument("--project", metavar="DIR", help=project_help)
    check.add_argument("--no-plugin-errors", action="store_true",
                       help="Leave the plugin's own error messages out of the report. They can contain private text.")
    check.set_defaults(func=_cmd_check)
    sync = sub.add_parser(
        "sync",
        help="Run the plugin's sync now, so that what was said today can be found today.")
    sync.add_argument("--summaries", action="store_true",
                      help="Let the plugin write its summaries too (this asks a model; search does not need them).")
    sync.add_argument("--project", metavar="DIR", help=project_help)
    sync.set_defaults(func=_cmd_sync)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        if stop.code in (0, None):
            raise
        return 64  # EX_USAGE, matching sill_cli.py's convention
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
