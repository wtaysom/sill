"""Store recall failures remain visible while a prompt can continue."""

import json
import re
import subprocess
import threading
from pathlib import Path

import pytest


def printed_answer(snippet):
    """One result in the shape the episodic-memory plugin prints its answer in."""
    return ("Found 1 relevant conversation:\n\n"
            f'1. [survey, 2026-10-01] - 90% match\n   "{snippet}"\n'
            "   Lines 3-4 in /home/inez/.config/superpowers/conversation-archive/survey/"
            "4d2c9b7e-6a1f-4e3d-8c5b-0a9f8e7d6c5b.jsonl (1.2KB, 6 lines)\n\n")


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
        episodes=printed_answer(snippet),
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
        episodes=printed_answer(snippet),
        # slow, and inside the ten seconds the conversation search is allowed
        delays={"project": 2, "clock": 7, "store": 16, "episodes": 9},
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
        episodes=printed_answer(snippet),
        delays={"project": 2, "clock": 7, "store": 14, "episodes": 9, "access": 11},
    )
    assert calls["elapsed"] <= recall_host_timeout() - 5
    context = payload["hookSpecificOutput"]["additionalContext"]
    assert memory in context
    assert snippet in context


# --- a name or a quoted phrase looked up by itself ---------------------------------------
#
# The recall_hook fixture supplies ordinary results and replaces the child processes
# for lookups, the full content fetch and exposure accounting. Its simulated clock
# adds waits across threads. The schedule test below uses real threads instead.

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
    # Ordinary queries answered. A late lookup makes recall incomplete.
    assert "Store recall incomplete" in payload["systemMessage"]
    assert "Store recall failed" not in payload["systemMessage"]
    log = (tmp_path / "spontaneous-recall.log").read_text()
    assert "lookup could not complete" in log
    assert "Recall queries failed" not in log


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


@pytest.mark.parametrize("prompt, keywords", [
    ("What about Ambrose Fenn?", ["Ambrose", "Fenn"]),
    ('What about "hedgerow arithmetic"?', ["hedgerow", "arithmetic"]),
])
def test_two_keywords_are_logged_but_do_not_trigger_either_lookup(recall_hook, tmp_path, prompt, keywords):
    payload, calls = recall_hook(prompt=prompt, word_rows=HELD_ROW)
    log = (tmp_path / "spontaneous-recall.log").read_text()
    assert f"Keywords (2): {keywords}" in log
    assert "only 2 topical keywords" in log
    assert not calls["store"] and "words" not in calls
    assert "SPONTANEOUS RECALL" not in payload["hookSpecificOutput"]["additionalContext"]


def test_six_name_searches_run_four_at_a_time_then_four_phrases(prompt_hook, monkeypatch):
    """Hold each group at the transport until all its workers arrive. This checks
    concurrency and timeouts without sleeping through twelve seconds of searches."""
    from scripts import recall_core as core

    hook = prompt_hook.head()
    hook.input_data = {}
    lock = threading.Lock()
    calls = []
    first, rest, phrases = [threading.Barrier(size, timeout=3) for size in (4, 2, 4)]
    name_workers = set()

    def transport(sql, **kwargs):
        if "plainto_tsquery" not in sql:
            return ""
        kind = "phrase" if "ILIKE" in sql else "name"
        with lock:
            if kind == "name":
                name_workers.add(threading.get_ident())
                group = first if len(calls) < 4 else rest
            else:
                group = phrases
            calls.append((kind, kwargs["timeout"]))
        group.wait()
        return HELD_ROW

    monkeypatch.setattr(core, "_run_sql", transport)
    rows = hook.query_memories_vector(f"{MANY_NAMES}, and {MANY_PHRASES}")
    assert calls == [("name", 4)] * 6 + [("phrase", 4)] * 4
    assert len(name_workers) == 4
    assert not any(group.broken for group in (first, rest, phrases))
    assert [row["id"] for row in rows] == [json.loads(HELD_ROW)["id"]]


def test_an_extra_match_can_add_a_content_fetch_and_an_exposure_update(recall_hook):
    prompt = f"{MANY_NAMES}, and {MANY_PHRASES}"
    delays = {"contents": 14, "access": 11}
    _, off = recall_hook(prompt=prompt, delays=delays, word_rows=HELD_ROW,
                         settings={"SILL_RECALL_NAME_LOOKUPS": "0", "SILL_RECALL_QUOTED_LOOKUPS": "0"})
    assert "words" not in off and "contents" not in off and "access" not in off
    payload, calls = recall_hook(prompt=prompt, delays=delays, word_rows=HELD_ROW)
    assert len(calls["words"]) == 10
    assert calls["contents"] == [15] and calls["access"] == [10]
    assert calls["elapsed"] == 24
    assert "kept the hedgerow arithmetic" in payload["hookSpecificOutput"]["additionalContext"]


def test_the_hooks_page_says_what_the_lookups_can_cost():
    page = Path(__file__).resolve().parents[2] / "docs" / "hooks.md"
    _, heading, section = page.read_text(encoding="utf-8").partition("**Cost.**")
    assert heading
    cost = " ".join(section.partition("\n**")[0].split())
    assert re.search(r"\b10 (?:additional |extra )?(?:searches|lookups)\b", cost)
    assert re.search(r"\bfour at a time\b", cost)
    assert re.search(r"\b12 seconds\b", cost)
    assert re.search(r"\b15[- ]second retrieval budget\b", cost)
    assert re.search(r"\bup to 15 seconds\b", cost)
    assert re.search(r"\bup to 10 seconds\b", cost)
    assert f"{recall_host_timeout()}-second" in cost
