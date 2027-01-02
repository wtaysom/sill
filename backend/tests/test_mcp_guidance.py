"""What the MCP server tells the model on the other end.

In a client without Sill's hooks, such as a desktop app or a hosted chat, the
initialize instructions and the tool descriptions are the only guidance the
model receives about when to recall, when to remember, and what `speaker`,
`force` and `production` mean. These tests keep that guidance present and in
step with what the store accepts.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import sill
import sill_mcp_server as server

BACKEND = Path(__file__).resolve().parents[1]


def _tool(name: str):
    return next(tool for tool in server._tools() if tool.name == name)


def test_instructions_cover_both_halves_of_the_loop():
    text = server.SERVER_INSTRUCTIONS
    assert "`recall`" in text and "`remember`" in text
    assert "speaker" in text and "production" in text
    # It rides in every session's context, so it stays short. It was 1,214
    # characters through v0.3.2 and is 1,927 now.
    assert len(text) < 2000


# The text as it was measured: five models from three makers, eighteen first
# messages, each asked twice, with these instructions and these descriptions
# in front of them and nothing telling them to use the memory. It was
# measured whole, against the wording before it; no sentence was measured
# alone. So the whole text is held here, in order. A change to it is not
# known to be harmless until it has been measured again.
MEASURED_INSTRUCTIONS = "\n\n".join((
    (
        "Sill is a long-term memory store shared by this person's sessions and clients. Unless Sill's"
        ' hooks are installed here, nothing from it reaches you unasked: you see what you look up, '
        'and the store keeps what you put in it.'
    ),
    (
        'Look things up with `recall` before relying on your impression of earlier work: when the '
        'person points at something prior ("we decided", "last time"), names a person or project of '
        'theirs you do not recognize, or when an earlier decision could change what you are about to '
        'do. At the start of a conversation you cannot tell whether one could, so before the first '
        "piece of work on the person's own material (their writing, plans, household, code), look "
        'once, with a query that names the subject and the kind of work, unless memories that bear on'
        ' it already came with their message: a preference or a constraint you would not think to ask'
        ' about is what the store is for. A question that is complete by itself (a fact, a '
        'conversion, a definition) needs no lookup. Treat what comes back as a pointer. A recalled '
        'claim about the world or code is worth checking against the source it names; a recorded '
        'decision, preference or promise is itself the record.'
    ),
    (
        'Store with `remember` when asked, and when something is settled that a later session will '
        'need: a decision and what would change it, a correction once you have checked it, a standing'
        ' preference, a quotation with where it came from. Store it in the turn where it is settled; '
        'the conversation may end there. If they also ask what was decided before, look before you '
        'store. Write for a reader who has none of this conversation, and lead with the point: a '
        "preview shows only the opening. Set `speaker` to whoever said it; for the person's own "
        'words, their name if you know it, otherwise `user`. Leave `production` out unless you know '
        'who did the work. Keep credentials and long transcript text out. Say a memory was stored '
        'only after the tool returns its id.'
    ),
))
MEASURED_RECALL_OPENING = (
    "Look here before the first piece of work on the person's own material in a conversation, unless "
    'memories that bear on it already came with their message, and when they point at something '
    'earlier or name a person or a project of theirs that you do not recognize. A question complete '
    'by itself needs no lookup. '
)
MEASURED_REMEMBER_SENTENCE = (
    'Store what a later session will need (a decision, a checked correction, a standing preference) '
    'in the turn where it is settled, and keep credentials and long transcript text out. '
)


def test_instructions_are_the_measured_text():
    assert server.SERVER_INSTRUCTIONS == MEASURED_INSTRUCTIONS


def test_the_speaker_field_has_a_name_to_fall_back_on():
    # An assistant in a new chat does not know the person's name. Left to
    # itself it writes "user" in one chat and "User" in the next, and
    # `speakers` then lists two.
    speaker = _tool("remember").inputSchema["properties"]["speaker"]["description"]
    assert "the person's name for their words (`user` if you do not know it)" in speaker
    assert "this instance's name for its own conclusions (`instance` if it has none)" in speaker


def test_the_two_everyday_tools_say_when_to_use_them_and_what_to_keep_out():
    # A client may not pass the server's instructions on. The tool
    # descriptions are then all the guidance the assistant has, so each
    # carries its own limits.
    assert _tool("recall").description.startswith(MEASURED_RECALL_OPENING)
    assert _tool("remember").description.startswith(
        "Store one memory (embedding generated in the database). " + MEASURED_REMEMBER_SENTENCE)
    for name in ("remember_batch", "remember_batch_raw"):
        assert "Keep credentials and long transcript text out." in _tool(name).description


def test_instructions_reach_the_initialize_options():
    models = pytest.importorskip("mcp.server.models")
    types = pytest.importorskip("mcp.types")
    options = server._initialization_options(
        models.InitializationOptions,
        server_name="sill",
        server_version="0",
        capabilities=types.ServerCapabilities(tools=types.ToolsCapability()),
    )
    if "instructions" not in models.InitializationOptions.model_fields:
        pytest.skip("this MCP SDK predates initialize instructions")
    assert options.instructions == server.SERVER_INSTRUCTIONS


def test_an_sdk_without_instructions_still_gets_valid_options():
    class OldOptions:
        model_fields = {"server_name": None, "server_version": None, "capabilities": None}

        def __init__(self, **kwargs):
            self.kwargs = kwargs

    options = server._initialization_options(OldOptions, server_name="sill")
    assert options.kwargs == {"server_name": "sill"}


def test_remember_says_what_speaker_and_production_are():
    description = _tool("remember").description
    assert "speaker" in description and "production" in description
    assert "never evidence" in description
    assert "restatement" in description


def test_recall_says_results_are_pointers():
    description = _tool("recall").description
    assert "speaker" in description and "production" in description
    assert "pointer" in description


def test_force_enum_matches_the_mint_path_and_the_schema():
    force = _tool("remember").inputSchema["properties"]["force"]
    offered = {value for value in force["enum"] if value is not None}
    assert None in force["enum"]
    assert offered == set(sill.VALID_FORCES)

    migration = (BACKEND / "migrations" / "001_speech_act_force_speaker.sql").read_text()
    check = re.search(r"force IN\s*\(([^)]*)\)", migration)
    assert check, "the force CHECK constraint moved; update this test's source of truth"
    assert offered == set(re.findall(r"'([a-z]+)'", check.group(1)))
    for value in offered:
        assert value in force["description"]


def test_the_production_example_is_one_the_store_accepts():
    import json

    import provenance

    provenance.validate(server.PRODUCTION_EXAMPLE)
    description = _tool("remember").inputSchema["properties"]["production"]["description"]
    assert json.dumps(server.PRODUCTION_EXAMPLE, separators=(",", ":")) in description


def test_the_compact_form_is_refused_without_a_session_as_described():
    import provenance

    with pytest.raises(provenance.ProvenanceError):
        provenance.production_from_value(
            "Inez: ran the timing experiment [stated]",
            session=None, as_=None, when="2026-11-13T00:00:00Z",
        )
    description = _tool("remember").inputSchema["properties"]["production"]["description"]
    assert "refused" in description


def test_batch_items_carry_the_same_attribution_fields():
    single = _tool("remember").inputSchema["properties"]
    item = _tool("remember_batch").inputSchema["properties"]["memories"]["items"]["properties"]
    for name in ("force", "speaker", "production"):
        assert item[name] == single[name]
