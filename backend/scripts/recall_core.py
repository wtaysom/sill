"""Shared recall transport and deterministic fusion for packaged hook callers.

The fast floor is actual query cosine, not the historical blended fast score.
Public scores keep their SQL meaning; RRF affects ordering only. No provenance
is inferred. Callers record exposure once, after selecting what they display.
"""
from __future__ import annotations

import asyncio
import json
import inspect
import math
import os
import re
import subprocess
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

from instance_config import InstanceConfigError, instance_dsn, load_instance_env
from . import bounded_json

QUERY_TIMEOUT = 15
FUSION_K = 60
FUSED_POOL = 15
MAX_WORKERS = 4
FUSION_TIMEOUT = 20
NAME_SECONDS = 4        # one name or phrase looked up by itself waits this long at most
WORD_ROWS = 2           # memories fetched for one name
_deadlines = threading.local()

class RecallUnavailable(RuntimeError):
    """The requested store could not complete a recall (distinct from no matches)."""

    def __init__(self, message, *, diagnostic=""):
        super().__init__(message)
        self.diagnostic = diagnostic  # Private log only. Never include child stderr in str(exc).


class QueryTally:
    """One hook invocation. Workers finish before the caller reads these totals."""

    def __init__(self):
        self.asked = self.failed = 0
        self.first = ""
        self.lock = threading.Lock()

    def record(self, error=None):
        with self.lock:
            self.asked += 1
            if error is not None:
                self.failed += 1
                if not self.first:
                    self.first = getattr(error, "diagnostic", "") or str(error).strip() or type(error).__name__

    def query(self, fetch, *args, **kwargs):
        try:
            rows = fetch(*args, **kwargs)
            if not isinstance(rows, list) or any(not isinstance(r, dict) or not r.get("id") for r in rows):
                raise RecallUnavailable("Invalid recall lane")
        except Exception as exc:
            self.record(exc)
            raise
        self.record()
        return rows


OPERATIONAL_TERMS = {
    "cli",
    "codex",
    "config",
    "episodic-memory",
    "hook",
    "hooks",
    "json",
    "mcp",
    "pretooluse",
    "server",
    "spontaneous",
    "sync",
    "toml",
    "userpromptsubmit",
}

# Stop words: copied verbatim from spontaneous-recall.py
_STOP_WORDS = {
    'the', 'a', 'an', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
    'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would', 'could',
    'should', 'may', 'might', 'must', 'shall', 'can', 'need', 'dare',
    'to', 'of', 'in', 'for', 'on', 'with', 'at', 'by', 'from', 'as',
    'into', 'through', 'during', 'before', 'after', 'above', 'below',
    'between', 'under', 'again', 'further', 'then', 'once', 'here',
    'there', 'when', 'where', 'why', 'how', 'all', 'each', 'few',
    'more', 'most', 'other', 'some', 'such', 'no', 'nor', 'not',
    'only', 'own', 'same', 'so', 'than', 'too', 'very', 'just',
    'and', 'but', 'if', 'or', 'because', 'until', 'while', 'about',
    'what', 'which', 'who', 'whom', 'this', 'that', 'these', 'those',
    'am', 'it', 'its', 'they', 'them', 'their', 'we', 'us', 'our',
    'you', 'your', 'he', 'him', 'his', 'she', 'her', 'i', 'me', 'my',
    'also', 'like', 'think', 'know', 'want', 'see', 'look', 'make',
    'get', 'go', 'come', 'take', 'use', 'find', 'give', 'tell', 'say',
    'try', 'let', 'keep', 'put', 'seem', 'help', 'show', 'hear', 'play',
    'run', 'move', 'live', 'believe', 'hold', 'bring', 'happen', 'write',
    'provide', 'sit', 'stand', 'lose', 'pay', 'meet', 'include', 'continue',
    'set', 'learn', 'change', 'lead', 'understand', 'watch', 'follow',
    'really', 'actually', 'something', 'anything', 'everything', 'nothing',
    'already', 'still', 'even', 'much', 'well', 'back', 'now', 'going',
    'right', 'sure', 'yeah', 'okay', 'good', 'great', 'first', 'last',
    'things', 'stuff', 'way', 'kind', 'sort', 'bit', 'lot', 'part',
    'thing', 'done', 'start', 'work', 'working', 'check', 'commit',
    'fix', 'update', 'add', 'remove', 'test', 'debug', 'push', 'pull',
    'read', 'don', 'doesn', 'didn', 'won', 'isn', 'aren', 'wasn',
    'haven', 'hasn', 'hadn', 'wouldn', 'couldn', 'shouldn',
    'break', 'breaks', 'broke', 'restart', 'stop', 'file', 'files',
    'better', 'worse', 'maybe', 'probably', 'definitely', 'basically',
    'whole', 'hog', 'order', 'instead', 'rather', 'simply', 'exactly',
    'making', 'says', 'said', 'called', 'need', 'needs', 'needed',
    'looks', 'looking', 'getting', 'doing', 'having', 'being',
    'using', 'trying', 'running', 'going', 'coming', 'taking',
}


def extract_keywords(text: str, max_keywords: int = 8) -> list[str]:
    """Extract priority-ordered keywords: proper nouns > acronyms > compounds > regular.

    Mirrors spontaneous-recall.py's extract_keywords exactly.
    """
    proper_nouns = set()
    sentences = re.split(r'[.!?]\s+', text)
    for sent in sentences:
        words_in_sent = sent.split()
        for j, w in enumerate(words_in_sent):
            if j > 0 and w[0:1].isupper() and w.lower() not in _STOP_WORDS:
                clean = re.sub(r'[^a-zA-Z0-9-]', '', w)
                if len(clean) > 1:
                    proper_nouns.add(clean)

    compounds = re.findall(r'\b[a-zA-Z]+-[a-zA-Z]+(?:-[a-zA-Z]+)*\b', text)
    acronyms = re.findall(r'\b[A-Z]{2,}\b', text)

    all_words = re.findall(
        r'\b[a-zA-Z][a-zA-Z0-9-]*[a-zA-Z0-9]\b|\b[a-zA-Z]\b',
        text.lower()
    )
    regular = [w for w in all_words if w not in _STOP_WORDS and len(w) > 2]

    result = []
    seen = set()
    for group in [sorted(proper_nouns), sorted(set(acronyms)), sorted(set(compounds))]:
        for w in group:
            low = w.lower()
            if low not in seen and low not in _STOP_WORDS:
                seen.add(low)
                result.append(w)

    for w in regular:
        if w not in seen:
            seen.add(w)
            result.append(w)

    return result[:max_keywords]


def should_use_hybrid_recall(text: str, keywords: list[str] | None = None) -> bool:
    """Use hybrid recall for operational/config prompts where exact terms matter."""
    terms = set(re.findall(r"[a-z0-9-]+", text.lower()))
    if keywords:
        terms.update(k.lower() for k in keywords)
    return len(terms & OPERATIONAL_TERMS) >= 2


def build_query_text(text: str, keywords: list[str], use_hybrid: bool) -> str:
    """Build a recall query shaped for the selected retrieval mode."""
    if not use_hybrid:
        if keywords:
            return ' '.join(keywords) + '. ' + text[:500]
        return text[:500]

    focus = []
    seen = set()
    for kw in keywords:
        low = kw.lower()
        if low in OPERATIONAL_TERMS and low not in seen:
            seen.add(low)
            focus.append(kw)

    expansions = []
    if "codex" in seen and ("hook" in seen or "hooks" in seen):
        expansions.extend(["hook", "parity", "setup", "UserPromptSubmit", "Stop", "PreToolUse", "config"])
    if "episodic-memory" in seen:
        expansions.extend(["MCP", "sync"])

    for term in expansions:
        low = term.lower()
        if low not in seen:
            seen.add(low)
            focus.append(term)

    if focus:
        return ' '.join(focus)
    return text[:500]


def fused_subqueries(text: str, previous: str = "", keywords: list[str] | None = None) -> list[str]:
    """The distinct queries fused_recall(text, previous, keywords=keywords) runs.

    The hook's own query, the raw text, the previous turn, and keyword-only
    queries; full-text search catches exact names that vectors blur.
    """
    kw = keywords if keywords is not None else extract_keywords(text)
    use_hybrid = should_use_hybrid_recall(text, kw)
    both = (text + "\n" + previous).strip()
    subqueries = [build_query_text(text, kw, use_hybrid), text[:500], previous[:500],
                  " ".join(kw), " ".join(extract_keywords(both))]
    return list(dict.fromkeys(s.strip() for s in subqueries if s and s.strip()))


def previous_turn(transcript_path: str, max_ai: int = 600, max_user: int = 400) -> str:
    """Tail of the last assistant reply and the previous user message, or ''."""
    try:
        path = Path(transcript_path)
        with path.open("rb") as fh:
            fh.seek(max(0, path.stat().st_size - 400_000))
            lines = fh.read().decode("utf-8", "replace").split("\n")
    except Exception:
        return ""
    ai_text = user_text = ""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except Exception:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain") or entry.get("isMeta"):
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = " ".join(c["text"] for c in content
                            if isinstance(c, dict) and c.get("type") == "text"
                            and isinstance(c.get("text"), str))
        else:
            text = ""
        text = text.strip()
        if not text or text.startswith("<"):
            continue
        if entry.get("type") == "assistant" and not ai_text:
            ai_text = text[-max_ai:]
        elif entry.get("type") == "user" and ai_text and not user_text:
            user_text = text[:max_user]
            break
    parts = []
    if ai_text:
        parts.append(f"[previous reply] {ai_text}")
    if user_text:
        parts.append(f"[previous message] {user_text}")
    return "\n".join(parts)


def focus_snippet(content: str, terms: list[str], head: int = 120, window: int = 140,
                  max_windows: int = 2) -> str:
    """The memory's opening plus windows around later mentions of `terms`.

    A fixed-length preview can cut off qualifying context. Keep the opening
    and bounded windows near the caller's terms; full_contents remains lossless.
    """
    flat = re.sub(r"\s+", " ", content or "").strip()
    windows = focus_windows(flat, terms, head, window, max_windows)
    return " … ".join(flat[start:end] for start, end in windows)


def focus_windows(flat: str, terms: list[str], head: int = 120, window: int = 140,
                  max_windows: int = 2) -> list[tuple[int, int]]:
    """The spans of focus_snippet in whitespace-normalized text, in reading order."""
    if len(flat) <= head + window * max_windows:
        return [(0, len(flat))]
    low = flat.lower()
    hits = sorted({m.start() for t in terms if len(t) > 2
                   for m in re.finditer(re.escape(t.lower()), low) if m.start() >= head})
    parts, end = [(0, head)], head
    for hit in hits:
        if hit < end:
            continue
        start = max(end, hit - window // 3)
        end = start + window
        parts.append((start, min(end, len(flat))))
        if len(parts) > max_windows:
            break
    if len(parts) == 1:
        parts.append((head, head + window))
    return parts


def _literal(value: str) -> str:
    # Neither process arguments nor PostgreSQL text can carry a NUL or lone surrogate.
    value = value.replace("\x00", " ").encode("utf-8", "replace").decode("utf-8")
    # Standard strings are explicitly enabled for both transports.
    return "'" + value.replace("'", "''") + "'"


def _ids(ids) -> list[str]:
    out = []
    for value in ids:
        try:
            key = str(UUID(str(value)))
        except (ValueError, TypeError, AttributeError):
            continue
        if key not in out:
            out.append(key)
    return out


async def _selected_query(payload: dict) -> str:
    import asyncpg
    conn = await asyncpg.connect(payload['dsn'], timeout=min(5, payload['timeout']),
        command_timeout=payload['timeout'], server_settings={
            'statement_timeout': str(max(1, int(payload['timeout'] * 1000))),
            'standard_conforming_strings': 'on', 'search_path':'public,ag_catalog'})
    try:
        async with conn.transaction():
            # Separate statement before the query's snapshot: M5 cutover barrier.
            await conn.execute('SELECT pg_advisory_xact_lock_shared(714014)')
            rows = await conn.fetch(payload['sql'])
            if payload.get('row_arrays'):
                return '\n'.join(json.dumps(list(row), default=str) for row in rows)
            return '\n'.join(str(row[0]) for row in rows)
    finally:
        await conn.close(timeout=1)


def _selected_main() -> None:
    try:
        print(asyncio.run(_selected_query(json.load(sys.stdin))))
    except Exception as exc:
        # The parent captures stderr for its private log. Never echo connection
        # parameters or a traceback from parsing the instance file.
        import asyncpg
        reason = str(exc).strip() if isinstance(exc, (OSError, asyncpg.PostgresError)) else ""
        print(reason or type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None


def _run_sql(sql: str, *, timeout: float = QUERY_TIMEOUT, deadline: float | None = None,
             row_arrays: bool = False) -> str:
    """Bounded child transport. Explicit file wins exclusively; errors redact DSNs."""
    lane_deadline = getattr(_deadlines, 'value', None)
    if lane_deadline is not None:
        deadline = min(deadline, lane_deadline) if deadline is not None else lane_deadline
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
    if timeout <= 0:
        raise RecallUnavailable('Recall deadline exceeded')
    selected = os.environ.get('SILL_INSTANCE_ENV_FILE')
    if row_arrays and selected is None:
        raise RecallUnavailable('Selected row transport requires an explicit instance')
    try:
        if selected is not None:
            dsn = instance_dsn(load_instance_env(Path(selected)))
            env = {k:v for k,v in os.environ.items()
                   if not k.startswith(('PG','POSTGRES_','SILL_DB_'))}
            result = subprocess.run([sys.executable, '-c',
                'from scripts.recall_core import _selected_main; _selected_main()'],
                input=json.dumps({'dsn':dsn,'sql':sql,'timeout':timeout,'row_arrays':row_arrays}),
                env=env, capture_output=True, text=True, timeout=timeout,
                cwd=str(Path(__file__).resolve().parents[1]))
        else:
            # psql quiet suppresses BEGIN/SET/COMMIT status lines, leaving JSONL only.
            query = ('BEGIN; SET LOCAL standard_conforming_strings=on; '
                     f'SET LOCAL statement_timeout={max(1,int(timeout*1000))}; '
                     'DO $$ BEGIN PERFORM pg_advisory_xact_lock_shared(714014); END $$; '
                     + sql + '; COMMIT;')
            result = subprocess.run(['docker','exec',os.environ.get('SILL_DB_CONTAINER','sill_db'),
                'timeout','--kill-after=1',str(timeout)+'s','psql','-X','-qAt','-v','ON_ERROR_STOP=1',
                '-U',os.environ.get('SILL_DB_USER','sill'),'-d',os.environ.get('SILL_DB_NAME','sill'),
                '-c',query],capture_output=True,text=True,timeout=timeout)
        if result.returncode:
            # psql may quote the query (including prompt text) after the diagnostic.
            reason = re.split(r"(?m)^[ \t]*LINE \d+:", result.stderr or "", maxsplit=1)[0]
            detail = " ".join(reason.split()) or f"exit {result.returncode}"
            raise RecallUnavailable('Recall store request failed', diagnostic=detail)
        return result.stdout
    except InstanceConfigError:
        raise RecallUnavailable('Selected recall instance configuration is unavailable') from None
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        # TimeoutExpired includes the entire command in its string representation.
        detail = ("timed out" if isinstance(exc, subprocess.TimeoutExpired)
                  else str(exc) if isinstance(exc, OSError) else type(exc).__name__)
        raise RecallUnavailable('Recall store request could not complete',
                                diagnostic=detail or type(exc).__name__) from None


def _json_rows(output: str) -> list[dict]:
    try:
        # JSON strings can contain Unicode line separators such as U+2028.
        rows = [bounded_json.loads(line) for line in output.split("\n") if line.strip()]
        if any(not isinstance(row,dict) for row in rows):
            raise ValueError
        return rows
    except (ValueError, TypeError, RecursionError):
        raise RecallUnavailable('Recall store returned invalid JSON rows') from None


def parse_memory_rows(output: str, limit: int = 15) -> list[dict]:
    rows = _json_rows(output)
    for row in rows:
        if (not all(isinstance(row.get(k),str) for k in ('id','type','content'))
                or not isinstance(row.get('score'),(int,float))
                or not math.isfinite(row['score'])):
            raise RecallUnavailable('Recall store returned invalid memory fields')
        row['truncated'] = bool(row.get('truncated')) or len(row['content']) > 500
        row['content'] = row['content'][:500]
    return rows[:limit]


def recall_rows(fn: str, query_text: str, limit: int = 15, *,
                fast_min_similarity: float = .25, deadline: float | None = None) -> list[dict]:
    """One retrieval lane. `deadline` (time.monotonic) bounds the call for a caller
    that fans out its own lanes; past it the store is not asked at all."""
    if not query_text.strip() or limit <= 0:
        return []
    if fn not in {'fast','hybrid'}:
        raise ValueError('recall lane must be fast or hybrid')
    if not math.isfinite(fast_min_similarity):
        raise ValueError('fast_min_similarity must be finite')
    query = _literal(query_text[:1000])
    limit = min(int(limit), 100)
    # Evaluate a real cosine independently. fast_recall.score already blends
    # similarity/importance/recency; a second blend or score floor is incorrect.
    cosine = '1 - (m.embedding <=> q.embedding)' if fn == 'fast' else 'NULL::float'
    cte = f"WITH q AS MATERIALIZED (SELECT public.get_embedding({query}, 'query') AS embedding)" if fn == 'fast' else ''
    lateral = ' CROSS JOIN q' if fn == 'fast' else ''
    call = f'public.fast_recall({query}, {limit * 3})' if fn == 'fast' else f'public.hybrid_recall({query}, {limit}, 60)'
    floor = f'WHERE query_similarity >= {float(fast_min_similarity)}' if fn == 'fast' and fast_min_similarity != 0 else ''
    sql = f"""{cte}
      SELECT row_to_json(preview) FROM (
        SELECT * FROM (
          SELECT m.id::text AS id, m.type::text AS type, left(m.content,500) AS content,
            round(fr.score::numeric, 4) AS score, {cosine} AS query_similarity,
            m.importance, m.created_at::text, fr.source,
            COALESCE(NULLIF(m.source_attribution->>'ref',''),m.source_attribution->>'path') AS ref,
            m.source_attribution->>'source_store' AS source_store,
            m.force::text, m.speaker, m.production, m.minted_in,
            length(m.content)>500 AS truncated
          FROM {call} fr JOIN public.memories m ON m.id=fr.memory_id{lateral}
          WHERE m.archived_at IS NULL
        ) candidates {floor} ORDER BY score DESC, id LIMIT {limit}
      ) preview"""
    return parse_memory_rows(_run_sql(sql) if deadline is None else _run_sql(sql, deadline=deadline), limit)


def full_contents(ids: list[str], *, deadline: float | None = None) -> dict[str,str]:
    """Lossless display hydration; the displaying caller records exposure once."""
    valid = _ids(ids)
    if not valid:
        return {}
    sql = "SELECT row_to_json(r) FROM (SELECT id::text,content FROM public.memories WHERE id IN (" + ','.join(_literal(i)+'::uuid' for i in valid) + ') AND archived_at IS NULL) r'
    rows = _json_rows(_run_sql(sql, deadline=deadline))
    if any(not isinstance(r.get('id'),str) or not isinstance(r.get('content'),str) for r in rows):
        raise RecallUnavailable('Recall store returned invalid content rows')
    return {r['id']:r['content'] for r in rows}


def record_exposure(ids, timeout: int = 10, *, deadline: float | None = None) -> None:
    """Count unique displayed IDs, without refreshing recency. Failures are typed."""
    valid = _ids(ids)
    if valid:
        _run_sql('UPDATE public.memories SET access_count=COALESCE(access_count,0)+1 WHERE id IN ('
                 + ','.join(_literal(i)+'::uuid' for i in valid)+')', timeout=timeout, deadline=deadline)


def word_sql(name, context, limit: int = WORD_ROWS, literal: bool = False) -> str | None:
    """SQL for the memories whose text holds `name`, nearest `context` first.

    Full-text search requires all the terms it retains from `name`. With
    `literal`, the phrase as written also matches, ignoring case. A full-text
    match alone then needs at least two terms. For example, "late for you"
    leaves only "late", which could match an unrelated ferry timetable.

    One JSON row per memory, shaped as recall_rows' rows are. `score` is the
    cosine similarity of the memory to `context`, and `matches` is how many live
    memories hold the name (the same number on every row). get_embedding is
    volatile, so the context is embedded once in a MATERIALIZED CTE and joined
    in. Name and context are cut as a query is. A memory with no embedding, or
    with one that gives no distance (a zero vector), is left out: it would sort
    first and take a place. None when there is nothing to ask.
    """
    if not isinstance(name, str) or not isinstance(context, str):
        return None
    name, context = name.strip()[:200], context.strip()[:1000]
    if not name or not context:
        return None
    holds = "m.content_tsv @@ q.t"
    if literal:
        # LIKE's own wildcards and its escape character are written out. Both
        # transports turn standard strings on, so a backslash stays as it is.
        pattern = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        holds = (f"(m.content ILIKE {_literal('%' + pattern + '%')} ESCAPE '\\' "
                 f"OR (numnode(q.t) > 1 AND m.content_tsv @@ q.t))")
    return f"""WITH q AS MATERIALIZED (
        SELECT plainto_tsquery('english', {_literal(name)}) AS t,
               public.get_embedding({_literal(context)}, 'query') AS e
      ), hits AS MATERIALIZED (
        SELECT m.id, m.type, m.content, m.importance, m.created_at, m.embedding,
               m.source_attribution, m.force, m.speaker, m.production, m.minted_in
        FROM public.memories m CROSS JOIN q
        WHERE m.status = 'active' AND m.archived_at IS NULL AND {holds}
      )
      SELECT row_to_json(preview) FROM (
        SELECT h.id::text AS id, h.type::text AS type, left(h.content,500) AS content,
          round((1 - (h.embedding <=> q.e))::numeric, 4) AS score,
          h.importance, h.created_at::text, 'fts' AS source,
          COALESCE(NULLIF(h.source_attribution->>'ref',''),h.source_attribution->>'path') AS ref,
          h.source_attribution->>'source_store' AS source_store,
          h.force::text, h.speaker, h.production, h.minted_in,
          (SELECT count(*) FROM hits) AS matches,
          length(h.content)>500 AS truncated
        FROM hits h CROSS JOIN q
        WHERE h.embedding IS NOT NULL AND (h.embedding <=> q.e) <> 'NaN'::float8
        ORDER BY 1 - (h.embedding <=> q.e) DESC, h.id LIMIT {max(1, min(int(limit), 100))}
      ) preview"""


def word_rows(name, context, limit: int = WORD_ROWS, *, timeout: float = NAME_SECONDS,
              deadline: float | None = None, literal: bool = False) -> list[dict]:
    """The memories that hold `name`, nearest `context` first: one database call.

    hybrid_recall asks full-text search for every word of a query together, so
    a name among a message's other words matches nothing by text. Asked alone
    it does. Rows are recall_rows' rows with `score` as cosine similarity to
    `context` and `matches` as the number of memories that hold the name.

    The call waits `timeout` at most, and less when `deadline` (time.monotonic)
    leaves less; past the deadline the store is not asked at all. A call that
    could not complete, or a row without a count, raises RecallUnavailable, as
    recall_rows does: callers catch it for each lookup.
    """
    sql = word_sql(name, context, limit, literal=literal)
    if not sql:
        return []
    rows = parse_memory_rows(_run_sql(sql, timeout=timeout, deadline=deadline), max(1, min(int(limit), 100)))
    for row in rows:
        count = row.get('matches')
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise RecallUnavailable('Recall store returned a name lookup without a count')
    return rows


SHORT_NAME_CALLS = 6      # names looked up for one message
NAME_RARE = 20            # a name more memories than this hold is a common word
NAME_KEY = 5              # a name this many or fewer hold comes first, with the lower floor
NAME_FLOOR = 0.27         # cosine floor between a key name's memory and the message
NAME_FLOOR_COMMON = 0.35  # the floor for a name 6 to NAME_RARE memories hold
NAME_TAKE = 2             # memories kept for one name
# Model and vendor names: capitalised in every message about them, and held by far too
# many memories to be worth a lookup. A person's own name and the name they gave their
# instance are not known here: callers pass them as `common` (SILL_RECALL_COMMON_NAMES).
NAME_COMMON = frozenset(
    "sill claude codex chatgpt gemini opus sonnet anthropic openai llm llms ai ais code gpt".split()
)
NAME_STOP = frozenset(
    "the this that these those there then they them what when where which with from have "
    "your you and but for not are was were will would could should can its it's i'm i've "
    "here also just very some into about over after before because while she her him his who how why".split()
)
# First words of a sentence that are not half of a name: "Ask Ambrose" is not a pair.
NAME_STARTERS = frozenset(
    "actually add again all almost already although always another any anyway ask back basically "
    "being both bring call came check close come compare consider continue could currently dear "
    "did does doing done each either else enough even ever every everyone everything exactly "
    "feel find first follow found get give given giving going good got great had has having "
    "hello help hence hey hi honestly hope however imagine instead keep kept kind know known "
    "last later least leave let lets like likely list little look looking make making many maybe "
    "meanwhile might mind more most much must need neither never new next nice note nothing now "
    "okay old once one only open other otherwise our out own part perhaps pick please point "
    "probably put quite rather read reading really recall remember right run running said same "
    "saw say saying search see seem seems seen send sent set several share shared short show "
    "showing shown since small something sometimes soon sorry start started still stop such "
    "sure take taking talk tell thank thanks their think thinking though thought through today "
    "told tomorrow too took tried true try trying turn two under unless until upon use used "
    "using usually wait want wanted way well went wish without won wonder work working write "
    "writing wrong wrote yeah yep yes yesterday yet".split()
)
_NAME_TAG_RE = re.compile(r"</?pasted_content[^>\n]{0,200}>")
_NAME_URL_RE = re.compile(r"https?://\S+")
_NAME_PATH_RE = re.compile(r"(?<!\S)\S*[/\\`]\S*")
_NAME_WORD_RE = re.compile(r"[A-Za-z][\w'’-]{2,}")
_NAME_PAIR_RE = re.compile(r"\b([A-Z][\w'’-]{1,40}) (?=([A-Z][\w'’-]{1,40})\b)")
_CONTRACTION_RE = re.compile(r"(?:n['’]t|['’](?:re|ve|ll|d|m))$", re.I)


def _strip_possessive(word: str) -> str:
    return re.sub(r"['’]s$", "", word).strip("'-’")


def _is_name_token(word: str, lower: set, common) -> bool:
    if (not word or len(word) < 3 or word.lower() in NAME_STOP or word.lower() in lower
            or not word[:1].isupper()):
        return False
    if word.casefold() in common or word.startswith(("I'", "I’")) or (word.isupper() and len(word) > 4):
        return False
    return not _CONTRACTION_RE.search(word)


def _mid_sentence(doc: str, start: int) -> bool:
    before = doc[max(0, start - 3):start].rstrip(' "“(*')
    return bool(before) and before[-1] not in ".!?:\n#>="


def _mid_sentence_names(doc: str, lower: set[str], common, limit: int = 20) -> list[str]:
    """Capitalised in mid-sentence and never written in lower case in `doc`."""
    count, first, mid = {}, {}, set()
    for i, match in enumerate(_NAME_WORD_RE.finditer(doc)):
        word = _strip_possessive(match.group(0))
        if not _is_name_token(word, lower, common):
            continue
        if _mid_sentence(doc, match.start()):
            mid.add(word)
        count[word] = count.get(word, 0) + 1
        first.setdefault(word, i)
    return sorted((w for w in count if w in mid), key=lambda w: (-count[w], first[w]))[:limit]


def extract_rare_names(text, limit: int = SHORT_NAME_CALLS, common=()) -> list[tuple[str, str]]:
    """(search term, full name to group it with) for at most `limit` searches.

    A name is a word capitalised in mid-sentence that the message never writes
    in lower case. Two adjacent ones are one name, with a possessive stripped
    ("Ambrose Fenn's" is "Ambrose Fenn"), and the surname follows as a second
    try unless two distinct mid-sentence pairs share it. The first word of a
    sentence can pair with the name after it unless it is a common opener.
    "Tobias Wren doesn't..." gives "Tobias Wren", and "Ask Ambrose Fenn"
    still gives "Ambrose Fenn". A sentence-opening pair gets a second try
    only if no mid-sentence pair or earlier opening pair claimed the surname.

    On a reply line the half after " — " is the person's own and comes first;
    the half before it quotes what they are answering (the rule the long-message
    path uses). Paths, URLs, model and vendor names, and the words in `common`
    are left out. Only the first 2,000 characters are read.
    """
    if not isinstance(text, str) or not text.strip() or limit <= 0:
        return []
    common = NAME_COMMON | {word.casefold() for word in common if isinstance(word, str)}
    cleaned = _NAME_PATH_RE.sub(" ", _NAME_URL_RE.sub(" ", _NAME_TAG_RE.sub(" ", text[:2000])))
    own_parts, quoted_parts = [], []
    for line in cleaned.split("\n"):
        if " — " in line:
            quoted, own = line.split(" — ", 1)
            quoted_parts.append(quoted)
            own_parts.append(own)
        else:
            own_parts.append(line)

    def plan(segment: str) -> list[tuple[str, str]]:
        lower = set(re.findall(r"\b[a-z][\w'-]+", segment))
        found = _mid_sentence_names(segment, lower, common)
        if not found:
            return []
        found_set = set(found)
        pairs, openers, first_positions = [], [], set()
        fallback: dict[str, str] = {}
        for match in _NAME_PAIR_RE.finditer(segment):
            a, b = map(_strip_possessive, match.groups())
            if b not in found_set:
                continue
            pair = f"{a} {b}"
            if _mid_sentence(segment, match.start(1)):
                if a in found_set:
                    pairs.append(pair)
                    fallback[pair] = b
                    first_positions.add(match.start(1))
            elif _is_name_token(a, lower, common) and a.lower() not in NAME_STARTERS:
                openers.append((match.start(2), pair, b))
        for position, pair, surname in openers:
            # In "Pester Ambrose Fenn" this very Ambrose already starts a pair.
            if position in first_positions:
                continue
            pairs.append(pair)
            # Search "Remind Fenn" without displacing a more certain pair.
            if surname not in fallback.values():
                fallback[pair] = surname
        for pair in dict.fromkeys(pairs):
            a, b = pair.split(" ", 1)
            at = next((i for i, w in enumerate(found) if w in (a, b)), len(found))
            found = [w for w in found if w != a and w != b]
            found.insert(min(at, len(found)), pair)
        tries = [(name, name) for name in found]
        return tries + [(fallback[name], name) for name in found if name in fallback]

    # Check both halves before applying the lookup limit. The second person
    # may be in the quoted half or outside the first few searches.
    tries = plan("\n".join(own_parts)) + plan("\n".join(quoted_parts))
    surnames: dict[str, set[str]] = {}
    for term, name in tries:
        if term != name:
            surnames.setdefault(term.casefold(), set()).add(name.casefold())
    out, seen = [], set()
    for term, name in tries:
        if term in seen or (term != name and len(surnames[term.casefold()]) > 1):
            continue
        seen.add(term)
        out.append((term, name))
        if len(out) >= limit:
            break
    return out


def counted_rows(found) -> list[dict]:
    """The rows of a name or phrase lookup that carry an id, a count of holders and a
    finite nearness; anything else an injected lookup answered is dropped."""
    if not isinstance(found, list):
        return []
    out = []
    for row in found:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            continue
        try:
            matches, score = int(row["matches"]), float(row["score"])
        except (KeyError, TypeError, ValueError):
            continue
        if matches >= 1 and math.isfinite(score):
            out.append(dict(row, matches=matches, score=score))
    return out


def _named_rows(text: str, words, lookups: int, common, deadline: float | None, tally):
    """[(search term, whether few memories hold it, its rows over the floor)] for a message.

    Each name is looked up alone with `words(name, context=...)`, MAX_WORKERS at a
    time, beside the opening of the message: the very string fused_subqueries()
    asks with, which the fast lane has just embedded as a query. A lookup that
    raises loses its own name and nothing else.
    """
    looks = extract_rare_names(text, lookups, common)
    context = text[:500].strip()
    if not looks or not context:
        return []
    if deadline is not None and deadline <= time.monotonic():
        for _ in looks:
            tally.record(RecallUnavailable("Recall deadline exceeded"))
        return []

    def look(job):
        try:
            return counted_rows(words(job[0], context=context))
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        answers = list(pool.map(look, looks))
    # Group by full name to prefer its results, but label each row with the
    # actual search term. A surname alone cannot identify the person.
    by_name: dict[str, tuple[str, list[dict]]] = {}
    for (term, name), found in zip(looks, answers):
        if found:
            by_name.setdefault(name, (term, found))
    out = []
    for term, found in by_name.values():
        if found[0]["matches"] > NAME_RARE:
            continue
        key = found[0]["matches"] <= NAME_KEY
        floor = NAME_FLOOR if key else NAME_FLOOR_COMMON
        rows = [row for row in found if row["score"] >= floor][:NAME_TAKE]
        if rows:
            out.append((term, key, rows))
    return out


def fused_recall(text: str, previous: str = '', fetch=recall_rows,
                 keywords: list[str] | None = None, limit: int = 5,
                 fast_min_similarity: float = .25, *, deadline: float | None = None,
                 words=None, name_lookups: int = SHORT_NAME_CALLS, common_names=(),
                 log=None, ordinary_rows: list[dict] | None = None,
                 tally: QueryTally | None = None) -> list[dict]:
    """Fuse distinct lanes with RRF k=60, retaining the selected row's score.

    Production uses at most four bounded child transports and one overall
    deadline. An injected fetch is a synchronous cooperative offline seam:
    callers must return; arbitrary Python callbacks cannot safely be cancelled.

    With `words` (in production word_rows, bound to the caller's deadline) the
    names in the message are looked up one by one as well, up to `name_lookups`
    of them (extract_rare_names; `common_names` are left out). A name more than
    NAME_RARE memories hold brings nothing. Up to NAME_TAKE memories near enough
    to the message join the fusion for each other name, each row carrying `name`
    and, when only the lookup found it, cosine similarity as its `score`. If
    fusion leaves the best of them out, it is given the last of `limit` places.
    At a limit of one, ordinary recall keeps its first row and skips the name
    searches. If it found nothing, the best qualifying name match fills the
    empty place. Names are also skipped when every lane failed or the deadline
    has passed. A failed lookup loses its own name. A fault in this half is
    reported to `log` and leaves the fusion as it was. Without `words` nothing
    here changes.

    If supplied, `ordinary_rows` receives the original top previews so the
    hook can restore them on a failed content fetch without repeating recall.
    """
    if not text.strip() or limit <= 0:
        return []
    tally = tally or QueryTally()
    jobs = [(fn,q) for q in fused_subqueries(text,previous,keywords)
            for fn in ('fast','hybrid')]
    if deadline is not None and deadline <= time.monotonic():
        for _ in jobs:
            tally.record(RecallUnavailable("Recall deadline exceeded"))
        raise RecallUnavailable("Recall deadline exceeded")
    options = {'limit': FUSED_POOL, 'fast_min_similarity': fast_min_similarity}
    if fetch is not recall_rows:
        try:
            parameters = inspect.signature(fetch).parameters
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
                options = {key:value for key,value in options.items() if key in parameters}
        except (TypeError, ValueError):
            options = {}  # Historical two-positional-argument injection seam.
    def one(job):
        try:
            return tally.query(fetch, *job, **options)
        except Exception:
            return None
    if fetch is recall_rows:
        deadline = min(deadline, time.monotonic() + FUSION_TIMEOUT) if deadline is not None else time.monotonic() + FUSION_TIMEOUT
        def bounded(job):
            _deadlines.value = deadline
            try:
                return one(job)
            finally:
                del _deadlines.value
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            ranked_lists = list(pool.map(bounded, jobs))
    else:
        ranked_lists = [one(job) for job in jobs]
    if all(rows is None for rows in ranked_lists):
        raise RecallUnavailable('All recall lanes failed')
    scores, records = {}, {}
    for rows in ranked_lists:
        seen = set()
        for row in rows or []:
            mid = row['id']
            if mid in seen:
                continue
            seen.add(mid)
            scores[mid] = scores.get(mid,0) + 1/(FUSION_K + len(seen))
            records.setdefault(mid,row)
    ordered = sorted(scores, key=lambda mid: (-scores[mid], mid))[:limit]
    if ordinary_rows is not None:
        ordinary_rows.extend(records[mid] for mid in ordered)
    name_of, best_named = {}, []
    if callable(words) and name_lookups > 0 and (limit > 1 or not ordered):
        try:
            fused_scores, fused_records = dict(scores), dict(records)
            for name, key, rows in _named_rows(text, words, name_lookups, common_names, deadline, tally):
                for rank, row in enumerate(rows, 1):
                    mid = row['id']
                    # A memory recall found as well is lifted; one only the name found joins the list.
                    lift = 2/(FUSION_K + 1) if mid in scores else 0
                    fused_scores[mid] = fused_scores.get(mid,0) + lift + 1/(FUSION_K + rank)
                    fused_records.setdefault(mid,row)
                    name_of.setdefault(mid,name)
                    best_named.append((not key, -row['score'], mid))
            if best_named:
                best = min(best_named)[2]
                if limit > 1:
                    ordered = sorted(fused_scores, key=lambda mid: (-fused_scores[mid], mid))[:limit]
                # At a limit of one the only place is still empty.
                if best not in ordered:
                    ordered = ordered[:limit-1] + [best]
                records = fused_records
        except Exception as exc:
            name_of = {}
            if callable(log):
                log(f'Name lookups error: {type(exc).__name__}')
    return [dict(records[mid],name=name_of[mid]) if mid in name_of else records[mid] for mid in ordered]
