# Identity Card

The identity card is the first thing an instance can read about itself —
before recall, before a beat, before anyone asks it to think about
anything. `sill identity show|init|set` reads and writes one JSON file:
`$SILL_STATE_DIR/identity.json`.

## Why it exists

The motivating failure was concrete: a persistent agent that did not know
its own model, had no name, and was handed unbounded reflection. Every
instance should be able to answer "what am I, whose is this, and where's
the document that says why" from first boot, without a database call, a
recall query, or a person in the loop. That's all this file does — it
answers those questions and nothing else.

A session does not have to ask. Once the card holds a name or the person's
name, the prompt hook makes one line of it the first thing the assistant is
told at every prompt: see "How a session learns who it is" below.

## Where it lives

| Resolution order | Value |
|---|---|
| 1. `$SILL_STATE_DIR` | if set, `$SILL_STATE_DIR/identity.json` |
| 2. `$XDG_STATE_HOME` | else, `$XDG_STATE_HOME/sill/identity.json` |
| 3. fallback | else, `~/.local/state/sill/identity.json` |

The card belongs to the account and not to a Sill checkout, so two copies
of Sill on one account (the README's "Run a second Sill side by side")
share one card, and the sessions of both are told the same name, unless
each copy's hook commands, and the shell where its `sill identity` is run,
are given a `SILL_STATE_DIR` of their own. `SILL_STATE_DIR` must be a full
path: a relative one is read against whatever directory each process
starts in, so the command and the hook can hold two different cards under
one setting while both print the same path.

**Never `/tmp`.** This is the same lesson, and the same resolution shape,
as the beat worker's rotation state (`docs/beats.md`'s
`SILL_BEAT_STATE_PATH`) — a reboot that silently clears `/tmp` must not be
able to erase who an instance is along with everything else it wiped.
Confirm the default for yourself:

```bash
cd backend && python3 -c "from scripts import identity_card as ic; print(ic.default_state_dir())"
# -> ~/.local/state/sill  (or $XDG_STATE_HOME/sill if you have that set)
```

## Fields

| Field | Meaning |
|---|---|
| `name` | The instance's name, settled at christening. `null` until then — see "`name: null` is a value" below. |
| `person` | What the person this instance works with wants to be called. Set with `sill identity set --person`, usually before there is a name: the [first reading](../onboarding/first-reading.md) opens by asking. `null` until then. Setting it does not christen. A card written before this field existed has no such key; it loads as it always did and reads as `null`. |
| `charter_path` | Path to the charter document written during christening (the human's own words on what this instance is for). `set` stores it as a full path, so that a session opened in any project can open it. A full path is stored exactly as you gave it. A relative one is joined to the directory you ran the command from, so `--charter charter.md` is kept as the `charter.md` in that directory, and a leading `~` is filled in. Nothing else is rewritten: a `..` in the path stays where it is. Not validated for existence — the charter may be written before or after this call. A card christened before `set` did this holds the path as it was typed, usually `charter.md` with no folder, and keeps it until you set it again: `sill identity show` says so on a line of its own, and a session is told that in place of the path (see "How a session learns who it is"). |
| `born_at` | UTC ISO-8601 timestamp of `init` — when this identity file was first created. Immutable: re-running `init` never moves it. |
| `engine` | The agent CLI/model this instance runs on, e.g. `claude`, `codex`. Free text, set via `sill identity set --engine`. |
| `scope` | The install scope this instance runs at — `project` or `home`, matching `install.sh --scope` (see "Hooks for Claude Code and Codex" in the README). Free text here too; this field records the fact, it doesn't enforce the vocabulary. |
| `harnesses` | Which harnesses are wired for this instance, e.g. `["claude", "codex"]`. Set via `sill identity set --harnesses claude,codex` (comma-separated on the command line, a JSON array on disk). |
| `christened_at` | UTC ISO-8601 timestamp of the *first* `set --name`. Set once; a later rename does not move it — christening is an originating event, not a re-nameable property. |

## `name: null` is a value, not a gap

A fresh identity card has `"name": null`. That is deliberate and load-
bearing: `null` here means **not yet christened** — a fact the file
asserts, not a key that's missing or a field nobody filled in yet. An
instance reading its own card mid-onboarding, before a human has named it,
should be able to tell the difference between "I haven't been told my
name" (a `null` this file states plainly) and "this file is broken and I
can't tell anything" (the corruption case below, which is reported
differently on purpose).

`show` makes the distinction explicit in its own words rather than making
the reader infer it from a bare `null`:

```bash
sill identity show
# -> ...
#      name:          null (not yet christened)
# ...
```

The moment a human runs `sill identity set --name <name>`, `name` stops
being `null` and `christened_at` is stamped in the same act — see
"`sill identity set`" below. `sill identity set --person <name>` by itself
stamps nothing: an instance that knows whom it works with and has no name
yet is still not christened, and its card says both.

## Commands

### `sill identity init`

Creates the identity card if one doesn't exist yet, with `name: null` and
a fresh `born_at`. Idempotent: running it again when a valid card already
exists is a no-op that reports the existing `born_at` rather than
overwriting it.

```bash
sill identity init
# -> identity: initialized at /path/to/identity.json (born 2026-08-05T15:28:54.466425+00:00)

sill identity init   # run again — born_at does not move
# -> identity: already initialized at /path/to/identity.json (born 2026-08-05T15:28:54.466425+00:00)
```

If the file exists but is corrupt, `init` refuses to touch it rather than
silently replacing possibly-recoverable data — see "Corrupt or missing
files" below.

### `sill identity show`

Prints every field. Never requires the file to exist or be well-formed
first — see "Corrupt or missing files" below for exactly how it degrades
when the card isn't in a readable state. Text the terminal cannot take is
printed escaped and never stops the command: half a surrogate pair in the
card comes out as `\ud800`, and on a terminal that is not UTF-8 a name in
another script comes out as `\u0417\u044f…`.

```bash
sill identity show
# -> identity: /path/to/identity.json
#      name:          Ada
#      person:        Grace
#      charter_path:  /home/grace/notes/charter.md
#      born_at:       2026-08-05T15:28:54.466425+00:00
#      engine:        claude
#      scope:         project
#      harnesses:     ["claude", "codex"]
#      christened_at: 2026-08-05T15:28:54.584770+00:00
```

When `charter_path` is not a full path, one more line follows the fields.
A card christened by an earlier version's runbook usually reads this way:

```bash
sill identity show
# -> ...
#      charter_path:  charter.md
#    ...
#    identity: charter_path is stored without its folder; 'sill identity set --charter <full path>' mends it.
```

### `sill identity set`

Updates one or more fields; leaves the rest untouched. Creates the file
first (with fresh defaults) if `init` hasn't been run yet, so christening
doesn't require a separate init step.

```bash
sill identity set --person Grace
# -> identity: updated person at /path/to/identity.json

sill identity set --name Ada --charter charter.md
# -> identity: updated name, christened_at, charter_path at /path/to/identity.json

sill identity set --engine claude --scope project --harnesses claude,codex
# -> identity: updated engine, scope, harnesses at /path/to/identity.json
```

Flags, all optional (at least one is required — `set` with none of them is
a usage error, exit 64): `--name`, `--person`, `--charter PATH`,
`--engine`, `--scope`, `--harnesses A,B`. An empty `--person ""` clears the
field. An empty or blank `--name` is refused, since a name is what
christens: the command says so, exits 64 and changes nothing, whatever
else was given with it. There is no flag that takes a name back. Confirm
the flag set for yourself:

```bash
sill identity set --help
```

```bash
sill identity set --name "" --person Grace; echo "exit=$?"
# -> identity: a name cannot be empty or blank. Nothing was changed: an instance is christened by the first name it is given.
# -> exit=64
```

The card is written where it stands, as it always has been: the same
file, with the permissions it has, and through a link if the card is one.
A new card gets the permissions your umask gives any new file. Whether
the command may write is the system's to say, by the file's own mode and
its folder's: a card marked read-only is not written.

The write is not a single step. A prompt hook that reads the card at that
very moment, in another session, can find it empty or half written. It
then says for that one prompt that the card could not be read, and the
next prompt reads it whole.

If the command may not write the card, it says so, changes nothing and
exits 1. That is what a sandboxed shell gives when the instance runs the
command itself, as the first reading asks it to: a sandbox that lets a
command write inside the project and nowhere else (Codex's
`workspace-write`) refuses `~/.local/state`. Approve the command there, or
run it in your own terminal.

```bash
sill identity set --person Grace
# -> identity: could not write /path/to/identity.json (Permission denied). Nothing was changed. ...
```

If the write starts and cannot finish (a full disk), the command says
instead that it was cut short and that the card may now be empty or
incomplete, and exits 1.

When `SILL_STATE_DIR` or `XDG_STATE_HOME` chose where the card is, `set`
and `init` add one line saying so:

```text
identity: SILL_STATE_DIR chose where this card is. A client that was not started with the same SILL_STATE_DIR will read a different card: see "How a session learns who it is" in docs/identity.md.
```

The line is left out when the variable only spells out the usual place,
`~/.local/state/sill`. The next section says why it matters.

## Corrupt or missing files degrade, never crash

This file is read by an agent trying to orient itself. A stack trace at
that moment is the opposite of orientation, so every command handles three
failure states explicitly and reports them in plain language, always
exiting 0 on `show`:

- **Missing** (no file at the resolved path yet — the common case on
  first boot, before onboarding has run `init`):

  ```bash
  sill identity show
  # -> identity: not yet initialized (no file at /path/to/identity.json). Run 'sill identity init' to create one.
  ```

- **Corrupt** (a file exists but isn't valid JSON, or is valid JSON that
  isn't an object — e.g. truncated by a crash mid-write; or what is there
  is not UTF-8 text, is not a regular file, or holds a number too long for
  Python to read). A card is read whatever its size:

  ```bash
  sill identity show
  # -> identity: /path/to/identity.json exists but is corrupt (invalid JSON (...)) — not safe to read.
  #    Fix it by hand, or remove it and run 'sill identity init' to start fresh.
  ```

- **Could not be read** (this account may not open the card, or a folder
  on the way to it). That says nothing about what the card holds, so it is
  not called corrupt and nothing tells you to remove it. The message names
  what could not be read and gives the system's reason:

  ```bash
  sill identity show
  # -> identity: could not read the card at /path/to/identity.json (Permission denied), so it is not known what it holds.
  # or, when it is a folder that may not be opened:
  # -> identity: could not read the folder /path/to (Permission denied), so it is not known whether there is a card at /path/to/identity.json.
  ```

  `init` and `set` say the same, add `Nothing was changed.` and exit 1.
  A card first written by another account (a `sudo` run) is usually one
  you can read and may not write: your sessions are told who they are,
  and `set` says that it could not write the card.

`init` and `set` take the more conservative path on a corrupt file: they
refuse to write, rather than silently replacing data that might still be
partially recoverable by hand. Both exit non-zero and name the same
recovery (fix it, or remove it and re-`init`) — there's exactly one
documented way out, not a different story per command. Verify the refusal
for yourself:

```bash
demo_dir="$(mktemp -d)" && echo 'not json' > "$demo_dir/identity.json"
SILL_STATE_DIR="$demo_dir" sill identity set --name Ada; echo "exit=$?"
# -> identity: .../identity.json exists but is corrupt (...) — refusing to set fields onto a corrupt file. ...
# -> exit=1
cat "$demo_dir/identity.json"   # unchanged: still 'not json'
rm -rf "$demo_dir"
```

## How a session learns who it is

A name in a file does nothing for a session that never opens the file. So
the prompt hook (`spontaneous-recall`, in Claude Code and in Codex) reads
the card at every prompt it speaks for and makes one line the first line
of the assistant's context, ahead of everything else the hook says:

| The card holds | The assistant is told |
|---|---|
| a name and the person | `[IDENTITY] You are Ada, the Sill instance that works with Grace. Your charter: /home/grace/notes/charter.md.` |
| a name only | `[IDENTITY] You are Ada, a Sill instance. Your charter: /home/grace/notes/charter.md.` |
| the person only | `[IDENTITY] You are the Sill instance that works with Grace. You have no name yet.` |
| a name, and a charter path with no folder | `[IDENTITY] You are Ada, a Sill instance. Your charter's path is stored without its folder; 'sill identity set --charter <full path>' mends it.` |
| neither, or there is no card | nothing |
| something that cannot be read | `[IDENTITY] The identity card at /path/to/identity.json could not be read (invalid JSON (...)).` |

The charter sentence is there whenever the card has a `charter_path` and
one of the two names, and is left out otherwise.

A session is never handed a charter path that is not a full one. A card
christened by an earlier version's runbook holds `charter.md`, and in
whatever project a session is opened that names nothing, or another
project's file. Such a card gets the sentence in the fourth row until
`sill identity set --charter` is run again, with the full path or from the
folder the charter is in.

The line comes from the card alone: no database call, so it is there when
the store is down. It is for the assistant. The summary you see in your
terminal does not carry it. It is there whenever the hook says anything,
a greeting included; when the hook is silent (a scheduled beat, `claude
--print`, a prompt nobody typed that opens with `System:`), it stays
silent, so a beat learns its name from its own prompt or from `sill
identity show`, not from this line.

What the card holds is treated as data, so that nothing in a card can add
lines of its own to what the hook prints. In a name, control characters
and line breaks become spaces, and the name is cut at 80 characters. A
charter path is an address, so it is printed exactly as stored, spaces
included, or not at all: one that holds a control character or a line
break, or runs over 400 characters, is replaced by a pointer to `sill
identity show`, which prints the path whole, with anything the terminal
cannot take escaped.

**The hook has to find the card the command wrote.** Both use the one
resolution in "Where it lives" above, each in its own process: `sill
identity` in the shell where you typed it, the hook in the environment of
the client that started it. With neither `SILL_STATE_DIR` nor
`XDG_STATE_HOME` set anywhere, both arrive at
`~/.local/state/sill/identity.json` and there is nothing to do. That is
the ordinary install.

They can arrive at different cards only when one of the two variables (or
`HOME`) differs between the shell and the client:

- The variable is exported in a terminal or in a shell's startup file,
  and the client was started some other way: from the Dock or a launcher,
  by an editor, or before the variable was set. Each client gives a hook
  the environment the client itself has, not the environment of the
  terminal where you later type `sill`. (Claude Code's hook reference says
  a hook inherits the parent environment; Codex's hook runner replays the
  environment its session started with. Read in the clients' own
  documentation and source in January 2027, not captured from a running
  client in this repository.)
- The variable is set in `backend/.env`. Neither `sill identity` nor the
  prompt hook reads it from there. A scheduled beat worker does load that
  file, so a beat's own `sill identity show` would then look where nobody
  else does. Do not put it there.
- The instance runs `sill identity set` itself, inside a client whose
  tool shells do not get the environment its hooks get. Codex's
  `shell_environment_policy` can reduce what a tool shell inherits, and
  in Claude Code a `SessionStart` hook can add variables for tool shells
  alone (`CLAUDE_ENV_FILE`).

The hook cannot tell that it is looking in the wrong place. It reads
whatever card is in the place it arrives at, and there are two ways that
can go wrong:

- **No card there.** The session gets no `[IDENTITY]` line, and the hook
  writes nothing about a card to its log.
- **Another card there**, an earlier one, say, from before you set the
  variable. The session is told that card's name, person and charter, and
  nothing about it looks wrong.

`sill identity set` and `sill identity init` say at the time, in the one
line shown under "`sill identity set`" above, that a variable of the shell
chose the card's place.

The check that settles it is to ask a fresh session in each client you
use: "What does your `[IDENTITY]` line say?" The answer should hold the
name, the person and the charter you set. If it holds another card's, or
there is no line, see where that client's hook reads from. When the hook
finds a card it logs the card's place, by kind and never by name:

```bash
grep 'Identity card' "${SILL_LOG_DIR:-/tmp}/spontaneous-recall.log" | tail -3
# -> 2027-01-05 09:12:44 | Identity card: shown (/Users/grace/.local/state/sill/identity.json)
sill identity show | head -1
# -> identity: /Volumes/work/sill-state/identity.json
```

Every session that shares the log directory writes to the one log, so
read the entry with the time of the prompt you just sent and not simply
the last one. Two different paths are two cards, unless one is a link to
the other. No entry at that time means the hook found no card where it
looked, which is the place the three-step rule gives in the client's
environment and not in your shell's.

The remedy is the one [Hooks](hooks.md#spontaneous-recall) gives for
every setting of this hook: put the variable on the `UserPromptSubmit`
command itself, in each settings file the installer wrote, so that it
reaches the hook however the client was started.

```text
env SILL_STATE_DIR=/Volumes/work/sill-state SILL_INSTANCE_ENV_FILE=... /path/to/python /path/to/plugin/hooks/spontaneous-recall.py
```

Two more hooks read the card, by the same rule and in the same
environment. `attribution-check` and the reply rule
`authorship-attribution` look for sentences such as "Ada said" and
"quoted Grace", and they ship no names: each takes the two from this card
when it runs ([Hooks](hooks.md#attribution-check)). So the variable goes
in front of the `attribution-check.py` and `response-patterns.py` commands
as well: three commands in all, in each settings file. Without it there
they read whatever card is in their own place, as the prompt hook does,
and look for that card's names or for none.

An upgrade keeps a setting written this way, on any of the three
commands. The installer does not write it for you. Leaving both variables
unset is simpler, and is what the runbook assumes.

To see the line a session would get if its client had the shell's
environment:

```bash
cd backend && python3 -c "from scripts import identity_card as ic; print(ic.session_line() or '(no line)')"
```

That is not yet what a client's sessions are told. For that, ask one, as
above.

## Reading it directly

`identity.json` is meant to be read two ways: `sill identity show` for a
human or an agent that wants the formatted version, or the raw file for
anything that wants to load it as data (e.g. a standing prompt template
that wants to interpolate `name` and `engine` at session start):

```bash
cat "$(cd backend && python3 -c 'from scripts import identity_card as ic; print(ic.identity_path())')"
```

```json
{
  "name": "Ada",
  "person": "Grace",
  "charter_path": "/home/grace/notes/charter.md",
  "born_at": "2026-08-05T15:28:54.466425+00:00",
  "engine": "claude",
  "scope": "project",
  "harnesses": ["claude", "codex"],
  "christened_at": "2026-08-05T15:28:54.584770+00:00"
}
```

## Where the christening happens

`sill identity set --name ... --charter ...` is a mechanism, not the
ceremony itself — the christening runbook (`docs/onboarding/`, a later
part of this release) is what walks a human through choosing a name and
writing a charter, then calls this command once, with both answers in
hand. This document covers the mechanism: what the fields mean, how the
file degrades, and the commands that read and write it.
