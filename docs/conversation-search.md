# Searching your earlier conversations

Sill keeps memories: short things an assistant chose to write down. It does
not keep whole conversations. A separate plugin does that:
[episodic-memory](https://github.com/obra/episodic-memory), which is not part
of Sill. It copies the conversations it finds on your machine into a folder
of its own and builds a search index over them: those of Claude Code and
Codex, and also those of Cursor, OpenCode and Oh My Pi if you use them.

With the plugin installed, Sill's prompt hook shows a few lines from earlier
conversations under the memories it recalls, two by default, and gives your
assistant the file and lines each was found in.

## The short version

1. Decide whether you want it. The plugin does not ask first: at its first
   sync it copies every conversation it finds on this machine into a folder
   of its own. A project can be kept out only if it is on the plugin's list
   before the install, and one Codex project cannot be kept out at all:
   [Leaving a project out](#leaving-a-project-out).
2. Read [the one hazard](#before-you-install-one-hazard). It takes a
   minute, and it decides where you do the install.
3. Unless you want the plugin's summaries, switch them off before you
   install. By the plugin's own documentation they are written at every
   sync and count against your Claude usage. [Summaries](#summaries) has
   the entry to add to `~/.claude/settings.json`.
4. In a terminal, `node --version` should print a version number. If it does
   not, install Node.js first (with Homebrew: `brew install node`).
5. In a Claude Code session that you will not need to find again, type these
   two lines yourself. Then quit Claude Code and start it again.

   ```text
   /plugin marketplace add obra/superpowers-marketplace
   /plugin install episodic-memory@superpowers-marketplace
   ```

6. In a terminal, run `sill conversations sync` and then
   `sill conversations check`. The first copies and indexes what is on
   disk, without summaries. The second says whether a search works, and
   under anything that is wrong it gives the step for that cause.
7. That is all. There is nothing to set in Sill and nothing to set up in
   Codex. From then on, when something you type is close enough to something
   you typed in an earlier conversation, a line or two of the earlier one
   shows under your prompt.

What you say becomes searchable at the plugin's next sync, which by its own
account a new Claude Code session starts; `sill conversations sync` does
one now.

The rest of this page is for looking things up. Each section ends with a
note in italics that says how its statements were checked;
[what those notes mean](#how-this-page-was-checked) is at the end.

## Three things that are easy to mix up

- **Sill's memories** live in Sill's database. Nothing on this page touches
  them.
- **Sill's backfill** ([Consent-scoped backfill](onboarding/02-backfill.md))
  copies transcripts you choose into Sill's own archive, after showing you a
  plan and asking. It does not make anything searchable and it does not feed
  the plugin.
- **The plugin** does not ask first. When it syncs it copies and indexes the
  conversations in the places it knows, whichever of them exist: Claude
  Code's (`~/.claude/projects` and `~/.claude/transcripts`), Codex's
  (`~/.codex/sessions`), Cursor's (`~/.cursor/projects`, and older Cursor
  history if you run the plugin's own import of it), Oh My Pi's
  (`~/.omp/agent/sessions`), and OpenCode's, which it first writes out from
  OpenCode's own database. Two things are left out: a conversation that
  holds one of the plugin's exclusion strings (the hazard below), and what
  you put on its exclusion list, which reaches less than you might expect:
  read [Leaving a project out](#leaving-a-project-out) before you install.

## Before you install: one hazard

The plugin leaves a conversation out of its index if certain strings of text
appear anywhere in that conversation. It does not matter who put them there:
a file your assistant opened counts the same as something you typed. The
string stays in the conversation's file, so every later sync leaves the
conversation out again: it is out for good. One of those strings is printed
in the plugin's own README, and its source holds more of them. Nothing tells
you when a conversation has been left out.

**For you.** Install the plugin in a Claude Code session of its own that you
do not need to find later. Do not ask your assistant to read the plugin's
README, its source or its summary files in a conversation you want kept. This
page and `sill conversations check` are meant to make that unnecessary.

**For an assistant.** Do not open, print or search the episodic-memory
plugin's `README.md`, its `src/` and `dist/` folders, its prompts, or any
`*-summary.txt` file in its archive, in a conversation that should stay
searchable. A tool result that contains one of the plugin's exclusion strings
keeps the whole conversation out of the index. If the person needs something
from those files, say so, and do the reading in a session nobody needs to
keep, reporting back without quoting them.

*Where this comes from.* Read: the plugin's check for those strings, and its
changelog, which says a conversation that holds one is not indexed. The
strings were counted in the plugin's files without printing them: its README
holds one, and four files under `dist/` hold one or more.
**Not established:** whether the summary files hold such a string (they are
named above to be safe), and what becomes of exchanges that were indexed
before the string appeared in their conversation. No session was spoiled on
purpose to find out.

## Install it in Claude Code

The plugin needs Node.js. If `node --version` does not print a version
number in a terminal, install it first (with Homebrew: `brew install node`).

Then, in a Claude Code session of its own, type these two lines yourself:

```text
/plugin marketplace add obra/superpowers-marketplace
/plugin install episodic-memory@superpowers-marketplace
```

Quit Claude Code and start it again. The plugin says its first start
installs its own parts and that this takes up to a minute, and that from
then on each new session starts a sync in the background. The first sync
has your whole history to read.

Then, in a terminal:

```bash
sill conversations check
```

It says first what Sill's prompt hook last met, if its search has failed
(see [When the search cannot run](#when-the-search-cannot-run) for why that
comes from the hook's own record). Then: whether the plugin is found, where,
and whether the Claude Code settings that apply have it switched on; whether
`node` is found; whether the plugin has an index; how recent the newest
conversation file on disk is for Claude Code and for Codex, and the newest
indexed exchange for each when the index says which client a conversation
came from; when the last background sync to finish was started, by the
plugin's log; and whether a search runs from this terminal, and inside the
time the hook allows. Under anything that is wrong it gives the step for
that cause.

The check counts transcript files and looks at their dates. From the index
it takes dates and counts. It also asks the plugin to search for a nonsense
phrase. Both the check and the prompt hook read the results, including
snippets. To avoid mistaking a summary for your words, they compare a
quoted snippet with the summary file beside the archived conversation if
that file is at most 4,096 bytes. Neither opens the archived transcript
for that comparison. The check prints no results. The hook shows matching
snippets, and neither shows the summary file's contents.

On failure the check prints selected error lines from the plugin. It
shortens paths under your home folder and removes text in straight quotes
or backticks unless it looks like a single path, module name or code.
A quoted identifier with digits or a hyphen can survive, as can unquoted
prose. Read those lines before sharing them.

The check returns 0 only when a search works from the terminal quickly
enough for the hook and the hook's last search did not fail.
An index with no conversations needs a sync even if
the search command answers. The check returns 1 for that and other problems,
and 2 when the plugin is absent, installed for another project only or
switched off.

`./verify.sh` runs this check as the last part of its fourth check, and
never fails for it. It passes a search that works, says in one line that
the plugin is not installed or the search is switched off, and otherwise
prints the check's own lines under `TO DO`. It leaves out the plugin's own
error messages. Run `sill conversations check` separately to see them.
With `--hooks-for` it checks conversation search separately for each
project you name. To repeat one of those checks, run
`sill conversations check --project /path/to/project`. With no project,
both commands check from the folder you run them in.

Sill needs no setting for any of this. The prompt hook finds the plugin where
Claude Code records it, each time it runs, so a plugin update changes nothing
on Sill's side.

*Where this comes from.* Read: the two lines are the plugin's documented
install, and what the first start and each new session do is the plugin's
own account. **Not established:** the install itself on a clean machine; it
was not run for this page. Run: the hook and the check, against the
installed 1.6.0 and a scratch home whose record of installed plugins pointed
at it.

## Codex

There is no Codex setup to do. The plugin installed in Claude Code reads
Codex's sessions as well as Claude Code's, so Codex conversations are kept and
indexed too, and Sill's hook in Codex asks the same plugin.

By the plugin's own account a sync is started when a Claude Code session
starts. If that is the only thing that starts one, then in a stretch where
you use only Codex nothing new becomes searchable until a Claude Code session
starts or you run `sill conversations sync`.

The plugin also has an install of its own for Codex. It adds a sync when a
Codex session starts and the plugin's search tools inside Codex. Sill's lines
under a prompt do not need it, and its steps are the plugin's own.

*Where this comes from.* Run: a Codex session file was synced, indexed and
found by a search, through the Claude Code install alone. Read: what starts
a sync. **Not established:** the plugin's own Codex install, which was read
about and not tried.

## When a conversation becomes searchable

What was said can be found once the plugin has synced after it was said.
Anything said since the last sync cannot be found yet, in whichever session
it was said. To sync now:

```bash
sill conversations sync
```

This runs the plugin's own sync and waits for it. It skips the plugin's
summaries (see below); `sill conversations sync --summaries` lets the plugin
write them, even if your shell has them switched off.

Run it when your assistant is not in the middle of a reply. An exchange that
is copied while its reply is still being written was found indexed as it
stood at that moment, so the file and lines Sill gives your assistant can
hold less than the whole exchange.

*Where this comes from.* Run: the sync command, a search that found what
it had just synced, and the half-written reply, all in scratch homes. Read:
that the plugin starts a sync when a Claude Code session starts, is resumed
or is cleared. **Not established:** that nothing else starts one, and
whether a later sync completes an exchange that was copied half-written.

## Summaries

The plugin's documentation says that each sync also asks a model to write a
summary of up to ten conversations for each place it reads from, and goes on
doing so at every sync until it has worked through what is there; and that
for Claude Code conversations it uses your Claude login, or an API key if
one is set in your environment, so it counts against your usage either way.
The plugin can show a short summary beside a search result. Sill uses a
summary only to check that it hasn't mistaken one for your words. A search
works without summaries.

To turn them off, the plugin reads one setting:

```text
EPISODIC_MEMORY_SKIP_SUMMARIES=1
```

`sill conversations sync` always passes that setting itself unless you ask
for summaries.

The sync that Claude Code starts in the background gets its settings from
Claude Code. Add the setting to the `env` block of `~/.claude/settings.json`,
keeping whatever the file already holds, and do it before you install the
plugin, so that its first sync already has it:

```json
{
  "env": {
    "EPISODIC_MEMORY_SKIP_SUMMARIES": "1"
  }
}
```

*Where this comes from.* Run: a sync with the setting said that it skipped
the summaries, and searches of what it indexed found their results. Run, in
a live Claude Code 2.1.296 session: a variable set in the `env` block of a
settings file was in the environment of the hooks Claude Code started, at
the start of the session and at a prompt. Read: how many summaries a sync
writes, what pays for them, and that the plugin starts its sync from a hook
at the start of a session.
**Not established:** the plugin's own background sync with the setting in
that block, which was not run; and where the setting goes for a sync
started by the plugin's own Codex install.

## Leaving a project out

The plugin has a list of names it skips. What that list can reach is
narrower than "a project", so read this before you rely on it.

**What a name on the list is compared with.** Each place the plugin reads
holds folders. A sync takes the folders at the top of each place, and skips
one whose name is on the list, whole and exactly. A part of the name matches
nothing. Neither does a project's own name, or its path.

- **Claude Code** keeps a project's conversations in one folder under
  `~/.claude/projects`, named after the project's path with a dash where
  each slash was: a project at `/Users/robin/garden` is the folder
  `-Users-robin-garden`. That folder name is what goes on the list. `garden`
  on the list leaves nothing out. Look in `~/.claude/projects` for the
  names; each folder there needs a line of its own.
- **Codex** does not keep its sessions by project. It files them by date
  (`~/.codex/sessions/2027/01/02/…`), so the folders at the top are years.
  No project's name, in any spelling, matches one of them: **the plugin
  cannot leave one Codex project out, and Sill has no way to do it
  either.** A year on the list (`2027`) leaves out every Codex session of
  that year, and that is all the list can do for Codex.
- **Cursor, OpenCode and Oh My Pi** were not tried. Expect the same rule,
  the folders at the top of each place, and check before you rely on it.

**Where the list is kept.** One name on each line of a file called
`exclude.txt`, in the same folder as the plugin's index. A line that starts
with `#` is a comment. Unless you have moved the plugin's folder, that is
`~/.config/superpowers/conversation-index/exclude.txt`. If any of the
plugin's own folder settings is set (`EPISODIC_MEMORY_CONFIG_DIR`,
`PERSONAL_SUPERPOWERS_DIR`, `XDG_CONFIG_HOME`), the index is somewhere else
and so is the list: `sill conversations check` prints where the index is, or
would be. A list left in the usual place is then not read.

The plugin also reads `CONVERSATION_SEARCH_EXCLUDE_PROJECTS`, with commas
between the names. When that variable is set for a sync, that sync does not
read the file at all. So use the file, and do not set the variable: a sync
that has the variable and a sync that does not would leave out different
things.

**When.** Before the first sync, which means before you install. Make the
folder and the file first (this is the usual place; see above if you have
moved the plugin's folder):

```bash
mkdir -p ~/.config/superpowers/conversation-index
echo "-Users-robin-garden" >> ~/.config/superpowers/conversation-index/exclude.txt
```

A folder that is on the list is not copied into the plugin's archive and is
not indexed. A name added later only stops further copying. What was copied
before stays in the archive and goes on being found.

*Where this comes from.* Run, each with the plugin's own sync in scratch
homes that held invented conversations. A Claude Code folder's whole name on
the list: skipped, nothing copied. A part of the name, the project's plain
name and its path: all copied. A Codex session with its project on the list
in three spellings: copied, and shown under a prompt. The same session with
its year on the list: skipped. A folder listed in the file while the
variable named something else: copied. A folder listed in the usual place
while `EPISODIC_MEMORY_CONFIG_DIR` named another folder: copied, and the
archive and index made in that other folder. A folder put on the list after
a sync: still in the archive, and still found. **Not established:** the rule
for Cursor, OpenCode and Oh My Pi.

## What you see, and what your assistant sees

Under a prompt, your terminal shows a line such as:

```text
  conv (2026-11-14) What temperature did we settle on for the stoneware glaze firing, and how long w
```

Your assistant sees the same words with the date, how closely they matched,
and where the plugin found the exchange:

```text
[CONVERSATION HISTORY] The opening of the user's message in earlier exchanges, each with the file and lines the plugin found it in:
  1. [past conversation, 2026-11-14, 83% match, lines 41-44 in /…/conversation-archive/…/….jsonl] "What temperature did we settle on …"
```

What is shown is what the plugin prints for an exchange: the first 200
characters of what was typed, on one line. These rules decide which are
shown:

- At most two conversations by default (`SILL_RECALL_MAX_CONVERSATIONS`,
  from 0 to 50; `0` turns the search off). The hook asks the plugin for
  three more than it will show, because some are left out afterwards.
- The search is by meaning only, which is the plugin's `--vector` mode. Every
  result then has a match that was measured.
- Only a match of 70 per cent or more, by the plugin's own figure
  (`SILL_RECALL_MIN_CONVERSATION_MATCH`, from 0 to 100). Without a floor
  every prompt would get the nearest conversations however far off they
  are. Setting the floor to 0 does not promise two lines: the rules below
  still apply.
- Only your conversations with an assistant. Since version 1.5.0 the
  plugin's search also takes in the conversations an assistant has with the
  helpers it starts, where the "user's message" is what the assistant wrote
  to its helper. Sill asks the plugin to leave those out.
- Never the conversation you are in. It is known by the session's id and
  its transcript's name, which is the name the plugin files it under. A
  prompt that comes with no session id gets no conversation search at all,
  because its own conversation could not be told from an earlier one.
- Never a summary in place of your words. A result that does not have
  exactly the shape Sill knows is left out, not read some other way. That
  includes one whose summary itself begins with a quotation mark, and one
  whose quoted line is, word for word, the summary the plugin keeps of that
  conversation.
- Not a line of 30 characters or fewer, and not a second line from the same
  place or with the same first 50 characters. A line is cut at
  300 characters, though the plugin prints no more than 200.
- Past the second, conversations give way to memories when everything would
  not fit in what the client lets a hook say.

`SILL_EPISODIC_MEMORY_PATH` is not needed. Set it only to point Sill at a
copy of the plugin somewhere else (the file `cli/episodic-memory` inside the
plugin, or the plugin's folder), or to `off` to switch the search off. Like
every hook setting it is read from the hook's own environment, not from
`backend/.env`; [Hooks](hooks.md#spontaneous-recall) says how to set one for
an app that does not start from a terminal.

Sill's hook does not ask for a search where the plugin has no index yet,
because the plugin's search would make one; a file with nothing in it counts
as none. It looks just before it asks, so an index taken away in that
instant would still be made again by the plugin. The search itself is the
plugin's own command, and the plugin opens its index as it sees fit. Sill
does not open the index for the search and cannot keep the plugin from
writing to it.

*Where this comes from.* Sill's own rules are held by its tests
(`backend/tests/test_conversation_search.py`), against a fixture in the
shape the plugin prints. Run: that shape, with 1.6.0, including a message
typed over three lines coming back as one; a helper's conversation coming
back as a result at the same match as the person's own message, and not
coming back when Sill's option was given; and a search in a home with no
index making one. Read: how the plugin builds the line it prints, where it
keeps a conversation's summary, and that 1.6.0 opens its index for writing
and brings an index from an older version up to date.

## Switching it off

Switch the plugin off in Claude Code, and Sill stops searching it too, in
Claude Code and in Codex alike. Each time the hook runs, Sill reads what
Claude Code's settings say of the plugin under `enabledPlugins`: your own
settings (`~/.claude/settings.json`), and over them the two settings files
of the project the session was started in (`.claude/settings.json` and
`.claude/settings.local.json` in its folder). The first of them that lists
the plugin decides; if none does, it counts as on. So a project can have the
plugin off while you have it on, and the other way round.

Sill keeps to Claude Code's record of the install in the same way. A plugin
installed for one project only is used only by a hook whose session was
started in that project's folder. For Claude Code that folder is the one it
gives hooks as the project; for Codex it is the folder the session is
working in.

When finding the plugin automatically, Sill checks the record and all the
settings files above, even after it finds an explicit switch. If a file
is present but unreadable, has invalid JSON or repeats a key in one object,
neither client searches. The same goes for an `installPath` that is not a
full path. If present, `enabledPlugins` must be an object with a true or
false value for every entry. Sill says nothing under your prompts in these
cases. `sill conversations check` says which file and why.

To switch off only Sill's lines and leave the plugin running, set
`SILL_EPISODIC_MEMORY_PATH=off` or `SILL_RECALL_MAX_CONVERSATIONS=0` for the
hook. Setting `SILL_EPISODIC_MEMORY_PATH` to a plugin's path does the
opposite: Sill uses that plugin whatever Claude Code's record and settings
say.

*Where this comes from.* Sill's side is held by its tests, against records
and settings files written for them. One Claude Code installation was looked
at for the shape of what it writes: its record marked an install as for the
user or for one project, with that project's folder, and its settings listed
an installed plugin under `enabledPlugins` as true. **Not established:** what
Claude Code writes when you switch a plugin off, and whether it keeps its
record of the install; which folder Claude Code itself goes by when it
decides that a project's install applies; and settings that an organisation
manages for Claude Code, which Sill does not read. Claude Code was not
driven for this page.

## When the search cannot run

If the plugin is not installed, or is switched off, Sill says nothing and
recalls from its own memories alone.

If the plugin is installed, or the setting names one, and the search cannot
run, the hook says so in one line, to you and to your assistant:

```text
[sill] Conversation search could not run: `node` is not on the PATH this hook runs with. Run `sill conversations check` to see what to do. (A failure is said once a session.)
```

If the plugin has no index yet, the line says so. A missing or zero-byte
file counts as no index. The hook skips the search and leaves no failed
command on record. Run `sill conversations sync` to build the index.

The line also appears when the plugin's command has moved, when `node`
cannot be found, when the plugin's index or a folder on the way to it cannot
be read, when the search stops with an error, and when what it printed is
neither a list of results nor the plugin's own "nothing found", whatever
status the command ended with. Every such failure is also written to the
hook's log. The line your assistant gets says one thing more: not to open
the plugin's own files to find out why, because of the hazard above.

**A slow search.** In the runs for this page a search took under a second.
The hook waits 10 seconds for one (`SILL_RECALL_CONVERSATION_SECONDS`, from
1 to 30). If it has not finished by then, the hook stops it, together with
what it started, and makes no further search in that session, so that a
search that does not finish holds up one prompt of a session and no more.
It says so once:

```text
[sill] Conversation search is paused for this session: the plugin's search did not finish in 10 seconds. Later prompts will not wait for it, and a new session tries again. Run `sill conversations check` to see what to do.
```

So a session hears of conversation search twice at most: once of a failure,
and once more if a later search begins a pause. A pause, and having been
told, last twelve hours at most, so a session resumed the next day tries
again and is told again.

**What Sill cannot promise here.**

- The hook remembers what it has told a session, and that a session is
  paused, in small empty files beside its log. Before it searches it writes
  one that says the session is asking, and takes it away afterwards. If it
  cannot write there, it makes no conversation search at all, because it
  could not know at the next prompt that it had already waited; and it says
  so at every prompt, because it cannot note that it has said so.
- A search that finishes just inside its allowance is not a slow one, and
  can take that long at every prompt.
- If the client stops the hook outright while it waits, nothing is said at
  that prompt. The note that the session was asking is still there, and from
  two minutes later the next prompt of that session pauses it and says so.
- What the hook stops is the plugin's command and whatever is still in the
  group of processes that command leads. A process that a command left
  running after it had itself ended in time is not stopped.

**Why the check asks the hook.** `sill conversations check` runs in your
terminal. A hook runs in whatever environment its client gave it, and that
can have a different `PATH` and different settings, above all in an app
started from the Dock. Looking from the terminal, the check would find
nothing wrong with a search that fails only for the hook. So each time its
search fails, the hook leaves a small record beside its log: when, which
kind of failure, the command it tried, whether it found `node` and on what
`PATH`, and which Claude Code folder and project it looked from. Never your
message, the plugin's error output, or anything from a conversation. The
check reads that record, field by field, and puts it first, with the step
for that cause. While the hook's last search is a failed one, the check does
not tell you that conversation search works, whatever it finds from the
terminal. The failure counts as past once that client's hook has made a
search that ran, or once the plugin has been uninstalled or switched off
for the project that hook ran in.

There is one such record for each client, not for each session. A second
session of the same client whose search runs will mark an earlier session's
failure as past, though that session may still be failing; its next failed
search puts the record back.

The record is kept where the hook's log is (`/tmp`, or the folder
`SILL_LOG_DIR` names). If you have set `SILL_LOG_DIR` for the hook, run the
check with the same setting, or it will look in the wrong folder. When it
finds no record, its first line says where it looked.

*Where this comes from.* Sill's side is held by its tests. Run, with the
installed 1.6.0 or a stand-in for it: `node` hidden from the hook, a
different Node.js first on the hook's `PATH`, a command that never finishes,
a setting that names a missing command; in each the hook's line, the record
and the check's account of it were read. **Not established:** whether the
Claude desktop app and the Codex app, when started from the Dock, give hooks
a `PATH` that has `node` on it (where it is missing, Sill's hook also looks
in `/opt/homebrew/bin` and `/usr/local/bin`; the plugin's own sync is started
by Claude Code and has no such fallback); what a client does to a hook it
has waited too long for; and anything about a hook inside a live Claude Code
or Codex session, since nothing here was run inside one.

## How this page was checked

This page was written against episodic-memory 1.6.0, and the plugin is not
Sill's. Sill's own behaviour is held by Sill's tests. What the page says of
the plugin's behaviour comes from three places, and the note in italics at
the end of each section says which:

- **Run**: done with the installed 1.6.0 in a scratch home that held only
  invented conversations, and the result looked at. Nothing in this
  repository can repeat those runs, because the plugin is not in it.
- **Read**: found in the plugin's own code, help text or changelog, and not
  run.
- **Not established**: nobody has found out.

For the opening of the page, which says whose conversations the plugin
copies. Run: a sync in a scratch home with a Claude Code and a Codex folder
named both as its sources, and one with a Cursor and an Oh My Pi folder as
well named all four. Read: the OpenCode route, and the plugin's separate
import of older Cursor history.
