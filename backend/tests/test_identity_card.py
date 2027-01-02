"""The identity card: `sill identity show|init|set`, backed by
$SILL_STATE_DIR/identity.json (default $XDG_STATE_HOME/sill/identity.json,
else ~/.local/state/sill/identity.json — never /tmp).

Every test isolates the state directory via SILL_STATE_DIR (monkeypatch env,
the same idiom test_track_reuse.py uses for SILL_LOG_DIR) so nothing here
ever reads or writes the real ~/.local/state. The one exception is
test_default_state_dir_is_never_under_tmp, which mirrors
test_beat_worker.py::test_state_path_is_never_tmp exactly: it calls
default_state_dir() with no override and only stringifies the result — no
filesystem access happens, so it's safe to run against whatever the real
environment resolves to.

Central design point under test throughout: `name: null` is a value (not
yet christened), not a gap, and both a missing identity file and a corrupt
one must degrade to a plain, exit-0 report — never a traceback — because
this file exists to be the first thing an instance reads about itself.
"""

import errno
import json
import os
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from scripts import identity_card as ic

import sill_cli

BACKEND_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# State path resolution — SILL_STATE_DIR > XDG_STATE_HOME > ~/.local/state,
# same shape as beat_worker.default_state_path() one level up (a directory
# here, a full file path there).
# ---------------------------------------------------------------------------

def test_default_state_dir_is_never_under_tmp(monkeypatch):
    """The upstream lesson: rotation state in /tmp was wiped by a reboot and
    silenced a worker for five days. The identity card guards the same way:
    with nothing set it is kept under the home folder. The home here is a
    made-up one, because the suite's own is a temporary folder, and on Linux
    that is under /tmp."""
    monkeypatch.delenv("SILL_STATE_DIR", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("HOME", "/home/robin")
    assert str(ic.default_state_dir()) == "/home/robin/.local/state/sill"


def test_sill_state_dir_env_overrides_default(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "custom"))
    assert ic.default_state_dir() == tmp_path / "custom"


def test_xdg_state_home_used_when_sill_state_dir_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("SILL_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert ic.default_state_dir() == tmp_path / "sill"


def test_identity_path_is_state_dir_slash_identity_json(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert ic.identity_path() == tmp_path / "identity.json"


def test_sill_state_dir_comes_before_xdg_state_home_when_both_are_set(tmp_path, monkeypatch, capsys):
    """The order docs/identity.md gives. With the two the other way round every test that sets one
    variable still passes, and a person who has both gets a second card nobody reads."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "chosen"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert ic.default_state_dir() == tmp_path / "chosen"
    assert ic.identity_path() == tmp_path / "chosen/identity.json"
    assert ic.main(["set", "--person", "Grace"]) == 0
    assert (tmp_path / "chosen/identity.json").exists() and not (tmp_path / "xdg").exists()
    assert "identity: SILL_STATE_DIR chose where this card is." in capsys.readouterr().out
    monkeypatch.delenv("SILL_STATE_DIR")
    assert ic.identity_path() == tmp_path / "xdg/sill/identity.json", "and XDG_STATE_HOME before the home default"
    monkeypatch.delenv("XDG_STATE_HOME")
    assert ic.identity_path() == tmp_path / "home/.local/state/sill/identity.json"


# ---------------------------------------------------------------------------
# init — creates the file with name: null and a born_at timestamp; idempotent
# ---------------------------------------------------------------------------

def test_init_on_fresh_state_dir_creates_file_with_null_name_and_born_at(tmp_path, monkeypatch):
    state_dir = tmp_path / "fresh"
    monkeypatch.setenv("SILL_STATE_DIR", str(state_dir))
    assert not state_dir.exists()

    rc = ic.main(["init"])
    assert rc == 0

    path = state_dir / "identity.json"
    assert path.exists()
    data = json.loads(path.read_text())
    assert data["name"] is None
    assert data["born_at"]
    datetime.fromisoformat(data["born_at"])  # a real timestamp, not a placeholder


def test_init_is_idempotent_and_preserves_born_at(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert ic.main(["init"]) == 0
    first_born_at = json.loads((tmp_path / "identity.json").read_text())["born_at"]

    rc = ic.main(["init"])
    assert rc == 0
    second_born_at = json.loads((tmp_path / "identity.json").read_text())["born_at"]
    assert first_born_at == second_born_at


def test_init_on_corrupt_file_refuses_rather_than_clobbering(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = tmp_path / "identity.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json at all")

    rc = ic.main(["init"])
    assert rc != 0
    assert path.read_text() == "not json at all"  # untouched


# ---------------------------------------------------------------------------
# show — missing file and corrupt file both degrade to a plain report and
# exit 0, never a traceback.
# ---------------------------------------------------------------------------

def test_show_on_missing_file_exits_zero_and_reports_not_yet_initialized(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "nonexistent"))
    rc = ic.main(["show"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "not yet initialized" in out.lower()


def test_show_on_corrupt_file_reports_corruption_and_exits_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = tmp_path / "identity.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ this is not valid json")

    rc = ic.main(["show"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "corrupt" in out.lower()


def test_show_on_valid_but_non_object_json_is_also_treated_as_corrupt(tmp_path, monkeypatch, capsys):
    """Valid JSON that isn't a JSON object (e.g. a bare list or string) is
    just as unreadable as an identity card as malformed JSON — same
    plain-report-and-exit-0 path, not a KeyError/AttributeError traceback
    from treating a list like a dict."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = tmp_path / "identity.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[1, 2, 3]")

    rc = ic.main(["show"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "corrupt" in out.lower()


def test_show_when_identity_path_is_a_directory_exits_zero_not_traceback(tmp_path, monkeypatch, capsys):
    """load() can fail with a bare OSError (IsADirectoryError here) that
    isn't IdentityCorrupt — a path.exists() check alone doesn't rule this
    out, since a directory 'exists' too. The corrupt-file handling in show/
    init/set must catch this class of failure as well, not just malformed
    JSON, to actually deliver on 'never a traceback'."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    (tmp_path / "identity.json").mkdir(parents=True)  # a directory, not a file

    rc = ic.main(["show"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "corrupt" in out.lower()


def test_show_on_fresh_identity_reports_name_as_explicit_null(tmp_path, monkeypatch, capsys):
    """The design point: name: null means *not yet christened*, an explicit
    value — and show must say so in words, not just leave the field blank."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    ic.main(["init"])
    capsys.readouterr()  # discard init's own output

    rc = ic.main(["show"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "not yet christened" in out.lower()


# ---------------------------------------------------------------------------
# show / init must never traceback — proven at the real process boundary,
# not just as a Python return value, mirroring test_hook_safety.py's
# "actually run it as a subprocess" style for the same class of claim.
# ---------------------------------------------------------------------------

def _run_module(args, env_extra, cwd=BACKEND_ROOT, timeout=15):
    env = {**os.environ, **env_extra}
    return subprocess.run(
        [sys.executable, "-m", "scripts.identity_card", *args],
        cwd=cwd, capture_output=True, text=True, env=env, timeout=timeout,
    )


def test_show_on_missing_file_exits_zero_as_a_real_subprocess(tmp_path):
    r = _run_module(["show"], {"SILL_STATE_DIR": str(tmp_path / "nope")})
    assert r.returncode == 0, r.stderr
    assert "not yet initialized" in r.stdout.lower()
    assert "Traceback" not in r.stderr


def test_show_on_corrupt_file_exits_zero_as_a_real_subprocess(tmp_path):
    tmp_path.joinpath("identity.json").write_text("{ not json")
    r = _run_module(["show"], {"SILL_STATE_DIR": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert "corrupt" in r.stdout.lower()
    assert "Traceback" not in r.stderr


# ---------------------------------------------------------------------------
# set — records name + charter_path + christened_at; refuses to clobber a
# corrupt file; works without a prior init; engine/scope/harnesses persist.
# ---------------------------------------------------------------------------

def test_set_name_and_charter_records_both_plus_christened_at(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    rc = ic.main(["set", "--name", "Ada", "--charter", "/path/to/charter.md"])
    assert rc == 0

    data = json.loads((tmp_path / "identity.json").read_text())
    assert data["name"] == "Ada"
    assert data["charter_path"] == "/path/to/charter.md"
    assert data["christened_at"]
    datetime.fromisoformat(data["christened_at"])


def test_set_without_prior_init_creates_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert not (tmp_path / "identity.json").exists()

    rc = ic.main(["set", "--name", "Ada"])
    assert rc == 0
    data = json.loads((tmp_path / "identity.json").read_text())
    assert data["name"] == "Ada"
    assert data["born_at"]


def test_christened_at_is_set_once_and_does_not_move_on_rename(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    ic.main(["set", "--name", "Ada"])
    first = json.loads((tmp_path / "identity.json").read_text())["christened_at"]

    ic.main(["set", "--name", "Beatrix"])
    second = json.loads((tmp_path / "identity.json").read_text())["christened_at"]
    assert first == second
    assert json.loads((tmp_path / "identity.json").read_text())["name"] == "Beatrix"


def test_set_on_corrupt_file_refuses_rather_than_silently_overwriting(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = tmp_path / "identity.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json at all")

    rc = ic.main(["set", "--name", "Ada"])
    assert rc != 0
    assert path.read_text() == "not json at all"  # nothing silently clobbered


def test_set_engine_scope_and_harnesses_persist(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    ic.main(["init"])
    rc = ic.main(["set", "--engine", "claude", "--scope", "project",
                  "--harnesses", "claude,codex"])
    assert rc == 0

    data = json.loads((tmp_path / "identity.json").read_text())
    assert data["engine"] == "claude"
    assert data["scope"] == "project"
    assert data["harnesses"] == ["claude", "codex"]
    assert data["name"] is None  # unrelated fields untouched


def test_set_with_no_fields_is_a_usage_error(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    rc = ic.main(["set"])
    assert rc != 0


# ---------------------------------------------------------------------------
# The file round-trips as valid JSON — not just parseable by our own reader,
# but by the stdlib json module directly, with the full field set present.
# ---------------------------------------------------------------------------

def test_file_round_trips_as_valid_json_with_full_field_set(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert ic.main(["init"]) == 0

    raw = (tmp_path / "identity.json").read_text()
    data = json.loads(raw)  # must not raise
    assert set(ic.FIELDS) <= set(data.keys())


# ---------------------------------------------------------------------------
# CLI wiring — `sill identity ...` reaches this module through sill_cli.py,
# not just a hand-typed stand-in. Mirrors test_adapter_conformance.py's
# "drive sill_cli.main() end to end" style for the notice subcommand.
# ---------------------------------------------------------------------------

def test_sill_cli_wires_identity_show(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    rc = sill_cli.main(["identity", "show"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "not yet initialized" in out.lower()


def test_sill_cli_wires_identity_init_and_set(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert sill_cli.main(["identity", "init"]) == 0
    capsys.readouterr()

    assert sill_cli.main(["identity", "set", "--name", "Ada",
                           "--charter", "/x/charter.md"]) == 0
    data = json.loads((tmp_path / "identity.json").read_text())
    assert data["name"] == "Ada"
    assert data["charter_path"] == "/x/charter.md"


# ---------------------------------------------------------------------------
# person — what the person this instance works with wants to be called.
# Recorded before there is a name (onboarding/first-reading.md), so it must
# never christen, and a card written before the field existed must go on
# loading exactly as it did.
# ---------------------------------------------------------------------------

# A card as v0.3.2 wrote it: no "person" key at all.
OLD_CARD = {
    "name": "Ada",
    "charter_path": "/notes/charter.md",
    "born_at": "2026-08-05T15:28:54.466425+00:00",
    "engine": "claude",
    "scope": "project",
    "harnesses": ["claude", "codex"],
    "christened_at": "2026-08-05T15:28:54.584770+00:00",
}


def write_card(directory, card):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "identity.json"
    path.write_text(card if isinstance(card, str) else json.dumps(card, indent=2) + "\n", encoding="utf-8")
    return path


def test_init_writes_person_as_null_and_person_is_a_field(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert ic.main(["init"]) == 0
    data = json.loads((tmp_path / "identity.json").read_text())
    assert "person" in ic.FIELDS and data["person"] is None and "person" in data
    assert list(data) == list(ic.FIELDS), "a new card holds every field, in the documented order"


def test_a_card_written_before_person_existed_loads_and_shows_as_it_did(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = write_card(tmp_path, OLD_CARD)
    before = path.read_text()

    assert ic.load(path) == OLD_CARD and ic.read_card(path) == OLD_CARD
    assert ic.main(["show"]) == 0
    out = capsys.readouterr().out
    assert "name:          Ada" in out and "christened_at: 2026-08-05T15:28:54.584770+00:00" in out
    assert "person:        null" in out and "corrupt" not in out
    assert ic.main(["init"]) == 0 and "already initialized" in capsys.readouterr().out
    assert path.read_text() == before, "reading an old card does not rewrite it"


def test_setting_a_field_on_an_old_card_keeps_every_key_it_had_and_one_it_does_not_know(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = write_card(tmp_path, dict(OLD_CARD, kept_by_a_later_version={"a": [1, 2]}))

    assert ic.main(["set", "--person", "Grace"]) == 0
    data = json.loads(path.read_text())
    assert data == dict(OLD_CARD, kept_by_a_later_version={"a": [1, 2]}, person="Grace")
    assert data["christened_at"] == OLD_CARD["christened_at"], "a christening is not moved by --person"

    assert ic.main(["set", "--engine", "codex"]) == 0
    assert json.loads(path.read_text())["person"] == "Grace"


def test_person_alone_creates_the_card_and_does_not_christen(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert ic.main(["set", "--person", "Grace"]) == 0
    assert "updated person at" in capsys.readouterr().out
    data = json.loads((tmp_path / "identity.json").read_text())
    assert data["person"] == "Grace" and data["name"] is None and data["christened_at"] is None
    assert data["born_at"]

    assert ic.main(["show"]) == 0
    out = capsys.readouterr().out
    assert "person:        Grace" in out and "not yet christened" in out

    assert ic.main(["set", "--name", "Ada"]) == 0
    data = json.loads((tmp_path / "identity.json").read_text())
    assert data["christened_at"] and data["person"] == "Grace", "the first --name christens, as before"


def test_person_is_stored_on_one_line_and_an_empty_one_clears_it(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert ic.main(["set", "--person", "  Grace \n Hopper  "]) == 0
    assert json.loads((tmp_path / "identity.json").read_text())["person"] == "Grace Hopper"
    assert ic.main(["set", "--person", "   "]) == 0
    assert json.loads((tmp_path / "identity.json").read_text())["person"] is None


def test_set_with_no_fields_names_person_among_the_flags(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert ic.main(["set"]) == 64
    assert "--name/--person/--charter" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stop:
        ic.main(["set", "--help"])
    assert stop.value.code == 0 and "--person" in capsys.readouterr().out


def test_sill_cli_wires_identity_set_person(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert sill_cli.main(["identity", "set", "--person", "Grace"]) == 0
    assert sill_cli.main(["identity", "show"]) == 0
    assert "person:        Grace" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# The charter path is kept whole. A session reads it in whatever project it
# was opened in, where a path relative to the christening's directory names
# nothing.
# ---------------------------------------------------------------------------

def test_a_relative_charter_path_is_stored_as_a_full_path_without_being_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "state"))
    where = tmp_path / "notes"
    where.mkdir()
    monkeypatch.chdir(where)
    assert ic.main(["set", "--charter", "charter.md"]) == 0
    stored = json.loads((tmp_path / "state/identity.json").read_text())["charter_path"]
    assert Path(stored).is_absolute() and Path(stored).name == "charter.md"
    assert Path(stored).parent.samefile(where) and not Path(stored).exists()

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert ic.main(["set", "--charter", "~/charter.md"]) == 0
    stored = json.loads((tmp_path / "state/identity.json").read_text())["charter_path"]
    assert stored == str(tmp_path / "home/charter.md")


def charter_stored(tmp_path, given):
    assert ic.main(["set", "--charter", given]) == 0
    return json.loads((tmp_path / "state/identity.json").read_text())["charter_path"]


def test_a_charter_path_is_stored_as_given_and_never_tidied(tmp_path, monkeypatch):
    """Taking `..` out by the words alone names another file wherever a folder before it is a link:
    the system follows the link first. A path stored tidied sent a session to someone else's charter."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "state"))
    base = tmp_path / "work"
    (base / "actual/notes").mkdir(parents=True)
    (base / "actual/charter.md").write_text("the intended charter\n")
    (base / "charter.md").write_text("a different charter\n")
    (base / "link").symlink_to(base / "actual/notes")

    given = f"{base}/link/../charter.md"
    assert Path(given).read_text() == "the intended charter\n"
    assert ic.main(["set", "--name", "Ada"]) == 0
    stored = charter_stored(tmp_path, given)
    assert stored == given, "an absolute path is stored exactly as it was given"
    assert Path(stored).read_text() == "the intended charter\n"
    assert ic.session_line().endswith(f" Your charter: {given}."), "and a session is handed the same words"

    for odd in (f"{base}//actual/./charter.md", f"{base}/actual/notes/", f"{base}/actual/../actual/charter.md"):
        assert charter_stored(tmp_path, odd) == odd

    monkeypatch.chdir(base)
    here = os.getcwd()
    assert charter_stored(tmp_path, "link/../charter.md") == f"{here}/link/../charter.md"
    assert Path(f"{here}/link/../charter.md").read_text() == "the intended charter\n"
    assert charter_stored(tmp_path, "./actual/charter.md") == f"{here}/./actual/charter.md"
    assert charter_stored(tmp_path, "charter.md") == f"{here}/charter.md"
    assert charter_stored(tmp_path, "") == "", "an empty path is still stored as it is"


def test_a_relative_charter_path_with_no_current_folder_is_kept_as_typed(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "state"))

    def gone():
        raise FileNotFoundError(errno.ENOENT, "No such file or directory")

    with monkeypatch.context() as patch:        # for the one command: the test runner asks for the folder too
        patch.setattr(ic.os, "getcwd", gone)
        assert ic.main(["set", "--charter", "charter.md"]) == 0
    assert json.loads((tmp_path / "state/identity.json").read_text())["charter_path"] == "charter.md"
    capsys.readouterr()
    assert ic.main(["show"]) == 0 and "stored without its folder" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Unreadable cards the three commands used to meet with a traceback, and the
# write the prompt hook can now be reading beside.
# ---------------------------------------------------------------------------

def test_a_card_that_is_not_utf8_is_corrupt_not_a_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = tmp_path / "identity.json"
    path.write_bytes(b"\xff\xfe\x00{")
    assert ic.main(["show"]) == 0
    assert "corrupt" in capsys.readouterr().out.lower()
    assert ic.main(["set", "--person", "Grace"]) != 0
    assert ic.main(["init"]) != 0
    assert path.read_bytes() == b"\xff\xfe\x00{"


def test_json_nested_past_the_parsers_depth_is_corrupt_not_a_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    write_card(tmp_path, "[" * 200_000)
    assert ic.main(["show"]) == 0
    assert "corrupt" in capsys.readouterr().out.lower()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a named pipe")
def test_a_pipe_where_the_card_should_be_is_reported_and_never_read(tmp_path, monkeypatch, capsys):
    """Reading a pipe nobody writes to would never return: the commands, and the prompt hook, would hang."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    os.mkfifo(tmp_path / "identity.json")
    assert ic.main(["show"]) == 0
    assert "not a regular file" in capsys.readouterr().out
    assert ic.main(["set", "--person", "Grace"]) != 0


def test_a_large_old_card_is_read_and_updated_as_it_always_was(tmp_path, monkeypatch, capsys):
    """No size is too large to read. A limit on reading locked a person out of a card the command
    itself had just written: indenting and escaping a card of half a megabyte doubles it."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = tmp_path / "identity.json"
    path.write_text(json.dumps({"name": "Ada", "extension": "\u862d" * 180_000}, ensure_ascii=False), encoding="utf-8")
    assert path.stat().st_size == 540_032
    assert ic.main(["set", "--person", "Grace"]) == 0
    assert path.stat().st_size > 1024 * 1024, "the card the command wrote is over a megabyte"
    capsys.readouterr()
    assert ic.main(["show"]) == 0
    out = capsys.readouterr().out
    assert "person:        Grace" in out and "corrupt" not in out
    assert ic.main(["set", "--person", ""]) == 0 and ic.main(["init"]) == 0
    assert json.loads(path.read_text())["extension"] == "\u862d" * 180_000, "and the key nobody knows is still whole"
    assert ic.session_line() == "[IDENTITY] You are Ada, a Sill instance."


def test_a_card_that_grows_past_a_megabyte_is_still_the_card(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    card = dict(OLD_CARD, filler="")
    card["filler"] = "x" * (1024 * 1024 - 6 - len(json.dumps(card, indent=2) + "\n"))
    path = write_card(tmp_path, card)
    assert path.stat().st_size == 1024 * 1024 - 6 and ic.session_identity()[1] == "shown"
    assert ic.main(["set", "--person", "Grace"]) == 0
    assert path.stat().st_size > 1024 * 1024
    assert ic.session_identity() == ("[IDENTITY] You are Ada, the Sill instance that works with Grace. "
                                     "Your charter: /notes/charter.md.", "shown")


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write anywhere")
def test_a_state_directory_that_cannot_be_written_is_said_plainly(tmp_path, monkeypatch, capsys):
    """What a sandboxed shell meets: the first-reading page has the instance itself run this command."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "locked"))
    (tmp_path / "locked").mkdir()
    (tmp_path / "locked").chmod(0o500)
    try:
        for argv in (["set", "--person", "Grace"], ["init"]):
            assert ic.main(argv) == 1
            err = capsys.readouterr().err
            assert "could not write" in err and "Nothing was changed" in err and "Traceback" not in err
        assert list((tmp_path / "locked").iterdir()) == []
    finally:
        (tmp_path / "locked").chmod(0o700)


# ---------------------------------------------------------------------------
# The card is written where it stands, as v0.3.2 wrote it: the same file,
# with the permissions it has, through a link if it is one. Who may write it
# is the system's to say.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", [0o640, 0o644, 0o600, 0o664])
def test_a_write_is_made_in_place_and_leaves_the_file_as_it_found_it(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = write_card(tmp_path, OLD_CARD)
    path.chmod(mode)
    os.link(path, tmp_path / "a-second-name.json")
    first = path.stat().st_ino
    assert ic.main(["set", "--person", "Grace"]) == 0
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["a-second-name.json", "identity.json"]
    assert path.stat().st_ino == first, "the same file, not a new one moved into its place"
    assert stat.S_IMODE(path.stat().st_mode) == mode, "with the permissions it had"
    assert json.loads((tmp_path / "a-second-name.json").read_text())["person"] == "Grace", \
        "so its other name shows the change too"


@pytest.mark.parametrize("umask, mode", [(0o022, 0o644), (0o077, 0o600), (0o027, 0o640)])
@pytest.mark.parametrize("argv", [["init"], ["set", "--person", "Grace"]], ids=["init", "set"])
def test_a_new_card_gets_the_permissions_the_umask_gives(tmp_path, monkeypatch, umask, mode, argv):
    """As v0.3.2 made it. Neither narrower nor wider than the person's own setting for new files."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "state"))
    old = os.umask(umask)
    try:
        assert ic.main(argv) == 0
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "state/identity.json").stat().st_mode) == mode


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write anything")
def test_a_card_marked_read_only_is_not_written(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = write_card(tmp_path, OLD_CARD)
    path.chmod(0o444)
    before = path.read_text()
    assert ic.main(["set", "--engine", "codex"]) == 1
    err = capsys.readouterr().err
    assert f"could not write {path} (Permission denied). Nothing was changed." in err and "Traceback" not in err
    assert path.read_text() == before and stat.S_IMODE(path.stat().st_mode) == 0o444
    assert [entry.name for entry in tmp_path.iterdir()] == ["identity.json"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write anywhere")
def test_a_writable_card_in_a_folder_that_may_not_be_written_is_still_updated(tmp_path, monkeypatch):
    """Updating a file needs leave to write the file, not its folder."""
    state = tmp_path / "state"
    monkeypatch.setenv("SILL_STATE_DIR", str(state))
    path = write_card(state, OLD_CARD)
    state.chmod(0o500)
    try:
        assert ic.main(["set", "--engine", "codex"]) == 0
        assert json.loads(path.read_text())["engine"] == "codex"
    finally:
        state.chmod(0o700)


def test_a_card_that_is_a_link_stays_a_link(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "state"))
    real = write_card(tmp_path / "kept-elsewhere", OLD_CARD)
    (tmp_path / "state").mkdir()
    (tmp_path / "state/identity.json").symlink_to(real)
    assert ic.main(["set", "--person", "Grace"]) == 0
    assert (tmp_path / "state/identity.json").is_symlink()
    assert json.loads(real.read_text())["person"] == "Grace"


@pytest.mark.parametrize("argv", [["init"], ["set", "--person", "Grace"]], ids=["init", "set"])
def test_a_link_to_nowhere_is_not_written_through_to_another_file(tmp_path, monkeypatch, capsys, argv):
    """The card is a link whose target cannot be reached: `missing` is not there. Read, that is no
    card. Written, it must stay no card. Working out by the words alone where the link "would"
    lead arrives at `other`, a file nobody named, and a write there destroyed it."""
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("SILL_STATE_DIR", str(state))
    (state / "other").write_text("keep these notes\n")
    (state / "identity.json").symlink_to("missing/../other")
    assert ic.read_card(state / "identity.json") is None
    assert ic.main(argv) == 1
    said = capsys.readouterr()
    assert said.out == "" and "could not write" in said.err and "Nothing was changed" in said.err
    assert "Traceback" not in said.err
    assert (state / "other").read_text() == "keep these notes\n"
    assert sorted(entry.name for entry in state.iterdir()) == ["identity.json", "other"]
    assert os.readlink(state / "identity.json") == "missing/../other"


def test_a_link_to_a_file_not_yet_made_is_written_through_as_before(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    (tmp_path / "kept-elsewhere").mkdir()
    monkeypatch.setenv("SILL_STATE_DIR", str(state))
    (state / "identity.json").symlink_to(tmp_path / "kept-elsewhere/card.json")
    assert ic.main(["set", "--person", "Grace"]) == 0
    assert (state / "identity.json").is_symlink()
    assert json.loads((tmp_path / "kept-elsewhere/card.json").read_text())["person"] == "Grace"


def test_a_write_the_disk_cut_short_is_not_said_to_have_changed_nothing(tmp_path, monkeypatch, capsys):
    """Written in place, a card is emptied before it is filled. Only a failure before that may say
    that nothing was changed."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = write_card(tmp_path, OLD_CARD)
    real = Path.open

    class Full:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.stream.close()

        def write(self, text):
            raise OSError(errno.ENOSPC, "No space left on device")

    def open_then_fail(self, mode="r", *args, **kwargs):
        stream = real(self, mode, *args, **kwargs)
        return Full(stream) if "w" in mode else stream

    monkeypatch.setattr(Path, "open", open_then_fail)
    assert ic.main(["set", "--person", "Grace"]) == 1
    err = capsys.readouterr().err
    assert f"the write to {path} was cut short (No space left on device)" in err
    assert "may now be empty or incomplete" in err and "Nothing was changed" not in err and "Traceback" not in err


# ---------------------------------------------------------------------------
# Where the card is. The prompt hook finds it with this same function, in the
# client's environment, so `set` and `init` say when a variable of this shell
# chose the place: a client without it reads whatever card is in its own.
# ---------------------------------------------------------------------------

def place_note(setting):
    return (f"identity: {setting} chose where this card is. A client that was not started with the same "
            f"{setting} will read a different card: see \"How a session learns who it is\" in docs/identity.md.")


@pytest.mark.parametrize("setting", ["SILL_STATE_DIR", "XDG_STATE_HOME", None])
def test_set_and_init_say_in_one_line_when_a_variable_of_this_shell_chose_the_cards_place(
        tmp_path, monkeypatch, capsys, setting):
    monkeypatch.delenv("SILL_STATE_DIR", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if setting:
        monkeypatch.setenv(setting, str(tmp_path / "chosen"))
    expected = {"SILL_STATE_DIR": tmp_path / "chosen/identity.json",
                "XDG_STATE_HOME": tmp_path / "chosen/sill/identity.json",
                None: tmp_path / "home/.local/state/sill/identity.json"}[setting]
    assert ic.identity_path() == expected
    said = []
    for argv in (["init"], ["set", "--person", "Grace"], ["init"]):     # a new card, a change, a card already there
        assert ic.main(argv) == 0
        said.append(capsys.readouterr().out.splitlines())
    assert expected.exists()
    assert said[0][0].startswith(f"identity: initialized at {expected} (born ")
    assert said[1][0] == f"identity: updated person at {expected}"
    assert said[2][0].startswith(f"identity: already initialized at {expected} (born ")
    for lines in said:
        assert lines[1:] == ([place_note(setting)] if setting else []), "one more line, or none"


@pytest.mark.parametrize("setting, value", [("XDG_STATE_HOME", ".local/state"), ("SILL_STATE_DIR", ".local/state/sill"),
                                            ("SILL_STATE_DIR", ".local/state/../state/sill")])
def test_nothing_is_said_when_the_variable_only_spells_out_the_usual_place(tmp_path, monkeypatch, capsys, setting, value):
    """A client without the variable then reads this same card, and saying otherwise would be false."""
    monkeypatch.delenv("SILL_STATE_DIR", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(setting, f"{home}/{value}")
    for argv in (["init"], ["set", "--person", "Grace"]):
        assert ic.main(argv) == 0
        assert len(capsys.readouterr().out.splitlines()) == 1
    assert json.loads((home / ".local/state/sill/identity.json").read_text())["person"] == "Grace"


def test_a_command_that_changes_nothing_says_nothing_of_the_place(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "chosen"))
    write_card(tmp_path / "chosen", "not json at all")
    for argv in (["init"], ["set", "--person", "Grace"], ["show"], ["set"]):
        ic.main(argv)
        said = capsys.readouterr()
        assert "chose where this card is" not in said.out + said.err


# ---------------------------------------------------------------------------
# `show` never raises on text it cannot encode. JSON can carry half a surrogate
# pair as an escape; the prompt hook will not print such a charter path and
# sends the session to this command instead.
# ---------------------------------------------------------------------------

LONE = '"/file\\ud800bad"'       # as it stands in the card's JSON


@pytest.mark.parametrize("field", ["name", "person", "charter_path", "engine", "scope", "born_at", "christened_at"])
def test_show_prints_what_will_not_encode_escaped_at_the_real_process_boundary(tmp_path, field):
    card = dict(OLD_CARD, person="Grace")
    text = json.dumps(card, indent=2).replace(json.dumps(card[field]), LONE, 1)
    tmp_path.joinpath("identity.json").write_text(text)
    assert json.loads(text)[field] == "/file\ud800bad"
    r = _run_module(["show"], {"SILL_STATE_DIR": str(tmp_path)})
    assert r.returncode == 0 and r.stderr == "", r.stderr
    lines = r.stdout.splitlines()
    assert len(lines) == 9, "every field is still printed"
    assert [line for line in lines if "ud800" in line] == [f"  {field + ':':<14} /file\\ud800bad"]


def test_the_command_the_hook_sends_a_session_to_can_be_run(tmp_path):
    tmp_path.joinpath("identity.json").write_text('{"name": "Ada", "charter_path": ' + LONE + '}')
    assert ic.session_line(tmp_path / "identity.json").endswith("cannot be printed here; run 'sill identity show'.")
    r = _run_module(["show"], {"SILL_STATE_DIR": str(tmp_path)})
    assert r.returncode == 0 and "  charter_path:  /file\\ud800bad" in r.stdout.splitlines() and r.stderr == ""


def test_show_on_a_terminal_that_is_not_utf8_prints_other_scripts_escaped(tmp_path):
    write_card(tmp_path, dict(OLD_CARD, name="\u0417\u044f\u0431\u043b\u0438\u043a", person="Mar\u00eda"))
    r = _run_module(["show"], {"SILL_STATE_DIR": str(tmp_path), "PYTHONIOENCODING": "ascii"})
    assert r.returncode == 0 and r.stderr == "", r.stderr
    assert "  name:          \\u0417\\u044f\\u0431\\u043b\\u0438\\u043a" in r.stdout.splitlines()
    assert "  person:        Mar\\xeda" in r.stdout.splitlines()
    plain = _run_module(["show"], {"SILL_STATE_DIR": str(tmp_path), "PYTHONIOENCODING": "utf-8"})
    assert "  name:          \u0417\u044f\u0431\u043b\u0438\u043a" in plain.stdout.splitlines(), "and as written where it can be"


def test_show_of_a_state_directory_whose_name_is_not_text_does_not_raise(tmp_path):
    """A path reaches Python with bytes that are no text as half surrogates, and `show` prints the path.
    Whether the system calls such a name missing or refuses it outright, the command says so and exits 0."""
    state = os.fsdecode(os.fsencode(str(tmp_path)) + b"/st\xffate")
    r = _run_module(["show"], {"SILL_STATE_DIR": state})
    assert r.returncode == 0 and r.stderr == "", r.stderr
    assert r.stdout.startswith("identity: ") and "st\\udcffate" in r.stdout


# ---------------------------------------------------------------------------
# A card christened before `set` stored full paths holds "charter.md". `show`
# says so on a line of its own, in the words the prompt hook gives a session
# in place of the path.
# ---------------------------------------------------------------------------

NO_FOLDER = "identity: charter_path is stored without its folder; 'sill identity set --charter <full path>' mends it."


def test_show_says_when_the_charter_path_has_no_folder_and_stops_once_it_is_mended(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = write_card(tmp_path, dict(OLD_CARD, charter_path="charter.md"))
    before = path.read_text()
    assert ic.main(["show"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"identity: {path}", "the first line is still the card's place"
    assert "  charter_path:  charter.md" in lines, "the field is shown as it is stored"
    assert lines[-1] == NO_FOLDER and lines.count(NO_FOLDER) == 1 and len(lines) == 10
    assert path.read_text() == before, "show mends nothing by itself"

    assert ic.main(["set", "--charter", "/notes/charter.md"]) == 0
    capsys.readouterr()
    assert ic.main(["show"]) == 0
    assert "without its folder" not in capsys.readouterr().out


@pytest.mark.parametrize("charter", ["notes/charter.md", "./charter.md", "~/notes/charter.md"])
def test_show_says_it_of_any_charter_path_that_is_not_a_full_one(tmp_path, monkeypatch, capsys, charter):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    write_card(tmp_path, dict(OLD_CARD, charter_path=charter))
    assert ic.main(["show"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == NO_FOLDER


@pytest.mark.parametrize("charter", [None, "", "   ", "/notes/charter.md", 5])
def test_show_adds_no_line_for_a_full_charter_path_or_for_none(tmp_path, monkeypatch, capsys, charter):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    write_card(tmp_path, dict(OLD_CARD, charter_path=charter))
    assert ic.main(["show"]) == 0
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 9 and "without its folder" not in out


# ---------------------------------------------------------------------------
# A card, or a folder above it, that this account may not read. That says
# nothing about what the card holds: it is not "corrupt", and nobody is told
# to remove a card that may be perfectly sound.
# ---------------------------------------------------------------------------

def _said_by_each_command(capsys):
    """What show, init and set say of the card where SILL_STATE_DIR points, and that none of them crashed."""
    assert ic.main(["show"]) == 0
    shown = capsys.readouterr()
    assert shown.err == ""
    refused = []
    for argv in (["init"], ["set", "--person", "Grace"], ["set", "--name", "Ada", "--charter", "/notes/charter.md"]):
        assert ic.main(argv) == 1, argv
        said = capsys.readouterr()
        assert said.out == ""
        refused.append(said.err)
    return shown.out, refused


@pytest.mark.skipif(os.geteuid() == 0, reason="root may open anything")
@pytest.mark.parametrize("holds_a_card", [True, False])
def test_a_folder_that_may_not_be_opened_is_not_called_a_corrupt_card(tmp_path, monkeypatch, capsys, holds_a_card):
    state = tmp_path / "locked"
    state.mkdir()
    if holds_a_card:
        write_card(state, OLD_CARD)
    monkeypatch.setenv("SILL_STATE_DIR", str(state))
    state.chmod(0)
    try:
        shown, refused = _said_by_each_command(capsys)
    finally:
        state.chmod(0o700)
    said = (f"identity: could not read the folder {state} (Permission denied), "
            f"so it is not known whether there is a card at {state / 'identity.json'}.")
    assert shown == said + "\n"
    assert refused == [said + " Nothing was changed.\n"] * 3
    for text in (shown, *refused):
        assert not any(word in text for word in ("corrupt", "exists", "remove", "Traceback"))
    if holds_a_card:
        assert json.loads((state / "identity.json").read_text()) == OLD_CARD
    else:
        assert list(state.iterdir()) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read anything")
def test_a_card_that_may_not_be_read_is_not_called_corrupt_and_is_not_replaced(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = write_card(tmp_path, OLD_CARD)
    path.chmod(0)
    try:
        shown, refused = _said_by_each_command(capsys)
    finally:
        path.chmod(0o600)
    said = f"identity: could not read the card at {path} (Permission denied), so it is not known what it holds."
    assert shown == said + "\n"
    assert refused == [said + " Nothing was changed.\n"] * 3
    for text in (shown, *refused):
        assert not any(word in text for word in ("corrupt", "exists", "remove", "Traceback"))
    assert json.loads(path.read_text()) == OLD_CARD, "a good card that could not be read is still there, whole"
    assert [entry.name for entry in tmp_path.iterdir()] == ["identity.json"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root may open anything")
def test_the_folder_named_is_the_one_that_would_not_open(tmp_path, monkeypatch, capsys):
    outer, state = tmp_path / "outer", tmp_path / "outer/inner/state"
    state.mkdir(parents=True)
    monkeypatch.setenv("SILL_STATE_DIR", str(state))
    outer.chmod(0)
    try:
        assert ic.main(["show"]) == 0
        out = capsys.readouterr().out
        with pytest.raises(ic.IdentityUnreadable) as stopped:
            ic.read_card(state / "identity.json")
    finally:
        outer.chmod(0o700)
    assert out.startswith(f"identity: could not read the folder {outer} (Permission denied), so ")
    assert str(stopped.value) == "Permission denied", "the system's own reason, which is what the prompt hook's line gives"
    assert isinstance(stopped.value, ic.IdentityCorrupt), "one except clause still covers every card that cannot be used"


def test_what_is_there_and_is_not_a_card_is_still_called_corrupt(tmp_path, monkeypatch, capsys):
    """Only a refusal to read is set apart. A directory where the card should be, or text that is not JSON, is
    something wrong with what is there, and fixing or removing it is the right advice."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = write_card(tmp_path, "{ not json")
    with pytest.raises(ic.IdentityCorrupt) as stopped:
        ic.read_card(path)
    assert not isinstance(stopped.value, ic.IdentityUnreadable)
    assert ic.main(["show"]) == 0
    assert "exists but is corrupt" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# An empty or blank --name. It used to be stored and to stamp christened_at;
# the prompt hook, which takes a blank name for none, then said of a
# christened card that it had no name yet.
# ---------------------------------------------------------------------------

BLANK = ["", "   ", "\t\n", "\x00", "\u2028 \u00a0"]


@pytest.mark.parametrize("name", BLANK, ids=[repr(name) for name in BLANK])
def test_an_empty_or_blank_name_is_refused_in_plain_words_and_christens_nothing(tmp_path, monkeypatch, capsys, name):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = tmp_path / "identity.json"
    for argv in (["set", "--name", name],
                 ["set", "--name", name, "--person", "Grace", "--charter", "/notes/charter.md", "--engine", "claude"]):
        assert ic.main(argv) == 64
        said = capsys.readouterr()
        assert said.out == "" and said.err.splitlines() == [
            "identity: a name cannot be empty or blank. Nothing was changed: "
            "an instance is christened by the first name it is given."]
        assert not path.exists(), "no card is made, and nothing given beside the name is written"

    assert ic.main(["set", "--person", "Grace"]) == 0
    before = path.read_text()
    assert ic.main(["set", "--name", name]) == 64
    assert path.read_text() == before and json.loads(before)["christened_at"] is None
    assert ic.session_line() == "[IDENTITY] You are the Sill instance that works with Grace. You have no name yet."
    assert ic.main(["show"]) == 0 and "not yet christened" in capsys.readouterr().out, "the card and the line agree"


@pytest.mark.parametrize("name", BLANK, ids=[repr(name) for name in BLANK])
def test_a_blank_name_does_not_take_a_christened_instances_name_away(tmp_path, monkeypatch, name):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    path = write_card(tmp_path, OLD_CARD)
    before = path.read_text()
    assert ic.main(["set", "--name", name]) == 64
    assert path.read_text() == before


def test_a_blank_name_is_refused_before_the_card_is_looked_at(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    write_card(tmp_path, "not json at all")
    assert ic.main(["set", "--name", " "]) == 64
    assert "corrupt" not in capsys.readouterr().err


def test_a_blank_name_is_refused_at_the_real_process_boundary(tmp_path):
    r = _run_module(["set", "--name", "", "--person", "Grace"], {"SILL_STATE_DIR": str(tmp_path)})
    assert r.returncode == 64 and "a name cannot be empty or blank" in r.stderr and "Traceback" not in r.stderr
    assert list(tmp_path.iterdir()) == []


def test_a_name_with_something_in_it_still_christens(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    assert ic.main(["set", "--name", " Ada "]) == 0
    data = json.loads((tmp_path / "identity.json").read_text())
    assert data["name"] == " Ada " and data["christened_at"], "stored as given, as before"
    assert ic.session_line() == "[IDENTITY] You are Ada, a Sill instance."


# ---------------------------------------------------------------------------
# A card json.loads refuses with a plain ValueError. Python will not read a
# whole number of more than 4,300 digits, and says so with an error that is
# not a JSONDecodeError: it got past load(), and all three commands ended in
# a traceback.
# ---------------------------------------------------------------------------

DIGITS = sys.get_int_max_str_digits() if hasattr(sys, "get_int_max_str_digits") else 0


@pytest.mark.skipif(not DIGITS, reason="this Python reads a whole number of any length")
def test_a_number_too_long_for_python_makes_a_corrupt_card_like_any_other(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path))
    text = '{"name": "Ada", "lucky": ' + "7" * (DIGITS + 1) + "}"
    path = write_card(tmp_path, text)
    with pytest.raises(ic.IdentityCorrupt, match="invalid JSON"):
        ic.load(path)
    with pytest.raises(ic.IdentityCorrupt):
        ic.read_card(path)

    assert ic.main(["show"]) == 0
    out = capsys.readouterr().out
    assert "exists but is corrupt (invalid JSON (Exceeds the limit" in out
    assert "sys." not in out, "Python's advice about a setting of its own is left off"
    assert ic.main(["init"]) == 1 and "refusing to overwrite" in capsys.readouterr().err
    assert ic.main(["set", "--person", "Grace"]) == 1 and "refusing to set" in capsys.readouterr().err
    assert path.read_text() == text

    for argv, code in ((["show"], 0), (["init"], 1), (["set", "--person", "Grace"], 1)):
        r = _run_module(argv, {"SILL_STATE_DIR": str(tmp_path)})
        assert r.returncode == code, (argv, r.stderr)
        assert "Traceback" not in r.stderr and "ValueError" not in r.stderr, r.stderr

    write_card(tmp_path, '{"name": "Ada", "lucky": ' + "7" * DIGITS + "}")
    assert ic.main(["show"]) == 0 and "name:          Ada" in capsys.readouterr().out, "a number Python can read is no fault"
