"""A v0.3.0 install with memories in it, upgraded in place to the commit under test.

The path a person on v0.3.0 takes: the README's install at the tag, ordinary
use through the MCP server, then `git pull` (here: the commit under test
checked out in the same directory), `./upgrade.sh --dry-run` and
`./upgrade.sh`. Afterwards every memory is compared with what was stored, a
fresh client process reads the old memories back by id and stores a new one,
and the hook commands the installer wrote are checked to run the new code.

Then the install is used. The prompt hook the installer wired is run as a
process on that store, with the payload Claude Code sends and the payload
Codex sends, for a set of ordinary messages (v03_hook_use.py says what that
proves and when it fails). What the hook printed goes into the evidence.
A fresh MCP client fetches memories by the short ids in that output. Last,
the installed `sill identity set` writes an identity card and the hook must
tell the next prompt who the session is, under both payloads, from that card
and no other.

The memories are invented (v03_rehearsal_memories.jsonl). No person or
place in them is real.

The install is the default one: default container names and ports. On a
personal machine those may belong to somebody's real store, so this runs only
on a disposable GitHub-hosted Linux runner and never removes anything.

It runs on amd64 and on arm64. The workflow names the architecture it means
to test, and a runner or a Docker engine of another is refused. Nothing
names an embedding image: v0.3.0's installer chooses one for the engine.
After the install and again after the upgrade, every container's image must
be one built for that architecture, and what each was built for is recorded.
"""
import asyncio
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from uuid import UUID

OLD_TAG = "v0.3.0"
OLD_VERSION = "0.3.0"
PROJECT = "backend"  # Compose names the project after the directory it runs from.
CONTAINERS = {"db": "sill_db", "embeddings": "sill_embeddings", "rabbitmq": "sill_rabbitmq",
              "maintenance_worker": "sill_maintenance_worker"}
VOLUMES = ("postgres_data", "embeddings_cache", "rabbitmq_data")
PORTS = (5432, 5672, 15672)
LABEL = "com.docker.compose."
UNRELATED = {"command": "/synthetic/unrelated"}
CODEX_CONFIG = 'model = "synthetic"\n\n[mcp_servers.unrelated]\ncommand = "/synthetic/unrelated"\n'
CLIENTS = ("--client", "claude-code", "--client", "codex")
SPEAKER = "Upgrade rehearsal synthetic speaker"
REQUIRED = ("bash", "cat", "date", "dirname", "env", "git", "gzip", "ln", "mkdir", "mktemp", "mv", "rm",
            "sed", "sh", "sleep")
OPTIONAL = ("basename", "chmod", "cp", "crontab", "cut", "grep", "head", "id", "ls",
            "readlink", "sort", "tail", "tar", "touch", "tr", "uname", "wc")
# One architecture has several names: Python and uname use the first of each
# pair, the engine either, and Docker's own are amd64 and arm64.
ARCHITECTURES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
HERE = Path(__file__).resolve().parent
MEMORIES_FILE = HERE / "v03_rehearsal_memories.jsonl"
# No client reads memories between snapshots, so access history must survive.
# Omit updated_at because a later migration may legitimately touch it.
# Each optional subtype has at most one row per memory. A missing row must
# remain distinguishable from an empty one.
MEMORIES = """SELECT coalesce(json_agg(snapshot ORDER BY snapshot.id), '[]') FROM (
  SELECT m.id, m.content, m.type, m.status, m.created_at, md5(m.embedding::text) AS vector_md5,
         m.access_count, m.last_accessed,
         m.importance, m.decay_rate, m.trust_level, m.trust_updated_at, m.source_attribution,
         m.force, m.speaker, m.production, m.minted_in, m.derived_from, m.supersedes_id, m.restates_id,
         m.archived_at, m.archive_reason, m.reviewed_at, m.reuse_count, m.last_reused,
         m.goal_release_owner, m.goal_release_token,
         to_jsonb(episodic) AS episodic, to_jsonb(semantic) AS semantic,
         to_jsonb(procedural) AS procedural, to_jsonb(strategic) AS strategic
    FROM public.memories m
    LEFT JOIN public.episodic_memories episodic ON episodic.memory_id = m.id
    LEFT JOIN public.semantic_memories semantic ON semantic.memory_id = m.id
    LEFT JOIN public.procedural_memories procedural ON procedural.memory_id = m.id
    LEFT JOIN public.strategic_memories strategic ON strategic.memory_id = m.id
) snapshot"""
# AGE's parent tables include the rows of every vertex and edge label.
RELATION_COUNTS = """SELECT json_build_object(
    'episode_memories', (SELECT count(*) FROM public.episode_memories),
    'graph_nodes', (SELECT count(*) FROM memory_graph._ag_label_vertex),
    'graph_edges', (SELECT count(*) FROM memory_graph._ag_label_edge)
)"""


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sibling(name):
    """A module beside this file. Under `python -I` the script's own directory is not on sys.path."""
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def on_a_hosted_runner():
    return os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"


def check_architecture(arch, system, machine, what="runner"):
    """The runner, its Docker engine or a container's image is of the Linux machine this job was told to test."""
    require(arch in ARCHITECTURES.values(), f"unknown architecture {arch!r}: name amd64 or arm64")
    require(system.lower() == "linux" and ARCHITECTURES.get(machine.strip().lower()) == arch,
            f"this job is to test Linux {arch}; the {what} is {system} {machine}")


def check_images(docker, images, arch, found):
    """Each container's image is a Linux one built for the architecture this job tests.

    A container that is running shows only that the engine could start its
    image, and an engine that can emulate another machine starts that machine's
    images too. What the engine says of every image goes into `found` before
    any of it is judged, so the evidence holds all of it when one is wrong.
    """
    for service, image_id in sorted(images.items()):
        image, = json.loads(docker("image", "inspect", image_id))
        found[service] = dict(id=image["Id"], os=image["Os"], architecture=image["Architecture"],
                              repo_tags=image.get("RepoTags") or [], repo_digests=image.get("RepoDigests") or [])
    for service, image in found.items():
        check_architecture(arch, image["os"], image["architecture"], f"{service} image")


def run(*args, cwd=None, env=None, timeout=60):
    result = subprocess.run([str(arg) for arg in args], cwd=cwd, env=env, text=True, errors="replace",
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    require(result.returncode == 0,
            f"{Path(str(args[0])).name} {args[1]} exited {result.returncode}: {result.stderr[-1500:]}")
    return result.stdout.strip()


def redact(value, temporary):
    return value.replace(str(temporary), "<fixture>").replace("sill_password", "<fixture-password>")


def load_memories(path=MEMORIES_FILE):
    """The invented memories: k (a short key of this file's own), type, importance, speaker, content."""
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    require(len({row["k"] for row in rows}) == len(rows) and len({row["content"] for row in rows}) == len(rows),
            "the invented memories do not have distinct keys and distinct texts")
    return rows


def compare_memories(before, after, operation="upgrade"):
    """Check the dry run and the upgrade against the same pre-upgrade snapshot."""
    old, new = ({row["id"]: row for row in rows} for rows in (before, after))
    require(len(old) == len(before) and len(new) == len(after), "memory ids are not unique")
    require(old.keys() == new.keys(),
            f"the {operation} lost or added memories: lost {sorted(old.keys() - new.keys())}, "
            f"added {sorted(new.keys() - old.keys())}")
    for memory_id, row in old.items():
        other = new[memory_id]
        changed = sorted(key for key in row.keys() | other.keys()
                         if key not in row or key not in other or row[key] != other[key])
        require(not changed, f"memory {memory_id} changed across the {operation}: {changed}")


def compare_store(before, after, operation="upgrade"):
    compare_memories(before["memories"], after["memories"], operation)
    require(before["counts"] == after["counts"],
            f"row counts changed across the {operation}: {before['counts']} -> {after['counts']}")


def check_backup(archive, sent):
    """Only ids in pg_dump's memories rows count. Other tables can still refer to a missing memory."""
    require(stat.S_IMODE(archive.stat().st_mode) == 0o600, "the backup is not private")
    dump = gzip.decompress(archive.read_bytes()).decode("utf-8")
    header = re.search(r"^COPY public\.memories \(([^)]+)\) FROM stdin;\n", dump, re.M)
    require(header, "the backup has no COPY for public.memories")
    columns = [column.strip() for column in header.group(1).split(",")]
    require("id" in columns, "the backup has no memories.id column")
    rows, end, _ = dump[header.end():].partition("\n\\.\n")
    require(end, "the backup's memories data is incomplete")
    index = columns.index("id")
    ids = set()
    for line in rows.split("\n"):
        fields = line.split("\t")
        require(len(fields) == len(columns), "the backup has an incomplete memories row")
        ids.add(fields[index])
    missing = sorted(item["id"] for item in sent if item["id"] not in ids)
    require(not missing, f"the backup is missing memories: {missing}")


def check_contents(sent, rows):
    """Each memory that was stored is in the store under the id it was given, word for word."""
    held = {row["id"]: row for row in rows}
    require(len({item["id"] for item in sent}) == len(sent), "two stored memories were given one id")
    for item in sent:
        row = held.get(item["id"])
        require(row is not None, f"memory {item['k']} ({item['id']}) is not in the store")
        for field in ("content", "type", "importance", "speaker"):
            require(row.get(field) == item[field],
                    f"memory {item['k']} ({item['id']}) does not hold the {field} that was stored")


def hook_scripts(text, plugin, python, env_file):
    """{hook script name: events} for the commands in a settings file the installer wrote.

    Every command must be the installer's own form and name this install: its
    settings file, its interpreter, and a script in this checkout's plugin.
    """
    hooks = json.loads(text).get("hooks")
    require(isinstance(hooks, dict) and hooks, "the settings file has no hooks")
    found = {}
    for event, entries in hooks.items():
        for entry in entries:
            for hook in entry["hooks"]:
                words = shlex.split(hook["command"])
                require(len(words) == 4 and words[0] == "env"
                        and words[1] == f"SILL_INSTANCE_ENV_FILE={env_file}" and words[2] == str(python)
                        and Path(words[3]).parent == Path(plugin) / "hooks",
                        f"a {event} hook command is not the installer's own for this install")
                found.setdefault(Path(words[3]).name, set()).add(event)
    return found


def template_hooks(text):
    """The hook scripts the wiring template names."""
    return set(re.findall(r"\{\{SILL_PLUGIN_DIR\}\}/hooks/([\w-]+\.py)", text))


def stale_hooks(installed, committed):
    """Names of installed hook scripts that are not byte for byte the commit's own."""
    return sorted(name for name, digest in installed.items() if committed.get(name) != digest)


def command_path(directory):
    # The scripts look on PATH for pipx and agent CLIs. Offer only ordinary
    # system commands, so the install takes its venv route and finds neither.
    directory.mkdir(mode=0o700)
    (directory / "python3").symlink_to(sys.executable)
    docker = shutil.which("docker")
    require(docker, "Docker CLI is missing on the runner")
    (directory / "docker").symlink_to(Path(docker).resolve())
    for name in REQUIRED + OPTIONAL:
        command = shutil.which(name, path=os.defpath)
        require(command or name in OPTIONAL, f"required system command is missing: {name}")
        if command:
            (directory / name).symlink_to(command)
    return directory


def script(path, cwd, env, evidence, name, temporary, timeout, *flags):
    """Run one of the checkout's scripts as a user would; keep its whole output."""
    require(on_a_hosted_runner(), "the checkout's scripts are run only on a disposable GitHub-hosted runner")
    log = evidence / name
    started = time.monotonic()
    with log.open("w") as stream:
        with subprocess.Popen([str(path), *flags], cwd=cwd, env=env, stdout=stream,
                              stderr=subprocess.STDOUT, start_new_session=True) as proc:
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise
    text = redact(log.read_text(errors="replace"), temporary)
    log.write_text(text)
    return code, text, round(time.monotonic() - started, 1)


def check_short_ids(probe, runs, by_prefix):
    """Read back two ids as printed in the same block, against the original full text."""
    for run in runs:
        ids = list(dict.fromkeys(m["id"] for m in run["memories"]))[:2]
        if len(ids) == 2:
            break
    else:
        raise RuntimeError("no upgraded hook block printed two distinct memory ids")
    require(all(mid in by_prefix for mid in ids), "a printed short id is not in the store")
    absent = next(f"{n:08x}" for n in range(len(by_prefix) + 1) if f"{n:08x}" not in by_prefix)
    one, both, error = probe("short-ids", [
        dict(tool="recall_by_id", args=dict(memory_id=ids[0])),
        dict(tool="recall_batch", args=dict(memory_ids=ids)),
        dict(tool="recall_by_id", args=dict(memory_id=absent), expect_error=True),
    ])["results"]

    def identity(row):
        require(isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("content"), str),
                f"the short id lookup for {ids} returned no readable memory")
        return row["id"], row["content"]

    expected = [identity(by_prefix[mid]) for mid in ids]
    require(identity(json.loads(one)) == expected[0], f"recall_by_id returned the wrong memory for {ids[0]}")
    # recall_batch has no ordering guarantee.
    batch = json.loads(both)
    require(isinstance(batch, list) and sorted(map(identity, batch)) == sorted(expected),
            f"recall_batch did not return both original memories for {ids}")
    require(error == (f"Error: No memory, active or archived, has an id that starts with {absent}. Check the id: "
                      "an eight-character id in a file can also be a goal's or a git commit's."),
            f"recall_by_id did not explain the missing prefix {absent}: {error}")
    return dict(run=run["name"], ids=ids, missing_prefix_error=error)


async def mcp_calls(registry, calls, seconds):
    # Runs under the installed environment's Python, outside the checkout,
    # and starts the server exactly as the client entry names it.
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    entry = json.loads(registry.read_text())["mcpServers"]["sill"]
    server = StdioServerParameters(command=entry["command"], args=entry.get("args", []), env=dict(os.environ))

    async def converse():
        async with stdio_client(server) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                init = await session.initialize()
                tools = sorted(tool.name for tool in (await session.list_tools()).tools)
                results = []
                for call in calls:
                    result = await session.call_tool(call["tool"], call["args"])
                    require(result.isError == call.get("expect_error", False),
                            f"MCP {call['tool']} returned unexpected isError={result.isError}")
                    require(len(result.content) == 1 and result.content[0].type == "text",
                            f"MCP {call['tool']} did not return one text result")
                    require(call.get("expect_error") or not result.content[0].text.startswith("Error:"),
                            f"MCP {call['tool']}: {result.content[0].text}")
                    results.append(result.content[0].text)
                return dict(server=init.serverInfo.name, version=init.serverInfo.version,
                            instructions=getattr(init, "instructions", None), tools=tools, results=results)

    return await asyncio.wait_for(converse(), seconds)


def rehearse(source, temporary, evidence, report, arch):
    require(on_a_hosted_runner(),
            "use a disposable GitHub-hosted runner: a default install takes the default container names and ports")
    check_architecture(arch, platform.system(), platform.machine())
    home, checkout, outside, project = (temporary / name for name in ("home", "sill", "elsewhere", "project"))
    for path in (home, outside, project, home / ".codex"):
        path.mkdir(mode=0o700)
    tools = command_path(temporary / "bin")
    env = dict(HOME=str(home), PATH=str(tools), LANG="C.UTF-8",
               DOCKER_HOST="unix:///var/run/docker.sock", PIP_CONFIG_FILE=os.devnull)
    backend, env_file = checkout / "backend", checkout / "backend/.env"
    registry, codex = home / ".claude.json", home / ".codex/config.toml"
    installed = home / ".local/share/sill-venv/bin"
    settings = {"claude": project / ".claude/settings.local.json", "codex": project / ".codex/hooks.json"}

    def docker(*args, **kwargs):
        require(on_a_hosted_runner(), "docker is run only on a disposable GitHub-hosted runner")
        return run("docker", *args, cwd=outside, env=env, **kwargs)

    def git(*args, **kwargs):
        return run("git", *args, cwd=checkout, env=env, **kwargs)

    def psql(sql):
        return json.loads(docker("exec", CONTAINERS["db"], "psql", "-h", "127.0.0.1", "-XAt", "-v",
                                 "ON_ERROR_STOP=1", "-U", "sill", "-d", "sill", "-c", sql))

    def phase(name):
        report["phase"] = name
        write_report(evidence, report)
        print(f"v0.3 upgrade rehearsal: {name}", flush=True)

    def version():
        return re.search(r'^version = "([^"]+)"', (backend / "pyproject.toml").read_text(), re.M).group(1)

    def ledger_files():
        return sorted(path.name[:3] for path in (backend / "migrations").glob("[0-9][0-9][0-9]_*.sql"))

    def runtime():
        state = {}
        for service, name in CONTAINERS.items():
            info, = json.loads(docker("container", "inspect", name))
            labels = info["Config"]["Labels"]
            require(labels.get(LABEL + "project") == PROJECT and labels.get(LABEL + "service") == service
                    and labels.get(LABEL + "project.working_dir") == str(backend),
                    f"{name} does not belong to this checkout's default Compose project")
            require(info["State"]["Status"] == "running", f"{name} is {info['State']['Status']}, not running")
            state[service] = dict(
                id=info["Id"], image=info["Image"], status=info["State"]["Status"],
                restart=info["HostConfig"]["RestartPolicy"]["Name"],
                # Named project volumes only; an image may declare anonymous ones of its own.
                mounts=sorted((m["Name"], m["Destination"]) for m in info["Mounts"]
                              if m["Type"] == "volume" and m["Name"].startswith(PROJECT + "_")),
                ports={port: sorted((b["HostIp"], b["HostPort"]) for b in bindings)
                       for port, bindings in (info["NetworkSettings"]["Ports"] or {}).items() if bindings})
        return state

    def images(state, when):
        """Put what each container's image was built for in the evidence, then require this job's machine."""
        check_images(docker, {service: container["image"] for service, container in state.items()}, arch,
                     report.setdefault("images", {}).setdefault(when, {}))

    def store():
        return dict(ledger=psql("SELECT json_agg(migration_id ORDER BY migration_id) FROM schema_migrations"),
                    memories=psql(MEMORIES), counts=psql(RELATION_COUNTS))

    def probe(name, calls, seconds=120):
        """One fresh server process, started as the Claude Code entry names it, for these calls."""
        result = subprocess.run([str(installed / "python"), "-I", __file__, "--mcp", str(registry),
                                 json.dumps(calls), str(seconds)],
                                cwd=outside, env=env, capture_output=True, text=True, timeout=seconds + 60)
        (evidence / f"mcp-{name}.log").write_text(redact(result.stderr, temporary))
        require(result.returncode == 0, f"MCP session {name} failed; see mcp-{name}.log")
        return json.loads(result.stdout)

    def backups():
        return sorted((checkout / "backups").glob("preupgrade-*.sql.gz"))

    def registered(expected_version):
        """Both client entries name this install's server and settings file; other entries are untouched."""
        wanted = dict(command=str(installed / "sill-mcp"), args=["--env-file", str(env_file)])
        entries = json.loads(registry.read_text())["mcpServers"]
        require(entries.get("unrelated") == UNRELATED and set(entries) == {"unrelated", "sill"}
                and {key: entries["sill"].get(key) for key in wanted} == wanted,
                "the Claude Code entry does not name this instance, or an unrelated entry changed")
        import tomllib      # the job runs on Python 3.12; the offline tests import this file on 3.10 too
        servers = tomllib.loads(codex.read_text())
        require(servers.get("model") == "synthetic" and servers["mcp_servers"].get("unrelated") == UNRELATED
                and servers["mcp_servers"].get("sill") == wanted,
                "the Codex entry does not name this instance, or an unrelated setting changed")
        require(run(installed / "sill-mcp", "--version", cwd=outside, env=env) == f"sill-mcp {expected_version}",
                f"the installed package is not version {expected_version}")

    def hook_digests():
        return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted((checkout / "plugin/hooks").glob("*.py"))}

    def installed_hooks():
        """The scripts the installed commands run, the same for both clients, each with its digest."""
        named = {client: hook_scripts(path.read_text(), checkout / "plugin", installed / "python", env_file)
                 for client, path in settings.items()}
        require(named["claude"] == named["codex"], "the two clients' hook files name different scripts")
        digests = hook_digests()
        require(set(named["claude"]) <= set(digests), "a hook command names a script that is not in the checkout")
        return {name: digests[name] for name in named["claude"]}, {
            name: sorted(events) for name, events in sorted(named["claude"].items())}

    def upgrade(name, *flags, timeout=900):
        return script(checkout / "upgrade.sh", checkout, env, evidence, name, temporary, timeout,
                      *CLIENTS, "--hooks-for", project, *flags)

    phase("preflight")
    candidate = run("git", "rev-parse", "HEAD", cwd=source, env=env)
    require(candidate == os.environ.get("GITHUB_SHA"), "checkout does not match the workflow commit")
    names = set(docker("container", "ls", "-a", "--format", "{{.Names}}").splitlines())
    require(not names & set(CONTAINERS.values()), "a default Sill container already exists on this host")
    volumes = set(docker("volume", "ls", "--format", "{{.Name}}").splitlines())
    require(not volumes & {f"{PROJECT}_{volume}" for volume in VOLUMES}, "a default Sill volume already exists")
    for port in PORTS:
        with socket.socket() as sock:
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                raise RuntimeError(f"default port {port} is already in use on this host") from None
    # One clone that the person keeps: v0.3.0 first, the candidate later in the same directory.
    run("git", "clone", "--quiet", source, checkout, env=env, timeout=300)
    git("checkout", "--quiet", "--detach", OLD_TAG)
    require(version() == OLD_VERSION, f"{OLD_TAG} does not carry version {OLD_VERSION}")
    old_ledger = ledger_files()
    registry.write_text(json.dumps({"mcpServers": {"unrelated": UNRELATED}}, indent=2) + "\n")
    codex.write_text(CODEX_CONFIG)
    memories = load_memories()
    hook_use = sibling("v03_hook_use")
    messages = hook_use.load_messages()
    transcripts = hook_use.freeze_history(evidence / "hook/history", messages["history"])

    def hooks(state):
        return hook_use.Hooks(state, evidence / "hook", dict(HOME=str(home), PATH=str(tools), LANG="C.UTF-8"),
                              project, settings, transcripts, messages["history"]["session"])

    engine_os, engine_arch = docker("info", "--format", "{{.OSType}} {{.Architecture}}").split()
    check_architecture(arch, engine_os, engine_arch, "Docker engine")
    report.update(candidate=candidate, old_tag=OLD_TAG, old_commit=git("rev-parse", "HEAD"),
                  host=dict(os=platform.system(), arch=platform.machine(), tested_as=arch),
                  engine=dict(os=engine_os, arch=engine_arch,
                              version=docker("version", "--format", "{{.Server.Version}}"),
                              compose=docker("compose", "version", "--short")))

    try:
        phase(f"{OLD_TAG} installed as its README says")
        code, text, seconds = script(checkout / "install.sh", checkout,
                                     dict(env, SILL_INSTALL_WAIT_HEALTHY_S="1800"), evidence,
                                     "install-v0.3.0.log", temporary, 3000, *CLIENTS, "--hooks-for", project)
        require(code == 0, f"{OLD_TAG} install.sh exited {code}; see install-v0.3.0.log")
        code, text, _ = script(checkout / "verify.sh", checkout, env, evidence, "verify-v0.3.0.log", temporary, 600)
        require(code == 0 and "All checks passed." in text, f"{OLD_TAG} verify.sh exited {code}; see verify-v0.3.0.log")
        require(git("status", "--porcelain", "--untracked-files=no") == "",
                "the v0.3.0 install left modified tracked files in its checkout")
        require(stat.S_IMODE(env_file.stat().st_mode) == 0o600 and not env_file.is_symlink(),
                "backend/.env is not a private regular file")
        registered(OLD_VERSION)
        old_runtime = runtime()
        images(old_runtime, OLD_TAG)
        require(psql("SELECT json_agg(migration_id ORDER BY migration_id) FROM schema_migrations") == old_ledger,
                "the v0.3.0 store's migration ledger is not the tag's")
        old_hooks, events = installed_hooks()
        require("spontaneous-recall.py" in old_hooks and "UserPromptSubmit" in events["spontaneous-recall.py"],
                "the v0.3.0 install wrote no prompt hook for the project")
        old_digests = hook_digests()
        report["old"] = dict(install_seconds=seconds, version=OLD_VERSION, ledger=old_ledger, runtime=old_runtime,
                             hooks=events)

        phase(f"ordinary use: {len(memories)} memories stored through the v0.3.0 MCP server")
        calls = [dict(tool="remember", args={key: row[key] for key in ("content", "type", "importance", "speaker")})
                 for row in memories]
        said = probe("v0.3.0-remember", calls, seconds=900)
        require(said["version"] == OLD_VERSION, "the client entry did not start v0.3.0")
        sent = []
        for row, answer in zip(memories, said["results"]):
            found = UUID_RE.search(answer)
            require(found, f"v0.3.0 remember returned no memory id for {row['k']}")
            sent.append(dict(row, id=str(UUID(found.group()))))
        first = json.loads(probe("v0.3.0-read-back", [dict(tool="recall_by_id",
                                                           args=dict(memory_id=sent[0]["id"]))])["results"][0])
        require(first["content"] == sent[0]["content"], "v0.3.0 could not read back what it had just stored")
        # What the old hook prints, for the difference: v0.3.0 looks up no name and no phrase.
        old_shown = hooks("v0.3.0")
        hook_use.before_picture(old_shown, messages)
        before = store()
        check_contents(sent, before["memories"])
        seeds = sum(1 for line in (checkout / "seed/methodology.jsonl").read_text().splitlines()
                    if line.strip() and not line.lstrip().startswith("#"))
        require(seeds and len(before["memories"]) >= seeds + len(sent),
                f"the v0.3.0 store holds {len(before['memories'])} memories, fewer than the seed pack's {seeds} "
                f"and the {len(sent)} just stored")
        fixed = {name: path.read_bytes() for name, path in dict(settings, registry=registry, codex_config=codex,
                                                              env_file=env_file).items()}
        report["use"] = dict(stored=len(sent), seeds=seeds, memories=len(before["memories"]),
                             counts=before["counts"], ids={item["k"]: item["id"] for item in sent})

        phase("the commit under test checked out in the same directory")
        git("checkout", "--quiet", "--detach", candidate)
        new_version, ledger = version(), ledger_files()
        pending = len(ledger) - len(old_ledger)
        require(ledger[:len(old_ledger)] == old_ledger, "the commit under test does not continue the v0.3.0 ledger")
        report.update(new_version=new_version, pending=pending)

        phase("dry run: says what it would do and changes nothing")
        code, text, _ = upgrade("upgrade-1-dry-run.log", "--dry-run")
        require(code == 0 and "DRY: no backup, data, runtime, package or registration changed." in text
                and f"{pending} pending migrations." in text,
                f"the dry run exited {code} or did not report {pending} pending migrations; see upgrade-1-dry-run.log")
        dry = store()
        compare_store(before, dry, "dry run")
        require(dry["ledger"] == before["ledger"] and not backups(), "the dry run changed the ledger or wrote a backup")
        changed = sorted(name for name, path in dict(settings, registry=registry, codex_config=codex,
                                                     env_file=env_file).items() if path.read_bytes() != fixed[name])
        require(not changed, f"the dry run changed {changed}")
        require({s: r["id"] for s, r in runtime().items()} == {s: r["id"] for s, r in old_runtime.items()},
                "the dry run replaced a container")

        phase("the upgrade")
        code, text, seconds = upgrade("upgrade-2.log", timeout=3600)
        require(code == 0 and f"Upgrade complete: version {new_version}; {pending} migrations applied." in text,
                f"upgrade.sh exited {code}; see upgrade-2.log")
        archive, = backups()
        check_backup(archive, sent)
        after = store()
        require(after["ledger"] == ledger, f"the migration ledger is {after['ledger']}")
        compare_store(before, after)
        check_contents(sent, after["memories"])
        new_runtime = runtime()
        images(new_runtime, "upgraded")
        require(new_runtime["db"]["id"] == old_runtime["db"]["id"],
                "the upgrade replaced the database container of a v0.3.0 install")
        for service in ("db", "embeddings", "rabbitmq"):
            require(new_runtime[service]["mounts"] == old_runtime[service]["mounts"],
                    f"{service} is on another volume after the upgrade")
        registered(new_version)
        worker_version = docker("exec", CONTAINERS["maintenance_worker"], "python", "-c",
                                "from importlib.metadata import version; print(version('sill-memory'))")
        require(worker_version == new_version and new_runtime["maintenance_worker"]["id"]
                != old_runtime["maintenance_worker"]["id"], "the maintenance worker is not a new one at this version")
        report["upgrade"] = dict(seconds=seconds, backup=archive.name, ledger=after["ledger"], runtime=new_runtime,
                                 memories_unchanged=len(after["memories"]), counts=after["counts"],
                                 contents_checked=len(sent))

        phase("a fresh client reads every old memory by id, then stores and finds a new one")
        result = probe("read-old", [dict(tool="recall_by_id", args=dict(memory_id=item["id"])) for item in sent],
                       seconds=600)
        require((result["server"], result["version"]) == ("sill", new_version),
                "the client entry did not start the commit under test")
        require(isinstance(result["instructions"], str) and "recall" in result["instructions"],
                "the server sent no usage instructions at initialize")
        for item, answer in zip(sent, result["results"]):
            read = json.loads(answer)
            require(isinstance(read, dict) and (read.get("id"), read.get("content"), read.get("speaker"))
                    == (item["id"], item["content"], item["speaker"]),
                    f"memory {item['k']} ({item['id']}) did not come back by id as it was stored")
        fresh = "Synthetic rehearsal: the sexton's lantern hangs on the third peg inside the tower door."
        made = str(UUID(json.loads(probe("remember-new", [dict(tool="remember", args=dict(
            content=fresh, type="semantic", speaker=SPEAKER))])["results"][0])))
        require(made not in {item["id"] for item in sent}, "the new memory was given an old memory's id")
        again = probe("find-new", [dict(tool="recall_by_id", args=dict(memory_id=made)),
                                   dict(tool="recall", args=dict(query=fresh, speaker=SPEAKER, limit=1,
                                                                 include_partial=False))])
        by_id = json.loads(again["results"][0])
        found, = json.loads(again["results"][1])["memories"]
        require((by_id.get("id"), by_id.get("content"), by_id.get("speaker")) == (made, fresh, SPEAKER)
                and (found["id"], found["content"], found["speaker"]) == (made, fresh, SPEAKER),
                "a memory stored after the upgrade did not come back from a new process, by id and by recall")
        report["fresh_client"] = dict(read_back_by_id=len(sent), tools=len(result["tools"]), new_memory=made)

        phase("the installed hook commands run the commit under test")
        require(git("rev-parse", "HEAD") == candidate and git("status", "--porcelain", "--untracked-files=no") == "",
                "the checkout is not the commit under test, unmodified")
        new_hooks, events = installed_hooks()
        committed = {name: hashlib.sha256(subprocess.run(
            ["git", "show", f"{candidate}:plugin/hooks/{name}"], cwd=checkout, env=env, capture_output=True,
            check=True, timeout=60).stdout).hexdigest() for name in new_hooks}
        stale = stale_hooks(new_hooks, committed)
        require(not stale, f"installed hook commands run scripts that are not the commit's own: {stale}")
        template = template_hooks((checkout / "plugin/codex.hooks.json.template").read_text())
        require(template == set(new_hooks),
                f"the installed hooks are not the ones this commit's template names: {sorted(template ^ set(new_hooks))}")
        new_digests = hook_digests()
        report["hooks"] = dict(installed=events, identical_to_commit=sorted(new_hooks),
                               changed_since_v030=sorted(name for name in new_digests
                                                         if old_digests.get(name) != new_digests[name]))

        phase("use: the installed prompt hook, started as Claude Code and as Codex start it")
        # Grade against the original text, even if a later client changed the store.
        by_prefix = {row["id"][:8]: row for row in before["memories"]}
        by_prefix[made[:8]] = dict(id=made, content=fresh)
        require(len(by_prefix) == len(before["memories"]) + 1,
                "two memories share the eight characters the hook prints of an id")
        new_shown = hooks("upgraded")
        try:
            contents = {prefix: row["content"] for prefix, row in by_prefix.items()}
            ok, lines, outcome = hook_use.use(
                new_shown, messages, contents.get, psql=psql,
                fixture_ids=[row["id"] for row in by_prefix.values()])
        finally:
            (evidence / "hook/shown.json").write_text(json.dumps(
                old_shown.shown() + new_shown.shown(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            print(hook_use.table(old_shown.rows + new_shown.rows), flush=True)
        report["hook_use"] = outcome
        print(hook_use.summary(outcome["twins"], outcome["singles"], lines), flush=True)
        require(ok, "the hook's use did not pass: " + " ".join(line for line in lines if "NOT" in line or "FAILED" in line))

        phase("a fresh MCP client reads memories by the short ids printed by the hook")
        report["short_ids"] = check_short_ids(probe, new_shown.rows, by_prefix)

        phase("who the session is: the installed hook says the card the installed command wrote")
        # Nothing names a state directory: the command in one shell and the hook in another
        # agree on $HOME/.local/state/sill, as docs/identity.md says they do. The hook's log
        # must name that card, and the card is read between the steps (v03_hook_use.identity_use).
        charter = outside.resolve() / "charter.md"
        charter.write_text("What this instance is for, in invented words.\n", encoding="utf-8")
        identity_shown = hooks("identity")
        message = next(case["message"] for case in messages["singles"] if case["case"] == "two-keywords-name")
        try:
            steps = hook_use.identity_use(
                identity_shown, message,
                lambda *args: run(installed / "sill", "identity", *args, cwd=outside, env=env),
                home / ".local/state/sill/identity.json", charter)
        finally:
            (evidence / "hook/shown.json").write_text(json.dumps(
                old_shown.shown() + new_shown.shown() + identity_shown.shown(), indent=1, ensure_ascii=False) + "\n",
                encoding="utf-8")
            print(hook_use.table(identity_shown.rows), flush=True)
        report["identity"] = [dict(step=step, payload=shape, verdict=result, why=why)
                              for step, shape, result, why in steps]
        for step, shape, result, why in steps:
            print(f"  {result:17s} {step} ({shape}): {why}", flush=True)
        require(len(steps) == 6 and all(result == "PASS" for _, _, result, _ in steps),
                "the hook did not say who the session is: " + "; ".join(
                    f"{step} ({shape}): {why}" for step, shape, result, why in steps if result != "PASS"))
    finally:
        # Never remove resources. The runner tears down its own daemon.
        for service, name in CONTAINERS.items() if on_a_hosted_runner() else ():
            logs = subprocess.run(["docker", "logs", "--timestamps", name], cwd=outside, env=env,
                                  capture_output=True, text=True, errors="replace", timeout=30)
            if logs.returncode == 0:
                (evidence / f"container-{service}.log").write_text(redact(logs.stdout + logs.stderr, temporary))


def write_report(evidence, report):
    (evidence / "evidence.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


def main(evidence, arch):
    evidence.mkdir(parents=True, exist_ok=False)
    report = dict(result="failed", phase="guard")
    write_report(evidence, report)
    with tempfile.TemporaryDirectory(prefix="sill-v03-upgrade-") as tmp:
        try:
            rehearse(Path(__file__).resolve().parents[2], Path(tmp).resolve(), evidence, report, arch)
            report.update(result="passed", phase="complete")
        except Exception as exc:
            report["failure"] = redact(f"{type(exc).__name__}: {exc}", Path(tmp).resolve())
            print(report["failure"], file=sys.stderr)
        finally:
            write_report(evidence, report)
    return 0 if report["result"] == "passed" else 1


if __name__ == "__main__":
    if sys.argv[1] == "--mcp":
        print(json.dumps(asyncio.run(mcp_calls(Path(sys.argv[2]), json.loads(sys.argv[3]), int(sys.argv[4])))))
    elif len(sys.argv) != 3:
        raise SystemExit("usage: v03_upgrade_rehearsal.py EVIDENCE_DIRECTORY amd64|arm64")
    else:
        raise SystemExit(main(Path(sys.argv[1]).resolve(), sys.argv[2]))
