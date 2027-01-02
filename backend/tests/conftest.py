"""Shared pytest fixtures and path setup for the sill-memory backend tests.

The backend exposes top-level modules (see ``py-modules`` in pyproject.toml)
rather than a package, so make sure the backend root is importable whether
tests are run from the repo root or from ``backend/``.
"""

import ast
import atexit
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT.parent / "plugin/hooks"))

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


# ---------------------------------------------------------------------------
# No test reaches a conversation-search plugin that is really installed
# ---------------------------------------------------------------------------
#
# Sill's prompt hook finds an installed episodic-memory plugin by itself, in the
# home folder: Claude Code's record of it, and its index and archive of whole
# conversations. A test that runs the hook, or `sill conversations check`, in
# the home of whoever runs the suite would search that person's conversations
# with the test's prompt.
#
# So the suite has no such home. Here, before a test is collected, HOME becomes
# an empty folder made for this run, every setting that can name the plugin's
# or Claude Code's folders is taken out of the environment, and the search is
# switched off by its own setting as well. Every test starts in that state and
# every process a test starts inherits it, whatever a fixture then takes out by
# prefix (several remove every SILL_ and CLAUDE_ variable, which is how two
# tests once lost the switch and searched). In that state there is nothing to
# find: the search is off until a test switches it on by naming a stand-in
# command of its own, or by making a home of its own with a record in it.
#
# What could still reach the real home is a test that puts it back, or that
# starts a process with no HOME at all (a process then asks the system where
# home is). Every test is looked at for both when its body has run, and fails
# if it did either: stays_in_the_stand_in_home, below.

CONVERSATION_SEARCH_ENV = ("PERSONAL_SUPERPOWERS_DIR", "XDG_CONFIG_HOME", "TEST_DB_PATH")
# Every setting, besides HOME, by which the plugin's folders or Claude Code's or Codex's are found.
FOLDER_SETTINGS = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "EPISODIC_MEMORY_CONFIG_DIR", "EPISODIC_MEMORY_DB_PATH",
                   *CONVERSATION_SEARCH_ENV)
NO_CONVERSATIONS = "No results found.\n"     # the plugin's own answer when it finds nothing


def _own_homes() -> frozenset:
    """The home of whoever runs the suite: as the environment had it, and as the system has it.

    Only so that it can be known when it turns up. Nothing is read from it.
    """
    homes = {os.environ.get("HOME") or ""}
    try:
        import pwd
        homes.add(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:
        pass
    return frozenset(os.path.realpath(home) for home in homes if home)


OWN_HOMES = _own_homes()
SUITE_HOME = tempfile.mkdtemp(prefix="sill-suite-home-")
atexit.register(shutil.rmtree, SUITE_HOME, ignore_errors=True)
# Docker keeps which engine it talks to under the home folder. The tests that need a
# database find their engine as they did before the suite had a home of its own.
for _home in OWN_HOMES:
    if "DOCKER_CONFIG" not in os.environ and os.path.isdir(os.path.join(_home, ".docker")):
        os.environ["DOCKER_CONFIG"] = os.path.join(_home, ".docker")
os.environ["HOME"] = SUITE_HOME
for _name in FOLDER_SETTINGS:
    os.environ.pop(_name, None)
# Where an identity card is looked for when SILL_STATE_DIR is not set. A fixture that strips every
# SILL_ setting would otherwise leave a hook reading the card of whoever runs the suite.
os.environ.pop("XDG_STATE_HOME", None)
os.environ["SILL_EPISODIC_MEMORY_PATH"] = "off"


def _in_own_home(path: str) -> bool:
    """Whether a path is one of the places the plugin, Claude Code or Codex keep things in the real home."""
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        return False
    return any(real == home or real == place or real.startswith(place + os.sep)
               for home in OWN_HOMES for place in (os.path.join(home, ".claude"), os.path.join(home, ".codex"),
                                                   os.path.join(home, ".config")))


def left_the_stand_in_home(environ, children=()) -> list[str]:
    """What a test did by which a conversation search could reach the real home. [] when nothing.

    `environ` is the environment as the test's body left it; `children` holds,
    for each process the test started, what it was and the environment it was
    given (None for the test's own).
    """
    problems = []

    def look(env, whose):
        home = env.get("HOME")
        if not home:
            problems.append(f"{whose} has no HOME, so a program in it would ask the system for the real one")
        elif os.path.realpath(home) in OWN_HOMES:
            problems.append(f"{whose} has HOME set to the home of whoever runs the suite")
        for name in FOLDER_SETTINGS + ("SILL_EPISODIC_MEMORY_PATH",):
            if env.get(name) and _in_own_home(env[name]):
                problems.append(f"{whose} has {name} pointing into the home of whoever runs the suite")

    look(environ, "the test's environment")
    for what, env in children:
        if env is not None:
            look(env, f"the process it started ({what})")
    return problems


_children: list = []       # (what was started, the environment it was given) for the test now running
_popen_init = subprocess.Popen.__init__


def _noting_popen_init(self, args, *positional, **keywords):
    """subprocess.Popen, noting the environment each process of a test is given."""
    env = keywords["env"] if "env" in keywords else (positional[9] if len(positional) > 9 else None)
    try:
        first = args if isinstance(args, (str, bytes, os.PathLike)) else list(args)[0]
        _children.append((os.path.basename(os.fsdecode(first)), None if env is None else dict(env)))
    except Exception:
        _children.append(("a process", None if env is None else dict(env)))
    return _popen_init(self, args, *positional, **keywords)


subprocess.Popen.__init__ = _noting_popen_init


@pytest.fixture(autouse=True)
def stays_in_the_stand_in_home(monkeypatch):
    """Fail any test that could have reached a plugin in the real home.

    It asks for `monkeypatch` so that it is torn down before monkeypatch puts
    the environment back: what it looks at is the environment as the test's
    body left it, and every process the test started.
    """
    _children.clear()
    yield
    problems = left_the_stand_in_home(os.environ, _children)
    _children.clear()
    if problems:
        pytest.fail("This test could have reached a conversation-search plugin installed in the real home "
                    "folder: " + "; ".join(sorted(set(problems))) + ". Give it a home of its own (tmp_path). "
                    "See the note at the top of tests/conftest.py.", pytrace=False)


@pytest.fixture
def suite_home():
    """How the suite is kept out of the real home, for the tests that hold it to that."""
    return types.SimpleNamespace(home=SUITE_HOME, own_homes=OWN_HOMES, folder_settings=FOLDER_SETTINGS,
                                 left=left_the_stand_in_home, children=_children, conftest=Path(__file__))


@pytest.fixture(scope="session")
def _empty_state_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("sill-state-nobody")


@pytest.fixture(autouse=True)
def no_identity_card_but_a_tests_own(monkeypatch, _empty_state_dir):
    """The prompt hook reads the identity card at every prompt. Whoever runs this
    suite may have one (~/.local/state/sill/identity.json), and a hook started by
    a test would put their name in what it prints. Every test starts with the
    state directory pointed at an empty one; a test about a card sets its own.
    """
    monkeypatch.setenv("SILL_STATE_DIR", str(_empty_state_dir))


@pytest.fixture
def recall_hook(monkeypatch, capsys, tmp_path):
    """Run the actual prompt hook against synthetic core and archive boundaries."""
    hook = BACKEND_ROOT.parent / "plugin" / "hooks" / "spontaneous-recall.py"
    episodic_cli = tmp_path / "episodic-memory"
    episodic_cli.touch()
    # The plugin's folder, with an index in it: the hook makes no search where there is
    # none, and a file with nothing in it is none.
    superpowers = tmp_path / "superpowers"
    (superpowers / "conversation-index").mkdir(parents=True)
    (superpowers / "conversation-index" / "db.sqlite").write_bytes(b"SQLite format 3\x00")

    def run(*, settings=None, prompt="Cedar meadow survey records",
            store_response=None, episodes=NO_CONVERSATIONS, delays=None, word_rows="", payload=None):
        calls = {"store": [], "episodes": []}     # and "words", once a name or phrase is looked up
        elapsed = 0.0
        tally = threading.Lock()    # name lookups are made from several threads

        def spend(stage, args, timeout):
            nonlocal elapsed
            delay = (delays or {}).get(stage, 0)
            with tally:
                elapsed += min(delay, timeout)
            if delay > timeout:
                raise subprocess.TimeoutExpired(args, timeout)

        def fake_run(args, *, timeout, **kwargs):
            if args[0] == "git":
                spend("project", args, timeout)
                return subprocess.CompletedProcess(args, 0, str(tmp_path), "")
            if args[0] == str(episodic_cli):
                assert args[1:4] == ["search", prompt, "--limit"]
                calls["episodes"].append(int(args[4]))
                spend("episodes", args, timeout)
                return subprocess.CompletedProcess(args, 0, episodes, "")
            if args[0] == "docker" and "plainto_tsquery" in args[-1]:
                # One name or phrase looked up by itself, through the real word_rows and
                # the real transport: `timeout` is the wait the hook allowed it.
                calls.setdefault("words", []).append(timeout)
                spend("words", args, timeout)
                return subprocess.CompletedProcess(args, 0, word_rows, "")
            if args[0] == "docker" and "SELECT id::text,content FROM public.memories" in args[-1]:
                calls.setdefault("contents", []).append(timeout)
                spend("contents", args, timeout)
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[0] == "docker" and "UPDATE public.memories SET access_count" in args[-1]:
                calls.setdefault("access", []).append(timeout)
                spend("access", args, timeout)
                return subprocess.CompletedProcess(args, 0, "", "")
            raise AssertionError(f'Unexpected subprocess: {args}')

        from scripts import conversation_search
        from scripts import recall_core as core
        import _store

        real_fused = core.fused_recall

        def fused(text, previous='', **kwargs):
            """The real fusion over stand-in lanes. The lanes run side by side in
            production, so the store's wait is spent once; what the hook passes is
            checked against fused_recall's real signature, and a name in the prompt
            is looked up through the real word_rows (see fake_run)."""
            calls['store'].append(kwargs)
            try:
                spend('store', [], max(0, kwargs['deadline'] - time.monotonic()))
                if isinstance(store_response, Exception) or (store_response is not None and store_response.returncode):
                    raise core.RecallUnavailable('unavailable')
                answer = core.parse_memory_rows(store_response.stdout, kwargs['limit']) if store_response else []
            except (OSError, subprocess.SubprocessError):
                answer = core.RecallUnavailable('unavailable')
            except core.RecallUnavailable as unavailable:
                answer = unavailable

            def lane(fn, query):
                if isinstance(answer, Exception):
                    raise answer
                return [dict(row) for row in answer]

            return real_fused(text, previous, fetch=lane, **kwargs)

        def clock(*args, **kwargs):
            spend('clock', [], kwargs['timeout'])
            return []

        with monkeypatch.context() as patch:
            for name in tuple(os.environ):
                if name.startswith(("SILL_", "CLAUDE_", "EPISODIC_MEMORY_")) or name in CONVERSATION_SEARCH_ENV:
                    patch.delenv(name)
            patch.setenv("SILL_LOG_DIR", str(tmp_path))
            patch.setenv("SILL_STATE_DIR", str(tmp_path / "sill-state"))   # no card: see the fixture above
            patch.setenv("SILL_EPISODIC_MEMORY_PATH", str(episodic_cli))
            patch.setenv("PERSONAL_SUPERPOWERS_DIR", str(superpowers))
            # Where Claude Code would record an installed plugin: nothing is recorded here.
            patch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
            for name, value in (settings or {}).items():
                patch.setenv(name, value)
            patch.setattr(subprocess, "run", fake_run)
            # The conversation search has a runner of its own, which stops what it started.
            patch.setattr(conversation_search, "run_stopping_all", fake_run)
            patch.setattr(core, 'fused_recall', fused)
            patch.setattr(_store, 'query', clock)
            if delays is not None:
                patch.setattr(time, "monotonic", lambda: elapsed)
            patch.setattr(sys, "stdin", io.StringIO(json.dumps({
                "prompt": prompt, "session_id": "test-session", "cwd": str(tmp_path), **(payload or {}),
            })))
            with pytest.raises(SystemExit) as exited:
                runpy.run_path(str(hook), run_name="__main__")

        captured = capsys.readouterr()
        assert exited.value.code == 0
        assert captured.err == ""
        if delays is not None:
            calls["elapsed"] = elapsed
        return json.loads(captured.out), calls

    return run


@pytest.fixture
def prompt_hook(monkeypatch, tmp_path):
    """The prompt hook's definitions and its entry code, run separately in-process.

    `head()` returns a module holding everything spontaneous-recall.py defines
    before it reads its payload, so a test can call one function or replace one.
    `run(module, payload)` then executes the rest of the file against that module
    and returns what the hook printed (None if it printed nothing).

    Nothing live is behind it. Any subprocess (the database, git, a conversation
    search) raises; the hook's log, its session journal and the pattern sidecar
    live under `log_dir` in tmp_path; and the settings and session identity of
    whoever is running the suite are taken out of the environment. The identity
    card is looked for in `state_dir`, which does not exist until a test makes it.
    """
    hook = BACKEND_ROOT.parent / "plugin" / "hooks" / "spontaneous-recall.py"
    tree = ast.parse(hook.read_text(encoding="utf-8"))
    split = next(i for i, node in enumerate(tree.body) if "json.load(sys.stdin)" in ast.unparse(node))
    head_code, entry_code = (compile(ast.Module(body=body, type_ignores=[]), str(hook), "exec")
                             for body in (tree.body[:split], tree.body[split:]))

    def refuse(*args, **kwargs):
        raise RuntimeError("this test starts no subprocess: no database, no git, no search")

    from scripts import conversation_search
    from scripts import recall_core as core

    for name in tuple(os.environ):
        if name.startswith(("SILL_", "CLAUDE_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("SILL_EPISODIC_MEMORY_PATH", "off")     # as the whole suite has it: see the top of this file
    log_dir = tmp_path / "sill-log"
    log_dir.mkdir()
    monkeypatch.setenv("SILL_LOG_DIR", str(log_dir))
    state_dir = tmp_path / "sill-state"
    monkeypatch.setenv("SILL_STATE_DIR", str(state_dir))
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(conversation_search, "run_stopping_all", refuse)   # the conversation search's own runner
    monkeypatch.setattr(core, "full_contents", lambda ids, **kw: {})
    monkeypatch.setattr(core, "record_exposure", lambda ids, **kw: None)

    def head():
        module = types.ModuleType("spontaneous_recall_under_test")
        module.__file__ = str(hook)
        exec(head_code, module.__dict__)
        return module

    def run(module, payload):
        printed = io.StringIO()
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
            patch.setattr(sys, "stdout", printed)
            try:
                exec(entry_code, module.__dict__)
            except SystemExit as stop:
                assert stop.code in (0, None)
        return json.loads(printed.getvalue()) if printed.getvalue().strip() else None

    return types.SimpleNamespace(head=head, run=run, log_dir=log_dir, state_dir=state_dir, path=hook)
