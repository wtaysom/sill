"""Shared pytest fixtures and path setup for the sill-memory backend tests.

The backend exposes top-level modules (see ``py-modules`` in pyproject.toml)
rather than a package, so make sure the backend root is importable whether
tests are run from the repo root or from ``backend/``.
"""

import ast
import io
import json
import os
import runpy
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT.parent / "plugin/hooks"))

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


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

    def run(*, settings=None, prompt="Cedar meadow survey records",
            store_response=None, episodes="", delays=None, word_rows=""):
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
                if name.startswith(("SILL_", "CLAUDE_")):
                    patch.delenv(name)
            patch.setenv("SILL_LOG_DIR", str(tmp_path))
            patch.setenv("SILL_STATE_DIR", str(tmp_path / "sill-state"))   # no card: see the fixture above
            patch.setenv("SILL_EPISODIC_MEMORY_PATH", str(episodic_cli))
            for name, value in (settings or {}).items():
                patch.setenv(name, value)
            patch.setattr(subprocess, "run", fake_run)
            patch.setattr(core, 'fused_recall', fused)
            patch.setattr(_store, 'query', clock)
            if delays is not None:
                patch.setattr(time, "monotonic", lambda: elapsed)
            patch.setattr(sys, "stdin", io.StringIO(json.dumps({
                "prompt": prompt, "session_id": "test-session", "cwd": str(tmp_path),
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

    from scripts import recall_core as core

    for name in tuple(os.environ):
        if name.startswith(("SILL_", "CLAUDE_")):
            monkeypatch.delenv(name)
    log_dir = tmp_path / "sill-log"
    log_dir.mkdir()
    monkeypatch.setenv("SILL_LOG_DIR", str(log_dir))
    state_dir = tmp_path / "sill-state"
    monkeypatch.setenv("SILL_STATE_DIR", str(state_dir))
    monkeypatch.setattr(subprocess, "run", refuse)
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
