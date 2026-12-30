"""The preview notice, the stopped batch and joined lines: behaviours no other test held."""
import asyncio
from unittest.mock import AsyncMock

import pytest

import sill_mcp_server as server
from scripts import recall_core as core
from test_checkpoint_queries import run_snapshot, store  # noqa: F401  (store is a fixture)
from test_recall_failures import PREVIEW_NOTE, Store, exercise


def no_text(ids, **kwargs):
    raise core.RecallUnavailable("no text")


@pytest.mark.parametrize("mode", ["rows", "alternate"])
def test_preview_notice_is_counted_whole_at_every_cap(prompt_hook, monkeypatch, mode):
    monkeypatch.setattr(core, "full_contents", no_text)
    shown_at = set()
    for cap in range(700, 3100, 40):
        context, person, _ = exercise(prompt_hook, monkeypatch, Store(mode), cap=cap)
        rows = context.count("id=")
        shown_at.add(rows)
        assert (PREVIEW_NOTE in context) == ("previews are shown" in person) == bool(rows), cap
        if rows:
            assert len(context.encode("utf-16-le")) // 2 <= cap, (cap, rows)
    assert {0, 1, 5} <= shown_at


def test_flag_for_a_failed_fetch_is_cleared_by_the_next_recall(prompt_hook, monkeypatch):
    hook = prompt_hook.head()
    hook.input_data = {}
    row = dict(id="00000000-0000-4000-8000-000000000041", content="The seed trays are on the south bench.",
               type="semantic", score=.8, importance=.6)
    monkeypatch.setattr(core, "fused_recall", lambda *a, **kw: [dict(row)])
    monkeypatch.setattr(core, "full_contents", no_text)
    assert hook.query_memories_vector("Where are the seed trays kept this week?")
    assert PREVIEW_NOTE in hook.store_note(True, True)[0]
    monkeypatch.setattr(core, "full_contents", lambda ids, **kw: {row["id"]: row["content"]})
    assert hook.query_memories_vector("Where are the seed trays kept this week?")
    assert hook.store_note(True, True) == ("", "")


def test_nameless_operation_in_a_batch_is_called_unknown():
    client = AsyncMock()
    client.hold.return_value = "saved"
    operations = [{"name": "hold", "arguments": {"content": "Pack the tripod."}},
                  {"arguments": {"content": "Fold the screen."}}]
    with pytest.raises(RuntimeError) as failure:
        asyncio.run(server._dispatch_tool(client, "batch", {"operations": operations}))
    assert str(failure.value) == ("operation 2 of 2 (<unknown>) failed after 1 earlier operation completed: "
                                  "operation.name must be a string")
    results = asyncio.run(server._dispatch_tool(
        client, "batch", {"operations": operations, "continue_on_error": True}))
    assert results[1] == {"name": "<unknown>", "error": "operation.name must be a string"}


def test_goal_and_decision_with_carriage_returns_stay_on_one_line(store, capsys):
    store.answers["FROM goals"] = [["Mount the lens.\r\n## Check the focus ring.\rThen cap it."]]
    store.answers["importance >= 0.7"] = [["Carry the grey case.\r- Leave the strap.\r\nLabel it.", "2026-12-28"]]
    path, status, warning = run_snapshot(capsys)
    assert status["status"] == "updated" and not warning
    text = path.read_bytes().decode()
    assert "\r" not in text
    assert "## Active Goals\n\n- Mount the lens. ## Check the focus ring. Then cap it.\n\n" in text
    assert "## Recent Decisions\n\n- [2026-12-28] Carry the grey case. - Leave the strap. Label it.\n" in text


def test_one_line_goal_and_decision_keep_their_own_spaces(store, capsys):
    store.answers["FROM goals"] = [["  Sort the filters by thread size "]]
    store.answers["importance >= 0.7"] = [[" Store the tripod upright. ", "2026-12-28"]]
    path, _, warning = run_snapshot(capsys)
    assert not warning
    text = path.read_text()
    assert "## Active Goals\n\n-   Sort the filters by thread size \n\n" in text
    assert "## Recent Decisions\n\n- [2026-12-28]  Store the tripod upright. \n" in text


def test_blank_line_inside_a_goal_or_decision_is_one_space_per_break(store, capsys):
    store.answers["FROM goals"] = [["Clean the sensor.\n\nThen test it."]]
    store.answers["importance >= 0.7"] = [["Buy the long cable.\n\nReturn the short one.", "2026-12-28"]]
    path, _, warning = run_snapshot(capsys)
    assert not warning
    text = path.read_text()
    assert "\n- Clean the sensor.  Then test it.\n" in text
    assert "\n- [2026-12-28] Buy the long cable.  Return the short one.\n" in text


def test_log_names_why_the_full_text_could_not_be_fetched(prompt_hook, monkeypatch):
    def refused(ids, **kwargs):
        raise core.RecallUnavailable("private fetch detail",
                                     diagnostic="psql: error: FATAL:  sorry, too many clients already")

    monkeypatch.setattr(core, "full_contents", refused)
    context, person, path = exercise(prompt_hook, monkeypatch, Store("rows"), "Which seedlings survived the heavy rain?")
    log = path.read_text()
    assert ("Full content fetch failed (RecallUnavailable: psql: error: FATAL: sorry, too many clients already). "
            "Using ordinary recall previews.") in log
    assert "too many clients" not in context + person
    assert "private fetch detail" not in context + person + log


def test_log_gives_the_class_alone_when_the_failure_has_no_first_line(prompt_hook, monkeypatch):
    monkeypatch.setattr(core, "full_contents", no_text)
    _, _, path = exercise(prompt_hook, monkeypatch, Store("rows"), "Which seedlings survived the heavy rain?")
    assert "Full content fetch failed (RecallUnavailable). Using ordinary recall previews." in path.read_text()
