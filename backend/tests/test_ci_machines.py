"""Where the checks run: the machines people have.

Every check of an install used to run on Intel Linux alone. These tests fail
when a machine is dropped from a job, when a job that is kept is given another
command or too little time, when a rehearsal could be steered to an image
built for another architecture, when the Mac experiment drifts into CI or is
given any way to start but a person asking, and when the database image goes
back to building an extension from whatever its source holds that day.

The workflows are read as text: the suite has no YAML parser.
"""
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
SCRIPTS = ROOT / ".github/scripts"
LINUX = {"amd64": "ubuntu-24.04", "arm64": "ubuntu-24.04-arm"}
ARCH = "${{ matrix.arch }}"


def jobs(workflow):
    """{job id: the text under it} for one workflow file."""
    body = (WORKFLOWS / workflow).read_text().split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def runners(job):
    """{architecture: runner label} from a job's matrix."""
    return dict(re.findall(r"^          - arch: (\w+)\n            runner: ([\w.-]+)$", job, re.M))


def conditions(job):
    """Every way a job's text could leave part of its matrix out, or let it fail unnoticed."""
    return re.findall(r"^\s+(?:- )?(if: .+|exclude:.*|continue-on-error:.*)$", job, re.M)


def test_the_workflow_reader_finds_every_job():
    assert list(jobs("ci.yml")) == ["backend-tests", "clean-wheel", "schema-identity", "native-linux-runtime",
                                    "v02-default-upgrade", "v03-upgrade"]
    assert list(jobs("mac-rehearsal.yml")) == ["mac-cold-install"]


@pytest.mark.parametrize("job_id, script, evidence", [
    ("native-linux-runtime", "native_linux_runtime.py", "native-linux-runtime-evidence"),
    ("v03-upgrade", "v03_upgrade_rehearsal.py", "v03-upgrade-evidence"),
])
def test_an_install_job_runs_on_intel_and_on_arm_and_tells_its_script_which(job_id, script, evidence):
    job = jobs("ci.yml")[job_id]
    assert runners(job) == LINUX and "        include:\n          - arch: amd64\n" in job
    assert "    runs-on: ${{ matrix.runner }}\n" in job and "      fail-fast: false\n" in job
    assert conditions(job) == ["if: always()"]              # the upload; nothing skips a machine
    # One limit, the job's own, and long enough for an install on either machine:
    # cut short, the job would fail whatever its script found.
    (indent, minutes), = re.findall(r"^( +)timeout-minutes: (\d+)$", job, re.M)
    assert indent == " " * 4 and int(minutes) >= 60
    assert re.search(rf"^    name: .+ \(Linux {re.escape(ARCH)}\)$", job, re.M)
    # The script is told the architecture the matrix means, and refuses a runner of another.
    command, = re.findall(r"^        run: (python -I \.github/scripts/\S+ .+)$", job, re.M)
    assert re.fullmatch(rf'python -I \.github/scripts/{re.escape(script)} "\$\{{RUNNER_TEMP\}}/[\w-]+" '
                        rf'"{re.escape(ARCH)}"', command)
    # One artifact for each architecture: two uploads under one name would collide.
    assert f"          name: {evidence}-{ARCH}\n" in job
    assert "if: always()" in job and "if-no-files-found: error" in job


@pytest.mark.parametrize("job_id", ["native-linux-runtime", "v02-default-upgrade", "v03-upgrade"])
def test_no_install_job_follows_a_moving_runner_label(job_id):
    job = jobs("ci.yml")[job_id]
    named = re.findall(r"^    runs-on: (.+)$", job, re.M) + list(runners(job).values())
    assert named and "latest" not in " ".join(named)
    assert set(named) <= {"${{ matrix.runner }}", *LINUX.values()}


def test_the_backend_tests_also_run_on_a_mac():
    job = jobs("ci.yml")["backend-tests"]
    assert "    runs-on: ${{ matrix.os }}\n" in job and "      fail-fast: false\n" in job
    assert '        os: [ubuntu-latest]\n        python-version: ["3.10", "3.12", "3.13", "3.14", "3.15"]\n' in job
    mac = re.findall(r'^          - os: (\S+)\n            python-version: "([\d.]+)"\n            where: "(.+)"$',
                     job, re.M)
    assert mac == [("macos-latest", "3.12", ", macOS arm64"), ("macos-latest", "3.14", ", macOS arm64")]
    assert "        include:\n          - os: macos-latest\n" in job
    assert conditions(job) == ["if: runner.os == 'macOS'"]  # one step that only a Mac runs; nothing skips a Mac
    # Every machine runs the whole suite with the one command: nothing is added to it that could excuse a Mac.
    assert "        run: pytest -v\n" in job
    # The Linux jobs keep the names they had; only the Mac ones say where they run.
    assert "    name: backend tests (py${{ matrix.python-version }}${{ matrix.where }})\n" in job
    # A Mac job is there for the system's own bash. It says so if it is given another.
    assert re.search(r"^          test .+ = 3\.2$", job, re.M)


def test_the_mac_rehearsal_starts_only_when_someone_asks():
    """It compiles its tools on the runner and may fail for reasons that are not Sill's.

    So no push, pull request or schedule starts it, not even a pull request
    that changes the workflow itself or the script it runs.
    """
    text = (WORKFLOWS / "mac-rehearsal.yml").read_text()
    triggers = text.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
    assert triggers.split() == ["workflow_dispatch:"]       # the whole of `on:`, with no inputs and no second event


def test_the_mac_rehearsal_is_a_real_engine_on_an_intel_mac_and_keeps_its_evidence():
    job = jobs("mac-rehearsal.yml")["mac-cold-install"]
    assert "    runs-on: macos-15-intel\n" in job
    assert int(re.search(r"^    timeout-minutes: (\d+)$", job, re.M).group(1)) >= 120
    assert re.search(r"^          brew install docker docker-buildx docker-compose colima\b", job, re.M)
    assert re.search(r"^          colima start --runtime docker\b", job, re.M)
    assert re.search(r'^        run: python -I \.github/scripts/native_linux_runtime\.py '
                     r'"\$\{RUNNER_TEMP\}/sill-mac-evidence/rehearsal" amd64$', job, re.M)
    upload = job[job.index("uses: actions/upload-artifact"):]
    before = job[:job.index("uses: actions/upload-artifact")].rsplit("      - name:", 1)[1]
    assert "if: always()" in before and "path: ${{ runner.temp }}/sill-mac-evidence\n" in upload


def test_nothing_runs_on_a_schedule_and_the_mac_experiment_is_not_in_ci():
    workflows = sorted(WORKFLOWS.glob("*.y*ml"))
    assert {"ci.yml", "mac-rehearsal.yml"} <= {workflow.name for workflow in workflows}
    for workflow in workflows:
        assert not re.search(r"^\s*(schedule|- cron):", workflow.read_text(), re.M), workflow.name
    ci = (WORKFLOWS / "ci.yml").read_text()
    assert not re.search(r"colima|macos-\d+-intel|mac-rehearsal|brew install", ci)


def test_the_cold_install_leaves_the_embedding_image_to_the_installer():
    """Named in backend/.env, an image or a platform overrides what the installer would choose."""
    source = (SCRIPTS / "native_linux_runtime.py").read_text()
    assert "EMBEDDING_IMAGE" not in source and "EMBEDDING_PLATFORM" not in source
    assert "EMBEDDING_REVISION" in source       # the model revision is still given, as before


def clones(dockerfile):
    """Each RUN instruction of a Dockerfile that clones a repository, comments removed."""
    text = re.sub(r"^\s*#.*\n", "", dockerfile, flags=re.M).replace("\\\n", " ")
    return [" ".join(line.split()) for line in text.splitlines() if line.startswith("RUN ") and "git clone" in line]


def unpinned(dockerfile):
    """The repositories a Dockerfile builds from a source that can move under it."""
    pins = dict(re.findall(r"^ARG (\w+_COMMIT)=(\S*)$", dockerfile, re.M))
    moving = []
    for run in clones(dockerfile):
        repository = re.search(r"git clone (?:--branch \S+ )?(\S+)", run).group(1)
        if re.search(r"git clone --branch v\d[\w.]* ", run):
            continue                                            # a release tag
        name = re.search(r'git checkout --detach "\$(\w+_COMMIT)" && '
                         r'test "\$\(git rev-parse HEAD\)" = "\$(\w+_COMMIT)" && ', run)
        if not (name and name.group(1) == name.group(2)
                and re.fullmatch(r"[0-9a-f]{40}", pins.get(name.group(1), ""))
                and run.index("git clone") < name.start() < run.index("make")):
            moving.append(repository)
    return moving


def test_the_database_image_builds_every_extension_at_a_named_commit_or_tag():
    dockerfile = (ROOT / "backend/Dockerfile").read_text()
    assert len(clones(dockerfile)) == 3 and unpinned(dockerfile) == []
    assert "git clone --branch v0.7.0 https://github.com/pgvector/pgvector.git" in dockerfile
    pins = dict(re.findall(r"^ARG (\w+_COMMIT)=(\S*)$", dockerfile, re.M))
    assert set(pins) == {"PGSQL_HTTP_COMMIT", "AGE_COMMIT"} and len(set(pins.values())) == 2
    assert "git ls-remote" in dockerfile                        # it says how to move a pin


@pytest.mark.parametrize("change, repository", [
    (('    git checkout --detach "$AGE_COMMIT" && \\\n', "    git checkout PG16 && \\\n"),
     "https://github.com/apache/age.git"),
    (('    git checkout --detach "$PGSQL_HTTP_COMMIT" && \\\n', ""), "https://github.com/pramsey/pgsql-http.git"),
    (("ARG AGE_COMMIT=8c74fd24dd91bba54fdf4793fccd0fb7bd2bb9d8", "ARG AGE_COMMIT=PG16"),
     "https://github.com/apache/age.git"),
    (("ARG PGSQL_HTTP_COMMIT=ee52345b5929f63a3871685f85974f34b5fa8508", "ARG PGSQL_HTTP_COMMIT=ee52345"),
     "https://github.com/pramsey/pgsql-http.git"),
    (("git clone --branch v0.7.0 https://github.com/pgvector", "git clone https://github.com/pgvector"),
     "https://github.com/pgvector/pgvector.git"),
    (("git clone --branch v0.7.0 https://github.com/pgvector", "git clone --branch master https://github.com/pgvector"),
     "https://github.com/pgvector/pgvector.git"),
])
def test_a_clone_left_to_follow_its_source_is_noticed(change, repository):
    dockerfile = (ROOT / "backend/Dockerfile").read_text()
    old, new = change
    assert old in dockerfile
    assert unpinned(dockerfile.replace(old, new)) == [repository]
