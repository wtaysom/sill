"""A phrase you put in quotation marks is looked up by itself.

A few words in quotation marks are often a name for something already in the
store: the title of a note, a handle two people agreed on. Ordinary recall
can miss the one or two memories that hold it. plugin/hooks/_recall_phrases.py
picks such phrases out of what the person typed, looks each up alone
(recall_core.word_rows with `literal`), and the prompt hook labels matches in
place and appends new ones after recall's own rows.

The gate was set on one person's store with one embedding model. Invented text
here. No database and no subprocess: see the prompt_hook fixture in conftest.py.
"""
import json
from pathlib import Path
import sys
import time
import types

import pytest

import _recall_phrases as phrases
from scripts import recall_core as core


def _row(mid: str, matches: int, score: float, **extra) -> dict:
    return {"id": mid, "type": "episodic", "importance": 0.8, "content": f"Memory body for {mid}",
            "matches": matches, "score": score, **extra}


SENTENCE = 'The clerk called his tally of the fields "hedgerow arithmetic" in the parish ledger.'
MESSAGE = f'Did the vestry agree to sell the pattern books?  {SENTENCE}  The miller disputed the figures.'


# --- picking the phrases out -------------------------------------------------------------

def test_a_quoted_phrase_is_found_with_the_sentence_it_sits_in():
    assert phrases.extract_quoted_phrases(MESSAGE) == [("hedgerow arithmetic", SENTENCE)]


def test_curly_marks_trailing_punctuation_and_a_repeat():
    message = 'She called it “The mill and the meadow.”  Later: "The Mill and the Meadow", again.'
    assert [p for p, _ in phrases.extract_quoted_phrases(message)] == ["The mill and the meadow"]


def test_two_quoted_urls_do_not_make_a_phrase():
    message = 'Can you compare "https://example.com/red-car" and "https://example.com/blue-car" today?'
    assert phrases.extract_quoted_phrases(message) == []


def test_a_url_among_other_words_rules_out_the_whole_phrase():
    message = 'He titled it "see https://example.com/red-car today" in the ledger.'
    assert phrases.extract_quoted_phrases(message) == []


def test_a_quoted_url_leaves_the_next_phrase_intact():
    message = 'Compare "https://example.com/red-car" with "hedgerow arithmetic" in the ledger.'
    assert [p for p, _ in phrases.extract_quoted_phrases(message)] == ["hedgerow arithmetic"]


@pytest.mark.parametrize("end", [".", "?", "!"])
def test_masking_a_url_keeps_the_sentence_boundary(end):
    request = 'Look up "upper pond" in the ledger.'
    message = f"See https://parish.test/records{end} {request}"
    assert phrases.extract_quoted_phrases(message) == [("upper pond", request)]


def test_an_inch_mark_does_not_hide_a_curly_quotation():
    message = 'The shelf is 9" deep and holds the “pattern books” from the vestry.'
    assert phrases.extract_quoted_phrases(message) == [("pattern books", message)]


@pytest.mark.parametrize("message", [
    'The board is 9" wide and 12" long, as the vestry asked.',
    'He is 5\'9" and she is 5\'4" tall; they wrote "hedgerow arithmetic" together.',
    'I wrote "hedgerow arithmetic" before the clerk typed a" stray pair" in the ledger.',
])
def test_a_straight_opener_after_a_letter_or_digit_rules_out_all_straight_pairs(message):
    assert phrases.extract_quoted_phrases(message) == []
    assert [p for p, _ in phrases.extract_quoted_phrases(message + ' See “pattern books”.')] == ["pattern books"]


@pytest.mark.parametrize("sentence", ['She called it “blue sky.”', 'She called it "blue sky."'])
def test_a_sentence_can_end_inside_the_closing_mark(sentence):
    next_sentence = 'The committee voted on "mill repairs".'
    assert phrases.extract_quoted_phrases(sentence + " " + next_sentence) == [
        ("blue sky", sentence), ("mill repairs", next_sentence)]


def test_only_the_persons_half_of_a_reply_line_and_nothing_quoted_or_pasted():
    message = ('You wrote "mill repairs" in the ledger — I meant "sluice gates" in particular.\n'
               '> a line pasted in with "pasted handle" in it\n'
               'Claude: I wrote "model words here" then.\n'
               '<pasted_content id="1">some "pasted phrase here" text</pasted_content>')
    assert [p for p, _ in phrases.extract_quoted_phrases(message)] == ["sluice gates"]


def test_what_is_not_a_phrase_is_left_out():
    message = ('One "word" alone, "a whole long sentence that she is quoting back from somewhere else entirely", '
               'a path "notes/parish/ledger.md", a file "mill sketch.webp", a command "git status --short", '
               'two sentences "It did. Then it stopped", and a question "Which ledgers? Whose hand".')
    assert phrases.extract_quoted_phrases(message) == []


def test_a_piece_of_a_long_message_that_begins_inside_a_quotation_gives_no_phrase():
    """A long message is read in pieces cut at sentence ends. A quoted sentence that
    straddles a cut leaves each piece with an unpaired mark, and pairing that mark with
    the next took the words between two quotations ("and then the minutes say") for a
    phrase."""
    import _recall_passages as passages

    filler = "The tide tables were kept by hand for thirty years and nobody thought to copy them out. " * 4
    message = (filler + 'She wrote "It did not stop there. The board met twice" and then '
               'the minutes say "nothing further was resolved at all that evening or after".')
    pieces = [own for _, own in passages.split_message(message)[0]]
    assert [piece.count('"') for piece in pieces] == [1, 3]         # the cut fell inside the first quotation
    assert pieces[1].split('"')[1] == " and then the minutes say "
    assert phrases.extract_quoted_phrases(message) == []
    # The same words in one piece: both quotations are read as what they are, and neither is a phrase.
    assert phrases.extract_quoted_phrases(message[len(filler):]) == []


def test_a_piece_that_ends_one_cut_quotation_and_begins_the_next_gives_no_phrase():
    """Two long quotations, each cut in two. The piece between the cuts holds the closing
    mark of the first and the opening mark of the second: two marks, an even number, so
    counting each piece's own marks let it through, and the words between the quotations
    came back as a phrase. Marks are paired over the run the pieces were cut from."""
    import _recall_passages as passages

    tide = "The tide tables were kept by hand for thirty years and nobody thought to copy them out. "
    board = "And the harbour board sat on it for another year without a word to anyone in the parish. " * 4
    message = (tide + 'She wrote "It did not stop there. ' + board
               + 'The board met twice" and then the minutes say "Nothing further was resolved. '
               + board + 'Nobody objected" at the end. ' + tide)
    pieces = [own for _, own in passages.split_message(message)[0]]
    assert [piece.count('"') for piece in pieces] == [1, 2, 1]      # both cuts fell inside a quotation
    assert pieces[1].split('"')[1] == " and then the minutes say "
    assert phrases.extract_quoted_phrases(message) == []
    # A phrase after them sits in the piece with the last closing mark, and is still found.
    asked = 'Is "hedgerow arithmetic" still the name for it?'
    assert phrases.extract_quoted_phrases(message + asked) == [("hedgerow arithmetic", asked)]


def test_a_reply_line_is_read_by_itself_and_not_with_the_prose_after_it():
    """Only unquoted prose is cut into pieces, so only that is joined. A stray mark in the
    person's half of a reply line (an inch sign) costs that line its phrases and no more."""
    message = ('You said the shelf was cut short — It is 9" deep, which is all the "pattern books" need.\n\n'
               'The clerk called his tally of the fields "hedgerow arithmetic".')
    assert [p for p, _ in phrases.extract_quoted_phrases(message)] == ["hedgerow arithmetic"]


def test_four_at_most_and_bounded_on_a_long_run_of_marks():
    message = " ".join(f'"phrase number {i} here"' for i in range(30))
    assert len(phrases.extract_quoted_phrases(message)) == phrases.QUOTED_CALLS == 4
    assert len(phrases.extract_quoted_phrases(message, limit=2)) == 2
    assert phrases.extract_quoted_phrases(message, limit=0) == []
    started = time.monotonic()
    assert phrases.extract_quoted_phrases('"' + "a " * 200_000) == []
    assert phrases.extract_quoted_phrases('"ab cdef" ' * 50_000)
    assert time.monotonic() - started < 3.0


def test_not_text_is_no_phrases():
    assert phrases.extract_quoted_phrases(None) == []
    assert phrases.extract_quoted_phrases("") == []
    assert phrases.extract_quoted_phrases(["a", "list"]) == []


# --- what a phrase may bring -------------------------------------------------------------

def test_a_rare_phrase_brings_its_memories_marked_with_the_phrase():
    asked = []

    def words(name, context=""):
        asked.append((name, context))
        return [_row("aaaa1111", 2, 0.42), _row("bbbb2222", 2, 0.39)]

    rows = phrases.quoted_rows(MESSAGE, words)
    assert [row["id"] for row in rows] == ["aaaa1111", "bbbb2222"]        # two hold it: both are shown
    assert all(row["name"] == "hedgerow arithmetic" for row in rows)
    assert asked[0][0] == "hedgerow arithmetic"
    assert asked[0][1] == SENTENCE


def test_a_phrase_more_than_two_hold_brings_only_the_nearest():
    words = lambda name, context="": [_row("aaaa1111", 4, 0.42), _row("bbbb2222", 4, 0.39)]
    assert [row["id"] for row in phrases.quoted_rows(MESSAGE, words)] == ["aaaa1111"]


def test_ordinary_speech_a_far_row_and_a_row_already_shown_bring_nothing():
    common = lambda name, context="": [_row("aaaa1111", phrases.QUOTED_KEY + 1, 0.60)]
    far = lambda name, context="": [_row("aaaa1111", 1, phrases.QUOTED_FLOOR - 0.01)]
    near = lambda name, context="": [_row("aaaa1111", 1, 0.50)]
    assert phrases.quoted_rows(MESSAGE, common) == []
    assert phrases.quoted_rows(MESSAGE, far) == []
    assert phrases.quoted_rows(MESSAGE, near, shown=["aaaa1111"]) == []
    assert [row["id"] for row in phrases.quoted_rows(MESSAGE, near)] == ["aaaa1111"]


def test_three_rows_at_most_for_one_message():
    message = 'I mean "first handle here", "second handle here", "third handle here" and "fourth handle here".'
    words = lambda name, context="": [_row("id-" + name.split()[0], 1, 0.5)]
    rows = phrases.quoted_rows(message, words)
    assert [row["name"] for row in rows] == ["first handle here", "second handle here", "third handle here"]
    assert [row["name"] for row in phrases.quoted_rows(message, words, lookups=1)] == ["first handle here"]
    assert phrases.quoted_rows(message, words, lookups=0) == []


def test_a_lookup_that_raises_or_answers_junk_brings_nothing():
    def boom(name, context=""):
        raise RuntimeError("database gone")

    def could_not_answer(name, context=""):
        raise core.RecallUnavailable("slow")

    assert phrases.quoted_rows(MESSAGE, boom) == []
    assert phrases.quoted_rows(MESSAGE, could_not_answer) == []
    assert phrases.quoted_rows(MESSAGE, lambda name, context="": "junk") == []
    assert phrases.quoted_rows(MESSAGE, lambda name, context="": [{"id": "x"}, 7, None]) == []
    assert phrases.quoted_rows(MESSAGE, None) == []
    assert phrases.quoted_rows(None, lambda name, context="": []) == []


# --- the hook ----------------------------------------------------------------------------

UUID = "9c2b7d10-0000-4000-8000-00000000000{}"
ROW = {"id": UUID.format(1), "type": "semantic", "score": 0.5, "importance": 0.7,
       "content": "Found by recall's own question."}
HELD = {"id": UUID.format(7), "type": "episodic", "score": 0.42, "matches": 1, "importance": 0.8,
        "content": "The note she titled hedgerow arithmetic."}
LOG = "spontaneous-recall.log"


def wired(prompt_hook, monkeypatch, found=(HELD,), own=(ROW,)):
    """Run the real fusion with canned ordinary rows and phrase lookups."""
    hook = prompt_hook.head()
    hook.input_data = {}
    hook.NAME_LOOKUPS = 0
    asked = []

    def word_rows(name, context, limit=2, *, timeout=None, deadline=None, literal=False):
        asked.append({"name": name, "context": context, "timeout": timeout, "deadline": deadline,
                      "literal": literal})
        if isinstance(found, Exception):
            raise found
        return [dict(row) for row in found]

    monkeypatch.setattr(core, "_run_sql", lambda sql, **kw: "\n".join(json.dumps(row) for row in own))
    monkeypatch.setattr(core, "word_rows", word_rows)
    return hook, asked


def test_the_hook_adds_them_after_its_own_recall_and_prints_the_phrase(prompt_hook, monkeypatch):
    # One phrase contributes two memories. Its log entry counts the phrase once.
    second = dict(HELD, id=UUID.format(8), matches=2, content="Another copy in the parish minutes.")
    hook, asked = wired(prompt_hook, monkeypatch, found=(dict(HELD, matches=2), second))
    rows = hook.query_memories_vector(MESSAGE)
    assert [row["id"] for row in rows] == [ROW["id"], HELD["id"], second["id"]]
    printed = hook.format_results(rows, [], log_ids=False)
    assert 'on="hedgerow arithmetic"' in printed
    assert "The note she titled hedgerow arithmetic." in printed
    assert [(a["name"], a["literal"], a["timeout"]) for a in asked] == [("hedgerow arithmetic", True, core.NAME_SECONDS)]
    assert 0 < asked[0]["deadline"] - time.monotonic() <= 15       # inside the one retrieval window
    log = (prompt_hook.log_dir / LOG).read_text()
    assert "Quoted phrases matched: 1" in log
    assert "hedgerow" not in log and "arithmetic" not in log


@pytest.mark.parametrize("prompt", [
    '<pasted_content>A stranger called this "hedgerow arithmetic".</pasted_content>\n'
    'Please check the origin of the quote.',
    '<system-reminder>Tool returned "hedgerow arithmetic" on page four.</system-reminder>\nYes, do it.',
])
def test_the_hook_ignores_phrases_in_a_leading_paste_or_reminder(prompt_hook, monkeypatch, prompt):
    hook, asked = wired(prompt_hook, monkeypatch)
    out = prompt_hook.run(hook, {"prompt": prompt})
    assert ROW["content"] in out["hookSpecificOutput"]["additionalContext"]
    assert asked == []


def test_a_short_reply_after_a_reminder_keeps_its_own_phrase(prompt_hook, monkeypatch):
    hook, asked = wired(prompt_hook, monkeypatch)
    reminder = '<system-reminder>Tool returned "mill repairs" on page four.</system-reminder>\n'
    reply = 'Try "blue sky" now'
    assert len(reply) < hook.MIN_QUERY_LENGTH
    prompt_hook.run(hook, {"prompt": reminder + reply})
    assert [(a["name"], a["context"]) for a in asked] == [("blue sky", reply)]


@pytest.mark.parametrize("prompt", [
    f'<pasted_content>{SENTENCE}</pasted_content>',
    pytest.param('<pasted_content>' + SENTENCE + ' More ledger entries.' * 10000 + '</pasted_content>',
                 id="whole-wrapper-beyond-cut"),
    '<pasted_content>\n<pasted_content>Some "mill repairs" were pending.</pasted_content>\n'
    f'{SENTENCE}\n</pasted_content>',
    f'<pasted_content>{SENTENCE}</pasted_content>\n<system-reminder>Check "mill repairs".</system-reminder>',
    f'<pasted_content>Copies of "mill repairs" are missing.</pasted_content>\n{SENTENCE}',
    f'<pasted_content>"mill repairs"</pasted_content>\n{SENTENCE}\n<pasted_content>"lower pond"</pasted_content>',
    f'<pasted_content><pasted_content>Notes</pasted_content> "mill repairs"</pasted_content>\n{SENTENCE}',
    f'{SENTENCE}\n<system-reminder>Tool returned "mill repairs" on page four.</system-reminder>',
    f'See the ledger.\n<system-reminder>It mentions "mill repairs".</system-reminder>\n{SENTENCE}',
    f'<system-reminder><system-reminder>Notes</system-reminder> "mill repairs"</system-reminder>\n{SENTENCE}',
])
def test_only_typed_phrases_survive_wrappers_pastes_and_reminders(prompt_hook, monkeypatch, prompt):
    hook, asked = wired(prompt_hook, monkeypatch)
    prompt_hook.run(hook, {"prompt": prompt})
    assert [(a["name"], a["context"]) for a in asked] == [("hedgerow arithmetic", SENTENCE)]


@pytest.mark.parametrize("paste", [
    pytest.param('A note on "lower pond".' + 'abcde ' * 33500, id="closing-tag-beyond-cut"),
    pytest.param('A note on "lower pond". Use <pasted_content> to mark a paste.', id="literal-opening-tag"),
])
def test_an_unfinished_paste_supplies_no_phrases(prompt_hook, monkeypatch, paste):
    hook, asked = wired(prompt_hook, monkeypatch)
    prompt = f'<pasted_content>{paste}</pasted_content> Look up "upper pond" in the ledger.'
    out = prompt_hook.run(hook, {"prompt": prompt})
    assert ROW["content"] in out["hookSpecificOutput"]["additionalContext"]
    assert asked == []


@pytest.mark.parametrize("prompt, failure", [
    (MESSAGE, core.RecallUnavailable("private error detail")),
    (MESSAGE, UnicodeDecodeError("utf-8", b"\xff", 0, 1, "private error detail")),
    ("Who kept the harbour board minutes?", core.RecallUnavailable("private error detail")),
    pytest.param(MESSAGE + " The clerk checked the parish ledger." * 60,
                 core.RecallUnavailable("private error detail"), id="long-typed-message"),
])
def test_a_failed_full_content_fetch_keeps_ordinary_previews_only(prompt_hook, monkeypatch, prompt, failure):
    hook, asked = wired(prompt_hook, monkeypatch)
    exposed = []

    def unavailable(ids, **kwargs):
        raise failure

    monkeypatch.setattr(core, "full_contents", unavailable)
    monkeypatch.setattr(core, "record_exposure", lambda ids, **kw: exposed.extend(ids))
    out = prompt_hook.run(hook, {"prompt": prompt})
    assert [a["name"] for a in asked] == (["hedgerow arithmetic"] if MESSAGE in prompt else [])
    context = out["hookSpecificOutput"]["additionalContext"]
    assert ROW["content"] in context and HELD["content"] not in context
    assert ("total for this long message" in context) == (len(prompt) > 2000)
    assert exposed == [ROW["id"]]
    assert "Store recall failed" not in out["systemMessage"]
    log = (prompt_hook.log_dir / LOG).read_text()
    assert "Full content fetch failed" in log and "Recall store unavailable" not in log
    assert "Using ordinary recall previews" in log
    assert "private error detail" not in log


def test_a_failed_fetch_keeps_name_and_phrase_previews_when_they_are_all_there_is(prompt_hook, monkeypatch):
    hook = prompt_hook.head()
    named = dict(HELD, id=UUID.format(8), content="Wren kept the mill accounts.")
    exposed = []

    def words(name, context, **kwargs):
        return {"Wren": [named], "hedgerow arithmetic": [HELD]}.get(name, [])

    def unavailable(ids, **kwargs):
        raise core.RecallUnavailable("private error detail")

    monkeypatch.setattr(core, "_run_sql", lambda sql, **kw: "")
    monkeypatch.setattr(core, "word_rows", words)
    monkeypatch.setattr(core, "full_contents", unavailable)
    monkeypatch.setattr(core, "record_exposure", lambda ids, **kw: exposed.extend(ids))
    out = prompt_hook.run(hook, {"prompt": 'Did Wren call it "hedgerow arithmetic" in the ledger?'})
    context = out["hookSpecificOutput"]["additionalContext"]
    assert 'on="Wren"' in context and 'on="hedgerow arithmetic"' in context
    assert context.index(named["content"]) < context.index(HELD["content"])
    assert exposed == [named["id"], HELD["id"]]
    assert "Store recall failed" not in out["systemMessage"]
    log = (prompt_hook.log_dir / LOG).read_text()
    assert "Full content fetch failed" in log and "Using name and phrase previews" in log
    assert "Using ordinary recall previews" not in log and "private error detail" not in log


def test_the_first_match_already_shown_keeps_its_place_and_gets_the_same_label(prompt_hook, monkeypatch):
    first = dict(HELD, matches=2)
    second = dict(first, id=UUID.format(8), score=0.31, content="The arithmetic for a different hedgerow.")
    ordinary = dict(first, score=0.12)
    hook, _ = wired(prompt_hook, monkeypatch, found=(first, second), own=(ROW, ordinary))
    rows = hook.query_memories_vector(MESSAGE)
    assert [r["id"] for r in rows] == [ROW["id"], first["id"], second["id"]]
    assert rows[1]["score"] == ordinary["score"]
    lines = hook.format_results(rows, [], log_ids=False).splitlines()
    assert 'on=' not in lines[1]
    assert lines[2].endswith(f'on="hedgerow arithmetic"] {first["content"]}')
    assert lines[3].endswith(f'on="hedgerow arithmetic"] {second["content"]}')


def test_restoring_an_ordinary_preview_keeps_its_phrase_label(prompt_hook, monkeypatch):
    hook, _ = wired(prompt_hook, monkeypatch, own=(ROW, HELD))

    def unavailable(*args, **kwargs):
        raise core.RecallUnavailable("unavailable")

    monkeypatch.setattr(core, "full_contents", unavailable)
    rows = hook.query_memories_vector(MESSAGE)
    assert [r["id"] for r in rows] == [ROW["id"], HELD["id"]]
    assert f'on="hedgerow arithmetic"] {HELD["content"]}' in hook.format_results(rows, [], log_ids=False)


FILLER = "The vestry reviewed the pattern books. " * 20
COAL = ('Note titled "Winter coal reckoning": the vestry stove burned 31 sacks between Advent and Candlemas last '
        'year, which was more than the sexton expected. The chimney was swept in October and the sweep found a '
        'jackdaw nest above the register plate. Canon Finch asked that the grate be blackleaded before Advent '
        'Sunday and that the scuttle be kept in the porch, not the vestry, because of the dust on the surplices. '
        'The choir now rehearses on Thursdays as well, so the stove is lit one more evening a week than it was. '
        'We settled on ordering 38 bags this year from Brackwell Fuels, in two loads, the first before All Saints.')


@pytest.mark.parametrize("own", [(), (HELD,)])
def test_a_title_in_the_opening_leaves_room_for_the_number_of_bags(prompt_hook, monkeypatch, own):
    hook, _ = wired(prompt_hook, monkeypatch, own=own)
    note = COAL
    message = 'What did we settle in "winter coal reckoning" about how many bags to order this year?'
    monkeypatch.setattr(core, "full_contents", lambda *a, **kw: {HELD["id"]: note})
    row, = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    assert len(note) == 619
    assert row["content"].startswith(note[:120]) and "38 bags" in row["content"]


@pytest.mark.parametrize("already_shown", [False, True], ids=["added", "shown"])
@pytest.mark.parametrize("long_message", [False, True], ids=["short", "long"])
@pytest.mark.parametrize("sentence, before, after, answers", [
    ('I have "winter coal reckoning" in mind.', '', 'How many bags did we settle on ordering this year?', ["38 bags"]),
    ('It is in "winter coal reckoning".', 'How many bags did we settle on ordering this year?', '', ["38 bags"]),
    ('Look at "swift nesting survey" again.', '',
     'What did the slaters find in the cavities, and what goes under the eaves?', ["six cavities", "six swift boxes"]),
    ('In "swift nesting survey" what did the slaters find in the cavities, and what goes under the eaves?',
     '', '', ["six cavities", "six swift boxes"]),
], ids=["coal-next", "coal-before", "swift-next", "swift-same"])
def test_the_question_beside_a_title_on_all_four_routes(
        prompt_hook, monkeypatch, sentence, before, after, answers, long_message, already_shown):
    title = sentence.split('"')[1]
    note = COAL
    if title == "swift nesting survey":
        memories = Path(__file__).resolve().parents[2] / ".github/scripts/v03_rehearsal_memories.jsonl"
        note = next(m["content"] for m in map(json.loads, memories.read_text().splitlines()) if m["k"] == "s01")
    ordinary = HELD if already_shown else ROW
    hook, asked = wired(prompt_hook, monkeypatch, own=(ordinary,))
    monkeypatch.setattr(core, "full_contents", lambda *a, **kw: {HELD["id"]: note})
    message = " ".join(filter(None, (before, sentence, after)))
    if long_message:
        message += " " + FILLER * 3
        hook._passage_rows = lambda *_: [dict(ordinary, passage_text=message[:300])]
    rows = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    assert [(a["name"], a["context"]) for a in asked] == [(title, sentence)]
    assert [r["id"] for r in rows] == ([HELD["id"]] if already_shown else [ROW["id"], HELD["id"]])
    assert rows[-1]["phrases"] == [title]
    excerpt = rows[-1]["content"]
    assert title in excerpt.lower() and len(excerpt) <= 406
    assert all(answer in excerpt for answer in answers)


@pytest.mark.parametrize("already_shown", [True, False])
@pytest.mark.parametrize("long_message", [True, False])
@pytest.mark.parametrize("length", [606, 653])
def test_the_quoted_sentence_steers_both_routes_even_after_unrelated_sentences(
        prompt_hook, monkeypatch, already_shown, long_message, length):
    hook, _ = wired(prompt_hook, monkeypatch, own=(HELD,) if already_shown else ())
    note = ('Note titled "Winter coal reckoning". The sacristan kept a tally of the stove through Advent and Candlemas '
            'and found the old figure no guide. Last winter the choir began to rehearse on Thursdays as well, so the '
            'stove is lit on four evenings and not three, and the verger says the damp corner of the bunker spoiled a '
            'sack. Loose coal by the ton would be cheaper, but the bunker cannot take it and the sacks are easier to '
            'carry up the steps from the lane. After some talk the churchwardens settled on 38 bags from Brackwell '
            'Fuels, in two loads, the first before the patronal festival and the second in the new year, and the '
            'treasurer is to pay on delivery.')
    if length == 606:
        note = note.partition("and the second")[0] + "and the second in spring."
    assert len(note) == length
    monkeypatch.setattr(core, "full_contents", lambda *a, **kw: {HELD["id"]: note})
    question = 'In "winter coal reckoning" how many bags did the churchwardens settle on?'
    earlier = ("I am putting together the agenda for the parish council on Tuesday and the vicar wants the heating "
               "item first, ahead of the flower rota and the organ fund. Hester thinks the minutes are in the blue folder. ")
    if long_message:
        hook._passage_rows = lambda *_: [dict(HELD if already_shown else ROW, passage_text=earlier)]
    excerpts = []
    for prefix in ("", earlier):
        message = prefix + question + (" " + FILLER * 3 if long_message else "")
        rows = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
        row = rows[-1]
        assert row["id"] == HELD["id"] and row["phrases"] == ["winter coal reckoning"]
        assert row["content"].startswith(note[:120])
        assert "settled on 38 bags" in hook.format_results(rows, [], log_ids=False)
        excerpts.append(row["content"])
    assert excerpts[0] == excerpts[1]


@pytest.mark.parametrize("own", [(), (HELD,)])
def test_scattered_words_cannot_hide_the_intact_title_and_the_decision_after_it(prompt_hook, monkeypatch, own):
    hook, _ = wired(prompt_hook, monkeypatch, own=own)
    note = ("Vestry fuel log, kept by the sacristan. Last winter the stove burned 31 bags of coal between Advent "
            "and Candlemas, and the reckoning at the end of the season showed two bags left in the bunker and one "
            "spoiled by damp. The choir now rehearses on Thursdays as well, so the stove is lit on four evenings "
            "and not three, and the old figure is no guide. Loose coal by the ton would be cheaper, but the bunker "
            "cannot take it and the bags are easier for the verger to carry. This log is superseded by the note "
            'titled "Winter coal reckoning", where the churchwardens settled on 38 from Brackwell Fuels in two loads.')
    message = 'What did we settle in "winter coal reckoning" about how many bags to order this year?'
    monkeypatch.setattr(core, "full_contents", lambda *a, **kw: {HELD["id"]: note})
    row, = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    assert row["content"].endswith('"Winter coal reckoning", where the churchwardens settled on 38 '
                                   'from Brackwell Fuels in two loads.')
    assert len(row["content"]) <= 406


def test_an_intact_title_must_be_whole_words_even_when_the_opening_looks_similar(prompt_hook):
    note = "Hedgerow arithmetical tables. " + FILLER + "Hedgerow Arithmetic. We counted 17 bolts."
    snippet = prompt_hook.head()._phrase_snippet(note, ["hedgerow arithmetic"])
    assert "Hedgerow Arithmetic. We counted 17 bolts." in snippet


def test_a_title_crossing_the_opening_is_never_split(prompt_hook):
    note = "a" * 114 + " Hedgerow Arithmetic. We counted 17 bolts. " + FILLER
    snippet = prompt_hook.head()._phrase_snippet(note, ["hedgerow arithmetic"])
    assert snippet.startswith(note[:155]) and len(snippet) <= 406


@pytest.mark.parametrize("title", ["hedgerow arithmetics", "hedgerow arithmetic"])
def test_ordinary_windows_stay_when_every_available_word_is_visible(prompt_hook, title):
    note = "Arithmetic for the hedgerow. " + FILLER
    assert prompt_hook.head()._phrase_snippet(note, [title]) == core.focus_snippet(note, [])


def test_without_question_words_use_the_ordinary_windows_for_that_sentence(prompt_hook, monkeypatch):
    hook, _ = wired(prompt_hook, monkeypatch, own=(HELD,))
    note = FILLER.join(["Winter coal reckoning. ", "Last winter. ", "Loose coal. ", "End."])
    monkeypatch.setattr(core, "full_contents", lambda *a, **kw: {HELD["id"]: note})
    sentence = 'What did we settle in "winter coal reckoning" this year?'
    message = "The vestry reviewed the pattern books. Check the ledger. " + sentence
    row, = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    assert row["content"] == core.focus_snippet(note, core.extract_keywords(sentence))
    assert "Last winter" in row["content"] and "Loose coal" in row["content"]


def test_repeated_words_of_an_intact_title_cannot_outscore_the_question(prompt_hook):
    note = FILLER.join(["Winter coal reckoning. ", "Winter came early. Coal needed a reckoning. ",
                        "Coal for the winter. ", "We bought 38 sacks. ", "We paid by cheque."])
    question = 'In "winter coal reckoning" how many sacks and did we use a cheque?'
    snippet = prompt_hook.head()._phrase_snippet(note, ["winter coal reckoning"], question)
    assert "38 sacks" in snippet and "paid by cheque" in snippet
    assert "Winter came early" not in snippet and "Coal for the winter" not in snippet


def test_the_second_window_goes_to_question_words_not_yet_shown(prompt_hook):
    # Two stretches hold the same two question words and a third holds the only other one.
    # Picking the two thickest stretches would show two words twice and never the third.
    note = FILLER.join(["Hedgerow arithmetic. ", "The ledger lists the stakes and the binders. ",
                        "Stakes and binders were counted again. ", "The billhook is kept in the porch."])
    question = 'In "hedgerow arithmetic" where is the billhook, and how many stakes and binders?'
    snippet = prompt_hook.head()._phrase_snippet(note, ["hedgerow arithmetic"], question)
    assert "stakes and the binders" in snippet and "billhook is kept in the porch" in snippet
    assert "counted again" not in snippet and len(snippet) <= 406


def test_the_first_window_breaks_a_tie_with_words_already_in_the_opening(prompt_hook):
    filler = "The sexton oiled the hinges of the north door and swept the porch. "
    note = ("Stove fuel for the vestry, as the churchwardens settled it after the Michaelmas meeting. " + filler * 2
            + "The bags are kept dry in the bunker by the lane door. " + filler * 3
            + 'This is filed with the note titled "Winter coal reckoning" in the blue folder. ' + filler * 3
            + "After some talk the churchwardens settled on 38 bags from Brackwell Fuels, in two loads.")
    question = 'In "winter coal reckoning" how many bags did the churchwardens settle on?'
    excerpt = prompt_hook.head()._phrase_snippet(note, ["winter coal reckoning"], question)
    assert "Winter coal reckoning" in excerpt and "settled on 38 bags" in excerpt
    assert "kept dry" not in excerpt


@pytest.mark.parametrize("earlier, later, wins", [
    ("Dye and wool.", "Linen.", "later"),                    # a new near word before any far words
    ("Linen and bolts.", "Linen and dye.", "earlier"),       # more near words before a new far word
    ("Linen and flax.", "Linen and bolts.", "later"),        # more near words in all
    ("Linen and dye.", "Linen, dye and flax.", "earlier"),   # far words break no tie between near stretches
    ("Linen.", "Stakes and bolts.", "later"),                # linen counts only as near
    ("Linen in the field.", "Linen and bolts.", "later"),    # the intact title never counts
    ("Dye and wool.", "Wool.", "earlier"),                   # no near word left to place: far words decide
])
def test_near_words_claim_the_last_window_before_far_words(prompt_hook, monkeypatch, earlier, later, wins):
    # The sentence that holds the phrase asks about linen, stakes and bolts. The sentence before it
    # mentions dye, wool and flax. A stretch with a word of the first comes before any stretch that
    # has only words of the second: scored together, the neighbour's words took stretches from the
    # sentence that asked, and in the measure the answer showed less often.
    hook, _ = wired(prompt_hook, monkeypatch, own=())
    note = FILLER.join(["Bolts and flax. ", earlier + " ", later + " ", "Field tally."])
    monkeypatch.setattr(core, "full_contents", lambda *a, **kw: {HELD["id"]: note})
    message = 'Dye, wool, flax and linen in the field? Which linen, stakes and bolts in "field tally"?'
    row, = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    shown, hidden = (later, earlier) if wins == "later" else (earlier, later)
    assert shown in row["content"] and hidden not in row["content"]


def test_a_question_window_shows_what_follows_its_words(prompt_hook):
    # The answer comes after the word the question shares with the note, so a window
    # that ended on that word would stop short of it.
    note = FILLER.join(["Hedgerow arithmetic. ", "The billhook hangs on the third peg in the north porch, behind the door. "]) + FILLER
    snippet = prompt_hook.head()._phrase_snippet(note, ["hedgerow arithmetic"], 'In "hedgerow arithmetic" where does the billhook hang?')
    assert "billhook hangs on the third peg in the north porch" in snippet and len(snippet) <= 406


def test_four_long_titles_stay_intact_even_when_the_opening_has_to_be_shorter(prompt_hook):
    titles = [" ".join([f"entry{i:010d}", *(f"word{i:09d}{j}" for j in range(5))]) for i in range(4)]
    assert all(len(title) == 90 for title in titles)
    note = (" " + FILLER).join(["Opening.", *titles])
    snippet = prompt_hook.head()._phrase_snippet(note, titles)
    assert snippet.startswith("Opening.") and all(title in snippet for title in titles)
    assert len(snippet) <= 406


def test_a_late_phrase_leaves_the_earliest_window_with_the_most_distinct_question_words(prompt_hook):
    note = FILLER.join(["Stock ledger. ", "Blue dye, dye, dye. ", "We bought 17 bolts of linen. ",
                        "We bought 21 bolts of linen. ", "Hedgerow Arithmetic."])
    question = 'In "hedgerow arithmetic" what dye was used for the linen bolt?'
    snippet = prompt_hook.head()._memory_snippet(note, [], None, ["hedgerow arithmetic"], None, question)
    assert snippet.startswith(note[:120]) and snippet.endswith("Hedgerow Arithmetic.")
    assert "17 bolts of linen" in snippet and "21 bolts" not in snippet and "Blue dye" not in snippet
    assert len(snippet) <= 406


def test_windows_can_span_distant_words_and_must_not_overlap(prompt_hook):
    # A window centred on either word misses the other. The two richest
    # windows would overlap, so the second must come from elsewhere.
    note = FILLER.join(["Field tally. ", "Oak " + "x" * 122 + " elm birch ash. ", "The cedar."])
    question = 'In "field tally" compare rye, wheat, barley, oats, flax, pine, oak, elm, birch, ash and cedar.'
    snippet = prompt_hook.head()._memory_snippet(note, [], None, ["field tally"], None, question)
    # The last window gives a third of its spare room before its word and the rest after,
    # as far as the note goes: here to its final full stop.
    assert snippet == " … ".join([note[:120], note[note.index("Oak"):note.index("Oak") + 140], note[-140:]])


@pytest.mark.parametrize("long_message", [False, True])
def test_a_phrase_label_on_an_existing_row_shows_the_phrase_in_the_excerpt(prompt_hook, monkeypatch, long_message):
    hook, _ = wired(prompt_hook, monkeypatch, own=(ROW, HELD))
    note = FILLER + "The clerk called it Hedgerow Arithmetic." + FILLER
    monkeypatch.setattr(core, "full_contents", lambda ids, **kw: {HELD["id"]: note})
    message = MESSAGE
    if long_message:
        message += FILLER * 3
        hook._passage_rows = lambda *_: [dict(r, passage_text="Which pattern books did the vestry review?")
                                         for r in (ROW, HELD)]
    rows = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    assert [r["id"] for r in rows] == [ROW["id"], HELD["id"]]
    assert "Hedgerow Arithmetic" in rows[1]["content"]
    assert 'on="hedgerow arithmetic"' in hook.format_results(rows, [], log_ids=False).splitlines()[2]


@pytest.mark.parametrize("own", [(), (HELD,)])
def test_a_phrase_excerpt_can_show_separated_words_and_another_phrase(prompt_hook, monkeypatch, own):
    hook, _ = wired(prompt_hook, monkeypatch, own=own)
    note = FILLER.join(["Opening. ", "Reckoning. ", "Winter came early. Coal was dear. ", "Field tally. ", "End."])
    monkeypatch.setattr(core, "full_contents", lambda ids, **kw: {HELD["id"]: note})
    row, = hook.query_memories_vector('Compare "winter coal reckoning" with "field tally".')
    assert row["phrases"] == ["winter coal reckoning", "field tally"]
    assert all(word in row["content"] for word in ("Winter", "Coal", "Field tally"))
    assert "Reckoning" not in row["content"]
    assert len(row["content"]) <= 406


@pytest.mark.parametrize("name", ["Wren", "Tobias Wren"])
def test_a_phrase_label_and_a_name_can_both_be_seen(prompt_hook, monkeypatch, name):
    hook, _ = wired(prompt_hook, monkeypatch, own=(HELD,))
    hook.NAME_LOOKUPS = 1
    note = FILLER + "Hedgerow arithmetic." + FILLER + name + " kept the books."
    monkeypatch.setattr(core, "full_contents", lambda ids, **kw: {HELD["id"]: note})
    row, = hook.query_memories_vector(f'Did "{name}" call the ledger "hedgerow arithmetic"?')
    assert row["name"] == name and "hedgerow arithmetic" in row["phrases"]
    assert "Hedgerow arithmetic." in row["content"]
    assert "Wren kept the books." in row["content"]


@pytest.mark.parametrize("offset", [115, 320])
def test_a_name_keeps_its_window_even_beside_a_distant_title(prompt_hook, offset):
    note = ("a" * (offset - 1) + " Tobias Wren kept the books. " + FILLER
            + "Seventeen bolts of linen. " + FILLER + "Hedgerow arithmetic.")
    question = 'How many bolts of linen did Tobias Wren enter in "hedgerow arithmetic"?'
    snippet = prompt_hook.head()._memory_snippet(note, [], "Tobias Wren", ["hedgerow arithmetic"], None, question)
    assert "Tobias Wren kept the books." in snippet and "Hedgerow arithmetic." in snippet
    if offset > 120:
        assert core.focus_snippet(note, ["Tobias Wren"]) in snippet
    assert len(snippet) <= 406


def test_both_name_windows_stay_when_the_title_is_in_the_opening(prompt_hook):
    note = FILLER.join(["Field tally. ", "Wren counted the stock. ", "The dye was blue. ", "Wren signed."])
    question = 'What dye did Wren choose in "field tally"?'
    snippet = prompt_hook.head()._memory_snippet(note, [], "Wren", ["field tally"], None, question)
    assert snippet == core.focus_snippet(note, ["Wren"])


def test_labels_do_not_spend_the_three_places_or_stop_when_they_are_full(prompt_hook, monkeypatch):
    hook, _ = wired(prompt_hook, monkeypatch, own=(HELD,))
    message = 'Check "upper pond", "lower pond", "old gate" and "hedgerow arithmetic".'
    found = {name: dict(ROW, id=UUID.format(i), matches=1)
             for i, name in enumerate(("upper pond", "lower pond", "old gate"), 1)}
    monkeypatch.setattr(core, "word_rows", lambda name, context, **kw: [found.get(name, HELD)])
    rows = hook.query_memories_vector(message)
    assert [r["id"] for r in rows] == [HELD["id"], *(r["id"] for r in found.values())]
    assert 'on="hedgerow arithmetic"' in hook.format_results(rows, [], log_ids=False).splitlines()[1]
    rows = hook.query_memories_vector('Check "hedgerow arithmetic", "upper pond", "lower pond" and "old gate".')
    assert [r["id"] for r in rows] == [HELD["id"], *(r["id"] for r in found.values())]


@pytest.mark.parametrize("matches,score,marked", [
    (2, phrases.QUOTED_FLOOR, [True, True]),
    (2, phrases.QUOTED_FLOOR - 0.01, [True, False]),
    (3, 0.40, [True, False]),
    (phrases.QUOTED_KEY + 1, 0.40, [False, False]),
])
def test_rows_already_shown_must_pass_the_same_phrase_gate(prompt_hook, monkeypatch, matches, score, marked):
    found = (dict(HELD, matches=matches), dict(ROW, matches=matches, score=score))
    hook, _ = wired(prompt_hook, monkeypatch, found=found, own=found)
    printed = hook.format_results(hook.query_memories_vector(MESSAGE), [], log_ids=False)
    assert [('on="hedgerow arithmetic"' in line) for line in printed.splitlines()[1:-1]] == marked


def test_a_phrase_label_keeps_a_lifted_name_and_other_matching_phrases(prompt_hook, monkeypatch):
    both = dict(HELD, content="Wren called the field tally hedgerow arithmetic.")
    hook, _ = wired(prompt_hook, monkeypatch, found=(both,), own=(ROW, both))
    hook.NAME_LOOKUPS = 1
    rows = hook.query_memories_vector('Did Wren call "hedgerow arithmetic" the "field tally"?')
    assert [r["id"] for r in rows] == [HELD["id"], ROW["id"]]
    printed = hook.format_results(rows, [], log_ids=False)
    assert 'on="Wren" on="hedgerow arithmetic" on="field tally"' in printed.splitlines()[1]


@pytest.mark.parametrize("failure, line", [
    (core.RecallUnavailable("Recall store request failed"), "Quoted-phrase lookup could not complete"),
    (TypeError("a mistake in the code"), "Quoted-phrase lookup error: TypeError"),
])
def test_a_failing_lookup_leaves_recall_as_it_was_and_is_logged_for_what_it_is(prompt_hook, monkeypatch, failure, line):
    hook, asked = wired(prompt_hook, monkeypatch, found=failure)
    rows = hook.query_memories_vector(MESSAGE)
    assert [row["id"] for row in rows] == [ROW["id"]]             # answered, not None: the store did answer
    log = (prompt_hook.log_dir / LOG).read_text()
    assert asked and line in log
    assert "Recall store unavailable" not in log


def test_a_fault_in_the_phrase_module_itself_is_not_a_store_failure(prompt_hook, monkeypatch):
    hook, _ = wired(prompt_hook, monkeypatch)

    def fault(*args, **kwargs):
        kwargs["labels"][ROW["id"]] = ["unfinished phrase"]
        raise core.RecallUnavailable("raised by mistake, outside any lookup")

    hook.recall_phrases = types.SimpleNamespace(quoted_rows=fault)
    rows = hook.query_memories_vector(MESSAGE)
    assert [row["id"] for row in rows] == [ROW["id"]]
    assert "phrases" not in rows[0]
    log = (prompt_hook.log_dir / LOG).read_text()
    assert "Quoted-phrase lookup error: RecallUnavailable" in log and "Recall store unavailable" not in log


@pytest.mark.parametrize("body, kind", [
    pytest.param("import a_module_nobody_wrote\n", "ModuleNotFoundError", id="an-import-of-its-own-fails"),
    pytest.param("def extract_quoted_phrases(:\n", "SyntaxError", id="the-file-does-not-parse"),
])
def test_without_the_phrase_module_recall_is_as_it_was_and_the_log_says_why(prompt_hook, monkeypatch, tmp_path,
                                                                            body, kind):
    """The hook imports the phrase module inside a try, so a fault in that file, or in the
    passage module it imports, cannot break a prompt. It used to do so without a word: the
    lookup was off for good, and the log read as it does for a message with no quoted phrase."""
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "_recall_phrases.py").write_text(body)
    monkeypatch.syspath_prepend(str(broken))            # found before the real one,
    monkeypatch.delitem(sys.modules, "_recall_phrases")  # and imported afresh by the hook
    hook, asked = wired(prompt_hook, monkeypatch)
    assert hook.recall_phrases is None
    for _ in range(2):
        assert [row["id"] for row in hook.query_memories_vector(MESSAGE)] == [ROW["id"]]
    assert asked == []
    log = prompt_hook.log_dir / LOG
    said = lambda: log.read_text().count(f"Quoted-phrase module not loaded: {kind}") if log.exists() else 0
    assert said() == 1                                  # once, however often the lookup is wanted
    assert "Recall store unavailable" not in log.read_text()
    # Turned off, the lookup is not wanted, and the module it would have used is not news.
    monkeypatch.setenv("SILL_RECALL_QUOTED_LOOKUPS", "0")
    off, _ = wired(prompt_hook, monkeypatch)
    assert off.recall_phrases is None
    assert [row["id"] for row in off.query_memories_vector(MESSAGE)] == [ROW["id"]]
    assert said() == 1


def test_a_phrase_is_asked_letter_for_letter_and_a_name_is_not(prompt_hook, monkeypatch):
    """Real fused_recall, real word_rows; only the transport is replaced."""
    hook = prompt_hook.head()
    hook.input_data = {}
    statements = []

    def run_sql(sql, **kwargs):
        statements.append(sql)
        return json.dumps(ROW) if "fast_recall(" in sql else ""

    monkeypatch.setattr(core, "_run_sql", run_sql)
    message = 'I asked Tobias Wren whether "hedgerow arithmetic" was his name for the blasting accounts.'
    assert [row["id"] for row in hook.query_memories_vector(message)] == [ROW["id"]]
    looked = [sql for sql in statements if "plainto_tsquery" in sql]
    phrase = [sql for sql in looked if "'hedgerow arithmetic'" in sql]
    name = [sql for sql in looked if "'Tobias Wren'" in sql]
    assert len(phrase) == 1 and "ILIKE '%hedgerow arithmetic%'" in phrase[0]
    assert len(name) == 1 and "ILIKE" not in name[0]
    log = prompt_hook.log_dir / LOG
    log = log.read_text() if log.exists() else ""
    assert "error" not in log.lower() and "could not complete" not in log


def test_a_prompt_nobody_typed_asks_nothing(prompt_hook, monkeypatch):
    hook, asked = wired(prompt_hook, monkeypatch)
    notice = ('<task-notification>\n<task-id>w317</task-id>\n<summary>Workflow finished</summary>\n<result>The '
              'designer wrote "hedgerow arithmetic" twice in the report on the ledgers.</result>\n</task-notification>')
    assert not hook.typed_by_a_person(notice)
    assert [row["id"] for row in hook.query_memories_vector(notice)] == [ROW["id"]]
    assert asked == []


def test_a_store_that_could_not_answer_still_says_so_and_no_phrase_is_asked(prompt_hook, monkeypatch):
    hook, asked = wired(prompt_hook, monkeypatch)

    def unavailable(text, previous="", **kw):
        raise core.RecallUnavailable("All recall lanes failed")

    monkeypatch.setattr(core, "fused_recall", unavailable)
    assert hook.query_memories_vector(MESSAGE) is None
    assert asked == []
    assert "Recall store unavailable" in (prompt_hook.log_dir / LOG).read_text()


@pytest.mark.parametrize("setting", ["SILL_RECALL_MAX_MEMORIES", "SILL_RECALL_QUOTED_LOOKUPS"])
def test_a_setting_of_zero_asks_nothing(prompt_hook, monkeypatch, setting):
    monkeypatch.setenv(setting, "0")
    hook, asked = wired(prompt_hook, monkeypatch)
    assert [row["id"] for row in hook.query_memories_vector(MESSAGE)] == ([] if "MAX" in setting else [ROW["id"]])
    assert asked == []


@pytest.mark.parametrize("value", ["-1", "5", "many"])
def test_an_invalid_setting_is_the_default(prompt_hook, monkeypatch, value):
    monkeypatch.setenv("SILL_RECALL_QUOTED_LOOKUPS", value)
    assert prompt_hook.head().QUOTED_LOOKUPS == phrases.QUOTED_CALLS == 4


def test_with_no_time_left_in_the_window_no_phrase_is_asked(prompt_hook, monkeypatch):
    hook, asked = wired(prompt_hook, monkeypatch)
    real = time.monotonic
    late = {"by": 0}
    monkeypatch.setattr(core, "fused_recall",
                        lambda text, previous="", **kw: late.update(by=60) or [dict(ROW)])
    monkeypatch.setattr(time, "monotonic", lambda: real() + late["by"])
    monkeypatch.setattr(hook, "_SUBPROCESS_DEADLINE", real() + 120)
    assert [row["id"] for row in hook.query_memories_vector(MESSAGE)] == [ROW["id"]]
    assert asked == []


LONG = "\n\n".join([
    "The lighthouse keeper logged every tide by hand — Why did the harbour board stop paying for the ledgers? "
    "The minute book for 1911 ought to say, and I have never seen it quoted anywhere.",
    "You summarised the choir dispute as a quarrel over hymn books — It was about the organist's salary, and "
    'the vestry minutes for March say so plainly. That is the "hedgerow arithmetic" I meant last week.',
] + ["On the ferry timetable: the Tuesday crossing was moved to accommodate the cattle market, and nobody told "
     f"the schoolchildren on the island. That seems worth paragraph {k} of its own in the parish history."
     for k in range(10)])
PASSAGE_ROW = dict(ROW, passage=1, passage_text="Why did the harbour board stop paying for the ledgers?")


def test_in_a_long_message_the_phrase_rows_follow_the_passage_rows(prompt_hook, monkeypatch):
    assert len(LONG) > 2000
    hook, asked = wired(prompt_hook, monkeypatch)
    hook.recall_passages = types.SimpleNamespace(passage_recall=lambda text, **kw: [dict(PASSAGE_ROW)])
    rows = hook.query_memories_vector(LONG)
    assert [row["id"] for row in rows] == [ROW["id"], HELD["id"]]
    assert [a["name"] for a in asked] == ["hedgerow arithmetic"]
    printed = hook.format_results(rows, [], log_ids=False)
    assert printed.splitlines()[0] == (
        "[SPONTANEOUS RECALL] Up to 5 rows total for this long message, plus 1 phrase match. "
        "on= quotes the part, name or phrase for each row. Parts without rows may still have memories.")
    assert 'on="Why did the harbour board stop paying for the ledgers?"' in printed
    assert 'on="hedgerow arithmetic"' in printed


def test_a_long_messages_extra_phrase_row_uses_the_question_around_the_phrase(prompt_hook, monkeypatch):
    hook, _ = wired(prompt_hook, monkeypatch)
    hook._passage_rows = lambda *_: [dict(PASSAGE_ROW)]
    note = "Hedgerow arithmetic. " + FILLER + "The answer was 17 bolts of linen."
    monkeypatch.setattr(core, "full_contents", lambda ids, **kw: {HELD["id"]: note})
    message = FILLER * 3 + 'How many bolts did we allow in "hedgerow arithmetic"?'
    rows = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    assert rows[-1]["id"] == HELD["id"] and "17 bolts" in rows[-1]["content"]


def test_more_distant_sentences_do_not_steer_a_phrase_excerpt(prompt_hook, monkeypatch):
    hook, _ = wired(prompt_hook, monkeypatch, own=())
    note = "Hedgerow arithmetic. We bought 17 bolts of linen. " + FILLER + "The bolts were damaged."
    monkeypatch.setattr(core, "full_contents", lambda ids, **kw: {HELD["id"]: note})
    message = 'The note was "hedgerow arithmetic". Check the minutes. How many bolts did we buy?'
    row, = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    assert row["content"] == core.focus_snippet(note, [])
    assert "The bolts were damaged" not in row["content"]


def test_only_the_row_found_for_a_passage_uses_its_words_as_far_words(prompt_hook, monkeypatch):
    other = dict(HELD, id=UUID.format(8), matches=2)
    hook, _ = wired(prompt_hook, monkeypatch, found=(dict(HELD, matches=2), other))
    passage = "The miller checked the wheat, barley, oats, rye, flour, scales and ledger. How many bolts?"
    hook._passage_rows = lambda *_: [dict(HELD, passage_text=passage)]
    note = FILLER.join(["Field tally. ", "We bought 17 bolts."])
    monkeypatch.setattr(core, "full_contents", lambda ids, **kw: dict.fromkeys(ids, note))
    message = passage + " " + "The bells rang out. " * 110 + 'Check "field tally".'
    shown, added = hook.query_memories_vector(message, keywords=core.extract_keywords(message))
    assert "17 bolts" in shown["content"]
    assert added["content"] == core.focus_snippet(note, [])


def test_a_phrase_matching_a_passage_row_keeps_both_labels_and_adds_no_row(prompt_hook, monkeypatch):
    hook, _ = wired(prompt_hook, monkeypatch)
    hook._passage_rows = lambda *args: [dict(HELD, passage_text="Which note did the clerk write?")]
    rows = hook.query_memories_vector(LONG)
    assert len(rows) == 1
    printed = hook.format_results(rows, [], log_ids=False)
    assert 'on="Which note did the clerk write?" on="hedgerow arithmetic"' in printed
    assert printed.splitlines()[0] == (
        "[SPONTANEOUS RECALL] Up to 5 rows total for this long message. "
        "on= quotes the part, name or phrase for each row. Parts without rows may still have memories.")


@pytest.mark.parametrize("prompt", [MESSAGE, LONG], ids=["short", "long-with-no-passage-hits"])
def test_an_unmarked_row_can_come_from_the_previous_exchange(prompt_hook, monkeypatch, tmp_path, prompt):
    hook, _ = wired(prompt_hook, monkeypatch)
    hook._passage_rows = lambda *_: []
    question, reply = "When is the magazine due?", "Copy closes on the seventeenth."
    transcript = tmp_path / "session.jsonl"
    transcript.write_text("".join(json.dumps({"type": role, "message": {"content": text}}) + "\n"
                                  for role, text in [("user", question), ("assistant", reply)]))
    hook.input_data = {"transcript_path": str(transcript)}

    def search(sql, **kw):
        return json.dumps(dict(ROW, content=reply)) if question in sql and reply in sql else ""

    monkeypatch.setattr(core, "_run_sql", search)
    rows = hook.query_memories_vector(prompt)
    assert [r["id"] for r in rows] == [ROW["id"], HELD["id"]]
    heading, ordinary, phrase, _ = hook.format_results(rows, [], log_ids=False).splitlines()
    assert heading == (
        "[SPONTANEOUS RECALL] on= marks a name or phrase lookup. For unmarked rows, "
        "ordinary recall uses this message and the previous exchange.")
    assert ordinary.endswith(reply) and "on=" not in ordinary
    assert 'on="hedgerow arithmetic"' in phrase


def test_over_the_cap_the_phrase_rows_are_dropped_first(prompt_hook):
    hook = prompt_hook.head()
    own = [dict(ROW, id=UUID.format(k), content="The harbour board minute. " * 60) for k in range(1, 4)]
    rows = own + [dict(HELD, name="hedgerow arithmetic", content="The note she titled it with. " * 60)]
    whole = hook._units(hook.format_results(rows, [], log_ids=False))
    kept, _ = hook.fit_to_cap(rows, [], cap=whole - 1)
    assert [row["id"] for row in kept] == [row["id"] for row in own]
