"""Lossless shared recall wire and fail-closed instance selection."""
import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

@pytest.fixture
def core():
    assert (Path(__file__).parents[1] / 'scripts/recall_core.py').is_file(), 'shared recall core missing'
    return importlib.import_module('scripts.recall_core')


def test_transport_preserves_content_and_metadata(core, monkeypatch):
    row = dict(id='00000000-0000-0000-0000-000000000001', type='semantic',
               content='line\nwith\ttab|||pipe "quote" 臺灣', score=0.0328,
               importance=.7, created_at='2020-01-01T00:00:00Z', source='vector\nsource',
               ref='path\nref', source_store=None, force='assertive', speaker='Inez\tA',
               production={'made': []}, minted_in={'session':'s|1'}, truncated=False)
    monkeypatch.delenv('SILL_INSTANCE_ENV_FILE', raising=False)
    monkeypatch.setattr(core.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(row)+'\n'))
    assert core.recall_rows('hybrid', 'test') == [row]


def test_full_contents_preserves_a_unicode_line_separator_beyond_the_preview(core, monkeypatch):
    ids = ['00000000-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000002']
    contents = {ids[0]: 'A parish minute.', ids[1]: 'a' * 501 + '\u2028The mill lease.'}
    wire = '\n'.join(json.dumps(dict(id=mid, content=body), ensure_ascii=False)
                     for mid, body in contents.items())
    monkeypatch.setattr(core, '_run_sql', lambda *a, **kw: wire + '\n')
    assert core.full_contents(ids) == contents


@pytest.mark.parametrize('wire', ['not json', '[]', '{"id": "x"}', '{"score":NaN}'])
def test_malformed_rows_raise(core, monkeypatch, wire):
    monkeypatch.setattr(core, '_run_sql', lambda *a, **k: wire)
    with pytest.raises(core.RecallUnavailable):
        core.recall_rows('fast', 'test')


def test_deep_metadata_makes_an_otherwise_valid_row_unreadable(core):
    nested = None
    for _ in range(64):
        nested = {"items": [nested]}
    row = dict(id="x", type="semantic", content="Survey records", score=0.5, production=nested)
    with pytest.raises(core.RecallUnavailable):
        core.parse_memory_rows(json.dumps(row))


def test_selected_invalid_never_falls_back(core, monkeypatch):
    monkeypatch.setenv('SILL_INSTANCE_ENV_FILE', 'relative.env')
    monkeypatch.setattr(core.subprocess, 'run', lambda *a, **k: pytest.fail('fallback attempted'))
    with pytest.raises(core.RecallUnavailable):
        core.recall_rows('hybrid', 'test')
    with pytest.raises(core.RecallUnavailable):
        core.full_contents(['00000000-0000-0000-0000-000000000001'])


def test_selected_target_excludes_ambient_coordinates(core, monkeypatch, tmp_path):
    selected = tmp_path / 'instance.env'
    selected.write_text('SILL_DB_DSN=postgresql://selected:secret@localhost:6543/fixture\n')
    monkeypatch.setenv('SILL_INSTANCE_ENV_FILE', str(selected))
    for key in ('PGHOST','PGDATABASE','SILL_DB_DSN','SILL_DB_CONTAINER','POSTGRES_HOST'):
        monkeypatch.setenv(key, 'stale-ambient')
    calls = []
    def run(cmd, **kwargs):
        calls.append((cmd,kwargs))
        return SimpleNamespace(returncode=0, stdout='')
    monkeypatch.setattr(core.subprocess,'run',run)
    assert core.recall_rows('fast','query') == []
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert 'docker' not in cmd and 'secret' not in ' '.join(cmd)
    assert json.loads(kwargs['input'])['dsn'] == 'postgresql://selected:secret@localhost:6543/fixture'
    assert not any(k.startswith(('PG','POSTGRES_','SILL_DB_')) for k in kwargs['env'])


def test_query_similarity_is_distinct_from_score(core, monkeypatch):
    sql = []
    monkeypatch.setattr(core, '_run_sql', lambda query, **kw: sql.append(query) or '')
    core.recall_rows('fast','query',fast_min_similarity=.4)
    assert "get_embedding('query', 'query')" in sql[0]
    assert 'query_similarity >= 0.4' in sql[0]
    assert 'fr.score >=' not in sql[0]
    assert 'round(fr.score::numeric, 4)' in sql[0]
    core.recall_rows('hybrid','query',fast_min_similarity=.9)
    assert 'query_similarity >=' not in sql[1]


def test_legacy_failure_and_typed_opt_in(core, monkeypatch):
    from scripts import recall_lib
    def fail(*args, **kwargs):
        raise core.RecallUnavailable('unavailable')
    monkeypatch.setattr(core,'fused_recall',fail)
    assert recall_lib.query_memories('query') == []
    with pytest.raises(core.RecallUnavailable):
        recall_lib.query_memories('query',raise_on_error=True)


@pytest.mark.parametrize("by_id", [False, True])
@pytest.mark.parametrize("fail", ["all", "fast", "hit", "other", "none"])
def test_recall_diagnostic_command(core, monkeypatch, capsys, tmp_path, by_id, fail):
    import runpy

    mid = "e2215358-604f-4774-a2b1-797cf8f5962b"
    calls = []

    def answer(sql, **kwargs):
        calls.append(sql)
        if fail == "all" or fail != "none" and "fast_recall(" in sql:
            raise core.RecallUnavailable("private failure")
        if fail in ("hit", "other"):
            return json.dumps(dict(id=mid if fail == "hit" else "1" + mid[1:], content="Use a brass ring.",
                                   type="semantic", score=.82, matches=5, importance=.7))
        return ""

    command = Path(__file__).parents[1] / "scripts/recall_lib.py"
    args = ["--memory-id", mid] if by_id else []
    monkeypatch.setattr(sys, "argv", [str(command), *args, "What size was the brass fitting?"])
    monkeypatch.setenv("SILL_INSTANCE_ENV_FILE", str(tmp_path / "studio.env"))
    monkeypatch.setattr(core, "_run_sql", answer)
    success = fail == "none" or (fail == "hit" and by_id)
    if success:
        runpy.run_path(str(command), run_name="__main__")
    else:
        with pytest.raises(SystemExit) as stop:
            runpy.run_path(str(command), run_name="__main__")
        assert stop.value.code == 1
    output = capsys.readouterr()
    if fail == "all":
        assert output.err.strip() == "Memory store search unavailable. Matches could not be confirmed."
        assert "Top 0" not in output.out and "found: False" not in output.out
    elif fail == "none":
        assert not output.err and "Top 0 results" in output.out
        assert ("found: False" in output.out) == by_id
    else:
        assert output.err.strip() == f"Search incomplete: {len(calls)//2} of {len(calls)} queries failed."
        assert "found: False" not in output.out
        assert ("Use a brass ring." in output.out) == (fail != "fast")
        assert ("Top 0 results" in output.out) == (fail == "fast")
        if by_id and fail == "hit":
            assert "Memory e2215358 found: True, rank: 1" in output.out
        elif by_id:
            assert "was not found by the queries that answered" in output.out
            assert "absence is not confirmed" in output.out


def test_the_diagnostic_counts_the_queries_that_failed_not_the_ones_that_answered(core, monkeypatch, capsys, tmp_path):
    import runpy

    mid = "e2215358-604f-4774-a2b1-797cf8f5962b"
    calls = []

    def answer(sql, **kwargs):
        calls.append(sql)
        if "fast_recall(" in sql and sum("fast_recall(" in seen for seen in calls) == 1:
            raise core.RecallUnavailable("private failure")
        return json.dumps(dict(id=mid, content="Use a brass ring.", type="semantic", score=.82, matches=5, importance=.7))

    command = Path(__file__).parents[1] / "scripts/recall_lib.py"
    monkeypatch.setattr(sys, "argv", [str(command), "What size was the brass fitting?"])
    monkeypatch.setenv("SILL_INSTANCE_ENV_FILE", str(tmp_path / "studio.env"))
    monkeypatch.setattr(core, "_run_sql", answer)
    with pytest.raises(SystemExit) as stop:
        runpy.run_path(str(command), run_name="__main__")
    output = capsys.readouterr()
    assert stop.value.code == 1 and len(calls) > 2
    assert output.err.strip() == f"Search incomplete: 1 of {len(calls)} queries failed."


def test_exposure_selected_failure_is_typed(core, monkeypatch):
    monkeypatch.setenv('SILL_INSTANCE_ENV_FILE','relative.env')
    monkeypatch.setattr(core.subprocess,'run',lambda *a,**kw: pytest.fail('fallback attempted'))
    with pytest.raises(core.RecallUnavailable):
        core.record_exposure(['00000000-0000-0000-0000-000000000001'])


def test_display_phases_share_absolute_deadline(monkeypatch):
    from scripts import recall_core as core
    import time
    import pytest
    past = time.monotonic() - 1
    mid = '00000000-0000-0000-0000-000000000001'
    with pytest.raises(core.RecallUnavailable):
        core.full_contents([mid], deadline=past)
    with pytest.raises(core.RecallUnavailable):
        core.record_exposure([mid], deadline=past)
    with pytest.raises(core.RecallUnavailable):
        core.fused_recall('Cedar meadow water', deadline=past)


def test_callback_deadline_bounds_every_production_child(core,monkeypatch):
    import time
    calls=[]
    monkeypatch.delenv('SILL_INSTANCE_ENV_FILE',raising=False)
    def transport(*a,**kw):
        calls.append(kw['timeout'])
        return SimpleNamespace(returncode=0,stdout='')
    monkeypatch.setattr(core.subprocess,'run',transport)
    deadline=time.monotonic()+.4
    assert core.fused_recall('Cedar meadow water survey',deadline=deadline) == []
    mid='00000000-0000-0000-0000-000000000001'
    assert core.full_contents([mid],deadline=deadline) == {}
    core.record_exposure([mid],deadline=deadline)
    assert len(calls)>2 and all(0<t<=.4 for t in calls)


def test_selected_child_row_array_mode_preserves_all_columns_and_nulls(core,monkeypatch):
    import asyncio
    import sys
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def transaction():
        yield
    class Connection:
        def transaction(self): return transaction()
        async def execute(self,*args): pass
        async def fetch(self,*args): return [('line\n|||臺灣','inserted',None)]
        async def close(self,**kw): pass
    async def connect(*args,**kw): return Connection()
    monkeypatch.setitem(sys.modules,'asyncpg',SimpleNamespace(connect=connect))
    output=asyncio.run(core._selected_query({'dsn':'unused','timeout':1,'sql':'SELECT fixture','row_arrays':True}))
    assert json.loads(output) == ['line\n|||臺灣','inserted',None]
