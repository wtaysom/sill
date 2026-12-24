"""Store recall failures remain visible while a prompt can continue."""

import json
import subprocess
from pathlib import Path

import pytest


def recall_host_timeout():
    template = Path(__file__).resolve().parents[2] / "plugin" / "codex.hooks.json.template"
    prompt_hooks = json.loads(template.read_text())["hooks"]["UserPromptSubmit"]
    return next(
        hook["timeout"] for group in prompt_hooks for hook in group["hooks"]
        if "spontaneous-recall.py" in hook["command"]
    )


@pytest.mark.parametrize("response", [
    pytest.param(subprocess.CompletedProcess([], 1, "", "private error detail"),
                 id="nonzero-exit"),
    pytest.param(FileNotFoundError("private error detail"), id="missing-executable"),
    pytest.param(subprocess.TimeoutExpired("docker", 15, stderr="private error detail"),
                 id="timeout"),
])
def test_store_failure_is_visible_in_quiet_mode(recall_hook, tmp_path, response):
    payload, _ = recall_hook(settings={"SILL_RECALL_QUIET": "1"}, store_response=response)
    visible = payload["systemMessage"]
    context = payload["hookSpecificOutput"]["additionalContext"]
    assert visible.startswith("[TIME]")
    assert "Store recall failed" in visible
    assert str(tmp_path / "spontaneous-recall.log") in visible
    assert "private error detail" not in visible
    assert "private error detail" not in context


@pytest.mark.parametrize("quiet", ["0", "1"])
def test_store_failure_preserves_episodic_results(recall_hook, quiet):
    snippet = "Surveyors measured cedar seedlings after the spring rain"
    payload, _ = recall_hook(
        settings={"SILL_RECALL_QUIET": quiet},
        store_response=subprocess.CompletedProcess([], 1, "", "private error detail"),
        episodes=f'1. [survey, 2026-10-01] - 90% match\n   "{snippet}"\n',
    )
    visible = payload["systemMessage"]
    assert "Store recall failed" in visible
    assert "recall returned nothing" not in visible
    assert (snippet in visible) is (quiet == "0")
    assert snippet in payload["hookSpecificOutput"]["additionalContext"]


def test_successful_empty_recall_shows_only_the_time_header(recall_hook):
    payload, calls = recall_hook(settings={"SILL_RECALL_QUIET": "1"})
    assert calls["store"] and calls["episodes"]
    assert payload["systemMessage"].startswith("[TIME]")
    assert len(payload["systemMessage"].splitlines()) == 1


def test_slow_store_and_archive_leave_time_to_report_the_warning(recall_hook):
    payload, calls = recall_hook(
        settings={"SILL_RECALL_QUIET": "1"},
        delays={"project": 4, "clock": 9, "store": 16, "episodes": 31},
    )
    assert calls["elapsed"] <= recall_host_timeout() - 5
    assert "Store recall failed" in payload["systemMessage"]


def test_slow_successful_archive_survives_a_store_timeout(recall_hook):
    snippet = "Surveyors measured cedar seedlings after the spring rain"
    payload, calls = recall_hook(
        settings={"SILL_RECALL_QUIET": "1"},
        episodes=f'1. [survey, 2026-10-01] - 90% match\n   "{snippet}"\n',
        delays={"project": 2, "clock": 7, "store": 16, "episodes": 15},
    )
    assert calls["elapsed"] <= recall_host_timeout() - 5
    assert "Store recall failed" in payload["systemMessage"]
    assert snippet in payload["hookSpecificOutput"]["additionalContext"]


def test_access_tracking_leaves_time_to_emit_both_sources(recall_hook):
    memory = "The cedar meadow has three survey plots"
    memory_row = json.dumps(dict(id="7e40b444-12ba-40a5-9215-cc1340bbbe25",type="semantic",score=.5,importance=.2,content=memory))
    snippet = "Surveyors measured cedar seedlings after the spring rain"
    payload, calls = recall_hook(
        store_response=subprocess.CompletedProcess([], 0, memory_row, ""),
        episodes=f'1. [survey, 2026-10-01] - 90% match\n   "{snippet}"\n',
        delays={"project": 2, "clock": 7, "store": 14, "episodes": 16, "access": 11},
    )
    assert calls["elapsed"] <= recall_host_timeout() - 5
    context = payload["hookSpecificOutput"]["additionalContext"]
    assert memory in context
    assert snippet in context


# --- a name or a quoted phrase looked up by itself ---------------------------------------
#
# These lookups are extras. They share the one retrieval window, so they never lengthen
# the hook's worst case, never turn an answered recall into a failed one, and never hide
# a failed one. Here the hook, fused_recall, word_rows and the transport are all real;
# only the child process is replaced (the `words` stage of the recall_hook fixture).

NAMED_PROMPT = 'Ambrose Fenn called it hedgerow arithmetic when the harbour ledgers were sold'
PHRASE_PROMPT = 'she called it "hedgerow arithmetic" when the harbour ledgers were sold'
HELD_ROW = json.dumps(dict(id="5a1e0f6c-0000-4000-8000-000000000009", type="episodic", score=.44, matches=1,
                           importance=.8, content="Ambrose Fenn kept the hedgerow arithmetic in the mill ledger"))


@pytest.mark.parametrize("prompt, store, left", [
    pytest.param(NAMED_PROMPT, 14, 1, id="name-one-second-left"),
    pytest.param(NAMED_PROMPT, 12, 3, id="name-three-seconds-left"),
    pytest.param(NAMED_PROMPT, 3, 4, id="name-its-own-limit"),
    pytest.param(PHRASE_PROMPT, 14, 1, id="phrase-one-second-left"),
    pytest.param(PHRASE_PROMPT, 12, 3, id="phrase-three-seconds-left"),
    pytest.param(PHRASE_PROMPT, 3, 4, id="phrase-its-own-limit"),
])
def test_slow_lookups_wait_only_what_the_retrieval_window_has_left(recall_hook, tmp_path, prompt, store, left):
    payload, calls = recall_hook(
        settings={"SILL_RECALL_QUIET": "1"}, prompt=prompt, word_rows=HELD_ROW,
        delays={"project": 2, "clock": 4, "store": store, "words": 5, "episodes": 31},
    )
    assert calls.get("words"), "a lookup was made"
    assert all(wait <= left + 1e-6 for wait in calls["words"])
    assert calls["elapsed"] <= recall_host_timeout() - 5
    # The store answered; a lookup that ran out of time is not a store failure.
    assert "Store recall failed" not in payload["systemMessage"]
    log = (tmp_path / "spontaneous-recall.log").read_text()
    assert "lookup could not complete" in log
    assert "Recall store unavailable" not in log


@pytest.mark.parametrize("response", [
    pytest.param(subprocess.CompletedProcess([], 1, "", "private error detail"), id="nonzero-exit"),
    pytest.param(subprocess.TimeoutExpired("docker", 15), id="timeout"),
])
def test_a_failed_store_is_still_reported_and_nothing_is_looked_up(recall_hook, response):
    payload, calls = recall_hook(settings={"SILL_RECALL_QUIET": "1"}, prompt=NAMED_PROMPT,
                                 store_response=response, word_rows=HELD_ROW)
    assert "Store recall failed" in payload["systemMessage"]
    assert calls["store"] and "words" not in calls


def test_a_hung_store_leaves_no_time_and_nothing_is_looked_up(recall_hook):
    payload, calls = recall_hook(
        settings={"SILL_RECALL_QUIET": "1"}, prompt=NAMED_PROMPT, word_rows=HELD_ROW,
        delays={"project": 4, "clock": 9, "store": 16, "words": 5, "episodes": 31},
    )
    assert "words" not in calls
    assert calls["elapsed"] <= recall_host_timeout() - 5
    assert "Store recall failed" in payload["systemMessage"]


def test_a_healthy_store_shows_what_the_name_brought(recall_hook, tmp_path):
    memory = json.dumps(dict(id="7e40b444-12ba-40a5-9215-cc1340bbbe25", type="semantic", score=.5,
                             importance=.2, content="The cedar meadow has three survey plots"))
    payload, calls = recall_hook(prompt=NAMED_PROMPT, word_rows=HELD_ROW,
                                 store_response=subprocess.CompletedProcess([], 0, memory, ""))
    context = payload["hookSpecificOutput"]["additionalContext"]
    assert "The cedar meadow has three survey plots" in context
    assert 'on="Ambrose Fenn"' in context and "kept the hedgerow arithmetic" in context
    assert len(calls["words"]) == 2                             # the pair, and the surname
    log = (tmp_path / "spontaneous-recall.log").read_text()
    assert "error" not in log.lower() and "could not complete" not in log


def test_a_healthy_store_shows_what_the_phrase_brought_after_recalls_own(recall_hook, tmp_path):
    memory = json.dumps(dict(id="7e40b444-12ba-40a5-9215-cc1340bbbe25", type="semantic", score=.5,
                             importance=.2, content="The cedar meadow has three survey plots"))
    payload, calls = recall_hook(prompt=PHRASE_PROMPT, word_rows=HELD_ROW,
                                 store_response=subprocess.CompletedProcess([], 0, memory, ""))
    context = payload["hookSpecificOutput"]["additionalContext"]
    assert context.index("The cedar meadow has three survey plots") < context.index("kept the hedgerow arithmetic")
    assert 'on="hedgerow arithmetic"' in context
    assert len(calls["words"]) == 1
    log = (tmp_path / "spontaneous-recall.log").read_text()
    assert "error" not in log.lower() and "could not complete" not in log


MANY_NAMES = "I asked Tobias Wren, Ambrose Fenn, Lettice Pym and Marguerite Oakes about the harbour ledgers"
MANY_PHRASES = ('whether "hedgerow arithmetic", "tide table sums", "harbour board minutes", "pattern book prices" '
                'or "vestry door keys" was the name for it')


def test_the_hooks_page_says_what_the_lookups_can_cost(recall_hook):
    """docs/hooks.md put the cost of a name or a phrase at "one more round of up to four
    database calls". Counted here through the real hook, on messages with more names and
    more phrases than are ever asked: six lookups for names, four for phrases, ten for a
    message with both. Names go recall_core.MAX_WORKERS at a time, and phrases after
    recall's own rows are back, and each lookup may wait recall_core.NAME_SECONDS: three
    waits, so twelve seconds on a store that is slow and still answers. The page is held
    to both numbers."""
    from scripts import recall_core as core

    made = [len(recall_hook(prompt=prompt)[1].get("words", []))
            for prompt in (MANY_NAMES, MANY_PHRASES, f"{MANY_NAMES}, and {MANY_PHRASES}")]
    assert made == [6, 4, 10]
    waits = -(-made[0] // core.MAX_WORKERS) + -(-made[1] // core.MAX_WORKERS)
    assert waits * core.NAME_SECONDS == 12
    page = Path(__file__).resolve().parents[2] / "docs" / "hooks.md"
    page = " ".join(page.read_text(encoding="utf-8").split())
    start, end = page.find("These lookups are extras."), page.find("The numbers above")
    assert 0 <= start < end, "the paragraphs on what the lookups cost have moved"
    cost = page[start:end]
    assert "one more round" not in cost
    assert "up to ten more database calls" in cost
    assert "up to twelve seconds" in cost
