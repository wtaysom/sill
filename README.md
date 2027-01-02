# Sill

Sill gives an AI assistant a memory that lasts between conversations. You
run it on your own computer. Your assistant gets tools to remember
something and to recall it later, in a new conversation or from a
different app. It works with Claude Desktop, Claude Code and Codex.

Sill stores and searches memories on your machine. The database, the model
that indexes them and the backups all stay there. What your assistant
recalls becomes part of that conversation, like anything else you show it.

A memory in Sill records more than its words. It also records who said it
and what kind of statement it was: a claim, a request, a promise. That lets
a later reader tell a fact from a plan, and its own conclusions from
someone else's. [Concepts](docs/concepts.md#a-memory-is-a-speech-act)
explains the idea.

Version 0.3.3. [Changelog](CHANGELOG.md)

## What you need

- macOS or Linux.
- Docker with Compose, running. On a Mac, Docker Desktop and OrbStack both
  provide it.
- Python 3.10 or later. A Mac's own `python3` is 3.9, so install a newer
  one from python.org or with `brew install python`, then open a new
  terminal. If the installer finds an older Python it stops and tells you
  the path and version it found.
- Git.
- One assistant to connect: Claude Desktop (macOS), Claude Code or Codex.
  Sign in to it first.

If you already use Sill, go to [Upgrading](#upgrading).

## Install

If you use Claude Code and Codex from a terminal,
[The first evening](docs/onboarding/first-evening.md) is one page that goes
from here to an instance that has read some of your work and has a name,
in order. The rest of this section is the reference for every client.

```bash
git clone https://github.com/wtaysom/sill.git
cd sill
./install.sh --client claude-desktop
./verify.sh
```

Choose the client with `--client`:

| Client | Flag |
|---|---|
| Claude Desktop on macOS | `--client claude-desktop` |
| Claude Code | `--client claude-code` |
| Codex CLI, or a local Codex desktop session | `--client codex` |

Repeat the flag to connect more than one. If you leave it out, the
installer connects the Claude Code and Codex CLIs it finds.

For Claude Code and Codex together, with hooks in every project. Run it
once, from the `sill` folder:

```bash
./install.sh --client claude-code --client codex --scope home
./verify.sh
```

Between the two commands, open Codex, type `/hooks` and trust the Sill
hooks. Until you do, `./verify.sh` ends by saying that the hooks still need
something from you, in place of `All checks passed.`

`--scope home` adds Sill's [hooks](#hooks-for-claude-code-and-codex) for
every project at once, so that each prompt arrives with the memories that
bear on it. The cost is that every prompt in every project waits for the
recall hook before the model answers. Without it the two clients get the
memory tools and no hooks. The memory tools reach the one store from any
project either way.

The installer's last lines say, for each client, whether the memory server
is registered, whether the hooks are wired and in which file, and the
command that wires them when they are not. Any command they give keeps
what you chose: the same clients, the same scope or project, and
`--no-seed` if you used it. Codex runs a new or changed hook only after you
approve it. Open Codex, type `/hooks` and trust the Sill hooks (in the
desktop app: Review hooks, or Settings > Hooks).

The first install builds the database image and downloads about 1.2 GB of
model weights, so how long it takes depends mostly on your connection. The
installer prints the state of each service while it waits, for up to 30
minutes. If the wait ends before the download does, run the same command
again. The installer also stores 22 starter memories about working method;
add `--no-seed` to skip them.

`./verify.sh` runs six checks and ends with `All checks passed.` One of
them reads the hook files of Claude Code and Codex. It says which of Sill's
hooks are registered, and whether the interpreter, the script and the
settings file each command names are there. It runs nothing that a hook
file says. It then starts each registered hook script itself, once, on a
made-up event, with everything the script writes sent to a temporary
folder, and says whether the script ended cleanly. That does not show that
a client runs the hook. The same check ends by running `sill conversations
check`, for the optional
[search over your earlier conversations](docs/conversation-search.md).

Some things are left for you to do and are not failed checks: a connected
Claude Code or Codex has no hooks, Codex has no approval on record for
them yet, or the plugin that searches conversations is installed and its
search does not work. `./verify.sh` then still exits with status 0, lists
what is left under `TO DO`, and ends with a line that says so in place of
`All checks passed.` Where that plugin is simply not installed, one line
says so and nothing is left to do.

Then quit and reopen your client so that it loads the new tools. The
[client setup guide](docs/desktop-clients.md) covers each client's
settings file, permission prompts and what has been tested with it.

## Your first memory

Check that a memory survives into a new conversation.

1. In a first conversation, ask:

   > Use the Sill `remember` tool to store this synthetic test preference:
   > For imaginary moon maps, I prefer dotted orange gridlines. Return the
   > UUID from the tool result.

2. Note the UUID and close the conversation. Open a new one. Use a second
   client if you connected one.

3. Ask, without giving the answer:

   > Use the Sill `recall` tool to look up my synthetic preference for
   > imaginary moon maps. Report the content and the memory UUID from the
   > tool result.

The content and the UUID should match. If the assistant answers without
using Sill, select the Sill server in that client and ask again. The
[first-use runbook](docs/onboarding/README.md) has the diagnostics for
each step, and the steps that follow: a first reading, in which the
instance reads some of your work and offers names for itself; your charter
for it; the naming; a backfill that copies earlier conversations; and
scheduled work. [The first evening](docs/onboarding/first-evening.md) puts
the first of these in order for Claude Code and Codex.
Searching earlier conversations is a separate, optional step:
[Searching your earlier conversations](docs/conversation-search.md).

After that, use it in ordinary language. Ask the assistant to recall what
it knows at the start of a task. Ask it to remember a decision when you
want one kept.

## How your assistant uses it

Sill adds 39 tools to the assistant. The two that matter day to day are
`remember`, which stores a memory, and `recall`, which searches by meaning
and by wording together. The rest read and link memories, track goals, and
record when a memory replaces an older one.

To read a whole memory, your assistant can give `recall_by_id` the
short `id=` from a prompt's recall block. It can fetch several at once
with `recall_batch`. Both accept a full UUID or at least eight hexadecimal
digits from the start of one, provided no other memory's ID, archived or
not, starts with the same digits. Both return full UUIDs. Neither returns
an archived memory: given the ID of one, they say it is archived, give its
full UUID and say how to read it. Tools that change or link memories,
including `forget`, `update_importance` and `connect`, require full UUIDs.

In Claude Desktop no memory reaches the assistant unless it looks. Sill
asks it to look once before the first piece of work on your own material in
a conversation, and to store what a later conversation will need when you
settle it: a decision, a standing preference. You can always ask for either. In Claude Code and Codex CLI you can add
[hooks](#hooks-for-claude-code-and-codex) that recall on every prompt and
check what gets written.

You can also work from a terminal:

```bash
sill notice --help    # store one memory deliberately
sill show <memory-id> # read one memory whole, by full UUID or short ID
```

`sill notice` requires `--speaker`, because a memory with no speaker cannot
later be told apart from anyone else's.

`sill show` takes the same IDs as `recall_by_id`. It prints an archived
memory too, under a first line that says it is archived, since when, and
the reason if one was recorded.

If the shell answers `command not found`, the folder the commands were
installed in is not on your `PATH`. Without pipx that folder is
`~/.local/bin`, which a Mac's default `PATH` leaves out. The installer says
so on its last line when that is the case. Add it in your shell profile and
open a new terminal:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

For a SQL shell on the store, with the default names:

```bash
docker exec -it sill_db psql -U sill -d sill
```

## Where your memories live

The store is a PostgreSQL database in a Docker volume, named
`backend_postgres_data` by default. It listens on `127.0.0.1` only and has
no password, so programs on your computer can reach it and other machines
cannot.

To take a backup at any time, with the default names:

```bash
docker exec sill_db pg_dump -U sill -d sill | gzip > sill-backup.sql.gz
```

The file holds your memories as plain SQL, so keep it private.
[Restoring a backup](docs/RESTORE.md) has steps of its own; read it before
you need it.

## Upgrading

Close the apps connected to Sill. Both the hook scripts and the memory server
change. Each app keeps running the old server until you restart it. Stop any
[scheduled sessions or ChatGPT tunnel](docs/UPGRADING.md#before-you-start)
you set up. Leave Sill's Docker containers running, including the
worker that maintains your memories.

In your existing checkout, run `git pull` on `main`. If you're on the
v0.3.0, v0.3.1 or v0.3.2 tag, run `git fetch --tags` and then
`git checkout v0.3.3`.

Use your original `--client` and `--hooks-for` options on both commands.
This example connects both CLIs. `--hooks-for` takes one project.
Substitute your project directory or omit `--hooks-for` if you have
only home hooks or no hooks. The dry run shows what would change in the
project's Claude Code and Codex hook files. The upgrade writes each file
marked `DRY: would refresh` and skips any marked `Leaving … untouched`.

```bash
./upgrade.sh --dry-run --client claude-code --client codex --hooks-for /path/to/project
```

The dry run leaves your installation alone. From v0.3.0, v0.3.1 or v0.3.2,
expect `0 pending migrations.` There is no database change. If the dry
run fails or the count is missing or different,
[stop and check why](docs/UPGRADING.md#if-it-stops). Otherwise, review
any proposed [hook changes](#hooks-for-claude-code-and-codex) and run
the same command without `--dry-run`.

```bash
./upgrade.sh --client claude-code --client codex --hooks-for /path/to/project
```

Before changing the package, services or data, `upgrade.sh` saves a
private, compressed SQL copy of your database in `backups/` for data
recovery. See [what to do if the upgrade stops](docs/UPGRADING.md#if-it-stops)
and [how to go back](docs/UPGRADING.md#returning-to-v030-v031-or-v032).
The script then reinstalls Sill, stops and replaces the worker and runs
`./verify.sh --no-seed --no-hooks`.

Run the `./verify.sh` command the upgrade prints to check your hooks and
conversation search. The fourth check in `./verify.sh` lists any steps
for you under `TO DO`.
Restart your clients and any tunnel, then repeat the
[memory check](#your-first-memory) before resuming scheduled sessions.

If you are coming from v0.1.0, check that Claude Code registers Sill in
`~/.claude.json`. Claude Code never reads the older `~/.claude/.mcp.json`.

### Coming from v0.2

The dry run stops and tells you what it needs. Expect up to two flags,
which you add to both commands:

- `--adopt-legacy`, because v0.2 registered a bare `sill-mcp` that did not
  say which database it meant. Confirm that it is this one first.
- `--archive-duplicates`, if the same content was stored twice by the same
  speaker. v0.3 keeps one live copy. The dry run lists each pair. This flag
  archives the newer copy of each after the backup; archived memories stay
  in the database.

```bash
./upgrade.sh --adopt-legacy --archive-duplicates --dry-run
./upgrade.sh --adopt-legacy --archive-duplicates
```

Two more things happen without a flag:

- If you ran on defaults you have no `backend/.env`. The upgrade creates a
  private one and records which embedding model your memories were indexed
  with.
- A v0.2 database accepts connections from other machines on your network
  without a password. The upgrade closes that, as described next.

### Closing the database port

v0.2 published the database on every network interface, with no password
and no restart policy. That setting is fixed when a container is created,
so the upgrade replaces the container and nothing else. After the backup,
and before anything else changes, it:

1. stops the database;
2. copies its data to a second Docker volume named
   `<volume>_before_<backup timestamp>`;
3. starts a new container from the same image on the same data, reachable
   from this machine only, and waits for it to be healthy.

If any of that fails, the upgrade stops before migrating anything and says
whether the database is running again or how to start it.

The second volume is your database exactly as it was before the upgrade.
Keep it until you trust the upgraded store, then remove it:

```bash
docker volume ls --filter name=_before_
docker volume rm <that volume>
```

To keep the database reachable from other machines, set
`SILL_BIND_ADDR=0.0.0.0` in `backend/.env` before upgrading.

The [upgrade guide](docs/UPGRADING.md) has the rest: every step in order,
what to do if the upgrade stops, how the embedding model is identified,
and the case where the upgrade declines to replace the container.

## Hooks for Claude Code and Codex

Hooks are optional and apply to the two command-line clients. They recall
relevant memories when you submit a prompt, check the attribution of what
gets stored, and watch for a few patterns in replies.
[Hooks](docs/hooks.md) describes each one and which client it runs in.

The prompt hook's `[TIME]` line counts messages you typed. Your terminal
shows `msg #2 this session · 7h 14m since your last message.` The
assistant sees the same count and gap as `typed user message #2 this
session · 7h 14m since the previous typed message.`

Once your instance has an [identity card](docs/identity.md) with a name
or your name in it, the assistant's context opens with one more line,
ahead of the `[TIME]` line, such as `[IDENTITY] You are Ada, the Sill
instance that works with Grace. Your charter: /home/grace/notes/charter.md.`
It is read from the card at every prompt, so every session that Sill's
hooks reach is told whatever of these the card holds: its name, what to
call you, where its charter is.
Which sessions those are is the choice further down: one project, or
every project. Your terminal summary does not show it. To see that a
session has it, ask the assistant who it is; `sill identity show` prints
the card the line is read from.

Your summary shows relative ages. The assistant sees the local date
Sill stored each memory (`stored=2026-12-26`), when available.
`on="..."` quotes the part of a long message, name or phrase that
prompted recall. When the hook searches for several names together,
it labels each row with the names it recognises in that memory. If it
recognises none, it quotes the list. By default a long message gets
up to five rows in total. Quoted phrases can add up to three more.
A missing topic can still be worth looking up.

Ordinary recall uses your message. In Claude Code it can also use
the previous exchange. The heading says when it did. This applies
to unmarked rows even when the hook tried a long message part by
part first and found nothing.

You choose where they apply:

```bash
./install.sh --client claude-code --client codex --scope home                  # every project
./install.sh --client claude-code --client codex --hooks-for /path/to/project  # that project only
```

Hooks are wired for the clients you name with `--client`. If you leave it
out, they are wired for the Claude Code and Codex CLIs the installer finds.
With neither flag no hooks are wired, and the installer's last lines say so.

With `--hooks-for`, hooks go into that project's
`.claude/settings.local.json` and `.codex/hooks.json`. Other projects are
untouched, and each new project needs its own run. Both files hold paths
on your machine, so keep them out of version control. The Sill server
itself is registered for each connected client as a whole, so that client's
sessions in any project still have the memory tools, and Sill's
instructions ask the assistant to use them there too. Only the hooks are
per project.

With `--scope home`, hooks go into `~/.claude/settings.json` and
`~/.codex/hooks.json`, and a short instructions block is added to
`~/.claude/CLAUDE.md` without touching what is already there. If you have
set `CODEX_HOME`, the Codex hooks go into `$CODEX_HOME/hooks.json`, beside
the `config.toml` that Codex reads. Every prompt
in every project then pays for a recall, and work in any project can reach
the one store.

Use one or the other. With both, in two separate files, Codex lists every
Sill hook twice and can run each one twice. The installer stops if you
give it both flags, and it leaves out a project's Codex file when your
home file already holds all of Sill's hooks. If the home file holds only
some of them, the project still gets its file, and the last lines name
the hooks that are then in both. A project's hook file that turns out to
be your home file, reached through a link or a `CODEX_HOME` set to the
project's own folder, is not written as a project's, and the installer
says so.

Codex runs a new or changed hook only after you approve it. Open Codex,
type `/hooks` and trust the Sill hooks (in the desktop app: Review hooks,
or Settings > Hooks). For a project, trust the project in Codex first:
until then Codex does not load its hooks at all.

If a hook file already holds hooks of your own, the installer adds Sill's
and keeps yours as they are. If a Codex file holds Sill hooks from an
earlier install that differ from this version's, or commands that name
Sill's hook scripts in some other form, the installer leaves it alone and
says so. A file it cannot read as JSON, one that has the same key twice
in one object, or one that holds a number it could not write back exactly
is named with the line, and nothing in it is changed. A
home hook file that is a link stays a link: the file it points to gets the
hooks. A project's hook file is never written through a link that leads out
of the project. A file it cannot write, or one marked read-only, is named
as well, and the rest of the install goes on.

`./verify.sh` reads the home files. For a project, run
`./verify.sh --hooks-for /path/to/project`. This also checks conversation
search for that project. It says which Sill hooks are
registered, whether what each command names is there, and how many Codex
has no approval on record for. It runs none of the commands in those files.
It starts Sill's own hook scripts once each, which shows that they start
and end cleanly under their interpreter, and does not show that a client
runs them. The installer's last lines give the `./verify.sh` command that
fits the install you ran.

The commands in the hook files are the same as in v0.3.2, so the dry run
should report `already up to date` for an unedited v0.3.2 project hook file.
If the file hasn't changed, your approval of those commands in Codex
still applies. The scripts those commands run are in the checkout and
change as soon as you update it. `upgrade.sh` leaves home hook files
and the Sill block in `~/.claude/CLAUDE.md` alone.
See [how to update that block](CHANGELOG.md#your-identity-card-and-home-instructions).
If you installed v0.3.0 with
`--scope home` and a different `CODEX_HOME`, move the Sill entries from
`~/.codex/hooks.json` into `$CODEX_HOME/hooks.json` by hand. Keep any
other hooks in both files.

To check and refresh another project's settings after the upgrade, run
these in order.

```bash
./upgrade.sh --hooks-for /path/to/project --hooks-only --dry-run
./upgrade.sh --hooks-for /path/to/project --hooks-only
```

`--hooks-only` skips the rest of the upgrade. If the output says
`Leaving … untouched`, review the proposed changes. To accept them, add
`--force-hooks` to the second command. If it says instead that the file
holds commands for Sill's hook scripts in another folder, remove those by
hand first: `--force-hooks` would add this version's hooks beside them.
Sill keeps other hooks and settings
such as `env SILL_RECALL_QUIET=1` before a hook command. In Codex CLI,
use `/hooks` to review and approve changed commands.
[Harness adapters](docs/adapters.md) explains hook trust.

Sill keeps memories, not whole conversations. To search what was said in
earlier conversations, add
[episodic-memory](https://github.com/obra/episodic-memory), a separate Claude
Code plugin that also covers Codex. The prompt hook finds it by itself, with
no setting, and shows a few lines from earlier conversations under the
memories it recalls: two by default. `sill conversations check` says whether
it is working and how to mend it if not. Read
[Searching your earlier conversations](docs/conversation-search.md) before
you install the plugin: it gives the two lines to type, and one hazard to
keep clear of on the day you install. Without the plugin, hooks recall from
Sill alone.

## Configuration

The defaults suit one person on one computer. Settings live in a private
`backend/.env`, which the installer creates if it is missing. To choose
settings before installing:

```bash
umask 077
cp -n backend/.env.example backend/.env
```

The usual reason to edit it is a port that is already in use: set
`POSTGRES_PORT` if something else has 5432.

The embedding model and its dimension are fixed when the store is created.
Changing them later is a migration of its own; see
[embedding profiles](docs/EMBEDDING-PROFILES.md). A new store can opt in to
search prompts with `--embedding-profile embeddinggemma-search-v1` at
install.

[Extending Sill](docs/extending.md) lists every `SILL_*` setting.

### Run a second Sill side by side

The Compose file names four containers, binds three host ports, and takes
its project name, which prefixes the volume names, from the directory it
runs in. That is `backend` for every clone. A second copy needs all of
them changed:

```bash
# backend/.env for the second copy
COMPOSE_PROJECT_NAME=sill-second               # volume prefix; default is "backend"
SILL_DB_CONTAINER=sill2_db
SILL_EMBEDDINGS_CONTAINER=sill2_embeddings
SILL_RABBITMQ_CONTAINER=sill2_rabbitmq
SILL_MAINTENANCE_WORKER_CONTAINER=sill2_maintenance_worker
POSTGRES_PORT=55432                            # 5432 belongs to the first copy
RABBITMQ_PORT=55672
RABBITMQ_MANAGEMENT_PORT=45672                 # must be 65535 or lower
```

Put these in `backend/.env` before you connect a client. `verify.sh`,
`upgrade.sh`, the MCP server and the hooks all read that file to find
their database.

## What gets installed

Four services run in Docker:

| Service | What it does |
|---|---|
| `db` | PostgreSQL 16 with pgvector and Apache AGE. Holds the memories. Container `sill_db`. |
| `embeddings` | Runs the `unsloth/embeddinggemma-300m` model locally to index text for search. |
| `rabbitmq` | Carries events for the maintenance worker. |
| `maintenance_worker` | Housekeeping: importance decay and drift tracking. |

Three commands are installed, through pipx if you have it and otherwise
into `~/.local/share/sill-venv` with links in `~/.local/bin`:

- `sill`, the command-line tool.
- `sill-mcp`, the server your client starts. Each client entry names it by
  full path, together with the settings file of the instance it belongs to.
- `sill-worker`, which runs inside the worker container.

Each session's `sill-mcp` opens connections to the store only when tools
need them. PostgreSQL allows 100 connections by default. If you see
“too many clients”, too many connections are open at once. Close unused
sessions or wait up to five minutes for idle connections to close, then
retry the call in the same session.
The second check in `./verify.sh` asks the server to read the store.

The `plugin/` directory holds 15 hook scripts, 8 rule files for reply
patterns and the templates for wiring them. The installer wires ten of the
scripts; [Hooks](docs/hooks.md) describes the other five, which you add by
hand if you want them. It is linked at
`~/.claude/plugins/local/sill-plugin`.

## Reflective beats

A beat is a session your assistant runs by itself on a timer: it reads,
decides, acts, stores what it found and writes a log. This is off unless
you write a `beats.json` and start `sill-worker --mode beat`.

Read the Permissions section of [the beats guide](docs/beats.md) before
you schedule anything. A command-line agent with no tool permissions has
every tool call refused and still exits successfully, so a schedule can run
indefinitely while doing nothing, and the schedule will not tell you.

## Checking, resetting and removing

```bash
./verify.sh                  # six checks; fails loudly if one does not pass
./reset.sh                   # deletes the database and starts fresh (asks first)
./uninstall.sh               # removes containers, volumes, commands and the plugin link
./uninstall.sh --keep-data   # the same, but keeps the volumes
```

`uninstall.sh` leaves your clients' settings alone and prints how to remove
the Sill entry from each.

## If something goes wrong

| What you see | What to do |
|---|---|
| The installer stops at Python. | It names the `python3` it found and its version. Install Python 3.10 or later and open a new terminal. |
| It waits a long time on `embeddings`. | The first start downloads the model. If the wait ends first, run the same install command again. |
| Port 5432 is already in use. | Set `POSTGRES_PORT` in `backend/.env` before installing. |
| Your client does not show the tools. | Quit and reopen it, then check that client's section of the [client setup guide](docs/desktop-clients.md). |
| A prompt shows `[sill] Store recall failed`. | Most often Sill's database is not answering. Start Docker (Docker Desktop or OrbStack), then run `./verify.sh`. After the computer restarts, the containers start again once Docker itself is running, unless you stopped them or changed their restart setting. |
| Claude Code or Codex does not recall on a prompt. | Run `./verify.sh`, with `--hooks-for /path/to/project` if the hooks are in one project and `--no-seed` if you installed with it. Its fourth check says which hooks are registered, whether their scripts start, and how many Codex has no approval on record for. Whether Codex is waiting for you to trust a hook again shows in Codex, under `/hooks`. |

To see the state of the services and what one of them logged:

```bash
docker compose -f backend/docker-compose.yml ps
docker compose -f backend/docker-compose.yml logs --tail 60 embeddings
```

## Documentation

- [Concepts](docs/concepts.md): what is in the database, what a memory
  records, how recall ranks results.
- [The first evening](docs/onboarding/first-evening.md): one page, in
  order, for Claude Code and Codex: install, hooks seen running, a memory
  that crosses clients, and the first reading and the name.
- [First-use runbook](docs/onboarding/README.md): the memory check above,
  then the first reading and the name, backfill, first beats and
  scheduling.
- [Searching your earlier conversations](docs/conversation-search.md): the
  separate plugin that does it, what to know before you install it, and
  `sill conversations check`.
- [Client setup](docs/desktop-clients.md): each client's settings file,
  what has been tested, and a private hosted route for ChatGPT.
- [Upgrade guide](docs/UPGRADING.md) and
  [restoring a backup](docs/RESTORE.md).
- [Hooks](docs/hooks.md) and [harness adapters](docs/adapters.md): what
  each hook does, and how support for a client is defined and tested.
- [Extending Sill](docs/extending.md): writing good memories, your own
  hooks and rule files, every setting.
- [Beats](docs/beats.md) and [identity](docs/identity.md): scheduled work
  and the instance's identity card.
- [Embedding profiles](docs/EMBEDDING-PROFILES.md): changing how text is
  indexed.
- [Release rehearsal for v0.3.0](docs/RELEASE-REHEARSAL.md).

## Credit

Sill was extracted from the agi-memory research project (William Taysom
and Sili). The schema and recall design have been in continuous use since
late 2025. Sill packages a sanitized core of it for reuse.

License: MIT. See `LICENSE`.
