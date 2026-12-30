"""What verify.sh's handshake must still refuse, beyond test_env_and_mcp_wiring.py."""
import subprocess
import time

import pytest

from test_env_and_mcp_wiring import GOOD_SERVER, VERIFY_SH, make_stub, run_handshake

ANSWER = GOOD_SERVER.split("print(json.dumps")[0]
GOOD_RESULT = '{"isError": False, "content": [{"type": "text", "text": "[]"}]}'


def reply(result):
    return ANSWER + 'print(json.dumps({"jsonrpc": "2.0", "id": call["id"], ' + result + '}), flush=True)\n'


def test_the_stub_this_file_builds_on_passes(tmp_path):
    result = run_handshake(make_stub(tmp_path, "good", reply('"result": ' + GOOD_RESULT)))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("result", [
    # A server from before the flag: the failure is only in the text.
    '{"content": [{"type": "text", "text": "Error: the memory store did not answer: all slots taken"}]}',
    '{"isError": False, "content": []}',
    '{"isError": False}',
    '{"isError": False, "content": [{"type": "image", "data": "", "mimeType": "image/png"}]}',
    '{"isError": False, "content": [{"type": "text", "text": None}]}',
    '{"isError": False, "content": ["[]"]}',
], ids=["unflagged-error-text", "no-content", "content-missing", "not-text", "text-missing", "not-an-object"])
def test_a_store_read_that_shows_no_rows_and_no_success_fails(tmp_path, result):
    outcome = run_handshake(make_stub(tmp_path, "unread", reply('"result": ' + result)))
    assert outcome.returncode != 0 and not outcome.stdout
    assert "the get_goals store read failed" in outcome.stderr


def test_a_protocol_error_to_the_tool_call_fails(tmp_path):
    stub = make_stub(tmp_path, "refuses", reply('"error": {"code": -32602, "message": "unknown tool"}'))
    outcome = run_handshake(stub)
    assert outcome.returncode != 0 and "refused `get_goals`" in outcome.stderr and "unknown tool" in outcome.stderr


def test_the_tool_call_is_sent_with_empty_arguments(tmp_path):
    stub = ANSWER + 'assert call["params"]["arguments"] == {}\n' + reply('"result": ' + GOOD_RESULT)[len(ANSWER):]
    assert run_handshake(make_stub(tmp_path, "strict", stub)).returncode == 0


def test_one_time_limit_covers_both_replies(tmp_path):
    slow = GOOD_SERVER.replace("sys.stdout.write(json.dumps({", "import time\ntime.sleep(2)\nsys.stdout.write(json.dumps({", 1)
    slow = slow.replace("print(json.dumps(", "time.sleep(2)\nprint(json.dumps(", 1)
    started = time.monotonic()
    outcome = run_handshake(make_stub(tmp_path, "slow", slow), timeout_s="3")
    assert outcome.returncode != 0 and time.monotonic() - started < 6
    assert "no answer to `get_goals` within 3s" in outcome.stderr


def test_a_server_that_stops_listening_is_reported_not_crashed_on(tmp_path):
    deaf = GOOD_SERVER.split("ready =")[0].replace(
        "sys.stdout.write(json.dumps({", "import os, time\nos.close(0)\nsys.stdout.write(json.dumps({", 1)
    outcome = run_handshake(make_stub(tmp_path, "deaf", deaf + "time.sleep(3)\n"))
    assert outcome.returncode != 0
    assert "closed its input during the handshake" in outcome.stderr and "Traceback" not in outcome.stderr


def test_a_server_that_lingers_is_not_waited_on_past_the_limit(tmp_path):
    lingering = reply('"result": ' + GOOD_RESULT) + "import time\ntime.sleep(30)\n"
    started = time.monotonic()
    outcome = run_handshake(make_stub(tmp_path, "lingering", lingering), timeout_s="2")
    assert outcome.returncode == 0 and "sill 0.2.0" in outcome.stdout
    assert time.monotonic() - started < 4


@pytest.mark.parametrize("runtime_only, said, unsaid", [
    (1, "reports its version at initialization", "reads the store"),
    (0, "initializes and reads the store", "reports its version"),
])
def test_check_two_says_which_check_it_ran(runtime_only, said, unsaid):
    text = VERIFY_SH.read_text()
    start = text.index("# --- check 2")
    block = text[text.index("\n", start) + 1:text.index('if [[ -n "${SILL_MCP_CMD:-}" ]]', start)]
    program = f"say() {{ printf '%s\\n' \"$*\"; }}\nRUNTIME_ONLY={runtime_only}\n{block}"
    out = subprocess.run(["bash", "-c", program], capture_output=True, text=True, timeout=30).stdout
    assert said in out and unsaid not in out


@pytest.mark.parametrize("flag", [True, False])
def test_failed_read_includes_only_one_bounded_line_of_server_text(tmp_path, flag):
    words = "Error:   no room\n  try again\t" + "z" * 450
    result = {"isError": flag, "content": [{"type": "text", "text": words}]}
    outcome = run_handshake(make_stub(tmp_path, "full", reply('"result": ' + repr(result))))
    assert outcome.returncode == 1 and not outcome.stdout
    assert outcome.stderr.strip() == "the get_goals store read failed: " + " ".join(words.split())[:300]


def test_verify_points_to_the_failure_and_the_store_before_reinstallation():
    text = VERIFY_SH.read_text()
    check = text[text.index("# --- check 2"):text.index('pass "MCP handshake')]
    program = """
say() { :; }
fail() { echo "$*"; exit 1; }
sill_bin() { echo sill-mcp; }
mcp_handshake() { return 1; }
RUNTIME_ONLY=0
unset SILL_MCP_CMD
""" + check
    result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, timeout=10)
    assert result.returncode == 1
    advice = result.stdout
    assert advice.index("message above") < advice.index("running and not full") < advice.index("./install.sh")
