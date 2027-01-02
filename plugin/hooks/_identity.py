"""The two names on the identity card, for the checks that look for them in prose.

attribution-check.py and response-patterns.py flag sentences that say who wrote
or said something. Some of their patterns name the instance and the person it
works with, and those two names are different in every home. So the checks ship
no names. A pattern says where a name goes with a placeholder:

    {instance}    the name this instance was given    (the card's `name`)
    {person}      what its person is called           (the card's `person`)

and fill() puts the names in when a check runs, each as literal text. A pattern
whose placeholder has no name to take is left out: with no card, a card without
that field yet, or a card that cannot be read, the patterns that name nobody
("you wrote", "I concluded") are the ones that remain, and nothing fails.

One way of finding the card. names() is scripts.identity_card.session_names():
the reader behind `sill identity` and behind the prompt hook's [IDENTITY] line.
It looks where they look (SILL_STATE_DIR, then XDG_STATE_HOME, then
~/.local/state/sill) and gives each name as that line prints it. The module is
found as _store.py finds the backend: in the checkout beside this plugin when
there is one, else in the interpreter's installed copy. It needs nothing
outside the standard library, so these checks still run under a bare python3.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

INSTANCE = "{instance}"
PERSON = "{person}"


def names() -> tuple[str, str]:
    """(the instance's name, the person's name), "" for one the card does not have.

    ("", "") with no card, with a card that cannot be read, and when the card
    reader itself cannot be loaded. Never raises.
    """
    try:
        backend = Path(__file__).resolve().parents[2] / "backend"
        if backend.is_dir() and str(backend) not in sys.path:
            sys.path.insert(0, str(backend))
        from scripts import identity_card
        name, person = identity_card.session_names()
        return (name if isinstance(name, str) else "", person if isinstance(person, str) else "")
    except Exception:
        return "", ""


def literal(name: str) -> str:
    """A regular expression for this name and nothing else: every character is
    taken as itself, and a run of white space between two of its words matches
    any other. "" for a name with nothing in it."""
    return r"\s+".join(re.escape(word) for word in name.split())


def fill(pattern: str, name: str, person: str) -> str | None:
    """`pattern` with its placeholders filled in, or None when it asks for a
    name there is not. A pattern without a placeholder comes back as it is."""
    for placeholder, value in ((INSTANCE, name), (PERSON, person)):
        if placeholder in pattern:
            found = literal(value)
            if not found:
                return None
            pattern = pattern.replace(placeholder, f"(?:{found})")
    return pattern
