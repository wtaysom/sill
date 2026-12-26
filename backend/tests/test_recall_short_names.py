"""A rare name in a message of ordinary length is looked up by itself.

fused_recall() sends a message's words to hybrid_recall together, and its
full-text half wants every one of them, so it matches almost nothing and a name
in the message is left to the vector. extract_rare_names() picks the names out,
fused_recall(..., words=...) looks each up alone beside the opening of the
message, and the prompt hook wires the two to recall_core.word_rows().

The rule for picking a name and the gate on what it may bring were worked out
on one person's store with one embedding model. Invented names and text here.
No database and no subprocess: see the prompt_hook fixture in conftest.py.
"""
import json
import time

import pytest

from scripts import recall_core as core


def _mem(mid: str, **extra) -> dict:
    return {"id": mid, "type": "semantic", "score": 0.40, "importance": 0.70,
            "content": f"Memory body for {mid}", **extra}


def six(fn, text):
    return [_mem(f"vec{i}") for i in range(6)]


# --- picking the names out ---------------------------------------------------------------

def test_a_possessive_pair_is_one_name_with_the_surname_to_fall_back_on():
    looks = core.extract_rare_names('I would like to carry on the "Ambrose Fenn\'s mill ledger" conversation here.')
    assert ("Ambrose Fenn", "Ambrose Fenn") in looks
    assert ("Fenn", "Ambrose Fenn") in looks
    assert looks.index(("Ambrose Fenn", "Ambrose Fenn")) < looks.index(("Fenn", "Ambrose Fenn"))


def test_a_pair_straight_after_the_first_word_of_a_sentence():
    looks = core.extract_rare_names("Compare Henrietta Cole and ask Tobias Wren about the eel traps.")
    assert ("Henrietta Cole", "Henrietta Cole") in looks
    assert ("Tobias Wren", "Tobias Wren") in looks


def test_a_pair_that_opens_a_sentence_or_follows_a_title_or_a_colon():
    assert core.extract_rare_names("Ambrose Fenn sent a ledger from the mill.") == [
        ("Ambrose Fenn", "Ambrose Fenn"), ("Fenn", "Ambrose Fenn")]
    assert core.extract_rare_names("Tobias Wren doesn't think the north face was safe.") == [
        ("Tobias Wren", "Tobias Wren"), ("Wren", "Tobias Wren")]
    looks = core.extract_rare_names("The parish history began as gossip: Josiah Hartwell's Dr. Henrietta Cole, 1911.")
    assert ("Josiah Hartwell", "Josiah Hartwell") in looks
    assert ("Henrietta Cole", "Henrietta Cole") in looks


def test_common_openers_and_contractions_are_not_names():
    assert core.extract_rare_names("Remember Hartwell from last week.") == [("Hartwell", "Hartwell")]
    assert core.extract_rare_names("Didn't Oake write the visitation report?") == [("Oake", "Oake")]
    assert core.extract_rare_names("Read Wren's companion letter on the blasting licence.") == [("Wren", "Wren")]
    assert core.extract_rare_names("Even Cole recently changed her mind.") == [("Cole", "Cole")]
    # A pair in mid-sentence stays a pair after an opening verb that is on no list.
    assert core.extract_rare_names("Pester Ambrose Fenn about the ledgers.") == [
        ("Ambrose Fenn", "Ambrose Fenn"), ("Fenn", "Ambrose Fenn")]


def test_the_half_after_a_spaced_dash_comes_first():
    looks = core.extract_rare_names("That claim about Marguerite — Actually I was thinking of Septimus and Hartwell.")
    names = [name for _, name in looks]
    assert "Septimus" in names and "Hartwell" in names
    assert names.index("Septimus") < names.index("Marguerite")


MIXED = ("Check https://example.com/Path/FooBar and scripts/FooTool.py: I told Pritchard and Claude on Gemini "
         "that WARNING about apples (Apples) matters, unlike Tobias Wren.")


def test_paths_urls_lower_cased_words_and_model_names_are_left_out():
    assert core.extract_rare_names(MIXED) == [
        ("Pritchard", "Pritchard"), ("Tobias Wren", "Tobias Wren"), ("Wren", "Tobias Wren")]


def test_a_persons_own_common_names_are_left_out_too():
    assert core.extract_rare_names(MIXED, common=("pritchard",)) == [
        ("Tobias Wren", "Tobias Wren"), ("Wren", "Tobias Wren")]
    assert core.extract_rare_names(MIXED, common=("Pritchard", "Tobias", "Wren")) == []


def test_bounded_on_a_long_run_of_capitals():
    evil = "Ask Hartwell about " + "-".join(["Word"] * 500) + " and Fenn."
    started = time.monotonic()
    looks = core.extract_rare_names(evil)
    assert time.monotonic() - started < 0.5
    assert ("Hartwell", "Hartwell") in looks
    assert any(look.startswith("Word-Word-") for look, _ in looks)
    assert ("Fenn", "Fenn") not in looks
    assert len(looks) <= core.SHORT_NAME_CALLS
    assert len(core.extract_rare_names("We asked Hartwell, Oake, Wren, Cole and Fenn.", limit=2)) == 2
    assert core.extract_rare_names("We asked Hartwell.", limit=0) == []
    assert core.extract_rare_names(None) == [] and core.extract_rare_names("   ") == []


# --- fusion ------------------------------------------------------------------------------

def test_without_a_lookup_fusion_is_what_it_was():
    """The pin for write-recall and recall_lib, which pass no `words`: this order is
    what fused_recall gave for this fetch before names were looked up at all."""
    def fetch(fn, text):
        return [_mem(i) for i in (("a", "b", "c", "d") if fn == "fast" else ("c", "e", "a", "f"))]

    out = core.fused_recall("Tell me about Tobias Wren and the quarry licence.", fetch=fetch, limit=5)
    assert [row["id"] for row in out] == ["a", "c", "b", "e", "d"]
    assert all("name" not in row for row in out)


def test_the_last_place_goes_to_a_rare_name_asked_beside_the_opening_of_the_message():
    asked = []

    def words(name, context=""):
        asked.append((name, context))
        if name == "Tobias Wren":
            return [_mem("wren-row", matches=2, score=0.48)]
        if name == "Wren":
            return [_mem("another-wren", matches=15, score=0.50)]
        return []

    prompt = "  I have a letter here from Tobias Wren about the slip on the north face.  "
    out = core.fused_recall(prompt, fetch=six, limit=5, words=words)
    ids = [row["id"] for row in out]
    assert ids == ["vec0", "vec1", "vec2", "vec3", "wren-row"]
    assert out[4]["name"] == "Tobias Wren"
    assert "another-wren" not in ids                 # the surname does not overwrite the pair's answer
    # The same string the fast lane has just embedded, character for character.
    assert prompt[:500].strip() in core.fused_subqueries(prompt)
    assert asked and all(context == prompt[:500].strip() for _, context in asked)


def test_the_surname_fallback_labels_only_the_surname():
    def words(name, context=""):
        return [_mem("fenn-row", matches=3, score=0.31)] if name == "Fenn" else []

    out = core.fused_recall("Ask Ambrose Fenn about the ledgers.", fetch=six, limit=5, words=words)
    assert out[4]["id"] == "fenn-row"
    assert out[4]["name"] == "Fenn"


@pytest.mark.parametrize("prompt", [
    "Compare Ambrose Fenn and Lettice Fenn on the lease.",
    "I asked Ambrose Fenn — What did Lettice Fenn say about the lease?",
])
def test_two_mid_sentence_names_with_the_same_surname_get_no_surname_lookup(prompt):
    looks = core.extract_rare_names(prompt)
    assert {term for term, _ in looks} == {"Ambrose Fenn", "Lettice Fenn"}


def test_an_opener_in_the_other_half_of_a_reply_can_rule_out_the_surname():
    prompt = "I wrote to Ambrose Fenn — Remind Fenn about the ledger."
    assert core.extract_rare_names(prompt) == [
        ("Remind Fenn", "Remind Fenn"), ("Ambrose Fenn", "Ambrose Fenn")]


@pytest.mark.parametrize("prompt, owner, other", [
    ("I wrote to Ambrose Fenn last week. Remind Fenn about the ledger for the mill.",
     "Ambrose Fenn", "Remind Fenn"),
    ("Remind Fenn about the ledger. Email Fenn the minutes too.", "Remind Fenn", "Email Fenn"),
    ("Ambrose Fenn and Lettice Fenn signed the lease.", "Lettice Fenn", "Ambrose Fenn"),
])
def test_a_sentence_opener_with_a_known_surname_keeps_the_fallback(prompt, owner, other):
    assert core.extract_rare_names(prompt) == [(owner, owner), (other, other), ("Fenn", owner)]

    def words(name, context=""):
        return [_mem("fenn-row", matches=1)] if name == "Fenn" else []

    out = core.fused_recall(prompt, fetch=six, words=words)
    assert (out[-1]["id"], out[-1]["name"]) == ("fenn-row", "Fenn")


def test_repeating_the_same_full_name_still_allows_a_surname_lookup():
    looks = core.extract_rare_names("Ask Ambrose Fenn whether Ambrose Fenn's signature is genuine.")
    assert [term for term, _ in looks] == ["Ambrose Fenn", "Fenn"]


def test_a_surname_used_later_as_a_first_name_preserves_both_pairs():
    prompt = "Ambrose Fenn grew turnips. I asked Fenn Cole about the lease."
    assert set(core.extract_rare_names(prompt)) == {
        ("Ambrose Fenn", "Ambrose Fenn"), ("Fenn", "Ambrose Fenn"),
        ("Fenn Cole", "Fenn Cole"), ("Cole", "Fenn Cole"),
    }


@pytest.mark.parametrize("later", ["", " I asked Lettice to return.", " I asked Ambrose and Lettice to return."])
def test_later_first_names_do_not_change_which_opening_pair_gets_the_surname(later):
    prompt = "Ambrose Fenn signed the deed. Lettice Fenn objected." + later
    assert core.extract_rare_names(prompt) == [
        ("Ambrose Fenn", "Ambrose Fenn"), ("Lettice Fenn", "Lettice Fenn"), ("Fenn", "Ambrose Fenn")]


def test_a_common_word_and_a_far_row_bring_nothing():
    def words(name, context=""):
        if name == "Bramley":
            return [_mem("too-common", matches=core.NAME_RARE + 1, score=0.90)]
        if name == "Hartwell":
            return [_mem("too-far", matches=3, score=core.NAME_FLOOR - 0.01)]
        if name == "Oake":
            return [_mem("commoner-too-far", matches=12, score=core.NAME_FLOOR_COMMON - 0.01)]
        return []

    out = core.fused_recall("Ask Hartwell and Oake about Bramley grafts.", fetch=six, limit=5, words=words)
    assert [row["id"] for row in out] == ["vec0", "vec1", "vec2", "vec3", "vec4"]


def test_a_name_few_memories_hold_takes_the_place_before_a_commoner_one():
    def words(name, context=""):
        if name == "Oake":
            return [_mem("oake-common", matches=12, score=0.60)]
        if name == "Hartwell":
            return [_mem("hartwell-key", matches=2, score=0.33)]
        return []

    out = core.fused_recall("Compare Hartwell with Oake on the embankment.", fetch=six, limit=5, words=words)
    assert out[4]["id"] == "hartwell-key"
    assert out[4]["name"] == "Hartwell"


def test_a_row_both_found_moves_up_once_keeps_its_score_and_prints_the_name(prompt_hook):
    def words(name, context=""):
        return [_mem("vec1", matches=2, score=0.5)] if name == "Hartwell" else []

    out = core.fused_recall("Remember Hartwell and the blue clay.", fetch=six, limit=5, words=words)
    assert [row["id"] for row in out] == ["vec1", "vec0", "vec2", "vec3", "vec4"]
    assert out[0]["name"] == "Hartwell" and out[0]["score"] == 0.40
    printed = prompt_hook.head().format_results(out, [], log_ids=False)
    assert 'id=vec1 on="Hartwell"]' in printed.splitlines()[1]


def test_the_ranking_bonus_lifts_a_third_place_match_past_both_leaders():
    prompt = "Ask Hartwell about the blue clay."

    def fetch(fn, text):
        if text != prompt:
            return []
        return [_mem(mid) for mid in (("a", "b", "c") if fn == "fast" else ("b", "a"))]

    def words(name, context=""):
        return [_mem("c", matches=1)]

    # Both leaders have 1/61 + 1/62. The name's 1/61 plus c's 1/63 falls short without the bonus.
    assert [r["id"] for r in core.fused_recall(prompt, fetch=fetch)] == ["a", "b", "c"]
    assert [r["id"] for r in core.fused_recall(prompt, fetch=fetch, words=words)] == ["c", "a", "b"]


def test_two_names_alone_do_not_earn_the_bonus_for_an_ordinary_match():
    def fetch(fn, text):
        return [_mem("ordinary")] if fn == "fast" else []

    def words(name, context=""):
        return [_mem("both-names", matches=1, score=0.48)]

    # Three fast searches outweigh two name searches. A bonus on the second
    # name would put the row found only by names first.
    out = core.fused_recall("Compare Hartwell and Oake on the lease.", fetch=fetch, words=words)
    assert [row["id"] for row in out] == ["ordinary", "both-names"]


def test_a_lookup_that_raises_or_answers_junk_leaves_recall_as_it_was():
    notes = []

    def broken(name, context=""):
        if name == "Hartwell":
            raise RuntimeError("no")
        if name == "Oake":
            raise core.RecallUnavailable("slow")
        return [{"bad": "row"}, "not-a-row", {"id": "x", "matches": "many", "score": 0.9},
                {"id": "y", "matches": 1, "score": float("nan")}, {"id": "z", "matches": 0, "score": 0.9}]

    out = core.fused_recall("Ask Hartwell, Oake and Wren about it.", fetch=six, limit=5, words=broken,
                            log=notes.append)
    assert [row["id"] for row in out] == ["vec0", "vec1", "vec2", "vec3", "vec4"]
    assert core.fused_recall("Ask Hartwell about it.", fetch=six, limit=5, words="not callable") == out


def test_a_fault_in_the_name_half_is_said_and_costs_nothing_else(monkeypatch):
    notes = []

    def fault(*args, **kwargs):
        raise TypeError("a mistake in the code")

    monkeypatch.setattr(core, "extract_rare_names", fault)
    out = core.fused_recall("Ask Hartwell about it.", fetch=six, limit=5, log=notes.append,
                            words=lambda name, context="": [_mem("row", matches=1, score=0.9)])
    assert [row["id"] for row in out] == ["vec0", "vec1", "vec2", "vec3", "vec4"]
    assert notes == ["Name lookups error: TypeError"]


def test_when_every_lane_failed_no_name_is_looked_up():
    asked = []

    def fail(fn, text):
        raise core.RecallUnavailable("offline")

    with pytest.raises(core.RecallUnavailable):
        core.fused_recall("Ask Hartwell about it.", fetch=fail, limit=5,
                          words=lambda name, context="": asked.append(name) or [])
    assert asked == []


def test_past_the_deadline_no_name_is_looked_up():
    asked = []
    clock = {"late": False}

    def fetch(fn, text):
        return six(fn, text)

    def words(name, context=""):
        asked.append(name)
        return []

    deadline = time.monotonic() + 30
    assert core.fused_recall("Ask Hartwell about it.", fetch=fetch, words=words, deadline=deadline)
    assert asked
    del asked[:]

    def slow(fn, text):
        clock["late"] = True
        return six(fn, text)

    real = time.monotonic
    try:
        time.monotonic = lambda: real() + (60 if clock["late"] else 0)
        assert core.fused_recall("Ask Hartwell about it.", fetch=slow, words=words, deadline=real() + 30)
    finally:
        time.monotonic = real
    assert asked == []


def test_a_limit_of_two_or_more_reserves_the_last_place():
    def words(name, context=""):
        return [_mem("wren-row", matches=2, score=0.48)] if name == "Wren" else []

    prompt = "Remember Wren and the slip on the north face."
    assert [r["id"] for r in core.fused_recall(prompt, fetch=six, limit=3, words=words)] == ["vec0", "vec1", "wren-row"]
    assert [r["id"] for r in core.fused_recall(prompt, fetch=six, limit=2, words=words)] == ["vec0", "wren-row"]


def test_a_limit_of_one_skips_name_searches_when_ordinary_recall_has_a_winner():
    asked = []

    def words(name, context=""):
        asked.append(name)
        return [_mem("vec1", matches=2, score=0.48)]

    prompt = "Remember Wren and the slip on the north face."
    plain = core.fused_recall(prompt, fetch=six, limit=1)
    assert [row["id"] for row in plain] == ["vec0"]
    assert core.fused_recall(prompt, fetch=six, limit=1, words=words) == plain
    assert asked == []


@pytest.mark.parametrize("holders, similarity", [(12, 0.60), (2, 0.36)])
def test_a_limit_of_one_gives_an_empty_place_to_the_priority_name(holders, similarity):
    def words(name, context=""):
        if name == "Oake":
            return [_mem("aaa", matches=holders, score=similarity)]
        if name == "Hartwell":
            return [_mem("zzz", matches=2, score=0.50)]
        return []

    out = core.fused_recall("Compare Oake and Hartwell on the lease.", fetch=lambda *_: [], limit=1, words=words)
    assert [(row["id"], row["name"]) for row in out] == [("zzz", "Hartwell")]


def test_the_number_of_lookups_can_be_turned_down_or_off():
    asked = []

    def words(name, context=""):
        asked.append(name)
        return []

    prompt = "We asked Hartwell, Oake, Wren, Cole and Fenn about it."
    core.fused_recall(prompt, fetch=six, words=words, name_lookups=2)
    assert len(asked) == 2
    del asked[:]
    core.fused_recall(prompt, fetch=six, words=words, name_lookups=0)
    assert asked == []
    core.fused_recall(prompt, fetch=six, words=words, common_names=("Hartwell", "Oake", "Wren", "Cole", "Fenn"))
    assert asked == []


# --- the hook ----------------------------------------------------------------------------
#
# Only the transport is replaced below (recall_core._run_sql). The hook, fused_recall and
# word_rows call each other with their real signatures: a keyword one of them does not take
# would otherwise be caught by a broad `except` and read as "nothing found".

UUID = "5a1e0f6c-0000-4000-8000-00000000000{}"
MAIN = [{"id": UUID.format(k), "type": "semantic", "score": 0.6 - k / 100, "query_similarity": 0.5,
         "importance": 0.7, "content": f"The harbour board minute number {k}."} for k in range(1, 6)]
NAMED = {"id": UUID.format(9), "type": "episodic", "score": 0.44, "matches": 1, "importance": 0.8,
         "content": "A note about the mill race."}
LONG_NOTE = ("A note about the mill race and the sluice gate, which was rebuilt twice in ten years. " * 4
             + "The second time was when the miller Ambrose Fenn fell out with the water bailiff. "
             + "After that the eel traps below the weir were let to a man from the next parish. " * 3)
PROMPT = "I had a note from Ambrose Fenn about the eel traps below the weir today."


def stores(monkeypatch, named=NAMED):
    """Answer recall_core's SQL from canned rows; returns the (sql, kwargs) asked."""
    asked = []

    def run_sql(sql, **kwargs):
        asked.append((sql, kwargs))
        if "plainto_tsquery" in sql:
            return json.dumps(named) if named and "'Ambrose Fenn'" in sql else ""
        if "fast_recall(" in sql:
            return "\n".join(json.dumps(row) for row in MAIN)
        if "hybrid_recall(" in sql:
            return ""
        raise AssertionError("an unexpected statement: " + sql[:80])

    monkeypatch.setattr(core, "_run_sql", run_sql)
    monkeypatch.setattr(core, "full_contents", lambda ids, **kw: {NAMED["id"]: LONG_NOTE})
    return asked


def lookups(asked):
    return [(sql, kwargs) for sql, kwargs in asked if "plainto_tsquery" in sql]


def test_the_hook_looks_a_name_up_and_says_which_name_brought_the_memory(prompt_hook, monkeypatch):
    hook = prompt_hook.head()
    hook.input_data = {}
    asked = stores(monkeypatch)
    rows = hook.query_memories_vector(PROMPT, keywords=core.extract_keywords(PROMPT))
    assert [row["id"] for row in rows] == [row["id"] for row in MAIN[:4]] + [NAMED["id"]]
    assert rows[4]["name"] == "Ambrose Fenn"
    assert "Ambrose Fenn fell out with the water bailiff" in rows[4]["content"]     # the excerpt shows the name
    printed = hook.format_results(rows, [], log_ids=False)
    assert 'on="Ambrose Fenn"' in printed
    assert printed.splitlines()[0] == ("[SPONTANEOUS RECALL] on= marks a name or phrase lookup. "
                                      "Unmarked rows are for the whole message.")
    names = lookups(asked)
    assert names and all("ILIKE" not in sql for sql, _ in names)
    # Each lookup has its own short wait inside the one retrieval window.
    assert all(kwargs["timeout"] == core.NAME_SECONDS for _, kwargs in names)
    assert all(0 < kwargs["deadline"] - time.monotonic() <= 15 for _, kwargs in names)
    log = (prompt_hook.log_dir / "spontaneous-recall.log").read_text()
    assert "Names matched: 1" in log
    assert "Ambrose" not in log and "Fenn" not in log
    assert "error" not in log.lower() and "unavailable" not in log.lower()


def test_a_name_lookup_that_could_not_answer_is_logged_as_that_and_recall_stands(prompt_hook, monkeypatch):
    hook = prompt_hook.head()
    hook.input_data = {}
    asked = stores(monkeypatch)
    answer = core._run_sql

    def run_sql(sql, **kwargs):
        if "plainto_tsquery" in sql:
            asked.append((sql, kwargs))
            raise core.RecallUnavailable("Recall store request failed")
        return answer(sql, **kwargs)

    monkeypatch.setattr(core, "_run_sql", run_sql)
    rows = hook.query_memories_vector(PROMPT, keywords=core.extract_keywords(PROMPT))
    assert [row["id"] for row in rows] == [row["id"] for row in MAIN]
    log = (prompt_hook.log_dir / "spontaneous-recall.log").read_text()
    assert "Name lookup could not complete" in log
    assert "Recall store unavailable" not in log


def test_a_failed_content_fetch_restores_the_row_a_name_displaced(prompt_hook, monkeypatch):
    hook = prompt_hook.head()
    hook.input_data = {}
    stores(monkeypatch)

    def contents(ids, **kwargs):
        if NAMED["id"] in ids:
            raise core.RecallUnavailable("unavailable")
        return {}

    monkeypatch.setattr(core, "full_contents", contents)
    rows = hook.query_memories_vector(PROMPT)
    assert [row["id"] for row in rows] == [row["id"] for row in MAIN]
    assert "Full content fetch failed" in (prompt_hook.log_dir / "spontaneous-recall.log").read_text()


def test_the_whole_hook_prints_the_name(prompt_hook, monkeypatch):
    hook = prompt_hook.head()
    stores(monkeypatch)
    hook.__dict__.update(build_time_header=lambda sid, project, **kw: "[TIME] Thu 2026-12-24 12:00 CST",
                         search_episodic_memory=lambda query: [])
    out = prompt_hook.run(hook, {"hook_event_name": "UserPromptSubmit", "prompt": PROMPT,
                                 "cwd": str(prompt_hook.log_dir.parent), "session_id": "names-test-session",
                                 "transcript_path": ""})
    context = out["hookSpecificOutput"]["additionalContext"]
    assert 'on="Ambrose Fenn"' in context and "fell out with the water bailiff" in context
    assert "Store recall failed" not in out["systemMessage"]


@pytest.mark.parametrize("settings", [{"SILL_RECALL_NAME_LOOKUPS": "0"},
                                      {"SILL_RECALL_COMMON_NAMES": "ambrose, Fenn"}])
def test_settings_turn_the_lookup_off_or_name_a_common_name(prompt_hook, monkeypatch, settings):
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    hook = prompt_hook.head()
    hook.input_data = {}
    asked = stores(monkeypatch)
    rows = hook.query_memories_vector(PROMPT, keywords=core.extract_keywords(PROMPT))
    assert [row["id"] for row in rows] == [row["id"] for row in MAIN]
    assert lookups(asked) == []


def test_an_invalid_setting_is_the_default(prompt_hook, monkeypatch):
    monkeypatch.setenv("SILL_RECALL_NAME_LOOKUPS", "60")
    monkeypatch.setenv("SILL_RECALL_COMMON_NAMES", " , ")
    hook = prompt_hook.head()
    assert hook.NAME_LOOKUPS == core.SHORT_NAME_CALLS == 6
    assert hook.COMMON_NAMES == ()
