"""Exercise the native acceptance snapshot offline with stored seed rows.

Also what the rehearsal decides about the machine it is on: which
architecture it was asked to test, what the installer chose for it, and that
it starts nothing anywhere but on a disposable runner.
"""
import json
from pathlib import Path
import re
import runpy
import socket
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
OBSERVED_AT = "2026-11-13T13:39:48.906861+00:00"
ATTRIBUTION = {"author": "sill-seed-v0.1", "trust": 0.5, "observed_at": OBSERVED_AT}


@pytest.fixture
def pack():
    return [json.loads(line) for line in (ROOT / "seed/methodology.jsonl").read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


@pytest.fixture
def rows(pack):
    return [dict(id=str(index), content=row["content"], type=row["type"],
                 attribution=dict(ATTRIBUTION), created_at=OBSERVED_AT, speaker=None,
                 status="active", archived_at=None, dimension=768)
            for index, row in enumerate(pack)]


@pytest.fixture
def snapshot(tmp_path, pack):
    pytest.importorskip("tomllib", reason="the native Linux job uses Python 3.12")
    rehearsal = runpy.run_path(str(ROOT / ".github/scripts/native_linux_runtime.py"))
    profile = rehearsal["PROFILE"]
    source = dict(profile, query_prefix="", document_prefix="")
    operation = dict(id="fixture-operation", state="active", source=source, target=profile,
                     backup_transport="explicit-container", backup_verification="pg_restore --list; verified")
    identity = ["system-id", "sill", "db-oid"]
    volume = dict(name="fixture_postgres_data", created_at="fixture-time", nonce="fixture-nonce")
    receipt = dict(prepare_started=True, operation_id=operation["id"], database_identity=identity,
                   selection=dict(source=source, target=profile, fingerprint="fixture-fingerprint"),
                   volume_identity=volume, nonce=volume["nonce"])
    path = tmp_path / "backend/.env.embedding-profile.json"
    path.parent.mkdir()
    path.write_text(json.dumps(receipt))
    path.chmod(0o600)
    owned = {"db": {"Id": "fixture-db", "Mounts": [
        dict(Type="volume", Name=volume["name"], Destination="/var/lib/postgresql/data")]},
        "postgres_data": dict(Name=volume["name"], CreatedAt=volume["created_at"],
                              Labels={"org.sill.fresh-profile-intent": volume["nonce"]})}

    def capture(rows, store):
        responses = iter([
            [f"{i:03}" for i in range(1, 17)], 16,
            dict(profile=profile, fingerprint="fixture-fingerprint",
                 provenance={"historical_identity": "declared-unverified"}),
            [operation], identity, rows,
        ])

        def docker(*args):
            return json.dumps(next(responses))

        rehearsal["snapshot"](docker, owned, tmp_path, pack, store)

    return capture


def test_snapshot_accepts_canonical_seed_attribution(snapshot, pack, rows):
    store = {}

    snapshot(rows, store)

    assert store["seed_count"] == len(pack)
    assert store["seed_rows"] == rows


@pytest.mark.parametrize(("change", "message"), [
    ({"attribution": ATTRIBUTION | {"author": "other"}}, "content, type, or author"),
    ({"attribution": ATTRIBUTION | {"trust": 0.7}}, "normalized attribution"),
    ({"attribution": ATTRIBUTION | {"origin": "agi-memory development"}}, "normalized attribution"),
    ({"attribution": {"author": "sill-seed-v0.1", "trust": 0.5}}, "normalized attribution"),
    ({"attribution": ATTRIBUTION | {"observed_at": "invalid"}, "created_at": "invalid"}, "observed_at"),
    ({"attribution": ATTRIBUTION | {"observed_at": OBSERVED_AT[:-6]}}, "observed_at"),
    ({"attribution": ATTRIBUTION | {"observed_at": "2026-11-13T13:40:48+00:00"}}, "observed_at"),
    ({"content": "Different seed content"}, "content, type, or author"),
    ({"type": "strategic"}, "content, type, or author"),
    ({"speaker": "Unexpected speaker"}, "speaker, status, archive timestamp, or vector dimension"),
    ({"status": "invalidated"}, "speaker, status, archive timestamp, or vector dimension"),
    ({"archived_at": OBSERVED_AT}, "speaker, status, archive timestamp, or vector dimension"),
    ({"dimension": 384}, "speaker, status, archive timestamp, or vector dimension"),
])
def test_snapshot_rejects_and_preserves_corrupt_seed_row(snapshot, rows, change, message):
    rows[0].update(change)
    store = {}

    with pytest.raises(RuntimeError, match=message):
        snapshot(rows, store)

    assert store["seed_rows"] == rows


@pytest.mark.parametrize("row_count", [0, 21, 23])
def test_snapshot_rejects_and_preserves_wrong_seed_count(snapshot, rows, row_count):
    rows = (rows + rows[:1])[:row_count]
    store = {}

    with pytest.raises(RuntimeError, match="row count"):
        snapshot(rows or None, store)

    assert store["seed_count"] == row_count
    assert store["seed_rows"] == rows


@pytest.fixture(scope="module")
def rehearsal():
    pytest.importorskip("tomllib", reason="the native Linux job uses Python 3.12")
    return runpy.run_path(str(ROOT / ".github/scripts/native_linux_runtime.py"))


def test_the_images_it_expects_are_the_ones_the_installer_pins(rehearsal):
    common = (ROOT / "scripts/install_common.sh").read_text()
    pinned = dict(re.findall(r"^    linux/(\w+)\)\n      SILL_DEFAULT_EMBEDDING_IMAGE=(\S+)$", common, re.M))
    assert pinned == rehearsal["IMAGES"] and set(pinned) == {"amd64", "arm64"}
    assert len(set(pinned.values())) == 2 and all("@sha256:" in image for image in pinned.values())


@pytest.mark.parametrize("name, arch", [
    ("x86_64", "amd64"), ("amd64", "amd64"), ("aarch64", "arm64"), ("arm64", "arm64"), ("AMD64", "amd64"),
    ("aarch64\n", "arm64"), ("riscv64", None), ("armv7l", None), ("i686", None), ("", None),
])
def test_every_name_of_an_architecture_is_read_as_dockers_word_for_it(rehearsal, name, arch):
    assert rehearsal["architecture"](name) == arch


def log(*choices):
    return "".join(f"Docker engine: linux fixture\nEmbeddings: {image} ({platform})\n=== Step 2/10 ===\n"
                   for image, platform in choices)


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_the_installers_own_choice_must_be_the_image_and_platform_for_the_machine(rehearsal, arch):
    images, chosen = rehearsal["IMAGES"], rehearsal["chosen_embeddings"]
    other = {"amd64": "arm64", "arm64": "amd64"}[arch]
    right = (images[arch], f"linux/{arch}")
    assert chosen(log(right), arch) == dict(image=images[arch], platform=f"linux/{arch}")
    assert chosen(log(right, right), arch) == chosen(log(right), arch)
    for wrong in (log(), log((images[other], f"linux/{other}")), log((images[arch], f"linux/{other}")),
                  log((images[other], f"linux/{arch}")), log(("fixture/tei:latest", f"linux/{arch}")),
                  log(right, (images[other], f"linux/{other}")),
                  f"DRY: select the pinned embedding image for the Docker engine.\n  Embeddings: {right[0]} ({right[1]})\n"):
        with pytest.raises(RuntimeError, match="this machine needs"):
            chosen(wrong, arch)


@pytest.mark.parametrize("machine, arch", [("x86_64", "amd64"), ("amd64", "amd64"),
                                           ("aarch64", "arm64"), ("arm64", "arm64")])
def test_what_it_reads_is_what_the_installer_prints_for_an_engine_of_each_kind(rehearsal, tmp_path, machine, arch):
    """The installer's own function, with a stand-in engine that only says what it is."""
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "docker").write_text('#!/bin/sh\ncase "$1" in\n  info) echo "linux $TEST_MACHINE" ;;\n'
                                  '  compose) ;;\n  *) exit 64 ;;\nesac\n')
    (tools / "docker").chmod(0o755)
    said = subprocess.run(["bash", "-c", 'source "$1" && sill_select_embeddings', "select",
                           str(ROOT / "scripts/install_common.sh")],
                          env=dict(PATH=f"{tools}:/usr/bin:/bin", HOME=str(tmp_path), TEST_MACHINE=machine),
                          cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert said.returncode == 0, said.stderr
    assert said.stdout.splitlines()[0] == f"Docker engine: linux {machine}"
    other = {"amd64": "arm64", "arm64": "amd64"}[arch]
    assert rehearsal["chosen_embeddings"](said.stdout, arch) == dict(image=rehearsal["IMAGES"][arch],
                                                                     platform=f"linux/{arch}")
    with pytest.raises(RuntimeError, match="this machine needs"):
        rehearsal["chosen_embeddings"](said.stdout, other)


def containers(rehearsal, arch, **changes):
    """Four containers and what docker says of their images, as the engine of one architecture would."""
    image = rehearsal["IMAGES"][arch]
    held = {name: dict(Image=f"sha256:{name}", Config=dict(Image=image if name == "embeddings" else name))
            for name in rehearsal["SERVICES"]}
    said = {f"sha256:{name}": dict(Id=f"sha256:{name}", Os="linux", Architecture=arch,
                                   RepoDigests=[image] if name == "embeddings" else None)
            for name in rehearsal["SERVICES"]}
    for name, change in changes.items():
        held[name]["Config"].update(change.pop("Config", {}))
        said[f"sha256:{name}"].update(change)

    def docker(*args):
        assert args[:2] == ("image", "inspect")
        return json.dumps([said[args[2]]])

    return docker, held


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_every_image_must_be_built_for_the_machine_and_the_embeddings_one_pinned_for_it(rehearsal, arch):
    other = {"amd64": "arm64", "arm64": "amd64"}[arch]
    images = rehearsal["checked_images"](*containers(rehearsal, arch), arch)
    assert set(images) == rehearsal["SERVICES"] and images["db"] == dict(id="sha256:db", repo_digests=[])
    assert images["embeddings"]["repo_digests"] == [rehearsal["IMAGES"][arch]]
    for service in sorted(rehearsal["SERVICES"]):
        with pytest.raises(RuntimeError, match=f"{service} image is linux/{other}, not native linux/{arch}"):
            rehearsal["checked_images"](*containers(rehearsal, arch, **{service: dict(Architecture=other)}), arch)
    with pytest.raises(RuntimeError, match="db image is windows"):
        rehearsal["checked_images"](*containers(rehearsal, arch, db=dict(Os="windows")), arch)
    # The other architecture's pinned image, even if something relabelled it as this machine's.
    for change in (dict(Config=dict(Image=rehearsal["IMAGES"][other])), dict(RepoDigests=[rehearsal["IMAGES"][other]]),
                   dict(RepoDigests=None), dict(Config=dict(Image="fixture/tei:latest"))):
        with pytest.raises(RuntimeError, match=f"did not run the TEI image pinned for {arch}"):
            rehearsal["checked_images"](*containers(rehearsal, arch, embeddings=change), arch)


def test_linux_gets_the_engine_and_locale_it_always_had_whatever_the_workflow_exports(rehearsal):
    ambient = dict(DOCKER_HOST="unix:///somewhere/else.sock", DOCKER_CONFIG="/ambient", PIP_PREFER_BINARY="1",
                   LANG="fr_FR.UTF-8")
    assert rehearsal["host_settings"]("Linux", ambient) == dict(LANG="C.UTF-8",
                                                               DOCKER_HOST="unix:///var/run/docker.sock")


def test_a_mac_uses_the_socket_the_workflow_names_and_passes_on_two_settings_only(rehearsal, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)         # a socket's path has a short limit; bind it by a relative name
    with socket.socket(socket.AF_UNIX) as engine:
        engine.bind("engine.sock")
        endpoint = f"unix://{tmp_path / 'engine.sock'}"
        settings = rehearsal["host_settings"]
        assert settings("Darwin", dict(DOCKER_HOST=endpoint)) == dict(LANG="en_US.UTF-8", DOCKER_HOST=endpoint)
        ambient = dict(DOCKER_HOST=endpoint, DOCKER_CONFIG="/fixture/docker", PIP_PREFER_BINARY="1", PIP_INDEX_URL="x",
                       HOME="/Users/fixture", PATH="/opt/fixture/bin", LANG="fr_FR.UTF-8", DOCKER_CONTEXT="other")
        assert settings("Darwin", ambient) == dict(LANG="en_US.UTF-8", DOCKER_HOST=endpoint,
                                                   DOCKER_CONFIG="/fixture/docker", PIP_PREFER_BINARY="1")
        assert settings("Darwin", dict(ambient, DOCKER_CONFIG="", PIP_PREFER_BINARY="")) == dict(
            LANG="en_US.UTF-8", DOCKER_HOST=endpoint)
    for missing in ({}, dict(DOCKER_HOST=""), dict(DOCKER_HOST="tcp://127.0.0.1:2375"),
                    dict(DOCKER_HOST=f"unix://{tmp_path / 'absent.sock'}"), dict(DOCKER_HOST=f"unix://{tmp_path}"),
                    dict(DOCKER_HOST="unix://engine.sock")):
        with pytest.raises(RuntimeError, match="must set DOCKER_HOST"):
            settings("Darwin", missing)
    with pytest.raises(RuntimeError, match="no rehearsal is written for Windows"):
        settings("Windows", dict(DOCKER_HOST=endpoint))


def test_linux_gives_the_installer_the_time_it_always_did_and_a_mac_gives_it_more(rehearsal):
    """Seconds before the script stops the installer: the cold install, then the rerun."""
    assert rehearsal["INSTALL_LIMITS"] == {"Linux": (2900, 360), "Darwin": (6000, 900)}
    # Both runs of the installer take their limit from that table for the system they are on.
    source = (ROOT / ".github/scripts/native_linux_runtime.py").read_text()
    assert "    cold_limit, rerun_limit = INSTALL_LIMITS[system]\n" in source
    assert re.findall(r'"install-(\w+)\.log", ([^,]+),', source) == [("cold", "cold_limit"), ("rerun", "rerun_limit")]


@pytest.fixture
def commands(tmp_path, monkeypatch):
    """A PATH whose docker, git and bash only record that they were started."""
    called = tmp_path / "a-command-was-called"
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("docker", "git", "bash"):
        (tools / name).write_text(f"#!/bin/sh\ntouch '{called}'\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))
    return called


def failure(rehearsal, evidence, arch):
    assert rehearsal["main"](evidence, arch) == 1
    report = json.loads((evidence / "evidence.json").read_text())
    assert report["result"] == "failed" and report["phase"] == "preflight"
    return report["failure"]


def test_it_refuses_to_run_anywhere_but_a_hosted_runner(rehearsal, commands, tmp_path, monkeypatch):
    """It now knows how to run on a Mac, so the runner guard is what keeps it off a person's own."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    assert "GitHub-hosted runner" in failure(rehearsal, tmp_path / "evidence", "arm64")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    assert "GitHub-hosted runner" in failure(rehearsal, tmp_path / "evidence-2", "amd64")
    assert not commands.exists()


def test_its_installer_runner_refuses_off_a_hosted_runner_too(rehearsal, tmp_path, monkeypatch):
    """A second lock: the checkout's installer is not started unless the first guard would also pass."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    marker = tmp_path / "ran"
    (tmp_path / "install.sh").write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    (tmp_path / "install.sh").chmod(0o755)
    with pytest.raises(RuntimeError, match="GitHub-hosted runner"):
        rehearsal["install"](tmp_path, tmp_path, {}, tmp_path, "install.log", 5)
    assert not marker.exists()


@pytest.mark.parametrize("arch, system, machine, message", [
    ("arm64", "Linux", "x86_64", "this job is to test arm64; the runner is Linux x86_64"),
    ("amd64", "Linux", "aarch64", "this job is to test amd64; the runner is Linux aarch64"),
    ("amd64", "Darwin", "arm64", "this job is to test amd64; the runner is Darwin arm64"),
    ("arm64", "Linux", "riscv64", "the runner is Linux riscv64"),
    ("x86_64", "Linux", "x86_64", "unknown architecture 'x86_64'"),
    ("amd64", "Darwin", "x86_64", "must set DOCKER_HOST"),          # a Mac whose workflow named no engine
    ("amd64", "FreeBSD", "amd64", "no rehearsal is written for FreeBSD"),
])
def test_a_hosted_runner_it_was_not_sent_to_is_refused_before_any_command(rehearsal, commands, tmp_path, monkeypatch,
                                                                         arch, system, machine, message):
    """The job for one architecture cannot pass on a runner of the other."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(rehearsal["platform"], "system", lambda: system)
    monkeypatch.setattr(rehearsal["platform"], "machine", lambda: machine)
    assert message in failure(rehearsal, tmp_path / "evidence", arch)
    assert not commands.exists()


def test_on_a_mac_the_installer_is_also_given_the_commands_that_say_which_mac(rehearsal, commands, tmp_path):
    path = rehearsal["installer_path"]
    linux = {entry.name for entry in Path(path(tmp_path / "linux")).iterdir()}
    assert linux - {"crontab"} == {"python3", "docker", *rehearsal["TOOLS"]}
    assert linux == {entry.name for entry in Path(path(tmp_path / "linux-2", "Linux")).iterdir()}
    mac = {entry.name for entry in Path(path(tmp_path / "mac", "Darwin")).iterdir()}
    assert linux < mac and "uname" in mac and mac - linux <= set(rehearsal["MAC_TOOLS"])
    # Nothing a person's PATH might hold besides: the installer looks there for pipx and the agent CLIs.
    assert not {"pipx", "claude", "codex"} & mac and not commands.exists()


def test_a_launch_agent_left_by_the_installer_counts_as_a_schedule(rehearsal, tmp_path):
    home, empty = tmp_path / "home", tmp_path / "empty-bin"
    empty.mkdir()
    (home / "Library/LaunchAgents").mkdir(parents=True)
    (home / "Library/LaunchAgents/com.fixture.unrelated.plist").write_text("")
    assert rehearsal["schedule_state"](home, dict(PATH=str(empty))) == "crontab-unavailable"
    (home / "Library/LaunchAgents/com.sill.beat-worker.plist").write_text("")
    with pytest.raises(RuntimeError, match="beat launch agent exists"):
        rehearsal["schedule_state"](home, dict(PATH=str(empty)))
