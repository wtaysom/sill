"""Recall deadlines, lease expiry and separate outages."""
import io
import json
import os
import runpy
import sys
import time
from pathlib import Path
from uuid import UUID

import pytest
from scripts import recall_core as core

HOOKS = Path(__file__).resolve().parents[2] / 'plugin/hooks'
SHORT = 'Did Mira Kestrel label the "winter seed trays" before moving the planters?'
LONG = SHORT + "\n\n" + "\n\n".join(
    f"Plot {n} had basil, chives and dwarf tomatoes. How many weeks passed between sowing and planting? "
    "The gardeners measured soil moisture and counted the seedlings at dawn."
    for n in range(15))
TEXT = 'Cedar meadow survey records describe flowering trees and seasonal water retention. ' * 30
ROWS = [dict(id=str(UUID(int=i)), type='semantic', content=f'Synthetic cedar finding {i}', score=.0164)
        for i in range(1, 8)]


def test_passages_answered_late_with_nothing_leave_the_opening_unasked_and_say_so(prompt_hook, monkeypatch):
    """Every passage call answers, with nothing, and less than a second of the window is
    left. The opening of the message, its name and its quoted phrase are then never asked.
    A query never started for want of time is a failed query: the assistant must be told."""
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    hook, asked = prompt_hook.head(), []

    def late_and_empty(fn, query, limit=15, *, fast_min_similarity=.25, deadline=None):
        asked.append(fn)
        clock[0] = deadline - 0.5
        return []

    monkeypatch.setattr(core, "recall_rows", late_and_empty)
    monkeypatch.setattr(core, "word_rows", lambda *a, **k: pytest.fail("a lookup was started late"))
    hook.search_episodic_memory = lambda query: []
    out = prompt_hook.run(hook, dict(prompt=LONG, session_id="seed-test"))
    context = out["hookSpecificOutput"]["additionalContext"]
    log = hook.LOG_FILE.read_text()
    missed = len(core.fused_subqueries(LONG)) * 2
    assert missed > 0 and hook.queries.failed == missed
    assert hook.queries.asked == len(asked) + missed
    assert "Passage recall ran out of time" in log
    assert "[RECALL INCOMPLETE]" in context and "Store recall incomplete" in out["systemMessage"]


def test_late_passages_count_the_lanes_the_opening_would_have_used_with_the_previous_turn(
        prompt_hook, monkeypatch, tmp_path):
    """With a previous turn in the transcript the opening is asked with more
    queries. The count of queries never started is the count that would have run."""
    transcript = tmp_path / "session.jsonl"
    transcript.write_text("\n".join(json.dumps(entry) for entry in (
        dict(type="user", message=dict(content="Which bed did the fennel go in last spring?")),
        dict(type="assistant", message=dict(content="The fennel went into the long bed by the north wall.")))) + "\n")
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    hook, asked = prompt_hook.head(), []

    def late_and_empty(fn, query, limit=15, *, fast_min_similarity=.25, deadline=None):
        asked.append(fn)
        clock[0] = deadline - 0.5
        return []

    monkeypatch.setattr(core, "recall_rows", late_and_empty)
    hook.search_episodic_memory = lambda query: []
    out = prompt_hook.run(hook, dict(prompt=LONG, session_id="seed-test", transcript_path=str(transcript)))
    previous = core.previous_turn(str(transcript))
    with_previous = len(core.fused_subqueries(LONG, previous, hook.extract_keywords(LONG))) * 2
    assert previous and with_previous > len(core.fused_subqueries(LONG, "", hook.extract_keywords(LONG))) * 2
    assert hook.queries.failed == with_previous and hook.queries.asked == len(asked) + with_previous
    assert f"[RECALL INCOMPLETE] {with_previous} of this message's {len(asked) + with_previous} memory queries failed." \
        in out["hookSpecificOutput"]["additionalContext"]


@pytest.fixture
def callback(monkeypatch, capsys, tmp_path):
    monkeypatch.syspath_prepend(str(HOOKS))
    for name in tuple(os.environ):
        if name.startswith(('SILL_', 'CLAUDE_')):
            monkeypatch.delenv(name)
    monkeypatch.setenv('SILL_LOG_DIR', str(tmp_path))
    monkeypatch.setattr(core, 'full_contents', lambda ids, **kw: {})
    monkeypatch.setattr(core, 'record_exposure', lambda ids, **kw: None)

    def run(payload):
        monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(payload)))
        try:
            runpy.run_path(str(HOOKS / 'write-recall.py'), run_name='__main__')
        except SystemExit as exc:
            assert exc.code in (0, None)
        out = capsys.readouterr()
        assert not out.err
        return json.loads(out.out)['hookSpecificOutput']['additionalContext'] if out.out.strip() else None

    return run


def event(file_path='notes.md'):
    return dict(hook_event_name='PostToolUse', session_id='session-A', cwd='/tmp/synthetic',
                tool_name='Write', tool_input={'file_path': file_path, 'content': TEXT})


def test_an_outage_is_still_said_when_the_wall_clock_jumped_past_the_lease(callback, monkeypatch):
    """v0.3.1 said "unavailable" whatever had become of the lease. A machine that slept
    while the store was being asked wakes with the 35-second lease expired."""
    now = [500.]
    monkeypatch.setattr(time, 'time', lambda: now[0])

    def refused(*args, **kwargs):
        now[0] += 60
        raise core.RecallUnavailable('offline')

    monkeypatch.setattr(core, 'fused_recall', refused)
    said = callback(event())
    assert said and 'unavailable' in said, f'said: {said!r}'
    now[0] += 119
    assert callback(event()) is None
    now[0] += 1
    assert 'unavailable' in callback(event())


def test_a_partly_failed_search_that_outlived_its_lease_says_the_notice_and_shows_nothing(callback, monkeypatch, tmp_path):
    """v0.3.1 showed nothing once a lease had expired, because another write may have
    searched the path since. The failure is still said; the late rows are not shown or journalled."""
    now = [500.0]
    monkeypatch.setattr(time, "time", lambda: now[0])

    def half(text, **kwargs):
        tally = kwargs["tally"]
        tally.record()
        tally.record(core.RecallUnavailable("offline"))
        now[0] += 60
        return [dict(ROWS[0])]

    monkeypatch.setattr(core, "fused_recall", half)
    said = callback(event())
    assert said == ("[sill] Write recall incomplete: 1 of 2 queries failed. Write recall is paused for two minutes; "
                    "the path is searched again at a later write.")
    state = json.loads(next(tmp_path.glob("recall-state-*.json")).read_text())
    assert state["shown"] == [] and state["paths"] == {} and not list(tmp_path.glob("recall-sidecar-*.jsonl"))


def test_a_later_outage_is_said_after_a_notice_about_previews(callback, monkeypatch):
    """The full text could not be fetched once (said). Hours later, with no answered
    search between, the store refuses every query of a new path. That also needs a notice."""
    now = [500.]
    monkeypatch.setattr(time, 'time', lambda: now[0])
    monkeypatch.setattr(core, 'fused_recall', lambda *a, **k: [dict(ROWS[0])])

    def no_text(ids, **kwargs):
        raise core.RecallUnavailable('offline')

    monkeypatch.setattr(core, 'full_contents', no_text)
    first = callback(event())
    assert '[sill] Full text could not be fetched; previews are shown.' in first

    def refused(*args, **kwargs):
        raise core.RecallUnavailable('offline')

    monkeypatch.setattr(core, 'fused_recall', refused)
    now[0] += 5 * 3600
    later = callback(event('chapter-two.md'))
    assert later and 'unavailable' in later, f'five hours later, every query refused, said: {later!r}'


def test_a_notice_that_says_paused_is_followed_by_a_pause(callback, monkeypatch):
    import _recall_state

    real_locked, searches = _recall_state.locked, []

    def busy(*args, **kwargs):
        raise TimeoutError("another callback holds the lock")

    def refused(*args, **kwargs):
        searches.append(1)
        monkeypatch.setattr(_recall_state, "locked", busy)
        raise core.RecallUnavailable("offline")

    monkeypatch.setattr(core, "fused_recall", refused)
    said = callback(event())
    monkeypatch.setattr(_recall_state, "locked", real_locked)
    callback(event("chapter-two.md"))
    assert len(searches) == 2
    assert said == ("[sill] Write recall unavailable: the memory queries for this path failed, "
                    "so what you just wrote was not checked against stored memories.")
