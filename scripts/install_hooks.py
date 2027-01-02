"""Render selected-instance hook wiring while preserving unrelated commands."""
import argparse
import copy
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import errno
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tempfile

INSTANCE = "SILL_INSTANCE_ENV_FILE"
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")

# Said wherever a Codex hook file is written or checked: at the write, in the
# installer's closing lines, by verify.sh, and in the README and client guide.
CODEX_TRUST_STEP = "Open Codex, type /hooks and trust the Sill hooks (in the desktop app: Review hooks, or Settings > Hooks)."
CODEX_TRUST = "Codex runs a new or changed hook only after you approve it. " + CODEX_TRUST_STEP
CODEX_PROJECT_TRUST = ("For a project, trust the project in Codex first: until then Codex does not load "
                       "its hooks at all.")
# What main() answers with under --first-wiring (install.sh's call), so that the
# installer knows what to say next. Without that flag it answers 3 for a file it
# could not use and 0 otherwise, as upgrade.sh expects.
#   3  this file holds none of Sill's hooks after the call: it could not be read
#      or written, it says "hooks": false, or it is a project's file that leads
#      out of the project. The message has named the file, and nothing in it
#      was changed.
#   4  the hooks are in the file, and the file itself switches every hook off.
UNREADABLE_EXIT = 3
SWITCHED_OFF_EXIT = 4
# Keys that may be named in a message. Any other key in a person's settings is
# theirs, and is pointed to by its line instead.
_KNOWN_KEYS = {"hooks", "description", "disableAllHooks", "PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop",
               "SessionStart", "matcher", "type", "command", "timeout", "statusMessage"}


class Unreadable(Exception):
    """A settings file that exists and that Sill will not guess its way through."""


class Unwritable(Exception):
    """A hook file that could not be written. The file is as it was."""


class Uncarried(Unreadable, ValueError):
    """One of Sill's own commands holds a setting that cannot be written back as a shell command (a NUL).

    A ValueError as it always was, for whoever calls refresh(), and an
    Unreadable so that main() says it in a sentence and the install goes on.
    """


class LeadsOut(Unwritable):
    """A project's hook file that is a link to somewhere outside the project. It was not followed."""


class Changed(Unwritable):
    """The file was saved by something else between Sill's reading of it and its writing."""


class _Repeated(ValueError):
    """The same key twice in one JSON object."""


def _why(exc):
    if exc.errno == errno.ELOOP:
        return "it is a link that leads back to itself"
    return exc.strerror or type(exc).__name__


def read_file(path):
    """The text of a file, or None when there is no such file. Raises Unreadable.

    The file is opened without waiting and read only when it is an ordinary
    file. A named pipe standing where a settings file should be would
    otherwise hold the installer, and verify.sh, until someone wrote to it.
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Unreadable(f"{path} could not be read ({_why(exc)}).") from None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            raise Unreadable(f"{path} is not an ordinary file, so Sill did not read it.")
        with os.fdopen(descriptor, "rb") as stream:
            body = stream.read()
    except OSError as exc:
        raise Unreadable(f"{path} could not be read ({_why(exc)}).") from None
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        raise Unreadable(f"{path} is not text that Sill can read (it is not UTF-8).") from None


def _unrepeated(pairs):
    found = {}
    for key, value in pairs:
        if key in found:
            raise _Repeated(key)
        found[key] = value
    return found


def _repeated_line(text):
    """The line on which a key repeats an earlier key of its own object, or None."""
    stack, line, at = [], 1, 0
    try:
        while at < len(text):
            char = text[at]
            if char == "\n":
                line += 1
            elif char == "{":
                stack.append([set(), True])        # the keys seen, and whether a key comes next
            elif char == "[":
                stack.append(None)
            elif char in "}]":
                stack.pop()
            elif char == "," and stack and stack[-1]:
                stack[-1][1] = True
            elif char == '"':
                end = at + 1
                while text[end] != '"':
                    end += 2 if text[end] == "\\" else 1
                if stack and stack[-1] and stack[-1][1]:
                    key = json.loads(text[at:end + 1])
                    if key in stack[-1][0]:
                        return line
                    stack[-1][0].add(key)
                    stack[-1][1] = False
                at = end
            at += 1
    except (IndexError, ValueError):
        pass
    return None


def read_settings(dst, *, for_write=False):
    """Return a settings file's text (None when there is no file) and the JSON object in it.

    A file that is not strict JSON (a comment, a trailing comma), that has the
    same key twice in one object, or whose hooks are not in the shape both
    clients document, raises Unreadable with the file and, where there is one,
    the line. The message repeats nothing from the file except a key that is
    Sill's own to name.
    """
    text = read_file(dst)
    if text is None or not text.strip():
        return text, {}

    def number(token):
        # Compare the value in the file with what json.dumps would put back.
        # Comparing two floats here would miss rounding and underflow alike.
        value = float(token)
        try:
            if Decimal(token) == Decimal(json.dumps(value, allow_nan=False)):
                return value
        except (InvalidOperation, ValueError):
            pass
        raise Unwritable(f"{dst} holds a number Sill cannot write back without changing its value.")

    try:
        reader = number if for_write else float
        data = json.loads(text, object_pairs_hook=_unrepeated, parse_float=reader, parse_constant=reader)
    except json.JSONDecodeError as exc:
        raise Unreadable(f"{dst} is not valid JSON: line {exc.lineno}, column {exc.colno} ({exc.msg}).") from None
    except _Repeated as exc:
        # json keeps the last of two such keys and drops the first without a word. Written
        # back, the file would have lost whatever the first one held.
        key, line = exc.args[0], _repeated_line(text)
        where = ", ".join(part for part in (f'"{key}"' if key in _KNOWN_KEYS else "", f"line {line}" if line else "") if part)
        raise Unreadable(f"{dst} has the same key twice in one object{f' ({where})' if where else ''}, "
                         "so it can be read two ways.") from None
    except RecursionError:
        raise Unreadable(f"{dst} is nested too deeply to read.") from None
    except ValueError:                      # a number with more digits than Python will convert
        raise Unreadable(f"{dst} holds a number too long for Sill to read.") from None
    if not isinstance(data, dict):
        raise Unreadable(f"{dst} does not hold a JSON object.")
    hooks = data.get("hooks", {})
    if hooks is False:
        return text, data
    if not isinstance(hooks, dict):
        raise Unreadable(f'{dst} has a "hooks" entry that is not an object.')
    for event, entries in hooks.items():
        well_formed = isinstance(entries, list) and all(
            isinstance(entry, dict) and isinstance(entry.get("hooks", []), list)
            and all(isinstance(hook, dict) and isinstance(hook.get("command", ""), str)
                    for hook in entry.get("hooks", []))
            for entry in entries)
        if not well_formed:
            under = f'under "{event}"' if event in _KNOWN_KEYS else "under one of its events"
            raise Unreadable(f"{dst} has hooks {under} that are not in the shape Sill reads.")
    return text, data


def load_settings(dst):
    """read_settings(), with "" for the text of a file that is not there."""
    text, data = read_settings(dst)
    return text or "", data


# --- reading a hook command, without running any of it ------------------------------------------

def shell_words(command, home):
    """Split a command into the words /bin/sh would hand to a program, to read them.

    Returns the words and whether the command is one simple command. Each word
    is its text and whether that text is known: it is not when the word holds
    something only a shell can work out (a variable other than HOME, a command
    in $( ) or backquotes, a wildcard, ~name). `~` and `$HOME` become `home`
    where a shell would put it: `~` at the start of a word or straight after
    the `=` of an assignment that stands before the command, `$HOME` anywhere
    outside single quotes. Raises ValueError when a quote is left open.
    """
    words, simple = [], True
    text, known, begun = [], True, False
    at, size = 0, len(command)

    def close():
        nonlocal text, known, begun
        if begun:
            words.append(("".join(text), known))
        text, known, begun = [], True, False

    def variable(at):
        """The value of the variable that starts at command[at] == "$", where it ends, and whether it is known."""
        name = re.match(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))", command[at:])
        if name and (name.group(1) or name.group(2)) == "HOME":
            return home, at + name.end(), True
        if name:
            return name.group(0), at + name.end(), False
        return "$", at + 1, at + 1 >= size or command[at + 1] in " \t\n\"'"       # a lone "$" is itself

    while at < size:
        char = command[at]
        if char in " \t\n":
            simple = simple and char != "\n"
            close()
            at += 1
        elif char == "'":
            end = command.find("'", at + 1)
            if end < 0:
                raise ValueError("a single quote is not closed")
            text.append(command[at + 1:end])
            begun, at = True, end + 1
        elif char == '"':
            begun, at = True, at + 1
            while True:
                if at >= size:
                    raise ValueError("a double quote is not closed")
                char = command[at]
                if char == '"':
                    at += 1
                    break
                if char == "\\" and at + 1 < size and command[at + 1] in '$`"\\\n':
                    text.append("" if command[at + 1] == "\n" else command[at + 1])
                    at += 2
                elif char == "$":
                    value, at, sure = variable(at)
                    text.append(value)
                    known = known and sure
                else:
                    known = known and char != "`"
                    text.append(char)
                    at += 1
        elif char == "\\":
            if at + 1 >= size:
                raise ValueError("it ends with a backslash")
            if command[at + 1] != "\n":
                text.append(command[at + 1])
                begun = True
            at += 2
        elif char == "$":
            value, at, sure = variable(at)
            # Unquoted, sh would split the value at any space in it, and zsh would not.
            known = known and sure and not (value is home and re.search(r"\s", home))
            text.append(value)
            begun = True
        elif char in ";&|<>()":
            simple = False
            close()
            at += 1
        elif char == "#" and not begun:
            end = command.find("\n", at)
            at = size if end < 0 else end
        elif char == "~" and (not begun or (_ASSIGNMENT.fullmatch("".join(text)) and known
                                            and all(_ASSIGNMENT.match(word) for word, _ in words))):
            rest = command[at + 1:at + 2]
            if rest in ("", "/", " ", "\t", "\n"):
                text.append(home)
            else:
                text.append("~")
                known = False
            begun, at = True, at + 1
        else:
            known = known and char not in "`*?["
            text.append(char)
            begun, at = True, at + 1
    close()
    return words, simple


@dataclass
class Reading:
    """What a hook command says about one of Sill's hook scripts.

    kind is one of:
      ours        the form Sill writes (an interpreter and the script, with or
                  without settings in front), and the script is this checkout's
      elsewhere   the same form, naming a Sill hook script in some other folder
      reshaped    it names one of Sill's hook scripts in some other form, so
                  what it does with the script is not Sill's to say
      unreadable  it names one, and cannot be split into words at all
    """
    name: str                   # the script, e.g. spontaneous-recall.py
    kind: str
    interpreter: str = ""       # the word in front of the script, with ~ and $HOME filled in
    script: str = ""
    instance: str = ""          # the settings file it names, or ""
    unknown: tuple = ()         # which of those three only a shell could work out
    problem: str = ""           # for unreadable: what is wrong with it


def _named_script(command, names):
    """The Sill hook script a command names: <plugin or sill-plugin>/hooks/<one of the template's scripts>."""
    found = re.search(r"(?<![\w.-])(?:plugin|sill-plugin)/hooks/(" + "|".join(re.escape(name) for name in sorted(names))
                      + r")(?![\w.-])", command)
    return found.group(1) if found else None


def _same_file(one, other):
    try:
        return os.path.normpath(one) == os.path.normpath(other) or os.path.samefile(one, other)
    except (OSError, ValueError):
        return False


def read_command(command, names, plugin, home=None):
    """Read a hook command for what it says of a Sill hook script: a Reading, or None when it names none.

    Nothing in the command is run. `plugin` is this checkout's plugin folder.
    """
    name = _named_script(command, names)
    if name is None:
        return None
    home = home if home is not None else os.environ.get("HOME") or str(Path.home())
    if "\0" in command:
        return Reading(name, "unreadable", problem="it holds a character that no shell command can hold")
    try:
        words, simple = shell_words(command, home)
    except ValueError as exc:
        return Reading(name, "unreadable", problem=str(exc))
    if not simple:
        return Reading(name, "reshaped")
    # Settings in front of the command: `NAME=value` as the shell takes them, then any
    # number of `env [-u NAME]... [NAME=value]...` layers. docs/hooks.md tells people to
    # put a hook's settings there, and the installed command opens with `env` itself.
    instance, sure, at, in_env, assigned = "", True, 0, False, False
    while at < len(words):
        word, known = words[at]
        if known and word == "env":
            in_env, assigned = True, False
        elif known and in_env and not assigned and word == "-u" and at + 1 < len(words):
            at += 1
            if words[at][0] == INSTANCE:
                instance, sure = "", True
        elif _ASSIGNMENT.match(word):
            assigned = True
            if word.startswith(INSTANCE + "="):
                instance, sure = word.split("=", 1)[1], known
        else:
            break
        at += 1
    rest = words[at:]
    if len(rest) != 2 or not rest[1][1] or Path(rest[1][0]).name != name:
        return Reading(name, "reshaped")
    (interpreter, interpreter_known), (script, _) = rest
    unknown = tuple(part for part, known in (("interpreter", interpreter_known), ("instance", sure)) if not known)
    reading = Reading(name, "elsewhere", interpreter, script, instance, unknown)
    if _same_file(script, Path(plugin) / "hooks" / name):
        reading.kind = "ours"
    elif _named_script(script, names) != name:
        reading.kind = "reshaped"
    return reading


def template_names(template):
    """The script names the template wires, e.g. spontaneous-recall.py."""
    data = json.loads(Path(template).read_text())
    return {Path(hook["command"].split("/")[-1]).name
            for entries in data["hooks"].values() for entry in entries for hook in entry["hooks"]}


def render(template, plugin, python, env_file):
    data = json.loads(template.read_text())
    for entries in data["hooks"].values():
        for entry in entries:
            for hook in entry["hooks"]:
                prefix = "{{SILL_PYTHON}} {{SILL_PLUGIN_DIR}}/"
                command = hook["command"]
                if not command.startswith(prefix):
                    raise ValueError("Unsupported hook template command")
                hook["command"] = shlex.join(["env", f"SILL_INSTANCE_ENV_FILE={env_file}", python, str(plugin / command[len(prefix):])])
    return data


def own_settings(command):
    """Return original assignment text, the effective instance file and the remaining words.

    docs/hooks.md tells people to set a hook's options by putting them in front
    of its command: `env SILL_RECALL_QUIET=1 <the command>`. The installed
    command opens with `env` itself, so both layers are read as one list.
    """
    # Use shlex.split's rules for recognition, but keep the source spelling of
    # each setting. Requoting a parsed "$HOME" would turn it into a literal.
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    settings, instance = [], None
    end = 0
    for word in lexer:
        start, end = end, lexer.instream.tell()
        if word == "env":
            continue
        if start == 0 or not _ASSIGNMENT.match(word):
            return settings, instance, [word, *lexer]
        if word.startswith(INSTANCE + "="):
            instance = word.split("=", 1)[1]
        else:
            # shlex consumes one separator after a word unless it reached EOF.
            # Strip only that separator, preserving even an escaped final space.
            stop = end if lexer.state is None else end - 1
            settings.append(command[start:stop].lstrip(lexer.whitespace))
    return settings, instance, []


def shell_parses(command):
    # Keep settings (possibly credentials) out of argv and diagnostics. A NUL
    # can pass through stdin but cannot be part of the host's sh -c argument.
    return "\0" not in command and subprocess.run(
        ["/bin/sh", "-n"], input=command, text=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0


def whole_settings(own, rest, script):
    # shlex can split a shell word such as A=$(date +%s) in the middle.
    if len(rest) < 2 or Path(rest[1]).name != Path(script).name:
        return False
    # Also keep an unquoted separator like the semicolon in A=1; from
    # turning the interpreter invocation into a separate command.
    lexer = shlex.shlex(" ".join(own), posix=True, punctuation_chars=";&|<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    return len(list(lexer)) == len(own)


def checked_command(command):
    if shell_parses(command):
        return command
    # Fall back to the old installer's literal quoting of the words it read.
    quoted = shlex.join(shlex.split(command))
    if not shell_parses(quoted):
        # Nothing of the command is repeated: a setting's value may be a credential.
        raise Uncarried("Cannot write an invalid hook command")
    return quoted


def keep_settings(rendered, current, plugin, python, env_file, names):
    """Carry the settings in front of each installed Sill command over to its refreshed command.

    A refresh used to write the plain command back, so `--force-hooks` removed
    them, and without it they made the command count as edited at every upgrade.
    A command that already runs this interpreter on this instance is kept exactly
    as it is written. Returns the names of the scripts whose settings were carried.
    """
    found = {}
    for entries in current.get("hooks", {}).values():
        for entry in entries:
            for hook in entry.get("hooks", []):
                command = hook.get("command", "")
                if not managed(command, plugin, names):
                    continue
                own, instance, rest = own_settings(command)
                name = next(Path(word).name for word in shlex.split(command) if Path(word).name in names)
                if own:
                    found.setdefault(name, (own, instance, rest, command))
    for entries in rendered["hooks"].values():
        for entry in entries:
            for hook in entry["hooks"]:
                command = hook["command"]
                script = shlex.split(command)[-1]
                if Path(script).name in found:
                    own, instance, rest, command = found[Path(script).name]
                    if instance != env_file or rest != [python, script]:
                        settings = " ".join(own)
                        if not whole_settings(own, rest, script):
                            settings = shlex.join(shlex.split(settings))
                        installed = shlex.join([f"{INSTANCE}={env_file}", python, script])
                        command = f"env {settings} {installed}"
                hook["command"] = checked_command(command)
    return sorted(found)


def managed(command, plugin, names):
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    roots = {plugin.resolve(), Path.home() / ".claude/plugins/local/sill-plugin"}
    return any(Path(word).name in names and any(Path(word) == root / "hooks" / Path(word).name for root in roots) for word in words)


def review_changes(current, rendered, plugin, names):
    """Describe only known template hooks; never serialize operator values.

    Command arguments, environment assignments, matchers, and arbitrary hook
    metadata can all contain credentials. Compare them internally, but show
    only the template's trusted script/event names and the replacement action.
    """
    def records(data, name):
        return [(event, {key: value for key, value in entry.items() if key != "hooks"}, hook)
                for event, entries in data.get("hooks", {}).items()
                for entry in entries for hook in entry.get("hooks", [])
                if managed(hook.get("command", ""), plugin, {name})]

    print("Sill-managed diff (command arguments and setting values omitted):")
    changed = False
    for name in sorted(names):
        before, after = records(current, name), records(rendered, name)
        if before == after:
            continue
        # Event names come solely from our rendered template, never settings.
        events = ", ".join(sorted({event for event, _, _ in after}))
        action = "Refresh" if before else "Add"
        print(f"  {action} {events}: {name} using the current template and selected-instance handoff.")
        changed = True
    if not changed:
        print("  Normalize managed hook order/grouping to the current template.")


def _keeps_everything(before, after):
    """True when `after` holds all that `before` held: every key, and under each event every group, in its order."""
    if any(key not in after or (key != "hooks" and after[key] != value) for key, value in before.items()):
        return False
    return all(after["hooks"].get(event, [])[:len(entries)] == entries
               for event, entries in before.get("hooks", {}).items())


def leads_out(dst, project):
    """Where a project's hook file really is, when that is outside the project folder; else None."""
    real, root = Path(os.path.realpath(dst)), Path(os.path.realpath(project))
    return None if real == root or root in real.parents else real


def shared_home_file(dst, codex):
    """Why a project write would also wire home hooks, or an empty string.

    Resolve both ends even for a dangling link. For existing files also
    compare their identities, since two hard links have different paths.
    """
    home = codex_home() / "hooks.json" if codex else Path.home() / ".claude/settings.json"
    if os.path.realpath(dst) != os.path.realpath(home) and not _same_file(dst, home):
        return ""
    address = f" ({home})" if dst != home else ""
    return (f"{dst} is the same file used for home hooks{address}. Changes there apply in every project. "
            "Use separate files to wire just this project.")


def refresh(template, dst, plugin, python, env_file, *, codex=False, dry=False, force=False, first_wiring=False,
            project=None):
    """Bring one hook file up to the template and return what happened to it.

    written, current (nothing to do), held (Sill's own earlier entries differ and
    were left), foreign (the file holds commands that name Sill's hook scripts
    and are not this checkout's, so nothing was added beside them), off (the
    file says hooks: false) or dry. Raises Unreadable.

    first_wiring is the installer's call. There a Codex file that holds none of
    Sill's hooks gets them added, since that changes nothing already in it, and
    the lines printed do not name upgrade.sh's --force-hooks. A file of either
    client that holds none of them is not called stale.

    project is the folder a project's hook file belongs to. Such a file is
    never written through a link that leads out of that folder (LeadsOut): a
    link to the home hook file would wire every project, not the one asked for.
    A home file, which has no project, is written through a link wherever it
    leads, so that a file kept in a dotfiles folder stays there.

    Raises Unwritable when the file cannot be written; nothing was changed.
    """
    if project is not None:
        outside = leads_out(dst, project)
        if outside is not None:
            raise LeadsOut(f"{dst} leads out of the project through a link, to {outside}. "
                           "Sill writes a project's hooks inside that project only, so it wrote nothing there.")
        shared = shared_home_file(dst, codex)
        if shared:
            raise Unwritable(shared)
    rendered = render(template, plugin, python, env_file)
    read_text, current = read_settings(dst, for_write=True)
    current_text = read_text or ""
    if current.get("hooks") is False:
        print(f"{dst}: hooks=false; leaving disabled")
        if first_wiring:
            print(f'NOT WIRED: {dst} has "hooks": false, so Sill left it alone. Remove that entry to let Sill add its hooks.')
        return "off"
    names = {Path(shlex.split(hook["command"])[-1]).name for entries in rendered["hooks"].values() for entry in entries for hook in entry["hooks"]}
    # Raises Uncarried for a setting in front of one of Sill's commands that no shell command can hold.
    carried = keep_settings(rendered, current, plugin, python, env_file, names)
    result = copy.deepcopy(current)
    result.setdefault("hooks", {})
    for event, entries in list(result["hooks"].items()):
        kept = []
        for entry in entries:
            other = [h for h in entry.get("hooks", []) if not managed(h.get("command", ""), plugin, names)]
            if other:
                kept.append({**entry, "hooks": other})
            elif not entry.get("hooks"):
                kept.append(entry)
        result["hooks"][event] = kept
    for event, entries in rendered["hooks"].items():
        result["hooks"].setdefault(event, []).extend(entries)
    if current == result:
        print(f"{dst} already up to date; nothing to do")
        warn_if_switched_off(dst, result, codex)
        return "current"
    output = json.dumps(result, indent=2) + "\n"
    # Existing Codex file needs the historic diff/force gate. For Claude,
    # gate hand-edited Sill entries but update plain legacy commands safely.
    expected = {}
    for event, entries in rendered["hooks"].items():
        for entry in entries:
            for hook in entry["hooks"]:
                expected[Path(shlex.split(hook["command"])[-1]).name] = (event, {k: v for k, v in entry.items() if k != "hooks"}, {k: v for k, v in hook.items() if k != "command"})
    edited = False
    earlier = False     # the file already holds a command that names one of Sill's hook scripts
    foreign = False     # one that Sill cannot call its own earlier hook: another checkout's, or in another form
    beside = False      # one that a write leaves where it is, with this version's hooks added beside it
    for event, entries in current.get("hooks", {}).items():
        for entry in entries:
            for hook in entry.get("hooks", []):
                command = hook.get("command", "")
                reading = read_command(command, names, plugin)
                if managed(command, plugin, names):
                    earlier = True
                    # In some form Sill does not write (it may only test that the script is there).
                    foreign = foreign or (reading is not None and reading.kind in ("reshaped", "unreadable"))
                    words = shlex.split(command)
                    # Settings in front of the command are not an edit: they are kept. Another
                    # instance, another interpreter or anything after the script still is.
                    _, instance, rest = own_settings(command)
                    plain = len(rest) == 2 and Path(rest[1]).name in names and (
                        (instance is None and rest[0] in {python, "python3"})
                        or (instance == env_file and rest[0] == python))
                    name = next(Path(word).name for word in words if Path(word).name in names)
                    shape = (event, {k: v for k, v in entry.items() if k != "hooks"}, {k: v for k, v in hook.items() if k != "command"})
                    if not plain or shape != expected[name]:
                        edited = True
                elif reading is not None:
                    # From a checkout that has since moved, or not a shell command at all. Sill cannot
                    # say these are its earlier hooks, and no write replaces them: a second set beside
                    # them could run a hook twice.
                    earlier = foreign = beside = True
    # Adding to a file that holds none of Sill's hooks changes nothing already in it. For
    # Codex that is what lets the installer write without --force-hooks. For Claude Code,
    # whose file is written either way, it is only what gets said: nearly everyone who
    # uses Claude Code has a settings.json, and nothing in theirs is stale.
    adding = first_wiring and not earlier
    held = bool(current_text) and (codex or edited) and not adding and not force
    if held and first_wiring and foreign:
        # No list of what would change: for these commands Sill cannot say what a change would be.
        print(f"Leaving {dst} untouched: it holds commands that name Sill's hook scripts and are not the ones "
              "this version writes.")
        print(f"NOT UPDATED: Sill added nothing to {dst}, so that no hook would be in it twice.")
        return "foreign"
    if current_text and not adding:
        print(f"STALE: {dst} differs from the current template")
        review_changes(current, rendered, plugin, names)
    if held:
        if first_wiring:
            print(f"Leaving {dst} untouched: it already holds Sill hooks that differ from this version's.")
            print(f"NOT UPDATED: the Sill hooks in {dst} are the earlier ones.")
        elif beside:
            # upgrade.sh's call. --force-hooks replaces this checkout's own commands and no others.
            print(f"Leaving {dst} untouched. It holds commands that name Sill's hook scripts in another folder, "
                  "or that are not shell commands. --force-hooks would leave those where they are and add this "
                  "version's hooks beside them, so a hook could be in the file twice. Remove them by hand first.")
        else:
            print(f"Leaving {dst} untouched; use --force-hooks to apply the diff")
            if carried:
                print("  --force-hooks keeps the settings in front of: " + ", ".join(carried))
        return "foreign" if beside else "held"
    if dry:
        print(f"DRY: would refresh {dst}")
        return "dry"
    target = write_through(dst, output, read_text)
    print(f"Wrote {dst}")
    if target != dst:
        print(f"  It is a link to {target}. The link was kept, and that file now holds the hooks.")
    if adding and (any(key != "hooks" for key in current) or any(current.get("hooks", {}).values())):
        # The file held something of its owner's. Said of the file as it now is on disk, and only when it is so.
        try:
            kept = _keeps_everything(current, json.loads(target.read_text()))
        except (OSError, ValueError):
            kept = False
        if kept:
            print("  Sill's hooks were added to it. What that file already held is still there, unchanged.")
    if beside:
        print(f"  {dst} also holds commands that name Sill's hook scripts in another folder, or that are not shell "
              "commands. They were left as they are, so a hook may now be in that file twice. Remove them by hand "
              "if that copy of Sill is no longer in use.")
    if carried:
        # Names of our own scripts only: a setting's value can be a credential.
        print("Kept the settings in front of: " + ", ".join(carried))
    if codex:
        print(CODEX_TRUST)
        if is_project_file(dst):
            print(CODEX_PROJECT_TRUST)
    warn_if_switched_off(dst, result, codex)
    return "written"


def write_through(dst, output, before=None):
    """Put output in dst in one step, and return the file that was written.

    A hook file kept as a link (into a dotfiles folder, say) stays a link: the
    file it points to gets the new contents, where replacing dst itself would
    leave a plain file beside a copy that never got the hooks. refresh() has
    already refused a project's file that leads out of its project.

    `before` is the text the caller read from the file, None when there was no
    file. If the file no longer holds that text, something else has saved it
    in the meantime, and writing would discard what it saved. A file marked
    read-only is not written either: renaming a new file over it would work,
    and would be a way round what the mark says.

    Raises Unwritable, naming the file, when any step fails or is refused; the
    file is then as it was.
    """
    target = dst
    try:
        if dst.is_symlink():
            target = dst.resolve()
        named = f"{dst}, a link to {target}," if target != dst else str(dst)
        if target.exists() and not os.access(target, os.W_OK):
            raise Unwritable(f"{named} could not be written (the file is marked read-only).")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".sill-hooks-", dir=target.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(output)
            if target.exists():
                os.chmod(temp, target.stat().st_mode & 0o777)
            try:
                now = read_file(target)
            except Unreadable:
                now = object()
            if now != before:
                raise Changed(f"{named} was changed by something else while Sill was working on it, "
                              "so Sill did not write it.")
            os.replace(temp, target)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
    except RuntimeError:                        # Path.resolve(), before Python 3.13, on a link that leads back to itself
        raise Unwritable(f"{dst} could not be written (it is a link that leads back to itself).") from None
    except OSError as exc:
        named = f"{dst}, a link to {target}," if target != dst else str(dst)
        raise Unwritable(f"{named} could not be written ({_why(exc)}).") from None
    return target


def codex_home():
    """Where Codex keeps hooks.json and config.toml: $CODEX_HOME, else ~/.codex."""
    chosen = os.environ.get("CODEX_HOME")
    return Path(chosen).expanduser().absolute() if chosen else Path.home() / ".codex"


def is_project_file(dst):
    """True for <project>/.codex/hooks.json, false for the one in Codex's own directory."""
    try:
        return Path(dst).parent.resolve() != codex_home().resolve()
    except (OSError, RuntimeError):
        return True


def warn_if_switched_off(dst, data, codex):
    # Claude Code's switch is in the settings file itself. Codex's is in
    # config.toml, which check_hooks.py reads for the closing lines and verify.sh.
    if not codex and data.get("disableAllHooks") is True:
        print(f'WARNING: {dst} has "disableAllHooks": true, so Claude Code runs none of the hooks in it. '
              "Set it to false or remove it to let them run.")
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("template", "destination", "plugin", "python", "env_file"):
        parser.add_argument(name)
    parser.add_argument("--codex", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--first-wiring", action="store_true",
                        help="install.sh's call: add to a Codex file that holds none of Sill's hooks")
    parser.add_argument("--project", help="the project folder this hook file belongs to; a link out of it is not followed")
    parser.add_argument("--report", help="append one line saying what happened to the destination")
    args = parser.parse_args()
    dst = Path(args.destination)
    detail = ""
    try:
        outcome = refresh(Path(args.template), dst, Path(args.plugin), args.python,
                          str(Path(args.env_file).resolve()), codex=args.codex, dry=args.dry_run,
                          force=args.force, first_wiring=args.first_wiring,
                          project=Path(args.project) if args.project else None)
    except Uncarried:
        outcome = "unreadable"
        detail = (f"{dst} holds one of Sill's hook commands with a setting in front that cannot be written back "
                  "as a shell command.")
        print(f"NOT WIRED: {detail} Nothing in it was changed.")
    except Unreadable as exc:
        outcome, detail = "unreadable", str(exc)
        print(f"NOT WIRED: {exc} Nothing in it was changed.")
    except LeadsOut as exc:
        outcome, detail = "outside", str(exc)
        print(f"NOT WRITTEN: {exc}")
    except Unwritable as exc:
        outcome, detail = "changed" if isinstance(exc, Changed) else "unwritable", str(exc)
        print(f"NOT WIRED: {exc} Nothing was changed.")
    if outcome in ("written", "current") and not args.codex:
        # Read again from the file, so that what the installer does next rests on what is there.
        try:
            if read_settings(dst)[1].get("disableAllHooks") is True:
                outcome = outcome + "-off"
        except Unreadable:
            pass
    if args.report:
        try:
            with open(args.report, "a") as stream:
                stream.write("\t".join([outcome, "codex" if args.codex else "claude-code",
                                        "project" if args.project else "home", str(dst),
                                        " ".join(detail.split())]) + "\n")
        except OSError:
            pass                            # the closing lines then read the files alone
    if outcome in ("unreadable", "unwritable", "changed", "outside") or (args.first_wiring and outcome == "off"):
        raise SystemExit(UNREADABLE_EXIT)
    if args.first_wiring and outcome.endswith("-off"):
        raise SystemExit(SWITCHED_OFF_EXIT)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:                # never a traceback in front of the person an install is for
        if os.environ.get("SILL_HOOK_CHECK_DEBUG"):
            raise
        print(f"NOT WIRED: Sill stopped on an error of its own while working on a hook file ({type(exc).__name__}). "
              "Look at that file before running this again. Set SILL_HOOK_CHECK_DEBUG=1 to see where it stopped.")
        raise SystemExit(UNREADABLE_EXIT)
