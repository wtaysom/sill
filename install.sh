#!/usr/bin/env bash
# install.sh — one-shot Sill installer.
#
# Installs the backend, starts and checks the local runtime, imports the
# optional seed, and connects the selected MCP clients. Run it again to
# reuse the same Compose project and backend/.env.
#
# For Claude Code and Codex, with memory and hooks in every project:
#   ./install.sh --client claude-code --client codex --scope home
#
# Flags:
#   --scope home|project   Where hooks are wired (default: project). This is
#                          a real tradeoff, not a style choice (see
#                          docs/extending.md):
#                            project — narrower blast radius: only the
#                              project you --hooks-for gets recall on its
#                              prompts and the guards.
#                            home    — every prompt in every project pays
#                              the recall hook's latency; in exchange you
#                              never re-wire hooks per project again.
#                          The scope is about hooks only. The memory tools
#                          are cross-project either way: the Sill server is
#                          registered with each client as a whole, so that
#                          client's sessions in any project can read and
#                          write the one store.
#   --embedding-profile raw|embeddinggemma-search-v1
#                          Fresh store profile (default: raw; reruns preserve it).
#   --no-seed              Skip the methodology seed.
#   --client TARGET        Select claude-code, codex, or claude-desktop.
#                          Repeat to select more than one. If omitted,
#                          connect the detected Claude Code and Codex CLIs.
#                          Hooks are wired for the selected or detected
#                          Claude Code and Codex only.
#   --adopt-legacy         Replace an ambiguous bare sill-mcp registration.
#   --hooks-for <project>  Write per-project hook configs into <project>/.claude
#                          and <project>/.codex. Applies with --scope project
#                          (the default). Not with --scope home, which already
#                          covers that project: with both, Codex lists every
#                          hook twice. Your home folder is not a project: for
#                          hooks everywhere, use --scope home.
#   --dry-run              Print each step without doing it.
#   --help                 Show this help.

set -euo pipefail

# --- argparse -----------------------------------------------------------------
EMBEDDING_PROFILE=raw
NO_SEED=0
DRY_RUN=0
HOOKS_FOR=""
SCOPE="project"
ADOPT_LEGACY=0
CLIENTS=()

usage() {
  sed -n '2,/^$/p' "$0"
}

while (( $# )); do
  case "$1" in
    --embedding-profile)
      [[ $# -ge 2 ]] || { echo "install.sh: --embedding-profile requires a value" >&2; exit 2; }
      case "$2" in
        raw|embeddinggemma-search-v1) EMBEDDING_PROFILE="$2" ;;
        *) echo "install.sh: invalid --embedding-profile (use raw or embeddinggemma-search-v1)" >&2; exit 2 ;;
      esac
      shift 2
      ;;
    --no-seed)
      NO_SEED=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --hooks-for)
      [[ $# -ge 2 ]] || { echo "install.sh: --hooks-for requires a path" >&2; exit 2; }
      HOOKS_FOR="$2"
      shift 2
      ;;
    --client)
      [[ $# -ge 2 ]] || { echo "install.sh: --client requires a target" >&2; exit 2; }
      case "$2" in
        claude-code|codex|claude-desktop) ;;
        *) echo "install.sh: unknown client: $2 (use claude-code, codex, or claude-desktop)" >&2; exit 2 ;;
      esac
      CLIENTS[${#CLIENTS[@]}]="$2"
      shift 2
      ;;
    --adopt-legacy)
      ADOPT_LEGACY=1
      shift
      ;;
    --scope)
      [[ $# -ge 2 ]] || { echo "install.sh: --scope requires a value (home or project)" >&2; exit 2; }
      SCOPE="$2"
      case "$SCOPE" in
        home|project) ;;
        *)
          echo "install.sh: invalid --scope '$SCOPE' — valid values: home, project" >&2
          exit 2
          ;;
      esac
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      echo "install.sh: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$SCOPE" == home && -n "$HOOKS_FOR" ]]; then
  cat >&2 <<EOF
install.sh: --scope home and --hooks-for cannot be used together.
  --scope home wires the hooks for every project, that one included.
  With separate home and project files, Codex can run each hook twice.
  Nothing was installed or changed. Run this again with one of the two.
  To check an earlier install, run ./verify.sh --hooks-for "$HOOKS_FOR".
EOF
  exit 2
fi

# A project that is not there would stop the install at step 9, after
# everything else had run. The home folder is not a project: its .codex is
# the folder Codex keeps its own hooks.json in, so that one file would be
# written, read and counted as two.
if [[ -n "$HOOKS_FOR" ]]; then
  if [[ ! -d "$HOOKS_FOR" ]]; then
    echo "install.sh: --hooks-for $HOOKS_FOR: no such folder. Nothing was installed or changed." >&2
    exit 2
  fi
  if [[ "$(cd "$HOOKS_FOR" >/dev/null && pwd -P)" == "$(cd "$HOME" >/dev/null && pwd -P)" ]]; then
    cat >&2 <<EOF
install.sh: --hooks-for names your home folder, which is not a project.
  For hooks in every project, use --scope home in place of --hooks-for.
  For hooks in one project, give --hooks-for that project's folder.
  Nothing was installed or changed.
EOF
    exit 2
  fi
fi

# shellcheck source=scripts/install_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/scripts/install_common.sh"

# What step 9 did to each hook file, one line each, for the closing lines.
HOOK_REPORT=""

say() { printf '\n=== %s ===\n' "$*"; }
note() { printf '    %s\n' "$*"; }

step_preflight() {
  say "Step 1/10: preflight"
  local command
  for command in docker python3; do
    if ! command -v "$command" >/dev/null 2>&1; then
      echo "install.sh: missing prerequisite: $command" >&2
      return 1
    fi
  done
  sill_require_python
  if (( ${#CLIENTS[@]} == 0 )); then
    if command -v claude >/dev/null 2>&1; then CLIENTS[0]=claude-code; fi
    if command -v codex >/dev/null 2>&1; then CLIENTS[${#CLIENTS[@]}]=codex; fi
  fi
  sill_select_embeddings
}

step_install_backend() {
  say "Step 2/10: install backend (sill / sill-mcp / sill-worker)"
  sill_install_backend
}

step_prepare_instance() {
  if (( DRY_RUN )); then
    sill_preserve_embedding_identity --install
    sill_database_notice install
    note "DRY: embedding profile $EMBEDDING_PROFILE (existing active profiles preserved)"
    note "DRY: would select the Compose instance and create a private $SILL_ENV_FILE if absent"
    return
  fi
  local mode=install
  if (( ${#CLIENTS[@]} )) || [[ -n "$HOOKS_FOR" || "$SCOPE" == home ]]; then mode=persist; fi
  sill_prepare_instance "$mode"
  sill_preserve_embedding_identity --install
  # An installer rerun keeps an older database container exactly as it is.
  sill_database_notice install
  sill_create_env_file
  if (( ${#CLIENTS[@]} )); then
    # A registration that cannot be made is found here, before a service is started.
    if ! register_clients --dry-run; then
      echo "install.sh: a client could not be registered (see the line above), so the install stopped here. No service was started and no client's settings were changed." >&2
      return 1
    fi
  fi
  if [[ "$EMBEDDING_PROFILE" != raw ]]; then
    sill_install_profile reserve
  fi
}

step_docker_up() {
  say "Step 3/10: build images and start db, embeddings, rabbitmq"
  sill_build_runtime
  sill_start_runtime
}

step_wait_healthy() {
  say "Step 4/10: wait for the schema and start the maintenance worker"
  local timeout="${SILL_INSTALL_WAIT_HEALTHY_S:-$SILL_WAIT_HEALTHY_DEFAULT}"
  if [[ "$EMBEDDING_PROFILE" == raw ]]; then
    sill_run sill_finish_runtime "$timeout"
  else
    sill_run sill_wait_healthy "$timeout" db embeddings rabbitmq
    sill_run sill_check_running_instance
    sill_run sill_install_profile activate
    sill_run sill_start_maintenance "$timeout"
  fi
}

step_import_seed() {
  say "Step 5/10: import methodology seed"
  if (( NO_SEED )); then
    note "--no-seed: skipping"
  else
    sill_run sill_import_seed
  fi
}

# The link is a fixed name for this checkout's plugin folder, for hook commands
# written by hand (docs/extending.md). The commands step 9 writes name the
# scripts in the checkout itself, so an install does not depend on it: where it
# cannot be made, the install says so and goes on.
step_plugin_symlink() {
  say "Step 6/10: symlink plugin into ~/.claude/plugins/local"
  local dir="$HOME/.claude/plugins/local" why
  if (( DRY_RUN )); then
    sill_run mkdir -p "$dir"
    sill_run ln -sfn "$SILL_DIR/plugin" "$dir/sill-plugin"
    return 0
  fi
  if ! why="$(mkdir -p "$dir" 2>&1 && ln -sfn "$SILL_DIR/plugin" "$dir/sill-plugin" 2>&1)"; then
    # The tool's own reason, without the path it has just been given: "Permission denied".
    note "NOT LINKED: $dir/sill-plugin could not be made (${why##*: }). Nothing in this install needs that link."
  fi
}

register_clients() {
  local cli mcp target
  if (( ${#CLIENTS[@]} == 0 )); then
    note "No agent CLI detected. Use --client to select a client explicitly."
    return
  fi
  if (( DRY_RUN )); then
    for target in "${CLIENTS[@]}"; do
      note "DRY: would connect $target to $SILL_ENV_FILE"
    done
    return
  fi
  cli="$(sill_bin sill)" || return 1
  mcp="$(sill_bin sill-mcp)" || return 1
  if (( ADOPT_LEGACY )); then set -- "$@" --adopt-legacy; fi
  for target in "${CLIENTS[@]}"; do
    "$cli" connect "$target" --env-file "$SILL_ENV_FILE" --mcp-command "$mcp" "$@" || return 1
  done
}

step_mcp_wiring() {
  say "Step 8/10: register Sill with the selected clients"
  register_clients
}

# Write Sill's hooks into a Codex hooks.json ($2) or a Claude Code settings
# file, from template $1. scripts/install_hooks.py keeps whatever else the file
# holds. A Codex file that holds none of Sill's hooks gets them added; one that
# holds Sill's earlier hooks is changed only by ./upgrade.sh --force-hooks,
# which shows the difference first. Shared by --scope project (the project's
# .codex/hooks.json and .claude/settings.local.json) and --scope home
# (~/.claude/settings.json and ~/.codex/hooks.json, or $CODEX_HOME/hooks.json).
#
# A sixth argument is the project the file belongs to: a project's file is
# never written through a link that leads out of that project.
#
# Returns 0 whether or not the file was written: a file Sill could not use is
# said loudly here and again in the closing lines, and the install goes on.
# HOOKS_LAST is 1 when this call left the file without Sill's hooks, and 2 when
# the hooks are in it and the file itself switches every hook off.
HOOKS_LAST=0
_wire_hooks() {
  local kind="$1" template="$2" dst="$3" plugin_dir="$4" sill_py="$5" project="${6:-}" flags=(--first-wiring) status=0
  if [[ "$kind" == codex ]]; then flags[${#flags[@]}]=--codex; fi
  if (( DRY_RUN )); then flags[${#flags[@]}]=--dry-run; fi
  if [[ -n "$project" ]]; then flags[${#flags[@]}]=--project; flags[${#flags[@]}]="$project"; fi
  if [[ -n "$HOOK_REPORT" ]]; then flags[${#flags[@]}]=--report; flags[${#flags[@]}]="$HOOK_REPORT"; fi
  HOOKS_LAST=0
  python3 "$SILL_DIR/scripts/install_hooks.py" "$template" "$dst" "$plugin_dir" "$sill_py" "$SILL_ENV_FILE" "${flags[@]}" || status=$?
  case "$status" in
    0) ;;
    3) HOOKS_LAST=1 ;;    # a file Sill cannot read or could not write; install_hooks.py has named it
    4) HOOKS_LAST=2 ;;    # written, and switched off in the file itself; install_hooks.py has said so
    *) HOOKS_LAST=1       # an error of its own: it has said what it can, and the closing lines read the files
       note "NOT WIRED: Sill could not finish with $dst (status $status). The closing lines say what is in it now." ;;
  esac
}

_render_codex_hooks() {
  _wire_hooks codex "$@"
}

_merge_claude_hooks() {
  _wire_hooks claude "$@"
}

# Idempotently append plugin/claude.home.md.template's ambient-instructions
# block to ~/.claude/CLAUDE.md. Never touches anything already in that
# file — it's the operator's own global instructions file, which may
# already carry substantial unrelated content — keyed on a marker comment
# so a second run is a no-op instead of a duplicate append. The block is
# added at the end of the file, byte for byte: what is already there is not
# read back and written again, so its line endings stay as they are.
_install_home_ambient_file() {
  local plugin_dir="$1"
  local template="$plugin_dir/claude.home.md.template"
  local dst="$HOME/.claude/CLAUDE.md"
  if (( DRY_RUN )); then
    note "DRY: would idempotently append $template -> $dst"
    return 0
  fi
  mkdir -p "$(dirname "$dst")" 2>/dev/null || true
  python3 - "$template" "$dst" <<'PY'
import os, pathlib, stat, sys
template_path, dst_path = sys.argv[1:3]
block = pathlib.Path(template_path).read_bytes().rstrip(b"\n") + b"\n"
marker = b"<!-- sill:home-scope-ambient -->"
dst = pathlib.Path(dst_path)
try:
    try:
        # Without waiting: a named pipe in that place must not hold the install.
        descriptor = os.open(dst, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        existing = b""
    else:
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise OSError(None, "it is not an ordinary file")
            existing = stream.read()
    if marker in existing:
        print(f"  {dst} already has the Sill ambient block; nothing to do")
    else:
        newline = b"\r\n" if b"\r\n" in existing else b"\n"
        gap = b"" if not existing or existing.endswith(newline * 2) else newline if existing.endswith(b"\n") else newline * 2
        with open(dst, "ab") as stream:
            stream.write(gap + block)
        print(f"  appended Sill ambient block -> {dst}")
except OSError as exc:
    # The hooks are wired and do not need this note. Say so and go on to the closing lines.
    reason = exc.strerror or type(exc).__name__
    print(f"  NOT ADDED: the Sill ambient block could not be written to {dst} ({reason}). The hooks work without it.")
PY
}

# Codex reads hooks.json from CODEX_HOME when that is set. `sill connect codex`
# resolves it the same way for config.toml (backend/client_config.py), so the
# hooks and the server entry go to one directory.
_codex_home() {
  if [[ -z "${CODEX_HOME:-}" ]]; then
    printf '%s\n' "$HOME/.codex"
    return
  fi
  python3 -c 'import os; from pathlib import Path; print(Path(os.environ["CODEX_HOME"]).expanduser().absolute())'
}

# --- step 9: hook wiring, per --scope and for the selected clients ----------------
step_hook_wiring() {
  say "Step 9/10: hook wiring (scope: $SCOPE)"
  local plugin_dir="$SILL_DIR/plugin"
  local template="$SILL_DIR/plugin/codex.hooks.json.template"
  local sill_py client want_claude=0 want_codex=0 codex_home
  sill_py="$(sill_python)"

  if [[ "$SCOPE" != home && -z "$HOOKS_FOR" ]]; then
    note "No hooks were asked for, so this run wired none."
    return 0
  fi
  for client in ${CLIENTS[@]+"${CLIENTS[@]}"}; do
    case "$client" in
      claude-code) want_claude=1 ;;
      codex) want_codex=1 ;;
    esac
  done
  if (( ! want_claude && ! want_codex )); then
    note "NOT WIRED: hooks are for Claude Code and Codex, and neither was selected or found on PATH."
    note "Run this again with --client claude-code or --client codex (or both)."
    return 0
  fi
  if (( ! DRY_RUN )) && [[ -z "$HOOK_REPORT" ]]; then
    HOOK_REPORT="$(mktemp "${TMPDIR:-/tmp}/sill-hook-report-XXXXXXXX")"
  fi
  codex_home="$(_codex_home)"

  if [[ "$SCOPE" == "home" ]]; then
    note "home scope: every prompt in every project will pay the recall hook's latency, and any project's work can reach this one store."
    if (( want_codex )); then
      if [[ "$codex_home" != "$HOME/.codex" ]]; then
        note "CODEX_HOME is set: Codex hooks go to $codex_home/hooks.json"
      fi
      _render_codex_hooks "$template" "$codex_home/hooks.json" "$plugin_dir" "$sill_py"
    fi
    if (( want_claude )); then
      _merge_claude_hooks "$template" "$HOME/.claude/settings.json" "$plugin_dir" "$sill_py"
      # The note tells every session that the hooks run. It is added only when the file
      # registers at least one of them (a file left as it was may hold none that this
      # version can call its own) and does not switch them off.
      local registered=0 all=0 which=-
      case "$HOOKS_LAST" in
        0) read -r registered all which <<< "$(python3 "$SILL_DIR/scripts/check_hooks.py" covers --client claude-code "$HOME/.claude/settings.json" 2>/dev/null || printf '0 0 -')"
           if (( DRY_RUN )) || [[ "$registered" != 0 ]]; then
             _install_home_ambient_file "$plugin_dir"
           else
             note "The Sill note was NOT added to $HOME/.claude/CLAUDE.md: it says the hooks are registered, and $HOME/.claude/settings.json registers none of this version's."
           fi ;;
        2) note "The Sill note was NOT added to $HOME/.claude/CLAUDE.md: it says the hooks run, and $HOME/.claude/settings.json switches them off." ;;
      esac
    fi
    return 0
  fi

  local target covered total names
  target="$(cd "$HOOKS_FOR" && pwd)"
  note "project scope target: $target (the memory tools work in every project)"
  if (( want_codex )); then
    # Codex loads its home file in every project. Only when that file holds the whole
    # set is a second set here nothing but doubles. When it holds some of them, this
    # project still gets its file, and the closing lines name the hooks that are in both.
    read -r covered total names <<< "$(python3 "$SILL_DIR/scripts/check_hooks.py" covers "$codex_home/hooks.json" 2>/dev/null || printf '0 0 -')"
    if [[ "$total" != 0 && "$covered" == "$total" && ! "$target/.codex/hooks.json" -ef "$codex_home/hooks.json" ]]; then
      note "NOT WRITTEN: $target/.codex/hooks.json. $codex_home/hooks.json already holds all $total of Sill's hooks, and Codex loads that file in every project. With a second set here Codex would list each hook twice."
      if [[ -n "$HOOK_REPORT" ]]; then
        printf 'skipped\tcodex\tproject\t%s\t%s\n' "$target/.codex/hooks.json" \
          "$codex_home/hooks.json already holds all $total of Sill's hooks, and Codex loads that file in every project. With a second set here Codex would list each hook twice." >> "$HOOK_REPORT"
      fi
    else
      _render_codex_hooks "$template" "$target/.codex/hooks.json" "$plugin_dir" "$sill_py" "$target"
    fi
  fi
  if (( want_claude )); then
    _merge_claude_hooks "$template" "$target/.claude/settings.local.json" "$plugin_dir" "$sill_py" "$target"
  fi
}

step_verify() {
  say "Step 7/10: verify the runtime and MCP handshake"
  # The hooks are wired two steps on, and checked there for the closing lines.
  if (( NO_SEED )); then
    sill_run "$SILL_DIR/verify.sh" --no-hooks --no-seed
  else
    sill_run "$SILL_DIR/verify.sh" --no-hooks
  fi
  sill_check_database_identity
}

# --- step 10: banner ----------------------------------------------------------
# One line for each client: its memory server, its hooks and the file they are
# in, and the command that wires them when they are not. scripts/check_hooks.py
# reads this from the files themselves, so a rerun that changed nothing says
# the same as the run that wrote them. It runs nothing that a hook file says.
# It starts Sill's own hook scripts once each, under the interpreter step 9
# wrote into the hook commands, and says how each ended. Every command it
# gives repeats what this install chose: clients, scope or project, --no-seed.
_client_lines() {
  local flags=() client sill_py
  sill_py="$(sill_python)"
  for client in ${CLIENTS[@]+"${CLIENTS[@]}"}; do
    flags[${#flags[@]}]=--client; flags[${#flags[@]}]="$client"
  done
  if [[ "$SCOPE" == home ]]; then flags[${#flags[@]}]=--scope; flags[${#flags[@]}]=home; fi
  if [[ -n "$HOOKS_FOR" ]]; then flags[${#flags[@]}]=--hooks-for; flags[${#flags[@]}]="$HOOKS_FOR"; fi
  if (( NO_SEED )); then flags[${#flags[@]}]=--no-seed; fi
  if [[ -n "$HOOK_REPORT" ]]; then flags[${#flags[@]}]=--report; flags[${#flags[@]}]="$HOOK_REPORT"; fi
  "$sill_py" "$SILL_DIR/scripts/check_hooks.py" --checkout "$SILL_DIR" --interpreter "$sill_py" banner ${flags[@]+"${flags[@]}"} ||
    note "Could not read back the clients' settings. Check the hooks with: $(_verify_command)"
  if [[ -n "$HOOK_REPORT" ]]; then rm -f -- "$HOOK_REPORT"; HOOK_REPORT=""; fi
}

# The ./verify.sh command that fits the install just made. Plain ./verify.sh
# stops at the seed check on a store that was installed without the seed, and
# reads a project's hook files only when the project is named.
_verify_command() {
  local command="./verify.sh"
  if (( NO_SEED )); then command="$command --no-seed"; fi
  if [[ -n "$HOOKS_FOR" ]]; then
    command="$command --hooks-for $(printf '%q' "$(cd "$HOOKS_FOR" >/dev/null && pwd)")"
  fi
  printf '%s\n' "$command"
}

step_banner() {
  say "Step 10/10: next steps"
  if (( DRY_RUN )); then return; fi
  printf '    Sill is installed.\n\n'
  _client_lines
  # What comes next, in the order it is done. The verify line is one line by
  # itself: the command in it is the one that fits this install.
  cat <<'EOF'

    Restart each connected client, then approve the Sill tool calls if
    prompted for permission.
EOF
  printf '    To check the install and its hooks again: %s\n' "$(_verify_command)"
  cat <<'EOF'
    That also runs `sill conversations check`, for search over your past
    conversations, which a separate plugin adds: docs/conversation-search.md
    Then go on in docs/onboarding/first-evening.md, which has the rest in
    order: see a hook run in each client, remember a test preference and
    recall it in a fresh session, then the first reading
    (onboarding/first-reading.md), in which the new instance reads some of
    your work and the two of you settle its name.

    Optional follow-ups, in docs/onboarding/README.md: backfill with
    consent, or schedule beats.

    To remove Sill: ./uninstall.sh, which says what it leaves for you to remove by hand.
    To wipe the db and re-seed: ./reset.sh
EOF
  sill_path_note
}

# --- main ---------------------------------------------------------------------
# Guarded so backend/tests/test_install_scope.py can `source` this file to
# unit-test individual step/helper functions (e.g. _install_home_ambient_file)
# against a tmp HOME without running the full 10-step pipeline. True whenever
# this file is executed directly (./install.sh or bash install.sh, the only
# ways a real operator runs it) and false when sourced.
if [[ "${BASH_SOURCE[0]:-$0}" == "$0" ]]; then
  # The second half is for an install that stops between step 9 and step 10.
  trap 'sill_cleanup_instance; if [[ -n "$HOOK_REPORT" ]]; then rm -f -- "$HOOK_REPORT"; fi' EXIT
  step_preflight
  step_install_backend
  step_prepare_instance
  step_docker_up
  step_wait_healthy
  step_import_seed
  step_plugin_symlink
  step_verify
  step_mcp_wiring
  step_hook_wiring
  step_banner
fi
