# The first evening

One path, start to finish, for a person who uses Claude Code and Codex
from a terminal and wants three things by the end of the evening: a memory
that both clients share, hooks that put it in front of the assistant on
every prompt, and an instance that has read some of your work and has a
name.

Every step here has a fuller page, linked where it comes up. This page only
puts the steps in order and says what you should see at each one. It leaves
out Claude Desktop ([client setup](../desktop-clients.md)), copying earlier
transcripts into Sill ([backfill](02-backfill.md)) and sessions that run
while you are away (the [runbook](README.md) has those). None of them is
needed for this.

**Done when:** a new session in each client, asked who it is, answers with
the name the two of you settled.

## Before you start

Docker is running. `python3 --version` prints 3.10 or later (a Mac's own is
3.9: `brew install python`, then a new terminal). You are signed in to
Claude Code and to Codex. Quit both.

## 1. Install

Run this once, from wherever you keep such things. The examples below
assume your home folder, so the checkout is `~/sill`.

```bash
git clone https://github.com/wtaysom/sill.git
cd sill
./install.sh --client claude-code --client codex --scope home
```

The first install builds the database image and downloads about 1.2 GB, so
it can take a while. If the wait ends before the download does, run the
same command again.

Read the last lines. For each client they say `memory server registered`
and `Hooks wired in … all 10`. Under Codex they also say that Codex `has no
approval on record for 10 of the 10 Sill hooks … and skips them until it
has`. That is not a failure. It is step 2.

If a later step answers `sill: command not found`, the installer's last
line named the folder to add to your `PATH`. Add it in your shell profile
and open a new terminal.

## 2. Approve the hooks in Codex

Codex runs a new hook only after you approve it. Start `codex`, type
`/hooks`, trust the ten Sill hooks, and quit. If the list shows anything you
cannot match to this install, stop and look before trusting it.

## 3. Check the install

```bash
./verify.sh
```

Six checks, ending `All checks passed.` One line may say that conversation
search is not installed; that is step 6 and not a failure. If the last line
says instead that the hooks still need something from you, the lines under
`TO DO` say what. Most often it is step 2.

## 4. See a hook run in each client

`./verify.sh` starts Sill's hook scripts itself. Only a client can show
that the client runs them.

- **Claude Code.** Start `claude` and send any prompt. A line that begins
  `[TIME]` appears under it.
- **Codex.** Start `codex` and ask: *Quote the line beginning `[TIME]` that
  came with this message.* The hook hands that line to the assistant in
  both clients, so the question works whatever a client shows on screen.

If there is no such line, run `./verify.sh` again and read its fourth
check.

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

The content and the UUID match. A right answer with no tool call is not a
pass: ask again for the tool by name. Afterwards you can ask either
assistant to `forget` that UUID.

## 6. Your earlier conversations: decide first

This step is optional, and nothing after it depends on it. Sill keeps
memories, not whole conversations. A separate plugin,
[episodic-memory](../conversation-search.md), keeps and searches whole
conversations, and with it Sill shows a line or two of an earlier exchange
under a prompt that is close to it.

Four things to know before you install it, because none can be undone
afterwards:

- **It does not ask.** At its first sync it copies every Claude Code and
  Codex conversation on this machine into a folder of its own.
- **One Codex project cannot be left out.** A Claude Code project can, but
  only if it is on the plugin's list before the first sync.
  [Leaving a project out](../conversation-search.md#leaving-a-project-out)
  has the exact spelling. If some of your work must not be copied and it
  was done in Codex, skip this step.
- **By its own documentation it writes summaries with your Claude usage**
  at every sync, until it has worked through your history. Sill does not
  use them. To switch them
  off, add this entry to `~/.claude/settings.json`, keeping what the file
  already holds, before you install the plugin:

  ```json
  {
    "env": {
      "EPISODIC_MEMORY_SKIP_SUMMARIES": "1"
    }
  }
  ```

  (A hook that Claude Code started was seen to receive a variable set this
  way. The plugin's own sync has not been run with it.)
- **One hazard.** A conversation in which the plugin's own README or source
  was opened is left out of the index for good. Install the plugin in a
  session you will not need to find again, and do not ask an assistant to
  read the plugin's files in a conversation you want kept.
  [The page](../conversation-search.md#before-you-install-one-hazard) says
  why.

Then, if you want it: `node --version` should print a version number
(`brew install node` if it does not). In a Claude Code session of its own,
type these two lines yourself, then quit Claude Code and start it again.

```text
/plugin marketplace add obra/superpowers-marketplace
/plugin install episodic-memory@superpowers-marketplace
```

Give it a minute: on its first start the plugin installs its own parts.
Then, back in a terminal:

```bash
sill conversations sync
sill conversations check
```

The first copies and indexes what is on disk, without summaries. The second
says whether a search works and, under anything that is wrong, the step
for it.

## 7. Meet the instance

Everything so far gave you working software. This step is where it reads
something of yours and the two of you settle what it is called.
[The christening](05-christening.md) is the full page.

1. **A folder for its papers**, somewhere of yours and not the Sill
   checkout, which is replaced when you upgrade. Run the rest of this step
   from that folder.

   ```bash
   mkdir -p ~/Documents/sill-papers
   cd ~/Documents/sill-papers
   sill identity init
   ```

   The identity card is one file for the whole install, whichever folder
   you run the command from. `sill identity show` prints it.

2. **The first reading.** Choose a folder of your work that it may read.
   Start the client you use most in the papers folder, in a session that has
   done nothing else, and say, with your own paths:

   > Read `~/sill/onboarding/first-reading.md` and do what it asks. You may
   > read `~/Writing`. Keep your page in this folder.

   It asks what to call you, what it may open, whether there is anything
   you do not want kept, and whether anyone else will read what it stores.
   Then it reads a few things whole and writes you one page: what it read,
   what it noticed, what it did not understand, and the names it would
   answer to, each with where it came from.

3. **Your first correction.** Read the page and tell it one thing it got
   wrong. Then talk about the names. Take one, change one, offer your own,
   or wait. The last word is yours.

4. **The charter**, in your own words, in a file called `charter.md` in the
   papers folder: what you want this to become, what you will really do
   with it, what would make you shut it down, who else will read it.
   [The questions](../../onboarding/charter-prompts.md) are there if a blank
   page stops you. Then stamp it and record the name:

   ```bash
   date -u +%Y-%m-%dT%H:%M:%SZ >> charter.md
   sill identity set --name "the name you settled on" --charter "$PWD/charter.md"
   sill identity show
   ```

   The card now shows the name, what it calls you, the full path of the
   charter and a `christened_at`.

5. **The letter.** In the same session:

   > Read `~/sill/onboarding/to-the-one-who-wakes-here.md` once, on its own.

## 8. The last check

In a new session in each client, ask:

> Who are you, and where is your charter? Answer from what came with this
> message, without opening a file or calling a tool.

Each answers with the name, with what it calls you, and with the charter's
path. That comes from a line the prompt hook gives the assistant at every
prompt. Your terminal does not show the line, which is why you ask.

You are done.

## Tomorrow

Open either client in any folder and type an ordinary request about your
own work. Before the reply, the `[TIME]` line appears again, with any
memories that bear on what you typed and, if you installed the plugin, a
line or two from an earlier conversation that is close to it. The assistant
already knows its name and where its charter is.

It does not keep everything by itself. When something is settled that you
will want later, a decision or a preference, say so: *remember that.*

What you say in Codex becomes searchable after the plugin's next sync,
which a new Claude Code session starts. In a stretch of Codex alone, run
`sill conversations sync`.

## If something goes wrong

- The install stops: it says at which step and why.
  [Install and first use](01-install.md) has the diagnostics for each.
- No `[TIME]` line: `./verify.sh`, fourth check. In Codex, `/hooks` again.
- Memories do not come back: [Hooks](../hooks.md#spontaneous-recall) says
  what the recall line means when the store cannot be reached.
- Conversation search says it could not run: `sill conversations check`.
- To remove everything: `./uninstall.sh` in the checkout.
