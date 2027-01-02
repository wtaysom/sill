"""
MCP server exposing CognitiveMemory (Postgres-first brain) tools.

This is intentionally thin: the database owns state and logic.

Install with:
  pip install -e .

Run:
  python -m sill_mcp_server
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from enum import Enum
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
from dotenv import load_dotenv

from cognitive_memory_api import (
    CognitiveMemory,
    GoalPriority,
    IdRefused,
    Memory,
    MemoryInput,
    MemoryType,
    RecallIdRefused,
    RelationshipInput,
    RelationshipType,
    archived_advice,
    archived_refusal,
    prefix_bounds,
    shown_argument,
    whole_uuid,
)
from instance_config import InstanceConfigError, instance_dsn, load_instance_env, validate_dsn

# Sent to the client at initialize. In a client without Sill's hooks (the
# desktop apps, a hosted chat) this and the tool descriptions are everything
# the model on the other end is told about when to use memory, so they say it.
SERVER_INSTRUCTIONS = """\
Sill is a long-term memory store shared by this person's sessions and clients. \
Unless Sill's hooks are installed here, nothing from it reaches you unasked: \
you see what you look up, and the store keeps what you put in it.

Look things up with `recall` before relying on your impression of earlier \
work: when the person points at something prior ("we decided", "last time"), \
names a person or project of theirs you do not recognize, or when an earlier \
decision could change what you are about to do. At the start of a conversation \
you cannot tell whether one could, so before the first piece of work on the \
person's own material (their writing, plans, household, code), look once, with \
a query that names the subject and the kind of work, unless memories that bear \
on it already came with their message: a preference or a constraint you would \
not think to ask about is what the store is for. A question that is complete \
by itself (a fact, a conversion, a definition) needs no lookup. Treat what \
comes back as a pointer. A recalled claim about the world or code is worth \
checking against the source it names; a recorded decision, preference or \
promise is itself the record.

Store with `remember` when asked, and when something is settled that a later \
session will need: a decision and what would change it, a correction once you \
have checked it, a standing preference, a quotation with where it came from. \
Store it in the turn where it is settled; the conversation may end there. If \
they also ask what was decided before, look before you store. Write for a \
reader who has none of this conversation, and lead with the point: a preview \
shows only the opening. Set `speaker` to whoever said it; for the person's own \
words, their name if you know it, otherwise `user`. Leave `production` out \
unless you know who did the work. Keep credentials and long transcript text \
out. Say a memory was stored only after the tool returns its id.\
"""

VALID_FORCES = ("assertive", "commissive", "declaration", "directive", "expressive")

# The smallest declaration a client with no session can make. It is quoted in
# the `production` description, and a test validates it against provenance.py.
PRODUCTION_EXAMPLE = {"made": [{
    "kind": "person", "who": "Inez", "work": "ran the timing experiment", "at": [],
    "declared": {"by": None, "when": "2026-11-13T00:00:00Z", "basis": "stated"},
}]}


def _initialization_options(options_cls: Any, **kwargs: Any) -> Any:
    """Build the initialize options, with instructions where the SDK takes them.

    `mcp>=1.0.0` is supported and its early releases have no `instructions`
    field, so pass it only to an options class that declares one.
    """
    if "instructions" in getattr(options_cls, "model_fields", {}):
        kwargs["instructions"] = SERVER_INSTRUCTIONS
    return options_cls(**kwargs)


def _exception_words(exc: Exception) -> str:
    # asyncpg's formatter reads args[0] even when there is no message.
    if isinstance(exc, asyncpg.PostgresError) and not exc.args:
        return type(exc).__name__
    words = str(exc).strip()
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) and not words:
        return "TimeoutError (the call waited and got no answer)"
    return words or type(exc).__name__


def _error_words(exc: Exception) -> str:
    words = _exception_words(exc)
    if isinstance(exc, (asyncpg.TooManyConnectionsError, asyncpg.CannotConnectNowError,
                        asyncpg.ConnectionRejectionError, asyncpg.InvalidAuthorizationSpecificationError,
                        asyncpg.InvalidCatalogNameError)):
        return "the memory store refused the connection: " + words
    if isinstance(exc, (asyncpg.ClientCannotConnectError, ConnectionRefusedError, socket.gaierror)) or (
            isinstance(exc, OSError) and "Connect call failed" in words):
        return "the memory store could not be reached: " + words
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) and not str(exc).strip():
        return "the memory store did not answer: " + words
    if isinstance(exc, (asyncpg.PostgresConnectionError, ConnectionError,
                        asyncpg.AdminShutdownError, asyncpg.CrashShutdownError)):
        # The store may already have applied the statement.
        return "the connection to the memory store was lost: " + words
    return words


def _print_err(msg: str) -> None:
    sys.stderr.write(msg + "\n")


def _env_dsn() -> str:
    db_host = os.getenv("POSTGRES_HOST", "localhost")
    db_port = os.getenv("POSTGRES_PORT", "5432")
    db_name = os.getenv("POSTGRES_DB", "sill")
    db_user = os.getenv("POSTGRES_USER", "sill")
    db_password = os.getenv("POSTGRES_PASSWORD", "sill_password")
    return f"postgresql://{db_user}:{db_password}@{db_host}:{db_port}/{db_name}"


def _jsonable(obj: Any) -> Any:
    if obj is None:
        return None
    if isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, (UUID, datetime, date)):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    if is_dataclass(obj):
        return {k: _jsonable(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_jsonable(v) for v in obj]
    return str(obj)


def _tool(name: str, description: str, schema: dict[str, Any]):
    # Tool class is provided by MCP; imported lazily in main().
    from mcp.types import Tool

    return Tool(name=name, description=description, inputSchema=schema)


def _require(args: dict[str, Any], key: str, tool: str) -> Any:
    if key not in args:
        raise ValueError(f"Missing required argument '{key}' for tool '{tool}'")
    return args[key]


# Said to a caller who gave a short id to a tool that changes or links a memory.
FULL_ID_ADVICE = ("recall_by_id takes the short id a recall block prints: it returns the memory with its full id, "
                  "says which archived memory the id names, lists up to four memories that share it, or says "
                  "that no memory has it.")


def _whole_id(args: dict[str, Any], key: str, tool: str, *, memory: bool = True, item: str = "") -> UUID:
    """An id for a tool that takes whole ids only.

    Read strictly, as the fetch tools read one: UUID() reads some mistyped
    ids as other ids, and most of these tools change what they are pointed
    at. `memory` is False for an id that is not a memory's (a goal's, a
    worldview row's), which recall_by_id cannot look up. `item` says where
    in a list the id stands.
    """
    if key not in args:
        raise ValueError(f"Missing required argument '{key}'{item} for tool '{tool}'")
    value = args[key]
    whole = whole_uuid(value.strip()) if isinstance(value, str) else None
    if whole is None:
        said = f"{tool} needs a full UUID in '{key}'{item} and got {shown_argument(value)}."
        raise IdRefused(f"{said} {FULL_ID_ADVICE}" if memory else said)
    return whole


async def _fetch_batch(client: CognitiveMemory, memory_ids: list[Any]) -> list[Memory]:
    """The memories a batch names, or one refusal that names every id it refuses.

    The ids are resolved one after another, so a batch never holds more than
    one connection. A store that cannot answer raises its own error at once.

    A short id is asked about once in a call, however often it is given and
    however it is spelled, so that one call cannot say two things about it;
    it is counted in each place it stands. What the store is asked is the
    range of ids that can start with its digits, and that range is what the
    answer is remembered by: it is the same whatever the case of the digits,
    the space around them and the dashes among them. Only what is asked of
    the store is remembered. A whole id is read without a question, and what
    is not an id is refused in each place as it was given there.

    When every id resolves, one statement reads them all whatever their
    state. Which of them are archived, and which rows are returned and
    counted as used, are then true of the store at one moment: a memory
    archived while the call runs is refused as archived or is returned, and
    is never left out without a word. If one of them is archived the batch
    is refused: the server has read the rows by then, and it returns none of
    them and counts no use. A whole id that no memory has is not refused: it
    is left out of the answer.

    When an id has already been refused, nothing will be returned, so the
    memories are not read: the store is asked only which of the others are
    archived, so that the refusal names those too.

    A refusal that names an archived memory ends with the advice of the
    client that was asked, which is this server's own.
    """
    outcome: list[UUID | RecallIdRefused] = []
    answers: dict[tuple[UUID, UUID], UUID | RecallIdRefused] = {}
    for memory_id in memory_ids:
        # None for a whole id and for what is not an id: neither is asked about, so neither is remembered.
        asked = prefix_bounds(memory_id.strip()) if isinstance(memory_id, str) else None
        if asked in answers:
            outcome.append(answers[asked])
            continue
        try:
            one: UUID | RecallIdRefused = await client.resolve_recall_id(memory_id)
        except RecallIdRefused as exc:
            one = exc
        if asked is not None:
            answers[asked] = one
        outcome.append(one)
    resolved = [one for one in outcome if isinstance(one, UUID)]
    memories: list[Memory] = []
    archived: set[UUID] = set()
    if len(resolved) == len(outcome):
        memories, archived = await client.recall_batch_unless_archived(resolved)
    elif resolved:
        archived = await client.archived_among(resolved)
    advice = client.archived_advice
    outcome = [archived_refusal(one, advice) if one in archived else one for one in outcome]
    refused = [one for one in outcome if isinstance(one, RecallIdRefused)]
    if len(refused) == 1 and len(memory_ids) == 1:
        raise refused[0]
    if len(refused) == 1:
        raise RecallIdRefused(f"Nothing is returned: 1 of the {len(memory_ids)} ids was refused. {refused[0].facts}",
                              archived=refused[0].archived, advice=advice)
    if refused:
        lines = [f"Nothing is returned: {len(refused)} of the {len(memory_ids)} ids were refused."]
        lines += [f"- {exc.facts}" for exc in refused]
        if any(exc.archived for exc in refused):
            lines.append(advice)
        raise IdRefused("\n".join(lines))
    return memories


from session_identity import mint_context


def _stage_callable():
    """One policy for discovery and direct dispatch; no optional providers by default."""
    if os.environ.get("SILL_ENABLE_STAGE") != "1":
        raise ValueError("stage is disabled; set SILL_ENABLE_STAGE=1 to opt into Chorus file writes and external models")
    try:
        from chorus.stage import run_beat
    except ImportError as exc:
        raise ValueError("stage requires optional Chorus and its provider dependencies; install them separately or unset SILL_ENABLE_STAGE") from exc
    if not callable(run_beat):
        raise ValueError("optional Chorus must provide callable chorus.stage.run_beat")
    return run_beat


async def _dispatch_tool(client: CognitiveMemory, name: str, args: dict[str, Any]) -> Any:
    if name == "hydrate":
        query = _require(args, "query", name)
        return await client.hydrate(
            query,
            memory_limit=int(args.get("memory_limit", 10)),
            include_partial=bool(args.get("include_partial", True)),
            include_identity=bool(args.get("include_identity", True)),
            include_worldview=bool(args.get("include_worldview", True)),
            include_emotional_state=bool(args.get("include_emotional_state", True)),
            include_goals=bool(args.get("include_goals", False)),
            include_drives=bool(args.get("include_drives", True)),
        )

    if name == "hydrate_batch":
        queries = _require(args, "queries", name)
        if not isinstance(queries, list):
            raise ValueError("queries must be an array of strings")
        return await client.hydrate_batch(
            queries,
            memory_limit=int(args.get("memory_limit", 10)),
            include_partial=bool(args.get("include_partial", True)),
            include_identity=bool(args.get("include_identity", True)),
            include_worldview=bool(args.get("include_worldview", True)),
            include_emotional_state=bool(args.get("include_emotional_state", True)),
            include_goals=bool(args.get("include_goals", False)),
            include_drives=bool(args.get("include_drives", True)),
        )

    if name == "recall":
        query = _require(args, "query", name)
        limit = int(args.get("limit", 10))
        include_partial = bool(args.get("include_partial", True))

        memory_types = args.get("memory_types")
        parsed_types: list[MemoryType] | None = None
        if memory_types is not None:
            if not isinstance(memory_types, list):
                raise ValueError("memory_types must be an array of strings")
            parsed_types = [MemoryType(t) for t in memory_types]

        return await client.recall(
            query,
            limit=limit,
            memory_types=parsed_types,
            min_importance=float(args.get("min_importance", 0.0)),
            include_partial=include_partial,
            speaker=args.get("speaker"),
        )

    if name == "speakers":
        return await client.speakers(min_count=int(args.get("min_count", 1)), limit=int(args.get("limit", 100)))

    if name == "recall_by_id":
        memory_id = await client.resolve_recall_id(_require(args, "memory_id", name))
        memory = await client.recall_by_id(memory_id)
        if memory is None:
            # null is the answer for an id no memory has, and for nothing else.
            state = await client.memory_state(memory_id)
            if state == "archived":
                raise archived_refusal(memory_id, client.archived_advice)
            if state == "active":
                # Un-archived between the two questions, as reopening a goal restores its commitments.
                memory = await client.recall_by_id(memory_id)
                if memory is None:
                    raise RuntimeError(f"Memory {memory_id} changed while it was being read. Try again.")
        return memory

    if name == "recall_recent":
        limit = int(args.get("limit", 10))
        memory_type = args.get("memory_type")
        mt: MemoryType | None = MemoryType(memory_type) if memory_type else None
        return await client.recall_recent(limit=limit, memory_type=mt)

    if name == "recall_preview":
        query = _require(args, "query", name)
        limit = int(args.get("limit", 10))
        preview_length = int(args.get("preview_length", 100))

        memory_types = args.get("memory_types")
        parsed_types: list[MemoryType] | None = None
        if memory_types is not None:
            if not isinstance(memory_types, list):
                raise ValueError("memory_types must be an array of strings")
            parsed_types = [MemoryType(t) for t in memory_types]

        return await client.recall_preview(
            query,
            limit=limit,
            memory_types=parsed_types,
            min_importance=float(args.get("min_importance", 0.0)),
            preview_length=preview_length,
        )

    if name == "recall_batch":
        memory_ids = _require(args, "memory_ids", name)
        if not isinstance(memory_ids, list):
            raise ValueError("memory_ids must be an array of strings")
        # Said here and not in the schema: the library's own refusal of a list for its length does not say
        # what the limits are, and sends a list that is too long back whole.
        if not 1 <= len(memory_ids) <= 20:
            raise ValueError(f"recall_batch takes from 1 to 20 ids in one call and got {len(memory_ids)}.")
        return await _fetch_batch(client, memory_ids)

    if name == "remember":
        content = _require(args, "content", name)
        type_raw = args.get("type", MemoryType.EPISODIC.value)
        return await client.remember(
            content,
            type=MemoryType(type_raw),
            importance=float(args.get("importance", 0.5)),
            emotional_valence=float(args.get("emotional_valence", 0.0)),
            context=args.get("context"),
            concepts=args.get("concepts"),
            force=args.get("force"), speaker=args.get("speaker"),
            production=args.get("production"), minted_in=args.get("minted_in") if args.get("minted_in") is not None else mint_context("mcp:remember"),
        )

    if name == "remember_batch":
        items = _require(args, "memories", name)
        if not isinstance(items, list):
            raise ValueError("memories must be an array")
        stamp = mint_context("mcp:remember_batch")
        memories: list[MemoryInput] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("memories items must be objects")
            memories.append(
                MemoryInput(
                    content=str(item.get("content", "")),
                    type=MemoryType(item.get("type", MemoryType.EPISODIC.value)),
                    importance=float(item.get("importance", 0.5)),
                    emotional_valence=float(item.get("emotional_valence", 0.0)),
                    context=item.get("context"),
                    concepts=item.get("concepts"),
                    force=item.get("force"), speaker=item.get("speaker"),
                    production=item.get("production"), minted_in=item.get("minted_in") if item.get("minted_in") is not None else stamp,
                )
            )
        return await client.remember_batch(memories)

    if name == "remember_batch_raw":
        contents = _require(args, "contents", name)
        embeddings = _require(args, "embeddings", name)
        if not isinstance(contents, list) or not isinstance(embeddings, list):
            raise ValueError("contents and embeddings must be arrays")
        type_raw = args.get("type", MemoryType.EPISODIC.value)
        return await client.remember_batch_raw(
            contents,
            embeddings,
            type=MemoryType(type_raw),
            importance=float(args.get("importance", 0.5)),
            embedding_profile=args.get("embedding_profile"),
        )

    if name == "connect":
        from_id = _whole_id(args, "from_id", name)
        to_id = _whole_id(args, "to_id", name)
        rel = RelationshipType(_require(args, "relationship", name))
        await client.connect_memories(
            from_id,
            to_id,
            rel,
            confidence=float(args.get("confidence", 0.8)),
            context=args.get("context"),
        )
        return {"ok": True}

    if name == "connect_batch":
        items = _require(args, "relationships", name)
        if not isinstance(items, list):
            raise ValueError("relationships must be an array")
        rels: list[RelationshipInput] = []
        for place, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                raise ValueError("relationships items must be objects")
            where = f" of relationship {place}"
            rels.append(
                RelationshipInput(
                    from_id=_whole_id(item, "from_id", name, item=where),
                    to_id=_whole_id(item, "to_id", name, item=where),
                    relationship_type=RelationshipType(str(item["relationship_type"])),
                    confidence=float(item.get("confidence", 0.8)),
                    context=item.get("context"),
                )
            )
        await client.connect_batch(rels)
        return {"ok": True}

    if name == "find_causes":
        memory_id = _whole_id(args, "memory_id", name)
        return await client.find_causes(memory_id, depth=int(args.get("depth", 3)))

    if name == "find_contradictions":
        # Only an id left out, or null, asks about every memory: "" or 0 must not.
        mid = None if args.get("memory_id") is None else _whole_id(args, "memory_id", name)
        return await client.find_contradictions(mid)

    if name == "find_supporting_evidence":
        worldview_id = _whole_id(args, "worldview_id", name, memory=False)
        return await client.find_supporting_evidence(worldview_id)

    if name == "link_concept":
        memory_id = _whole_id(args, "memory_id", name)
        concept = _require(args, "concept", name)
        strength = float(args.get("strength", 1.0))
        return await client.link_concept(memory_id, concept, strength=strength)

    if name == "find_by_concept":
        concept = _require(args, "concept", name)
        return await client.find_by_concept(concept, limit=int(args.get("limit", 10)))

    # =========================================================================
    # TRAJECTORY RETRIEVAL
    # =========================================================================

    if name == "trace_trajectory":
        concept = _require(args, "concept", name)
        return await client.trace_trajectory(
            concept,
            limit=int(args.get("limit", 200)),
            gap_days=int(args.get("gap_days", 7)),
        )

    if name == "trajectory_summary":
        concept = _require(args, "concept", name)
        return await client.trajectory_summary(
            concept,
            gap_days=int(args.get("gap_days", 7)),
        )

    if name == "follow_supersedes":
        memory_id = _whole_id(args, "memory_id", name)
        return await client.follow_supersedes(
            memory_id,
            max_depth=int(args.get("max_depth", 10)),
        )

    if name == "position_on":
        topic = _require(args, "topic", name)
        return await client.position_on(
            topic,
            limit=int(args.get("limit", 10)),
        )

    if name == "relate_concepts":
        concept_a = _require(args, "concept_a", name)
        concept_b = _require(args, "concept_b", name)
        return await client.relate_concepts(
            concept_a,
            concept_b,
            limit=int(args.get("limit", 20)),
        )

    if name == "gather_pattern":
        pattern = _require(args, "pattern", name)
        return await client.gather_pattern(
            pattern,
            limit=int(args.get("limit", 20)),
        )

    if name == "hold":
        content = _require(args, "content", name)
        return await client.hold(content, ttl_seconds=int(args.get("ttl_seconds", 3600)))

    if name == "search_working":
        query = _require(args, "query", name)
        return await client.search_working(query, limit=int(args.get("limit", 5)))

    if name == "get_health":
        return await client.get_health()

    if name == "get_drives":
        return await client.get_drives()

    if name == "get_identity":
        return await client.get_identity()

    if name == "get_worldview":
        return await client.get_worldview()

    if name == "get_goals":
        pri = args.get("priority")
        gp: GoalPriority | None = GoalPriority(pri) if pri else None
        return await client.get_goals(priority=gp)

    if name == "link_commitment":
        memory_id = _whole_id(args, "memory_id", name)
        goal_id = _whole_id(args, "goal_id", name, memory=False)
        await client.link_commitment(memory_id, goal_id)
        return {"memory_id": str(memory_id), "goal_id": str(goal_id)}

    if name == "change_goal_priority":
        goal_id = _whole_id(args, "goal_id", name, memory=False)
        priority = GoalPriority(_require(args, "priority", name))
        await client.change_goal_priority(goal_id, priority, args.get("reason"))
        return {"goal_id": str(goal_id), "priority": priority.value}

    if name == "batch":
        ops = _require(args, "operations", name) or []
        continue_on_error = bool(args.get("continue_on_error", False))
        results: list[dict[str, Any]] = []
        for op in ops:
            op_name = op.get("name") if isinstance(op, dict) else None
            op_args = op.get("arguments") if isinstance(op, dict) else {}
            try:
                if not isinstance(op_name, str):
                    raise ValueError("operation.name must be a string")
                r = await _dispatch_tool(client, op_name, op_args or {})
                results.append({"name": op_name, "result": _jsonable(r)})
            except Exception as exc:
                if not continue_on_error:
                    if not results:
                        if isinstance(exc, IdRefused):
                            # Which operation held the id; the message for a later one says so below.
                            raise IdRefused(f"operation 1 of {len(ops)} ({op_name}): {exc}") from exc
                        raise
                    done = len(results)
                    raise RuntimeError(
                        f"operation {done + 1} of {len(ops)} ({op_name or '<unknown>'}) failed after "
                        f"{done} earlier operation{'s' if done != 1 else ''} completed: {_error_words(exc)}"
                    ) from exc
                results.append({"name": op_name or "<unknown>", "error": _error_words(exc)})
        return results

    # =========================================================================
    # SELF-DIRECTION: Tools for the agent to participate in memory curation
    # =========================================================================

    if name == "forget":
        memory_id = _whole_id(args, "memory_id", name)
        reason = args.get("reason", "")
        result = await client.forget(memory_id, reason=reason)
        return {"archived": result, "memory_id": str(memory_id)}

    if name == "suggest_quality_pattern":
        pattern = _require(args, "pattern", name)
        reason = _require(args, "reason", name)
        examples = args.get("examples", [])
        suggestion_id = await client.suggest_quality_pattern(pattern, reason, examples)
        return {"suggestion_id": str(suggestion_id)}

    if name == "update_importance":
        memory_id = _whole_id(args, "memory_id", name)
        new_importance = float(_require(args, "importance", name))
        reason = args.get("reason", "")
        result = await client.update_importance(memory_id, new_importance, reason=reason)
        return {"updated": result, "memory_id": str(memory_id), "new_importance": new_importance}

    if name == "request_exploration":
        query = _require(args, "query", name)
        reason = _require(args, "reason", name)
        priority = float(args.get("priority", 0.5))
        request_id = await client.request_exploration(query, reason, priority=priority)
        return {"request_id": str(request_id)}

    if name == "flag_for_review":
        memory_id = _whole_id(args, "memory_id", name)
        question = _require(args, "question", name)
        review_id = await client.flag_for_review(memory_id, question)
        return {"review_id": str(review_id)}

    # =========================================================================
    # CHORUS: Multi-actor conversation orchestration
    # =========================================================================

    if name == "stage":
        run_beat = _stage_callable()

        transcript_path = _require(args, "transcript_path", name)
        beat = _require(args, "beat", name)
        if not isinstance(beat, dict):
            raise ValueError("beat must be an object with content and cast")
        try:
            return await run_beat(transcript_path, beat)
        except (OSError, asyncio.TimeoutError, asyncpg.PostgresError) as exc:
            # Even inside a batch, a provider connection is not a store connection.
            raise RuntimeError(_exception_words(exc)) from exc

    raise ValueError(f"Unknown tool '{name}'")


def _tools() -> list[Any]:
    tools = [
        _tool(
            "hydrate",
            "Hydrate a query with relevant memories + (optional) identity/worldview/drives/emotion.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "memory_limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                    "include_partial": {"type": "boolean", "default": True},
                    "include_identity": {"type": "boolean", "default": True},
                    "include_worldview": {"type": "boolean", "default": True},
                    "include_emotional_state": {"type": "boolean", "default": True},
                    "include_goals": {"type": "boolean", "default": False},
                    "include_drives": {"type": "boolean", "default": True},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "hydrate_batch",
            "Hydrate multiple queries (sequential) for throughput.",
            {
                "type": "object",
                "properties": {
                    "queries": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "memory_limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                    "include_partial": {"type": "boolean", "default": True},
                    "include_identity": {"type": "boolean", "default": True},
                    "include_worldview": {"type": "boolean", "default": True},
                    "include_emotional_state": {"type": "boolean", "default": True},
                    "include_goals": {"type": "boolean", "default": False},
                    "include_drives": {"type": "boolean", "default": True},
                },
                "required": ["queries"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "recall",
            "Look here before the first piece of work on the person's own material in a "
            "conversation, unless memories that bear on it already came with their message, "
            "and when they point at something earlier or name a person or a project of theirs "
            "that you do not recognize. A question complete by itself needs no lookup. "
            "Recall relevant memories (hybrid_recall: vector + full-text, fused with RRF). "
            "Results are ordered best-first. The `score` field is a reciprocal-rank-fusion "
            "score, NOT a cosine similarity: it is ~0.0164 for a top hit found by one of the "
            "two searches and ~0.0328 for one found by both, and it encodes rank rather than "
            "match quality. Judge relevance from the content and the ordering; do not read a "
            "small score as a weak match, and do not threshold it as if it were 0..1. "
            "Each memory carries `speaker` (whose utterance it was) and `production` (who did "
            "the intellectual work, as declared; null means nobody has declared). The first is "
            "never evidence of the second. A recalled memory is a pointer: check a factual "
            "claim against the source it names before relying on it.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                    "memory_types": {
                        "type": ["array", "null"],
                        "items": {"type": "string", "enum": [t.value for t in MemoryType]},
                    },
                    "min_importance": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.0},
                    "include_partial": {"type": "boolean", "default": True},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "recall_by_id",
            "Fetch one active memory by full UUID or the short id from a recall block (a prefix of at least "
            "8 hexadecimal digits, unique among all memories, archived ones included). An id that names an "
            "archived memory is refused: the refusal gives its full UUID and says how to read it. "
            "A full UUID that no memory has answers null.",
            {
                "type": "object",
                "properties": {"memory_id": {"type": "string"}},
                "required": ["memory_id"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "recall_recent",
            "Fetch recent memories.",
            {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 10},
                    "memory_type": {"type": ["string", "null"], "enum": [t.value for t in MemoryType] + [None]},
                },
                "additionalProperties": False,
            },
        ),
        _tool(
            "recall_preview",
            "Layer 1 progressive recall: Get lightweight previews (ID, type, first 100 chars, importance) for scanning. Use this first to see what exists, then recall_batch to load specific memories. Saves tokens when you only need a few of many matches.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                    "memory_types": {
                        "type": ["array", "null"],
                        "items": {"type": "string", "enum": [t.value for t in MemoryType]},
                    },
                    "min_importance": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.0},
                    "preview_length": {"type": "integer", "minimum": 50, "maximum": 200, "default": 100},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "recall_batch",
            "Fetch full memories after recall_preview or from a recall block. For each memory, "
            "pass its full UUID or its short id (a prefix of at least 8 hexadecimal digits, unique among all "
            "memories, archived ones included), from 1 to 20 in one call. Only active memories are returned. "
            "If any id cannot be resolved, or names an archived memory, nothing is returned and the refusal "
            "names every such id; a full UUID that no memory has is left out of the answer.",
            {
                "type": "object",
                "properties": {
                    # No minItems or maxItems: the handler says the limits, 1 and 20, in its own sentence.
                    "memory_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["memory_ids"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "remember",
            "Store one memory (embedding generated in the database). Store what a later "
            "session will need (a decision, a checked correction, a standing preference) in "
            "the turn where it is settled, and keep credentials and long transcript text out. "
            "Write content that a "
            "reader without this conversation can use, and lead with the point. Each memory "
            "records `speaker` (whose utterance it was) and, optionally, `production` (who did "
            "the intellectual work, as declared; null means nobody has declared). The first is "
            "never evidence of the second. The same content from the same speaker returns the "
            "existing memory unchanged; from another speaker it creates a separate record "
            "linked as a restatement.",
            {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "type": {"type": "string", "enum": [t.value for t in MemoryType], "default": MemoryType.EPISODIC.value},
                    "importance": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.5},
                    "emotional_valence": {"type": "number", "minimum": -1.0, "maximum": 1.0, "default": 0.0},
                    "context": {"type": ["object", "null"]},
                    "concepts": {"type": ["array", "null"], "items": {"type": "string"}},
                },
                "required": ["content"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "remember_batch",
            "Store many memories (single DB connection). Keep credentials and long transcript text out.",
            {
                "type": "object",
                "properties": {
                    "memories": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "content": {"type": "string"},
                                "type": {"type": "string", "enum": [t.value for t in MemoryType], "default": MemoryType.EPISODIC.value},
                                "importance": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.5},
                                "emotional_valence": {"type": "number", "minimum": -1.0, "maximum": 1.0, "default": 0.0},
                                "context": {"type": ["object", "null"]},
                                "concepts": {"type": ["array", "null"], "items": {"type": "string"}},
                            },
                            "required": ["content"],
                            "additionalProperties": False,
                        },
                    }
                },
                "required": ["memories"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "remember_batch_raw",
            "Store many memories using precomputed embeddings (bypasses get_embedding). Supply the active embedding_profile fingerprint for prompted profiles; optional in raw mode. Keep credentials and long transcript text out.",
            {
                "type": "object",
                "properties": {
                    "contents": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "embeddings": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
                    "embedding_profile": {"type": "string", "description": "Active embedding profile fingerprint for these vectors; required for prompted profiles."},
                    "type": {"type": "string", "enum": [t.value for t in MemoryType], "default": MemoryType.EPISODIC.value},
                    "importance": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.5},
                },
                "required": ["contents", "embeddings"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "connect",
            "Create a relationship between two memories (graph).",
            {
                "type": "object",
                "properties": {
                    "from_id": {"type": "string"},
                    "to_id": {"type": "string"},
                    "relationship": {"type": "string", "enum": [t.value for t in RelationshipType]},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.8},
                    "context": {"type": ["string", "null"]},
                },
                "required": ["from_id", "to_id", "relationship"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "connect_batch",
            "Create multiple memory relationships (single DB connection).",
            {
                "type": "object",
                "properties": {
                    "relationships": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "from_id": {"type": "string"},
                                "to_id": {"type": "string"},
                                "relationship_type": {"type": "string", "enum": [t.value for t in RelationshipType]},
                                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 0.8},
                                "context": {"type": ["string", "null"]},
                            },
                            "required": ["from_id", "to_id", "relationship_type"],
                            "additionalProperties": False,
                        },
                    }
                },
                "required": ["relationships"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "find_causes",
            "Find causal chain leading to a memory.",
            {
                "type": "object",
                "properties": {
                    "memory_id": {"type": "string"},
                    "depth": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
                },
                "required": ["memory_id"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "find_contradictions",
            "Find contradictions in the graph (optionally scoped to a memory_id).",
            {
                "type": "object",
                "properties": {"memory_id": {"type": ["string", "null"]}},
                "additionalProperties": False,
            },
        ),
        _tool(
            "find_supporting_evidence",
            "Find supporting evidence for a worldview primitive.",
            {
                "type": "object",
                "properties": {"worldview_id": {"type": "string"}},
                "required": ["worldview_id"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "link_concept",
            "Link a memory to a concept.",
            {
                "type": "object",
                "properties": {
                    "memory_id": {"type": "string"},
                    "concept": {"type": "string"},
                    "strength": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 1.0},
                },
                "required": ["memory_id", "concept"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "find_by_concept",
            "Retrieve memories linked to a concept. Uses fuzzy whole-term match (separator-insensitive) plus bidirectional substring match for compositional phrases — e.g. 'cases of motivated reasoning' finds memories tagged with 'motivated reasoning'. Fuzzy hits are ranked above substr hits.",
            {
                "type": "object",
                "properties": {"concept": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 10}},
                "required": ["concept"],
                "additionalProperties": False,
            },
        ),
        # Trajectory retrieval tools
        _tool(
            "trace_trajectory",
            "Temporal/meta query: Trace belief trajectory for a concept over time. Returns memories chronologically with phase boundaries detected by time gaps. Use to answer 'what changed in my beliefs about X?' or 'how did my understanding of X evolve?'. Three-layer concept match (aligned with position_on / find_by_concept / gather_pattern): fuzzy tag, compositional-phrase substring (e.g. 'evidence of diachronic stability' picks up memories tagged 'diachronic stability'), FTS fallback.",
            {
                "type": "object",
                "properties": {
                    "concept": {"type": "string", "description": "Concept name or compositional phrase to trace (case-insensitive, separator-insensitive, substring-matched)"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 200},
                    "gap_days": {"type": "integer", "minimum": 1, "maximum": 90, "default": 7, "description": "Days of silence that triggers a new phase boundary"},
                },
                "required": ["concept"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "trajectory_summary",
            "Compact summary of belief evolution per phase. Returns one row per phase with date range, memory count, top co-concepts, and sample content. Use as a quick overview before trace_trajectory. Inherits the three-layer match from trace_trajectory, so compositional phrases work.",
            {
                "type": "object",
                "properties": {
                    "concept": {"type": "string", "description": "Concept name to summarize (case-insensitive)"},
                    "gap_days": {"type": "integer", "minimum": 1, "maximum": 90, "default": 7},
                },
                "required": ["concept"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "follow_supersedes",
            "Walk the supersede graph for a memory. Reads archive_reason text and supersedes_id column to find predecessors (ancestors) and successors (descendants), including convergence cases (multiple predecessors → one successor). Use to trace how a position evolved: supersede chains encode revisions that embeddings can't recover.",
            {
                "type": "object",
                "properties": {
                    "memory_id": {"type": "string", "description": "UUID of the seed memory"},
                    "max_depth": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10, "description": "Max hops in each direction"},
                },
                "required": ["memory_id"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "position_on",
            "Position lookup: 'What do I think about X?' Returns synthesis/conclusion memories (strategic, procedural, discriminators) rather than source cards. Uses three match layers: fuzzy concept tag (whole-term), compositional-phrase concept tag (bidirectional substring — e.g. 'evidence of diachronic stability' finds 'diachronic stability' tagged memories), and FTS fallback. Fuzzy hits rank above substr which rank above FTS. Use when you need current position, not raw sources.",
            {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "Topic to look up position on (case-insensitive, uses ILIKE)"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                },
                "required": ["topic"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "relate_concepts",
            "Relational query: 'How does A relate to B?' Finds memories at the intersection of two concepts — tagged with both, or tagged with one and mentioning the other. Each concept is resolved via fuzzy (whole-term) UNION substr (bidirectional substring), so compositional phrases on either side — e.g. 'evidence of diachronic stability' ~ 'memory' — match their underlying tags. Returns the relationship, not the union.",
            {
                "type": "object",
                "properties": {
                    "concept_a": {"type": "string", "description": "First concept (case-insensitive)"},
                    "concept_b": {"type": "string", "description": "Second concept (case-insensitive)"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                },
                "required": ["concept_a", "concept_b"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "gather_pattern",
            "Pattern gathering: 'Give me cases of X.' Uses concept tags + substring concept match + full-text search + sibling concepts to find pattern instances even when vocabulary differs. Four layers: concept-tag (exact), concept-substr (for compositional phrases like 'cases of motivated reasoning'), full-text, sibling-concept.",
            {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Pattern to gather cases of"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                },
                "required": ["pattern"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "hold",
            "Add content to working memory (auto-expires).",
            {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "ttl_seconds": {"type": "integer", "minimum": 1, "maximum": 604800, "default": 3600},
                },
                "required": ["content"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "search_working",
            "Search working memory.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        ),
        _tool("get_health", "Get cognitive health metrics.", {"type": "object", "properties": {}, "additionalProperties": False}),
        _tool("get_drives", "Get current drive levels.", {"type": "object", "properties": {}, "additionalProperties": False}),
        _tool("get_identity", "Get identity aspects.", {"type": "object", "properties": {}, "additionalProperties": False}),
        _tool("get_worldview", "Get worldview primitives.", {"type": "object", "properties": {}, "additionalProperties": False}),
        _tool(
            "get_goals",
            "Get goals (optionally filtered by priority).",
            {
                "type": "object",
                "properties": {"priority": {"type": ["string", "null"], "enum": [g.value for g in GoalPriority] + [None]}},
                "additionalProperties": False,
            },
        ),
        _tool(
            "link_commitment",
            "Link a memory to its one explicit home goal. Reopen a closed goal before adding a new link; same-home retries are harmless.",
            {"type": "object", "properties": {
                "memory_id": {"type": "string", "format": "uuid"},
                "goal_id": {"type": "string", "format": "uuid"}},
             "required": ["memory_id", "goal_id"], "additionalProperties": False},
        ),
        _tool(
            "change_goal_priority",
            "Change goal priority. Closing releases its live home commitments; reopening restores only its own unreplaced releases.",
            {"type": "object", "properties": {
                "goal_id": {"type": "string", "format": "uuid"},
                "priority": {"type": "string", "enum": [g.value for g in GoalPriority]},
                "reason": {"type": ["string", "null"]}},
             "required": ["goal_id", "priority"], "additionalProperties": False},
        ),
        _tool(
            "batch",
            "Run multiple tool calls sequentially (use batch_* tools where available).",
            {
                "type": "object",
                "properties": {
                    "operations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "arguments": {"type": "object", "default": {}},
                            },
                            "required": ["name"],
                            "additionalProperties": False,
                        },
                        "minItems": 1,
                    },
                    "continue_on_error": {"type": "boolean", "default": False},
                },
                "required": ["operations"],
                "additionalProperties": False,
            },
        ),
        # Self-direction tools
        _tool(
            "forget",
            "Archive a memory (soft delete). Returns True if memory was archived.",
            {
                "type": "object",
                "properties": {
                    "memory_id": {"type": "string", "description": "UUID of the memory to archive"},
                    "reason": {"type": "string", "description": "Why this memory is being archived"},
                },
                "required": ["memory_id"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "suggest_quality_pattern",
            "Suggest a regex pattern for the quality gate (for human review).",
            {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex pattern to match low-quality content"},
                    "reason": {"type": "string", "description": "Why this pattern indicates low quality"},
                    "examples": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Example strings that should match",
                    },
                },
                "required": ["pattern", "reason"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "update_importance",
            "Update the importance of a memory with tracking.",
            {
                "type": "object",
                "properties": {
                    "memory_id": {"type": "string", "description": "UUID of the memory"},
                    "importance": {"type": "number", "minimum": 0, "maximum": 1, "description": "New importance value (0-1)"},
                    "reason": {"type": "string", "description": "Why the importance is being changed"},
                },
                "required": ["memory_id", "importance"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "request_exploration",
            "Request a background exploration of a specific query.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The query to explore"},
                    "reason": {"type": "string", "description": "Why this exploration is valuable"},
                    "priority": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5, "description": "Priority (0-1)"},
                },
                "required": ["query", "reason"],
                "additionalProperties": False,
            },
        ),
        _tool(
            "flag_for_review",
            "Flag a memory for human review.",
            {
                "type": "object",
                "properties": {
                    "memory_id": {"type": "string", "description": "UUID of the memory to flag"},
                    "question": {"type": "string", "description": "What needs to be reviewed/decided"},
                },
                "required": ["memory_id", "question"],
                "additionalProperties": False,
            },
        ),
        # Chorus tools
        _tool(
            "stage",
            "Orchestrate a multi-actor conversation beat. Routes content to multiple models in parallel, maintains JSONL transcript.",
            {
                "type": "object",
                "properties": {
                    "transcript_path": {
                        "type": "string",
                        "description": "Path to JSONL transcript file (created if doesn't exist)",
                    },
                    "beat": {
                        "type": "object",
                        "description": "Beat configuration",
                        "properties": {
                            "content": {"type": "string", "description": "The prompt/direction for this beat"},
                            "cast": {
                                "type": "object",
                                "description": "Map of actor alias to config: {model, mask?, system?}",
                                "additionalProperties": {
                                    "type": "object",
                                    "properties": {
                                        "model": {"type": "string", "description": "Model name or alias"},
                                        "mask": {"type": "string", "description": "Role name for display"},
                                        "system": {"type": "string", "description": "System prompt"},
                                    },
                                    "required": ["model"],
                                },
                            },
                            "scenario": {"type": "string", "description": "Scenario name"},
                            "act": {"type": "integer", "description": "Act number"},
                        },
                        "required": ["content", "cast"],
                    },
                },
                "required": ["transcript_path", "beat"],
                "additionalProperties": False,
            },
        ),
    ]

    # Stage is outside this wheel. Explicit opt-in and importable support are
    # both required, including for callers who bypass tool discovery.
    try:
        _stage_callable()
    except ValueError:
        tools = [tool for tool in tools if tool.name != "stage"]
    attribution = {
        "force": {"type": ["string", "null"], "enum": [*VALID_FORCES, None], "description": (
            "Illocutionary force of the recorded act, which sets how it succeeds: assertive (a claim; true or false), "
            "directive (a request or instruction; complied with or not), commissive (a promise; kept or not), "
            "expressive (a stated attitude; sincere or not), declaration (an act that makes something so; "
            "within the speaker's standing or not). Null or omitted is untagged and read as assertive.")},
        "speaker": {"type": ["string", "null"], "description": (
            "Whose act this records: the person's name for their words (`user` if you do not know it), this "
            "instance's name for its own conclusions (`instance` if it has none), an author's name for a "
            "quotation. No author is inferred; omitted records no speaker.")},
        "production": {"type": ["object", "string", "null"], "description": (
            "Who did the intellectual work, as declared. This is not the speaker. Omit or pass null when you "
            "have not established it; null means undeclared and nothing is inferred. Pass the full object, "
            "for example " + json.dumps(PRODUCTION_EXAMPLE, separators=(",", ":")) + ". The compact form "
            "who [as Voice]: work [@ address] [basis] is accepted only when this server process has a session "
            "to name as the declarer; a desktop app or hosted chat has none, and the compact form is refused there.")},
        "minted_in": {"type": ["object", "null"], "description": "Explicit mint context; otherwise gathered from supplied runtime evidence, with unknown fields null."},
    }
    for tool in tools:
        if tool.name == "remember":
            tool.inputSchema["properties"].update(attribution)
        elif tool.name == "remember_batch":
            tool.inputSchema["properties"]["memories"]["items"]["properties"].update(attribution)
        elif tool.name == "recall":
            tool.inputSchema["properties"]["speaker"] = {
                "type": ["string", "null"], "description": "Restrict candidates to this speaker before ranking. #Nobody selects NULL speaker; omit for all perspectives."}
    tools.append(_tool("speakers", "Declared speakers and act counts; excludes reserved names and archived rows. Speaker is distinct from production.", {
        "type": "object", "properties": {"min_count": {"type": "integer", "minimum": 1, "default": 1},
        "limit": {"type": "integer", "minimum": 1, "default": 100}}, "additionalProperties": False}))
    return tools


async def _run_server(dsn: str, env_file: Path | None = None) -> None:
    """Serve the store at `dsn` over stdio until the client goes away.

    `env_file` is the instance file that selected this store, when one did. A
    refusal that says how to read an archived memory then gives the `sill
    show` command with that file: the bare command reads the store that the
    reader's shell selects, which need not be this one. The advice is put on
    the client this server holds, which no other server in the process has.
    """
    try:
        from mcp.server import Server
        from mcp.server.models import InitializationOptions
        from mcp.server.stdio import stdio_server
        from mcp.types import CallToolResult, ServerCapabilities, TextContent, ToolsCapability
    except Exception as e:
        raise RuntimeError(
            "MCP dependencies not installed. Install with: pip install -e ."
        ) from e

    server = Server("sill")

    client = await CognitiveMemory.create(dsn)
    client.archived_advice = archived_advice(env_file)

    @server.list_tools()
    async def list_tools():
        return _tools()

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any]):
        try:
            result = await _dispatch_tool(client, name, arguments or {})
            text = json.dumps(_jsonable(result), indent=2, sort_keys=True)
        except Exception as exc:
            error = TextContent(type="text", text=f"Error: {_error_words(exc)}")
            return CallToolResult(content=[error], isError=True)
        return [TextContent(type="text", text=text)]

    try:
        init_opts = _initialization_options(
            InitializationOptions,
            server_name="sill",
            server_version=_server_version(),
            capabilities=ServerCapabilities(tools=ToolsCapability()),
        )

        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, init_opts)
    finally:
        await client.close()


def _server_version() -> str:
    """The installed 'sill-memory' distribution's version (what pip/pipx
    recorded at install time), or "dev" for an uninstalled checkout. Single
    source for both the MCP initialize handshake's server_version and the
    --version CLI flag, so the two can never independently drift."""
    try:
        return version("sill-memory")
    except PackageNotFoundError:  # local dev, not pip-installed
        return "dev"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sill-mcp", description="MCP server exposing CognitiveMemory tools over stdio.")
    p.add_argument("--env-file", type=Path, help="Absolute path to the instance dotenv file")
    p.add_argument("--dsn", help="PostgreSQL URI; overrides SILL_DB_DSN and POSTGRES_* settings")
    p.add_argument(
        "--version", action="version", version=f"%(prog)s {_server_version()}",
        help="Print the installed sill-mcp version and exit.",
    )
    return p


@contextmanager
def _without_pg_environment():
    # Asyncpg can read PGPORT even when the URI contains an explicit port.
    # Keep its libpq-style environment from changing explicit instance mode.
    inherited = {key: value for key, value in os.environ.items() if key.startswith("PG")}
    for key in inherited:
        del os.environ[key]
    try:
        yield
    finally:
        os.environ.update(inherited)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.env_file is None:
            load_dotenv()
            dsn = args.dsn or os.getenv("SILL_DB_DSN") or _env_dsn()
            asyncio.run(_run_server(dsn))
        else:
            settings = load_instance_env(args.env_file)
            dsn = instance_dsn(settings) if args.dsn is None else validate_dsn(args.dsn)
            # The file is what selects this store only when no --dsn was given in its place.
            selected_by = args.env_file if args.dsn is None else None
            with _without_pg_environment():
                asyncio.run(_run_server(dsn, env_file=selected_by))
        return 0
    except KeyboardInterrupt:
        return 130
    except InstanceConfigError as exc:
        _print_err(f"sill-mcp: {exc}")
        return 1
    except Exception as exc:
        if args.env_file is None:
            _print_err(str(exc))
        else:
            _print_err(
                f"sill-mcp: {args.env_file}: could not start the server ({type(exc).__name__}). "
                "Check the database and selected settings."
            )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
