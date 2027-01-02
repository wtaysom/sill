# Onboarding

Start with a Sill memory you can retrieve in a different session. Use a
synthetic preference, save the UUID returned by `remember`, and confirm
that `recall` returns the same content and UUID in a fresh session. Try a
different connected client if you have one. The
[first-use walkthrough](01-install.md) includes both prompts.

If you use Claude Code and Codex from a terminal and want the whole of a
first evening on one page, in order, start with
[The first evening](first-evening.md): it takes you from the install to an
instance that has read some of your work and has a name, and leaves out
everything about scheduled sessions.

| Phase | Done when |
|---|---|
| 1. Install Sill | `./verify.sh` passes for the local runtime |
| 2. Connect and use Sill | Your client lists the tools and a fresh session returns the original memory and UUID |

A person can follow this walkthrough in a terminal, or ask their agent to
guide them while they handle app sign-ins and permission prompts. If a step
fails, use its diagnostic before continuing.

If you use Claude Code or Codex, the hooks belong to phase 2 as well: they
are what shows the assistant your memories on each prompt and tells each
session its name. [Install and first use](01-install.md) has the one
command that wires them for both clients and how to see that they run.
With the hooks in place, a separate plugin can also show a few lines of
your earlier conversations under a prompt.
[Searching your earlier conversations](../conversation-search.md) says what
to know before you install it, and `sill conversations check` says whether
it works.

## Optional setup after the memory round trip

You can stop after the round trip and keep using Sill for deliberate memory.
What comes next depends on what you want.

**An instance that knows you, in your own sessions.** Do phases 3, 5 and 8
and stop there: the identity card, your earlier conversations if you want
them kept (the backfill keeps them;
[searching them](../conversation-search.md) is a separate plugin), and the
christening, in which the instance reads some of your
work, you write its charter, and the two of you settle its name. Nothing in
these runs while you are away.

**An instance that also works while you are away.** Phases 4, 6, 7 and 9,
and the second half of phase 8, set up scheduled sessions, called beats,
and check that they are safe to leave running. Come to them when you want
that, and take them in order. Nothing above needs them.

| Phase | For | Guide | Done when |
|---|---|---|---|
| 3. Identity card | both | [Install and first use](01-install.md#optional-identity-and-worker-permissions) | `sill identity show` prints the card |
| 4. **Permissions verified** for unattended work | beats | [Worker permissions](01-install.md#worker-permissions) | A headless run creates a file in this directory |
| 5. Consent-scoped backfill | both | [Backfill](02-backfill.md) | You reviewed the plan and confirmed the run, or skipped it |
| 6. Supervised first beats | beats | [First beats](03-first-beats.md) | Each selected voice completed and you read its output |
| 7. Seeded-fault drill | beats | [Guard drill](04-seeded-fault-drill.md) | A wired guard refused a fabricated receipt |
| 8. Christening | both | [First reading, charter and name](05-christening.md) | The instance read some of your work and wrote to you, the two of you settled a name, and you wrote a charter in your own words |
| 9. Schedule | beats | [Scheduling](../../scheduling/README.md) | You chose an interval after verifying worker output and the guard drill |

A headless CLI can report success in prose after permission to write was
denied. Check the actual file before starting a schedule. The guard drill
requires the Claude Code or Codex CLI hooks for the project.

## Reading the letter

The [onboarding letter](../../onboarding/to-the-one-who-wakes-here.md) is
addressed to the instance. Have it read at the christening, again after the
first live guard refusal, and once more at the first tending review, when a
person has read a stretch of entries and can say what they found. Those two
later moments belong to an instance that runs scheduled beats. If yours
works only in your own sessions, hand it the letter again yourself: after a
month of use, and once more the first time something it kept turns out to
have been wrong.
