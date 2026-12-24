"""A phrase you put in quotation marks, looked up by itself.

A few words in double quotation marks are often a name for something already
in the store: the title of a note, a handle two people have agreed on. Recall
asks with the whole message, where such a phrase is a few words among many, and
can come back without the one or two memories that hold it. So each phrase is
also asked alone, and what it finds is shown after recall's own rows, marked
with the phrase. Nothing recall chose is moved or dropped for it.

A phrase: a pair of double quotation marks (straight or curly) in the person's
own words, holding two to six words and 6 to 90 characters, with no sentence
break, path, file name or command inside. One word is a word and more is a
quotation. "The person's own words" is _recall_passages.split_message's rule:
not a paste, not a ">" line, not a line that opens with an assistant's name and
a colon, and not the half of a reply line before " — ".

What a phrase may bring: nothing when more than five memories hold it (it is
ordinary speech); both memories when one or two hold it, otherwise the nearest
to the sentence the phrase sits in; nothing further than cosine 0.27 from that
sentence, and nothing already shown. Three memories at most for one message.

These numbers were set on one person's store with one embedding model, on
little evidence: one message that went wrong and a handful of turns tried
afterwards. They have not been rated on anyone else's store. The lookup only
adds rows, so what a wrong number costs is noise.

This is selection, so it lives with the hook; the lookup itself is
recall_core.word_rows. Importing this module does nothing.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from _store import core
from _recall_passages import split_message

QUOTED_CALLS = 4        # phrases looked up for one message
QUOTED_KEY = 5          # a phrase more memories than this hold is ordinary speech
QUOTED_FLOOR = 0.27     # cosine floor between a phrase's memory and the sentence the phrase sits in
QUOTED_SHOW = 3         # memories the phrases of one message may add to what is shown
QUOTED_WORDS = (2, 6)   # a phrase has this many words
QUOTED_CHARS = (6, 90)  # and this many characters
QUOTED_MARKS = 200      # quotation marks read in one remark
_NOT_A_PHRASE_RE = re.compile(r"[/\\`]|https?:|[.?!]\s|\s--?\w|\.\w{2,5}$")
_SENTENCE_END_RE = re.compile(r"[.?!](?:\s|$)")


def _quoted_spans(own: str) -> list[tuple[int, int, str]]:
    """(start, end, what is inside) for each pair of double quotation marks, in order.

    Marks are paired as they come: an opening mark with the next closing one,
    whatever lies between. A pattern that only accepted short insides would take
    the closing mark of a long quotation for the opening of the next, and return
    the words between two quotations as a phrase.
    """
    spans, at, marks = [], 0, 0
    while marks < QUOTED_MARKS:
        opens = [i for i in (own.find('"', at), own.find("“", at)) if i >= 0]
        if not opens:
            break
        start = min(opens)
        close = own.find('"' if own[start] == '"' else "”", start + 1)
        if close < 0:
            break
        spans.append((start, close + 1, own[start + 1:close]))
        at, marks = close + 1, marks + 2
    return spans


def extract_quoted_phrases(text, limit: int = QUOTED_CALLS) -> list[tuple[str, str]]:
    """(phrase, the sentence it sits in) for the phrases in the person's own words,
    in message order, at most `limit`."""
    if not isinstance(text, str) or not text.strip() or limit <= 0:
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    low, high = QUOTED_WORDS
    short, long = QUOTED_CHARS
    for own in (own for _, own in split_message(text)[0] if own):
        if own.count('"') % 2:
            # split_message hands a long message over in pieces cut at sentence ends. A
            # quoted sentence that straddles a cut leaves this piece one unpaired mark,
            # and pairing it with the next would read the words between two quotations
            # as a phrase. Such a piece is passed over.
            continue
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
            after = _SENTENCE_END_RE.search(own, closed)
            stop = after.end() if after else len(own)
            out.append((phrase, own[max(start, opened - 400):min(stop, closed + 400)].strip()))
            if len(out) >= limit:
                return out
    return out


def quoted_rows(text, words, shown=(), limit: int = QUOTED_SHOW, lookups: int = QUOTED_CALLS) -> list[dict]:
    """The memories the quoted phrases of a message point to, for showing after recall's own.

    Each phrase is looked up alone with `words(phrase, context=sentence)`: in
    production recall_core.word_rows with `literal`, bound to the hook's
    retrieval deadline. The gate is the one in this module's docstring. Each row
    carries `name`: the phrase. A lookup that raises or answers junk brings
    nothing for its phrase and costs the others nothing.
    """
    if not callable(words):
        return []
    looks = extract_quoted_phrases(text, min(lookups, QUOTED_CALLS))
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
    for (phrase, _), rows in zip(looks, found):
        if not rows or rows[0]["matches"] > QUOTED_KEY:
            continue
        for row in rows[:2 if rows[0]["matches"] <= 2 else 1]:
            if row["score"] >= QUOTED_FLOOR and row["id"] not in seen:
                seen.add(row["id"])
                out.append(dict(row, name=phrase))
    return out[:limit]
