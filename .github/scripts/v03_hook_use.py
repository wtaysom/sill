"""The installed prompt hook, run as a harness runs it, on the upgraded store.

v03_upgrade_rehearsal.py calls this once the upgrade has been checked. Each
message in v03_rehearsal_messages.json is handed to the UserPromptSubmit
command the installer wrote, as a process, with the payload Claude Code sends
and again with the payload Codex sends. What the hook printed is kept whole,
so that a reader can later be shown exactly what an assistant would be shown.

What is proved, and what is not. The name lookup and the quoted-phrase lookup
only add to what recall shows, so a run that shows memories proves nothing
about them. Each case is run with both lookups on, names alone, both off,
phrases alone and both on again. The same memory must appear under the
expected label every time the relevant lookup is on. Both controls must
show ordinary recall without that memory, or, for a phrase, both may
show it unlabelled. Inconclusive cases count for nothing and the log
prints exactly what their controls showed. Each harness must demonstrate
both a name gain and a phrase match, and no case may fail.

The memories are built for this (v03_rehearsal_memories.jsonl): sixteen are
about one subject, more than the fifteen rows a recall lane returns, and the
messages are about that subject; each name is held by two memories that say
little else, and each quoted title by one note about something different.

The payloads. Claude Code's fields are the ones its hook reference lists for
UserPromptSubmit. For Codex, the captured fixture in backend/tests/fixtures
establishes session_id and turn_id; transcript_path, model and permission_mode
follow Codex's hook documentation and are not confirmed by a capture in this
repository. No client is started here: that a client fires the hook and shows
its text to the model is not tested by this job.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time
from uuid import NAMESPACE_URL, uuid5

HERE = Path(__file__).resolve().parent
MESSAGES_FILE = HERE / "v03_rehearsal_messages.json"
SHAPES = ("claude", "codex")
OFF = {"SILL_RECALL_NAME_LOOKUPS": "0", "SILL_RECALL_QUOTED_LOOKUPS": "0"}
LOOKUP_RUNS = {"on-1": {}, "name-only": {"SILL_RECALL_QUOTED_LOOKUPS": "0"}, "off": OFF,
               "phrase-only": {"SILL_RECALL_NAME_LOOKUPS": "0"}, "on-2": {}}
HOST_TIMEOUT = 45      # the wiring template's timeout for this hook
CONTEXT_CAP = 9500     # the hook keeps its context under this (docs/hooks.md, "Output size")
# What the hook says, in what it prints or in its log, when the store or its own code failed.
OUTAGE = ("Selected store unavailable", "Store recall failed")
# The hook logs the same notice for a timeout and a failed query. Either
# should fail the case on the rehearsal's small store, even if recall worked.
BROKEN = ("Recall store unavailable", "Full content fetch failed", "Name lookups error", "lookup error",
          "module not loaded", "Passage recall error", "lookup could not complete", "ran out of time")
MEMORY_LINE = re.compile(r"^  \d+\. \[")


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
    importance, the on="..." label if any, and the text. Only v0.3.0 prints scores."""
    out = []
    for line in (context or "").split("\n"):
        if not MEMORY_LINE.match(line):
            continue
        label = re.search(r' on="([^"]*)"\] ', line)
        head, body = (line[:label.start()], line[label.end():]) if label else (line.partition("] ")[0::2])
        memory_id = re.search(r"\bid=([0-9a-f]{8})\b", head)
        importance = re.search(r"\bimp=(\d+(?:\.\d+)?|\?),", head)
        memory = {"id": memory_id.group(1) if memory_id else None, "imp": importance.group(1) if importance else None,
                  "on": label.group(1) if label else None, "content": body}
        if score := re.search(r"\bscore=([0-9.]+|\?)", head):
            memory["score"] = score.group(1)
        out.append(memory)
    return out


def read_output(record):
    """Fill in what a run printed, and say everything that makes it not a good run.

    Good: exit 0 inside the host's timeout, standard output that is one JSON object
    carrying a [TIME] line as context for UserPromptSubmit, no notice that the store
    could not answer, every memory line readable, and the transcript left as it was.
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
            if not isinstance(context, str) or not context.startswith("[TIME] "):
                failures.append("the context does not open with the [TIME] line")
                context = context if isinstance(context, str) else None
            if not isinstance(system, str):
                failures.append("there is no systemMessage")
                system = None
    shown = "\n".join(part for part in (context, system) if part)
    failures += [f"says: {notice}" for notice in OUTAGE if notice in shown]
    log_lines = record["log"].splitlines()
    failures += sorted({f"its log says: {text}" for text in BROKEN for line in log_lines if text in line})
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


def run_hook(command, payload, env, project, transcript, log_dir):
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
        "transcript_sha256": before, "transcript_sha256_after": sha256_of(transcript)})


def holds(label, content):
    """Whether a memory's text has every word of a name or phrase, in any order and any case."""
    text = (content or "").lower()
    words = re.findall(r"[\w'’-]+", label.lower())
    return bool(words) and all(word in text for word in words)


def matches_snippet(shown, stored):
    """Every fixture fits in focus_snippet's 400 characters. Longer seed memories
    show the opening and one or two windows, each copied in order from the text.
    """
    flat = " ".join(stored.split())
    if len(flat) <= 400:
        return shown == flat
    opening, *windows = shown.split(" … ")
    if opening != flat[:120] or not 1 <= len(windows) <= 2:
        return False
    end = 120
    for window in windows:
        start = flat.find(window, end)
        if not window or start < 0 or window != flat[start:start + 140]:
            return False
        end = start + len(window)
    return True


def evidence_error(run, content_of):
    if not run["log"].strip():
        return "no hook log to check for lookup failures"
    for memory in run["memories"]:
        if "score" in memory:
            return "the upgraded hook still prints a score"
        text = content_of(memory["id"])
        if text is None:
            return f'memory {memory["id"]} is not in the store'
        if not matches_snippet(memory["content"], text):
            return f'memory {memory["id"]} shows text that does not match its stored content'


def controls_for(case):
    return ("off", "phrase-only" if case["kind"] == "name" else "name-only")


def judge_twin(case, runs, content_of):
    """(PASS | INCONCLUSIVE | FAIL, why) for the five runs of one message.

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
        error = evidence_error(run, content_of)
        if error:
            return "FAIL", f"{which}: {error}"
        for memory in run["memories"]:
            label = memory["on"]
            if label is None:
                continue
            if which in controls:
                return "FAIL", f'{which} printed on="{label}" with the {case["kind"]} lookup switched off'
            if label in case.get("forbidden", ()):
                return "FAIL", f'on="{label}" in {which}: the documents say that is not looked up here'
            if label not in wanted | fallback:
                return "FAIL", f'on="{label}" in {which} is not a name or phrase of this message'
            if not holds(label, memory["content"]):
                return "FAIL", f'memory {memory["id"]} is shown on="{label}" and does not hold those words'

    def brought(which):
        return {(m["id"], m["on"]) for m in runs[which]["memories"] if m["on"] in wanted}

    first, second, alone = brought("on-1"), brought("on-2"), brought(case["kind"] + "-only")
    ordinary = [memory for which in controls for memory in runs[which]["memories"]]
    off, other_only = ({m["id"] for m in runs[which]["memories"]} for which in controls)
    consistent = first & second & alone
    gain = sorted((mid, label) for mid, label in consistent if mid not in off | other_only)
    if gain:
        shown = ", ".join(f'{mid} on="{label}"' for mid, label in gain)
        return "PASS", f"{shown} with both lookups and with the {case['kind']} lookup alone, absent in both controls"
    if case["kind"] == "phrase":
        # Any label in either control already failed above. A row in only one
        # control proves neither a consistent addition nor a consistent relabelling.
        marked = sorted((mid, label) for mid, label in consistent if mid in off & other_only)
        if marked:
            shown = ", ".join(f'{mid} on="{label}"' for mid, label in marked)
            return "PASS", f"{shown} with both lookups and with the phrase lookup alone, unlabelled in both controls"
    if first != second:
        return "INCONCLUSIVE", "the two runs with the lookups on showed different memories under the label"
    if first != alone:
        return "INCONCLUSIVE", f"the {case['kind']} lookup alone showed different memories under the label"
    if first:
        return "INCONCLUSIVE", "ordinary recall showed the same memory, so the lookup added nothing here"
    used = [memory["on"] for memory in runs["on-1"]["memories"] if memory["on"] in fallback]
    if used:
        return "INCONCLUSIVE", f'only the fallback on="{used[0]}" was shown: the full name found nothing'
    if any(holds(label, memory["content"]) for memory in ordinary for label in wanted):
        return "INCONCLUSIVE", "recall without the lookups already showed a memory that holds the words"
    return "INCONCLUSIVE", "nothing was shown under the label"


def judge_single(case, run, content_of):
    """(PASS | FAIL, why) for a message whose promise does not need a second run."""
    if not run["ok"]:
        return "FAIL", "not a good run (" + "; ".join(run["failures"]) + ")"
    error = evidence_error(run, content_of)
    if error:
        return "FAIL", error
    lines = run["additional_context"].split("\n")
    if case["expect"] == "header-only":
        if len(lines) == 1 and not run["memories"]:
            return "PASS", "the [TIME] line alone"
        return "FAIL", f"{len(run['memories'])} memories and {len(lines)} lines where the [TIME] line alone was promised"
    require(case["expect"] == "long", f"unknown expectation {case['expect']!r}")
    heading = next((line for line in lines if line.startswith("[SPONTANEOUS RECALL]")), "")
    unlabelled = [memory["id"] for memory in run["memories"] if not memory["on"]]
    limit = re.match(r"\[SPONTANEOUS RECALL\] Long message recalled part by part\. Up to (\d+) rows?\b", heading)
    if not limit or "parts in turn" not in heading:
        return "FAIL", "the message was not recalled for passage by passage"
    # This fixture quotes no phrases, so no rows may follow the passage results.
    if len(run["memories"]) > int(limit.group(1)):
        return "FAIL", "more memories than the passage limit in the heading"
    if not run["memories"] or unlabelled:
        return "FAIL", f"{len(run['memories'])} memories, {len(unlabelled)} of them without the part they were recalled for"
    return "PASS", f"{len(run['memories'])} memories, each marked with the part it was recalled for"


def verdict(twins, singles):
    """(whether the job may pass, the lines that say why).

    `twins` is [(case name, kind, shape, verdict, why)], `singles` [(case name, shape, verdict, why)].
    """
    failed = [f"{name} ({shape}): {why}" for name, _, shape, result, why in twins if result == "FAIL"]
    failed += [f"{name} ({shape}): {why}" for name, shape, result, why in singles if result != "PASS"]
    lines, proved = [], True
    for shape in SHAPES:
        for kind, lookup in (("name", "name lookup"), ("phrase", "quoted-phrase lookup")):
            passed = sorted(name for name, k, payload, result, _ in twins
                            if k == kind and payload == shape and result == "PASS")
            if passed:
                action = "brought in" if kind == "name" else "labelled"
                lines.append(f"{shape}: the {lookup} {action} a memory in " + ", ".join(passed) + ".")
            else:
                proved = False
                lines.append(f"{shape}: the {lookup} was NOT shown to work in any case.")
    lines += ["FAILED " + line for line in failed] or ["Nothing failed."]
    return proved and not failed, lines


def table(rows):
    """Plain columns for the job log: one line for each run."""
    head = ("case", "payload", "run", "seconds", "exit", "chars", "shown", 'under on="..."')
    body = [(row["case"], row["shape"], row["run"], f"{row['seconds']:.2f}", str(row["exit_code"]),
             str(row["context_chars"]), str(len(row["memories"])),
             ", ".join(f'{memory["id"]} "{memory["on"]}"' for memory in row["memories"] if memory["on"]) or "-")
            + (("NOT GOOD: " + "; ".join(row["failures"]),) if row["failures"] else ())
            for row in rows]
    widths = [max(len(line[i]) for line in [head] + body) for i in range(len(head))]
    def fmt(line):
        return "  ".join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip() + (
            "  " + line[len(head)] if len(line) > len(head) else "")
    note = "Only the Claude Code payload exercises previous-turn recall. The session clock reads both transcripts."
    return "\n".join([fmt(head), fmt(tuple("-" * width for width in widths)), *map(fmt, body), note])


class Hooks:
    """Runs of the installed prompt hook for one state of the install ("v0.3.0", "upgraded")."""

    def __init__(self, state, evidence, base_env, project, settings, transcripts, session):
        self.state, self.evidence, self.base_env, self.project = state, evidence, base_env, project
        self.settings, self.transcripts, self.session = settings, transcripts, session
        self.rows = []

    def run(self, case, shape, run, message, settings):
        name = f"{self.state}--{case}--{shape}--{run}"
        command = prompt_command(self.settings[shape].read_text())
        transcript = self.transcripts[shape]
        payload = payload_for(shape, self.session, transcript, self.project, message)
        log_dir = self.evidence / "logs" / name
        env = environment_for(shape, self.base_env, self.session, self.project, log_dir, settings)
        record = run_hook(command, payload, env, self.project, transcript, log_dir)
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


def use(hooks, messages, content_of):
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
        out.append(f"  {item['verdict']:13s} {item['case']} ({item['payload']}): {item['why']}")
        for which, context in item["controls"].items():
            out.append(f"Ordinary recall for {item['case']} ({item['payload']}, {which})")
            out.append(context)
    out += [f"  {item['verdict']:13s} {item['case']} ({item['payload']}): {item['why']}" for item in singles_report]
    return "\n".join(out + [""] + lines)
