"""Ask this machine's Codex how it reads a hooks.json, without a model call.

`codex app-server` speaks JSON-RPC on stdio, and its `hooks/list` method
answers with what Codex's own loader made of the hook files: every hook it
found, the key it files the hook's trust record under, whether that hook is
trusted, and any errors or warnings. That is the nearest thing to running
Codex that a test can do offline.

Both CODEX_HOME and HOME are the caller's throwaway folders, so nothing of the
machine owner's is read or written. Codex writes a few state files of its own
into that CODEX_HOME. The process started here is the only one stopped, by its
own handle.

Tests that use this skip on a machine with no `codex` on PATH (CI has none).
"""
import json
import os
import shutil
import subprocess
import threading
import time

import pytest


def codex_binary():
    return shutil.which("codex")


needs_codex = pytest.mark.skipif(codex_binary() is None, reason="no codex on PATH to ask")


def list_hooks(codex_home, home, cwd, timeout=30):
    """Codex's `hooks/list` answer for one working directory: hooks, errors and warnings."""
    env = dict(os.environ, CODEX_HOME=str(codex_home), HOME=str(home))
    proc = subprocess.Popen([codex_binary(), "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env, cwd=str(cwd))
    replies = {}

    def read_replies():
        for line in proc.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and "id" in message and ("result" in message or "error" in message):
                replies[message["id"]] = message

    threading.Thread(target=read_replies, daemon=True).start()

    def call(request_id, method, params):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}) + "\n")
        proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while request_id not in replies and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.05)
        return replies.get(request_id)

    try:
        started = call(1, "initialize", {"clientInfo": {"name": "sill-tests", "title": "Sill tests", "version": "0"}})
        if not started or "error" in started:
            pytest.skip("this codex did not start an app-server session")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "initialized"}) + "\n")
        proc.stdin.flush()
        listed = call(2, "hooks/list", {"cwds": [str(cwd)]})
        if not listed or "error" in listed:
            pytest.skip("this codex has no hooks/list to ask")
        return listed["result"]["data"][0]
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
