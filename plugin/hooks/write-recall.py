#!/usr/bin/env python3
"""Recall once for the first eligible unseen written path in each callback."""
import json
import os
import sys
import time
from pathlib import Path
from _harness import hook_session_id, written_files
from _store import core, recall_min_similarity
from _recall_state import reserve_path, release_path, finish_path


def output(text):
    print(json.dumps({'hookSpecificOutput':{'hookEventName':'PostToolUse',
                                          'additionalContext':text}}), flush=True)


def main():
    deadline = time.monotonic() + 25
    if (os.environ.get('SILL_WRITE_RECALL') == '0' or os.environ.get('SILL_DETACHED_BEAT')
            or os.environ.get('SILL_HEADLESS_TOOL') or
            (os.environ.get('CLAUDE_CODE_ENTRYPOINT','').startswith('sdk')
             and not os.environ.get('SILL_INTERACTIVE'))):
        return
    if os.environ.get('EPISODIC_MEMORY_SUMMARIZER_GUARD') == '1':
        return      # the episodic-memory plugin's own summary run, not a person's session
    try:
        data = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    if not isinstance(data, dict) or data.get('hook_event_name') != 'PostToolUse':
        return
    sid = hook_session_id(data, env=os.environ)
    if not sid or not isinstance(data.get('tool_input'), dict):
        return
    if data.get('tool_name') not in ('Write','Edit','MultiEdit','apply_patch'):
        return
    for raw_path, text in written_files(data):
        if len(text.strip()) < 80:
            continue
        path = Path(raw_path)
        if not path.is_absolute():
            cwd = data.get('cwd')
            if not isinstance(cwd, str) or not Path(cwd).is_absolute():
                continue
            path = Path(cwd) / path
        try:
            path = path.resolve()
        except (OSError, ValueError, RuntimeError):
            continue
        if (set(path.parts) & {'logs','data','.git','node_modules','.venv','memory-backups'}
                or path.suffix.lower() in {'.log','.jsonl','.csv','.sqlite','.db'}):
            continue
        try:
            owner = reserve_path(sid, str(path))
        except (OSError, ValueError, TimeoutError):
            return
        if not owner:
            continue
        queries = core.QueryTally()
        notice = ""
        lines = []
        try:
            query = text.strip()[:1500]
            terms = core.extract_keywords(query)
            try:
                rows = core.fused_recall(query, keywords=terms, limit=10, tally=queries,
                                         fast_min_similarity=recall_min_similarity(),
                                         deadline=min(deadline-5, time.monotonic()+17))
            except core.RecallUnavailable:
                rows = []
                notice = ('[sill] Write recall unavailable: the memory queries for this path failed, '
                          'so what you just wrote was not checked against stored memories.')
                retry = 'the path is searched at a later write.'
            else:
                if queries.failed:
                    notice = f'[sill] Write recall incomplete: {queries.failed} of {queries.asked} queries failed.'
                    retry = 'the path is searched again at a later write.'
            contents = {}
            previews = False
            if rows:
                try:
                    contents = core.full_contents([r['id'] for r in rows], deadline=deadline-2)
                except core.RecallUnavailable:
                    previews = True
            rows = [dict(r, content=core.focus_snippet(contents.get(r['id'],r['content']), terms)) for r in rows]

            def emit(fresh):
                if fresh:
                    if previews:
                        lines.append('[sill] Full text could not be fetched; previews are shown.')
                    lines.append(f'[WRITE RECALL] Context for {path}:')
                    for row in fresh:
                        metadata = ', '.join(f'{k}={row[k]}' for k in ('ref','source_store','speaker','production','force') if row.get(k))
                        lines.append(f"[{row['type']}, id={row['id']}" + (', '+metadata if metadata else '') + '] '+row['content'])
                # On a partial search keep the matches with the notice until
                # we know whether the session's pause was saved.
                if lines and not notice:
                    output('\n'.join(lines))

            def report_pause():
                nonlocal notice
                output('\n'.join([f'{notice} Write recall is paused for two minutes; {retry}', *lines]))
                notice = ""

            fresh = finish_path(sid, str(path), owner, rows, emit, failed=bool(notice), on_pause=report_pause)
            if fresh:
                try:
                    core.record_exposure([r['id'] for r in fresh], deadline=deadline)
                except core.RecallUnavailable:
                    pass  # Context already delivered; never emit a second JSON object.
        except (OSError, ValueError, TimeoutError):
            release_path(sid, str(path), owner)
        if notice:
            output('\n'.join([notice, *lines]))
        return


if __name__ == '__main__':
    main()
