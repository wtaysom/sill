#!/usr/bin/env python3
"""
Goodnight checkpoint hook.

Fires on UserPromptSubmit. If the user's message matches a configured
goodnight trigger, writes a daily-checkpoint markdown summarizing today's
memory activity and optionally updates a 'focus' drive for tomorrow.

Environment:
  SILL_DB_CONTAINER         Postgres container name (default: sill_db)
  SILL_DB_USER              Postgres user (default: sill)
  SILL_DB_NAME              Postgres database (default: sill)
  SILL_PROJECT_ROOT         Where to write daily logs (default: cwd)
  SILL_PLUGIN_DIR           Where config files live (default: parent of this file's parent)
  SILL_GOODNIGHT_FOCUS_DRIVE  Name of drives row to update (default: none — skip)

Config files:
  {SILL_PLUGIN_DIR}/config/goodnight-triggers.txt
    One phrase per line. Matches are case-insensitive, with word boundaries
    on both sides. If the file is missing, uses the built-in list.

Daily logs land at:
  {SILL_PROJECT_ROOT}/logs/daily-checkpoints/YYYY-MM-DD.md
"""

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from _store import checkpoint_rows as query_postgres, core

PROJECT_ROOT = Path(os.environ.get("SILL_PROJECT_ROOT", os.getcwd()))
PLUGIN_DIR = Path(os.environ.get("SILL_PLUGIN_DIR", Path(__file__).parent.parent))
FOCUS_DRIVE = os.environ.get("SILL_GOODNIGHT_FOCUS_DRIVE", "")

LOGS_DIR = PROJECT_ROOT / "logs" / "daily-checkpoints"
TRIGGERS_FILE = PLUGIN_DIR / "config" / "goodnight-triggers.txt"

DEFAULT_TRIGGERS = [
    "goodnight",
    "good night",
    "going to sleep",
    "going to bed",
    "off to bed",
    "calling it a night",
    "signing off",
    "see you tomorrow",
]


def load_triggers() -> list[str]:
    if TRIGGERS_FILE.is_file():
        lines = [line.strip().lower() for line in TRIGGERS_FILE.read_text().splitlines()]
        return [line for line in lines if line and not line.startswith("#")]
    return DEFAULT_TRIGGERS


def is_goodnight_message(message: str, triggers: list[str]) -> bool:
    text = message.lower()
    return any(re.search(rf"\b{re.escape(t)}\b", text) for t in triggers)


def get_todays_memories(limit: int = 10) -> list[dict]:
    sql = f"""
    SELECT content, type, importance
    FROM memories
    WHERE archived_at IS NULL
      AND created_at::date = CURRENT_DATE
    ORDER BY importance DESC, created_at DESC
    LIMIT {limit};
    """
    rows = query_postgres(sql, columns=3)
    return [{"content": r[0][:150], "type": r[1], "importance": r[2]} for r in rows]


def get_todays_memory_counts() -> dict[str, int]:
    rows = query_postgres(
        "SELECT type, COUNT(*) FROM memories WHERE created_at::date = CURRENT_DATE GROUP BY type;", columns=2
    )
    return {r[0]: int(r[1]) for r in rows}


def write_daily_log(counts: dict[str, int], memories: list[dict]) -> str:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    date_str = datetime.now().strftime("%Y-%m-%d")
    log_file = LOGS_DIR / f"{date_str}.md"

    lines = [f"# Daily Checkpoint: {date_str}", ""]

    if counts:
        lines += ["## Memories created today", ""]
        for mtype, count in counts.items():
            lines.append(f"- {mtype}: {count}")
        lines.append("")

    if memories:
        lines += ["## Highlights", ""]
        for m in memories:
            content = " ".join(m["content"].splitlines())
            lines.append(f"- [{m['type']}, importance {m['importance']}] {content}...")
        lines.append("")

    if not counts and not memories:
        lines += ["_No memory activity today._", ""]

    log_file.write_text("\n".join(lines))
    return str(log_file)


def update_focus(focus_text: str) -> int | None:
    # A command tag is not available on both transports. Count returned rows.
    rows = query_postgres(f"""
        WITH changed AS (
            UPDATE drives SET current_focus = {core._literal(focus_text)}, focus_updated_at = NOW()
            WHERE name = {core._literal(FOCUS_DRIVE)} RETURNING 1
        ) SELECT count(*) FROM changed
    """, columns=1)
    return int(rows[0][0]) if len(rows) == 1 and rows[0][0].isdigit() else None


def warn(exc):
    # Keep the child diagnostic out of both hook messages.
    detail = getattr(exc, "diagnostic", "") or type(exc).__name__
    print("WARNING: Checkpoint query failed. " + " ".join(detail.split())[:200], file=sys.stderr)


def report(status, detail):
    message = f"Goodnight checkpoint {status}. {detail}"
    print(json.dumps({"systemMessage": "[sill] " + message, "hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit", "additionalContext": message}}))


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        # Valid JSON that isn't an object (e.g. a bare array) is exactly as
        # unusable as invalid JSON — payload.get(...) below raises
        # AttributeError on a list.
        payload = {}
    message = payload.get("prompt") or payload.get("message") or ""

    triggers = load_triggers()
    if not is_goodnight_message(message, triggers):
        sys.exit(0)

    try:
        counts = get_todays_memory_counts()
        memories = get_todays_memories()
    except (core.RecallUnavailable, ValueError) as exc:
        warn(exc)
        report("not done", "Today's activity could not be read from the memory store. "
               "No daily log was written. Focus is unchanged.")
        return
    log_path = write_daily_log(counts, memories)

    total = sum(counts.values())
    summary = (
        f"Last checkpoint: {datetime.now().strftime('%Y-%m-%d')}. "
        f"Created {total} memories today."
    )
    logged = f"Logged to {log_path}."
    if FOCUS_DRIVE:
        try:
            changed = update_focus(summary)
        except (core.RecallUnavailable, ValueError) as exc:
            warn(exc)
            changed = None
        if changed != 1:
            reason = " The update changed no row." if changed == 0 else ""
            report("incomplete", f"{logged} Could not confirm that tomorrow's focus was saved.{reason}")
            return
    report("complete", logged)


if __name__ == "__main__":
    main()
