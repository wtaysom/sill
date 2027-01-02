#!/usr/bin/env python3
"""
identity_card — the file an instance reads to learn its own name, engine,
and charter, and what to call the person it works with, before anyone asks
it to think about anything.

The motivating failure this exists to prevent: a persistent agent that did
not know its own model, had no name, and was handed unbounded reflection.
`sill identity show|init|set` reads and writes one JSON file,
$SILL_STATE_DIR/identity.json (default $XDG_STATE_HOME/sill/identity.json,
else ~/.local/state/sill/identity.json — deliberately never /tmp; see
default_state_dir() below and backend/beat_worker.py's
default_state_path(), the same shape one level up: a directory here, a
full rotation-state file path there).

Design point worth stating precisely, because it drives every choice below:
`name: null` means *not yet christened* — an explicit value this file can
hold, not the absence of one. `show` on a missing or corrupt file must
report that state in plain words and exit 0. Never a traceback: this file
is read by an agent trying to orient, and a stack trace there is the
opposite of orientation. See docs/identity.md for the full field reference.

A session does not have to run a command to learn this. The prompt hook
(plugin/hooks/spontaneous-recall.py) calls session_identity() below and makes
the [IDENTITY] line it gives the first line of what the assistant is told. The
hook and the command find the card through the same identity_path(). So do the
two checks that look for "<name> said" in what is written
(plugin/hooks/_identity.py): they ship no names and take the two from
session_names() below.

Usage:
    sill identity show                                   # or: python3 -m scripts.identity_card show
    sill identity init
    sill identity set --person Grace
    sill identity set --name Ada --charter path/to/charter.md
    sill identity set --engine claude --scope project --harnesses claude,codex
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Field order here is the file's on-disk key order (new_identity() builds
# the dict in this order, and every mutation below reuses that dict rather
# than rebuilding one, so the order is stable across init -> set -> set).
FIELDS = ("name", "person", "charter_path", "born_at", "engine", "scope", "harnesses", "christened_at")

# What session_line() will print of a name, of a path and of a reason.
NAME_CAP = 80
PATH_CAP = 400
REASON_CAP = 160


class IdentityCorrupt(Exception):
    """The identity file exists but cannot be read as a JSON object —
    malformed JSON, or valid JSON that isn't an object (a bare list, a
    string, a number). Raised by load(); every caller in this module
    catches it explicitly and reports plainly rather than letting it
    propagate as a traceback."""


class IdentityUnreadable(IdentityCorrupt):
    """Something stood in the way of reading the card: this account may not
    open it, or a folder on the way to it, or the system refused for another
    reason. Nothing is known about what the card holds, so it is not called
    corrupt and nobody is told to remove it.

    str() is the system's own reason ("Permission denied"), which is what the
    prompt hook's line gives. `said` is the whole of it for a command: what
    could not be read, why, and what is therefore not known.

    A subclass of IdentityCorrupt so that a caller with one thing to do for
    every card it cannot use needs one except clause. The commands look for
    this class first."""

    def __init__(self, what: str, why: str, unknown: str):
        super().__init__(why)
        self.said = f"could not read {what} ({why}), so {unknown}"


# ---------------------------------------------------------------------------
# State path resolution (never /tmp — see the module docstring)
# ---------------------------------------------------------------------------

def default_state_dir() -> Path:
    """Resolve the Sill state directory: SILL_STATE_DIR if set, else the XDG
    state dir. Deliberately never /tmp: the upstream lesson this guards
    against is a reboot silently clearing /tmp and, in the beat worker's
    rotation state, silencing a running instance for five days with no
    record it happened.
    """
    override = os.environ.get("SILL_STATE_DIR")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base / "sill"


def identity_path() -> Path:
    return default_state_dir() / "identity.json"


# ---------------------------------------------------------------------------
# Reading and writing the card
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_identity() -> dict[str, Any]:
    """A freshly-born identity record. name is explicitly None: 'not yet
    christened' is a value this file holds, not a key it's missing."""
    return {
        "name": None,
        "person": None,
        "charter_path": None,
        "born_at": _now_iso(),
        "engine": None,
        "scope": None,
        "harnesses": [],
        "christened_at": None,
    }


def load(path: Path) -> dict[str, Any]:
    """Read and parse the identity file. Raises IdentityCorrupt if the
    content isn't a valid JSON object, or an OSError subclass (missing,
    permission denied, a directory sitting where the file should be, ...)
    for anything that goes wrong just reading it. The commands and the
    prompt hook go through read_card() below, which turns every one of those
    into IdentityCorrupt or "no card"."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        # A ValueError, so it used to escape the (IdentityCorrupt, OSError) pair as a traceback.
        raise IdentityCorrupt("not UTF-8 text") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IdentityCorrupt(f"invalid JSON ({exc})") from exc
    except RecursionError as exc:
        raise IdentityCorrupt("invalid JSON (nested too deeply)") from exc
    except ValueError as exc:
        # Not a JSONDecodeError: Python refuses a number of more than 4,300 digits with
        # a plain ValueError. Its text goes on to advise a Python setting; that part is left off.
        raise IdentityCorrupt(f"invalid JSON ({str(exc).split(';')[0]})") from exc
    if not isinstance(data, dict):
        raise IdentityCorrupt(f"expected a JSON object, found {type(data).__name__}")
    return data


def _unreadable(path: Path, exc: OSError, *, reached: bool) -> IdentityUnreadable:
    """An OSError met while reading the card, as IdentityUnreadable.

    `reached` says whether the card itself was found. If it was, it is the card
    that would not open. If not, the refusal came on the way to it and nothing
    is known of a card: the folder this account may not open is named when one
    can be told.
    """
    why = exc.strerror or type(exc).__name__
    if reached:
        return IdentityUnreadable(f"the card at {path}", why, "it is not known what it holds")
    folder = next((parent for parent in reversed(path.parents) if not os.access(parent, os.X_OK)), None)
    what = f"the folder {folder}" if folder is not None else f"the way to {path}"
    return IdentityUnreadable(what, why, f"it is not known whether there is a card at {path}")


def read_card(path: Path) -> dict[str, Any] | None:
    """The card at `path`, or None when there is no file there.

    The one reader behind every command and behind the prompt hook. It raises
    IdentityCorrupt and nothing else. What is there and is not a card raises
    IdentityCorrupt itself: a file load() cannot parse, or something that is
    not a regular file (a directory, a FIFO that would never finish reading).
    A card is read whatever its size, as it always was. What could not be read
    at all (permission denied on the card or on a folder above it) raises
    IdentityUnreadable, which says nothing about the card's content.

    A key the card does not have reads as absent, so a card written before a
    field existed loads as it always did, and a key this version does not know
    is kept as it is.
    """
    try:
        found = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise _unreadable(path, exc, reached=False) from exc
    if not stat.S_ISREG(found.st_mode):
        raise IdentityCorrupt("not a regular file")
    try:
        return load(path)
    except FileNotFoundError:
        return None         # removed between the two calls
    except OSError as exc:
        raise _unreadable(path, exc, reached=True) from exc


class _CutShort(OSError):
    """The card was opened for writing and the write did not finish (a full
    disk): what is there now may be empty or incomplete."""


def _write(path: Path, data: dict[str, Any]) -> None:
    """Write the card where it stands, as every version has.

    In place: through a link when the card is one, into the same file whatever
    other names it has, leaving its permissions as they are. A new card gets
    the permissions the umask gives. The system decides who may write, by the
    file's own mode and its folder's, and nothing here looks for a way round.

    Not in one step. A prompt hook reading the card at the same moment can
    find it empty or half written; it says for that one prompt that the card
    could not be read, and the next prompt reads it whole.

    Raises OSError with nothing changed, or _CutShort once the card was opened.
    """
    text = json.dumps(data, indent=2) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("w", encoding="utf-8")       # the card is as it was until this succeeds
    try:
        with stream:
            stream.write(text)
    except OSError as exc:
        raise _CutShort(exc.errno, exc.strerror or type(exc).__name__) from exc


def _could_not_write(path: Path, exc: OSError) -> int:
    """Said plainly, never a traceback. A sandboxed shell that may write only inside
    its project meets this when an instance runs `sill identity set` itself."""
    why = exc.strerror or type(exc).__name__
    if isinstance(exc, _CutShort):
        print(
            f"identity: the write to {path} was cut short ({why}). The card may now be "
            f"empty or incomplete: look at it with 'sill identity show'.",
            file=sys.stderr,
        )
    else:
        print(
            f"identity: could not write {path} ({why}). "
            f"Nothing was changed. If this shell is sandboxed, run the command where it "
            f"may write there, or approve it.",
            file=sys.stderr,
        )
    return 1


def _place_note(path: Path) -> str:
    """One line for `set` and `init` when a variable of this shell chose where
    the card is, or "".

    The prompt hook finds the card by the same rule in the environment of the
    client that started it, which need not have the variable. It then reads
    whatever card is in its own place: an earlier one, with another name or
    charter, or none. Nothing is said when the variable only spells out the
    place a client without it would look in anyway.
    """
    source = next((name for name in ("SILL_STATE_DIR", "XDG_STATE_HOME") if os.environ.get(name)), None)
    if source is None:
        return ""
    try:
        usual = Path.home() / ".local" / "state" / "sill" / "identity.json"
        if os.path.realpath(path) == os.path.realpath(usual):
            return ""
    except (OSError, RuntimeError):     # no home to compare with
        pass
    return (f"identity: {source} chose where this card is. A client that was not started with the same "
            f"{source} will read a different card: see \"How a session learns who it is\" in docs/identity.md.")


# ---------------------------------------------------------------------------
# What a session is told (the prompt hook's [IDENTITY] line)
# ---------------------------------------------------------------------------

# A character of one of these kinds could start a line of its own in a hook's output:
# control characters, half a surrogate pair, and the line and paragraph separators.
_BREAKING = ("Cc", "Cs", "Zl", "Zp")
# What a session and `sill identity show` say of a charter path that is not a full one.
NO_FOLDER = "stored without its folder; 'sill identity set --charter <full path>' mends it"


def _plain(value: str, cap: int) -> str:
    """One line of printable text, at most `cap` characters.

    A card is data. Every control character and every line or paragraph break
    becomes a space, so nothing in a card can start a line of its own in a
    hook's output; runs of space close up.
    """
    kept = "".join(" " if unicodedata.category(ch) in _BREAKING else ch for ch in value)
    return " ".join(kept.split())[:cap].rstrip()


def _text_field(card: dict[str, Any], key: str) -> str:
    value = card.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise IdentityCorrupt(f"{key} is not text")
    return value


def _told(path: Path) -> tuple[str, str, str] | None:
    """(name, person, charter path) as a session is told them, or None when
    there is no card. Raises IdentityCorrupt for a card that cannot be read,
    one whose name, person or charter path is there and is not text included.

    A name is cleaned and cut (_plain). The charter path is as stored.
    """
    card = read_card(path)
    if card is None:
        return None
    return (_plain(_text_field(card, "name"), NAME_CAP), _plain(_text_field(card, "person"), NAME_CAP),
            _text_field(card, "charter_path"))


def _charter_said(charter: str) -> str:
    """The sentence about where the charter is.

    A path is an address, so it is said exactly as stored, spaces included, or
    it is not said. A path with no folder (a card christened before `set`
    stored full paths holds `charter.md`) names nothing in the project a
    session happens to be opened in, or names another project's file. One
    that could start a line of its own, or is too long, is left to the command.
    """
    if not os.path.isabs(charter):
        return f"Your charter's path is {NO_FOLDER}."
    if any(unicodedata.category(ch) in _BREAKING for ch in charter):
        return "Your charter: its path holds a character that cannot be printed here; run 'sill identity show'."
    if len(charter) > PATH_CAP:
        return "Your charter: its path is too long to print here; run 'sill identity show'."
    return f"Your charter: {charter}."


def session_identity(path: Path | None = None) -> tuple[str, str]:
    """(the [IDENTITY] line for a session, what was found).

    The line is "" when there is nothing to say: no card, or a card with
    neither a name nor a person. What was found is one of "no card",
    "no name or person", "shown" and "unreadable", for the hook's log.

    Read from the card alone: no database, no network, no other file. Never
    raises for anything about the card. A card that is there and cannot be
    read is said in the line itself, because a session that is silently
    nameless looks the same as one that was never named.
    """
    path = identity_path() if path is None else path
    try:
        told = _told(path)
    except IdentityCorrupt as exc:
        why = _plain(str(exc), REASON_CAP)
        return f"[IDENTITY] The identity card at {_plain(str(path), PATH_CAP)} could not be read ({why}).", "unreadable"
    if told is None:
        return "", "no card"
    name, person, charter = told
    if name and person:
        line = f"[IDENTITY] You are {name}, the Sill instance that works with {person}."
    elif name:
        line = f"[IDENTITY] You are {name}, a Sill instance."
    elif person:
        line = f"[IDENTITY] You are the Sill instance that works with {person}. You have no name yet."
    else:
        return "", "no name or person"
    if charter.strip():
        line += " " + _charter_said(charter)
    return line, "shown"


def session_line(path: Path | None = None) -> str:
    return session_identity(path)[0]


def session_names(path: Path | None = None) -> tuple[str, str]:
    """(the instance's name, the person's name), each as session_identity()
    says it, and "" for one the card does not have.

    For the hooks that look for the two names in what is written
    (plugin/hooks/_identity.py). ("", "") when there is no card and when the
    card cannot be read: those hooks then look for neither name. Never raises
    for anything about the card.
    """
    try:
        told = _told(identity_path() if path is None else path)
    except IdentityCorrupt:
        return "", ""
    return ("", "") if told is None else told[:2]


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_init(_args: argparse.Namespace) -> int:
    path = identity_path()
    try:
        existing = read_card(path)
    except IdentityUnreadable as exc:
        print(f"identity: {exc.said}. Nothing was changed.", file=sys.stderr)
        return 1
    except IdentityCorrupt as exc:
        print(
            f"identity: {path} exists but is corrupt ({exc}) — refusing to "
            f"overwrite it. Fix it by hand, or remove it and run "
            f"'sill identity init' again to start fresh.",
            file=sys.stderr,
        )
        return 1
    if existing is not None:
        print(f"identity: already initialized at {path} (born {existing.get('born_at', 'unknown')})")
    else:
        identity = new_identity()
        try:
            _write(path, identity)
        except OSError as exc:
            return _could_not_write(path, exc)
        print(f"identity: initialized at {path} (born {identity['born_at']})")
    note = _place_note(path)
    if note:
        print(note)
    return 0


def _display(value: Any) -> str:
    """Render a field for 'show': None as the literal 'null' (matching the
    file's own JSON vocabulary, not Python's capital-N repr), lists/dicts as
    compact JSON, everything else as-is."""
    if value is None:
        return "null"
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return str(value)


def _say(text: str) -> None:
    """print(), for what `show` prints of a card, which need not encode.

    JSON can carry half a surrogate pair as an escape, a path can hold bytes
    that are no text, and a terminal need not be UTF-8. A character the
    terminal cannot take is printed escaped (\\ud800, \\u0417) and nothing is
    raised: the prompt hook sends a session to this command for exactly the
    text it would not print itself.
    """
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text = text.encode(encoding, "backslashreplace").decode(encoding)
    except (LookupError, UnicodeError):
        text = text.encode("ascii", "backslashreplace").decode("ascii")
    print(text)


def cmd_show(_args: argparse.Namespace) -> int:
    path = identity_path()
    try:
        data = read_card(path)
    except IdentityUnreadable as exc:
        _say(f"identity: {exc.said}.")
        return 0
    except IdentityCorrupt as exc:
        _say(
            f"identity: {path} exists but is corrupt ({exc}) — not safe to read. "
            f"Fix it by hand, or remove it and run 'sill identity init' to start fresh."
        )
        return 0
    if data is None:
        _say(
            f"identity: not yet initialized (no file at {path}). "
            f"Run 'sill identity init' to create one."
        )
        return 0

    name = data.get("name")
    _say(f"identity: {path}")
    _say(f"  name:          {'null (not yet christened)' if name is None else name}")
    _say(f"  person:        {_display(data.get('person'))}")
    _say(f"  charter_path:  {_display(data.get('charter_path'))}")
    _say(f"  born_at:       {_display(data.get('born_at'))}")
    _say(f"  engine:        {_display(data.get('engine'))}")
    _say(f"  scope:         {_display(data.get('scope'))}")
    _say(f"  harnesses:     {_display(data.get('harnesses'))}")
    _say(f"  christened_at: {_display(data.get('christened_at'))}")
    charter = data.get("charter_path")
    if isinstance(charter, str) and charter.strip() and not os.path.isabs(charter):
        # What the prompt hook tells a session in place of the path (_charter_said).
        _say(f"identity: charter_path is {NO_FOLDER}.")
    return 0


def _full_path(given: str) -> str:
    """`given` as a path that names the same file from any folder, and is
    otherwise as it was typed.

    A leading ~ is filled in, a relative path is joined to the current folder,
    and nothing is tidied: `..` stays where it is. Taking it out by the words
    alone names another file wherever a folder before it is a link, which the
    system follows first.
    """
    expanded = os.path.expanduser(given)
    if os.path.isabs(expanded):
        return expanded
    try:
        return os.path.join(os.getcwd(), expanded)
    except OSError:         # no current folder to join it to: kept as typed, and `show` says it has none
        return expanded


def cmd_set(args: argparse.Namespace) -> int:
    if args.name is not None and not _plain(args.name, NAME_CAP):
        # Before anything is read or written. An empty name used to be stored and to
        # stamp christened_at, and the prompt hook then said of a christened card
        # that it had no name yet.
        print(
            "identity: a name cannot be empty or blank. Nothing was changed: "
            "an instance is christened by the first name it is given.",
            file=sys.stderr,
        )
        return 64  # EX_USAGE, as for 'set' with nothing to change
    path = identity_path()
    try:
        data = read_card(path)
    except IdentityUnreadable as exc:
        print(f"identity: {exc.said}. Nothing was changed.", file=sys.stderr)
        return 1
    except IdentityCorrupt as exc:
        print(
            f"identity: {path} exists but is corrupt ({exc}) — refusing to set "
            f"fields onto a corrupt file. Fix it by hand, or remove it and run "
            f"'sill identity init' first.",
            file=sys.stderr,
        )
        return 1
    if data is None:
        data = new_identity()

    changed: list[str] = []
    if args.name is not None:
        data["name"] = args.name
        changed.append("name")
        if not data.get("christened_at"):
            # christened_at marks the first naming, not every rename — a
            # later 'set --name' does not move it. See docs/identity.md.
            data["christened_at"] = _now_iso()
            changed.append("christened_at")
    if args.person is not None:
        # What the person wants to be called. Not a christening: christened_at
        # is stamped by the first --name and by nothing else. Empty clears it.
        data["person"] = " ".join(args.person.split()) or None
        changed.append("person")
    if args.charter is not None:
        # Kept as a full path. A session reads this path in whatever project it
        # was opened in, where "charter.md" would name nothing. Still not
        # checked for existence: the charter may be written after this call.
        data["charter_path"] = _full_path(args.charter) if args.charter else args.charter
        changed.append("charter_path")
    if args.engine is not None:
        data["engine"] = args.engine
        changed.append("engine")
    if args.scope is not None:
        data["scope"] = args.scope
        changed.append("scope")
    if args.harnesses is not None:
        data["harnesses"] = [h.strip() for h in args.harnesses.split(",") if h.strip()]
        changed.append("harnesses")

    if not changed:
        print(
            "identity: 'set' called with nothing to change — pass at least one of "
            "--name/--person/--charter/--engine/--scope/--harnesses",
            file=sys.stderr,
        )
        return 64  # EX_USAGE, matching sill_cli.py's convention

    try:
        _write(path, data)
    except OSError as exc:
        return _could_not_write(path, exc)
    print(f"identity: updated {', '.join(changed)} at {path}")
    note = _place_note(path)
    if note:
        print(note)
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sill identity",
        description="Read or write this instance's identity card "
                     "(name, person, charter, engine, scope, harnesses).",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True, metavar="<subcommand>")

    p_show = sub.add_parser("show", help="Print the current identity card")
    p_show.set_defaults(func=cmd_show)

    p_init = sub.add_parser("init", help="Create the identity card if one doesn't exist yet")
    p_init.set_defaults(func=cmd_init)

    p_set = sub.add_parser("set", help="Update one or more identity fields")
    p_set.add_argument("--name", default=None,
                        help="Christen this instance with a name. Setting this for the "
                             "first time also stamps christened_at. An empty or blank "
                             "name is refused.")
    p_set.add_argument("--person", default=None,
                        help="What the person this instance works with wants to be called. "
                             "Does not christen: only --name stamps christened_at.")
    p_set.add_argument("--charter", dest="charter", default=None, metavar="PATH",
                        help="Path to this instance's charter document, stored as a full path: "
                             "as given, or joined to the current folder when it is relative. "
                             "Not validated for existence — the charter may be written before "
                             "or after this call.")
    p_set.add_argument("--engine", default=None,
                        help="The agent CLI/model this instance runs on, e.g. claude, codex.")
    p_set.add_argument("--scope", default=None,
                        help="Install scope this instance runs at, e.g. project, home "
                             "(see install.sh --scope).")
    p_set.add_argument("--harnesses", default=None, metavar="A,B",
                        help="Comma-separated harnesses wired for this instance, "
                             "e.g. claude,codex.")
    p_set.set_defaults(func=cmd_set)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
