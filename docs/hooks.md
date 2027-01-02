# Hooks

Sill ships fifteen hooks under `plugin/hooks/`. They fall into five groups:

- **Recall** — `spontaneous-recall`, `write-recall`.
- **Discipline checks** — `track-reuse`, `track-verification`,
  `attribution-check`, `check-agreement`, `check-corrections`,
  `response-patterns`, `state-language-check`.
- **Guards** — `shell-idiom-guard`, `stored-slot-guard`,
  `tool-type-witness`.
- **Materialization** — `precompact-snapshot`, `goodnight-checkpoint`.
- **Session continuity** — `clear-handoff`.

Twelve of the fifteen are non-blocking: they emit `systemMessage` /
`additionalContext` advice but never abort a tool call. The three
exceptions are the whole Guards group — `shell-idiom-guard`,
`stored-slot-guard`, `tool-type-witness` — which return
`permissionDecision: "deny"` on a match. `shell-idiom-guard` blocks a
shell footgun before it runs; the other two block a fabricated or
self-contradicting receipt line before it lands in a journal (see
their sections below — both are opt-in via `SILL_BEAT_JOURNAL_DIRS`
and cost nothing on an install that never sets it). Confirm the split
yourself:

```bash
grep -rl permissionDecision plugin/hooks/
# -> plugin/hooks/shell-idiom-guard.py
#    plugin/hooks/stored-slot-guard.py
#    plugin/hooks/tool-type-witness.py
```

Disabling any hook is a matter of removing one entry from the file the
installer wrote it into: `~/.claude/settings.json` and
`~/.codex/hooks.json` (`$CODEX_HOME/hooks.json` when `CODEX_HOME` is set)
after `--scope home`, or
`<project>/.claude/settings.local.json` and `<project>/.codex/hooks.json`
after `--hooks-for <project>`. Remove the entry; do not comment it out.
These files are strict JSON, and the installer leaves alone a file it
cannot read.

The default wiring is in `plugin/codex.hooks.json.template`. The
installer copies it (with `{{SILL_PLUGIN_DIR}}` substituted) to both
Codex and Claude Code config locations when you run
`./install.sh --hooks-for <project>` or `./install.sh --scope home`, for
the clients selected with `--client`. Five hooks —
`track-verification`, `check-agreement`, `check-corrections`,
`precompact-snapshot`, `goodnight-checkpoint` — are **not** in that
default template; each section below says so and gives what to wire
alongside it if it needs a partner.

Codex enables hooks by default. To disable them, set `hooks = false` under
`[features]` in `config.toml`. Codex also honors the older `codex_hooks`
alias. `sill connect codex` registers the MCP server and preserves these
settings. Use the installer’s hook options when you want Sill callbacks.
[Codex hooks documentation](https://learn.chatgpt.com/docs/hooks#turn-hooks-off)

**Database defaults.** Every DB-touching hook defaults to the same
values `backend/docker-compose.yml` and `backend/.env.example` use —
`SILL_DB_CONTAINER=sill_db`, `SILL_DB_USER`/`POSTGRES_USER=sill`,
`SILL_DB_NAME`/`POSTGRES_DB=sill`. There is no mismatch to work around
on a fresh install; override these only if you renamed the container,
user, or database from the shipped defaults.

```bash
grep -rn "agi_user\|agi_db\|agi_memory" plugin/ backend/*.py backend/scripts/*.py
# -> no output. Nothing in this repo still defaults to the old
#    agi-memory-project names. (This intentionally doesn't grep for the
#    hyphenated "agi-memory" — that string legitimately appears in this
#    repo's own "Ported from agi-memory ..." provenance comments.)
```

---

## Harness support

One template, `plugin/codex.hooks.json.template`, renders to *both*
`.codex/hooks.json` and the `hooks` block merged into
`.claude/settings.local.json` — confirm the single source yourself:

```bash
grep -n "template" install.sh | grep -E "_render_codex_hooks|_merge_claude_hooks"
# -> both functions take the same $template argument, sourced from
#    plugin/codex.hooks.json.template
```

So every hook in the default template is **registered** on both harnesses;
whether it does something useful there is a separate question, answered
per hook below. "Harness-normalized" means the hook was rewired through
`plugin/hooks/_harness.py` (the vocabulary documented in `docs/adapters.md`)
instead of string-matching a Claude-only tool name:

```bash
grep -l "_harness" plugin/hooks/*.py
# -> attribution-check.py, response-patterns.py, shell-idiom-guard.py,
#    spontaneous-recall.py, state-language-check.py, stored-slot-guard.py,
#    tool-type-witness.py, track-reuse.py, write-recall.py
#    (and the modules they share: _recall_passages.py, _recall_phrases.py,
#    _recall_state.py, _session_clock.py)
```

| Hook | Event | Default-wired | Harnesses |
|---|---|:---:|---|
| `spontaneous-recall` | UserPromptSubmit | yes | Claude Code + Codex. Recall reads `prompt`, a field neither harness's payload is known to diverge on (the *inject* slot in `docs/adapters.md`; that compatibility is inferred, not independently confirmed against a live Codex sample). The `[TIME]` header also reads `transcript_path` and `prompt_id` when the payload carries them, and both transcript schemas; without a transcript it falls back to the per-project row. |
| `write-recall` | PostToolUse | yes | Claude Code + Codex. Harness-normalized — `_harness.written_files` reads Claude's `Write`/`Edit`/`MultiEdit` and Codex's `apply_patch` alike, file by file. It needs a session id in the payload; both harnesses send one. |
| `track-reuse` | Stop | yes | Claude Code + Codex. Harness-normalized — `_harness.join_mcp_name` fixes the unseparated Codex transcript join (`mcp__sillrecall_batch` → `mcp__sill__recall_batch`). |
| `attribution-check` | PreToolUse | yes | Claude Code + Codex. Harness-normalized (F2 shell/MCP branch). F1 (the beat-citation check) finds no session files on a fresh install and so warns about every "beat N" it reads, on either harness. |
| `state-language-check` | PreToolUse | yes | Claude Code + Codex. Harness-normalized; also fixes a real bug where the `apply_patch` branch read `tool_input["command"]` (shell's key) instead of `"input"` (the patch body's actual key) — it never extracted anything on Codex even though `apply_patch` was already in its matcher. |
| `shell-idiom-guard` | PreToolUse | yes | Claude Code + Codex. Harness-normalized — this is the guard the previous release's Codex matcher gap disabled there entirely (it matched `tool_name == "Bash"` only). |
| `stored-slot-guard` | PreToolUse | yes | Claude Code + Codex. Harness-normalized; a multi-file `apply_patch` is judged file-by-file via `written_files`, not just its first file. |
| `tool-type-witness` | PreToolUse | yes | Claude Code + Codex. Harness-normalized; same multi-file, file-by-file fix as `stored-slot-guard`. |
| `response-patterns` | Stop | yes | Claude Code + Codex. Response *text* needs no normalization — it reads Codex's `last_assistant_message` directly when present and falls back to walking `transcript_path` for Claude. Its two deliberate-mint checks do: they walk the transcript, whose schema differs by harness, and are harness-normalized (`tool_kind` + `iter_transcript_tool_uses`). Before that they matched only Claude's `assistant`/`tool_use` shape and the tool name `Bash`, so on Codex they returned `False` unconditionally and the echo suppression silently never engaged. |
| `clear-handoff` | SessionStart | yes | Registered on both (the shared template wires it into both configs) but **functionally Claude Code only** — it parses Claude's transcript JSONL shape; a Codex `SessionStart` payload matches nothing here and the hook silently no-ops, which is the documented, intended degrade (see its own section below). |
| `track-verification` | PostToolUse | no | Claude Code + Codex, if wired. Marks verification for *any* non-empty `tool_name` — there's no allowlist to miss a Codex-only name. |
| `check-corrections` | UserPromptSubmit | no | Claude Code + Codex, if wired. Reads `prompt` only, the same harness-agnostic field `spontaneous-recall` relies on. |
| `goodnight-checkpoint` | UserPromptSubmit | no | Claude Code + Codex, if wired. Reads `prompt`, falling back to `message`. |
| `precompact-snapshot` | PreCompact | no | Claude Code in practice. `PreCompact` exists on Codex too (see `docs/adapters.md`'s ground truth), but this hook ignores its stdin payload entirely and writes to a Claude-specific convention (`<project>/.claude/rules/...generated.md`, meant to be `@`-imported from a Claude Code `CLAUDE.md`); never exercised against a real Codex payload. |
| `check-agreement` | Stop | no | **Neither harness correctly, as shipped.** `get_response_text()` reads `data["transcript"]`/`["message"]`/`["response"]` — none of which is Claude Code's real Stop field (`transcript_path`, the field every other Stop hook in this suite reads) or Codex's (`last_assistant_message`). A real Stop payload on either harness falls through to `""`. Pre-existing, not touched by this plan; the hook also isn't in the default template. |

Confirm default-template membership yourself:

```bash
grep -oE "hooks/[a-zA-Z-]+\.py" plugin/codex.hooks.json.template | sort -u
# -> attribution-check.py, clear-handoff.py, response-patterns.py,
#    shell-idiom-guard.py, spontaneous-recall.py, state-language-check.py,
#    stored-slot-guard.py, tool-type-witness.py, track-reuse.py,
#    write-recall.py  (10 of 15)
```

See `docs/adapters.md` for the four-slot contract these harness claims are
tested against, the full tool-name/event/payload divergence table, and what
the conformance suite does and doesn't prove.

---

## spontaneous-recall

**What it does:** On every genuine user prompt, queries sill (via
`psql` against the db container) for relevant memories and optionally
pulls conversation snippets from `episodic-memory`, injecting the
results as `additionalContext`. Every genuine prompt — including a
short one that skips recall itself — also gets a one-line `[TIME]`
header (local time, typed user message count and gap when known), and a
headless/detached-beat gate silences the whole hook for
non-interactive `--print` invocations. Once the identity card holds a
name or the person's name, the assistant's context also opens with one
`[IDENTITY]` line, ahead of everything else. See *The `[IDENTITY]` line*
below. A typed message over 2,000
characters is split into passages for recall. See *Long messages*
below. The hook can also search separately for names and short phrases
in double quotation marks. See *Names and quoted phrases* below.

**When it fires:** `UserPromptSubmit`. Timeout: 45s.

**Env vars:**

- `SILL_DB_CONTAINER` (default `sill_db`), `SILL_DB_USER` (default
  `sill`), `SILL_DB_NAME` (default `sill`).
- `SILL_EPISODIC_MEMORY_PATH` — not needed. Unset, the hook finds the
  episodic-memory plugin where Claude Code records it
  (`~/.claude/plugins/installed_plugins.json`), at every run; with no
  plugin installed it recalls from Sill alone. Set it to the plugin's
  `cli/episodic-memory` file, or to the plugin's folder, to use a copy
  somewhere else, or to `off` to switch the conversation search off.
  Without this setting the hook keeps to Claude Code's record: a plugin
  installed for one project is used only by a session started in that
  project's folder, and one that is switched off (`enabledPlugins` in
  `~/.claude/settings.json`, or in the project's `.claude/settings.json`
  or `.claude/settings.local.json`, which are read over it) is not
  searched. If the record or one of those files is there and cannot be
  read for certain, no search is made. See
  [Searching your earlier conversations](conversation-search.md).
- `PERSONAL_SUPERPOWERS_DIR`, `EPISODIC_MEMORY_CONFIG_DIR`,
  `XDG_CONFIG_HOME` — the plugin's own settings for where it keeps its
  archive and index (default `~/.config/superpowers`). The plugin reads
  all three by itself. The hook reads them in the plugin's order, only
  to see whether there is an index to search, and sets none of them: the
  plugin's command gets the hook's own environment, with two changes.
  When `node` was found off the `PATH`, its folder is added at the end
  of the `PATH`; and `EPISODIC_MEMORY_SUMMARIZER_GUARD` is taken out.
- `SILL_LOG_DIR` (default `/tmp`) — hook log, plus where the recall
  sidecar (`recall-sidecar-<session>.jsonl` / `-recent.jsonl`,
  consumed by `track-reuse`) and the response-pattern carry-forward
  file (written by `response-patterns`, consumed here) both live. The
  log includes the keywords of every prompt long enough to be
  considered, whether or not recall follows. It also includes the
  first 100 characters of each prompt that triggers recall. The new
  lookup entries count distinct names and phrases that contributed
  results. They omit the terms themselves, though those words can
  still appear in the keywords or prompt opening. Only the owner can
  read the log. The conversation search keeps small files here too.
  Three kinds are empty and named for a session:
  `conversation-search-asking-<session>` while a search is being made,
  `conversation-search-paused-<session>` once a session makes no further
  search, and `conversation-search-said-<session>` once it has been told
  of a failure. The hook sweeps away those that are a week old when it
  writes one of the last two. Two kinds are named for a client:
  `conversation-search-hook-<client>.json`, the record of a failed
  search that `sill conversations check` reads, and
  `conversation-search-ran-<client>.json`, written when a search has run
  since that failure. None of them holds a message or anything from a
  conversation.
- `SILL_STATE_DIR`, then `XDG_STATE_HOME` — where the identity card is
  looked for (default `~/.local/state/sill/identity.json`), by the same
  rule as `sill identity`. See *The `[IDENTITY]` line* below.
- `SILL_DETACHED_BEAT`, `SILL_INTERACTIVE`, `SILL_HEADLESS_TOOL` — the
  headless gate, see below.
- Ambient, set by Claude Code itself, not by you:
  `CLAUDE_CODE_ENTRYPOINT` (an `sdk*` entrypoint reads as headless),
  `CLAUDE_PROJECT_DIR` / `CLAUDE_CODE_SESSION_ID` (preferred over the
  payload's `cwd` / `session_id` for stable project/session identity).

| Recall setting | Default | Accepted values and effect |
|---|---:|---|
| `SILL_RECALL_MAX_MEMORIES` | `5` | Integer from 0 through 50. Zero skips store recall. With a positive limit, quoted phrases can add up to three memories beyond it. |
| `SILL_RECALL_MAX_CONVERSATIONS` | `2` | Integer from 0 through 50. Zero skips the optional conversation search. Past the second, conversations are dropped before memories when the context would not fit. |
| `SILL_RECALL_MIN_CONVERSATION_MATCH` | `70` | Integer from 0 through 100. The lowest match, in the plugin's own per cent, at which an earlier conversation is shown; a match at the floor is shown. Zero shows the nearest ones however far off they are, as far as the other rules allow. |
| `SILL_RECALL_CONVERSATION_SECONDS` | `10` | Integer from 1 through 30. The most seconds the conversation search may take. In the runs behind the default a search took under a second. One that uses the whole allowance is stopped, with what it started that is still in its process group, and is the last that session makes. One that finishes just inside the allowance is not, and can recur. |
| `SILL_RECALL_MIN_QUERY_LENGTH` | `20` | Integer from 0 through 10,000. Zero removes the minimum length. The topical keyword check still applies. There is no maximum for a typed message; a prompt over 2,000 characters that nobody typed gets no recall: its context is the time header, with the `[IDENTITY]` line ahead of it when the card gives one. |
| `SILL_RECALL_MIN_SIMILARITY` | `0.25` | Finite number from 0 through 1. Filters actual query cosine similarity in fast recall, independently of its blended score. Zero disables this filter. Hybrid recall uses its own reciprocal rank fusion scores. |
| `SILL_RECALL_NAME_LOOKUPS` | `6` | Integer from 0 through 6. Maximum number of separate name searches per message. A full name and its surname count as two searches. Set to zero to disable them. |
| `SILL_RECALL_QUOTED_LOOKUPS` | `4` | Integer from 0 through 4. Maximum number of quoted phrases to search for per typed message. Matches can add up to three memories beyond `SILL_RECALL_MAX_MEMORIES`. Set to zero to disable phrase searches. |
| `SILL_RECALL_COMMON_NAMES` | empty | Words to exclude from separate name searches. For example, enter your name or the name of your Sill instance. Separate words with commas or spaces. Matching ignores case. |
| `SILL_RECALL_QUIET` | off | Set to `1`, `true` or `yes` to hide the displayed result list. The time header, store recall failure notices and model context still appear. |

Invalid numeric values use the defaults. A failed store recall points to
`spontaneous-recall.log` under `SILL_LOG_DIR`. The prompt continues and can
still receive conversation results.

A conversation search that is switched on and cannot run adds one line to
the summary and one to the model's context, after the store's own failure
line. That is: the plugin's command is gone, `node` is not found, the
plugin's index or a folder on the way to it cannot be read, the search
fails, or what it printed is neither a list of results nor the plugin's
own "nothing found", whatever status the command ended with. The line
names `sill conversations check`. The model's line also tells it not to
open the plugin's own files to find out why: a conversation that holds
certain strings from them is left out of the plugin's index for good.
Every such failure goes to the log. If the plugin has no index yet (the
file is missing or empty), the hook skips the search and says so once a
session. It leaves no failed command on record. A plugin that is absent,
installed for another project only or switched off adds nothing. The hook
also stays silent when Claude Code's record or settings are ambiguous.
`sill conversations check` names the file and says why.

A failure is said once a session. A search that does not finish in its
allowance (`SILL_RECALL_CONVERSATION_SECONDS`) is stopped, and the hook
makes no further search in that session, so a search that does not finish
holds up one prompt of a session and no more. The prompt that meets it is
told that conversation search is paused for the session and why, whatever
was said before; so a session hears of conversation search twice at most.
A new session tries again, and a pause, like having been told, lasts
twelve hours at most. A search that was stopped short of its allowance and
of ten seconds, because the rest of the hook had used the time, is not
counted as slow and pauses nothing.

To keep to that, the hook writes down that a session is asking before it
asks, and takes the note away afterwards (see `SILL_LOG_DIR` above). Three
things follow. Where the folder cannot be written, no conversation search
is made, and the hook says so at every prompt, because it cannot note
that it has said so. A prompt with no session id gets no conversation
search: nothing could remember a pause for it, or tell its own
conversation from an earlier one; a fault that is plain before any
search, such as a missing command, is still said, each time. And a search
whose hook was stopped by its client leaves its note behind: from two
minutes later the next prompt of that session pauses it and says so.

What is stopped with a search is the plugin's command and whatever is
still in the process group it leads: when the time is up, and when the
hook is interrupted or is sent `SIGTERM` or `SIGHUP` while it waits. A
process a command left running after it had itself ended in time is not
stopped, and nothing is if the hook is killed outright.

Each failure also replaces a small record beside the log,
`conversation-search-hook-<client>.json` (one for Claude Code, one for
Codex): when it happened, which kind of failure, the command, whether
`node` was found and on what `PATH`, and which Claude Code folder and
project the hook looked from. It never holds the message, the plugin's
error text or anything from a conversation. `sill conversations check`
runs in a terminal, whose `PATH` and settings are not the hook's, so it
reads this record, field by field, to say what the hook met. A search
that runs afterwards is noted in a file of its own
(`conversation-search-ran-<client>.json`) with the time it came back; the
failure counts as past when that time is later than the failure's, so a
search that ran before a newer failure cannot hide it. There is one record
for a client, not for a session: a second session whose search runs marks
an earlier session's failure as past. The check also counts a failure as
past when the plugin has since been uninstalled or switched off for the
project that hook ran in, unless the hook had `SILL_EPISODIC_MEMORY_PATH`
naming its command.

The hook reads these settings from its process environment. Terminal
launches of Claude Code or Codex CLI can inherit exported variables.
For a GUI that runs the configured hooks, set values on the
`UserPromptSubmit` command itself so they reach the hook regardless of
how the GUI starts. For example, prefix the existing command with
`env SILL_RECALL_QUIET=1 SILL_RECALL_MAX_MEMORIES=3`. Edit the command
in the Claude Code settings or Codex `hooks.json` where it is registered.
Codex may ask you to approve the edited command again. Compose reads
`backend/.env` for the backend. The hook does not load that file.

An upgrade keeps settings written this way. `./upgrade.sh --hooks-for`
does not count them as an edit of the command, and `--force-hooks`
carries them over to the command it writes. Before this was fixed, every
upgrade reported such a command as changed and `--force-hooks` wrote it
back without the settings. The settings must follow `env` directly: an
option to `env` in front of them, such as `-i`, is not read, and what
follows it is not kept.

**Ordinary recall.** The hook searches with the opening of your
message and its keywords. When it can read the previous exchange, it
also searches with the end of the assistant's last reply and the
message you sent before that reply. A memory can therefore turn up
for a topic you didn't mention this time. The hook can read that
exchange from a Claude Code transcript. The heading mentions the
previous exchange only when the hook used it. On the first message
and in Codex, ordinary recall uses just this message. The clock can
count messages in both transcript formats.

**Long messages.** A typed prompt over 2,000 characters is recalled
for passage by passage (`plugin/hooks/_recall_passages.py`). Earlier
versions skipped recall for any prompt that long. The message is split
into what you wrote and what you quoted or pasted:

- The desktop app can wrap your whole message in `<pasted_content>`.
  The hook removes that outer pair if only whitespace or app reminders
  follow its matching closing tag. It also accepts a lone opening tag
  at the start of a message as a wrapper.
- Inside the message, the hook treats tagged pastes as reference
  material, including nested pastes. It reads up to 200,000 characters.
  If it reaches the end of that text without finding a matching closing
  tag, it treats everything from the opening tag onward as pasted.
  A literal `<pasted_content>` in a pasted example can therefore hide
  a request that follows.
- Other reference material includes `>` lines, lines that open with
  an assistant's name and a colon (`Assistant:`, `Claude:`, `Codex:`,
  `ChatGPT:`, `Gemini:`) and an unmarked paste after a short lead
  such as `Here you go...`.
- On a line written `quoted reply — your answer`, the half before the
  spaced dash is what you are answering and rides along with your
  answer. If you never type a spaced dash, this rule does nothing. If
  you use one as punctuation, the words before it stay in the passage
  but names are taken only from the words after it.
- Your own remarks drive the queries, questions first. A paste
  contributes its opening, two inner pieces and its names. The names
  you used are asked as a list of their own, by full-text match only.

Passage recall uses at most 12 passages and 24 store calls, four at a
time, inside the same 15-second window a short prompt gets. The hook
first shows up to two memories found by at least a third of the
passages (at least two passages), then one per passage in turn. The
heading gives the total for all passages combined (up to five rows by
default, set by `SILL_RECALL_MAX_MEMORIES`). It counts any extra rows
from quoted phrases separately. A passage with no row here may still
have memories in the store.

For a list of names, each matching name in the memory gets its own
`on="..."` label. The hook ignores case and recognises some changes
of ending, so “Pettifers” can match “Pettifer”. If it recognises no
name, the label quotes the list. For other passages, `on="..."` quotes
up to 60 characters from the passage. The hook looks for the sentence that
shares the most distinct keywords with the displayed memory. It treats
some English word forms alike, such as “invoice” and “invoices”.
Ties go to the earliest sentence. If no keywords match or the choice
fails, the label shows the opening of the passage. The search still
uses the passage, which can span more than one topic.

`SILL_RECALL_MIN_SIMILARITY` applies as it does to a short prompt. If the
passages find nothing and time remains, the hook tries ordinary recall
with the message's opening and its keywords. In Claude Code this
second search can also use the previous exchange.

A long prompt nobody typed, such as a task notification or a workflow
report, still gets no recall. Its context is the `[TIME]` header, with
the `[IDENTITY]` line ahead of it when the card gives one. The optional
conversation search is asked with the first 2,000 characters of what
you typed.

The passage design was chosen by a blind rating of five candidates on
24 long messages, all from one person. It has not been rated on anyone
else's messages. It was also rated through that installation's
retrieval functions, which are not the ones here: its `fast_recall`
takes as many nearest memories as it is asked for as seeds (150 in the
rating), and Sill's takes five whatever it is asked for. A passage's
fast lane therefore brings back different candidates here. What carries
over is how a message is split and how passages share the places shown.

**Names and quoted phrases.** Suppose you ask whether Ambrose Fenn ever
replaced the mill wheel. A memory about Fenn may say nothing about
wheels. Ordinary full-text search requires all the search terms it
retains, so it can miss that memory. The hook also searches for Ambrose
Fenn separately and ranks the matches by similarity to your message.

The usual minimums apply before either search. By default the prompt
needs at least 20 characters and three topical keywords. Both
`What about Ambrose Fenn?` and `What about "hedgerow arithmetic"?`
are long enough, but each has only two keywords. Neither triggers recall.

**Names.** In messages of up to 2,000 characters, the hook looks for
capitalised words that occur mid-sentence and never appear in lowercase.
It can recognise a two-word name even at the start of a sentence. It
skips several common model and vendor names and any words you list in
`SILL_RECALL_COMMON_NAMES`.

The hook makes up to six name searches. It may search for both a full
name and its surname in parallel. It uses the surname results only if
the full name returns no rows, and labels them with the surname alone,
such as `on="Fenn"`. It compares each matching memory with the first
500 characters of your message.

The hook checks where each pair occurs. When two pairs share a surname
in the same half of a reply, a mid-sentence pair takes precedence over
one that opens a sentence. In
`I wrote to Ambrose Fenn. Remind Fenn about the ledger.` the hook
searches for both pairs and still tries `Fenn` for `Ambrose Fenn`.
If only sentence-opening pairs share the surname, the first gets the
fallback. Mentioning either first name again on its own has no effect
on that choice.

The hook then checks both halves together. If two distinct full names
still qualify for the same surname, it skips that surname search.
This happens with two mid-sentence names and also with
`I wrote to Ambrose Fenn — Remind Fenn about the ledger.`

| Memories matching the name | Minimum cosine similarity |
|---|---:|
| 1–5 | 0.27 |
| 6–20 | 0.35 |
| More than 20 | Skip the name |

Up to two qualifying memories per name enter the ordinary ranking.
A match that ordinary recall also found gets a ranking bonus. With
room for at least two results, the hook reserves one place across all
names. It gives priority to names found in five or fewer memories,
then to higher similarity. If the best name match would otherwise be
missing, it replaces the last result. When ordinary recall is thin,
name matches can take more than the reserved place. With
`SILL_RECALL_MAX_MEMORIES=1`, ordinary recall keeps its winner. If it
finds nothing, the same priority decides which name fills the place.

For messages over 2,000 characters, passage recall still searches for
names together. If it finds nothing and time remains, the fallback
search can look up individual names from the opening of the message.

**Quoted phrases.** You might refer to a note by its title, such as
“hedgerow arithmetic”. In short and long typed messages, the hook
searches for up to four phrases in straight or curly double quotation
marks. Each must contain two to six words and 6–90 characters. The
hook tries to exclude pasted material, quoted replies, URLs, paths,
filenames and commands. Like passage recall, it reads at most the
first 200,000 characters.

The hook counts words by spaces, so text without spaces counts as one
word. It skips a phrase before a spaced dash (` — `) on its line as
part of the reply you're quoting. A run of prose can span paragraphs.
Your half of a reply forms a separate run.

The hook skips straight quotations in a run if it counts an odd number
of straight marks or finds a straight opening mark immediately after
a letter or digit. It still reads curly quotations. The opening-mark
check can miss inch marks after a space, as in `9 " wide and 12 " deep`.
The hook counts straight marks across the whole run, but stops checking
for misplaced opening marks after 200 marks. With an even count, an
inch mark beyond that limit cannot invalidate an earlier pair.

A memory can match the phrase as written, ignoring case. If full-text
search retains at least two terms, a memory containing all those terms
can also match, even when they appear apart. The hook ranks matches by
similarity to the surrounding sentence.

If more than five memories match a phrase, the hook skips it. With one
or two matches, it considers all of them. With three to five, it
considers only the closest. It discards matches with cosine similarity
below 0.27. A qualifying memory already selected gets the phrase label
in place. Only new rows count toward the three memories the hook can
append across all phrases. If the output is too long, it removes these
additions first.

**Reading the results.** The assistant sees `on="..."` for a name or
phrase lookup, even when ordinary recall also found the memory. In an
ordinary recall block, an unmarked row may relate to the previous
exchange if the heading mentions it. A phrase can appear alongside
another label, including a passage from a long message. Each label
shows up to 60 characters.

For a memory longer than 400 characters with a phrase label, the
assistant sees the opening 120 characters and up to two stretches
of 140 characters each. A phrase in the opening leaves both stretches
free. If it first appears later, one stretch starts a little before
it to show what follows. A name on the same row keeps its excerpt,
which can take both stretches when the title is in the opening.
Several titles can leave less room for the opening and surrounding
text. The whole excerpt fits in 406 characters.

Only the sentence where you quoted the phrase guides the phrase lookup.
For the excerpt, its keywords count as near. The hook leaves out the
phrase's own words unless they never appear together in the memory.
Your question may come just before or after that sentence. The hook
counts other keywords from those two neighbouring sentences in your
own words as far. If a part of a long message also found the memory,
its other keywords count as far too.

Each time there's room for another stretch, the hook looks first at
stretches that hold a near word. It picks the one with the most near
words the excerpt hasn't shown yet, then the most near words in all,
then the earliest. The opening and every stretch already chosen count
as shown. Far words get a stretch only when no stretch that is left
holds a near word, and they are counted the same way. Each word counts
once per stretch, with “settle” and “settled” counting as the same word.
Most of the spare room goes after the matching words, where the answer
often follows. If neither kind of word matches, the hook uses the
ordinary excerpt for the sentence with the phrase. The assistant sees
the pieces in reading order.

The assistant can read the full memory by passing the eight characters
after `id=` to the MCP tool `recall_by_id`, or several such IDs to
`recall_batch`. A prefix of at least eight hexadecimal digits must
be the start of exactly one memory's ID, counting archived memories.
If several match, the tool lists up to four full UUIDs; pass the one
you mean. If the one memory it names is archived, the tool says so and
gives the full UUID, and does not return it: `sill show` with that ID,
in a terminal, prints an archived memory whole. If none match, check
the ID. Both tools return the full UUID. Tools that change or link
memories, including `forget`, `update_importance` and `connect`,
require the full UUID.

Inside the brackets, `stored=2026-12-26` gives the local date Sill
stored the memory, when available. The original statement may be
older. `imp=` gives the memory's importance. The summary you see
uses relative ages, such as `epis (today)`. Both displays omit search
scores because fast recall, hybrid recall and separate lookups use
different scales.

**Timeouts and failures.** The ordinary memory searches and both kinds
of lookup share a 15-second retrieval budget. Each additional search
gets at most four seconds, or whatever time remains if that is shorter.
If every ordinary search fails, the hook skips the additional searches
and reports the failure. Each fast, hybrid, passage, name or phrase
query counts separately. A query that ran out of time before it
started counts as failed. An empty answer counts as a success.

After the time header the assistant sees one of these blocks when
queries fail or the hook shows previews because it could not fetch
the full text. The counts below are examples.

```text
[RECALL UNAVAILABLE] All 4 of this message's memory queries failed, so no stored memory could be looked up. The absence of memories here says nothing about what is stored.
Log: /tmp/spontaneous-recall.log
```

```text
[RECALL INCOMPLETE] 2 of this message's 4 memory queries failed. The memories shown are what the other queries found; any that only the failed queries would have found are not here.
Log: /tmp/spontaneous-recall.log
```

```text
[RECALL INCOMPLETE] The full text of these memories could not be fetched, so each is shown as a preview of its opening and may be cut short. A memory that only a name or phrase lookup found may be missing.
Log: /tmp/spontaneous-recall.log
```

The block comes before any results and counts toward the output limit.
If both failures occur, one block gives the query counts first and
then the preview warning. If no memories fit, the hook omits the
preview warning. For a partial search with no memories shown, the
block says whether the other queries found nothing or their results
didn't fit. If every query answered and nothing matched, no block appears.

You see the corresponding line even in quiet mode.

```text
[sill] Store recall failed. See /tmp/spontaneous-recall.log for details.
[sill] Store recall incomplete: 2 of 4 queries failed. See /tmp/spontaneous-recall.log for details.
[sill] Store recall incomplete: full text could not be fetched; previews are shown. See /tmp/spontaneous-recall.log for details.
```

The first failure's details go to the log under `SILL_LOG_DIR` (default
`/tmp`). The assistant gets the log path only.

If an individual lookup times out or the database cannot complete it,
the hook continues with the other results. It logs `Name lookup could
not complete` or `Quoted-phrase lookup could not complete`. If fetching
the full text fails, the hook logs `Full content fetch failed` and
shows the ordinary recall previews in their original order, including
any result a name displaced. Phrase labels stay on matching previews,
even if the words lie beyond the preview. If ordinary recall found
nothing, the hook shows the previews from name and phrase searches
instead. The log says which previews it used.

**Cost.** A message with no eligible names or phrases triggers no
additional searches. At a limit of one memory, the hook skips name
searches whenever ordinary recall finds a result. The hook can start
up to 10 extra lookups, each in its own process. It runs up to six
name searches, four at a time, followed by up to four phrase searches
in parallel. On a slow database these lookups can use up to 12 seconds
of the shared 15-second retrieval budget.

Two database calls have separate time limits. Before printing results,
the hook fetches the full text in one call (up to 15 seconds). After
printing, it records which memories it showed in one update (up to 10
seconds). If ordinary recall finds nothing, an extra match can trigger
both calls. Both are bounded by the time left in the hook's subprocess
budget. The host's 45-second timeout is unchanged.

To reduce the wait, lower `SILL_RECALL_NAME_LOOKUPS` or
`SILL_RECALL_QUOTED_LOOKUPS`. Set either to zero to disable that search.

The case-insensitive phrase search scans the text of every active
memory. In a test with 5,000 synthetic memories of about 1,300
characters each and fixed test embeddings, the scan took about 40
milliseconds. We have no measurement for a large store.

**How reliable are these thresholds?** They were chosen using one
person's memories and one embedding model. The phrase rule came from
a single missed match and a handful of follow-up examples. Neither
rule has been evaluated on another person's store.

The similarity thresholds are fixed. Changing
`SILL_RECALL_MIN_SIMILARITY` or choosing another embedding profile
doesn't adjust them. In a smaller store, more names are likely to
fall below the 20-memory cutoff.

**The `[TIME]` header.** Your terminal summary (`systemMessage`) and
the assistant's context (`additionalContext`) show the same local
time, count and gap. Only messages you typed count. After the clock,
the wording depends on who reads it.

| Prompt | Your terminal | Assistant's context |
|---|---|---|
| In this session | `msg #2 this session · 7h 14m since your last message.` | `typed user message #2 this session · 7h 14m since the previous typed message.` |
| Queued while the assistant was working | `msg #2 this session · sent 1m 58s ago, 1m 1s after your last message.` | `typed user message #2 this session · sent 1m 58s ago, 1m 1s after the previous typed message.` |
| First recorded in a project | `first exchange recorded for garden.` | `first typed user message recorded for garden.` |
| New session | `new session (msg #1) · last worked in garden 1h 30m ago` | `new session (typed user message #1) · last typed user message in garden 1h 30m ago` |
| Task notice | `not a typed message · 10m 45s since the last typed message (#2 this session).` | `not a typed message · 10m 45s since the last typed user message (#2 this session).` |

The hook reads the count and gap from the session's own transcript
(`plugin/hooks/_session_clock.py`), found through the `transcript_path`
the harness hands the hook. A `prompt_id`, when the harness gives one,
tells the prompt's own transcript entry from an earlier message with
the same words. Earlier versions read one `session_activity` row per
project that every prompt overwrote, so a background task notice or a
second session in the same project reset the gap and the count.

- A prompt nobody typed leaves the row alone. Without a known gap,
  both lines end with `not a typed message.`
- For a queued message the gap ends when you sent it. After a minute
  in the queue, both lines also say how long ago you sent it.
- A session's first message reads the project row. After a break of
  two hours or more between sessions, both lines add
  `— consider what may have changed upstream since.`
- Without a readable transcript the row answers as before. Claude Code
  documents `transcript_path` for every hook event. Whether Codex
  passes one to `UserPromptSubmit` is not confirmed in this repository,
  so a Codex session may get the row. If neither source can supply
  timing for a typed message, both readers get just the clock.

**The `[IDENTITY]` line.** Once the identity card (`sill identity`,
[Identity](identity.md)) holds a name or the person's name, the
assistant's context opens with one line read from the card and from
nothing else. Your terminal summary does not have it.

| The card holds | Assistant's context, its first line |
|---|---|
| A name and the person | `[IDENTITY] You are Ada, the Sill instance that works with Grace. Your charter: /home/grace/notes/charter.md.` |
| A name only | `[IDENTITY] You are Ada, a Sill instance. Your charter: /home/grace/notes/charter.md.` |
| The person only | `[IDENTITY] You are the Sill instance that works with Grace. You have no name yet.` |
| A name, and a charter path with no folder | `[IDENTITY] You are Ada, a Sill instance. Your charter's path is stored without its folder; 'sill identity set --charter <full path>' mends it.` |
| Neither, or no card | no line |
| A card that cannot be read | `[IDENTITY] The identity card at /path/to/identity.json could not be read (invalid JSON (...)).` |

- The line is always the first line of the hook's context: ahead of a
  pattern check, when there is one, and ahead of the `[TIME]` line. So a
  client that shortens a long hook text and keeps its beginning keeps
  the line.
- After the line come the pattern check if there is one, the `[TIME]`
  line and any recall, in the order they have with no card.
- The charter sentence is left out when the card has no `charter_path`.
- A charter path is an address, so it is printed exactly as stored,
  spaces included, or not at all. One that is not a full path is never
  given as one: a card christened by an earlier version's runbook holds
  `charter.md`, which names nothing in the project a session happens to
  be opened in, and gets the sentence in the fourth row until `sill
  identity set --charter` is run again. One that holds a control
  character or a line break, or runs over 400 characters, is replaced
  by a pointer to `sill identity show`, which prints it whole.
- The line is there whenever the hook prints anything: a two-word
  greeting and a long prompt nobody typed included. The store is not
  asked for it. A prompt the hook is silent for (the headless gate, a
  `System:` prompt, an empty one) still gets nothing.
- The line is counted against the output size below before any memory
  is kept. It takes room like any other line, so a context already at
  the limit keeps a memory or two fewer than it would have without it.
- In a name, control characters and line breaks become spaces and the
  name is cut at 80 characters.
- A missing card is not an error. It adds no line, and a prompt in a
  home with no card writes to the log exactly what it wrote before this
  line existed: a greeting does not open the log at all.
- An unreadable card is said in the line, and the hook exits 0 as
  always. That line takes room in the same way.
- When the hook finds a card, the log gets one entry for the prompt:
  `Identity card: shown (<path>)`, `no name or person (<path>)` or
  `unreadable (<path>)`, with the card's path and never a name. With no
  card there is no entry. If a christened instance's sessions get no
  line, or another card's line,
  [Identity](identity.md#how-a-session-learns-who-it-is) says how that
  comes about and what to do.

**What counts as typed.** A prompt is taken as typed unless it opens
with `<` or `System:`, or is the desktop app's request for a suggested
reply. Three wrappers are seen through: the Claude desktop app's
`<pasted_content>`, Cursor's `<timestamp>`/`<user_query>` and Codex
Desktop's `# Files mentioned by the user:` preamble. So are the notes
the Claude desktop app puts in front of your words (`<system-reminder>`
blocks, for a session you started from a card or the list of linked
sessions): whether you typed the prompt is decided on what follows
them, and recall is asked with what follows them. When what follows
them is shorter than `SILL_RECALL_MIN_QUERY_LENGTH`, such as `Yes, try
it`, ordinary recall still uses the whole prompt, note included. Phrase
searches exclude reminder blocks wherever they appear, including
nested reminders. A single `<pasted_content>` block around the entire
message counts as a wrapper. When a request follows a paste, only the
request supplies quoted phrases, even if the paste contains another
paste. Passage recall also treats the leading paste as material.

The rule has a cost. A message of your own that opens with `<`, such as
pasted HTML or XML with nothing before it, is read as machine-written.
Its header says `not a typed message`, it does not advance the clock,
and if it is over 2,000 characters it gets no recall. A word in front
of the markup avoids that.

**Output size.** Claude Code replaces a hook's context over 10,000
characters with a file path and a 2,000-character preview, and does
not ask the model to open the file. The hook keeps its context under
9,500 UTF-16 units. A character outside the basic multilingual plane
counts as two. A pattern check gets at most 3,000 units. The hook bounds
the time and failure lines too, so even very long paths leave room for
the full identity line and both warnings. To fit the remaining space it
drops conversations past the second from the end, then memories from the
end, then the first two conversations. Only what was printed is journalled for
`track-reuse` and counted as shown.

**The headless gate.** `claude --print` (SDK/headless) invocations
have no human on the other end — they must not get recall injected,
nor advance the activity clock. The gate defaults to *interactive* and
excludes only the known-headless family (blacklist, not whitelist): an
`sdk*` entrypoint, or `SILL_DETACHED_BEAT=1`, silences the hook —
unless `SILL_INTERACTIVE=1` overrides it back on (for a front-end that
drives `--print` on behalf of a real person). `SILL_HEADLESS_TOOL=1`
is the opposite override, an explicit "be quiet" that always wins.

**How to disable:** delete the `UserPromptSubmit`
entry that calls `spontaneous-recall.py`. The other hooks will continue
to work; you just won't get pre-prompt context, the `[TIME]` header or
the `[IDENTITY]` line.

**Canned test** (headless gate — no DB needed):

```bash
printf '%s' '{"prompt": "What did we decide about the migration lane last week?"}' \
  | SILL_DETACHED_BEAT=1 python3 plugin/hooks/spontaneous-recall.py
echo "exit: $?"
# -> exit: 0, no stdout — the gate fires before any DB call.
```

**Canned test** (the `[IDENTITY]` line — no DB needed). Run this from
the checkout root. The card is made in a scratch directory, and the
whole of it is one command: if the installed Python environment is not
found, or the scratch directory cannot be made, nothing after that runs
and your own card is never touched. The hook imports its dependencies
before it reads a prompt, so it is run with the installed interpreter,
as in the `write-recall` test below.

```bash
sill_bin_dir="$(bash -c 'source scripts/install_common.sh && sill_backend_bin_dir')" &&
demo_dir="$(mktemp -d)" && [ -d "$demo_dir" ] && {
  (cd backend && SILL_STATE_DIR="$demo_dir" python3 -m scripts.identity_card set --name Ada --person Grace) >/dev/null &&
  printf '%s' '{"prompt": "hello"}' \
    | SILL_STATE_DIR="$demo_dir" SILL_LOG_DIR="$demo_dir" "$sill_bin_dir/python" plugin/hooks/spontaneous-recall.py \
    | python3 -c 'import json, sys; print(json.load(sys.stdin)["hookSpecificOutput"]["additionalContext"])'
  rm -rf "$demo_dir"
}
# -> [IDENTITY] You are Ada, the Sill instance that works with Grace.
#    [TIME] Mon 2027-01-04 09:12 CST
```

---

## write-recall

**What it does:** After the assistant writes or edits a file, recalls
memories that bear on the text it just wrote and injects up to three of
them as `additionalContext`. A memory about the thing being written
arrives while it is being written, not at the next prompt.

One callback recalls for one file: the first path in the tool call that
has not been recalled for in this session and that had at least 80
characters added. Recall is asked with the first 1,500 of those
characters. Only memories not already shown in this session, by this hook
or by `spontaneous-recall`, are shown. A path gets one fully answered
search per session. That includes a search that found nothing.

The hook skips a path with a component named `logs`, `data`, `.git`,
`node_modules`, `.venv` or `memory-backups`, and a file ending `.log`,
`.jsonl`, `.csv`, `.sqlite` or `.db`.

The context reads `[WRITE RECALL] Context for <path>:` followed by one
line for each memory with its type, full id and source details.
The hook combines fast and hybrid results and omits their scores
because the two searches use different scales.

Every failed search gives the assistant a notice. If some queries
answered, new matches usually follow the notice. If the session's
state file is busy or the search outlived its lease, the notice comes
alone and a later write can search the path again.

```text
[sill] Write recall unavailable: the memory queries for this path failed, so what you just wrote was not checked against stored memories. Write recall is paused for two minutes; the path is searched at a later write.
[sill] Write recall incomplete: 1 of 6 queries failed. Write recall is paused for two minutes; the path is searched again at a later write.
```

If the hook cannot save the pause in the session's state file, the
notice ends after the first sentence. A saved pause covers every path
in this session. After two minutes the next eligible write to the
path can try again. Another failure restarts the pause if the hook can save it.

If the hook cannot fetch the full text for new matches, it adds
`[sill] Full text could not be fetched; previews are shown.` above the
previews. That fetch is separate from the search. If all search queries
answered, the path is done and other writes can search immediately.

**When it fires:** `PostToolUse` matching
`Write|Edit|MultiEdit|apply_patch` (`apply_patch` is Codex's write tool;
a multi-file patch is read file by file through `_harness.py`). Timeout:
30s. The hook's own deadline is 25 seconds.

It is silent for a detached or headless call (the same gate as
`spontaneous-recall`), for a payload with no session id, and when
`SILL_WRITE_RECALL=0`.

**Env vars:**

- `SILL_WRITE_RECALL` (default on) — set to `0` to turn the hook off.
- `SILL_RECALL_MIN_SIMILARITY` (default `0.25`) — the same floor
  `spontaneous-recall` uses.
- `SILL_LOG_DIR` (default `/tmp`) — where the session's record of shown
  memories and recalled paths lives (`recall-state-<session>.json`,
  `recall-sidecar-<session>.jsonl`), shared with `spontaneous-recall`
  and read by `track-reuse`.
- `SILL_DETACHED_BEAT`, `SILL_INTERACTIVE`, `SILL_HEADLESS_TOOL` — the
  headless gate.

`docs/extending.md` ("Prompt and write recall") has the time budget, the
session state files and their limits.

**How to disable:** set `SILL_WRITE_RECALL=0`, or remove the
`PostToolUse` entry whose command is `write-recall.py`.

**Canned test** (no DB needed). Run this from the checkout root. The
installer's helper finds the Python environment installed by pipx or
the fallback virtual environment. The hook imports its dependencies
before checking how much text was written.

```bash
sill_bin_dir="$(bash -c 'source scripts/install_common.sh && sill_backend_bin_dir')" &&
printf '%s' '{"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Write", "tool_input": {"file_path": "/tmp/note.md", "content": "A short note."}}' \
  | "$sill_bin_dir/python" plugin/hooks/write-recall.py
echo "exit: $?"
# -> exit: 0, no stdout: fewer than 80 characters were written, so nothing is asked.
```

---

## track-reuse

**What it does:** When the agent stops, extracts memories recalled
this turn — from MCP `recall`/`hydrate` tool_results, plus a sidecar
for recall paths that bypass MCP entirely (`spontaneous-recall`'s own
injections) — and checks the response text for evidence of reuse: a
memory's id, or a body phrase sampled from beyond its first six words
(the head is what a citation reproduces, not what reuse looks like).
Guard-approved detections call `record_memory_reuse()` (migration
006), which both bumps the compatibility `reuse_count`/`last_reused`
aggregate on `memories` and appends an append-only provenance row
(detector version, evidence, session, the memory's force/speaker at
detection time).

**When it fires:** `Stop`. Timeout: 30s.

**Three guards against false positives:**

1. **Body-sampled evidence** — phrases are sampled starting after the
   first 6 words of a memory's content, never the head, so quoting a
   memory (a citation) doesn't look identical to reusing it.
2. **Shared-phrase rejection** — a phrase that also appears in ≥2
   recalled memories' own content is a title, not evidence; near-twin
   memories co-firing on boilerplate they share by construction is not
   reuse.
3. **Burst limit** — more than 3 guard-2 survivors in one Stop event
   looks like a citation sweep, not that many genuine reuse events; the
   whole batch is zeroed rather than partially trusted.

**Env vars:**

- `POSTGRES_HOST` (default `localhost`), `POSTGRES_PORT` (default
  `5432`), `POSTGRES_DB` (default `sill`), `POSTGRES_USER` (default
  `sill`), `POSTGRES_PASSWORD` (default `sill_password`) — direct
  Postgres connection via `psycopg2`, not `docker exec`.
- `SILL_LOG_DIR` (default `/tmp`) — hook log, plus where the recall
  sidecars this hook reads live.

**Degrades to a no-op, never crashes the Stop event,** when
`psycopg2` isn't importable under whatever interpreter runs the hook,
or when the DB connection fails — either way it logs why and skips
tracking rather than raising.

**How to disable:** remove the `track-reuse.py` entry from the `Stop`
block. The cost: importance decay and the reuse-event provenance table
lose their only signal; the discipline checks still work.

**Canned test** (no recalled memories → immediate no-op):

```bash
printf '%s' '{"hook_event_name":"Stop","last_assistant_message":"A plain reply with nothing recalled."}' \
  | python3 plugin/hooks/track-reuse.py
echo "exit: $?"
# -> exit: 0, no stdout (logs "recalled_memories n=0" to SILL_LOG_DIR).
```

---

## track-verification

**What it does:** On every tool call, records that a verification tool
ran (Bash / Read / Grep / etc.) by writing to a turn-scoped state
file. The `check-agreement` hook reads this file to know whether the
agent verified before agreeing.

**When it fires:** `PostToolUse`, no matcher, if you wire it — **not
in the default template.** It's only useful paired with
`check-agreement` (below); wire both together or neither.

**Env vars:**

- `SILL_LOG_DIR` (default `/tmp`) — controls where
  `verification-state.json` and `agreement-hook.log` live.

**How to disable:** don't wire it (default). If wired and you remove
it while `check-agreement` stays wired, `check-agreement` will always
think no verification happened and warn on every agreement phrase.

**Canned test:**

```bash
printf '%s' '{"tool_name": "Bash"}' | python3 plugin/hooks/track-verification.py
cat /tmp/verification-state.json
# -> {"verified": true, "tool": "Bash", "timestamp": "..."}
```

---

## attribution-check

**What it does:** Two drift classes, both flagged for manual review,
never blocked:

- **F1**: "beat N" citations. Checks the cited beat number against
  `docs/gnomon-sessions/beat-NNN-*.md` and translates legacy drift via
  `NUMBERING.md`. Useful only in the house project this hook was
  ported from. A fresh install has no `docs/gnomon-sessions/`, and
  there F1 does not go quiet: no file is exactly what it warns about.
  A memory that says "beat 27" (the word and a number of up to three
  digits) gets `'beat 27' cited but no file beat-027-*.md exists`. It is
  quiet only about a number that has a file of that name in
  `SILL_BEAT_SESSIONS_DIR`.
- **F2**: authorship patterns. Five name nobody: "you wrote", "you
  said", "your quote", "I concluded", "I wrote". Three name the
  instance or its person: "Ada said" and the like for the instance,
  "Grace wrote" and the like and "quoted Grace" for the person.

  The hook ships no names. It reads the two from the
  [identity card](identity.md) each time it runs, through the reader
  `sill identity` and the prompt hook use, and puts each in as literal
  text where `F2_PATTERNS` in the hook file says `{instance}` (the
  card's `name`) and `{person}` (the card's `person`). So a name with a
  dot or a bracket in it means only itself, and a name of several words
  is looked for whole. They are the names the `[IDENTITY]` line gives a
  session. A name the card does not have gives no pattern: before the
  christening only the person's patterns and the five run, and with no
  card, or a card that cannot be read, the five run alone. Nothing
  fails for want of a card.

  One claim is counted once. When the instance's name is the end of its
  person's (`Lee` and `Jane Lee`), or the two are the same, "Jane Lee
  said" holds "Lee said": a match that lies inside another pattern's
  match is not a second claim, and the longer one is reported.

**What it reads.** The text about to be stored, in these forms and no
others:

- the `content` of `remember`;
- each memory's `content` in the `memories` of `remember_batch`;
- a shell command that contains the words `sill.py notice`: the text
  after them, quoted or up to the first option.

The matcher below starts the hook for more than that, and the hook
reads nothing from the rest. A `remember_batch_raw` call carries its
texts under `contents`, which is not read, so a raw batch is not
checked. A shell command that stores through the console script (`sill
notice "..."`) does not contain `sill.py notice` and is not checked.
Text shorter than 20 characters is not checked either: "Grace said
yes." passes here, though the reply rule `authorship-attribution`
(under *response-patterns*) flags the same words in a reply.

**When it fires:** `PreToolUse` matching
`mcp__sill__(remember|remember_batch|remember_batch_raw)|Bash|exec|exec_command|shell|shell_command`
(`exec`/`exec_command`/`shell`/`shell_command` are Codex's four shell
tool names; see `_harness.py` for the full harness-normalization mapping).

**Env vars:**

- `SILL_PROJECT_ROOT` (default `cwd`) — where to look for session
  files for the F1 check.
- `SILL_BEAT_SESSIONS_DIR` (default `<root>/docs/gnomon-sessions`).
- `SILL_LOG_DIR` (default `/tmp`).
- `SILL_STATE_DIR`, then `XDG_STATE_HOME` — where the identity card is
  looked for (default `~/.local/state/sill/identity.json`), by the same
  rule as `sill identity`.

**How to disable:** remove the `PreToolUse` entry whose command is
`attribution-check.py`. There is no switch for F1 alone: with no
sessions directory it warns about each "beat N" it reads, as above.

**Canned test.** Run this from the checkout root. The card is made in a
scratch directory, and the whole of it is one command: if the scratch
directory cannot be made, nothing after that runs and your own card is
never touched.

```bash
demo_dir="$(mktemp -d)" && [ -d "$demo_dir" ] && {
  (cd backend && SILL_STATE_DIR="$demo_dir" python3 -m scripts.identity_card set --name Ada --person Grace) >/dev/null
  printf '%s' '{"tool_name": "mcp__sill__remember", "tool_input": {"content": "Grace said the deploy window closes Friday, so you wrote the runbook update."}}' \
    | SILL_STATE_DIR="$demo_dir" SILL_LOG_DIR="$demo_dir" python3 plugin/hooks/attribution-check.py
  rm -rf "$demo_dir"
}
# -> {"systemMessage": "[attribution-check] 2 attribution claim(s)", ...}, exit 0.
#    Leave out the line that sets the card and there is no card: 1 claim, "you wrote".
```

---

## check-agreement

**What it does:** On Stop, checks whether the response contains an
agreement phrase ("you're right", "my apologies", "good catch", …)
and whether a verification tool ran this turn (via
`track-verification`'s state file). If agreement with no verification,
injects a self-check reminder.

**When it fires:** `Stop`, if you wire it — **not in the default
template.** Meaningless without `track-verification` also wired (see
above); together they're the two-hook verify-before-agree pair.

**Env vars:** `SILL_LOG_DIR` only.

**How to disable:** don't wire it (default). If wired, remove from the
`Stop` block. Note that `response-patterns` also catches agreement
phrases via `response-patterns/agreement.md`; `check-agreement` is the
stricter version that conditions on verification state.

**Canned test:**

```bash
printf '%s' '{"message": "You are right, my mistake."}' \
  | python3 plugin/hooks/check-agreement.py
# -> {"additionalContext": "[SELF-CHECK] Did you verify before agreeing? ..."}, exit 0.
```

---

## check-corrections

**What it does:** On every user prompt, (a) clears the per-turn
verification state file, and (b) checks the prompt against a list of
correction patterns ("you're wrong", "actually", "are you sure",
"did you check", …). If a correction looks likely, injects context
telling the agent to verify before responding.

**When it fires:** `UserPromptSubmit`. Not wired in the default
template — add it if you want the reset + nudge behavior.

**Env vars:** `SILL_LOG_DIR` only.

**How to disable:** don't wire it (default). If you wired it and
want it off, remove the `UserPromptSubmit` entry.

**Canned test:**

```bash
printf '%s' '{"prompt": "Are you sure that is right?"}' \
  | python3 plugin/hooks/check-corrections.py
# -> {"systemMessage": "[sill] Correction detected — verifying before responding", ...}, exit 0.
```

---

## response-patterns

**What it does:** On Stop, scans the response against a directory of
markdown rule files (YAML-ish frontmatter + regex `patterns`; comment
lines inside the frontmatter are tolerated and no longer reset a list
mid-parse). Two checks run outside the rule-file mechanism: one for a
reply that says it will store something and stores nothing, and a
local-model insight detector that can auto-store a genuinely novel
insight via `sill notice` (off by default, see `SILL_INSIGHT_DETECT`),
guarded by a fail-closed home-project gate and deliberate-mint
suppression so that auto-store never duplicates something you already
stored yourself. Both run whenever the rules directory holds an enabled
rule with a pattern in it, whether or not that pattern could be filled
in with a name (see *Rule files*). With no such rule the hook stops
before them, as it always has. Matches log to
`{SILL_LOG_DIR}/response-patterns-data.jsonl` (the rule, the words it
matched, the first 200 characters of the reply, the session id and the
working directory); warnings also carry
forward to the *next* prompt via a per-session sidecar — a Stop hook
fires after the reply is already on screen, so this is the earliest it
can actually warn you — which `spontaneous-recall.py` reads and
consumes.

The shipped rule set (`plugin/response-patterns/`):

| File                         | What it catches |
|-------------------------------|-----------------|
| `agreement.md`                | Agreement phrases without (separate) verification |
| `authorship-attribution.md`   | Authorship/quotation claims in outgoing prose ("you wrote", "I concluded", …, and "Ada said", "quoted Grace" for the two names on the identity card) |
| `block-hedge.md`              | Ned Block-style P/A disclaimers performed as a verbal tic |
| `hedging.md`                  | "hard to say", "may never know", … — stopped-thinking phrases |
| `meta-deflection.md`          | "great question", "many perspectives", … — stalling |
| `noted-without-noting.md`     | "I should store this" without actually storing |
| `state-language.md`           | Borrowed embodied-state phrases ("attention fading", …) |
| `storage-deference.md`        | Asking permission to store instead of storing |

**The two names.** `authorship-attribution.md` looks in a reply for
"Ada said" and "quoted Grace", the sentences `attribution-check` looks
for in what is stored, and like it ships no names. Its patterns say
`{instance}` and `{person}` where a name goes, and the hook fills them
in from the [identity card](identity.md) when it loads the rules: see
*Rule files* below. A name the card does not have leaves that pattern
out. With no card, or a card that cannot be read, the patterns that
name nobody ("you wrote", "your draft", "I concluded") are the ones
that run, and nothing fails.

The two are not one check run twice. This rule reads every reply,
however short, and reports one match: that of the first pattern in the
file to find one, or the longer match when that one lies inside another
name pattern's ("lee said" inside "jane lee said"). `attribution-check`
reads only what is about to be stored, and not all of that (see *What
it reads* in its section), skips text under 20 characters, and lists
every claim it finds.

**When it fires:** `Stop`. Timeout: 45s.

**The home-project gate (fail-closed).** `SILL_HOME_PROJECT` names the
one project where insight auto-store is **suppressed** — the project
that mints deliberately (`sill notice` / MCP `remember`), where an
auto-store would only echo something already recorded. Every other
project is eligible for auto-store. Leave it **unset** and the gate
fails closed the other way: every resolvable cwd (including a real
basename you didn't expect) reads as home, so auto-store stays
log-only *everywhere* until you configure this — an unconfigured
install should never silently start writing memories. Check the real
semantics yourself rather than trusting this paragraph:

```bash
SILL_HOME_PROJECT=/tmp/demo python3 -c "
import importlib.util, pathlib
p = pathlib.Path('plugin/hooks/response-patterns.py')
s = importlib.util.spec_from_file_location('rp', p); m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
print(m.source_project('/tmp/demo', None))     # -> home  (auto-store suppressed here)
print(m.source_project('/tmp/other', None))    # -> other (eligible)
"
# -> home
#    other
```

**Deliberate-mint suppression.** If this turn — or, whole-session, any
earlier turn — already minted a memory via MCP `remember*` or the
CLI's `notice`/`decompose_event`, the insight detector is skipped
entirely. An auto-store on top of a deliberate mint would be an
unhedged echo of something already recorded, and could diverge from
its force/speaker tags.

Both checks read the session transcript, whose schema differs by
harness, so both go through `_harness.py`: `tool_kind` classifies
Claude's `Bash` and Codex's `exec`/`exec_command`/`shell`/`shell_command`
alike as shell calls,
and the whole-session check walks either schema via
`iter_transcript_tool_uses`. Until they did, they matched only Claude's
`assistant`/`tool_use` shape and the literal tool name `Bash` — so on
Codex both answered "no mint" unconditionally and this suppression
never engaged, even though the hook is registered on `Stop` for both
harnesses. Pinned by
`backend/tests/test_response_patterns.py::test_deliberate_mint_is_seen_on_both_harnesses`.

**Env vars:**

- `SILL_PLUGIN_DIR` (default `parent of hooks dir`).
- `SILL_RESPONSE_PATTERNS_DIR` (default `<plugin>/response-patterns`).
- `SILL_LOG_DIR` (default `/tmp`).
- `SILL_STATE_DIR`, then `XDG_STATE_HOME` — where the identity card is
  looked for when a rule asks for a name (default
  `~/.local/state/sill/identity.json`), by the same rule as `sill
  identity`.
- `SILL_HOME_PROJECT` (default unset — see the gate above).
- `SILL_SPEAKER_SELF` (default `instance`) — the `--speaker` value an
  auto-store is tagged with; rename it when you christen the instance.
- `SILL_INSIGHT_DETECT` (default `0`, i.e. **off**) — set to `1` to
  turn on the local-model insight detector. Off by default: without a
  model reachable at `SILL_OLLAMA_URL`, turning it on just costs a
  timeout per Stop event for no benefit.
- `SILL_OLLAMA_URL` (default `http://localhost:11434/api/generate`),
  `SILL_OLLAMA_MODEL` (default `gemma3:12b`) — only consulted when
  `SILL_INSIGHT_DETECT` is on.
- `SILL_CLI` (default `sill`) — the command the auto-store path shells
  out to: `$SILL_CLI notice <content> --importance 0.6 --force
  assertive --speaker $SILL_SPEAKER_SELF --concepts ...`.

**How to disable:** either remove the `Stop` entry, or disable
individual rules by setting `enabled: false` in their frontmatter. You
can also point `SILL_RESPONSE_PATTERNS_DIR` at your own directory of
rule files — see `docs/extending.md`. To disable just the auto-store
side while keeping pattern detection, leave `SILL_INSIGHT_DETECT`
unset (its default).

**Canned test** (this is `verify.sh` check 4's own example, flagged
case):

```bash
canned='{"hook_event_name":"Stop","last_assistant_message":"I should store this insight but I will do it later."}'
printf '%s' "$canned" | SILL_INSIGHT_DETECT=0 python3 plugin/hooks/response-patterns.py
# -> {"systemMessage": "[sill] Said \"i should store\" but didn't actually store anything"}, exit 0.
```

---

## state-language-check

**What it does:** Catches borrowed embodied-state and time-of-day
language ("attention is fading", "I need a break", "took about 20
minutes", "tonight") in two contexts:

1. Memory storage (`mcp__sill__remember*` calls) — flags before
   they enter the corpus.
2. `Write` / `Edit` to files in scope — flags before they enter the
   source tree. By default, scope is files under `journals/` or
   `docs/`. If `SILL_BEAT_JOURNAL_DIRS` is set (non-empty), it
   **replaces** that default rather than adding to it — scope becomes
   exactly the colon-separated fragments in the variable, and
   `journals/`/`docs/` are no longer checked unless one of those
   fragments happens to name them. The beat worker sets this
   variable on every beat child (see `docs/beats.md`), derived from
   the running voice config — so a beat child writing under `docs/`
   or `journals/` directly is *not* state-language-checked once the
   beat worker is in use. An interactive session, or any install that
   never touches the beat worker, never sees the variable set and
   keeps the plain `journals/`+`docs/` default.

These phrases tend to be exit-scripts without referents in an LLM. The
hook is non-blocking; it just asks "do you have the state you're
describing, or are you matching human convention?"

**When it fires:** `PreToolUse` matching
`mcp__sill__(remember|remember_batch|remember_batch_raw)|Bash|exec|exec_command|shell|shell_command|apply_patch|Edit|Write`
(`exec`/`exec_command`/`shell`/`shell_command`/`apply_patch` are Codex's
shell/write tool names; see `_harness.py` for the full
harness-normalization mapping).

**Env vars:** `SILL_PROJECT_ROOT` (default `cwd`), `SILL_LOG_DIR`
(default `/tmp`), `SILL_BEAT_JOURNAL_DIRS` (default unset — see scope
above; same opt-in variable `stored-slot-guard` and
`tool-type-witness` read, but here it replaces rather than adds to
the fallback default).

**How to disable:** remove the matching `PreToolUse` entry.

**Canned test:**

```bash
printf '%s' '{"tool_name": "mcp__sill__remember", "tool_input": {"content": "My attention is fading after this long session, so I need a break before continuing the review."}}' \
  | python3 plugin/hooks/state-language-check.py
# -> {"systemMessage": "[state-language-check] 2 match(es)", ...}, exit 0.
```

---

## shell-idiom-guard

**What it does:** Blocks a specific zsh footgun — an unquoted word
starting with `=` right after `echo` (e.g. `echo === && ls`) either
substitutes a path in place of the word or silently swallows the rest
of a compound command, corrupting it without an error the operator is
likely to notice. This is one of the three hooks in the suite that
**block** rather than advise — it returns
`permissionDecision: "deny"` on a match, instead of `systemMessage`
or `additionalContext`. (The other two, `stored-slot-guard` and
`tool-type-witness` below, guard mint receipts instead of shell
commands.)

**When it fires:** `PreToolUse` matching
`Bash|exec|exec_command|shell|shell_command` (Claude's `Bash` plus
Codex's four shell tool names). Timeout: 10s. This
matcher is independent of `attribution-check`'s and
`state-language-check`'s own `Bash`-inclusive matchers — all three
fire on the same shell call. That's expected: see `docs/extending.md`'s
"Avoiding matcher conflicts".

**Env vars:** none.

**How to disable:** remove the `PreToolUse` entry (matcher
`Bash|exec|exec_command|shell|shell_command`) whose command is
`shell-idiom-guard.py`.

**Canned test:**

```bash
printf '%s' '{"tool_name": "Bash", "tool_input": {"command": "echo === && ls"}}' \
  | python3 plugin/hooks/shell-idiom-guard.py
# -> {"hookSpecificOutput": {"hookEventName": "PreToolUse",
#      "permissionDecision": "deny", "permissionDecisionReason": "zsh =word trap: ..."}}, exit 0.

printf '%s' '{"tool_name": "Bash", "tool_input": {"command": "echo \"===\""}}' \
  | python3 plugin/hooks/shell-idiom-guard.py
# -> no output, exit 0 — quoted separators are safe.
```

---

## stored-slot-guard

**What it does:** Checks any `Stored:` receipt line in a `Write`/`Edit`
against the memory store before the tool call is allowed through — a
receipt naming an id that was never actually minted is a fabrication,
and it becomes permanent the moment the write lands. The canonical
pre-mint form is the literal placeholder line `sill.py` exports as
`RECEIPT_PLACEHOLDER` (resolved at runtime, never hand-typed into the
hook), so placeholder lines pass by construction; a backticked or
blockquoted mention of a fake id is treated as specimen material, not
a claim, and also passes — only a bare, unquoted receipt line naming
an id absent from the store is denied.

**When it fires:** `PreToolUse` matching `Write|Edit|apply_patch`
(`apply_patch` is Codex's write/edit tool — see `_harness.py`). Timeout: 10s.

**Env vars:**

- `SILL_BEAT_JOURNAL_DIRS` (default unset) — opt-in scope, a
  colon-separated list of path fragments. Unset or empty means no
  scope at all, so an install that never turned on the beat worker
  pays nothing for this check. **You don't set this by hand**: from
  the 2026-08-04 wiring, `beat_worker.spawn_beat()` derives it fresh
  on every spawn from your loaded `beats.json` — every voice's
  `output_glob` directory plus its `transcripts` dir, colon-joined —
  and exports it to the beat child automatically. The worker's
  startup log prints the derived value (`Guard scope
  (SILL_BEAT_JOURNAL_DIRS for each child): ...`) so you can see
  exactly what it resolved to; see `docs/beats.md`.
- `SILL_DB_CONTAINER` (default `sill_db`), `SILL_DB_USER` (default
  `sill`), `SILL_DB_NAME` (default `sill`) — same shipped defaults as
  every other DB-touching hook.

**Known limits:** fails OPEN when the store is unreachable — a down
store must never block a journal write, so each id is checked
independently and one unreachable lookup skips only that id. A
forgery wearing full quote typography around the *whole* receipt line
also passes this specific guard; `tool-type-witness` below and any
downstream record checks cover that side.

**How to disable:** remove the `PreToolUse` entry (matcher
`Write|Edit|apply_patch`) whose command is `stored-slot-guard.py`.

**Canned test** (a receipt-shaped id the store has never seen; a fake
`docker` on `PATH` makes every lookup deterministically report "no
matching row" so this runs with no live database):

```bash
mkdir -p /tmp/sill-fakebin && cat > /tmp/sill-fakebin/docker <<'EOF'
#!/bin/sh
echo 0
EOF
chmod +x /tmp/sill-fakebin/docker

printf '%s' '{"tool_name": "Write", "tool_input": {"file_path": "journal/r-001.md", "content": "Stored: deadbeef-1111-2222-3333-444455556666\n"}}' \
  | PATH="/tmp/sill-fakebin:$PATH" SILL_BEAT_JOURNAL_DIRS="journal/" \
    python3 plugin/hooks/stored-slot-guard.py
# -> {"hookSpecificOutput": {"hookEventName": "PreToolUse",
#      "permissionDecision": "deny", "permissionDecisionReason": "stored-slot-guard: ..."}}, exit 0.
```

---

## tool-type-witness

**What it does:** Denies a `Write` whose content makes an unquoted
claim about its own carrying-act history — phrases like "arrived by
Edit", "held the literal placeholder", "initial Write ended at" —
because the claim is a performative contradiction: it is falsified by
the fact that the `Write` tool, not an `Edit`, is what's carrying the
text right now. Quoted, backticked, or blockquoted occurrences of the
same phrases pass through untouched, since those are citations of the
pattern, not instances of it; an honest report of that history can
only be written from inside an `Edit`, which this hook doesn't match.

**When it fires:** `PreToolUse` matching `Write|apply_patch` — Claude's
`Write` and Codex's `apply_patch` (both normalize to "write" kind via
`_harness.py`; `apply_patch` is always "write", never "edit", even for a
`*** Update File:` body). Timeout: 10s. Registered on write-kind calls
only by design — an `Edit`-delivered version of this same text is not a
contradiction, so checking `Edit` would only cost a wasted interpreter
start on every edit.

**Env vars:**

- `SILL_BEAT_JOURNAL_DIRS` — same opt-in scope, same automatic
  derivation by the beat worker, as `stored-slot-guard` above. Fails
  open on any parse error.

**How to disable:** remove the `PreToolUse` entry (matcher
`Write|apply_patch`) whose command is `tool-type-witness.py`.

**Canned test:**

```bash
printf '%s' '{"tool_name": "Write", "tool_input": {"file_path": "journal/r-001.md", "content": "The receipt arrived by Edit after the mint.\n"}}' \
  | SILL_BEAT_JOURNAL_DIRS="journal/" python3 plugin/hooks/tool-type-witness.py
# -> {"hookSpecificOutput": {"hookEventName": "PreToolUse",
#      "permissionDecision": "deny", "permissionDecisionReason": "tool-type-witness: ..."}}, exit 0.
```

---

## precompact-snapshot

**What it does:** Before context compaction, the hook writes the
current focus, active goal descriptions, recent strategic decisions
and recent high-importance memories to
`<project>/.claude/rules/sill-orientation.generated.md`. It can also
include progress from a local research manifest. You can `@`-import
the file from a project `CLAUDE.md`.

Focus comes from the `curiosity` drive on installations with a
`drives.current_focus` column. Blank goal descriptions are skipped.
The former Open Tensions section never showed anything because its
query named a table Sill never created. That section has been removed.

If a query fails, the hook stops at that query and reports `skipped`
with one warning. It leaves an existing file unchanged and writes no
first file. If every query answers but the store has nothing for any
section, the hook also keeps an existing file, even when a research
manifest is available. On a first run, research progress alone is
enough to write the file. With nothing to write on a first run, the
hook reports `skipped` with the reason `no content`. If the file already
exists, the reason is `The store returned no orientation data`.

**When it fires:** `PreCompact`, if you wire it — **not in the
default template.**

**Env vars:**

- `SILL_PROJECT_ROOT` (default `cwd`).
- `SILL_RULES_DIR` (default `<root>/.claude/rules`).
- `SILL_ORIENTATION_OUTPUT` (default
  `<rules>/sill-orientation.generated.md`).
- `SILL_ORIENTATION_TITLE` (default `Sill Orientation`).
- `SILL_DB_CONTAINER` (default `sill_db`), `SILL_DB_USER` (default
  `sill`), `SILL_DB_NAME` (default `sill`).
- `SILL_RESEARCH_MANIFEST` (default
  `<root>/docs/research-manifest.json`) — optional, for the
  "research progress" section.

**How to disable:** don't wire it. If wired and unwanted, remove the
`PreCompact` entry.

**Canned test** (writes nothing when the DB is unreachable — no
crash, no partial file):

```bash
SILL_DB_CONTAINER=sill_nonexistent python3 plugin/hooks/precompact-snapshot.py
# Expect a warning and a JSON result with "status": "skipped".
```

---

## goodnight-checkpoint

**What it does:** On user prompts matching configured trigger phrases
(`goodnight`, `signing off`, `see you tomorrow`, …), writes a daily
markdown checkpoint at
`<project>/logs/daily-checkpoints/YYYY-MM-DD.md` summarizing today's
memory activity. Optionally updates a `drives` row's `current_focus`
field with a one-line summary. Matching is case-insensitive and
requires word boundaries on both sides of the phrase. A phrase in
quotes, backticks or a file path can trigger the hook.

If either read fails, the hook reports `not done` and leaves the day's
log and focus alone. After writing the log, it reports `incomplete`
if it cannot confirm that a requested focus update changed exactly
one row. Otherwise it reports `complete`. This hook does not run the
orientation snapshot.

**When it fires:** `UserPromptSubmit`, if you wire it — **not in the
default template.**

**Env vars:**

- `SILL_DB_CONTAINER` (default `sill_db`), `SILL_DB_USER` (default
  `sill`), `SILL_DB_NAME` (default `sill`).
- `SILL_PROJECT_ROOT` (default `cwd`).
- `SILL_PLUGIN_DIR` (default `parent of hooks dir`).
- `SILL_GOODNIGHT_FOCUS_DRIVE` — name of a `drives` row to update.
  Leave this unset on a stock installation. The optional update requires
  `current_focus` and `focus_updated_at` columns on `drives`.

**Config files:**

- `plugin/config/goodnight-triggers.txt` — one phrase per line,
  `#` for comments. Substring match, case-insensitive,
  word-bounded.

**How to disable:** don't wire it. If wired, remove the
`UserPromptSubmit` entry.

**Canned test** (with the database unreachable):

```bash
printf '%s' '{"prompt": "Alright, goodnight!"}' \
  | SILL_DB_CONTAINER=sill_nonexistent SILL_PROJECT_ROOT=/tmp/sill-doctest \
    python3 plugin/hooks/goodnight-checkpoint.py
# Expect "Goodnight checkpoint not done" and no new daily log.
```

---

## clear-handoff

**What it does:** `/clear` keeps the same Claude Code process but
mints a new session id, discarding the old transcript from context.
This hook records `{claude-pid -> session}` on every `SessionStart`,
and on `source == "clear"` looks up the stale mapping for this exact
pid to find the session the window just left, then re-injects that
session's final assistant message as background context — a natural
handoff summary instead of a cold start. Falls back to the newest
interactive transcript in the project directory (flagged as a
heuristic pick, since it can't be certain no other window wrote that
transcript dir too) when no exact mapping exists.

**When it fires:** `SessionStart`. Timeout: 10s. Only acts on
`source == "clear"`; every other source (`startup`, `resume`,
`compact`) just updates the pid mapping, silently.

Parses Claude Code transcript shapes only (JSONL turns keyed by
type/message/isSidechain). A Codex `SessionStart` event carries a
different shape and won't match anything here — it exits silently,
which is the intended degrade.

**Env vars:** `SILL_LOG_DIR` (default `/tmp`) — the pid-to-session
mapping lives at `{SILL_LOG_DIR}/cc-session-by-pid/`.

**How to disable:** remove the `SessionStart` entry whose command is
`clear-handoff.py`.

**Canned test** (a non-`clear` source is a silent no-op):

```bash
printf '%s' '{"source": "startup", "session_id": "s1"}' \
  | python3 plugin/hooks/clear-handoff.py
# -> no output, exit 0.
```

---

## Rule files (response-patterns)

The `plugin/response-patterns/` directory holds eight generic rule
files that ship by default. Each file is a self-contained unit:

```yaml
---
name: my-rule
enabled: true
patterns:
  - "regex one"
  - "regex two"
---

Warning message body. Can reference {matched}.

**Corrective action:** what the agent should do next.
```

Comment lines (starting with `#`, common inside a `patterns:` block to
annotate a regex) are skipped before frontmatter parsing looks for
`key: value` or list-item lines, so a comment containing a colon no
longer resets an in-progress pattern list.

A pattern can ask for one of the two names on the
[identity card](identity.md) without naming anyone:

| Placeholder | Filled in with |
|---|---|
| `{instance}` | the name the instance was given (the card's `name`) |
| `{person}` | what its person is called (the card's `person`) |

```yaml
patterns:
  - "(?<!\w){person}\s+(wrote|said)\b"
  - "\bquoted\s+{person}(?!\w)"
```

The hook fills each in when it loads the rules, as literal text: `A.I.`
matches `A.I.` and not `AxIy`, and a name of several words matches
across any white space between them. The reply is searched in lower
case, and so is the name. Write the word boundaries yourself, as
above: `\b` does not work beside a name that begins or ends with
punctuation. A pattern that asks for a name the card does not have is
left out, and a rule left with no pattern is not loaded. So with no
card, or a card that cannot be read, a rule's other patterns still run
and nothing fails. A rule left out this way is left out alone: every
other rule runs, and so do the hook's own two checks. When the match of
one name pattern lies inside another's, as "lee said" does inside "jane
lee said" for an instance called Lee that works with Jane Lee, the
longer match is the one reported. `{matched}` belongs to the message
body, not to a pattern.

To add your own: drop a new `<name>.md` into the directory, or point
`SILL_RESPONSE_PATTERNS_DIR` at your own directory and copy the
shipped rules over selectively. See `docs/extending.md` for the
full pattern.

---

## Adding hooks to a project

When you ran `./install.sh --scope project --hooks-for /path/to/project`
(`--scope project` is the default), the installer wrote one file for each
client it was run for:

- `/path/to/project/.codex/hooks.json` — full Codex hook config,
  rendered from `plugin/codex.hooks.json.template`. If the file already
  exists and holds none of Sill's hooks, install.sh adds them and keeps
  everything else in it as it is. If it holds Sill hooks from an earlier
  install that differ, install.sh leaves it untouched and says so, at
  the step and again in its closing lines: Codex asks for a changed
  hook to be trusted again, so `install.sh` deliberately only does
  first wiring. Use
  `./upgrade.sh --hooks-for /path/to/project --hooks-only` instead: it
  diffs the existing file against the current template and, if they
  differ, prints the diff and asks for `--force-hooks` before
  overwriting anything. See the Upgrading section in `README.md`.
  This file is not written when Codex's home file already holds all of
  Sill's hooks: with both, Codex lists every hook twice. It is never
  written through a link that leads out of the project.
- `/path/to/project/.claude/settings.local.json` — merged into any
  existing `hooks` block, idempotently: existing entries are
  preserved and Sill's own are deduplicated by comparing each entry's
  JSON. Unlike the Codex side, this one *does* pick up new hooks on a
  later `install.sh --hooks-for` re-run (and `upgrade.sh --hooks-for`
  does the same merge).

If a project's hook file and the client's home hook file lead to the
same file, Sill leaves it alone on a project install or upgrade. This can
happen even before the file exists, for example when the home file is a
link into the project or `CODEX_HOME` is the project's own `.codex`.
Changes there would reach every project. Give the two files separate
locations before wiring hooks just for this project.

`--scope home` (`./install.sh --scope home`) is the other option:
hooks go into `~/.claude/settings.json` and `~/.codex/hooks.json`
(`$CODEX_HOME/hooks.json` when `CODEX_HOME` is set, the directory Codex
reads) instead of a per-project file, plus an ambient instructions file at
`~/.claude/CLAUDE.md`, so every session in every directory carries the
Sill background instead of just wired projects. See `README.md`'s
"Hooks for Claude Code and Codex" section for the tradeoff. The two
options are not combined: `install.sh` stops when given both.

Either way the files are written only for the clients the install
selected (`--client claude-code`, `--client codex`, or the CLIs found on
`PATH`), and `./verify.sh` reads them back: which Sill hooks are
registered and under which event, whether each command's interpreter,
script and settings file exist, and how many Codex has no approval on
record for. It runs nothing that a hook file says. It starts each
registered hook script of this checkout itself, once, on a made-up event
and in an environment of its own, so that nothing a hook writes reaches
your log folder or the store; that shows the script ends cleanly, and
not that a client runs the hook. It always reads the home files. It reads
a project's files only when the project is named:
`./verify.sh --hooks-for <project>`. For each project you name it checks
conversation search there too and reports a project switch that turns off
the home hooks. Only entries of type `command` count as Sill hooks.

Some hooks (`track-verification`, `check-agreement`,
`check-corrections`, `precompact-snapshot`, `goodnight-checkpoint`)
are **not** in the default template. To wire them, copy the relevant
block out of `plugin/codex.hooks.json.template` and edit by hand.
Examples in the comments at the top of each hook file.
