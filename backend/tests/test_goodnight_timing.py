"""The farewell test reads every prompt, so it must stay quick on a long paste."""
import json
import time

from test_hook_store_selection import load


def test_a_long_unbroken_paste_does_not_stall_the_prompt():
    hook = load("goodnight-checkpoint")
    paste = json.dumps({f"k{i}": i for i in range(16000)}, separators=(",", ":"))    # one token, no slash
    assert len(paste) >= 200_000 and " " not in paste and "/" not in paste
    started = time.perf_counter()
    assert hook.is_goodnight_message("Here is the export.\n" + paste, hook.load_triggers()) is False
    assert hook.is_goodnight_message("Goodnight! Here is the export.\n" + paste, hook.load_triggers()) is True
    assert time.perf_counter() - started < 1
