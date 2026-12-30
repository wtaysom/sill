"""Installed-hook entry point to the shared transport and instance selector."""
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

# Source installs and packaged backend interpreters use the same modules.
_backend = Path(__file__).resolve().parents[2] / 'backend'
if _backend.is_dir():
    sys.path.insert(0, str(_backend))
from scripts import recall_core as core
from instance_config import instance_dsn, load_instance_env


def selected_dsn():
    selected = os.environ.get('SILL_INSTANCE_ENV_FILE')
    return instance_dsn(load_instance_env(Path(selected))) if selected is not None else None


def query(sql, *, timeout=5, deadline=None, json_output=False):
    """Return JSON rows for arbitrary hook SQL, without delimiter ambiguity."""
    # Existing hook statements are single SELECT/CTE queries. DML returning no
    # rows uses execute instead. Never route an invalid selector to legacy DB.
    return core._json_rows(core._run_sql(
        sql if json_output else 'SELECT row_to_json(hook_row) FROM (' + sql.strip().rstrip(';') + ') hook_row',
        timeout=timeout, deadline=deadline))


def execute(sql, *, timeout=5, deadline=None):
    return core._run_sql(sql, timeout=timeout, deadline=deadline)


def checkpoint_rows(sql, *, columns=None, timeout=5):
    """Read positional fields on either transport or raise RecallUnavailable."""
    try:
        if "SILL_INSTANCE_ENV_FILE" in os.environ:
            output = core._run_sql(sql, timeout=timeout, row_arrays=True)
            rows = [json.loads(line) for line in output.split("\n") if line.strip()]
            if any(not isinstance(row, list) for row in rows):
                raise ValueError("invalid positional row shape")
        else:
            cmd = ["docker", "exec", os.environ.get("SILL_DB_CONTAINER", "sill_db"),
                   "psql", "-Xqt", "--csv", "-U", os.environ.get("SILL_DB_USER", "sill"),
                   "-d", os.environ.get("SILL_DB_NAME", "sill"), "-c", sql]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            if result.returncode:
                reason = result.stderr.strip().splitlines()
                raise core.RecallUnavailable("Checkpoint query failed",
                                             diagnostic=reason[0] if reason else f"exit {result.returncode}")
            # A single memory can exceed csv's default field limit. The whole
            # answer is already in memory and bounds the size of any field.
            limit = csv.field_size_limit()
            try:
                csv.field_size_limit(max(limit, len(result.stdout) + 1))
                # psql emits a blank CSV record for a single SQL NULL.
                rows = [row or [""] for row in csv.reader(io.StringIO(result.stdout), strict=True)]
            finally:
                csv.field_size_limit(limit)
        if columns is not None and any(len(row) != columns for row in rows):
            raise core.RecallUnavailable("Unexpected number of columns in checkpoint answer")
        return [["" if value is None else str(value) for value in row] for row in rows]
    except core.RecallUnavailable:
        raise
    except Exception as exc:
        raise core.RecallUnavailable("Checkpoint query failed", diagnostic=type(exc).__name__) from None


def selected_connection(connect):
    """Connect this single-threaded hook without libpq environment defaults.

    The selected URI may omit a username/database; inherited PGSERVICE or
    PGUSER must not silently supply coordinates from another installation.
    """
    dsn = selected_dsn()
    if dsn is None:
        return None
    inherited = {key:value for key,value in os.environ.items() if key.startswith('PG')}
    try:
        for key in inherited:
            del os.environ[key]
        return connect(dsn, connect_timeout=5, options='-c statement_timeout=5000')
    finally:
        os.environ.update(inherited)


def recall_min_similarity():
    """Shared configurable query-cosine floor, with the public .25 default."""
    try:
        value = float(os.environ.get('SILL_RECALL_MIN_SIMILARITY', '.25'))
    except ValueError:
        return .25
    return value if 0 <= value <= 1 else .25
