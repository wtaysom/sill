# Changelog

All notable changes to Sill are recorded here. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/).

## v0.3.3 — 2027-01-02

### Upgrading from v0.3.2

For a first install, see the [README](README.md#install) and
[onboarding](docs/onboarding/README.md). If you use Claude Code and Codex
together, the new guide [The first evening](docs/onboarding/first-evening.md)
takes you from cloning Sill to naming your instance, the assistant that
uses this installation of Sill for memory.

You can also upgrade straight from v0.3.0 or v0.3.1. There were no
database changes in v0.3.1, v0.3.2 or v0.3.3. On hosted Linux, a first
install and the automatic upgrade rehearsal from v0.3.0 passed with
real Docker on amd64 and now on arm64.
No one has tried the upgrade on a Mac with real Docker.

If you use the `episodic-memory` plugin, the upgrade can turn on
[conversation search](#earlier-conversations-under-a-prompt) in Claude Code
and Codex. The hook searches all your conversations in the plugin's index,
so a line from one project can reach the model with a prompt in another.

To keep those lines off, set `SILL_RECALL_MAX_CONVERSATIONS=0` or
`SILL_EPISODIC_MEMORY_PATH=off` for the hook. Before restarting Claude Code,
put `"SILL_RECALL_MAX_CONVERSATIONS": "0"` in the `env` block of
`~/.claude/settings.json` (see [other ways to set hook variables,
including for Codex](docs/hooks.md#spontaneous-recall)).

Close the apps connected to Sill. Each app keeps its old memory server
until you restart it. Stop any
[scheduled sessions or ChatGPT tunnel](docs/UPGRADING.md#before-you-start).
Leave Sill's containers running.

The commands in the hook files are the same as in v0.3.2, so the dry run
should report `already up to date` for an unedited v0.3.2 project hook file.
If the file hasn't changed, your approval of those commands in Codex
still applies. The scripts those commands run are in the checkout and
change as soon as you update it.

Run `git status` in the checkout you installed from. If you see changes
of your own or a branch other than `main`, stop and look. On `main`, run
`git pull`. If you're on a release tag, run `git fetch --tags` and then
`git checkout v0.3.3`.

Use your [original options](docs/UPGRADING.md#find-your-clients-and-projects)
on both runs. Keep one `--client` for each app you connected. Replace
`/path/to/project` with your project folder. Omit `--hooks-for` if you
have only home hooks or no hooks.

```bash
./upgrade.sh --dry-run --client claude-code --client codex --hooks-for /path/to/project
```

Expect `0 pending migrations.` If the dry run fails or the count is missing
or different, [stop here](docs/UPGRADING.md#if-it-stops). Otherwise, review
any proposed [hook changes](docs/UPGRADING.md#hooks) and run the upgrade.

```bash
./upgrade.sh --client claude-code --client codex --hooks-for /path/to/project
```

The upgrade saves a private copy of your database in `backups/` before
reinstalling Sill and replacing the worker. See
[what to do if the upgrade stops](docs/UPGRADING.md#if-it-stops) and
[how to go back](docs/UPGRADING.md#returning-to-v030-v031-or-v032).

The upgrade runs `./verify.sh --no-seed --no-hooks`. **Run the `./verify.sh`
command the upgrade prints** to check your hooks. For the example above,
that's `./verify.sh --no-seed --hooks-for /path/to/project`.

The fourth check in `./verify.sh`, `Check 4/6: hooks`, reads each client's
hook files. It starts Sill's own scripts on made-up events without running
commands from those files. Then it runs `sill conversations check`. With
`--hooks-for`, it checks conversation search for that project. Follow any
steps under `TO DO`. They don't count as failures.

The upgrade leaves home hook files from `./install.sh --scope home` alone.
[Check other projects one at a time](README.md#hooks-for-claude-code-and-codex).

Restart your clients and any tunnel. In Codex, approve only new or changed
commands under `/hooks`. Repeat the [memory check](README.md#your-first-memory)
before resuming scheduled sessions.

If you set `SILL_EPISODIC_MEMORY_PATH` and no longer see past conversations,
run `sill conversations check` and look for `Index`. In v0.3.2 the hook
told the plugin which folder to use. It now follows the plugin's own
settings and skips the search if the index file is missing or empty.
The check shows the path even then.

### Earlier conversations under a prompt

If you have the separate `episodic-memory` plugin enabled in Claude Code,
Sill now finds it in both Claude Code and Codex. Even if you never set
anything, you may see up to two lines from earlier conversations under
a prompt. By default Sill requires a match of at least 70% by the
plugin's own measure. The lines are the openings of your own messages.
Sill skips the conversation you're in and never shows the plugin's summaries.

If you set `SILL_EPISODIC_MEMORY_PATH` to the plugin's path, it still works.
Remove it to let Sill follow Claude Code's settings, including the off switch.

If a search fails, the hook shows a one-line warning once per session.
If a search hits its time limit (10 seconds by default), the hook stops
it and announces a pause for that session. Both the warning and the pause
expire after 12 hours. If Sill can't tell whether the plugin is enabled,
it skips the search silently. `sill conversations check` explains the
problem and what to do.

Before installing the plugin, read
[Searching your earlier conversations](docs/conversation-search.md#before-you-install-one-hazard).
Opening the plugin's own files in a conversation can keep that whole
conversation out of the index.

The plugin still writes summaries for itself at each sync unless you
[turn them off in `~/.claude/settings.json`](docs/conversation-search.md#summaries).
Its documentation says summarizing Claude Code conversations counts
against your Claude usage. `sill conversations sync` indexes conversations
now and skips summaries by default.

### Your identity card and home instructions

`sill identity show` prints your identity card. If the card holds your
name or your instance's, the assistant's context from the hook now
starts with an `[IDENTITY]` line at every prompt.
Your terminal summary omits it. Use `sill identity set --person "your name"`
to record what to call you.

Your charter is your own statement of what your instance is for.
If `sill identity show` says the charter path lacks its folder, run
`sill identity set --charter <full path>` once with the full path to
your charter. If you use a custom `SILL_STATE_DIR`, start each client
with the same setting so the hook reads the same card. See
[How a session learns who it is](docs/identity.md#how-a-session-learns-who-it-is).

The [authorship checks](docs/hooks.md#attribution-check) on memories and
replies now use the two names on the card in place of two fixed names.
The memory check labels claims `[instance-attribution]`,
`[person-attribution]` or `[quoted-person]`. For example, if your name
on the card is Nessa, “Nessa wrote the ferry timetable” gets
`[person-attribution]`. The reply check still says `authorship-attribution`.

If you installed with `--scope home`, the upgrade leaves the Sill block
in `~/.claude/CLAUDE.md` alone. Its `sill notice` example makes `--speaker`
look optional. The command requires it.

To update the block by hand, select from `<!-- sill:home-scope-ambient -->`
through the line ending in `that's a hand-edit.` There is no closing
marker. Replace that selection with all of
[`plugin/claude.home.md.template`](plugin/claude.home.md.template),
including its first line. Keep any instructions you added after the block.

### The memory server

In a client without hooks, the server now asks your assistant to look
in the store before it first works on your own material in a conversation.
When you settle something a later session will need, the assistant is
asked to save it in that same turn.

When your assistant asks for an archived memory by ID, the server says
it's archived and gives the command to read it. `sill show` prints the
whole memory marked archived, with the date and any recorded reason.
A tool that needs the full ID now says so if given a short one.

### If you install again

`./install.sh --client claude-code --client codex --scope home` connects
both clients and adds hooks for every project. If you select only one
client, only that client gets hooks. The installer now reports the memory
server and hook files for each client and explains how to approve hooks
in Codex. `./uninstall.sh` lists what remains for you to remove by hand.

### Known limits

- One live Claude Code session ran all ten hooks as installed, but no one
  has tried this release in a live Codex session.
- No one has completed a fresh install of this release on a Mac.
- On a hosted Intel Mac with Docker in a virtual machine, the services
  started but one was still unhealthy after 257 seconds and the install stopped.
- If a first install stops at step 4 with an `unhealthy` service on a slow
  or busy machine, try waiting a minute and repeating the same command
  (this retry hasn't been tested).
- Codex skips new or changed hooks until you approve them under `/hooks`,
  and only Codex can tell whether a saved approval still matches the command.
- If you moved the checkout, installing for Claude Code or upgrading with
  `--force-hooks` can add hooks beside the old ones, which the check asks
  you to remove by hand.
- `./verify.sh` can say `All checks passed.` with neither command-line
  client connected.
- On an Intel Mac, pipx using uv may still need a Rust compiler.
- Conversation search keeps just the last failure for each client, so
  one session's search can make another session's failure look resolved.
- A search that finishes just inside its time limit can delay every prompt.
- The hook skips conversation search on prompts with no session ID.
- Sill still writes the identity card in place, so an interrupted write
  can leave it incomplete.
- If a memory is archived during a batch lookup, a short ID shared by
  several memories can list it as `active` and its full ID in the same
  batch can say it `is archived`.

## v0.3.2 — 2027-01-01

### Upgrading from v0.3.1

There is no database change. You can also go straight from v0.3.0 to
v0.3.2 with these steps. If you do, the
[v0.3.1 notes below](#v031--2026-12-27) list what else changes.

The upgrade from v0.3.0 is rehearsed automatically on Linux.
No one has rehearsed this upgrade on a Mac with real Docker.
The dry run leaves your installation alone. Before changing the package,
services or data, `upgrade.sh` saves a private, compressed SQL copy of your
database in `backups/` for data recovery. See
[what to do if the upgrade stops](docs/UPGRADING.md#if-it-stops) and
[how to go back to v0.3.1 or v0.3.0](docs/UPGRADING.md#returning-to-v030-or-v031).

Close the apps connected to Sill. This release changes the memory server.
Each app keeps running the old server until you restart it. Stop any
[scheduled sessions or ChatGPT tunnel](docs/UPGRADING.md#before-you-start)
you set up. Leave Sill's Docker containers running, including the
worker that maintains your memories.

Run `git status` in the Sill checkout you installed from. On `main`, run
`git pull`. On the v0.3.1 or v0.3.0 tag, run `git fetch --tags` and then
`git checkout v0.3.2`.

Use your original `--client` and `--hooks-for` options on both runs.
[Find them in your settings](docs/UPGRADING.md#find-your-clients-and-projects).
This example uses Claude Code and Codex CLI. Keep only your clients
and substitute your project path. Omit `--hooks-for` if you have no
project hooks.

```bash
./upgrade.sh --dry-run --client claude-code --client codex --hooks-for /path/to/project
```

If the dry run fails or doesn't say `0 pending migrations.`,
[stop and check why](docs/UPGRADING.md#if-it-stops).

`--hooks-for` takes one project. The dry run shows what would change
in its Claude Code and Codex hook files. The upgrade writes each file
marked `DRY: would refresh` and skips any marked `Leaving … untouched`.
Review the changes to files it will write, then run the upgrade.

```bash
./upgrade.sh --client claude-code --client codex --hooks-for /path/to/project
```

The script reinstalls the package, stops and replaces the worker,
updates the selected client entries and checks the result.

Existing hooks run the new scripts in your checkout. For each other
project with hooks, run
`./upgrade.sh --hooks-only --hooks-for /path/to/that/project` afterwards.
For skipped files, [check the hook settings](docs/UPGRADING.md#hooks).

Restart your clients and any tunnel. In Codex CLI, use `/hooks` to
approve changed commands. Repeat the
[memory check](README.md#your-first-memory) before resuming scheduled sessions.

### In your terminal and client

On v0.3.1 each session's memory server opened ten connections at
startup. It now opens connections only when tools need them.
You can start a session while the store is full or offline
and retry a call in that session when the store recovers.
A client's `connected` mark means the server started. To check whether
the store answers, call a memory tool or run `./verify.sh`. Its second
check now asks the server to read the store.

- The server now flags a failed tool call as an error. When the store
  refuses the connection, cannot be reached, does not answer or drops
  the connection, the message says which. Other failures keep the
  store's own words. One exception is under Known limits below.
- A wrong password or a missing database now shows up on the first
  memory tool call instead of at server startup. If a batch stops part
  way through, the error says how many earlier operations completed.

### What you and your assistant see with Sill's hooks

- When the store is slow, the prompt hook can run out of time before
  sending all its queries. It counts those unsent queries as failures.
  When every query for your message fails, the assistant gets a
  `[RECALL UNAVAILABLE]` block and you see `[sill] Store recall failed.`
  If some queries fail, the assistant gets `[RECALL INCOMPLETE]` before
  any results and you see `[sill] Store recall incomplete` with the
  counts. Both messages point to the log. The prompt hook also tells
  you and the assistant when it shows previews because it could not
  fetch the full text.
- After your assistant writes or edits a file, a hook can search for
  memories related to the new text. It tells the assistant about each
  failed or incomplete search and usually shows any new matches. If its
  notice says `paused`, the hook stops searching for two minutes across
  all files in that session. After that, a later edit to the same file
  is searched again. If only the full text is unavailable, it shows
  previews and checks other files without pausing.

### Optional hooks and the recall diagnostic

Check your hook settings for `precompact-snapshot.py` and
`goodnight-checkpoint.py`. Neither runs by default.

- The snapshot hook keeps your existing orientation file
  when a query fails or the store has nothing for it. If the store
  returns no orientation data and the file already exists, the hook
  prints a warning on stderr. The Open Tensions section is gone. It
  never showed anything because its query named a table Sill never
  created.
- The goodnight hook used to say `written` even after a failed
  read. It now says `not done` and leaves the daily log alone. It says
  `incomplete` if it wrote the log but could not confirm a requested
  focus update, and `complete` otherwise. The hook now gives the
  assistant the same status it gives you. On a standard installation
  the hook can't save tomorrow's focus. If you set
  `SILL_GOODNIGHT_FOCUS_DRIVE`, unset it to avoid `incomplete` each
  time the hook writes the log.
- The installer sets `SILL_INSTANCE_ENV_FILE` in its hook commands.
  For either hook added by hand, check the command and its environment.
  If neither sets that variable, the hook now reads each memory,
  decision and goal whole. In v0.3.1 a line break or a `|` in the text
  cut it short.
  The snapshot writes one line per memory, decision or goal in the
  orientation file. The goodnight hook writes one per memory in the daily log.
  Both hooks now replace line breaks with spaces in these entries.
- The `backend/scripts/recall_lib.py` diagnostic exits 1 if all queries
  fail. A partial search prints the results it has and exits 1 unless
  it found the requested `--memory-id`, in which case it exits 0.
  A fully answered search still exits 0, even with no matches.

### Known limits

We haven't checked how Claude Code, Codex or other clients display
a tool result flagged as an error or a `connected` mark.

The server sometimes says `the connection to the memory store was lost`
even though it never finished connecting.

If the store accepts a connection but never answers, the call reports
this after about a minute. Each retry waits just as long.

## v0.3.1 — 2026-12-27

### Upgrading from v0.3.0

There is no database change. The upgrade rehearsal runs on Linux.
No one has rehearsed this upgrade on a Mac with real Docker.

Close the apps connected to Sill and stop any
[scheduled sessions or ChatGPT tunnel](docs/UPGRADING.md#before-you-start)
you set up. Leave Sill's Docker containers running.

In your Sill checkout, `git status` shows `On branch main` or
`HEAD detached at v0.3.0`. On `main`, run `git pull`. On the v0.3.0
tag, run `git fetch --tags` and then `git checkout v0.3.1`.

Use your original `--client` and `--hooks-for` options on both runs.
[Find them in your settings](docs/UPGRADING.md#find-your-clients-and-projects).
This example is for Claude Code and Codex CLI. Keep only your clients
and substitute your project path. Omit `--hooks-for` if you have no
project hooks. It takes one project: for each other project with hooks,
run `./upgrade.sh --hooks-only --hooks-for /path/to/that/project`
afterwards.

```bash
./upgrade.sh --dry-run --client claude-code --client codex --hooks-for /path/to/project
```

If the dry run fails or doesn't say `0 pending migrations.`,
[stop and check why](docs/UPGRADING.md#if-it-stops).
Otherwise, review any proposed hook changes and run the upgrade.

```bash
./upgrade.sh --client claude-code --client codex --hooks-for /path/to/project
```

Before it changes anything, Sill saves a private, compressed SQL copy of
your database in `backups/`.
It reinstalls the package, replaces the Docker worker that maintains
your memories, updates the selected client entries and checks the result.

Existing hooks run the new scripts in your checkout automatically.
Check their settings in two cases.

- If `--hooks-for` reports `Leaving … untouched` for either client,
  the upgrade skips that file. [When to use `--force-hooks`](docs/UPGRADING.md#hooks)
- If you used `--scope home` with a custom `CODEX_HOME`, move Sill's
  entries from `~/.codex/hooks.json` into `$CODEX_HOME/hooks.json` by hand.
  Keep other hooks in both files. The upgrade leaves home hooks alone.

Restart your clients and any tunnel. In Codex CLI, use `/hooks` to
review and approve changed commands. Repeat the
[memory check](README.md#your-first-memory) before resuming scheduled sessions.
If the upgrade or the check fails, see how to
[reinstall v0.3.0 with the same database](docs/UPGRADING.md#if-it-stops).

### In your terminal

With the prompt hook enabled, `[TIME]` still shows
`msg #2 this session · 7h 14m since your last message.` It now counts
your messages in this session's Claude Code or Codex transcript.
Another session or a background task used to reset the count or gap.
On the first message or without a readable transcript, Sill measures
the gap from your last message in this project, even in another session.

Automatic updates from background tasks say
`not a typed message` and leave the count and gap alone.
For queued messages Sill uses the recorded send time when available.

Memory ages such as “today” now work on Python 3.10 even when PostgreSQL
trims zeros from a timestamp.

### What your assistant sees

**Long messages now get recall.** When you type more than 2,000
characters, the hook searches parts of your message separately,
giving your questions priority. It used to skip the whole message
to avoid timeouts, even though Sill already limits each search to
1,000 characters before it reaches the embedding model. Long automated
notices still get just the clock.

Claude can put `<pasted_content>` tags around a report you paste.
Sill can find your question after the report even with one paste inside
another. It also reads your request if Claude wraps your whole message
in those tags and adds a reminder afterwards. It skips notes Claude
puts before your message when your own words meet the minimum length
(20 characters by default).

We chose how to split long messages by [comparing five methods](docs/hooks.md#spontaneous-recall)
in a blind test on 24 messages from one person. The test used a different
search, so it doesn't measure how well Sill finds memories.

**Names and quoted phrases.** Ask whether Tessa Wold repaired the
ferry and Sill can find a memory about her that never mentions the
ferry. Sill still needs three different keywords after it drops common
words. “What about Tessa Wold?” has only two.

- In messages up to 2,000 characters, Sill looks up names separately.
  With a limit of two or more memories, the best name match can replace
  the last result if it's similar enough to your question. With a limit
  of one, Sill tries names only if the usual search found nothing.
- In longer messages Sill searches names together. If it finds
  nothing and time remains, it tries the opening and keywords.
  It can then look up individual names from the opening.
- In short and long messages, Sill looks up phrases of two to six
  words in straight or curly double quotes. It skips phrases in tagged
  pastes, even pastes cut off at 200,000 characters. Phrase matches
  can add up to three memories.

These lookups share the usual 15 seconds for finding memories. Sill
skips them if all the main searches fail. The match thresholds were
chosen on one person's store with one embedding model. We don't know
how well they work elsewhere.

To turn off both extra searches, put
`env SILL_RECALL_NAME_LOOKUPS=0 SILL_RECALL_QUOTED_LOOKUPS=0` before
the existing prompt hook command. Use either setting alone to turn
off just that search. To exclude words from individual name searches,
list them in `SILL_RECALL_COMMON_NAMES`.
[Hook settings](docs/hooks.md#spontaneous-recall)

**Reading the recall block.** Your assistant's clock now says
`typed user message #2 this session · 7h 14m since the previous typed message.`

- A search for the surname alone gives the label `on="Wold"`. A
  phrase can add another label even if its words appear apart.
  When a title matches exactly, the excerpt keeps it intact and
  uses spare room for text around words from your question.
- When Sill searches a long message in parts, `on="..."` quotes the
  part, name or phrase behind each result. The heading gives one
  limit for the whole message (five memories by default) and counts
  extra phrase matches separately. A missing topic may still be
  worth looking up.
- When Sill searches with the opening and keywords, the heading says
  if it also used the previous exchange. That can explain an unlabelled
  memory. Only Claude Code transcripts supply that exchange.
- `stored=` gives the local date Sill saved the memory, when known.
  `imp=` still gives its importance. If you raise the result limit,
  the extra detail can leave room for fewer memories.
- Different searches use different scales, so Sill leaves scores out
  of your terminal summary and the recall your assistant sees when
  you send a message or it writes a file.

**Short IDs now work.** Your assistant can read whole memories by
giving the eight characters after `id=` to `recall_by_id`, or several
IDs to `recall_batch`. Both used to reject them. If several unarchived
memories match, Sill asks for more digits or the full UUID. Changing
or linking a memory still requires its full UUID.

### Fixes

**Prompt hook**

- If Sill can't fetch the full text, it still shows excerpts from
  the memories the original search found. If only the name or phrase
  searches found anything, it shows those excerpts instead.
- Claude Code could replace a long recall block with a file path
  and a short extract. Sill now drops memories from the end to stay
  below 10,000 characters and counts only those shown.
- A failed conversation search now logs only the kind of error,
  keeping the query out of the error report. The hook makes its log
  private even if it already exists, since it still records keywords
  and the first 100 characters of prompts it searches.
- The hook now skips malformed transcript text and exits quietly on
  oversized integers. A Unicode line separator in a memory no longer
  breaks a search.
- If there's no project directory and the app sends a working
  directory that isn't text, the hook now uses its own working
  directory. No app is known to have sent this input.
- The limit for nested JSON objects and lists is now 128 on every
  Python version, counting the outermost as one. Message length doesn't
  count toward it. Beyond that depth the hook skips the prompt or
  recall rejects the affected result. For scheduled sessions (beats),
  Sill reports `unchecked` if the session record exceeds the limit.

**Installer and upgrade**

- A setting before a hook command, such as `env SILL_RECALL_QUIET=1`,
  used to trigger an edit warning and disappear with `--force-hooks`.
  A refresh now keeps it.
- With a custom `CODEX_HOME`, home installs used to put hooks in a
  directory Codex ignored. They now go beside `config.toml`.
- Without pipx, the installer links `sill` into `~/.local/bin`, which
  a Mac's default `PATH` leaves out. If your shell can't find it there,
  the installer and README now show what to add to your shell profile.

**Documentation**

The README and `sill db psql` now give the Docker command for opening
a SQL shell, something `sill db psql` itself never did. The
[hooks guide](docs/hooks.md#write-recall) now covers all 15 hooks,
including `write-recall`, part of the default set since v0.3.0.

## v0.3.0 — 2026-11-15

See the [release rehearsal](docs/RELEASE-REHEARSAL.md) for what was tested
and what was not.

### Added

- **Install and connect a selected instance.** Register Claude Code,
  Codex, or Claude Desktop on macOS with `--client`, or connect a client
  later with `sill connect`. Each local entry uses the selected instance's
  env file. The [first-use runbook](docs/onboarding/README.md) starts with
  remembering and retrieving the same synthetic memory from separate
  sessions.
- **Preserve more context about memory writes.** Atomic creation records
  speaker, declared production and supersession metadata when supplied.
  Recall can filter by speaker before ranking. Goal transitions and commitment
  release have dedicated database operations.
- **Opt in to an embedding search profile.** New stores can choose
  `--embedding-profile embeddinggemma-search-v1` with the pinned default
  model. Raw inputs remain the default. The profile migration stages
  vectors with resumable batches, an atomic activation and a rollback
  path. [Embedding profiles](docs/EMBEDDING-PROFILES.md)
- **Supervise Claude and Codex beat attempts.** One worker owns a rotation
  at a time. `sill-worker --mode beat --once` records a bounded attempt
  with a receipt and cleans up its agent process group on timeout or
  interruption. Standalone receipt, dateline and link checks audit
  selected Markdown files. [Beat worker](docs/beats.md)
- **Tell the connected model how to use memory.** The MCP server now sends
  short instructions when a client connects, and the `remember` and `recall`
  descriptions say what `speaker`, `force` and `production` mean. In a
  client without hooks these are all the model is told. The concepts guide
  gains a chapter on [memories as speech acts](docs/concepts.md#a-memory-is-a-speech-act).
- **Resolve repeated memories before upgrading.** v0.2 could keep the same
  content from the same speaker twice; v0.3 keeps one live copy. The dry
  run now lists each pair and stops before anything changes.
  `./upgrade.sh --archive-duplicates` archives the newer copy of each
  after the backup.
- **Verify AGE graphs after logical restore.** An explicit procedure for
  isolated PostgreSQL 16 / AGE 1.6 restore targets repairs retained source
  catalog OIDs, then checks every graph row through a fresh Cypher session.
  Source-data comparison is still required before recovery is accepted.
  [Isolated restore runbook](docs/RESTORE.md)

- **Configure spontaneous recall through the hook environment.** Set result
  counts, minimum prompt length and a fast recall score floor. Quiet mode
  hides the result list while preserving the time header, failure notices
  and model context. See [Hooks](docs/hooks.md#spontaneous-recall) for settings
  and ranges.

  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `feat/recall-noise-controls`.

### Changed

- **A README for a first-time reader.** It now starts with what Sill is,
  what you need and a first memory to try. The step-by-step upgrade detail
  moved to the [upgrade guide](docs/UPGRADING.md).
- **Upgrade the selected runtime.** `upgrade.sh` previews the plan,
  validates a backup and applies pending migrations, including 008–016,
  to the selected database. It reinstalls the package and recreates the
  maintenance worker. [Upgrade steps](README.md#upgrading)
- **Published ports bind to loopback by default.** An explicit
  `SILL_BIND_ADDR` selects a different bind address. Managed installs
  select a pinned embeddings image for the Docker engine architecture.
- **Use Bookworm for fresh database builds.** Managed upgrades and installer
  reruns preserve the validated existing database image and data volume to
  avoid an implicit collation change. Its OS/security state remains until a
  separate backed-up migration; direct Compose
  operations can bypass this preservation. [Upgrade steps](README.md#upgrading)
- **Track recall exposure and explicit use separately.** Search results
  record exposure, while explicit retrieval by ID records use. Recall
  results continue to report the Reciprocal Rank Fusion `score`.

### Fixed

- **Upgrade a default v0.2 install.** The upgrade no longer needs a
  `backend/.env` to exist; it creates an empty private one. It reads the
  loaded embedding snapshot from the service's model cache when TEI
  `/info` reports none, which is the case for every stack started without
  a revision.
- **`update_importance` works.** The function wrote its audit row to a
  schema where the table does not exist, so the MCP tool always failed.
  Migration 016 fixes the target.
- **Check the Python interpreter before installing.** `install.sh`,
  `upgrade.sh` and `verify.sh` stop with the path and version found when
  `python3` is older than 3.10. An old pipx default interpreter is
  overridden for the install, and a fallback environment left by an older
  or removed Python is rebuilt.
- **Receipt audit on Python 3.10.** The Docker route parsed the store's
  timestamps in a form 3.10 rejects and reported every lookup as an
  unreachable store.

- **Failed store recall is visible.** The hook reports query errors, a missing
  Docker executable and timeouts in the host's status message, with details in
  the local log. The turn continues and any conversation results remain available.
  Successful queries with no results produce no failure warning.

  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `fix/visible-store-outage`.

- **Close the database port an older install left open.** v0.2 published
  PostgreSQL on every network interface with trust authentication and no
  restart policy, and an upgraded store kept that container. `upgrade.sh`
  now says so in the dry run, then stops the database, keeps a second copy
  of its data volume, and starts a new container from the same image on the
  same volume, published on `127.0.0.1` only and restarting unless stopped.
  Set `SILL_BIND_ADDR=0.0.0.0` first to keep it reachable from other
  machines. [Closing the database port](docs/UPGRADING.md#closing-the-database-port)
- **Compose services resume after the container engine restarts.** The
  database, embeddings, RabbitMQ and maintenance worker use `unless-stopped`
  and honor a deliberate `docker compose stop`. Set `SILL_RESTART_POLICY=no` to
  start the stack manually. The container engine must be running.

  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `feat/restart-policy`.

- **Keep the root `beats.json` local.** Git ignores the operator's copy. The
  tracked template is still available at `backend/beats.example.json`.

  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)).

## v0.2.1 — 2026-08-06

### Upgrading from v0.2.0

**Breaking, if you read `recall`'s output programmatically.** The MCP
`recall` result's per-memory `similarity` key is now `score` — the field
is serialized by name (`asdict`), so the rename reaches the wire. Same
value, honest name; see the Fixed entry for why the old one was actively
misleading. Nothing inside Sill reads the old key, but a script or agent
of yours that does will see `None`/`KeyError` rather than a wrong number.

**Re-render your hook wiring.** Two fixes below are in
`plugin/codex.hooks.json.template`'s **matchers**, which are copied into
your project's config at install time — updating the code alone leaves
the old matchers in place, and a `shell` / `shell_command` call still
never reaches a hook:

```bash
./upgrade.sh --hooks-for <project> --hooks-only --force-hooks
```

On Codex this changes the hook commands' recorded config, so Codex will
ask you to re-approve them (it SHA-256-pins each one — see
`docs/adapters.md`).

**If v0.2.0's installer already corrupted `~/.codex/config.toml`**, this
release fixes the installer but cannot repair a file it can no longer
parse. Check for the damage and remove the duplicate table by hand:

```bash
grep -n '^\[features\]' ~/.codex/config.toml
```

Two or more hits means the second one and its keys need folding into the
first. Codex refuses to start on that file, so this is worth checking
even if you are not sure the installer ever touched it.

### Added
- **The embeddings image and platform are operator-overridable**
  (`EMBEDDING_IMAGE`, `EMBEDDING_PLATFORM`). Defaults are unchanged —
  `cpu-1.8` on `linux/amd64`, byte-for-byte what v0.2.0 shipped — so an
  operator who sets nothing sees no difference. Both were previously
  hardcoded, which silently committed every arm64 host to running the
  embeddings server under emulation for the life of the install; that is
  the 903 s first boot the README already warns about, and it had no
  remedy short of editing a tracked file. Upstream publishes a native
  arm64 line, and `backend/.env` can now point at it. Documented in
  `backend/.env.example` and under README → Prerequisites → "Apple
  Silicon: the native image", including the two things that are easy to
  get wrong: the arm64 line is built from main rather than tagged
  releases (so it trades a pinned version for a rolling one), and it does
  not buy Metal — containers on macOS have no GPU access, so the win is
  the emulation tax alone. Pinned by
  `backend/tests/test_embeddings_image_override.py`.
  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `feat/arm64-embeddings`.
- **`SILL_BIND_ADDR` chooses which interface the published ports bind
  to.** Default `0.0.0.0` — exactly what an unprefixed Compose mapping
  already meant, so upgrading moves nobody's ports. The reason it is now
  a decision rather than a default: `db` runs with
  `POSTGRES_HOST_AUTH_METHOD=trust` and asks for no password, so reaching
  5432 *is* superuser access to the entire memory store — plus outbound
  HTTP from inside the container network, since the db image carries
  `pgsql-http` — and RabbitMQ's management UI is published on 15672 with
  the credentials from `.env.example`. Nothing in a single-host install
  needs any of it off-box: the hooks reach Postgres by `docker exec` and
  the MCP server connects to localhost. `SILL_BIND_ADDR=127.0.0.1` in
  `backend/.env` closes all three. Pinned by
  `backend/tests/test_bind_addr_override.py`, including a guard that
  fails if a service starts publishing a fourth port without deciding
  about its bind address.
  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `feat/configurable-bind-addr`.

### Fixed
- **`install.sh` step 7 could corrupt `~/.codex/config.toml`.** When the
  file already carried a `[features]` section without a `hooks` key, the
  merge appended a *second* `[features]` table header. TOML forbids
  declaring a table twice, so the result was a config Codex could not
  parse — which doesn't degrade Codex, it stops it, taking every
  unrelated MCP server, plugin, and trusted-project entry in that file
  down with it. Step 7 printed `updated <path>` either way. Every Codex
  install that has ever set a feature flag was in range; the machine the
  code was written on had no `[features]` section at all, so the merge
  took the `else` branch and parsed fine. The key is now inserted into
  the existing section, and — as a backstop for any section layout the
  regexes read wrongly — the merged text is parsed before it is written,
  with a loud refusal and hand-edit instructions if it would not.
  Pinned by `backend/tests/test_codex_config_merge.py`.
  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `fix/codex-features-table`.
- **Seven live references still sent readers to `~/.claude/.mcp.json`.**
  v0.2.0 fixed the code — install.sh now registers the MCP server in
  `~/.claude.json`, which is the file Claude Code actually reads — but the
  docs were never swept, and the survivors sat in exactly the places
  someone looks when debugging a server that isn't connected: README's
  harness table, "What gets installed", and uninstall note;
  `docs/adapters.md`'s four-slot contract table; the phase-2 remedy in
  `docs/onboarding/01-install.md`; `uninstall.sh`'s on-screen hand-edit
  instructions; and `plugin/claude.home.md.template`, which `--scope
  home` installs into `~/.claude/CLAUDE.md`, teaching the dead path to
  every session in every directory. All now name `~/.claude.json`. The
  four deliberate mentions — this changelog, `docs/RELEASE-REHEARSAL.md`,
  README's upgrade note contrasting the two paths, and install.sh's
  warning comment — are unchanged, and
  `backend/tests/test_mcp_registry_path_docs.py` sweeps the tree so the
  distinction survives the next edit.
  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `docs/claude-json-path`.
- **`recall` reported rank position in a field named `similarity`.**
  `CognitiveMemory.recall()` selects `hybrid_recall`'s score — Reciprocal
  Rank Fusion at k=60, `1/(60+vector_rank) + 1/(60+fts_rank)` — and
  published it as `Memory.similarity`, which the MCP server serializes
  straight to the model. The `recall` tool meanwhile described itself as
  "semantic similarity (fast_recall)", naming a function it does not
  call. Observed live on a fresh install: a query whose best answer was
  an exact topical match returned `"similarity": 0.01639344262295082` —
  precisely 1/61, i.e. "ranked first", carrying nothing about how well it
  matched. An agent reading a *similarity* of 0.016 concludes the store
  found nothing and discards a bullseye; two results of very different
  quality at the same rank are indistinguishable. The field is now
  `score` on both `Memory` and `MemoryPreview`, and the tool description
  states the fusion used, that the number is not a cosine similarity, and
  the two landmark values (~0.0164 one list, ~0.0328 both) that make it
  legible. `format_context()` also printed it at two decimals, collapsing
  0.0164/0.0161/0.0159 to a single "0.02"; now four.
  `PartialActivation.cluster_similarity` and `best_memory_similarity` are
  untouched — those really are cosine. Pinned by
  `backend/tests/test_recall_score_semantics.py`, including a guard that
  fails if `hybrid_recall`'s k stops being 60 and the documented numbers
  go stale.

  *Wire-format change:* anything reading `similarity` off a `recall` or
  `recall_preview` result must read `score` instead.
  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `fix/recall-score-not-similarity`.
- **A memory stored seconds ago was labelled `-1d ago`.**
  `spontaneous-recall.py` split the UTC offset off Postgres's timestamp
  (`.split('+')[0]`), leaving a naive datetime that still held the *UTC*
  wall clock, then subtracted it from a naive *local* `datetime.now()`.
  Anywhere west of UTC that goes negative for anything recent — 18:25Z
  minus 11:25 PDT is -7h, whose `.days` is `-1` — so the age fell through
  the `days < 30` branch and printed `-1d ago`. Users east of UTC saw
  ages silently inflated instead. This is the recall header the model
  reads on *every prompt*, so it was wrong data injected into context.
  Ages are now computed as instants in UTC and clamped at zero, so clock
  skew cannot reintroduce a negative by another route. Timestamp parsing
  moved into `parse_db_timestamp()`, which normalizes Postgres's
  two-digit offset (`+00`) itself rather than relying on
  `datetime.fromisoformat`, which did not accept it until 3.11 — below
  this project's 3.10 floor. Pinned by
  `backend/tests/test_recall_age_timezone.py`, including a
  characterization test that reproduces the old arithmetic at a fixed
  UTC-7 observer so the defect is demonstrated rather than asserted.
  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `fix/recall-age-timezone`.
- **`verify.sh` check 6 never ran the conformance suite on a normal
  install.** It probed `python3 -c "import pytest"` and ran `python3 -m
  pytest` — but `install.sh` puts the backend in a pipx venv, or in
  `~/.local/share/sill-venv`, never in the system `python3`. So the probe
  failed on every ordinary install, check 6 always took its degraded
  capture-slot branch, and the full four-slot suite went unrun during
  verification while the check still printed `pass:`. Worse, the degraded
  branch's remedy told the operator to set `SILL_PYTHON` and install into
  it, and check 6 never read `SILL_PYTHON` — following the printed advice
  exactly could not change the outcome. Check 6 now resolves the
  interpreter the way `install.sh`'s `sill_python()` does, with an
  explicit `SILL_PYTHON` winning; it names the interpreter it chose, and
  the fallback advice names that same resolved path (offering `pipx
  inject` when the install is pipx-based) instead of a shell incantation
  that only reproduces the guess. Pinned by
  `backend/tests/test_verify_conformance_interpreter.py`, including a
  test that fails if verify.sh's resolution order drifts from
  install.sh's.
  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `fix/verify-honors-sill-python`.
- **Five readers of the renamed `similarity` field were missed.**
  `backend/memory_tools.py` kept five `m.similarity` accesses through the
  rename above, each an `AttributeError` the moment that code runs. The
  module is dead code and a shipped `py-module` both, so the smoke test
  imported it — which never executes an attribute access — and nothing
  else called it. Now reads `m.score`, with a source sweep in
  `test_recall_score_semantics.py` that fails on any shipped module still
  reading the old attribute.
- **The changelog-freshness test forbade an `Unreleased` section.** It
  read everything above the v0.1.0 heading, so the standard Keep a Changelog
  place for landed-but-unshipped work — the format this file's own header
  claims to follow — failed CI. The next change to this repo could
  therefore either go undocumented or edit a released section; the author
  of the Codex-vocabulary fixes below hit exactly that bind and cut a
  version number to escape it. The assertion is now scoped to the v0.2.0
  section, which is what it was ever really about.
  Contributed by Adeh DeSandies ([@adevadeh](https://github.com/adevadeh)), branch `fix/changelog-unreleased-section`.

Codex's tool vocabulary was derived by hand for v0.2.0. A census of 309
real Codex rollout transcripts (`~/.codex/sessions`) falsified three parts
of it — the procedure is in `docs/adapters.md` ("What's version-fragile"),
and it is worth re-running against your own sessions after a Codex upgrade.
- **Two Codex shell tools were invisible.** `shell` (314 calls in the
  census) and `shell_command` (355) were in neither the hook matchers nor
  `_SHELL_NAMES`, so `shell-idiom-guard`, `attribution-check`, and
  `state-language-check` never saw them — the same "documented as
  supported, inert in practice" failure v0.2.0 fixed for `exec`/
  `exec_command`, recurring for two more names.
- **`exec_command`'s command was unreadable.** It carries the command
  under `cmd` (1,246/1,246 real calls), not `command`, so
  `_harness.shell_command` returned `None` for every real call — every
  shell-scanning hook saw an empty command on the most-used Codex shell
  tool.
- **`shell` passes an argv list**, not a string
  (`['bash','-lc','echo === && ls']`, 314/314). A list read as "no
  command" at all. It is now rendered one element per line, which keeps a
  `-c`/`-lc` script element in command position — space-joining it would
  fabricate a shell line nobody ran and hide a real `echo =` trap from
  `shell-idiom-guard`'s (correctly) position-anchored regex.
- **`join_mcp_name` doubled the separator** for namespaces that already
  end in one: `mcp__episodic_memory__` + `search` produced
  `mcp__episodic_memory____search`. Current consumers filter by substring,
  so nothing misbehaved; an exact-name match would have missed.

### Confirmed

- `custom_tool_call`'s field shape (`call_id`/`name`/`input`), carried as
  **unverified** since the adapter work began, is confirmed by the same
  census: 1,314 records, `input` always a string, names `exec` (1,188) and
  `apply_patch` (126). Also recorded, because it is not guessable:
  `exec`'s `input` is a JavaScript program that calls other tools, not a
  shell line.


## v0.2.0 — 2026-08-05

### Upgrading from v0.1.0

**Four things bite silently if you stop at `git pull` — read this before
you do.** In order: `git pull`; `./install.sh` (idempotent — reinstalls
the backend and fixes MCP registration, items 1–2 below); `./upgrade.sh
--hooks-for /path/to/project` (backs up, migrates the schema, and
refreshes a stale Codex hook set, items 3–4 below; it runs `verify.sh`
itself at the end).

1. **The MCP server did not run on a fresh v0.2.0 install.** An unpinned
   `mcp>=1.0.0` resolved to mcp 2.x, which removed the
   `Server.list_tools()` API `sill-mcp` registers through, so it died at
   startup with `'Server' object has no attribute 'list_tools'` — while
   `verify.sh` still reported green, because that check only ran
   `sill-mcp --help`, which exits before the MCP SDK loads. Now pinned
   `mcp>=1.0.0,<2`; `verify.sh` check 2 performs a real `initialize`
   handshake instead. Existing installs may already be broken —
   reinstalling the backend (`./install.sh`) and re-running `verify.sh`
   confirms it either way.
2. **`install.sh` registered the MCP server where Claude Code never
   looks.** It wrote `~/.claude/.mcp.json`; the real user-scope registry
   is `~/.claude.json`. An install that reported success may never have
   registered the server at all. `./install.sh` is idempotent and now
   runs `claude mcp add --scope user` (or merges `~/.claude.json`
   directly if the `claude` CLI isn't on `PATH`); confirm with `claude
   mcp list` → `sill … ✔ Connected`.
3. **`--hooks-for` has only ever written `.codex/hooks.json` once**, then
   silently left it alone on every later run. A project wired for Codex
   before this release can still be running the *old* hook set there —
   which, as of this release, means missing three guards
   (`shell-idiom-guard`, `tool-type-witness`, `stored-slot-guard`) that
   never fired on Codex at all until now (see Fixed, below). Run
   `./upgrade.sh --hooks-for /path/to/project` for every project you'd
   previously wired: it diffs the current template against what's there
   and shows the diff before touching anything; add `--force-hooks` to
   apply it.
4. **Schema changes now go through a versioned migration lane**
   (`backend/migrations/`) instead of one baked-in `schema.sql` — `git
   pull` alone never touches a running database. `./upgrade.sh` backs up
   first (`backups/<db>-preupgrade-<UTC>.sql.gz`), applies pending
   migrations in order, then runs `verify.sh`. Preview with `--dry-run`.
   A fresh install never needs this step — first boot already
   initializes at the current schema level.

Also true of this release, easy to miss because nothing forces you to
read it:

- **The insight auto-store path was inert in v0.1.0** — the CLI had no
  `notice` subcommand for it to call. Wired now, off by default
  (`SILL_INSIGHT_DETECT`; see `docs/extending.md`).
- **The dreaming heartbeat mode is gone.** `--mode heartbeat` and the
  `heartbeat` Compose profile no longer exist. The beat worker
  (`--mode beat`) replaces it and is off until you configure and start
  it yourself — see `docs/beats.md`. No automatic migration if you were
  relying on the old heartbeat.
- **An onboarding runbook and a christening now exist**
  (`docs/onboarding/README.md`) — a phased walk from a working install
  to a named instance with a human-authored charter and a chosen beat
  cadence. Nothing about it requires a fresh install; an upgraded
  v0.1.0 instance can walk it too.

The full defect list is under Fixed, below — every one of them found by
this release's own clean-machine acceptance rehearsal
(`docs/RELEASE-REHEARSAL.md`). Honest limits, including what that
rehearsal could not verify, are at the end of this entry.

### Added

- **Schema migration lane** — versioned migrations under `backend/migrations/`
  (ported from the upstream agi-memory research project, 020–026), a
  `schema_migrations` tracking table stamped at initdb for fresh installs,
  `./upgrade.sh` (backup-first, `--dry-run`), verify.sh check 5, and a CI job
  asserting fresh init == baseline + upgrade (pg_dump diff).
- **Speech-act columns** — nullable `force` and `speaker` on `memories`;
  reuse-event provenance table snapshotting both at detection time.
- **session_activity** — per-project activity clock for the spontaneous-recall
  time header (hook wiring follows in a later 0.2.0 change).
- **Guards** — archive-status invariant trigger (`archived_at` authoritative);
  connect phantom-node guard (`discover_relationship` refuses ids with no
  memories row).
- **Mint path** — `sill notice` (force/speaker-tagged memory writes, required
  `--speaker`), store-written receipts (`--receipt-to` splices a mint's
  receipt into a waiting journal placeholder instead of the caller pasting
  it back by hand), and `backend/scripts/decompose_event.py` (bundles every
  speech act from one event into a single transaction so they share one
  `created_at` as the bundle key).
- **spontaneous-recall hook wiring** — the `[TIME]` header (built on
  `session_activity` above) reporting wall-clock plus within-/across-session
  gaps; a headless/detached-beat gate (`SILL_DETACHED_BEAT`,
  `SILL_INTERACTIVE`, `SILL_HEADLESS_TOOL`) that silences recall for
  non-interactive `--print` invocations; a recall sidecar so non-MCP recall
  paths stay visible to reuse tracking; access telemetry; `src=` provenance
  refs pointing at a memory's origin address in recall output.
- **track-reuse provenance detector** — evidence-based reuse detection
  sampled from a memory's body rather than its head (the head is what a
  citation reproduces), three false-positive guards (body-only sampling,
  reject a phrase shared by ≥2 recalled memories as a title not evidence,
  zero a burst of more than 3 detections in one Stop event as a citation
  sweep), and a sidecar reader so recall paths that bypass MCP tool_results
  are still tracked.
- **response-patterns fog closure** — a fail-closed `SILL_HOME_PROJECT` gate
  (unset ⇒ every project reads as home ⇒ auto-store stays log-only);
  deliberate-mint suppression so a session that already minted a row (MCP
  `remember` or the CLI's `notice`/`decompose_event`) doesn't get an
  unhedged auto-store echo of itself; a carry-forward sidecar that delivers
  a Stop hook's warnings at the start of the next prompt; tagged,
  force/speaker-stamped auto-store; comment-tolerant frontmatter parsing;
  the `authorship-attribution` response-pattern rule.
- **New hooks** — `shell-idiom-guard` (PreToolUse/Bash; denies the zsh
  `echo =word` trap — the one hook in the suite that blocks rather than
  advises); `clear-handoff` (SessionStart; re-injects the prior session's
  final assistant message after `/clear`).
- **Beat worker** — `sill-worker --mode beat`: a config-driven, alternating
  rotation of headless agent-CLI sessions (`backend/beat_worker.py`,
  `beats.json`/`backend/beats.example.json`), durable rotation state (never
  `/tmp` — a reboot must not silently reset which voice is due next),
  per-voice output verification (exit 0 is not enough; a beat that produced
  nothing does not advance rotation — the guard for a headless CLI silently
  auto-denying its own tool calls), and a worker-written spawn-clock
  transcript header the child cannot fabricate.
- **Receipt guards** — `stored-slot-guard.py` (Write/Edit; denies a
  `Stored:` line naming an id that was never actually minted) and
  `tool-type-witness.py` (Write; denies an unquoted carrying-act claim like
  "arrived by Edit"). Both are opt-in via `SILL_BEAT_JOURNAL_DIRS`, which
  `beat_worker.spawn_beat()` now derives from the loaded voice config and
  exports to every beat child automatically — zero operator configuration,
  and zero cost to a non-beat install, which never sets the variable at
  all. `state-language-check.py` reads the same variable too, but there it
  *replaces* rather than adds to its existing `journals/`/`docs/` default —
  once a beat sets it, only the derived voice directories are in scope, so
  a beat child writing under `journals/` or `docs/` directly is no longer
  checked.
- **Starter prompts** — `prompts/analyst.md` and `prompts/reflector.md`
  (the two shipped voices, craft without house-specific citations) and a
  shared `prompts/_receipt-gate.md` fragment both voices include by
  reference, so the mint-receipt protocol can't drift between them.
- **Scheduling templates** — `scheduling/com.sill.beat-worker.plist.template`
  (launchd) and `scheduling/sill-beat-worker.service.template` (systemd
  `--user`), plus `docs/beats.md`: voice config format, the full env-var
  surface, and a mandatory permissions section — ordered before the
  scheduling section on purpose — covering the failure mode where a
  headless agent CLI with no tool permissions denies every call and exits
  0, and how to verify a real beat before scheduling any.
- **Harness normalization** — `plugin/hooks/_harness.py`: one vocabulary
  (`detect`, `tool_kind`, `mcp_tool_name`, `join_mcp_name`, `shell_command`,
  `written_path`/`written_text`/`written_files`, `assistant_text`,
  `iter_transcript_tool_uses`) that every hook now asks instead of
  string-matching a harness-specific tool name. Every function is total —
  no input crashes it, including a non-dict payload or a garbage transcript
  path.
- **Four-slot adapter contract** — `docs/adapters.md` documents what
  "supports a harness" means (inject/mint/capture/track), the Claude Code /
  Codex tool-name/event/payload divergence table, the two Codex behaviors
  that aren't guessable (SHA-256 hook-command pinning in `config.toml`;
  fail-closed `PermissionRequest` reserved fields), and a runbook for
  adding a third harness. `backend/tests/test_adapter_conformance.py`
  proves each slot against both harnesses' real payload/transcript shapes
  (fixtures under `backend/tests/fixtures/`), extending — not duplicating —
  `test_notice.py`'s mint-argv proof.
- **Install scope** — `./install.sh --scope home|project` (default
  `project`, unchanged behavior): `project` keeps today's per-project
  `--hooks-for` wiring; `home` registers hooks user-scope
  (`~/.claude/settings.json`, `~/.codex/hooks.json`) plus a new ambient
  instructions file (`plugin/claude.home.md.template` → `~/.claude/CLAUDE.md`,
  merged in idempotently) so every session in every directory carries the
  Sill background. The two scopes are additive, not exclusive. An invalid
  `--scope` exits non-zero naming the valid values.
- **`upgrade.sh --hooks-for`** — re-renders and diffs a project's Codex
  hook wiring independently of any database step (`--hooks-only` skips
  docker/db entirely); a stale `.codex/hooks.json` always shows its diff
  and is left untouched unless `--force-hooks` is also passed.
- **Identity card** — `sill identity show|init|set` writing
  `$SILL_STATE_DIR/identity.json` (default `$XDG_STATE_HOME/sill/identity.json`,
  else `~/.local/state/sill/identity.json` — never `/tmp`); `name: null` is
  an explicit *not yet christened* value rather than an absence; also
  records `charter_path`, `born_at`, `engine`, `scope`, `harnesses`,
  `christened_at`. A missing or corrupt identity file degrades to a plain
  report, never a traceback. `docs/identity.md`.
- **Consent-scoped episodic backfill** — `sill backfill plan|run`: `plan`
  always prints exactly what would be read (harnesses, projects, date
  range, file counts) and writes nothing; `run` refuses without an
  explicit confirmation flag, naming it. Reuses the harness detection
  from the adapter work rather than re-deriving transcript shapes.
  `docs/onboarding/02-backfill.md`.
- **Onboarding runbook and christening** — `docs/onboarding/` (a phased
  runbook: install → harness adapters → identity card → permissions
  verified → consent-scoped backfill → supervised first beats →
  seeded-fault drill → christening → schedule) and `onboarding/`
  (`charter-prompts.md`; `to-the-one-who-wakes-here.md`, the
  christening-register letter, scheduled for re-reading at the first live
  guard refusal and the first tending review). Permissions are verified
  before any beat runs — a denied headless run exits 0 having done
  nothing — and the schedule installs last, only after supervised beats
  have demonstrably produced output. The christening captures a charter
  verbatim with a timestamp, in the human's own words, opens by saying
  plainly that the person can point their Sill at anything, and
  deliberately never says what a Sill is for.
- **Contributor tools** — `backend/memory_health.py` (TwoNN intrinsic-dimension,
  distance-concentration, and near-duplicate metrics over the memory corpus,
  with run-to-run drift detection) and `backend/ingest_md_memories.py`
  (bridges the file-based `.md` memory store into the Postgres `memories`
  table, so the spontaneous-recall hook — which only queries the DB — can
  surface distilled memories, not just the seed corpus). Contributed by
  Paul Taysom ([@taysom](https://github.com/taysom)) via pull request #3
  (`feat/memory-tools`), filed 2026-06-12 and merged 2026-08-05.

### Fixed

**Found by the clean-machine acceptance rehearsal** — full transcript,
including what it could not verify, in `docs/RELEASE-REHEARSAL.md`:

- **The MCP server did not start on a fresh install.** `mcp>=1.0.0` resolved
  to mcp 2.x, which removed the `Server.list_tools()` API the server registers
  through; it died at startup with `'Server' object has no attribute
  'list_tools'` while `sill-mcp --help` — and therefore `verify.sh` check 2 —
  still exited 0. Now pinned `mcp>=1.0.0,<2`.
- **`install.sh` registered the MCP server where Claude Code does not look.**
  Step 7 wrote `~/.claude/.mcp.json`; the user-scope registry is
  `~/.claude.json`, so `claude mcp list` reported no servers after a
  successful install. Step 7 now runs `claude mcp add --scope user` when that
  CLI is present and merges into `~/.claude.json` otherwise. The Codex half
  was correct all along.
- **`verify.sh` and `upgrade.sh` ignored `backend/.env`.** Their Compose checks
  honored it (they run from `backend/`) while their `docker exec` checks read
  `SILL_DB_CONTAINER` from the process environment — so an install that
  followed this repo's own side-by-side advice had its database checks aimed
  at whatever container was named `sill_db`. Both now load `backend/.env` with
  Compose's precedence (an exported variable still wins).
- Onboarding corrections the rehearsal forced, each re-verified by re-running
  its phase: eight `python3.10` invocations that do not exist on a clean
  machine; a phase-4 step that deleted phase 2's hook wiring; a permission
  check pinned to `--setting-sources project` when the file it writes is the
  `local` source; a fault drill whose only account of silence omitted the
  cause that actually fired; `install.sh`'s 600 s embeddings wait against a
  measured 903 s first boot; the `~300MB` model figure (measured: 1.2 GB); and
  a stale `v0.1.0` status line.

**Found by closing that rehearsal's "explicitly unverified" list** — five of
its eight items were attemptable after all, and attempting them found three
more defects (§5 of the same document):

- **Ctrl-C crashed the beat worker.** `docs/onboarding/03-first-beats.md`
  tells an operator to stop a supervised run with Ctrl-C; under a pty that
  printed an eleven-frame traceback ending in `KeyboardInterrupt`, both
  mid-beat and between beats. `run_beat_loop()` now catches it, logs which
  voice rotation is holding on, and exits 0.
- **`verify.sh` check 2 could not see a broken MCP server.** It ran
  `sill-mcp --help`, which exits before the MCP SDK is imported — the reason
  the check above stayed green throughout the `list_tools` outage. It now
  starts the server, completes a real `initialize` handshake over stdio
  within a timeout, requires a result naming this server, and reports the
  server's own error when there isn't one.
- **`sill notice` never read `backend/.env`.** Its database coordinates
  reached a beat only because `worker.py`'s module-level `load_dotenv()`
  resolves `.env` against its own directory and `beat_worker.spawn_beat()`
  forwards the whole environment to the child — so the mint worked inside a
  beat and failed from the operator's shell, and a worker started as
  `python -m beat_worker` would have minted against the default container
  (on a two-install machine, someone else's). The mint path now loads
  `backend/.env` itself, with Compose's precedence.

- `get_embedding` no longer fails on content containing literal backslashes
  (encoding-safe `convert_to` replaces the escape-interpreting `::bytea`
  cast). Diagnosed independently by contributor Paul Taysom
  ([@taysom](https://github.com/taysom)) in PR #2, filed 2026-06-09 — a
  month before this project's own independent rediscovery (2026-07-09)
  shipped here as migration 004
  (`backend/migrations/004_get_embedding_backslash_fix.sql`). Same bug,
  same fix (`convert_to(text, 'UTF8')`), independent lineage — his
  diagnosis came first.
- Access telemetry decoupled from importance (removed the compounding
  importance-on-access trigger path; `touch_memory_access` is pure telemetry).
- v0.1.0's insight auto-store path was inert (the CLI had no `notice`
  subcommand); now wired and covered by a contract test.
- Three guards never fired on Codex. They matched Claude-only tool names
  (`Bash`, `Write`, `Edit`) that Codex does not emit — it emits `exec`,
  `exec_command`, and `apply_patch`. Codex was documented as a supported
  host while `shell-idiom-guard`, `tool-type-witness`, and
  `stored-slot-guard` were inert there, and `state-language-check`'s
  `apply_patch` branch read the wrong input key so it never worked either.
- `track-reuse` joined Codex transcript MCP names without the separator
  (`mcp__sillrecall_batch`), working only because a downstream filter used
  a substring test.
- `response-patterns`' deliberate-mint suppression never engaged on Codex.
  Both mint checks walked only Claude's `assistant`/`tool_use` transcript
  shape and recognized only the tool name `Bash`, so on a Codex session
  they returned "no mint" unconditionally — every Codex-side mint (MCP
  `remember`, or `exec`/`exec_command` running `sill notice`) was
  invisible, and insight auto-store could echo a row the session had
  already deliberately stored. Now normalized through `_harness.py`.
- `response-patterns`' turn-scoped mint check stopped at the last tool
  result instead of the typed prompt (Claude writes tool results as
  `user` entries too), so a mint made earlier in the same turn, behind any
  later tool call, read as "no mint".
- A multi-file `apply_patch` was inspected only for its first file, so
  content in later files passed guards unexamined.
- `upgrade.sh` had no Codex path, so upgraded installs silently kept the
  old hook set on that harness.
- Two more v0.1.0-era env var names that survived every prior sweep:
  `sill_mcp_server.py`'s `--dsn` default read `AGI_DB_DSN` (now
  `SILL_DB_DSN`); `worker.py`'s `--mode` default read `AGI_WORKER_MODE`
  (now `SILL_WORKER_MODE`).
- The two contributor tools above (2026-08-05) had two packaging gaps that
  did not ship: neither `memory_health` nor `ingest_md_memories` was listed
  in `pyproject.toml`'s `py-modules` (the same omission `beat_worker.py` hit
  before it, commit `8be59b4`), so a `pip install` of this project would not
  have installed either module; and `memory_health.py` imports
  `numpy`, which was declared nowhere in `pyproject.toml` and is not pulled
  in transitively, so a clean install would have failed on import. Both
  modules are now in `py-modules`; `numpy` is declared under a new optional
  `diagnostics` extra (`pip install -e '.[diagnostics]'`) rather than a hard
  dependency, since `memory_health.py` is a diagnostic tool, not on the core
  memory-store path; `memory_health.py` now raises a clear install-hint
  `ImportError` instead of a bare one when numpy is absent.
- `sill-mcp` had no `--version` flag — a known issue open since v0.1.0 (see
  that release's own "Known issues" below). `sill-mcp --version` now exits
  0 and prints the installed `sill-memory` distribution's version (`dev`
  for an uninstalled checkout), sharing one lookup with the MCP
  `initialize` handshake's `server_version` so the two can't drift apart.
- `sill`'s top-level argv dispatch used `parse_known_args()` (needed so the
  `notice`/`identity`/`backfill` passthrough subcommands can forward flags
  to their own nested parsers untouched), which had the side effect of
  silently swallowing a typo'd flag on every *other* subcommand too — e.g.
  `sill seed import file.jsonl --wrogn-flag` ran as if the flag weren't
  there instead of reporting "unrecognized arguments". Extra arguments are
  now rejected the way `parse_args()` itself would, for every subcommand
  except the three documented passthroughs.
- Nine hooks (`attribution-check`, `check-agreement`, `check-corrections`,
  `goodnight-checkpoint`, `response-patterns`, `spontaneous-recall`,
  `state-language-check`, `track-reuse`, `track-verification`) called
  `.get(...)` (or, for `check-agreement`, `"key" in data`) on the parsed
  JSON payload without checking it was actually an object first. Valid
  JSON that isn't an object — a bare array, string, number, `null`, or
  bool — crashed each of them with an unhandled `AttributeError` or
  `TypeError` instead of the exit-0-and-do-nothing every hook is supposed
  to fall back to on unusable input.
- `shell-idiom-guard` — the one hook in this suite that blocks rather than
  advises — missed the zsh `echo =word` trap when it followed a leading
  per-command environment assignment (`x=1 echo =y`; bash/zsh put `echo`
  in command position there exactly as much as at the start of a line).
- A voice's `output_glob` using a recursive glob segment (`journals/**/*.md`)
  made `beat_worker.py`'s `SILL_BEAT_JOURNAL_DIRS` derivation compute a
  scope fragment containing the literal characters `**`, which the guards'
  plain substring check can never match against a real file path — silently
  disabling `stored-slot-guard`/`tool-type-witness`/`state-language-check`'s
  beat-aware scope for that voice. The shipped `beats.example.json` voices
  don't use `**`, so this was live but dormant, not visibly broken, in the
  default config.

### Changed

- response-patterns no longer emits the discarded `reason` field.

### Removed

- The legacy heartbeat worker and its Compose profile. Reflection without a
  reader goes stale; the beat worker replaces it.
- Internal `.history/` scratch migrations from the v0.1.0 extraction
  (house-internal drafts; never executed at runtime). The shipped image now
  contains only the baseline schema and the numbered migrations.
- `plugin/codex.toml.template` — dead code; `install.sh` has always inlined
  the same content as an idempotent heredoc merge instead of reading it (a
  static template can't safely replace that merge, since
  `~/.codex/config.toml` may pre-exist with unrelated content).

### Honest limits

No test in this release can prove a stranger will succeed. The
clean-machine acceptance rehearsal (`docs/RELEASE-REHEARSAL.md`) proves
the documented path works for an agent that already has this repo's
context — walked start to finish, nine documentation defects found and
fixed. What it could not do, and why, is itemized in its own §4 rather
than restated here in full; in short:

- **A charter and a name cannot be rehearsed by anything.** The
  christening's substance is prose in a person's own words. A
  placeholder exercised the mechanism; the act itself was not simulated
  and cannot be.
- **A default-named, default-ported install was not exercised end to
  end.** This project's own development machine already held the four
  default container names and three default ports, so both the
  rehearsal and this release's own testing exercised the documented
  side-by-side configuration, not the uncollided default path.
- **The systemd scheduling template has never been loaded by
  `systemctl`.** Its shape is unit-tested and its launchd counterpart is
  loaded, confirmed, and unloaded on every macOS test run, but no Linux
  machine available to this project has run it live. More generally: CI
  runs the full backend suite plus a schema/migration-identity job on
  Linux (`ubuntu-latest`, Python 3.10 and 3.12) on every push, but the
  operator-facing shell — `install.sh` end to end, hook wiring into a
  live agent harness, the beat worker — has so far only run on macOS.
- **Codex support is newer and narrower than Claude Code's.** The
  tool-name/event/payload schemas in `docs/adapters.md` were read from
  one CLI build (0.144.1); the conformance fixtures are hand-written
  against those documented schemas, not captured from a live session;
  Codex Desktop, as opposed to the CLI, is unverified entirely.
- **Cursor is out of scope for this release** (Q16.1) — the
  session-peer kit was not ported. Desktop Claude and the ChatGPT app
  keep conversations server-side with no local hook surface to wire
  into; for both, the memory store itself is the only cross-surface
  bridge.

Full transcript, every phase's done-condition, and the complete list of
what remains unverified and why: `docs/RELEASE-REHEARSAL.md`.
Phase-scoped limits not repeated above are in each plan's own PR
(#4–#9).

### Credit

- The `get_embedding` backslash fix above was diagnosed and submitted first
  by external contributor Paul Taysom in PR #2 (2026-06-09) — one week after
  receiving the v0.1.0 install, and one month before this project
  rediscovered the identical bug independently and shipped its own fix as
  `backend/migrations/004_get_embedding_backslash_fix.sql`. His `schema.sql`
  hunk (the baseline fix, not just the upgrade migration) is absorbed here
  with authorship preserved.

## v0.1.0 — 2026-06-03

Initial extraction from the agi-memory research project.

### Added

- **Backend** — Postgres 16 + pgvector + Apache AGE behind a single
  squashed `schema.sql` (43 tables, no migration history). Built into
  a Docker image that bakes the schema in at
  `/docker-entrypoint-initdb.d/`.
- **Embeddings** — HuggingFace Text Embeddings Inference container
  serving `unsloth/embeddinggemma-300m` by default. 768-dim vectors;
  dimension locked at install via `app.embedding_dimension` GUC.
- **RabbitMQ** — for inter-process messaging used by the maintenance
  worker.
- **Workers** — maintenance worker default-on; heartbeat worker
  opt-in via the `heartbeat` Compose profile (requires an LLM
  provider).
- **MCP server** — `sill-mcp` console script exposes recall,
  recall_preview, recall_batch, remember, hydrate, get_goals,
  get_drives, get_identity, get_worldview, and the chorus stage
  endpoint.
- **Console scripts** — `sill`, `sill-mcp`, `sill-worker` via
  pyproject entry points; pipx-installable.
- **Chorus library** — `chorus.stage` for multi-actor model
  orchestration via litellm (gemini, deepseek, anthropic, openai,
  ollama, …). MCP-registered as `mcp__sill__stage`.
- **Claude Code / Codex plugin** with 10 hooks:
  - `spontaneous-recall` — UserPromptSubmit; injects relevant memories
    plus optional episodic-memory excerpts.
  - `track-reuse` — Stop; updates last_reused / reuse_count when
    recalled memories appear in responses.
  - `track-verification` — PostToolUse; supports check-agreement.
  - `attribution-check` — PreToolUse on memory writes; flags
    speaker-boundary drift.
  - `check-agreement` — Stop; flags "you're right" without
    verification.
  - `check-corrections` — UserPromptSubmit; primes verify-before-agree.
  - `response-patterns` — Stop; configurable rule-file detection.
  - `state-language-check` — PreToolUse + Write/Edit; flags borrowed
    embodied-state language in persisted text.
  - `precompact-snapshot` — PreCompact; materializes orientation
    before context compaction.
  - `goodnight-checkpoint` — UserPromptSubmit; writes daily log on
    sleep-related messages. Trigger phrases configurable.
- **Response-pattern rule files** — 7 generic detection patterns
  (agreement, block-hedge, hedging, meta-deflection,
  noted-without-noting, state-language, storage-deference).
- **Seed methodology pack** — 22 probe-validated procedural/semantic
  memories across six categories (inquiry method, epistemic
  discipline, memory hygiene, recall patterns, tool selection,
  identity-shape). Auto-imported on first install via
  `sill seed import`.
- **Install / verify / reset / uninstall scripts** — `./install.sh`
  with `--no-seed`, `--hooks-for <project>`, `--dry-run` flags;
  smoke tests via `./verify.sh`; rollback via `./reset.sh` and
  `./uninstall.sh --keep-data`.
- **Documentation** — `README.md`, `docs/concepts.md`,
  `docs/hooks.md`, `docs/extending.md`.

### Environment

All hooks read `SILL_*` env vars with sensible defaults:
`SILL_DB_CONTAINER`, `SILL_DB_USER`, `SILL_DB_NAME`,
`SILL_PROJECT_ROOT`, `SILL_PLUGIN_DIR`, `SILL_EPISODIC_MEMORY_PATH`,
`SILL_GOODNIGHT_FOCUS_DRIVE`, `SILL_FAKE_EMBEDDINGS` (test only).

### Soft dependencies

- [episodic-memory](https://github.com/obra/superpowers-plugins) —
  conversation-transcript archive; `spontaneous-recall` falls back
  to sill-only if absent.

### Known issues

See `extraction/known-issues.md` in the upstream agi-memory worktree
for the v0.1.0 punch list. Summary:

- `sill` CLI does not auto-load `backend/.env` (workaround: run
  from `backend/` or source `.env` first).
- `sill-mcp` has no `--version` flag.
- Embeddings cold boot logs "404 Not Found" lines from the Candle
  backend — alarming but harmless.

### Credit

Sill v0.1.0 is extracted from the agi-memory research project
(William Taysom + Sili). Schema and recall design have been in
continuous use since late 2025; this release packages a sanitized
core suitable for fresh installs.
