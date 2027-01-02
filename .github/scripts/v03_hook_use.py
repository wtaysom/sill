"""The installed prompt hook, run as a harness runs it, on the upgraded store.

v03_upgrade_rehearsal.py calls this once the upgrade has been checked. Each
message in v03_rehearsal_messages.json is handed to the UserPromptSubmit
command the installer wrote, as a process, with the payload Claude Code sends
and again with the payload Codex sends. What the hook printed is kept whole,
so that a reader can later be shown exactly what an assistant would be shown.

Each lookup case is run with both lookups on, names alone, both off,
phrases alone and both on again. The same memory must appear under the
expected label every time the relevant lookup is on. Both controls must
show ordinary recall without that memory, or, for a phrase, both may
show it unlabelled. The latter proves only that the phrase labels a memory
already shown. Each harness must show each lookup bringing in a memory
absent from both controls. Inconclusive cases count for nothing and the
log prints exactly what their controls showed. No case may fail.

The memories are built for this (v03_rehearsal_memories.jsonl): sixteen are
about one subject, more than the fifteen rows a recall lane returns, and the
messages are about that subject; each name is held by two memories that say
little else, and each quoted title by one note about something different.

Last, who the session is (identity_use). The rehearsal's home has no identity
card, so every run above must open with the [TIME] line and, where only that
line is promised, hold nothing else. Then the installed `sill identity set`
writes a card, from a shell that is not the project, and the installed hook
must say it on the very next prompt under each payload: one [IDENTITY] line
as the first line of the context, word for word what this file expects, the
[TIME] line straight after it, and neither in the summary the person sees.
The hook's log must name the card it read: the one the command wrote, at the
place the documents give, and no other. The card is read between the steps:
the person's name alone must not christen it, and the first name must, at the
moment it is given. That is the hook finding the card the command wrote, with
nothing set but HOME.

The payloads. Claude Code's fields are the ones its hook reference lists for
UserPromptSubmit. For Codex, the captured fixture in backend/tests/fixtures
establishes session_id and turn_id; transcript_path, model and permission_mode
follow Codex's hook documentation and are not confirmed by a capture in this
repository. No client is started here: that a client fires the hook and shows
its text to the model is not tested by this job.
"""
from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import subprocess
import time
from uuid import NAMESPACE_URL, UUID, uuid5

HERE = Path(__file__).resolve().parent
MESSAGES_FILE = HERE / "v03_rehearsal_messages.json"
SHAPES = ("claude", "codex")
BROUGHT_IN = "PASS (brought in)"
LABELLED = "PASS (labelled)"
OFF = {"SILL_RECALL_NAME_LOOKUPS": "0", "SILL_RECALL_QUOTED_LOOKUPS": "0"}
LOOKUP_RUNS = {"on-1": {}, "name-only": {"SILL_RECALL_QUOTED_LOOKUPS": "0"}, "off": OFF,
               "phrase-only": {"SILL_RECALL_NAME_LOOKUPS": "0"}, "on-2": {}}
HOST_TIMEOUT = 45      # the wiring template's timeout for this hook
CONTEXT_CAP = 9500     # the hook keeps its context under this (docs/hooks.md, "Output size")
# What the hook says, in what it prints or in its log, when the store or its own code failed.
OUTAGE = ("Selected store unavailable", "Store recall failed", "Store recall incomplete",
          "[RECALL UNAVAILABLE]", "[RECALL INCOMPLETE]")
# The hook logs the same notice for a timeout and a failed query. Either
# should fail the case on the rehearsal's small store, even if recall worked.
BROKEN = ("Recall store unavailable", "Recall queries failed", "Full content fetch failed", "Name lookups error", "lookup error",
          "module not loaded", "Passage recall error", "lookup could not complete", "ran out of time")
MEMORY_LINE = re.compile(r"^  \d+\. \[")
ORDINARY_HEADING = "[SPONTANEOUS RECALL] Ordinary recall uses this message"
LOOKUP_HEADING = ("[SPONTANEOUS RECALL] on= marks a name or phrase lookup. For unmarked rows, "
                  "ordinary recall uses this message")
LONG_HEADING = ("[SPONTANEOUS RECALL] Up to 5 rows total for this long message. "
                "on= quotes the part, name or phrase for each row. Parts without rows may still have memories.")
LONG_NAMES = "Thursday Pettifer Monday Sorrel Marrable"
# Who the rehearsal's instance is told it is. Invented, like everything else here.
PERSON, NAME = "Hester Quill", "Wren"
NO_NAME_YET = f"[IDENTITY] You are the Sill instance that works with {PERSON}. You have no name yet."
CHRISTENED = f"[IDENTITY] You are {NAME}, the Sill instance that works with {PERSON}. Your charter: {{charter}}."


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def on_a_hosted_runner():
    return os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"


def load_messages(path=MESSAGES_FILE):
    data = json.loads(path.read_text(encoding="utf-8"))
    names = [case["case"] for case in data["twins"] + data["singles"]]
    require(len(set(names)) == len(names), "two cases share a name")
    for case in data["twins"]:
        require(case["kind"] in ("name", "phrase") and case["labels"], f"{case['case']} names no lookup to prove")
    return data


def freeze_history(directory, history):
    """One earlier exchange with fixed times, in each harness's own transcript schema, read-only.

    Every run of a given harness is handed the same bytes. The session clock
    reads both transcripts. Previous-turn recall reads only Claude Code's.
    """
    directory.mkdir(parents=True)
    claude = [{"type": "user", "timestamp": history["asked"], "sessionId": history["session"],
               "message": {"role": "user", "content": history["question"]}},
              {"type": "assistant", "timestamp": history["answered"], "sessionId": history["session"],
               "message": {"role": "assistant", "content": [{"type": "text", "text": history["reply"]}]}}]
    codex = [{"timestamp": history["asked"], "type": "response_item",
              "payload": {"type": "message", "role": "user",
                          "content": [{"type": "input_text", "text": history["question"]}]}},
             {"timestamp": history["answered"], "type": "response_item",
              "payload": {"type": "message", "role": "assistant",
                          "content": [{"type": "output_text", "text": history["reply"]}]}}]
    paths = {}
    for shape, entries in (("claude", claude), ("codex", codex)):
        path = directory / f"{shape}.jsonl"
        path.write_text("".join(json.dumps(entry, separators=(",", ":")) + "\n" for entry in entries),
                        encoding="utf-8")
        path.chmod(0o444)
        paths[shape] = path
    return paths


def sha256_of(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def payload_for(shape, session, transcript, project, prompt):
    """What the harness writes to the hook's standard input."""
    prompt_id = str(uuid5(NAMESPACE_URL, f"{session}/{prompt}"))
    if shape == "claude":
        return {"session_id": session, "prompt_id": prompt_id, "transcript_path": str(transcript), "cwd": str(project),
                "permission_mode": "default", "hook_event_name": "UserPromptSubmit", "prompt": prompt}
    require(shape == "codex", f"unknown payload shape {shape!r}")
    return {"session_id": session, "turn_id": prompt_id,
            "transcript_path": str(transcript), "cwd": str(project), "hook_event_name": "UserPromptSubmit",
            "model": "rehearsal", "permission_mode": "default", "prompt": prompt}


def environment_for(shape, base, session, project, log_dir, settings):
    """The hook's environment: the install's own, what the harness sets, then this run's settings."""
    env = dict(base, SILL_LOG_DIR=str(log_dir))
    if shape == "claude":
        env.update(CLAUDECODE="1", CLAUDE_CODE_ENTRYPOINT="cli", CLAUDE_PROJECT_DIR=str(project),
                   CLAUDE_CODE_SESSION_ID=session)
    env.update(settings)
    return env


def prompt_command(text):
    """The one UserPromptSubmit command for the recall hook in a settings file the installer wrote."""
    entries = json.loads(text)["hooks"]["UserPromptSubmit"]
    found = [hook["command"] for entry in entries for hook in entry["hooks"]
             if "spontaneous-recall.py" in hook.get("command", "")]
    require(len(found) == 1, f"expected one prompt hook command, found {len(found)}")
    return found[0]


def memories_in(context):
    """The numbered memory lines of a hook's context: id (its first eight characters, as printed),
    importance, storage date, all on="..." labels in order and the text. Only v0.3.0 prints scores."""
    out = []
    for line in (context or "").split("\n"):
        if not MEMORY_LINE.match(line):
            continue
        # Labels end the metadata. Consume them together, even if a quote contains "] ".
        end = re.search(r'(?: on="[^"]*")*\] ', line)
        head, body = (line[:end.start()], line[end.end():]) if end else (line, "")
        labels = re.findall(r' on="([^"]*)"', end.group()) if end else []
        memory_id = re.search(r"\bid=([0-9a-f]{8})\b", head)
        importance = re.search(r"\bimp=(\d+(?:\.\d+)?|\?),", head)
        stored = re.search(r"\bstored=(\S+)", head)
        memory = {"type": head.partition("[")[2].partition(",")[0],
                  "id": memory_id.group(1) if memory_id else None, "imp": importance.group(1) if importance else None,
                  "stored": stored.group(1) if stored else None, "on": labels, "content": body}
        if score := re.search(r"\bscore=([0-9.]+|\?)", head):
            memory["score"] = score.group(1)
        out.append(memory)
    return out


def read_output(record, *, expected_refusal=None, identity=False):
    """Fill in what a run printed, and say everything that makes it not a good run.

    Good: exit 0 inside the host's timeout, standard output that is one JSON object
    carrying a [TIME] line as context for UserPromptSubmit, every memory line
    readable, and the transcript left as it was. Only the deliberate refusal
    should show a failure, with a pointer to that run's log.

    The context opens with the [TIME] line. Only a run that is promised an
    [IDENTITY] line (`identity`) opens with that line instead, and then the
    [TIME] line must come straight after it.
    """
    failures, out = [], record["stdout"]
    context = system = None
    if record["timed_out"]:
        failures.append("did not finish in 60 seconds")
    if record["exit_code"] != 0:
        failures.append(f"exit code {record['exit_code']}")
    if record["seconds"] >= HOST_TIMEOUT:
        failures.append(f"took {record['seconds']} seconds; the host stops the hook at {HOST_TIMEOUT}")
    if not out.strip():
        failures.append("printed nothing")
    else:
        try:
            parsed = json.loads(out)
        except ValueError:
            parsed = None
        specific = parsed.get("hookSpecificOutput") if isinstance(parsed, dict) else None
        if not isinstance(specific, dict):
            failures.append("standard output is not one JSON object with hookSpecificOutput")
        else:
            context, system = specific.get("additionalContext"), parsed.get("systemMessage")
            if specific.get("hookEventName") != "UserPromptSubmit":
                failures.append("the output is not addressed to UserPromptSubmit")
            opening = context.split("\n", 2)[:2] if isinstance(context, str) else [""]
            if identity and not opening[0].startswith("[IDENTITY] "):
                failures.append("the context does not open with the [IDENTITY] line")
            elif identity and not opening[-1].startswith("[TIME] "):
                failures.append("the [TIME] line is not straight after the [IDENTITY] line")
            elif not identity and not opening[0].startswith("[TIME] "):
                failures.append("the context does not open with the [TIME] line")
            context = context if isinstance(context, str) else None
            if not isinstance(system, str):
                failures.append("there is no systemMessage")
                system = None
    shown = "\n".join(part for part in (context, system) if part)
    broken = BROKEN
    if expected_refusal:
        if ("[RECALL UNAVAILABLE]" not in (context or "") or f"Log: {expected_refusal}" not in (context or "")
                or "[RECALL INCOMPLETE]" in shown or "[SPONTANEOUS RECALL]" in shown):
            failures.append("the failed search needs an unavailable block pointing to this run's log")
        if f"[sill] Store recall failed. See {expected_refusal} for details." not in (system or ""):
            failures.append("missing store failure warning")
        broken = [text for text in BROKEN if text not in ("Recall store unavailable", "Recall queries failed")]
    else:
        failures += [f"says: {notice}" for notice in OUTAGE if notice in shown]
    log_lines = record["log"].splitlines()
    failures += sorted({f"its log says: {text}" for text in broken for line in log_lines if text in line})
    if "Traceback" in record["stderr"]:
        failures.append("a traceback on standard error")
    if len((context or "").encode("utf-16-le", "surrogatepass")) // 2 > CONTEXT_CAP:
        failures.append(f"context of {len(context)} characters, over {CONTEXT_CAP}")
    memories = memories_in(context)
    if "[SPONTANEOUS RECALL]" in (context or "") and not memories:
        failures.append("a recall heading with no memory under it")
    if any(memory["id"] is None or memory["imp"] is None for memory in memories):
        failures.append("a memory line without an id or importance")
    if record["transcript_sha256_after"] != record["transcript_sha256"]:
        failures.append("the transcript changed while the hook ran")
    record.update(additional_context=context, system_message=system, memories=memories, failures=failures,
                  context_chars=len(context or ""), ok=not failures)
    return record


def run_hook(command, payload, env, project, transcript, log_dir, *, refused=False, identity=False):
    """Start the installed command as a harness does and keep everything it printed."""
    require(on_a_hosted_runner(), "the installed hook is run only on a disposable GitHub-hosted runner")
    log_dir.mkdir(parents=True)
    before = sha256_of(transcript)
    started = time.monotonic()
    child = subprocess.Popen(["/bin/sh", "-c", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, errors="replace", env=env, cwd=str(project),
                             start_new_session=True)
    timed_out = False
    try:
        out, err = child.communicate(json.dumps(payload), timeout=60)
    except subprocess.TimeoutExpired:
        timed_out = True
        os.killpg(child.pid, signal.SIGKILL)      # the process group this call started
        out, err = child.communicate()
    log = log_dir / "spontaneous-recall.log"
    return read_output({
        "command": command, "payload": payload, "seconds": round(time.monotonic() - started, 2),
        "exit_code": child.returncode, "timed_out": timed_out, "stdout": out, "stderr": err,
        "log": log.read_text(encoding="utf-8", errors="replace") if log.exists() else "",
        "transcript_sha256": before, "transcript_sha256_after": sha256_of(transcript)},
        expected_refusal=log if refused else None, identity=identity)


def holds(label, content):
    """Whether a memory's text has every word of a name or phrase, in any order and any case."""
    text = (content or "").lower()
    words = re.findall(r"[\w'’-]+", label.lower())
    return bool(words) and all(word in text for word in words)


def intact(label, text):
    return re.search(rf"(?<!\w){re.escape(label)}(?!\w)", " ".join(text.split()), re.I) is not None


def matches_snippet(shown, stored, *, phrase=False):
    """Check the entire short memory or each excerpt in order against the stored text."""
    flat = " ".join(stored.split())
    if len(flat) <= 400:
        return shown == flat
    windows = shown.split(" … ")
    end = 0
    if phrase:
        # A phrase can straddle the opening or need several shorter windows.
        # judge_twin separately checks that every word is actually visible.
        if len(shown) > 406:
            return False
    else:
        if windows.pop(0) != flat[:120] or not 1 <= len(windows) <= 2:
            return False
        end = 120
    for window in windows:
        start = flat.find(window, end)
        if not window or start < 0 or (not phrase and window != flat[start:start + 140]):
            return False
        end = start + len(window)
    return True


def summary_error(run):
    """A fresh store can cross midnight. Neither age can contain a score."""
    lines = run["system_message"].splitlines()[1:]
    if run["memories"]:
        if not lines or lines.pop(0) != "[sill] Recalled:":
            return "missing terminal summary"
    if len(lines) != len(run["memories"]):
        return "the terminal summary needs one row per memory"
    for line, memory in zip(lines, run["memories"]):
        row = re.fullmatch(r"  (sema|epis|proc|stra) \((?:today|yesterday)\) (.+)", line)
        sentence = re.split(r"[.!?]", memory["content"], maxsplit=1)[0].strip()
        if len(sentence) > 100:
            sentence = sentence[:97] + "..."
        if not row or row.groups() != (memory["type"][:4], sentence):
            return f'terminal summary for memory {memory["id"]} must give its type, age alone and first sentence'


def recall_heading(run):
    heading = LOOKUP_HEADING if any(m["on"] for m in run["memories"]) else ORDINARY_HEADING
    # Only the frozen Claude Code transcript supplies a previous turn to recall.
    return heading + (" and the previous exchange." if run["shape"] == "claude" else ".")


def evidence_error(run, content_of, *, kind=None, identity=False):
    """`identity` says the run was promised an [IDENTITY] line: its [TIME] line is then the second."""
    if not run["log"].strip():
        return "no hook log to check for lookup failures"
    for display in ("additional_context", "system_message"):
        if "score=" in run[display]:
            return f"the upgraded hook still prints a score in {display}"
    # Both frozen transcripts contain one previous typed message. The clock
    # and gap depend on when the job runs, but must agree across displays.
    opening = run["additional_context"].split("\n", 2)
    timing = re.fullmatch(r"(\[TIME\] \S+ (\d{4}-\d{2}-\d{2}) [^·]+) · typed user message #2 this session · "
                          r"(\d+s|\d+m \d+s|\d+h \d+m|\d+d \d+h) since the previous typed message\.",
                          opening[1] if identity and len(opening) > 1 else opening[0])
    if not timing:
        return "the assistant's time line must give typed user message #2 and its gap"
    clock, day, gap = timing.groups()
    try:
        run_date = date.fromisoformat(day)
    except ValueError:
        return "the [TIME] line has no valid date"
    if run["system_message"].partition("\n")[0] != f"{clock} · msg #2 this session · {gap} since your last message.":
        return "the terminal time line must give msg #2 with the same clock and gap"
    for memory in run["memories"]:
        try:
            stored = date.fromisoformat(memory["stored"] or "")
        except ValueError:
            return f'memory {memory["id"]} has no valid stored= date'
        if memory["stored"] != stored.isoformat() or abs((stored - run_date).days) > 1:
            return f'memory {memory["id"]} needs a stored= date within a day of {day}'
        text = content_of(memory["id"])
        if text is None:
            return f'memory {memory["id"]} is not in the store'
        if not matches_snippet(memory["content"], text, phrase=kind == "phrase" and bool(memory["on"])):
            return f'memory {memory["id"]} shows text that does not match its stored content'
    return summary_error(run)


def controls_for(case):
    return ("off", "phrase-only" if case["kind"] == "name" else "name-only")


def judge_twin(case, runs, content_of):
    """(BROUGHT_IN | LABELLED | INCONCLUSIVE | FAIL, why) for five runs of one message.

    `content_of(id)` gives the stored text of a memory by the eight characters the hook prints.
    """
    if runs.keys() != LOOKUP_RUNS.keys():
        return "FAIL", "expected both lookups twice, each lookup alone and both off"
    bad = [f"{which} was not a good run ({'; '.join(run['failures'])})" for which, run in runs.items() if not run["ok"]]
    if bad:
        return "FAIL", "; ".join(bad)
    if len({run["transcript_sha256"] for run in runs.values()}) != 1:
        return "FAIL", "the runs were not handed the same transcript"
    controls = controls_for(case)
    wanted, fallback = set(case["labels"]), set(case.get("fallback", ()))
    for which, run in runs.items():
        if which in controls and not run["memories"]:
            return "FAIL", f"{which} showed no memories from ordinary recall"
        error = evidence_error(run, content_of, kind=case["kind"])
        if error:
            return "FAIL", f"{which}: {error}"
        for memory in run["memories"]:
            for label in memory["on"]:
                if which in controls:
                    return "FAIL", f'{which} printed on="{label}" with the {case["kind"]} lookup switched off'
                if label in case.get("forbidden", ()):
                    return "FAIL", f'on="{label}" in {which}: the documents say that is not looked up here'
                if label not in wanted | fallback:
                    return "FAIL", f'on="{label}" in {which} is not a name or phrase of this message'
                if not holds(label, memory["content"]):
                    return "FAIL", f'memory {memory["id"]} is shown on="{label}" and does not hold those words'
                if (case["kind"] == "phrase" and intact(label, content_of(memory["id"]))
                        and not intact(label, memory["content"])):
                    return "FAIL", f'memory {memory["id"]} should show "{label}" intact'
        if run["memories"] and recall_heading(run) not in run["additional_context"].splitlines():
            return "FAIL", f"{which} has the wrong recall heading"

    def labelled(which):
        return {(m["id"], label) for m in runs[which]["memories"] for label in m["on"] if label in wanted}

    first, second, alone = labelled("on-1"), labelled("on-2"), labelled(case["kind"] + "-only")
    ordinary = [memory for which in controls for memory in runs[which]["memories"]]
    if case["case"] == "quoted-title":
        # Only the note contains the title intact. Adding the other memory
        # with the words apart cannot excuse a missing label on the note.
        title, = case["labels"]
        notes = {m["id"] for m in ordinary if title.casefold() in m["content"].casefold()}
        for which in runs:
            if which not in controls:
                for mid in notes:
                    if (mid, title) not in labelled(which):
                        return "FAIL", f'{which} did not show note {mid} on="{title}"'
    off, other_only = ({m["id"] for m in runs[which]["memories"]} for which in controls)
    consistent = first & second & alone
    gain = sorted((mid, label) for mid, label in consistent if mid not in off | other_only)
    if gain:
        shown = ", ".join(f'{mid} on="{label}"' for mid, label in gain)
        return BROUGHT_IN, f"{shown} with both lookups and with the {case['kind']} lookup alone, absent in both controls"
    if case["kind"] == "phrase":
        # Any label in either control already failed above. A row in only one
        # control proves neither a consistent addition nor a consistent relabelling.
        marked = sorted((mid, label) for mid, label in consistent if mid in off & other_only)
        if marked:
            shown = ", ".join(f'{mid} on="{label}"' for mid, label in marked)
            return LABELLED, f"{shown} with both lookups and with the phrase lookup alone, unlabelled in both controls"
    if first != second:
        return "INCONCLUSIVE", "the two runs with the lookups on showed different memories under the label"
    if first != alone:
        return "INCONCLUSIVE", f"the {case['kind']} lookup alone showed different memories under the label"
    if first:
        return "INCONCLUSIVE", "ordinary recall showed the same memory, so the lookup added nothing here"
    used = [label for memory in runs["on-1"]["memories"] for label in memory["on"] if label in fallback]
    if used:
        return "INCONCLUSIVE", f'only the fallback on="{used[0]}" was shown: the full name found nothing'
    if any(holds(label, memory["content"]) for memory in ordinary for label in wanted):
        return "INCONCLUSIVE", "recall without the lookups already showed a memory that holds the words"
    return "INCONCLUSIVE", "nothing was shown under the label"


def judge_single(case, run, content_of):
    """(PASS | FAIL, why) for a message whose promise does not need a second run."""
    if not run["ok"]:
        return "FAIL", "not a good run (" + "; ".join(run["failures"]) + ")"
    error = evidence_error(run, content_of, kind="phrase" if case["expect"] == "excerpt" else None)
    if error:
        return "FAIL", error
    lines = run["additional_context"].split("\n")
    if case["expect"] == "empty-store":
        if "Found 0 memories" not in run["log"]:
            return "FAIL", "no evidence that a search ran and found nothing"
    if case["expect"] in ("header-only", "empty-store"):
        if len(lines) == 1 and not run["memories"]:
            return "PASS", "the [TIME] line alone"
        return "FAIL", f"{len(run['memories'])} memories and {len(lines)} lines where the [TIME] line alone was promised"
    heading = next((line for line in lines if line.startswith("[SPONTANEOUS RECALL]")), "")
    if case["expect"] == "excerpt":
        title, answer = case["title"], case["answer"]
        for memory in run["memories"]:
            text = content_of(memory["id"])
            if title.casefold() not in text.casefold():
                continue
            if memory["on"] != [title] or heading != recall_heading(run):
                return "FAIL", f'the note needs the lookup heading and on="{title}"'
            shown = memory["content"]
            if not intact(title, shown) or answer not in shown:
                return "FAIL", f'the excerpt must show "{title}" intact and "{answer}"'
            return "PASS", f'the excerpt shows "{title}" and "{answer}"'
        return "FAIL", f'the note titled "{title}" was not shown'
    require(case["expect"] == "long", f"unknown expectation {case['expect']!r}")
    unlabelled = [memory["id"] for memory in run["memories"] if not memory["on"]]
    # This fixture uses the default limit and quotes no phrases that could add rows.
    if heading != LONG_HEADING:
        return "FAIL", "missing or incorrect long message heading"
    if len(run["memories"]) > 5:
        return "FAIL", "more memories than the passage limit in the heading"
    if not run["memories"] or unlabelled:
        return "FAIL", f"{len(run['memories'])} memories, {len(unlabelled)} of them without the part they were recalled for"
    # Ties change which passage gets a row. The stove and money passages
    # both mention the treasurer. The question about the bells does not.
    message = " ".join(case["message"].split())
    for memory in run["memories"]:
        text = content_of(memory["id"])
        for label in memory["on"]:
            quote = label.removesuffix("…")
            # This fixture's five names all take a simple plural. The list
            # itself is a fallback only when none can be picked out.
            if quote == LONG_NAMES and not any(re.search(rf"\b{name}s?\b", text, re.I)
                                               for name in LONG_NAMES.split()):
                continue
            if not quote.strip() or quote not in message:
                return "FAIL", f'memory {memory["id"]} has a label outside the message: "{label}"'
            if quote.isalpha() and not re.search(rf"\b{re.escape(quote)}s?\b", text, re.I):
                return "FAIL", f'memory {memory["id"]} does not hold the name "{label}"'
            if "Wilfreda Sorrel" in text and "invoice" in text and quote.startswith("What notice does he need"):
                return "FAIL", f'invoice memory {memory["id"]} quotes the bells question'
    return "PASS", f"{len(run['memories'])} memories, each marked with the part it was recalled for"


def identity_log(log):
    """[(what the hook found, where it looked)], one pair for each `Identity card:` entry of a hook's log."""
    return [found.groups() for line in log.splitlines()
            if (found := re.search(r"\| Identity card: (.+?) \((.*)\)$", line))]


def judge_identity(run, expected, card, names=(PERSON, NAME)):
    """(PASS | FAIL, why) for a message that is promised the header alone.

    `expected` is the [IDENTITY] line the card at `card` gives, or "" when there is no
    card there. With a card the context must be exactly that line and then the [TIME]
    line; with none, the [TIME] line alone. The person's summary must carry neither the
    line nor a name from it. And the hook's log must say that it read a card at `card`,
    that place and no other, once; with no card it must not speak of a card at all,
    since a prompt in a home without one writes nothing new to the log.
    """
    if not run["ok"]:
        return "FAIL", "not a good run (" + "; ".join(run["failures"]) + ")"
    context, system = run["additional_context"], run["system_message"]
    if "[IDENTITY]" in system or any(name in system for name in names):
        return "FAIL", "the person's summary carries the identity line or a name from it"
    error = evidence_error(run, lambda _: None, identity=bool(expected))
    if error:
        return "FAIL", error
    lines, count, looked = context.split("\n"), context.count("[IDENTITY]"), identity_log(run["log"])
    if not expected:
        if count:
            return "FAIL", "an [IDENTITY] line where there is no card"
        if len(lines) != 1:
            return "FAIL", f"{len(lines)} lines where the [TIME] line alone was promised"
        if looked:
            return "FAIL", f"the hook's log speaks of an identity card where there is none: {looked}"
        return "PASS", "the [TIME] line alone"
    if count > 1:
        return "FAIL", "the [IDENTITY] line more than once"
    if lines[0] != expected:
        return "FAIL", f"not the line the card gives: {lines[0]!r}"
    if len(lines) != 2:
        return "FAIL", f"{len(lines)} lines where the [IDENTITY] line and the [TIME] line and nothing else were promised"
    if looked != [("shown", str(card))]:
        return "FAIL", f"the hook's log does not say, once, that it read the card at {card}: it says {looked}"
    return "PASS", "the [IDENTITY] line, then the [TIME] line"


def stamped_between(stamp, start, end):
    """Whether `stamp` is a time with its offset, as the card writes one, from `start` to `end`."""
    try:
        when = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    return when.tzinfo is not None and start <= when <= end


def identity_use(hooks, message, identity, card, charter):
    """The installed command writes the card; the installed hook, started as each client starts it, says it.

    `identity(*args)` runs the installed `sill identity` in a directory that is not the
    project. `card` is where the documents say the card is for this home, and `charter`
    a file in the directory `identity` runs in, given to it by name alone.
    Returns [(step, payload, verdict, why)]: three steps under each payload.

    The card is read after each command, not only at the end. The person's name alone
    must leave it unchristened, and the first name must stamp christened_at while that
    command runs: a stamp already there before the name, or one that is not a time,
    stops the rehearsal.
    """
    require(not card.exists(), "the rehearsal's home already has an identity card")
    steps = []

    def ask(step, expected):
        for shape in SHAPES:
            run = hooks.run(step, shape, "once", message, {}, identity=bool(expected))
            steps.append((step, shape, *judge_identity(run, expected, card)))

    def held():
        return json.loads(card.read_text(encoding="utf-8"))

    ask("identity-no-card", "")
    identity("set", "--person", PERSON)
    require(card.is_file(), f"`sill identity set` did not write {card}")
    stored = held()
    require((stored.get("name"), stored.get("person")) == (None, PERSON),
            "after `set --person` the card does not hold the person it was given and no name")
    require(stored.get("christened_at") is None,
            f"`set --person` christened the card: christened_at is {stored.get('christened_at')!r} before any name")
    ask("identity-person-only", NO_NAME_YET)
    started = datetime.now(timezone.utc)
    identity("set", "--name", NAME, "--charter", charter.name)
    finished = datetime.now(timezone.utc)
    stored = held()
    require((stored.get("name"), stored.get("person")) == (NAME, PERSON),
            "the card does not hold the name and the person it was given")
    require(stamped_between(stored.get("christened_at"), started, finished),
            f"the first `set --name` did not stamp christened_at with the moment of the naming: "
            f"it is {stored.get('christened_at')!r}")
    require(stored.get("charter_path") == str(charter) and charter.is_absolute(),
            f"the card holds the charter as {stored.get('charter_path')!r}, not as the full path {str(charter)!r}")
    ask("identity-christened", CHRISTENED.format(charter=charter))
    return steps


def verdict(twins, singles):
    """(whether the job may pass, the lines that say why).

    `twins` is [(case name, kind, shape, verdict, why)], `singles` [(case name, shape, verdict, why)].
    """
    failed = [f"{name} ({shape}): {why}" for name, _, shape, result, why in twins if result == "FAIL"]
    failed += [f"{name} ({shape}): {why}" for name, shape, result, why in singles if result != "PASS"]
    lines, proved = [], True
    for shape in SHAPES:
        for kind, lookup in (("name", "name lookup"), ("phrase", "quoted-phrase lookup")):
            cases = [(name, result) for name, k, payload, result, _ in twins if k == kind and payload == shape]
            labelled = sorted(name for name, result in cases if result == LABELLED)
            if labelled:
                lines.append(f"{shape}: the {lookup} labelled a memory already shown in " + ", ".join(labelled) + ".")
            gains = sorted(name for name, result in cases if result == BROUGHT_IN)
            if gains:
                lines.append(f"{shape}: the {lookup} brought in a memory in " + ", ".join(gains) + ".")
            else:
                proved = False
                lines.append(f"{shape}: the {lookup} was NOT shown to bring in a memory in any case.")
    lines += ["FAILED " + line for line in failed]
    if not proved:
        lines.append("The required gains were not proved.")
    elif not failed:
        lines.append("Nothing failed.")
    return proved and not failed, lines


def table(rows):
    """Plain columns for the job log: one line for each run."""
    head = ("case", "payload", "run", "seconds", "exit", "chars", "shown", 'under on="..."')
    body = [(row["case"], row["shape"], row["run"], f"{row['seconds']:.2f}", str(row["exit_code"]),
             str(row["context_chars"]), str(len(row["memories"])),
             ", ".join(f'{memory["id"]} "{label}"' for memory in row["memories"] for label in memory["on"]) or "-")
            + (("NOT GOOD: " + "; ".join(row["failures"]),) if row["failures"] else ())
            for row in rows]
    widths = [max(len(line[i]) for line in [head] + body) for i in range(len(head))]
    def fmt(line):
        return "  ".join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip() + (
            "  " + line[len(head)] if len(line) > len(head) else "")
    note = "Only the Claude Code payload exercises previous-turn recall. The session clock reads both transcripts."
    return "\n".join([fmt(head), fmt(tuple("-" * width for width in widths)), *map(fmt, body), note])


def refusal_command(command, target, port):
    # The installed command sets the selector itself, overriding the parent environment.
    argv = shlex.split(command)
    require(argv[0] == "env" and argv[1].startswith("SILL_INSTANCE_ENV_FILE="), "missing installed selector")
    target.write_text(f"POSTGRES_HOST=127.0.0.1\nPOSTGRES_PORT={port}\n")
    argv[1] = f"SILL_INSTANCE_ENV_FILE={target}"
    return shlex.join(argv)


@contextmanager
def empty_store(psql, fixture_ids):
    # Hybrid recall returns nearest neighbours even for an unrelated question.
    # Hide only the live fixtures in this disposable install for the control.
    require(on_a_hosted_runner(), "the empty control requires a disposable GitHub-hosted runner")
    ids = ",".join(f"'{UUID(mid)}'" for mid in fixture_ids)
    require(ids, "missing rehearsal fixture ids")
    hidden = psql(f"""WITH held AS (
        UPDATE public.memories SET archived_at = now()
        WHERE archived_at IS NULL AND status = 'active' AND id IN ({ids}) RETURNING id
    ) SELECT COALESCE(json_agg(id), '[]'::json) FROM held""")
    require(hidden, "no live rehearsal memories to set aside")
    try:
        yield
    finally:
        ids = ",".join(f"'{UUID(mid)}'" for mid in hidden)
        count = psql(f"""WITH restored AS (
            UPDATE public.memories SET archived_at = NULL WHERE id IN ({ids}) RETURNING id
        ) SELECT count(*) FROM restored""")
        require(count == len(hidden), "could not restore every rehearsal memory")


class Hooks:
    """Runs of the installed prompt hook for one state of the install ("v0.3.0", "upgraded")."""

    def __init__(self, state, evidence, base_env, project, settings, transcripts, session):
        self.state, self.evidence, self.base_env, self.project = state, evidence, base_env, project
        self.settings, self.transcripts, self.session = settings, transcripts, session
        self.rows = []

    def run(self, case, shape, run, message, settings, *, identity=False):
        name = f"{self.state}--{case}--{shape}--{run}"
        command = prompt_command(self.settings[shape].read_text())
        transcript = self.transcripts[shape]
        payload = payload_for(shape, self.session, transcript, self.project, message)
        log_dir = self.evidence / "logs" / name
        env = environment_for(shape, self.base_env, self.session, self.project, log_dir, settings)
        if case == "store-refused":
            require(on_a_hosted_runner(), "the refusal requires a disposable GitHub-hosted runner")
            with socket.socket() as reserved:
                reserved.bind(("127.0.0.1", 0))
                command = refusal_command(command, self.evidence / f"{name}.env", reserved.getsockname()[1])
                record = run_hook(command, payload, env, self.project, transcript, log_dir, refused=True)
        else:
            record = run_hook(command, payload, env, self.project, transcript, log_dir, identity=identity)
        record.update(state=self.state, case=case, shape=shape, run=run, settings=settings, name=name)
        (self.evidence / "runs").mkdir(exist_ok=True)
        (self.evidence / "runs" / f"{name}.json").write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n",
                                                           encoding="utf-8")
        self.rows.append(record)
        return record

    def shown(self):
        """Message and context for each run, in order: what an assistant would have been handed."""
        return [{key: row[key] for key in ("state", "case", "shape", "run", "settings")}
                | {"prompt": row["payload"]["prompt"], "additional_context": row["additional_context"],
                   "system_message": row["system_message"]} for row in self.rows]


def before_picture(hooks, messages):
    """What the v0.3.0 hook prints for a name message and a phrase message: no lookups, so no label."""
    for case in messages["twins"]:
        if case["settings"] or case["case"] not in ("name-in-passing", "title-in-passing"):
            continue
        run = hooks.run(case["case"], "claude", "v0.3.0", case["message"], {})
        require(run["ok"], f"the v0.3.0 hook did not give a good run for {case['case']}: {'; '.join(run['failures'])}")
        require(all("score" in memory for memory in run["memories"]),
                f'the v0.3.0 hook printed a memory without a score for {case["case"]}')
        require(not any(memory["on"] for memory in run["memories"]),
                f'the v0.3.0 hook printed an on="..." label for {case["case"]}; this rehearsal\'s premise changed')
    return hooks.rows


def use(hooks, messages, content_of, *, psql=None, fixture_ids=()):
    """Every case under both payloads. Returns (may pass, the lines that say why, the report)."""
    twins, singles, controls = [], [], {}
    for shape in SHAPES:
        for case in messages["twins"]:
            runs = {run: hooks.run(case["case"], shape, run, case["message"], dict(case["settings"], **extra))
                    for run, extra in LOOKUP_RUNS.items()}
            result, why = judge_twin(case, runs, content_of)
            twins.append((case["case"], case["kind"], shape, result, why))
            if result == "INCONCLUSIVE":
                controls[case["case"], shape] = {which: runs[which]["additional_context"] for which in controls_for(case)}
        for case in messages["singles"]:
            run = hooks.run(case["case"], shape, "once", case["message"], {})
            result, why = judge_single(case, run, content_of)
            singles.append((case["case"], shape, result, why))
    if psql is not None:
        question = "Which pigment did the painters choose for the eastern arch?"
        for shape in SHAPES:
            run = hooks.run("store-refused", shape, "once", question, {})
            result, why = ("PASS", "recall unavailable and log named") if run["ok"] else ("FAIL", "; ".join(run["failures"]))
            singles.append(("store-refused", shape, result, why))
        with empty_store(psql, fixture_ids):
            for shape in SHAPES:
                run = hooks.run("empty-store", shape, "once", question, {})
                result, why = judge_single({"expect": "empty-store"}, run, content_of)
                singles.append(("empty-store", shape, result, why))
    ok, lines = verdict(twins, singles)
    seconds = sorted(row["seconds"] for row in hooks.rows)
    report = dict(passed=ok, runs=len(hooks.rows), slowest_seconds=seconds[-1], median_seconds=seconds[len(seconds) // 2],
                  twins=[dict(case=name, kind=kind, payload=shape, verdict=result, why=why,
                              controls=controls.get((name, shape), {}))
                         for name, kind, shape, result, why in twins],
                  singles=[dict(case=name, payload=shape, verdict=result, why=why)
                           for name, shape, result, why in singles], summary=lines)
    return ok, lines, report


def summary(twins_report, singles_report, lines):
    out = ["", "Verdicts:"]
    for item in twins_report:
        out.append(f"  {item['verdict']:17s} {item['case']} ({item['payload']}): {item['why']}")
        for which, context in item["controls"].items():
            out.append(f"Ordinary recall for {item['case']} ({item['payload']}, {which})")
            out.append(context)
    out += [f"  {item['verdict']:17s} {item['case']} ({item['payload']}): {item['why']}" for item in singles_report]
    return "\n".join(out + [""] + lines)
