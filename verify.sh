#!/usr/bin/env bash
# verify.sh — six smoke checks for an installed Sill.
#
# Exits 0 only if no check fails. Designed to be safe to re-run.
#
# Usage: verify.sh [--no-seed] [--hooks-for PROJECT]... [--no-hooks]
#
# Checks:
#   1. Database, embeddings and RabbitMQ healthy; maintenance worker running.
#   2. sill-mcp reads the store over MCP stdio. With --runtime-only,
#      check the server version at initialization and skip the read.
#   3. At least 22 active memories (skip with --no-seed).
#   4. Hooks. plugin/hooks/response-patterns.py exits 0 on a canned Stop
#      event under the Sill interpreter. Then the hook files of Claude Code
#      and Codex are read: ~/.claude/settings.json and $CODEX_HOME/hooks.json
#      (or ~/.codex/hooks.json), and those of each project named with
#      --hooks-for. The check says which of Sill's hooks are registered and
#      under which event, whether the interpreter, script and settings file
#      each command names exist, and, for Codex, how many have no trust
#      record yet. It runs nothing that a hook file says. It starts each
#      registered hook script of this checkout itself, once, on a made-up
#      event, with everything the script writes sent to a temporary folder,
#      and says whether it ended cleanly. That is not proof that a client
#      runs the hook. A registered hook whose script cannot start, or whose
#      command names something that is not there, fails the check. Hooks
#      that a connected client does not have, or that Codex has no approval
#      on record for, do not: the check says what is left to do, and the
#      last line says so too instead of "All checks passed." Last,
#      `sill conversations check` is run, for the prompt hook's search of
#      earlier conversations (docs/conversation-search.md). That search is
#      optional and never fails verify: where it works it is a pass, where
#      the plugin is not installed or the search is switched off one line
#      says so, and where something is left to do the check's own lines are
#      printed under TO DO and the last line says so. Skip all of this part
#      with --no-hooks.
#   5. Report the schema checked during readiness.
#   6. adapter conformance: the four-slot contract (docs/adapters.md) holds
#      on both harnesses' fixture shapes.

set -euo pipefail

# shellcheck source=scripts/install_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/scripts/install_common.sh"

sill_require_python >/dev/null || exit 1

NO_SEED=0
RUNTIME_ONLY=0
NO_HOOKS=0
HOOK_PROJECTS=()
while (( $# )); do
  case "$1" in
    --no-seed) NO_SEED=1; shift ;;
    --runtime-only) RUNTIME_ONLY=1; shift ;;
    --no-hooks) NO_HOOKS=1; shift ;;
    --hooks-for)
      [[ $# -ge 2 ]] || { printf 'verify.sh: --hooks-for requires a project folder\n' >&2; exit 2; }
      [[ -d "$2" ]] || { printf 'verify.sh: --hooks-for %s: no such folder\n' "$2" >&2; exit 2; }
      HOOK_PROJECTS[${#HOOK_PROJECTS[@]}]="$2"; shift 2 ;;
    --help|-h) printf 'Usage: verify.sh [--no-seed] [--hooks-for PROJECT]... [--no-hooks]\n'; exit 0 ;;
    *) printf 'verify.sh: unknown argument: %s\n' "$1" >&2; exit 2 ;;
  esac
done
trap sill_cleanup_instance EXIT
if (( RUNTIME_ONLY )); then export SILL_EXPECTED_VERSION="$(sill_checkout_version)"; fi

fail() {
  printf '  FAIL: %s\n' "$*" >&2
  exit 1
}

pass() {
  printf '  pass: %s\n' "$*"
}

note() {
  printf '    %s\n' "$*"
}

say() {
  printf '\n=== %s ===\n' "$*"
}

# Speak MCP to the installed server and require a real answer.
#
# Check 2 used to run `sill-mcp --help`, which exits before importing the MCP
# SDK at all. During the v0.2.0 clean-machine rehearsal that check reported
# green on a server that could not serve a single tool: an unpinned
# `mcp>=1.0.0` had resolved to 2.x, which removed the `Server.list_tools()`
# API sill_mcp_server.py registers through, and the server died on its first
# handshake with `'Server' object has no attribute 'list_tools'`. The
# dependency is pinned now (backend/pyproject.toml), but the pin only blocks
# that one resolution — `--help` would exit 0 again the next time the SDK
# moves, and a check that stays green over a dead server is worse than no
# check. So: start it, send `initialize`, require a well-formed result naming
# this server, then read the store through it. Initialization alone checks
# the server version but opens no connection with an on-demand pool.
#
# SILL_MCP_CMD overrides the command (used by the test suite to point at
# stubs that fail in specific ways). SILL_VERIFY_MCP_TIMEOUT_S bounds the
# wait for both replies together.
mcp_handshake() {
  SILL_MCP_CMD="${SILL_MCP_CMD:-}" \
  SILL_VERIFY_RUNTIME_ONLY="${RUNTIME_ONLY:-0}" \
  SILL_VERIFY_MCP_TIMEOUT_S="${SILL_VERIFY_MCP_TIMEOUT_S:-20}" \
  python3 - "$@" <<'PY'
import json
import os
import shlex
import subprocess
import sys
import threading
import time

cmd = shlex.split(os.environ["SILL_MCP_CMD"]) if os.environ["SILL_MCP_CMD"] else sys.argv[1:]
budget = float(os.environ["SILL_VERIFY_MCP_TIMEOUT_S"])

request = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "verify.sh", "version": "1"},
    },
}


def die(message, proc=None):
    print(f"    {message}", file=sys.stderr)
    if proc is not None:
        try:
            proc.kill()
        except Exception:
            pass
        err = (proc.stderr.read() or "").strip() if proc.stderr else ""
        if err:
            print("    the server said:", file=sys.stderr)
            for line in err.splitlines()[-8:]:
                print(f"      {line}", file=sys.stderr)
    sys.exit(1)


try:
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
except OSError as exc:
    print(f"    could not start {cmd[0]!r}: {exc}", file=sys.stderr)
    sys.exit(1)

deadline = time.monotonic() + budget


def send(message):
    try:
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
    except OSError:
        die("the server closed its input during the handshake", proc)


def receive(request_id, name):
    reply = []

    def read_reply():
        for line in proc.stdout:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("id") == request_id:
                reply.append(obj)
                return

    reader = threading.Thread(target=read_reply, daemon=True)
    reader.start()
    reader.join(max(0, deadline - time.monotonic()))
    if not reply:
        if proc.poll() is not None:
            die(f"the server exited ({proc.returncode}) without answering `{name}`", proc)
        die(f"no answer to `{name}` within {budget:.0f}s", proc)
    obj = reply[0]
    if "error" in obj:
        die(f"the server refused `{name}`: {obj['error']}", proc)
    if not isinstance(obj.get("result"), dict):
        die(f"malformed `{name}` reply", proc)
    return obj["result"]


send(request)
result = receive(1, "initialize")
info = result.get("serverInfo") or {}
if info.get("name") != "sill":
    die(f"handshake answered by {info.get('name')!r}, expected 'sill'", proc)
expected = os.environ.get("SILL_EXPECTED_VERSION")
if expected and info.get("version") != expected:
    die(f"MCP running version {info.get('version')!r}, expected {expected}", proc)
if "protocolVersion" not in result:
    die(f"handshake reply names no protocolVersion: {result}", proc)

# On every runtime upgrade, upgrade.sh runs --runtime-only before registering clients.
# Check 1 (sill_check_running_instance) has already connected through the instance file.
if os.environ["SILL_VERIFY_RUNTIME_ONLY"] != "1":
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
          "params": {"name": "get_goals", "arguments": {}}})
    read = receive(2, "get_goals")
    content = read.get("content")
    if (read.get("isError") or not isinstance(content, list) or not content
            or not isinstance(content[0], dict) or content[0].get("type") != "text"
            or not isinstance(content[0].get("text"), str) or content[0]["text"].startswith("Error:")):
        said = content[0].get("text") if isinstance(content, list) and content and isinstance(content[0], dict) else None
        said = " ".join(said.split())[:300] if isinstance(said, str) else ""
        die("the get_goals store read failed" + (f": {said}" if said else ""), proc)

print(f"{info.get('name')} {info.get('version', '?')} "
      f"(MCP {result['protocolVersion']})")

try:
    proc.stdin.close()
    proc.wait(timeout=max(0, min(5, deadline - time.monotonic())))
except Exception:
    proc.kill()
PY
}

# --- check 1 -------------------------------------------------------------------
say "Check 1/6: Compose runtime ready"
sill_prepare_instance
sill_wait_healthy "${SILL_VERIFY_WAIT_HEALTHY_S:-${SILL_INSTALL_WAIT_HEALTHY_S:-$SILL_WAIT_HEALTHY_DEFAULT}}" \
  db embeddings rabbitmq maintenance_worker
sill_check_running_instance

# --- check 2 -------------------------------------------------------------------
if (( RUNTIME_ONLY )); then
  say "Check 2/6: sill-mcp reports its version at initialization"
else
  say "Check 2/6: sill-mcp initializes and reads the store"
fi
if [[ -n "${SILL_MCP_CMD:-}" ]]; then
  if ! handshake="$(mcp_handshake)"; then
    fail "MCP test command failed the handshake or store read (see above)."
  fi
else
  mcp="$(sill_bin sill-mcp)" || exit 1
  if ! handshake="$(mcp_handshake "$mcp" --env-file "$SILL_RUNTIME_ENV_FILE")"; then
    fail "sill-mcp failed the handshake or store read. See the message above. Check that the selected store is running and not full before you re-run ./install.sh."
  fi
fi
pass "MCP handshake answered by $handshake"

if (( RUNTIME_ONLY )); then
  sill_check_runtime_versions
  exit 0
fi

# --- check 3 -------------------------------------------------------------------
say "Check 3/6: seed loaded (memories count >= 22)"
if (( NO_SEED )); then
  note "--no-seed: skipping"
else
  if ! count="$(sill_db_query 'SELECT count(*) FROM memories WHERE archived_at IS NULL' 2>/dev/null)" ||
     [[ ! "$count" =~ ^[0-9]+$ || "$count" -lt 22 ]]; then
    fail "expected at least 22 active memories; rerun ./install.sh to import the seed."
  fi
  pass "memories count is $count"
fi

# --- check 4 -------------------------------------------------------------------
say "Check 4/6: hooks"
# First the hook script in this checkout, under the interpreter the installer
# writes into every hook command. The hook reads last_assistant_message (Codex
# Stop shape) and exits 0 when the text contains no flagged patterns.
HOOK_PY="$(sill_python)"
canned='{"hook_event_name":"Stop","last_assistant_message":"Verify smoke check: a plain sentence with no flagged patterns."}'
# In a folder made for this and an environment of its own, as scripts/check_hooks.py
# starts the hooks: the script appends to its log on every run, and that log is the
# one the person's own sessions write, in SILL_LOG_DIR or /tmp.
hook_scratch="$(mktemp -d "${TMPDIR:-/tmp}/sill-verify-hook-XXXXXXXX")"
hook_ok=0
if printf '%s' "$canned" | env -i PATH="$PATH" HOME="$hook_scratch" TMPDIR="$hook_scratch" SILL_LOG_DIR="$hook_scratch" \
     SILL_HEADLESS_TOOL=1 SILL_INSIGHT_DETECT=0 PYTHONDONTWRITEBYTECODE=1 \
     "$HOOK_PY" "$SILL_DIR/plugin/hooks/response-patterns.py" >/dev/null 2>&1; then
  hook_ok=1
fi
rm -rf -- "$hook_scratch"
if (( hook_ok )); then
  pass "response-patterns.py exit 0 on canned Stop event, under $HOOK_PY"
else
  fail "response-patterns.py rejected a canned Stop event under $HOOK_PY"
fi
# Then the clients' hook files. scripts/check_hooks.py reads them, starts the
# registered hook scripts of this checkout under that same interpreter, and
# prints a line for each hook file. It ends 0 (sound), 3 (something is left
# for the person to do) or 4 (a registered hook cannot run); anything else
# means the check itself stopped, and says nothing about the hooks.
HOOKS_TO_DO=0
CONVERSATIONS_TO_DO=0
if (( NO_HOOKS )); then
  note "--no-hooks: the hooks wired into Claude Code and Codex were not checked, and neither was conversation search"
else
  hook_flags=()
  for project in ${HOOK_PROJECTS[@]+"${HOOK_PROJECTS[@]}"}; do
    hook_flags[${#hook_flags[@]}]=--hooks-for; hook_flags[${#hook_flags[@]}]="$project"
  done
  if (( NO_SEED )); then hook_flags[${#hook_flags[@]}]=--no-seed; fi
  hook_status=0
  "$HOOK_PY" "$SILL_DIR/scripts/check_hooks.py" --checkout "$SILL_DIR" --interpreter "$HOOK_PY" check ${hook_flags[@]+"${hook_flags[@]}"} || hook_status=$?
  case "$hook_status" in
    0) ;;
    3) HOOKS_TO_DO=1 ;;
    4) fail "a Sill hook registered with a client cannot run. The lines above name it and say what is wrong." ;;
    *) fail "the hook check stopped before it finished (status $hook_status), so the hooks were not checked. The lines above say what it met." ;;
  esac
  # Last, the prompt hook's search of earlier conversations, which a separate
  # plugin does (docs/conversation-search.md). `sill conversations check` is
  # asked as a person would ask it, under the Sill interpreter. It ends 0 when a
  # search ran and was read; 2 when the plugin is not installed or the search is
  # switched off, where there is nothing to mend; and 1 when something is left
  # for the person to do or something failed, with its own lines saying what.
  # A plugin error message can contain private text. Leave it for someone
  # running the check on its own. The optional search never fails verify.
  check_conversations() {
    local conversation_status=0 conversation_said conversation_last
    conversation_said="$("$HOOK_PY" "$SILL_DIR/backend/sill_cli.py" conversations check --no-plugin-errors "$@" 2>&1)" || conversation_status=$?
    conversation_last="${conversation_said##*$'\n'}"
    if [[ "$conversation_status" == 0 ]]; then
      pass "conversation search works: \`sill conversations check\` ran a search and read its answer"
    elif [[ "$conversation_status" == 2 && "$conversation_last" == "Conversation search is "* ]]; then
      # Its own last line says which: not installed, switched off, or installed for another project only.
      note "$conversation_last That is not a failure: conversation search is optional (docs/conversation-search.md)."
    else
      CONVERSATIONS_TO_DO=1
      if [[ "$conversation_status" == 1 ]]; then
        printf '  TO DO: conversation search needs something from you. What `sill conversations check` said:\n'
      else
        # Not one of its three answers: the check itself did not run to its end.
        printf '  TO DO: `sill conversations check` stopped before it finished (status %s), so conversation search was not checked. What it said:\n' "$conversation_status"
      fi
      printf '%s\n' "$conversation_said" | sed -e 's/^\(.\)/      \1/'
    fi
  }
  if (( ${#HOOK_PROJECTS[@]} )); then
    for project in "${HOOK_PROJECTS[@]}"; do
      note "Conversation search for $project"
      check_conversations --project="$project"
    done
  else
    check_conversations
  fi
fi

# --- check 5 -------------------------------------------------------------------
say "Check 5/6: schema level current"
pass "migration ledger and public.memories.speaker checked in readiness"

# --- check 6 -------------------------------------------------------------------
say "Check 6/6: adapter conformance (inject/mint/capture/track, both harnesses)"
# The full proof (docs/adapters.md) is the backend test suite's own
# conformance file plus the mint-slot test it deliberately doesn't duplicate
# (see that doc's slot-2 section for why the split). pytest is a dev-only
# extra (backend/pyproject.toml's [dev] group), so it may not be present on
# an end-user install — degrade to a direct, dependency-free check of the
# capture slot (the one part cheap to prove with nothing but the stdlib)
# rather than skipping the check silently.
SILL_PY="$(sill_python)"
if "$SILL_PY" -c "import pytest" >/dev/null 2>&1; then
  note "conformance interpreter: $SILL_PY"
  if (cd "$SILL_DIR/backend" && "$SILL_PY" -m pytest \
        tests/test_adapter_conformance.py \
        "tests/test_notice.py::test_auto_store_argv_parses_for_both_harness_calling_shapes" \
        -q); then
    pass "adapter conformance suite green (pytest)"
  else
    fail "adapter conformance suite failed — see pytest output above, and docs/adapters.md"
  fi
else
  note "pytest not importable by $SILL_PY (dev-only extra) — running a direct capture-slot check instead."
  note "For the full four-slot suite, add pytest to that same interpreter — one of:"
  if command -v pipx >/dev/null 2>&1 && [[ "$SILL_PY" == *"/pipx/venvs/sill-memory/"* ]]; then
    note "  pipx inject sill-memory pytest pytest-asyncio"
  fi
  note "  \"$SILL_PY\" -m pip install -e \"$SILL_DIR/backend[dev]\""
  note "Then re-run ./verify.sh. Override the interpreter with SILL_PYTHON=<path> if it guessed wrong."
  if python3 - "$SILL_DIR" <<'PY'
import importlib.util
import sys
from pathlib import Path

root = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("_harness", root / "plugin" / "hooks" / "_harness.py")
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)

for name in ("claude-transcript.jsonl", "codex-rollout.jsonl"):
    path = root / "backend" / "tests" / "fixtures" / name
    records = list(h.iter_transcript_tool_uses(path))
    recall = [r for r in records if r.get("name") == "mcp__sill__recall_batch"]
    assert len(recall) == 1, f"{name}: expected 1 recall_batch record, got {len(recall)}"
    assert recall[0]["input"] == {"ids": ["11111111-1111-1111-1111-111111111111"]}, \
        f"{name}: normalized input did not match"
print("capture-slot check OK on both harness fixtures")
PY
  then
    pass "adapter capture-slot check green (no-pytest fallback — install pytest for the full four-slot suite)"
  else
    fail "adapter capture-slot check failed — see docs/adapters.md"
  fi
fi

if (( HOOKS_TO_DO && CONVERSATIONS_TO_DO )); then
  printf '\nNothing failed, and the hooks and conversation search still need something from you: see TO DO under check 4.\n'
elif (( HOOKS_TO_DO )); then
  printf '\nNothing failed, and the hooks still need something from you: see TO DO under check 4.\n'
elif (( CONVERSATIONS_TO_DO )); then
  printf '\nNothing failed, and conversation search still needs something from you: see TO DO under check 4.\n'
else
  printf '\nAll checks passed.\n'
fi
