"""Behaviours of write recall's failure handling that no other test held."""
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

REAL_FUSION = core.fused_recall
HOOKS = Path(__file__).resolve().parents[2] / 'plugin/hooks'
TEXT = 'Cedar meadow survey records describe flowering trees and seasonal water retention. ' * 30
ROWS = [dict(id=str(UUID(int=i)), type='semantic', content=f'Synthetic cedar finding {i}', score=.0164,
             speaker='Inez', production='observation', source_store='fixture') for i in range(1, 8)]


@pytest.fixture
def callback(monkeypatch, capsys, tmp_path):
    monkeypatch.syspath_prepend(str(HOOKS))
    for name in tuple(os.environ):
        if name.startswith(('SILL_', 'CLAUDE_')):
            monkeypatch.delenv(name)
    monkeypatch.setenv('SILL_LOG_DIR', str(tmp_path))
    calls, exposed = [], []
    state = dict(fail=lambda sql: False, contents_fail=False)

    def transport(sql, **kwargs):
        calls.append(sql)
        if state['fail'](sql):
            raise core.RecallUnavailable('private reason')
        return json.dumps(ROWS[0])

    def contents(ids, **kwargs):
        if state['contents_fail']:
            raise core.RecallUnavailable('private reason')
        return {}

    monkeypatch.setattr(core, 'fused_recall', REAL_FUSION)
    monkeypatch.setattr(core, '_run_sql', transport)
    monkeypatch.setattr(core, 'full_contents', contents)
    monkeypatch.setattr(core, 'record_exposure', lambda ids, **kw: exposed.extend(ids))

    def run(payload):
        monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(payload)))
        try:
            runpy.run_path(str(HOOKS / 'write-recall.py'), run_name='__main__')
        except SystemExit as exc:
            assert exc.code in (0, None)
        out = capsys.readouterr()
        assert not out.err
        return json.loads(out.out)['hookSpecificOutput']['additionalContext'] if out.out.strip() else None

    return run, calls, state


def event(file_path='notes.md', session='session-A'):
    return dict(hook_event_name='PostToolUse', session_id=session, cwd='/tmp/synthetic',
                tool_name='Write', tool_input={'file_path': file_path, 'content': TEXT})


def test_one_failed_query_is_counted_as_one(callback):
    run, calls, state = callback
    first = []
    state['fail'] = lambda sql: 'fast_recall(' in sql and (first.append(sql) or len(first) == 1)
    text = run(event())
    assert len(calls) > 2
    assert f'[sill] Write recall incomplete: 1 of {len(calls)} queries failed' in text
    assert ROWS[0]['content'] in text


def test_failed_queries_are_still_counted_when_the_full_text_fails_too(callback):
    run, calls, state = callback
    state['fail'] = lambda sql: 'fast_recall(' in sql
    state['contents_fail'] = True
    text = run(event())
    assert f'{len(calls)//2} of {len(calls)} queries failed' in text
    assert '[sill] Full text could not be fetched; previews are shown.' in text and ROWS[0]['content'] in text


def test_a_clock_set_back_ends_the_pause(callback, monkeypatch):
    run, calls, state = callback
    now = [5000.]
    monkeypatch.setattr(time, 'time', lambda: now[0])
    state['fail'] = lambda sql: True
    assert 'unavailable' in run(event())
    calls.clear()
    now[0] = 4000.
    state['fail'] = lambda sql: False
    assert ROWS[0]['content'] in run(event())
    assert calls


def test_a_failed_search_leaves_no_lease_on_its_path(callback, tmp_path):
    import _recall_state
    run, calls, state = callback
    state['fail'] = lambda sql: True
    assert 'unavailable' in run(event())
    with _recall_state.locked('session-A') as (saved, _):
        assert saved['paths'] == {} and isinstance(saved['write_failed_at'], float)


@pytest.mark.parametrize('value', ['soon', None, [1], {'at': 1}])
def test_a_pause_time_that_is_not_a_number_does_not_stop_the_hook(callback, value):
    import _recall_state
    run, calls, state = callback
    with _recall_state.locked('session-A') as (saved, _):
        saved['write_failed_at'] = value
    assert ROWS[0]['content'] in run(event())
    with _recall_state.locked('session-A') as (saved, _):
        assert 'write_failed_at' not in saved


def test_a_state_file_from_before_the_pause_is_read_and_one_with_it_is_valid_for_the_old_reader(callback, tmp_path):
    import _recall_state
    from _harness import hook_session_path_key
    run, calls, state = callback
    path = tmp_path / f"recall-state-{hook_session_path_key('session-A')}.json"
    path.write_text(json.dumps({'paths': {}, 'shown': []}))        # as v0.3.1 wrote it
    state['fail'] = lambda sql: True
    assert 'unavailable' in run(event())
    saved = json.loads(path.read_text())
    # v0.3.1 requires only that 'paths' is an object and 'shown' a list.
    assert isinstance(saved['paths'], dict) and isinstance(saved['shown'], list)
    assert set(saved) == {'paths', 'shown', 'write_failed_at'}


def test_another_session_is_not_paused(callback):
    run, calls, state = callback
    state['fail'] = lambda sql: True
    assert 'unavailable' in run(event())
    calls.clear()
    assert run(event()) is None and not calls                      # this session waits
    state['fail'] = lambda sql: False
    assert ROWS[0]['content'] in run(event(session='session-B'))   # the other does not
    assert calls


def test_a_busy_state_file_at_the_end_releases_the_path(callback, monkeypatch):
    import _recall_state
    run, calls, state = callback
    real = _recall_state.finish_path

    def busy(*args, **kwargs):
        raise TimeoutError('recall state busy')

    monkeypatch.setattr(_recall_state, 'finish_path', busy)
    assert run(event()) is None and calls
    monkeypatch.setattr(_recall_state, 'finish_path', real)
    calls.clear()
    assert ROWS[0]['content'] in run(event())
    assert calls


def test_a_second_failure_starts_the_pause_again(callback, monkeypatch):
    run, calls, state = callback
    now = [500.]
    monkeypatch.setattr(time, 'time', lambda: now[0])
    state['fail'] = lambda sql: True
    assert 'unavailable' in run(event())
    now[0] += 120
    calls.clear()
    assert 'unavailable' in run(event()) and calls
    now[0] += 80                                   # 200 s after the first failure, 80 after the second
    calls.clear()
    assert run(event()) is None and not calls
    assert run(event('other.md')) is None and not calls
    now[0] += 40
    assert 'unavailable' in run(event()) and calls


@pytest.mark.parametrize("second_failed", [False, True])
def test_overlapping_writes_pause_until_two_minutes_after_the_last_failure(callback, monkeypatch, second_failed):
    from _recall_state import finish_path, reserve_path

    now = [500.]
    monkeypatch.setattr(time, 'time', lambda: now[0])
    a = reserve_path('session-A', '/a')
    b = reserve_path('session-A', '/b')
    finish_path('session-A', '/a', a, [], lambda rows: None, failed=True)
    now[0] += 10
    finish_path('session-A', '/b', b, [], lambda rows: None, failed=second_failed)
    resume = 630 if second_failed else 620
    assert reserve_path('session-A', '/a', now=resume-1) is None
    assert reserve_path('session-A', '/a', now=resume)


def test_a_failed_search_whose_lease_another_write_took_still_starts_the_pause(monkeypatch, tmp_path):
    import _recall_state as leases

    monkeypatch.setenv("SILL_LOG_DIR", str(tmp_path))
    now = [500.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    first = leases.reserve_path("session-A", "/work/notes.md")
    now[0] += leases.LEASE_SECONDS + 5          # the first write is still waiting on the store
    second = leases.reserve_path("session-A", "/work/notes.md")
    assert first and second and first != second
    said = []
    assert leases.finish_path("session-A", "/work/notes.md", first, [], said.append, failed=True) == []
    assert not said                                # the caller's own fallback says the notice
    now[0] += 1
    assert leases.reserve_path("session-A", "/work/other.md") is None
    now[0] += leases.RETRY_SECONDS
    assert leases.reserve_path("session-A", "/work/other.md")
