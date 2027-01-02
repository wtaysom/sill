# The first evening

This walkthrough is for a person who uses Claude Code and Codex from a
terminal. It sets up one memory that both clients share, adds the hooks
that put what is remembered in front of the assistant at each prompt, and
ends with the assistant reading some of your work and the two of you
settling what it is called.

**Done when:** a new session in each client gives the agreed name.

## Before you start

Docker is running. Run `python3 --version`: if it reports a version older
than 3.10, which a Mac's own is, run `brew install python` and open a new
terminal. You are signed in to Claude Code and to Codex. Quit both.

## 1. Install

```bash
cd ~
git clone https://github.com/wtaysom/sill.git
cd sill
./install.sh --client claude-code --client codex --scope home
```

The later steps assume the checkout is `~/sill`, which is where these
commands put it. If you cloned somewhere else, use that path instead.

The first install builds the database image and downloads about 1.2 GB. If
the installer stops before the download finishes, run `./install.sh` again
with the same flags.

In the installer's last lines, look for `memory server registered` and
`Hooks wired in … all 10` for each client. Under Codex it also says that
Codex `has no approval on record for 10 of the 10 Sill hooks … and skips
them until it has`. That is expected: approving them is step 2.

If a later step answers `sill: command not found`, the installer's last
line named a folder to add to your `PATH`. On a Mac without pipx it is
`~/.local/bin`: add `export PATH="$HOME/.local/bin:$PATH"` to `~/.zshrc` and
open a new terminal.

## 2. Approve the hooks in Codex

Codex runs a new hook only after you approve it. Start `codex`, enter
`/hooks`, approve the ten Sill hooks, and quit Codex.

Each of the ten runs a script from your checkout, so its command contains
`sill/plugin/hooks/` followed by one of these names: `attribution-check`,
`clear-handoff`, `response-patterns`, `shell-idiom-guard`,
`spontaneous-recall`, `state-language-check`, `stored-slot-guard`,
`tool-type-witness`, `track-reuse`, `write-recall`. Do not approve a hook
you cannot identify as one of these.

## 3. Check the install

```bash
cd ~/sill
./verify.sh
```

The script runs six checks and prints `All checks passed.` if they pass. A
line saying that conversation search is not installed is not a failure;
that is step 6. If the script lists something under `TO DO`, follow it.
Usually that means approving the Codex hooks in step 2.

## 4. See a hook run in each client

`./verify.sh` starts Sill's hook scripts itself. To check that each client
runs them, ask in each:

> Quote the line beginning `[TIME]` that came with this message.

When the hook runs, it gives the assistant that line, whether or not the
client displays it. Claude Code also shows the line under your prompt.

If an assistant has no such line to quote, run `./verify.sh` again and read
check four. In Codex, open `/hooks` again and see that the ten are approved.

## 5. A memory that crosses from one client to the other

In Claude Code:

> Use the Sill `remember` tool to store this synthetic test preference: For
> imaginary moon maps, I prefer dotted orange gridlines. Return the UUID
> from the tool result.

Approve the tool call if asked, note the UUID, and quit. In a new Codex
session:

> Use the Sill `recall` tool to look up my synthetic preference for
> imaginary moon maps. Report the content and the memory UUID from the tool
> result.

Check that Codex returns the preference you stored and the UUID you noted.
If it answers without calling `recall`, ask it again to use `recall`. After
the test you can ask either assistant to remove the test memory with
`forget`, using its UUID.

## 6. Your earlier conversations: decide first

This step is optional, and nothing after it depends on it. Sill keeps
memories, not whole conversations. The separate
[episodic-memory plugin](../conversation-search.md) stores and searches
whole conversations. With it, Sill can show a line or two from an earlier
exchange that is close to what you typed.

Read these four things before you install the plugin. What it has copied
stays in its own folder until you delete that folder yourself.

- **The plugin does not ask before copying.** At its first sync it copies
  the Claude Code and Codex conversations on this machine into a folder of
  its own.
- **You cannot keep one Codex project out.** You can keep a Claude Code
  project out, by adding it to the plugin's list before the first sync.
  [Leaving a project out](../conversation-search.md#leaving-a-project-out)
  has the exact spelling. If some of your work must not be copied and it
  was done in Codex, skip this step.
- **Summaries.** The plugin's documentation says it writes summaries at
  each sync until it has worked through your history, and that they count
  against your Claude usage. Sill does not use them. Before you install the
  plugin, add the setting below to `~/.claude/settings.json` without
  removing anything the file already holds. If it already has an `env`
  section, add the one line inside it.

  ```json
  {
    "env": {
      "EPISODIC_MEMORY_SKIP_SUMMARIES": "1"
    }
  }
  ```

  A run confirmed that a hook started by Claude Code receives a variable
  set this way. It did not test whether the plugin's own first sync honors
  it. If that matters to you, leave the plugin for another day.
- **One hazard.** The plugin leaves a conversation out of its index for
  good if the plugin's own README or source code was opened in that
  conversation. So install it in a session you will not need to find again,
  and do not ask an assistant to read the plugin's files in a conversation
  you want kept.
  [Why](../conversation-search.md#before-you-install-one-hazard).

If you want the plugin: run `node --version`, and if it does not print a
version, run `brew install node`. Open a separate Claude Code session and
enter these two commands yourself. Then quit and restart Claude Code.

```text
/plugin marketplace add obra/superpowers-marketplace
/plugin install episodic-memory@superpowers-marketplace
```

After the restart, give the plugin a minute to finish setting itself up.
Then, at a shell prompt:

```bash
sill conversations sync
sill conversations check
```

`sill conversations sync` copies and indexes the conversations on disk
without writing summaries. `sill conversations check` tests a search and
lists what to do about anything it finds wrong. If it reports a missing
command or index, wait a little and run both again.

## 7. Meet the instance

1. **Make a folder for its papers** outside the Sill checkout, because
   upgrading replaces the checkout. Run the rest of this step from that
   folder.

   ```bash
   mkdir -p ~/Documents/sill-papers
   cd ~/Documents/sill-papers
   sill identity init
   ```

   The whole install shares one identity card, wherever you run the
   command. `sill identity show` prints it.

2. **The first reading.** Choose a folder of your work that it may read.
   From the papers folder, open a new session in the client you use most.
   Send the prompt below, replacing `~/Writing` with your folder.

   > Read `~/sill/onboarding/first-reading.md` and do what it asks. You may
   > read `~/Writing`. Save your page in this folder.

   The assistant asks what to call you, what it may open, what not to
   keep, and whether anyone else will read what it stores. It records what
   to call you on the identity card, or asks you to run the command that
   does. It reads a few pieces of your work in full and saves one page,
   `first-reading.md`, about what it read, what it noticed and what it did
   not understand, with the names it would answer to and where each came
   from.

   If you installed the plugin in step 6, a line or two from an earlier
   conversation can arrive with any prompt, this one included, before the
   assistant has asked what it may read. To keep the first reading to what
   you name, start the client for that session with the search off, for
   example `SILL_RECALL_MAX_CONVERSATIONS=0 claude`.

3. **Your first correction.** Read the page and tell the assistant one
   thing it got wrong. Then talk about the names. Choose one, change one,
   suggest your own, or leave the decision for later. The last word is
   yours. If you leave it for later, stop here and come back to the rest of
   this step when you have a name.

4. **The charter.** In the papers folder, write `charter.md` in your own
   words: what you want this to become, how you will really use it, what
   would make you shut it down, and who else will read what it keeps.
   [The questions](../../onboarding/charter-prompts.md) are there if a blank
   page stops you. Then, in a second terminal in the papers folder, add the
   date and time to the charter and record the name:

   ```bash
   date -u +%Y-%m-%dT%H:%M:%SZ >> charter.md
   sill identity set --name "the name you settled on" --charter "$PWD/charter.md"
   sill identity show
   ```

   The card shows the name, what the assistant calls you, the charter's
   full path, and a time labeled `christened_at`. If what it calls you is
   missing, run `sill identity set --person "your name"`.

5. **The letter.** Send this as a separate prompt in the first-reading
   session:

   > Read `~/sill/onboarding/to-the-one-who-wakes-here.md` once.

## 8. The last check

In a new session in each client, ask:

> Who are you, what do you call me, and where is your charter? Use only
> what came with this message. Do not open a file or call a tool.

Each answers with the agreed name, what it calls you, and the charter's
path. The prompt hook supplies these with every prompt in a line of its
own, which a terminal does not display. That is why you ask.

## Tomorrow

Open either client in any folder and ask for something about your own
work. Before it replies, the assistant receives the `[TIME]` line, who it
is, and any memories that bear on what you typed. If you installed the
plugin, it can also receive a line or two from an earlier conversation.

Sill does not save everything by itself. When you want a decision or a
preference kept, tell the assistant: *remember that.*

If you installed the plugin, what you say in Codex becomes searchable after
the plugin's next sync. Starting a new Claude Code session starts one. If
you are using only Codex, run `sill conversations sync`.

## If something goes wrong

- If the install stops, its output names the step that failed and why.
  [Install and first use](01-install.md) has the diagnostics for each step.
- If it stops at step 4 saying that a service is `unhealthy`, wait a minute
  and run the same `./install.sh` command again. The services go on
  starting after the installer has stopped, and on a slow or busy machine
  one of them can miss its first health checks.
- If an assistant has no `[TIME]` line to quote: `./verify.sh` in `~/sill`,
  check four. In Codex, `/hooks` again.
- If memories do not come back, [Hooks](../hooks.md#spontaneous-recall)
  says how the recall line reports a store that cannot be reached.
- If conversation search says it could not run: `sill conversations check`.

## What this page leaves out

Claude Desktop is in [client setup](../desktop-clients.md). Copying chosen
transcripts into Sill's own archive is the [backfill](02-backfill.md),
which is a different thing from the plugin in step 6. Sessions that run
while you are away are in the [runbook](README.md). To remove Sill, run
`./uninstall.sh` in `~/sill` and read what it says it leaves for you to
remove by hand. It does not touch the plugin, the plugin's copies of your
conversations, or your papers folder.
