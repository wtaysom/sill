"""A phrase you put in quotation marks is looked up by itself.

A few words in quotation marks are often a name for something already in the
store: the title of a note, a handle two people agreed on. Recall asks with the
whole message, where the phrase is a few words among many, and can come back
without the one or two memories that hold it. plugin/hooks/_recall_phrases.py
picks such phrases out of what the person typed, looks each up alone
(recall_core.word_rows with `literal`), and the prompt hook adds what they find
after recall's own rows.

The gate was set on one person's store with one embedding model. Invented text
here. No database and no subprocess: see the prompt_hook fixture in conftest.py.
"""
import json
import sys
import time
import types

import pytest

import _recall_phrases as phrases
from scripts import recall_core as core


def _row(mid: str, matches: int, score: float, **extra) -> dict:
    return {"id": mid, "type": "episodic", "importance": 0.8, "content": f"Memory body for {mid}",
            "matches": matches, "score": score, **extra}


MESSAGE = ('Did the vestry not say something in that minute about selling the pattern books?  Sigh, there goes '
           'the hedgerow arithmetic of the whole parish.  Notice that I can say "hedgerow arithmetic" to point '
           'you to a clear and specific idea.  This is why the ledgers are worth keeping.')


# --- picking the phrases out -------------------------------------------------------------

def test_a_quoted_phrase_is_found_with_the_sentence_it_sits_in():
    looks = phrases.extract_quoted_phrases(MESSAGE)
    assert [phrase for phrase, _ in looks] == ["hedgerow arithmetic"]
    context = looks[0][1]
    assert "point you to a clear and specific idea" in context
    assert "Did the vestry" not in context          # the sentence, not the whole message


def test_curly_marks_trailing_punctuation_and_a_repeat():
    message = 'She called it “the dream and the drudgery.”  Later: "The Dream and the Drudgery", again.'
    assert [p for p, _ in phrases.extract_quoted_phrases(message)] == ["the dream and the drudgery"]


def test_only_the_persons_half_of_a_reply_line_and_nothing_quoted_or_pasted():
    message = ('I said "polishing friction" was the reason — that is "touch grass" by another name.\n'
               '> a line pasted in with "pasted handle" in it\n'
               'Claude: I wrote "model words here" then.\n'
               '<pasted_content id="1">some "pasted phrase here" text</pasted_content>')
    assert [p for p, _ in phrases.extract_quoted_phrases(message)] == ["touch grass"]


def test_what_is_not_a_phrase_is_left_out():
    message = ('One "word" alone, "a whole long sentence that she is quoting back from somewhere else entirely", '
               'a path "docs/readings/note.md", a file "08-04 mill sketch.webp", a command "git status --short", '
               'two sentences "It did. Then it stopped", and a question "What failures? Which ones".')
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
    assert phrases._quoted_spans(pieces[1])[0][2] == " and then the minutes say "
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
    assert phrases._quoted_spans(pieces[1])[0][2] == " and then the minutes say "
    assert phrases.extract_quoted_phrases(message) == []
    # A phrase after them sits in the piece with the last closing mark, and is still found.
    asked = 'Is "hedgerow arithmetic" still the name for it?'
    assert phrases.extract_quoted_phrases(message + asked) == [("hedgerow arithmetic", asked)]


def test_a_reply_line_is_read_by_itself_and_not_with_the_prose_after_it():
    """Only unquoted prose is cut into pieces, so only that is joined. A stray mark in the
    person's half of a reply line (an inch sign) costs that line its phrases and no more."""
    message = ('You said the shelf was cut short — It is 9" deep, which is all the "pattern books" need.\n\n'
               'Notice that I can say "hedgerow arithmetic" to point you to a clear and specific idea.')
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
    assert "clear and specific idea" in asked[0][1]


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
    """The hook's definitions with recall's own answer and the lookup both replaced;
    returns (hook, the lookups asked)."""
    hook = prompt_hook.head()
    hook.input_data = {}
    asked = []

    def word_rows(name, context, limit=2, *, timeout=None, deadline=None, literal=False):
        asked.append({"name": name, "context": context, "timeout": timeout, "deadline": deadline,
                      "literal": literal})
        if isinstance(found, Exception):
            raise found
        return [dict(row) for row in found]

    monkeypatch.setattr(core, "fused_recall", lambda text, previous="", **kw: [dict(row) for row in own])
    monkeypatch.setattr(core, "word_rows", word_rows)
    return hook, asked


def test_the_hook_adds_them_after_its_own_recall_and_prints_the_phrase(prompt_hook, monkeypatch):
    hook, asked = wired(prompt_hook, monkeypatch)
    rows = hook.query_memories_vector(MESSAGE)
    assert [row["id"] for row in rows] == [ROW["id"], HELD["id"]]
    printed = hook.format_results(rows, [], log_ids=False)
    assert 'on="hedgerow arithmetic"' in printed
    assert "The note she titled hedgerow arithmetic." in printed
    assert [(a["name"], a["literal"], a["timeout"]) for a in asked] == [("hedgerow arithmetic", True, core.NAME_SECONDS)]
    assert 0 < asked[0]["deadline"] - time.monotonic() <= 15       # inside the one retrieval window
    assert "Quoted phrases: 1 memories for ['hedgerow arithmetic']" in (prompt_hook.log_dir / LOG).read_text()


def test_nothing_is_shown_twice(prompt_hook, monkeypatch):
    hook, _ = wired(prompt_hook, monkeypatch, found=(dict(HELD, id=ROW["id"]),))
    assert [row["id"] for row in hook.query_memories_vector(MESSAGE)] == [ROW["id"]]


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
        raise core.RecallUnavailable("raised by mistake, outside any lookup")

    hook.recall_phrases = types.SimpleNamespace(quoted_rows=fault)
    assert [row["id"] for row in hook.query_memories_vector(MESSAGE)] == [ROW["id"]]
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
    assert "(long message; on= is the part, the name or the phrase each was recalled for)" in printed
    assert 'on="Why did the harbour board stop paying for the ledgers?"' in printed
    assert 'on="hedgerow arithmetic"' in printed


def test_over_the_cap_the_phrase_rows_are_dropped_first(prompt_hook):
    hook = prompt_hook.head()
    own = [dict(ROW, id=UUID.format(k), content="The harbour board minute. " * 60) for k in range(1, 4)]
    rows = own + [dict(HELD, name="hedgerow arithmetic", content="The note she titled it with. " * 60)]
    whole = hook._units(hook.format_results(rows, [], log_ids=False))
    kept, _ = hook.fit_to_cap(rows, [], cap=whole - 1)
    assert [row["id"] for row in kept] == [row["id"] for row in own]
