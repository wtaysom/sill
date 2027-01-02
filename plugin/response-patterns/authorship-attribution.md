---
name: authorship-attribution
enabled: true
# Ported from agi-memory .claude/response-patterns/authorship-attribution.md (2026-08-04).
#
# This file names nobody. Two placeholders stand for the two names on the
# identity card (`sill identity show`):
#
#   {instance}   the name this instance was given    (the card's `name`)
#   {person}     what its person is called           (the card's `person`)
#
# The hook fills each in when it loads this file, as literal text, so a name
# with a dot or a bracket in it means only itself. A pattern whose placeholder
# has no name to take is left out. Before the christening that is the
# {instance} pattern. With no card, or with a card that cannot be read, it is
# all three, and the five patterns that name nobody are the ones that run.
patterns:
  - "(?<!\w){instance}\s+(wrote|said|claimed|concluded|authored|stated|observed)\b"
  - "(?<!\w){person}\s+(wrote|said|claimed|concluded|authored|stated|mentioned|noted|asked)\b"
  - "\byou wrote\b"
  - "\byou said\b"
  - "\byour (quote|essay|story|book|draft|piece)\b"
  - "\bi concluded\b"
  - "\bi wrote\b"
  - "\bquoted\s+{person}(?!\w)"
---

Authorship/attribution claim in outgoing prose: "{matched}"

Claims of authorship or quotation are checkable against the store and the
filesystem — verify before asserting who wrote what. This mirrors a
PreToolUse attribution check (an F2-style pattern set), but at Stop time on
the response text itself: plain prose makes no memory-write tool call, so a
misattribution that only ever appears in prose has no other hook surface to
catch it on.

Logging-only and high-recall by design: conversational "you said" / "so-and-
so said" are usually legitimate and will fire too. The diagnostic core is
the authorship verbs (wrote / authored / stated) and possessive-on-artifact
("your essay/story/quote"); the wrote/said ratio in the logs is itself the
signal worth watching.

**Corrective action:** If the prose pins an artifact or a quote to the wrong
author, correct it this turn — check the store or the filesystem before
letting the claim stand.
