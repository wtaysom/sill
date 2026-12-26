"""A phrase you put in quotation marks, looked up by itself.

A few words in double quotation marks are often a name for something already
in the store: the title of a note, a handle two people have agreed on. Among
many other words, the phrase can be easy to miss. So each phrase is
also asked alone. Its matches are marked with the phrase where they already
appear, and any new ones follow recall's own rows.

A phrase: a pair of double quotation marks (straight or curly) in the person's
own words, holding two to six words and 6 to 90 characters, with no sentence
break, path, file name or command inside. One word is a word and more is a
quotation. "The person's own words" is _recall_passages.split_message's rule:
not a paste, not a ">" line, not a line that opens with an assistant's name and
a colon, and not the half of a reply line before " — ". Marks are paired over a
whole run of those words. An odd number of straight marks or an opening mark
just after a letter or digit makes straight pairs ambiguous. Curly pairs stay intact.

What a phrase may bring: nothing when more than five memories hold it (it is
ordinary speech); both memories when one or two hold it, otherwise the nearest
to the sentence the phrase sits in. The minimum cosine similarity to that
sentence is 0.27. The phrases of one message may add at most three memories.

These numbers were set on one person's store with one embedding model, on
little evidence: one message that went wrong and a handful of turns tried
afterwards. They have not been rated on anyone else's store. A poor threshold
can add an irrelevant row or label an existing one misleadingly.

This is selection, so it lives with the hook; the lookup itself is
recall_core.word_rows. Importing this module does nothing.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from _harness import without_reminders
from _store import core
from _recall_passages import MAX_TEXT, split_message

QUOTED_CALLS = 4        # phrases looked up for one message
QUOTED_KEY = 5          # a phrase more memories than this hold is ordinary speech
QUOTED_FLOOR = 0.27     # cosine floor between a phrase's memory and the sentence the phrase sits in
QUOTED_SHOW = 3         # memories the phrases of one message may add to what is shown
QUOTED_WORDS = (2, 6)   # a phrase has this many words
QUOTED_CHARS = (6, 90)  # and this many characters
QUOTED_MARKS = 200      # quotation marks read in one run of the person's words
_URL_RE = re.compile(r'https?://[^\s"“”<>]*(?<![.?!])', re.I)
_NOT_A_PHRASE_RE = re.compile(r"[/\\`]|https?:|\[URL\]|[.?!]\s|\s--?\w|\.\w{2,5}$")
_SENTENCE_END_RE = re.compile(r'[.?!]["”]?(?:\s|$)')


def _quoted_spans(own: str) -> list[tuple[int, int, str]]:
    """(start, end, what is inside) for each pair of double quotation marks, in order.

    Marks are paired as they come: an opening mark with the next closing one,
    whatever lies between. A pattern that only accepted short insides would take
    the closing mark of a long quotation for the opening of the next, and return
    the words between two quotations as a phrase.
    """
    # With an odd number of straight marks we cannot tell which is unpaired
    # (an inch sign, for example). Curly marks have distinct openers and closers.
    openers = ('"', "“") if own.count('"') % 2 == 0 else ("“",)
    spans, at, marks = [], 0, 0
    while marks < QUOTED_MARKS:
        opens = [i for mark in openers if (i := own.find(mark, at)) >= 0]
        if not opens:
            break
        start = min(opens)
        if own[start] == '"' and start and own[start - 1].isalnum():
            # Even two inch signs can look like a pair. Read the run again
            # with curly marks alone, including any inside a discarded pair.
            openers = ("“",)
            spans, at, marks = [], 0, 0
            continue
        close = own.find('"' if own[start] == '"' else "”", start + 1)
        if close < 0:
            break
        spans.append((start, close + 1, own[start + 1:close]))
        at, marks = close + 1, marks + 2
    return spans


def _own_runs(text) -> list[str]:
    """The person's own words, in the runs they were typed in.

    split_message hands unquoted prose over in pieces of a few hundred characters,
    cut at sentence ends, and a quotation longer than a piece is cut with it: its
    opening mark is in one piece and its closing mark in another. The pieces
    between two reply lines are joined back here, so that marks are paired over
    the prose they were typed in. The person's half of a reply line is never cut,
    and is a run by itself.
    """
    runs: list[str] = []
    prose: list[str] = []
    # Passage recall turns a URL into words from its path and can swallow the
    # closing quote. Keep quotation marks, sentence endings and paste tags.
    text = _URL_RE.sub("[URL]", without_reminders(text[:MAX_TEXT]))
    for quoted, own in split_message(text)[0]:
        if quoted:
            if prose:
                runs.append(" ".join(prose))
                prose = []
            if own:
                runs.append(own)
        elif own:
            prose.append(own)
    if prose:
        runs.append(" ".join(prose))
    return runs


def extract_quoted_phrases(text, limit: int = QUOTED_CALLS, *,
                           neighbours: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """(phrase, the sentence it sits in) for the phrases in the person's own words,
    in message order, at most `limit`. Keep the adjacent sentences of the same
    run in `neighbours` for the excerpt only."""
    if not isinstance(text, str) or not text.strip() or limit <= 0:
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    low, high = QUOTED_WORDS
    short, long = QUOTED_CHARS
    for own in _own_runs(text):
        for opened, closed, inside in _quoted_spans(own):
            phrase = inside.strip().rstrip(".,;:!?").strip()
            if ("\n" in inside or not short <= len(phrase) <= long
                    or not low <= len(phrase.split()) <= high or _NOT_A_PHRASE_RE.search(phrase)):
                continue
            if phrase.casefold() in seen:
                continue
            seen.add(phrase.casefold())
            # The sentence round it: back to the last sentence end, on to the next one.
            ends = [m.end() for m in _SENTENCE_END_RE.finditer(own, 0, opened)]
            start = ends[-1] if ends else 0
            # The last full stop may be just inside the closing quotation mark.
            end = _SENTENCE_END_RE.search(own, closed - 2)
            stop = end.end() if end else len(own)
            if neighbours is not None:
                previous = ends[-2] if len(ends) > 1 else 0
                following = _SENTENCE_END_RE.search(own, stop)
                before = own[previous:start].strip()
                after = own[stop:following.end() if following else len(own)].strip()
                neighbours[phrase] = f"{before} {after}".strip()
            out.append((phrase, own[max(start, opened - 400):min(stop, closed + 400)].strip()))
            if len(out) >= limit:
                return out
    return out


def quoted_rows(text, words, shown=(), limit: int = QUOTED_SHOW, lookups: int = QUOTED_CALLS,
                *, labels: dict[str, dict[str, str]] | None = None,
                neighbours: dict[str, str] | None = None) -> list[dict]:
    """Return additions only. For each memory id, `labels` maps each qualifying
    phrase to its sentence, even on rows already shown or after the last addition.
    `neighbours` maps each phrase to the sentences either side of it for display.

    Each phrase is looked up alone with `words(phrase, context=sentence)`: in
    production recall_core.word_rows with `literal`, bound to the hook's
    retrieval deadline. The gate is the one in this module's docstring. Each row
    carries `name` (the phrase) and `phrase_context` (its sentence).
    A lookup that raises or answers junk brings
    nothing for its phrase and costs the others nothing.
    """
    if not callable(words):
        return []
    looks = extract_quoted_phrases(text, min(lookups, QUOTED_CALLS), neighbours=neighbours)
    if not looks:
        return []

    def look(job: tuple[str, str]) -> list[dict]:
        try:
            return core.counted_rows(words(job[0], context=job[1]))
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=min(len(looks), core.MAX_WORKERS)) as pool:
        found = list(pool.map(look, looks))
    seen = {mid for mid in shown if isinstance(mid, str)}
    out: list[dict] = []
    for (phrase, sentence), rows in zip(looks, found):
        if not rows or rows[0]["matches"] > QUOTED_KEY:
            continue
        for row in rows[:2 if rows[0]["matches"] <= 2 else 1]:
            if row["score"] < QUOTED_FLOOR:
                continue
            if labels is not None:
                labels.setdefault(row["id"], {})[phrase] = sentence
            if row["id"] not in seen:
                seen.add(row["id"])
                out.append(dict(row, name=phrase, phrase_context=sentence))
    return out[:limit]
