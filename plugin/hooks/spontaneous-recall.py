#!/usr/bin/env python3
# Ported from agi-memory .claude/hooks/spontaneous-recall.py (2026-08-04).
"""
Hook: Spontaneous memory recall on UserPromptSubmit.
Queries sill (Postgres + pgvector) for relevant context before the agent responds.

Protocol: Think -> Recall -> Think more -> Remember
This hook handles the "Recall" step by injecting relevant memories.

Queries two sources:
1. sill (hybrid_recall / fast_recall) - semantic memories via vector + full-text search.
   A typed message over 2,000 characters is recalled for passage by passage
   (_recall_passages.py); anything shorter through recall_core.fused_recall(),
   which also looks up each rare name in the message by itself. A phrase the
   person put in quotation marks is looked up alone too (_recall_phrases.py).
2. episodic-memory (optional, a separate plugin) - a few lines of earlier conversations.
   The plugin is found by itself where Claude Code records it; SILL_EPISODIC_MEMORY_PATH
   overrides that or switches it off. A search that is switched on and cannot run says so
   once a session (scripts/conversation_search.py, docs/conversation-search.md).

Every prompt also gets a one-line [TIME] header. Its gap and count are the
session's own, read from its transcript (_session_clock.py).

The first line of what the assistant is told, ahead of everything else, is one
[IDENTITY] line: the name this instance was given, the person it works with
and where its charter is, read from the identity card
(backend/scripts/identity_card.py) and from nothing else. No card, or a card
with neither name nor person, adds no line.
"""
import json
import sys
import re
import subprocess
import os
import time
from datetime import datetime
from pathlib import Path
from _store import core
import _store
from scripts import bounded_json
from _harness import hook_session_id, hook_session_path_key, own_words, typed_text
from _recall_state import record_shown

try:  # this session's own clock, read from its transcript (the module must never break a prompt)
    import _session_clock as session_clock
except Exception:
    session_clock = None

try:  # recall for a long message, passage by passage (same rule)
    import _recall_passages as recall_passages
except Exception:
    recall_passages = None

_identity_fault = None
try:  # who this session is, from the identity card (same rule)
    from scripts import identity_card
except Exception as exc:
    identity_card = None
    _identity_fault = type(exc).__name__  # for the log, not yet defined here: see identity_header()

_phrases_fault = None
try:  # a phrase in quotation marks, looked up by itself (same rule)
    import _recall_phrases as recall_phrases
except Exception as exc:
    recall_phrases = None
    _phrases_fault = type(exc).__name__  # for the log, not yet defined here: see _with_quoted_phrases()

# The shipped hook command has a 45-second host timeout. Reserve five
# seconds for process startup and cleanup, result formatting and delivery.
_SUBPROCESS_DEADLINE = time.monotonic() + 40


def _run_with_budget(args, *, timeout: float, **kwargs):
    remaining = _SUBPROCESS_DEADLINE - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(args, 0)
    return subprocess.run(args, timeout=min(timeout, remaining), **kwargs)


_SILL_LOG_DIR = Path(os.environ.get("SILL_LOG_DIR", "/tmp"))
LOG_FILE = _SILL_LOG_DIR / "spontaneous-recall.log"


def _env_int(name: str, default: int, maximum: int) -> int:
    """Read a bounded integer setting, using the default for invalid values."""
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return value if 0 <= value <= maximum else default


MAX_MEMORIES = _env_int("SILL_RECALL_MAX_MEMORIES", 5, 50)
MAX_CONVERSATIONS = _env_int("SILL_RECALL_MAX_CONVERSATIONS", 2, 50)
MIN_QUERY_LENGTH = _env_int("SILL_RECALL_MIN_QUERY_LENGTH", 20, 10_000)
FAST_MIN_SCORE = _store.recall_min_similarity()
# A name, or a phrase in quotation marks, is also looked up by itself. Zero turns either off.
NAME_LOOKUPS = _env_int("SILL_RECALL_NAME_LOOKUPS", 6, 6)
QUOTED_LOOKUPS = _env_int("SILL_RECALL_QUOTED_LOOKUPS", 4, 4)
# Capitalised words that are not worth a lookup in this store: the person's own name, the
# name they gave their instance. Commas or spaces between them; case does not matter.
COMMON_NAMES = tuple(word for word in re.split(r"[,\s]+", os.environ.get("SILL_RECALL_COMMON_NAMES", "")) if word)

# Quiet mode hides the visible result list. The time header, failure warning,
# and model context still appear.
QUIET_TUI = os.environ.get("SILL_RECALL_QUIET", "").strip().lower() in ("1", "true", "yes")

MIN_TOPICAL_KEYWORDS = 3  # Lever 1: skip process-only messages
LONG_MESSAGE_CHARS = 2000  # past this a typed message is recalled for passage by passage
# Claude Code replaces a hook's additionalContext over 10,000 characters with a file path
# and a 2,000-character preview, and does not ask the model to read the file. Stay under.
CONTEXT_CAP = 9500
# Limits in UTF-16 units. Even with no rows left to drop, all five parts
# and their separators must fit. A full card takes fewer than 1,300 units.
IDENTITY_ROOM, NOTICE_ROOM, TIME_ROOM = 1300, 3000, 1000
STORE_ROOM, SEARCH_ROOM = 1200, 2900
# Conversation search through the episodic-memory plugin (optional). Where the plugin
# and its index are is decided at each search, in scripts/conversation_search.py.
_conversation_module_fault = None
try:  # the module must never break a prompt
    from scripts import conversation_search
except Exception as exc:
    conversation_search = None
    _conversation_module_fault = type(exc).__name__  # logged when a search is first wanted
# The lowest match, in the plugin's per cent, that is shown. Zero shows every result.
MIN_CONVERSATION_MATCH = _env_int("SILL_RECALL_MIN_CONVERSATION_MATCH", 70, 100)
# The most seconds one search may take, from 1 through 30. Why the default is what it
# is stands beside it, at DEFAULT_SEARCH_SECONDS in scripts/conversation_search.py.
_conversation_default_seconds = getattr(conversation_search, "DEFAULT_SEARCH_SECONDS", 10)
CONVERSATION_SECONDS = (_env_int("SILL_RECALL_CONVERSATION_SECONDS", _conversation_default_seconds, 30)
                        or _conversation_default_seconds)


def log(message: str):
    """Append a timestamped entry to the log file.

    Never raises, and keeps a line whose text will not encode (a prompt can
    carry a lone surrogate). The log holds the opening of each prompt recalled
    for, so it is its owner's alone: created that way, and narrowed when an
    earlier version of this hook created it readable by everyone.
    """
    try:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(LOG_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8", errors="backslashreplace") as f:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
            f.write(f"{timestamp} | {message}\n")
    except Exception:
        pass


def identity_header() -> str:
    """The [IDENTITY] line for this session, or "" when the card gives nothing to say.

    identity_card finds the card as `sill identity` does (SILL_STATE_DIR, then
    XDG_STATE_HOME, then ~/.local/state/sill), in this process's environment: the
    client's, which need not be the shell's where the card was written. So when
    there is a card the log says where this hook found it and what it made of it,
    by kind and never by name. With no card nothing is logged: a prompt in a home
    that has none writes to the log exactly what it wrote before this line existed.
    Whatever goes wrong, the prompt goes on without the line.
    """
    if identity_card is None:
        log(f"Identity module not loaded: {_identity_fault}")
        return ""
    try:
        line, found = identity_card.session_identity()
        if found != "no card":
            log(f"Identity card: {found} ({identity_card.identity_path()})")
        return line
    except Exception as exc:
        log(f"Identity line error: {type(exc).__name__}")
        return ""


def typed_body(prompt: str) -> str:
    """What the person typed, out of any wrapper a front-end put round it (the Claude
    desktop app's <pasted_content>, Cursor's <timestamp>/<user_query>, Codex's
    "# Files mentioned by the user")."""
    return typed_text(prompt) or prompt


def squeeze(text: str, room: int = NOTICE_ROOM) -> str:
    """Shorten a notice without splitting a pair of UTF-16 units."""
    if len(text) <= room and _units(text) <= room:
        return text
    ending = " … [cut to fit the hook's context]"
    prefix = text[:room].encode("utf-16-le", "surrogatepass")[:2 * (room - _units(ending))]
    return prefix.decode("utf-16-le", "ignore") + ending


def _units(text: str) -> int:
    """Length as Claude Code is likely to count it: UTF-16 units (an emoji is two)."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


queries = core.QueryTally()
full_text_error = ""


def store_note(found, shown):
    failed, asked = queries.failed, queries.asked
    previews = shown and full_text_error
    if not failed and not previews:
        return "", ""
    if not failed:
        block = "[RECALL INCOMPLETE]"
        line = "[sill] Store recall incomplete:"
    elif failed == asked:
        subject = ("This message's one memory query" if asked == 1
                   else f"All {asked} of this message's memory queries")
        block = (f"[RECALL UNAVAILABLE] {subject} failed, so no stored memory could be looked up. "
                 "The absence of memories here says nothing about what is stored.")
        line = "[sill] Store recall failed."
    else:
        detail = ("The memories shown are what the other queries found; any that only the failed queries "
                  "would have found are not here." if shown else
                  "The other queries found memories that did not fit here; what the failed ones would "
                  "have found is not known." if found else
                  "The other queries found nothing; what the failed ones would have found is not known.")
        block = f"[RECALL INCOMPLETE] {failed} of this message's {asked} memory queries failed. {detail}"
        line = f"[sill] Store recall incomplete: {failed} of {asked} queries failed."
    if previews:
        block += (" The full text of these memories could not be fetched, so each is shown as a preview "
                  "of its opening and may be cut short. A memory that only a name or phrase lookup found "
                  "may be missing.")
        reason = "full text could not be fetched; previews are shown."
        line += " " + (reason.capitalize() if failed else reason)
    return squeeze(f"{block}\nLog: {LOG_FILE}", STORE_ROOM), f"{line} See {LOG_FILE} for details."


def _passage_rows(prompt, deadline):
    """Memories for a long message, every call bounded by `deadline`.

    [] if the passage module itself breaks, so the opening of the message is still
    asked. A store that could not answer raises, as fused_recall() does.
    """
    def fetch(fn, query_text):
        return queries.query(core.recall_rows, fn, query_text, core.FUSED_POOL,
                                fast_min_similarity=FAST_MIN_SCORE, deadline=deadline)
    try:
        return recall_passages.passage_recall(typed_body(prompt), fetch=fetch, limit=MAX_MEMORIES, log=log)
    except core.RecallUnavailable:
        raise
    except Exception as exc:
        log(f"Passage recall error: {type(exc).__name__}")
        return []


def _question_window(hits, spans, length, near, width=140):
    """Prefer unseen near words, unseen far words, then all near and all far.

    A window first gains a word when its right edge reaches that word's
    end. Test those positions in order so the earliest wins a tie.
    """
    shown = {word for a, b, word in hits if any(start <= a and b <= end for start, end in spans)}
    best, most = None, (0, 0, 0, 0)
    for (_, left), (right, _) in zip(spans, spans[1:] + [(length, length)]):
        first = 0
        for i, (a, b, _) in enumerate(hits):
            if a < left:
                first = i + 1
                continue
            if b > right:
                break
            start = max(left, b - width)
            while first <= i and hits[first][0] < start:
                first += 1
            inside = {word for _, _, word in hits[first:i + 1]}
            close, far = inside & near, inside - near
            score = (len(close - shown), len(far - shown), len(close), len(far))
            if score > most:
                # Keep every counted word inside, with a third of the spare room before
                # the first and the rest after the last: an answer often follows its words.
                spare = width - (b - hits[first][0])
                begin = max(left, hits[first][0] - spare // 3)
                finish = min(begin + width, right)
                best, most = (max(left, min(begin, finish - width)), finish), score
    return best


def _title_windows(flat, titles, name):
    """Reserve the opening and any name window before placing the titles."""
    spans = [(0, 120)]
    name_match = None
    name_windows = []
    if name:
        name_match = re.search(re.escape(name), flat, re.I)
        if name_match and name_match.start() < 120 < name_match.end():
            spans.append((name_match.start(), name_match.start() + 140))
        else:
            terms = [name] if name_match else name.split()
            name_windows = core.focus_windows(flat, terms)[1:]
            spans.append(name_windows[0])

    for a, b in titles:
        if any(start <= a and b <= end for start, end in spans):
            continue
        # Leave twice as much context after the title as before it.
        start = min(a, max(120, a - (140 - (b - a)) // 3))
        spans.append((start, min(len(flat), start + 140)))

    if len(spans) == 2:
        spans.extend(name_windows[1:])
    if len(spans) <= 3:
        return spans

    # Several distant titles can exhaust both windows. Reserve the
    # literal matches first, shortening the opening only if necessary.
    matches = titles.copy()
    room = 406 - sum(b - a + 3 for a, b in matches)
    if name_match and len(name) + 3 < room:
        matches.append(name_match.span())
        room -= len(name) + 3
    head = min(120, room)
    margin = (room - head) // len(matches)
    return [(0, head)] + [(max(0, a - margin // 3), b + margin - margin // 3) for a, b in matches]


def _phrase_snippet(content, phrases, sentence="", name=None, neighbours=""):
    """Show the opening, intact titles and the densest parts of the answer."""
    flat = " ".join((content or "").split())
    if len(flat) <= 400:
        return flat

    near = _hint_words(sentence)
    far = _hint_words(neighbours) - near
    titles, scattered = [], set()
    for phrase in phrases:
        words = _hint_words(phrase)
        near -= words
        far -= words
        title = " ".join(phrase.split())
        match = re.search(rf"(?<!\w){re.escape(title)}(?!\w)", flat, re.I)
        if match:
            titles.append(match.span())
        else:
            scattered.update(words)
    near.update(scattered)

    spans = _title_windows(flat, titles, name)
    if len(spans) < 3:
        # Use offsets in the original text. A window edge can cut a word
        # in two, and a fragment must never score as a whole word.
        question = near | far
        forms = {word.casefold(): root for word in extract_keywords(flat, max_keywords=len(flat))
                 if (root := _hint_word(word)) in question}
        hits = [(m.start(), m.end(), word) for m in re.finditer(r"\b\w+(?:-+\w+)*\b", flat)
                if (word := forms.get(m[0].casefold()))]
        if not hits:
            for a, b in core.focus_windows(flat, core.extract_keywords(sentence))[1:]:
                if len(spans) < 3 and all(b <= start or a >= end for start, end in spans):
                    spans.append((a, b))
        while hits and len(spans) < 3:
            # A stretch that holds a word of the phrase's own sentence comes before any that
            # holds only words of the sentences beside it, and is placed by its own words.
            # Measured: with the two ranks scored together, words from a neighbouring sentence
            # took stretches from the sentence that asked, and the answer showed less often.
            close = [hit for hit in hits if hit[2] in near]
            window = (_question_window(close, sorted(spans), len(flat), near) if close else None) \
                or _question_window([hit for hit in hits if hit[2] not in near], sorted(spans), len(flat), near)
            if not window:
                break
            spans.append(window)
        if len(spans) == 1:
            return core.focus_snippet(flat, [])

    # A title may straddle the opening or overlap another title.
    merged = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return " … ".join(flat[a:b] for a, b in merged)


def _memory_snippet(content, keywords, name, phrases, passage, phrase_context=None, neighbours=""):
    if phrases:
        if passage:
            neighbours += " " + passage
        return _phrase_snippet(content, phrases, phrase_context or "", name, neighbours)
    if isinstance(name, str) and name.strip():
        whole = name.strip().lower() in re.sub(r"\s+", " ", content or "").lower()
        terms = [name.strip()] if whole else name.split()
        return core.focus_snippet(content, terms)
    return core.focus_snippet(content, core.extract_keywords(passage) if passage else (keywords or []))


def _lookup(kind, deadline, literal=False):
    """recall_core.word_rows for one name or one quoted phrase, bound to the retrieval
    deadline: it waits NAME_SECONDS at most, less when the window has less left, and is
    not started at all once the window has closed. These lookups are an extra. Whoever
    calls this catches its failure and keeps the other rows. Count the failure
    here before the caller handles it."""
    def words(name, context=''):
        try:
            if deadline <= time.monotonic():
                error = core.RecallUnavailable("Recall deadline exceeded")
                queries.record(error)
                raise error
            return queries.query(core.word_rows, name, context, timeout=core.NAME_SECONDS,
                                 deadline=deadline, literal=literal)
        except core.RecallUnavailable:
            log(f'{kind} lookup could not complete')
            raise
        except Exception as exc:
            log(f'{kind} lookup error: {type(exc).__name__}')
            raise
    return words


def _with_quoted_phrases(rows, prompt, deadline, labels, neighbours):
    """The rows, and after them what a phrase the person put in quotation marks points to.

    Only for a prompt a person typed, and only inside the retrieval window. Whatever
    goes wrong here, a store that could not answer the lookup included, the rows come
    back as they were. A failed lookup still counts toward the incomplete notice.

    A phrase module that would not import is said in the log, by the kind of its fault,
    the first time the lookup is wanted. Without that line the lookup is off for good
    and the log reads as it does for a message with no quoted phrase.
    """
    global _phrases_fault
    if QUOTED_LOOKUPS <= 0:
        return rows
    if recall_phrases is None:
        if _phrases_fault:
            log(f'Quoted-phrase module not loaded: {_phrases_fault}')
            _phrases_fault = None
        return rows
    try:
        body = typed_text(own_words(prompt))
        if body is None:
            return rows
        extra = recall_phrases.quoted_rows(
            body, _lookup('Quoted-phrase', deadline, literal=True),
            shown=[row.get('id') for row in rows], lookups=QUOTED_LOOKUPS,
            labels=labels, neighbours=neighbours)
        if labels:
            log(f"Quoted phrases matched: {len({phrase for matches in labels.values() for phrase in matches})}")
        return rows + extra
    except Exception as exc:
        labels.clear()
        log(f'Quoted-phrase lookup error: {type(exc).__name__}')
        return rows


# Retrieval and ranking belong to the shared core; hooks select and display.
def query_memories_vector(prompt, keywords=None):
    """Recall for the prompt: passage by passage when it is long, else fused_recall().

    fused_recall() reads the first 500 characters of a message and eight keywords,
    which is most of a short message and little of a long one. If the passage
    module is missing or finds nothing, the opening of the message is still asked.
    fused_recall() also looks up each rare name in the message by itself, and a
    phrase in quotation marks is looked up alone here, for a short message and a long
    one alike; every such lookup shares the one retrieval deadline below.
    None means the store could not answer.
    """
    global full_text_error
    full_text_error = ""
    if MAX_MEMORIES <= 0:
        return []
    try:
        # One deadline for every retrieval call, however the message is asked. With the
        # store hung each call waits out its time: passage by passage and then the
        # opening would be two waits.
        deadline = min(_SUBPROCESS_DEADLINE-7, time.monotonic()+15)
        rows = []
        previous = ""
        if len(prompt) > LONG_MESSAGE_CHARS and recall_passages is not None:
            rows = _passage_rows(prompt, deadline)
            if not rows and deadline - time.monotonic() < 1:
                # The passages may all have answered. Count the opening's
                # unstarted lanes just as fused_recall does at its deadline.
                previous = core.previous_turn(input_data.get('transcript_path', ''))
                for _ in core.fused_subqueries(prompt, previous, keywords):
                    for _ in ('fast', 'hybrid'):
                        queries.record(core.RecallUnavailable("Recall deadline exceeded"))
                log('Passage recall ran out of time; the message is not asked a second time')
                return []
            if not rows:
                log('Passage recall found nothing; asking with the opening of the message')
        if rows:
            ordinary_rows = rows
            keywords = None  # Each row uses the keywords of its own part.
        else:
            # Save the original ranking too. A name can displace its last row.
            ordinary_rows = []
            previous = core.previous_turn(input_data.get('transcript_path', ''))
            rows = core.fused_recall(prompt, previous,
                keywords=keywords, limit=MAX_MEMORIES, fast_min_similarity=FAST_MIN_SCORE,
                deadline=deadline, words=_lookup('Name', deadline) if NAME_LOOKUPS else None,
                name_lookups=NAME_LOOKUPS, common_names=COMMON_NAMES, log=log,
                ordinary_rows=ordinary_rows, tally=queries)[:MAX_MEMORIES]
        # quoted_rows also puts its first phrase in 'name'. Remember which
        # rows really had a name before the phrase lookup added any.
        named = {row['id']: row['name'] for row in rows if row.get('name')}
        if named:
            log(f"Names matched: {len(set(named.values()))}")
        phrase_labels, neighbours = {}, {}
        rows = _with_quoted_phrases(rows, prompt, deadline, phrase_labels, neighbours)
    except core.RecallUnavailable as exc:
        if not queries.failed:
            queries.record(exc)
        log('Recall queries failed')
        return None
    try:
        contents = core.full_contents([r['id'] for r in rows], deadline=_SUBPROCESS_DEADLINE-4)
    except Exception as exc:
        # Even a decoding error in an extra row must leave ordinary recall intact.
        full_text_error = type(exc).__name__
        source = "ordinary recall" if ordinary_rows else "name and phrase"
        # The store's own first line, as a failed query's is logged; never the exception's text.
        detail = " ".join(str(getattr(exc, "diagnostic", "") or "").split())
        log(f'Full content fetch failed ({full_text_error}{": " + detail if detail else ""}). Using {source} previews.')
        rows, contents = ordinary_rows or rows, {}
    results = []
    for row in rows:
        content = contents.get(row['id'], row['content'])
        # Keep phrase labels on restored ordinary previews too.
        labels = phrase_labels.get(row['id'], {})
        phrases = list(labels)
        context = " ".join(dict.fromkeys(labels.values()))
        adjacent = " ".join(dict.fromkeys(neighbours[phrase] for phrase in phrases))
        name = named.get(row['id']) if row.get('name') else None
        snippet = _memory_snippet(content, keywords, name, phrases, row.get('passage_text'), context, adjacent)
        result = dict(row, content=snippet)
        if previous:
            result['used_previous'] = True
        if row.get('is_name_list'):
            # Keep literal matches too. A name such as May can be a stop word.
            terms = _hint_words(content or "")
            result['passage_names'] = [
                word for word in row['passage_text'].split()
                if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", content or "", re.I) or _hint_words(word) & terms
            ]
        if phrases:
            result['phrases'] = phrases
        results.append(result)
    return results


extract_keywords = core.extract_keywords


conversation_fault = None     # the last search's Outcome when it could not run
conversation_paused = False   # whether that fault began this session's pause


def _run_conversation_search(args, *, timeout: float, **kwargs):
    """Run the plugin's command inside this hook's own deadline.

    Not through _run_with_budget: the plugin's command starts the real search as its
    child, and when the time is up everything it started has to be stopped with it
    (conversation_search.run_stopping_all)."""
    remaining = _SUBPROCESS_DEADLINE - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(args, 0)
    return conversation_search.run_stopping_all(args, timeout=min(timeout, remaining), **kwargs)


def _conversation_context() -> tuple:
    """(the payload; which client sent it; this session's key for a file name, or None;
    the folder of the project the client was started in, or None; the names this
    session's own conversation may be filed under).

    A Codex prompt is read by what Codex sent and nothing else. A Codex session
    started from inside Claude Code inherits Claude Code's session id and project
    folder in its environment, and they are another session's.
    """
    from _harness import detect

    payload = globals().get("input_data")
    payload = payload if isinstance(payload, dict) else {}
    codex = detect(payload) == "codex"
    cwd = payload.get("cwd")
    project = (None if codex else os.environ.get("CLAUDE_PROJECT_DIR")) or (
        cwd if isinstance(cwd, str) and cwd.strip() else None)
    own = [payload.get("session_id")] + ([] if codex else [os.environ.get("CLAUDE_CODE_SESSION_ID")])
    key = hook_session_path_key(hook_session_id(payload, env=os.environ))
    return payload, ("codex" if codex else "claude-code"), key, project, own


def search_episodic_memory(query: str) -> list[dict]:
    """A few lines of earlier conversations, from the episodic-memory plugin.

    [] when the search is off, the plugin is not installed or has no index yet, or
    nothing cleared the floor. [] too when the search is switched on and could not
    run; `conversation_fault` then holds why, for conversation_search_note().

    A search is made only for a session this hook can name and can keep notes for
    (conversation_search.begin_search): before it asks, it writes down that the
    session is asking. A search that used its whole allowance, or never came back,
    is the last one its session makes, so a slow search holds up one prompt of a
    session at most; `conversation_paused` says that this prompt began that pause.
    With no session id there is nothing to remember a pause by, and nothing to tell
    the session's own conversation from an earlier one, so no search is made. Every
    failure also leaves a record beside the log for `sill conversations check`,
    which cannot see this hook's environment by itself.
    """
    global conversation_fault, conversation_paused, _conversation_module_fault
    conversation_fault, conversation_paused = None, False
    if conversation_search is None:
        if MAX_CONVERSATIONS and _conversation_module_fault:
            log(f"Conversation search module not loaded: {_conversation_module_fault}")
            _conversation_module_fault = None
        return []
    if MAX_CONVERSATIONS == 0:
        return []
    asking = []     # holds the session's key while this prompt's note that it is asking stands
    wanted = False  # from the moment a search is about to be made, whatever stops it is said
    try:
        payload, client, key, project, own = _conversation_context()

        def gate():
            nonlocal wanted
            word, why = conversation_search.begin_search(_SILL_LOG_DIR, key)
            if word == "go":
                asking.append(key)
                wanted = True
                return None
            if word == "no-notes":
                return "notes", str(_SILL_LOG_DIR), why
            return ("lost",) if word == "lost" else ("", word)

        outcome = conversation_search.search(
            query, limit=MAX_CONVERSATIONS, run=_run_conversation_search, timeout=CONVERSATION_SECONDS,
            project=project, gate=gate)
        came_back = datetime.now().astimezone()
        paused = bool(asking) and conversation_search.end_search(
            _SILL_LOG_DIR, asking.pop(), slow=outcome.fault == "timeout")
        if outcome.fault:
            # Never the plugin's stderr or an exception's text: either can hold the
            # query, and the query is the person's message.
            detail = {"exit": f"failed (exit {outcome.detail})", "timeout": "timed out",
                      "no-time": "had no time left in this hook's own allowance",
                      "lost": "not made: an earlier search in this session never came back",
                      "notes": f"not made: no note could be written beside this log ({outcome.why})",
                      "error": f"error: {outcome.detail}"}.get(outcome.fault, f"could not run ({outcome.fault})")
            log(f"Episodic search {detail}")
            conversation_fault = outcome
            conversation_paused = paused or outcome.fault == "lost"
            if conversation_paused:
                log("Conversation search paused for this session")
            conversation_search.record_hook_fault(
                _SILL_LOG_DIR, client, outcome, paused=conversation_paused, now=came_back, project=project)
            return []
        if outcome.skipped:
            if outcome.skipped == "no-index" and key:
                # Tell the session once. No command failed, so leave no failure
                # record that would still need clearing after the first sync.
                conversation_fault = outcome
            why = {"no-index": "the plugin has no index yet",
                   "paused": "paused for this session after a search that did not finish in time",
                   "busy": "another prompt of this session is searching now",
                   "no-session": "this prompt names no session, so its own conversation could not be told "
                                 "from an earlier one",
                   "unreadable": "Claude Code's record of the plugin could not be read for certain "
                                 f"({getattr(outcome.plugin, 'why', '')})",
                   "elsewhere": "the plugin is installed for another project only"}.get(outcome.skipped)
            if why:
                log(f"Episodic search skipped: {why}")
            return []
        # It ran: an earlier failure is past.
        conversation_search.record_hook_ran(
            _SILL_LOG_DIR, client, command=getattr(outcome.plugin, "cli", None) or "", now=came_back)
        transcript = payload.get("transcript_path")
        chosen, dropped = conversation_search.select(
            outcome.results, limit=MAX_CONVERSATIONS, floor=MIN_CONVERSATION_MATCH,
            session_ids=own, transcript_path=transcript if isinstance(transcript, str) else "")
        if outcome.unread:
            dropped["unread"] = outcome.unread
        if dropped:
            log(f"Episodic search left out: {dropped}")
        return chosen
    except Exception as e:
        # By kind only. The exception's own text can hold the command (a timeout's
        # does), and the command holds the query: the person's message.
        log(f"Episodic search error: {type(e).__name__}")
        if asking:
            conversation_search.end_search(_SILL_LOG_DIR, asking.pop(), slow=False)
        if wanted:
            # A search was being made, so this is a search that could not run, and is said.
            conversation_fault = conversation_search.Outcome(fault="error", detail=type(e).__name__)
        return []


def conversation_search_note(session_id) -> tuple[str, str]:
    """(the model's line, the person's line) when the last conversation search could not run.

    A failure is said once a session: the first time leaves a small file beside the
    log, and while it is there a failure goes to the log alone. The prompt that
    begins a session's pause says that instead, whatever was said before it: it is
    the last thing this session hears of conversation search. So a session hears
    of it twice at most.

    Where nothing can be remembered, the fault is said each time and the lines do
    not claim otherwise: a session with no id, and a folder that cannot be written
    (in which case no search is made at all, and that is what is said).
    """
    if conversation_fault is None or conversation_search is None:
        return "", ""
    try:
        if conversation_paused:
            return conversation_search.fault_lines(conversation_fault, LOG_FILE, paused=True)
        once = None if conversation_fault.fault == "notes" else conversation_search.say_once(
            _SILL_LOG_DIR, hook_session_path_key(session_id))
        if once is False:
            return "", ""
        return conversation_search.fault_lines(conversation_fault, LOG_FILE, once=bool(once))
    except Exception as exc:
        log(f"Conversation search note error: {type(exc).__name__}")
        return "", ""


def _conversation_label(conv: dict) -> str:
    """`past conversation`, then its date, its match and where the plugin found the exchange."""
    parts = ["past conversation"]
    if conv.get("date") and conv["date"] != "unknown":
        parts.append(str(conv["date"]))
    if conv.get("match") is not None:
        parts.append(f"{conv['match']}% match")
    if conv.get("path"):
        parts.append(f"lines {conv['start']}-{conv['end']} in {conv['path']}")
    return ", ".join(parts)


def _hint_word(word: str) -> str:
    """Light English inflection matching for display only, never the search."""
    word = word.casefold()
    if len(word) > 3 and not word.endswith("ss"):
        # Plurals can have another ending (evenings). Leave at least
        # three letters, so ring and rings both keep the whole root.
        word = word.removesuffix("s")
        word = re.sub(r"(?<=...)(?:e?ing|ed|e)$", "", word)
        if len(word) > 3:
            word = re.sub(r"([bdgmnprt])\1$", r"\1", word)  # dropped
            word = re.sub(r"y$", "i", word)                 # memory, memories
    return word


def _hint_words(text: str) -> set[str]:
    return {_hint_word(word) for word in extract_keywords(text, max_keywords=len(text))}


def _passage_hint(text: str, width: int = 60, *, content: str = "") -> str:
    """One line from a passage or lookup. Prefer the earliest sentence sharing
    the most distinct keywords with the displayed memory, else keep the opening."""
    flat = re.sub(r"\s+", " ", text or "").strip().replace('"', "'")
    if content:
        try:
            terms = _hint_words(content)
            best, most = flat, 0
            for sentence in re.split(r"(?<=[.!?])\s+|(?<=[.!?]['”])\s+", flat):
                shared = len(terms & _hint_words(sentence))
                if shared > most:
                    best, most = sentence, shared
            flat = best
        except Exception:
            pass  # A failed hint must leave the opening and the rest of the block intact.
    return flat[:width] + ("…" if len(flat) > width else "")


def _recall_heading(memories):
    lookup = any(m.get('name') or m.get('phrases') for m in memories)
    passages = sum(bool(m.get('passage_text')) for m in memories)
    if passages:
        # Only the passage rows share MAX_MEMORIES. Quoted phrases can add more.
        extra = len(memories) - passages
        rows = "row" if MAX_MEMORIES == 1 else "rows"
        added = f", plus {extra} phrase match{'es' if extra != 1 else ''}" if extra else ""
        return (f"[SPONTANEOUS RECALL] Up to {MAX_MEMORIES} {rows} total for this long message{added}. "
                "on= quotes the part, name or phrase for each row. Parts without rows may still have memories.")
    source = "on= marks a name or phrase lookup. For unmarked rows, ordinary recall" if lookup else "Ordinary recall"
    previous = " and the previous exchange" if any(m.get('used_previous') for m in memories) else ""
    return f"[SPONTANEOUS RECALL] {source} uses this message{previous}."


def format_results(memories: list[dict], conversations: list[dict], *, log_ids: bool = True) -> str:
    """Format all results for injection as context."""
    lines = []

    if memories:
        # Log recalled memory IDs for importance feedback (Lever 3)
        ids = [mem.get('id', '?')[:8] for mem in memories]
        if log_ids:     # fit_to_cap() formats to measure, and must not log what is not yet shown
            log(f"Recalled IDs: {ids}")

        lines.append(_recall_heading(memories))
        for i, mem in enumerate(memories, 1):
            content = mem['content'].replace('\n', ' ')
            imp = mem.get('importance', '?')
            mid = mem.get('id', '')[:8]
            stored = ""
            if isinstance(mem.get('created_at'), str):
                try:
                    date = parse_db_timestamp(mem['created_at']).astimezone().date()
                    stored = f" stored={date.isoformat()}"
                except (ValueError, OverflowError, OSError):
                    pass
            # The address, when the memory has one: a recalled paraphrase can
            # drift from its source with every retelling, and re-reading the
            # source is the only correction. Advice to open the file is
            # worthless without the file, so hand it over here, ahead of the
            # content.
            ref = (mem.get('ref') or '').strip()
            src = f" src={ref}" if ref else ""
            src += "".join(f" {key}={mem[key]}" for key in ("speaker", "production", "source_store", "force") if mem.get(key))
            labels = []
            if mem.get('passage_names'):
                labels.extend(_passage_hint(word) for word in mem['passage_names'])
            elif mem.get('passage_text'):
                # If no name could be identified, quote the list itself.
                labels.append(_passage_hint(mem['passage_text'], content=content))
            if mem.get('name'):
                labels.append(_passage_hint(mem['name']))
            labels.extend(_passage_hint(phrase) for phrase in mem.get('phrases', ()))
            src += "".join(f' on="{label}"' for label in dict.fromkeys(labels))
            lines.append(f"  {i}. [{mem['type']}, imp={imp}, id={mid}{stored}{src}] {content}")

    if conversations:
        lines.append("[CONVERSATION HISTORY] The opening of the user's message in earlier "
                     "exchanges, each with the file and lines the plugin found it in:")
        for i, conv in enumerate(conversations, 1):
            content = conv['content'].replace('\n', ' ')
            lines.append(f'  {i}. [{_conversation_label(conv)}] "{content}"')

    if lines:
        lines.append("[Consider how these connect to the current conversation.]")
        return '\n'.join(lines)

    return ""


def fit_to_cap(memories: list[dict], conversations: list[dict], overhead: int = 0,
               cap: int | None = None) -> tuple[list[dict], list[dict]]:
    """The leading memories and conversations whose printed form fits under the cap.

    `overhead` includes the identity line, the time header, pattern check and recall
    warning. What goes first is any conversation past the second, from the end: a
    conversation's line carries a file's whole path, and a setting that asks for many
    of them must not cost every memory. Then memories, from the end, since they are in
    rank order. The first two conversations go last.
    """
    cap = CONTEXT_CAP if cap is None else cap
    memories, conversations = list(memories), list(conversations)
    while (memories or conversations) and _units(
            format_results(memories, conversations, log_ids=False)) + overhead > cap:
        if memories and len(conversations) <= 2:
            memories.pop()
        else:
            conversations.pop()
    return memories, conversations

# ---------------------------------------------------------------------------
# Time awareness (migration 002, session_activity table).
# This is not continuity — regular context preservation handles that. It just
# reports how much wall-clock has passed since the project was last worked on,
# so a large gap can hint that something upstream may have changed since (a
# dependency shipped a new release, a spec got revised, etc). Injected as
# reference data to cite, not a cue to perform circadian affect.
# ---------------------------------------------------------------------------
def parse_db_timestamp(raw: str):
    """Parse a Postgres timestamptz into an aware datetime.

    psql renders these as `2026-08-06 18:25:21.164779+00` — a *two-digit*
    offset and up to six fractional digits, with trailing zeros omitted.
    Python 3.10 needs ±HH:MM and either three or six digits for a fraction.

    A timestamp with no offset at all is read as UTC: that is what the store
    holds, and guessing local time would silently reintroduce the very skew
    `memory_age_days` exists to prevent.
    """
    from datetime import datetime as dt, timezone

    text = (raw or "").strip()
    if not text:
        raise ValueError("empty timestamp")
    text = text.replace("Z", "+00:00")
    # ...+00  ->  ...+00:00   (leave ±HH:MM and offset-less strings alone)
    m = re.match(r"^(?P<body>.*?)(?P<sign>[+-])(?P<hh>\d{2})$", text)
    if m:
        text = f"{m.group('body')}{m.group('sign')}{m.group('hh')}:00"
    text = re.sub(r"\.(\d{1,5})(?=[+-]|$)", lambda m: "." + m[1].ljust(6, "0"), text)
    parsed = dt.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def memory_age_days(created) -> int:
    """Whole days between `created` and now, compared as instants.

    The bug this replaces: the offset was split off the timestamp, leaving a
    naive datetime that still held the *UTC* wall clock, and that was
    subtracted from a naive *local* `datetime.now()`. Anywhere west of UTC the
    difference went negative for anything recent — 18:25Z minus 11:25 PDT is
    -7h, whose `.days` is -1 — so a memory stored seconds ago was labelled
    "-1d ago" in the header the model reads on every prompt.

    Clamped at zero so clock skew or a future-dated row reads as "today"
    rather than going negative again by another route.
    """
    from datetime import datetime as dt, timezone

    return max(0, (dt.now(timezone.utc) - created).days)


def _humanize_gap(seconds: int) -> str:
    """Precise, compact duration — better than '6d ago'."""
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m {s}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h {m}m"
    d, h = divmod(h, 24)
    return f"{d}d {h}h"


def track_session_time(session_id: str, project: str) -> dict | None:
    """Upsert this exchange into session_activity; return the PRIOR row's timing.

    One psql round-trip. The `prev` CTE reads the pre-upsert snapshot (Postgres CTEs
    share one snapshot), so it yields the previous prompt's time and session before
    `up` overwrites them. Returns None on any failure — never breaks the prompt.
    """
    if not session_id or not project:
        return None
    sid = session_id.replace("'", "''")
    proj = project.replace("'", "''")
    q = f"""
    WITH prev AS (
        SELECT session_id AS ps, last_prompt_at AS pt
        FROM session_activity WHERE project = '{proj}'
    ),
    up AS (
        INSERT INTO session_activity (project, session_id, last_prompt_at, session_started_at, prompt_count)
        VALUES ('{proj}', '{sid}', now(), now(), 1)
        ON CONFLICT (project) DO UPDATE SET
            session_id = '{sid}',
            last_prompt_at = now(),
            session_started_at = CASE WHEN session_activity.session_id = '{sid}'
                                      THEN session_activity.session_started_at ELSE now() END,
            prompt_count = CASE WHEN session_activity.session_id = '{sid}'
                                THEN session_activity.prompt_count + 1 ELSE 1 END
        RETURNING prompt_count
    )
    SELECT row_to_json(timing) FROM (SELECT COALESCE((SELECT ps FROM prev), '') AS previous_session,
           COALESCE(EXTRACT(EPOCH FROM (now() - (SELECT pt FROM prev)))::bigint, -1) AS gap_seconds,
           (SELECT prompt_count FROM up) AS count) timing;
    """
    try:
        rows = _store.query(q, timeout=5, deadline=_SUBPROCESS_DEADLINE, json_output=True)
        if not rows:
            return None
        parts = list(rows[0].values())
        return {"prev_session": parts[0], "gap_seconds": int(parts[1]), "count": int(parts[2])}
    except Exception:
        return None


def typed_by_a_person(prompt) -> bool:
    """Whether a person typed this prompt (rule: _harness.typed_text). The clock asks,
    and so does the long-message path: a task notice is not a message to count."""
    return typed_text(prompt) is not None


def build_time_header(session_id: str, project: str, *, typed: bool = True,
                      transcript_path: str = "", prompt: str = "", prompt_id: str = "",
                      now=None) -> tuple[str, str]:
    """Return the assistant's context line and the person's terminal line.

    Read the clock and advance the project row only once for both readers.

    The gap and the count are this session's own, read from its transcript
    (_session_clock). The session_activity row is one per project, and every
    prompt in the project used to overwrite it, so a task notice or another
    session working in the same project reset the gap between messages. Only
    a typed prompt advances the row now; it still answers "when was this
    project last worked in" for a session's first message, and stands in when
    the transcript cannot be read. A message sent while the assistant was
    working reaches this hook when the queue drains; its gap is measured from
    when it was sent, and the header says how long ago that was.
    """
    now = (now or datetime.now()).astimezone()
    clock = now.strftime("[TIME] %a %Y-%m-%d %H:%M %Z")
    own = None
    if session_clock is not None and transcript_path:
        try:
            own = session_clock.before_this_prompt(transcript_path, prompt, now, prompt_id=prompt_id)
        except Exception:
            own = None
    own_count, own_gap, sent_ago = 0, None, None
    if own and own[1] is not None:
        sent = own[2] or now
        own_count, own_gap = own[0], max(0, int((sent - own[1]).total_seconds()))
        sent_ago = max(0, int((now - sent).total_seconds()))
    if not typed:
        # A notice or another machine-written prompt: say so, and leave the clock alone.
        notice = f"{clock} · not a typed message"
        if own_gap is None:
            return notice + ".", notice + "."
        since = f"{notice} · {_humanize_gap(own_gap)} since the last"
        number = f"(#{own_count} this session)."
        return f"{since} typed user message {number}", f"{since} typed message {number}"

    def in_session(count, gap):
        duration = _humanize_gap(gap)
        if sent_ago is not None and sent_ago >= 60:   # typed while the assistant was working
            elapsed = f"sent {_humanize_gap(sent_ago)} ago, {duration} after"
        else:
            elapsed = f"{duration} since"
        timing = f"#{count} this session · {elapsed}"
        return (f"{clock} · typed user message {timing} the previous typed message.",
                f"{clock} · msg {timing} your last message.")

    info = track_session_time(session_id, project)
    if own_gap is not None:
        return in_session(own_count + 1, own_gap)
    projname = os.path.basename(project.rstrip('/')) if project else "?"
    if not info:
        return clock, clock
    prev, gap, count = info["prev_session"], info["gap_seconds"], info["count"]
    if not prev or gap < 0:
        return (f"{clock} · first typed user message recorded for {projname}.",
                f"{clock} · first exchange recorded for {projname}.")
    if prev == session_id:
        return in_session(count, gap)
    # session_id changed → a new session (a "waking"): report the across-gap.
    nudge = " — consider what may have changed upstream since." if gap >= 7200 else ""
    last = f"in {projname} {_humanize_gap(gap)} ago{nudge}"
    return (f"{clock} · new session (typed user message #{count}) · last typed user message {last}",
            f"{clock} · new session (msg #{count}) · last worked {last}")


# Main execution
try:
    input_data = bounded_json.load(sys.stdin)
except (ValueError, RecursionError):
    sys.exit(0)
if not isinstance(input_data, dict):
    # Valid JSON that isn't an object (e.g. a bare array) is exactly as
    # unusable as invalid JSON — every input_data.get(...) below raises
    # AttributeError on a list.
    sys.exit(0)

if input_data.get('hook_event_name', 'UserPromptSubmit') != 'UserPromptSubmit':
    sys.exit(0)

# `claude --print` (SDK/headless) invocations are non-conversational — no human
# on the other end. They must not get recall injected into their prompt, nor
# advance the interactive activity clock. Every `--print` fire — a scheduled
# job, a spawned subagent, a batch script — reports an entrypoint in the "sdk"
# family (e.g. "sdk-cli").
#
# So gate on the HEADLESS signal, not on a whitelist of interactive strings. A
# whitelist ("== cli") is the wrong shape: it goes silently dark on every
# front-end string it did not anticipate — including front-ends that don't
# exist yet. Default to interactive; exclude only the known-headless family
# (blacklist, not whitelist) — an unknown entrypoint is a human until proven
# otherwise. Any new front-end (cli, desktop app, web, IDE extension, …) then
# works automatically, with no list to update.
#
# The mirror case is a front-end that drives `--print` on behalf of a person
# who really is there. It looks headless from here (--print, sdk-cli), so it
# sets SILL_INTERACTIVE=1 to say "there is a human in this loop": it gets the
# header and advances the clock like any interactive session. SILL_HEADLESS_TOOL
# is the opposite override — an explicit "be quiet" that always wins.
#
# SILL_DETACHED_BEAT=1 is an authoritative headless flag a scheduler can set on
# every child session it spawns, for exactly this classification — a stronger
# signal than the entrypoint string, which a wrapping front-end could leave
# unchanged. The entrypoint test stays as a second signal, but is never the only
# lock — nor was the 2,000-character recall length-gate that used to sit below
# ever one: a shortened standing prompt would have switched injection on silently.
_entrypoint = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "cli")
_interactive = bool(os.environ.get("SILL_INTERACTIVE"))
_headless_entrypoint = _entrypoint.startswith("sdk")
_detached_beat = bool(os.environ.get("SILL_DETACHED_BEAT"))
if _detached_beat or os.environ.get("SILL_HEADLESS_TOOL") or (
        not _interactive and (_headless_entrypoint or _detached_beat)):
    sys.exit(0)

# The episodic-memory plugin sets this on the model session it starts to write a
# conversation's summary. Nobody is typing there: its prompt gets no header, no
# recall and no conversation search, and does not advance the clock.
if os.environ.get("EPISODIC_MEMORY_SUMMARIZER_GUARD") == "1":
    sys.exit(0)

prompt = input_data.get("prompt", "")
if not isinstance(prompt, str) or not prompt.strip():
    sys.exit(0)

# A "System:"-tagged prompt is not a person talking — no header, no recall.
if prompt.lstrip().startswith("System:"):
    sys.exit(0)

# Time header: every prompt that gets this far gets one, including short ones
# like "yes" or "ok" (a short message hitting the recall length-gate below
# should not also drop the header). Only a prompt a person typed advances the
# activity clock; a task notice or another machine-written prompt gets a header
# that says so (see build_time_header). RECALL is gated separately below.
# Identity uses CLAUDE_CODE_SESSION_ID (stable across the conversation,
# compaction included), not the payload session_id (random for headless
# --print fires).
def _stable_project(raw: str) -> str:
    """Normalize to the git toplevel so project identity survives cwd drift.
    The payload cwd follows the invoking shell (a `cd` into a subdirectory
    mid-session can mint a phantom project row keyed on that subdirectory),
    so prefer CLAUDE_PROJECT_DIR (the launch dir, immune to cd) and fold any
    path inside a repo to the repo root."""
    try:
        r = _run_with_budget(["git", "-C", raw, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=3)
        top = r.stdout.strip()
        if r.returncode == 0 and top:
            return top
    except Exception:
        pass
    return raw


_cwd = input_data.get("cwd")    # a payload field of the wrong type is no project, not a traceback
_project = _stable_project(os.environ.get("CLAUDE_PROJECT_DIR")
                           or (_cwd if isinstance(_cwd, str) else "") or os.getcwd())
_sid = hook_session_id(input_data, env=os.environ)
# The Claude desktop app puts notes of its own in front of what a person typed
# (<system-reminder> blocks: a session started from a card, the list of linked sessions).
# Whether the prompt was typed is decided on what follows them: otherwise a click on a
# reply button is stamped "not a typed message", and a long message behind such a note
# gets no recall.
_own = own_words(prompt)
_typed_prompt = typed_by_a_person(_own)
_transcript = input_data.get("transcript_path")
_prompt_id = input_data.get("prompt_id")
time_header, tui_time = build_time_header(
    _sid, _project, typed=_typed_prompt, prompt=prompt,
    transcript_path=_transcript if isinstance(_transcript, str) else "",
    prompt_id=_prompt_id if isinstance(_prompt_id, str) else "")
# Recall is asked with what the person typed. An answer too short to ask with ("Yes, try
# it") leaves the whole prompt to be asked as before, the app's note included: that note
# is news of what the person just did.
_asks_own = _typed_prompt and len(_own.strip()) >= MIN_QUERY_LENGTH
if _asks_own:
    prompt = _own
try:
    _store.selected_dsn()
except Exception:
    warning = ' · [sill] Selected store unavailable; timing unchecked.'
    time_header += warning
    tui_time += warning
# Who this session is: the first line of the assistant's context, ahead of a pattern check
# and of the [TIME] line, and never in the person's own summary. It is there whenever the
# hook speaks (a greeting included) and is counted against the context cap before any memory
# is. First, because a client that shortens a long hook text keeps its beginning.
_identity = squeeze(identity_header(), IDENTITY_ROOM)
time_header = squeeze(time_header, TIME_ROOM)


def _identity_first(context: str) -> str:
    """`context` with the [IDENTITY] line as its first line, when the card gives one."""
    return f"{_identity}\n{context}" if _identity else context


def _read_pattern_carry_forward(session_id: str) -> str:
    """Read (and consume) last turn's response-pattern warnings for this session.

    response-patterns.py is a Stop hook: it fires after the reply is already on
    screen, so it cannot prevent anything. It stashes its warnings here; this
    hook surfaces them at the top of the next turn, before any token is
    generated. Deleted on read so a warning is delivered exactly once.
    """
    sid = hook_session_path_key(session_id)
    if not sid:
        return ""
    path = _SILL_LOG_DIR / f"response-patterns-last-{sid}.json"
    if not path.exists():
        return ""
    try:
        data = json.loads(path.read_text())
        path.unlink(missing_ok=True)
    except Exception:
        return ""
    warnings = data.get("warnings") or []
    if not warnings:
        return ""
    body = "\n\n".join(warnings)
    return (
        "[PATTERN CHECK — your PREVIOUS reply tripped these. Apply now, before "
        "writing. Do not apologize for the earlier slip or perform a correction; "
        "just do not repeat it in this reply.]\n" + body
    )


# Read once, here: this is the only point both exit paths pass through, and the
# read consumes the sidecar. A short prompt takes _emit_header_and_exit() and
# would otherwise drop the flag — which is precisely the prose-only turn where no
# PreToolUse/PostToolUse hook fires and nothing else can reach the agent in time.
_pattern_flag = squeeze(_read_pattern_carry_forward(_sid))


def _emit_header_and_exit():
    """Show the time header, under the identity line when there is one, even when memory
    recall is skipped (short/greeting/thin)."""
    parts = [p for p in (_pattern_flag, time_header) if p]
    if parts:
        print(json.dumps({
            "systemMessage": tui_time,
            "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                   "additionalContext": _identity_first("\n\n".join(parts))},
        }))
    sys.exit(0)


# --- Recall gates: from here down only decide whether to ALSO do memory recall;
#     the time header has already fired, so a skip still shows it. ---

# Too short to query. Anything over 2,000 characters used to be skipped as well ("so
# long the embedding would time out"): a query is cut to 1,000 characters before it
# is embedded, so that guard protected nothing and cost a person recall on their
# longest messages. A long prompt nobody typed (a workflow report runs to 10,000
# characters) is still left with the header alone, under the identity line if there is one.
if len(prompt) < MIN_QUERY_LENGTH or (len(prompt) > LONG_MESSAGE_CHARS and not _asks_own):
    _emit_header_and_exit()

# A bare greeting/acknowledgement (whole message, not just prefix).
simple_patterns = [
    r'^(hi|hello|hey|good morning|good night|thanks|bye|ok|okay)[!.,]?$',
    r'^(yes|no|sure|right|got it)[!.,]?$',
    r'^\s*$',
]
if any(re.match(p, prompt.lower().strip()) for p in simple_patterns):
    _emit_header_and_exit()

# Extract keywords and check topical threshold (Lever 1)
keywords = extract_keywords(prompt)
log(f"Keywords ({len(keywords)}): {keywords}")

if len(keywords) < MIN_TOPICAL_KEYWORDS:
    log(f"Skipping recall: only {len(keywords)} topical keywords (need {MIN_TOPICAL_KEYWORDS})")
    _emit_header_and_exit()

# Query both sources
log(f"Query for: {prompt[:100]}...")

# 1. sill vector search (Lever 2: keywords steer the embedding)
store_memories = query_memories_vector(prompt, keywords=keywords)
memories = store_memories or []
if not queries.failed:
    log(f"Found {len(memories)} memories")

# 2. episodic-memory semantic search (optional). Its query goes on a command line, so a
#    long message is asked with the opening of what was typed: 2,000 characters, the
#    most this search was ever given.
conversations = search_episodic_memory(
    typed_body(prompt)[:LONG_MESSAGE_CHARS] if len(prompt) > LONG_MESSAGE_CHARS else prompt)
log(f"Found {len(conversations)} conversations")
# A search that is switched on and could not run is said once a session, where the
# store's own failure line goes.
conversation_note, conversation_alert = conversation_search_note(_sid)
conversation_note = squeeze(conversation_note, SEARCH_ROOM)

# Keep what is printed under the harness's cap before anything is counted as shown.
note, alert = store_note(bool(memories), bool(memories))
memories, conversations = fit_to_cap(
    memories, conversations,
    overhead=sum(_units(part) + 2 for part in (
        _identity, _pattern_flag, time_header, note, conversation_note) if part))
if note and store_memories and not memories:
    note, alert = store_note(True, False)
if note:
    first = " First error: " + " ".join(queries.first.split()) if queries.failed else ""
    log(" ".join(note.splitlines()) + first)

if memories or conversations or time_header or note:
    context = "\n\n".join(part for part in (
        time_header, note, conversation_note, format_results(memories, conversations)) if part)

    # Both harnesses receive systemMessage, even when result summaries are quiet.
    tui_lines = [part for part in (tui_time, alert, conversation_alert) if part]
    if (memories or conversations) and not QUIET_TUI:
        tui_lines.append("[sill] Recalled:")

    if memories and not QUIET_TUI:
        for mem in memories:
            # First sentence as summary (split on . ! ? or newline)
            content = mem.get('content', '')
            first_sent = re.split(r'[.!?\n]', content, maxsplit=1)[0].strip()
            if len(first_sent) > 100:
                first_sent = first_sent[:97] + "..."

            mtype = mem.get('type', '?')[:4]  # sema, epis, proc, stra

            # Age: how old is this memory?
            created = mem.get('created_at', '')
            age = ""
            if created:
                try:
                    created_date = parse_db_timestamp(created)
                    days = memory_age_days(created_date)
                    if days == 0:
                        age = "today"
                    elif days == 1:
                        age = "yesterday"
                    elif days < 30:
                        age = f"{days}d ago"
                    elif days < 365:
                        age = f"{days//30}mo ago"
                    else:
                        age = f"{days//365}y ago"
                except Exception:
                    age = ""

            age_str = f" ({age})" if age else ""
            tui_lines.append(f"  {mtype}{age_str} {first_sent}")

    if conversations and not QUIET_TUI:
        for conv in conversations:
            snippet = conv.get('content', '')[:80].replace('\n', ' ')
            date = conv.get('date', '?')
            tui_lines.append(f"  conv ({date}) {snippet}")

    system_msg = "\n".join(tui_lines)

    # Carry forward last turn's response-pattern warnings (read+consumed above,
    # so both exit paths deliver it exactly once).
    if _pattern_flag:
        context = _pattern_flag + "\n\n" + context
    context = _identity_first(context)

    # JSON output: systemMessage for TUI, additionalContext for the agent
    output = {
        "systemMessage": system_msg,
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": context
        }
    }
    emitted = False
    def emit(rows):
        global emitted
        if not emitted:
            print(json.dumps(output), flush=True)
            emitted = True
    try:
        record_shown(_sid, memories, 'spontaneous-recall', emit=emit)
    except (OSError, ValueError, TimeoutError):
        emit(memories)
    try:
        core.record_exposure([row['id'] for row in memories], deadline=_SUBPROCESS_DEADLINE)
    except core.RecallUnavailable:
        log('Recall exposure accounting unavailable')

sys.exit(0)
