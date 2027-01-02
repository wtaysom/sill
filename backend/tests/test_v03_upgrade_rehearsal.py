"""The v0.3 upgrade rehearsal's own judgments, offline.

The rehearsal itself needs a disposable runner: it installs v0.3.0 on the
default names and ports. These tests hold the parts that decide pass or fail
from what it observed, the invented memories it stores, and the guard that
keeps it off anyone's machine.
"""
import ast
import gzip
import json
from pathlib import Path
import runpy
import shlex
import sqlite3

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/v03_upgrade_rehearsal.py"
PLUGIN, PYTHON, ENV_FILE = Path("/checkout/plugin"), Path("/home/venv/bin/python"), Path("/checkout/backend/.env")


@pytest.fixture(scope="module")
def rehearsal():
    return runpy.run_path(str(SCRIPT))


def row(memory_id, **changes):
    return dict(dict(id=memory_id, content="c-" + memory_id, type="semantic", status="active", archived_at=None,
                     created_at="2026-12-26T00:00:00+00:00", vector_md5="v-" + memory_id), **changes)


def test_a_store_that_came_through_unchanged_passes(rehearsal):
    rows = [row("aaaa"), row("bbbb"), row("cccc", status="archived", archived_at="2026-12-26T00:00:00+00:00")]
    rehearsal["compare_memories"](rows, [dict(r) for r in reversed(rows)])


@pytest.mark.parametrize("after, message", [
    ([row("aaaa")], "lost or added"),
    ([row("aaaa"), row("bbbb"), row("dddd")], "lost or added"),
    ([row("aaaa"), row("bbbb", status="archived")], "memory bbbb changed"),
    ([row("aaaa"), row("bbbb", archived_at="2026-12-27T00:00:00+00:00")], "archived_at"),
    ([row("aaaa"), row("bbbb", vector_md5="re-embedded")], "vector_md5"),
    ([row("aaaa"), row("bbbb", content="rewritten")], "content"),
    ([row("aaaa"), row("bbbb", created_at="2026-12-27T00:00:00+00:00")], "created_at"),
    ([row("aaaa"), row("bbbb", type="episodic")], "type"),
    ([row("aaaa"), row("bbbb"), row("bbbb")], "not unique"),
])
def test_any_change_to_the_store_fails(rehearsal, after, message):
    with pytest.raises(RuntimeError, match=message):
        rehearsal["compare_memories"]([row("aaaa"), row("bbbb")], after)


def test_snapshot_selects_stable_fields_and_whole_optional_subtype_rows(rehearsal):
    sql = rehearsal["MEMORIES"]
    for field in ("content", "importance", "speaker", "force", "production", "minted_in", "source_attribution",
                  "trust_level", "supersedes_id", "restates_id", "archive_reason", "archived_at", "embedding",
                  "access_count", "last_accessed"):
        assert f"m.{field}" in sql
    assert "m.updated_at" not in sql
    for kind in ("episodic", "semantic", "procedural", "strategic"):
        assert f"LEFT JOIN public.{kind}_memories" in sql
        assert f"to_jsonb({kind}) AS {kind}" in sql


@pytest.mark.parametrize("operation", ["dry run", "upgrade"])
@pytest.mark.parametrize("field, old, new", [
    ("access_count", 3, 0),
    ("last_accessed", "2026-12-26T00:00:00+00:00", None),
    ("importance", 0.85, 0.5),
    ("speaker", "Hester", None),
    ("minted_in", {"harness": "cli", "session": "s1"}, {"harness": "cli"}),
    ("production", {"made": [{"who": "Hester"}]}, None),
    ("episodic", {"context": {"day": "Sunday"}}, {"context": None}),
    ("semantic", {"confidence": 0.8}, {"confidence": 0.6}),
    ("procedural", {"steps": ["Open", "Count"]}, {"steps": ["Count", "Open"]}),
    ("procedural", {"steps": []}, None),
    ("strategic", None, {"pattern_description": "Check weekly."}),
])
def test_metadata_and_subtype_changes_on_a_seed_fail_both_operations(rehearsal, operation, field, old, new):
    seed = row("seed", **{field: old})
    changed = dict(seed, **{field: new})
    with pytest.raises(RuntimeError, match=f"memory seed changed across the {operation}.*{field}"):
        rehearsal["compare_store"](dict(memories=[seed, row("sent")], counts={}),
                                   dict(memories=[row("sent"), changed], counts={}), operation)


@pytest.mark.parametrize("operation", ["dry run", "upgrade"])
@pytest.mark.parametrize("table, key", [
    ("public.episode_memories", "episode_memories"),
    ("memory_graph._ag_label_vertex", "graph_nodes"),
    ("memory_graph._ag_label_edge", "graph_edges"),
])
def test_losing_memberships_nodes_or_edges_fails_even_with_unchanged_memories(rehearsal, operation, table, key):
    # SQLite calls PostgreSQL's json_build_object function json_object.
    sql = rehearsal["RELATION_COUNTS"].replace("json_build_object", "json_object")
    db = sqlite3.connect(":memory:")
    try:
        db.executescript("""
            ATTACH ':memory:' AS public;
            ATTACH ':memory:' AS memory_graph;
            CREATE TABLE public.episode_memories AS SELECT 1 AS id;
            CREATE TABLE memory_graph._ag_label_vertex AS SELECT 1 AS id UNION ALL SELECT 2;
            CREATE TABLE memory_graph._ag_label_edge AS SELECT 1 AS id UNION ALL SELECT 2 UNION ALL SELECT 3;
        """)
        def snapshot():
            return dict(memories=[row("seed")], counts=json.loads(db.execute(sql).fetchone()[0]))

        before = snapshot()
        assert before["counts"] == {"episode_memories": 1, "graph_nodes": 2, "graph_edges": 3}
        rehearsal["compare_store"](before, snapshot(), operation)
        db.execute(f"DELETE FROM {table} WHERE id = 1")
        with pytest.raises(RuntimeError, match=f"{operation}.*{key}"):
            rehearsal["compare_store"](before, snapshot(), operation)
    finally:
        db.close()


def sent(k="m1", memory_id="aaaa", **changes):
    return dict(dict(k=k, id=memory_id, content="The ladder is kept in the hall store.", type="semantic",
                     speaker="Hester", importance=0.5), **changes)


def held(memory_id="aaaa", **changes):
    return dict(dict(id=memory_id, content="The ladder is kept in the hall store.", type="semantic",
                     speaker="Hester", importance=0.5), **changes)


def test_every_stored_memory_is_checked_by_id_and_content(rehearsal):
    rehearsal["check_contents"]([sent(), sent("m2", "bbbb", content="Other words.")],
                                [held("bbbb", content="Other words."), held(), held("cccc", content="A seed.")])


@pytest.mark.parametrize("rows, message", [
    ([], "is not in the store"),
    ([held("bbbb")], "is not in the store"),
    ([held(content="The ladder is kept in the hall store")], "does not hold the content"),
    ([held(content="the ladder is kept in the hall store.")], "does not hold the content"),
    ([held(importance=0.1)], "does not hold the importance"),
    ([held(speaker="assistant")], "does not hold the speaker"),
    ([held(speaker=None)], "does not hold the speaker"),
    ([held(type="episodic")], "does not hold the type"),
])
def test_a_memory_that_is_missing_or_altered_fails(rehearsal, rows, message):
    with pytest.raises(RuntimeError, match=message):
        rehearsal["check_contents"]([sent()], rows)


def test_two_memories_under_one_id_fail(rehearsal):
    with pytest.raises(RuntimeError, match="one id"):
        rehearsal["check_contents"]([sent(), sent("m2", content="Other words.")], [held()])


@pytest.mark.parametrize("fault", [None, "no-row", "wrong-id", "changed", "missing", "duplicate", "extra",
                                   "batch-id", "batch-text", "null", "wrong-error"])
def test_short_ids_come_from_one_printed_block_and_fetch_the_right_full_memories(rehearsal, fault):
    first = row("11111111-0000-4000-8000-000000000001", content="The tower key is on the hook.")
    second = row("22222222-0000-4000-8000-000000000002", content="The clerk has the spare.")
    other = row("00000000-0000-4000-8000-000000000003")
    store = {r["id"][:8]: r for r in (other, second, first)}
    parse = rehearsal["sibling"]("v03_hook_use").memories_in
    runs = [dict(name="earlier", memories=parse("  1. [semantic, imp=0.6, id=00000000] Another note.")),
            dict(name="shown", memories=parse("  1. [semantic, imp=0.6, id=11111111] The tower key …\n"
                                              "  2. [semantic, imp=0.6, id=22222222] The clerk …"))]

    def probe(name, calls):
        one, both, absent = calls
        assert one == dict(tool="recall_by_id", args={"memory_id": "11111111"})
        assert both == dict(tool="recall_batch", args={"memory_ids": ["11111111", "22222222"]})
        assert absent["tool"] == "recall_by_id" and absent["expect_error"]
        prefix = absent["args"]["memory_id"]
        assert len(prefix) == 8 and prefix not in store
        error = (f"Error: No memory, active or archived, has an id that starts with {prefix}. Check the id: "
                 "an eight-character id in a file can also be a goal's or a git commit's.")
        wrong = dict(first, id="11111111-0000-4000-8000-000000000009")
        changed = dict(first, content="The tower key …")
        single = {"no-row": None, "wrong-id": wrong, "changed": changed}.get(fault, first)
        batch = {"missing": [first], "duplicate": [first, first], "extra": [first, second, second],
                 "batch-id": [wrong, second], "batch-text": [changed, second]}.get(fault, [second, first])
        return dict(results=[json.dumps(single), json.dumps(batch),
                             {"null": "null", "wrong-error": "Error: invalid id"}.get(fault, error)])

    if fault:
        with pytest.raises(RuntimeError):
            rehearsal["check_short_ids"](probe, runs, store)
    else:
        result = rehearsal["check_short_ids"](probe, runs, store)
        assert result["run"] == "shown" and result["ids"] == ["11111111", "22222222"]


def test_backup_needs_every_fixture_in_the_memories_id_column(rehearsal, tmp_path):
    archive = tmp_path / "backup.sql.gz"
    fixtures = [sent("m1", "aaaa"), sent("m2", "bbbb"), sent("m3", "cccc")]

    def dump(middle):
        text = ("COPY public.memories (content, id) FROM stdin;\n"
                f"First\taaaa\n{middle}Last\tcccc\n\\.\n"
                "COPY public.procedural_memories (memory_id, steps) FROM stdin;\nbbbb\t[]\n\\.\n")
        archive.write_bytes(gzip.compress(text.encode()))
        archive.chmod(0o600)

    dump("Second\tbbbb\n")
    rehearsal["check_backup"](archive, fixtures)
    archive.chmod(0o644)
    with pytest.raises(RuntimeError, match="private"):
        rehearsal["check_backup"](archive, fixtures)
    dump("Mentions bbbb\tdddd\n")
    with pytest.raises(RuntimeError, match="bbbb"):
        rehearsal["check_backup"](archive, fixtures)
    dump("Truncated\n")
    with pytest.raises(RuntimeError, match="incomplete memories row"):
        rehearsal["check_backup"](archive, fixtures)


def settings(*commands, event="UserPromptSubmit"):
    return json.dumps({"hooks": {event: [{"hooks": [{"type": "command", "command": c} for c in commands]}]}})


def installed(name="spontaneous-recall.py", python=PYTHON, env_file=ENV_FILE, plugin=PLUGIN):
    return shlex.join(["env", f"SILL_INSTANCE_ENV_FILE={env_file}", str(python), str(plugin / "hooks" / name)])


def test_the_installers_own_hook_commands_are_read_by_script_and_event(rehearsal):
    text = json.dumps({"hooks": {
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": installed()}]}],
        "Stop": [{"hooks": [{"type": "command", "command": installed("track-reuse.py")},
                            {"type": "command", "command": installed("response-patterns.py")}]}]}})
    assert rehearsal["hook_scripts"](text, PLUGIN, PYTHON, ENV_FILE) == {
        "spontaneous-recall.py": {"UserPromptSubmit"}, "track-reuse.py": {"Stop"}, "response-patterns.py": {"Stop"}}


@pytest.mark.parametrize("command", [
    installed(python="/usr/bin/python3"),                       # another interpreter
    installed(env_file="/other/checkout/backend/.env"),         # another instance
    installed(plugin=Path("/other/checkout/plugin")),           # another checkout's scripts
    f"{PYTHON} {PLUGIN}/hooks/spontaneous-recall.py",           # no instance named at all
    "env SILL_RECALL_QUIET=1 " + installed(),                   # edited by hand
    "my-own-hook --flag",
])
def test_a_hook_command_that_is_not_this_installs_own_is_refused(rehearsal, command):
    with pytest.raises(RuntimeError, match="not the installer's own"):
        rehearsal["hook_scripts"](settings(command), PLUGIN, PYTHON, ENV_FILE)


@pytest.mark.parametrize("text", ['{}', '{"hooks": {}}', '{"hooks": false}'])
def test_a_settings_file_without_hooks_is_refused(rehearsal, text):
    with pytest.raises(RuntimeError, match="no hooks"):
        rehearsal["hook_scripts"](text, PLUGIN, PYTHON, ENV_FILE)


def test_an_installed_script_must_be_the_commits_own_bytes(rehearsal):
    assert rehearsal["stale_hooks"]({"a.py": "1", "b.py": "2"}, {"a.py": "1", "b.py": "2", "c.py": "3"}) == []
    assert rehearsal["stale_hooks"]({"a.py": "1", "b.py": "old"}, {"a.py": "1", "b.py": "2"}) == ["b.py"]
    assert rehearsal["stale_hooks"]({"a.py": "1"}, {}) == ["a.py"]


def test_the_template_names_the_hooks_that_are_wired_by_default(rehearsal):
    names = rehearsal["template_hooks"]((ROOT / "plugin/codex.hooks.json.template").read_text())
    assert {"spontaneous-recall.py", "write-recall.py", "track-reuse.py"} <= names and len(names) == 10
    assert all((ROOT / "plugin/hooks" / name).is_file() for name in names)


def test_the_invented_memories_are_distinct_and_include_one_long_note(rehearsal):
    rows = rehearsal["load_memories"]()
    assert len(rows) == 41
    assert [item["k"] for item in rows if len(item["content"]) > 400] == ["s01"]
    for item in rows:
        assert set(item) == {"k", "type", "importance", "speaker", "content"}
        assert item["type"] in {"episodic", "semantic", "procedural", "strategic"}
        assert 0 <= item["importance"] <= 1 and item["speaker"] in {"Hester", "assistant"}
        assert len(item["content"]) >= 40 and "/Users/" not in item["content"]


def test_memories_that_repeat_a_key_or_a_text_are_refused(rehearsal, tmp_path):
    one = dict(k="a", type="semantic", importance=0.5, speaker="Hester", content="The ladder is in the store.")
    for other in (dict(one, content="Other words."), dict(one, k="b")):
        path = tmp_path / "memories.jsonl"
        path.write_text(json.dumps(one) + "\n" + json.dumps(other) + "\n")
        with pytest.raises(RuntimeError, match="distinct"):
            rehearsal["load_memories"](path)


def test_it_refuses_to_run_anywhere_but_a_hosted_runner(rehearsal, tmp_path, monkeypatch):
    """On a personal machine the default names are somebody's real store."""
    called = tmp_path / "a-command-was-called"
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("docker", "git", "bash"):
        (tools / name).write_text(f"#!/bin/sh\ntouch '{called}'\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    evidence = tmp_path / "evidence"
    assert rehearsal["main"](evidence, "amd64") == 1
    report = json.loads((evidence / "evidence.json").read_text())
    assert report["result"] == "failed" and report["phase"] == "guard"
    assert "GitHub-hosted runner" in report["failure"]
    assert not called.exists()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    assert rehearsal["main"](tmp_path / "evidence-2", "arm64") == 1 and not called.exists()


def test_its_script_runner_refuses_off_a_hosted_runner_too(rehearsal, tmp_path, monkeypatch):
    """A second lock: no script of the checkout is started unless the first guard would also pass."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    marker = tmp_path / "ran"
    program = tmp_path / "install.sh"
    program.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    program.chmod(0o755)
    with pytest.raises(RuntimeError, match="GitHub-hosted runner"):
        rehearsal["script"](program, tmp_path, {}, tmp_path, "log", tmp_path, 5)
    assert not marker.exists()


@pytest.mark.parametrize("arch, system, machine", [
    ("amd64", "Linux", "x86_64"), ("arm64", "Linux", "aarch64"),
    ("amd64", "linux", "x86_64"), ("arm64", "linux", "aarch64"), ("arm64", "linux", "arm64"),   # as the engine says it
])
def test_the_runner_and_the_engine_pass_when_they_are_the_machine_the_job_names(rehearsal, arch, system, machine):
    rehearsal["check_architecture"](arch, system, machine)


@pytest.mark.parametrize("arch, system, machine, message", [
    ("arm64", "Linux", "x86_64", "to test Linux arm64; the runner is Linux x86_64"),
    ("amd64", "Linux", "aarch64", "to test Linux amd64; the runner is Linux aarch64"),
    ("arm64", "Darwin", "arm64", "the runner is Darwin arm64"),
    ("amd64", "Linux", "riscv64", "the runner is Linux riscv64"),
    ("x86_64", "Linux", "x86_64", "unknown architecture 'x86_64'"),
    ("", "Linux", "x86_64", "unknown architecture ''"),
])
def test_a_runner_of_another_machine_is_refused(rehearsal, arch, system, machine, message):
    with pytest.raises(RuntimeError, match=message):
        rehearsal["check_architecture"](arch, system, machine)
    with pytest.raises(RuntimeError, match="Docker engine is" if "runner is" in message else message):
        rehearsal["check_architecture"](arch, system, machine, "Docker engine")


def test_a_hosted_runner_of_the_wrong_architecture_is_refused_before_any_command(rehearsal, tmp_path, monkeypatch):
    """The job for one architecture cannot pass on a runner of the other."""
    called = tmp_path / "a-command-was-called"
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("docker", "git", "bash"):
        (tools / name).write_text(f"#!/bin/sh\ntouch '{called}'\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    platform = rehearsal["platform"]
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    for arch, machine in (("arm64", "x86_64"), ("amd64", "aarch64")):
        monkeypatch.setattr(platform, "machine", lambda machine=machine: machine)
        evidence = tmp_path / f"evidence-{arch}"
        assert rehearsal["main"](evidence, arch) == 1
        report = json.loads((evidence / "evidence.json").read_text())
        assert report["phase"] == "guard" and f"to test Linux {arch}; the runner is Linux {machine}" in report["failure"]
        assert not called.exists()


def engine(rehearsal, arch, **changes):
    """A stand-in docker that says what each of four images was built for, and the image each container runs."""
    said = {f"sha256:{service}": dict(Id=f"sha256:{service}", Os="linux", Architecture=arch,
                                      RepoTags=[f"fixture-{service}:latest"], RepoDigests=None)
            for service in rehearsal["CONTAINERS"]}
    for service, change in changes.items():
        said[f"sha256:{service}"].update(change)

    def docker(*args):
        assert args[:2] == ("image", "inspect") and len(args) == 3
        return json.dumps([said[args[2]]])

    return docker, {service: f"sha256:{service}" for service in rehearsal["CONTAINERS"]}


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_every_containers_image_must_be_a_linux_one_built_for_the_machine_the_job_names(rehearsal, arch):
    """A container that runs is not enough: an engine that can emulate the other machine starts its images too."""
    check, services = rehearsal["check_images"], sorted(rehearsal["CONTAINERS"])
    other = {"amd64": "arm64", "arm64": "amd64"}[arch]
    found = {}
    pulled = dict(RepoTags=None, RepoDigests=["fixture/tei@sha256:feed"])
    check(*engine(rehearsal, arch, embeddings=pulled), arch, found)
    assert sorted(found) == services and len(services) == 4
    assert found["db"] == dict(id="sha256:db", os="linux", architecture=arch, repo_tags=["fixture-db:latest"],
                               repo_digests=[])
    assert found["embeddings"] == dict(id="sha256:embeddings", os="linux", architecture=arch, repo_tags=[],
                                       repo_digests=["fixture/tei@sha256:feed"])
    for service in services:
        found = {}
        with pytest.raises(RuntimeError, match=f"to test Linux {arch}; the {service} image is linux {other}"):
            check(*engine(rehearsal, arch, **{service: dict(Architecture=other)}), arch, found)
        # Written down before it was judged: the evidence holds all four, the wrong one among them.
        assert sorted(found) == services
        assert [name for name in services if found[name]["architecture"] == other] == [service]
    with pytest.raises(RuntimeError, match="the db image is windows"):
        check(*engine(rehearsal, arch, db=dict(Os="windows")), arch, {})
    with pytest.raises(RuntimeError, match="unknown architecture 'x86_64'"):
        check(*engine(rehearsal, arch), "x86_64", {})


def test_the_images_are_checked_after_the_old_install_and_again_after_the_upgrade():
    """Each time straight after the containers are read, and under its own name in the evidence."""
    source = SCRIPT.read_text()
    assert "        old_runtime = runtime()\n        images(old_runtime, OLD_TAG)\n" in source
    assert '        new_runtime = runtime()\n        images(new_runtime, "upgraded")\n' in source
    assert source.count("        images(") == 2 and 'report.setdefault("images", {}).setdefault(when, {})' in source


def test_the_rehearsal_ends_by_having_the_installed_hook_say_who_the_session_is():
    """The graders of this phase are tested in test_identity_line.py. They prove nothing if the
    rehearsal stops calling them, and with the phase deleted whole every offline test still passed."""
    source = SCRIPT.read_text(encoding="utf-8")
    rehearse, = [node for node in ast.parse(source).body
                 if isinstance(node, ast.FunctionDef) and node.name == "rehearse"]
    calls = sorted((node for node in ast.walk(rehearse) if isinstance(node, ast.Call)),
                   key=lambda node: (node.lineno, node.col_offset))

    def named(call, name):
        return getattr(call.func, "id", None) == name or getattr(call.func, "attr", None) == name

    phases = [(call.lineno, call.args[0].value) for call in calls
              if named(call, "phase") and isinstance(call.args[0], ast.Constant)]
    line, last = phases[-1]
    assert last == "who the session is: the installed hook says the card the installed command wrote"
    used, = [call for call in calls if named(call, "identity_use")]
    assert used.lineno > line, "the phase is announced, then run"
    asked = " ".join(ast.get_source_segment(source, used).split())
    assert 'run(installed / "sill", "identity", *args, cwd=outside, env=env)' in asked, "the installed command"
    assert 'home / ".local/state/sill/identity.json"' in asked, "the place the documents give, with nothing set"
    assert "identity_shown" in asked and "charter" in asked
    required = [" ".join(ast.get_source_segment(source, call).split()) for call in calls
                if named(call, "require") and call.lineno > used.lineno]
    assert any('len(steps) == 6 and all(result == "PASS" for _, _, result, _ in steps)' in text for text in required), \
        "and the job fails unless all six steps passed"
    assert 'hooks("identity")' in source and 'report["identity"]' in source


def test_the_workflow_runs_it_with_the_tag_it_starts_from():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    job = workflow.split("  v03-upgrade:", 1)[1]
    assert "fetch-depth: 0" in job and ".github/scripts/v03_upgrade_rehearsal.py" in job
    assert "if: always()" in job and "sill-v03-upgrade-evidence" in job and "if-no-files-found: error" in job
