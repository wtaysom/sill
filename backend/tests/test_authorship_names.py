"""The two authorship checks take their names from the identity card and ship none.

attribution-check.py (before a memory is stored) and the authorship-attribution
rule that response-patterns.py loads (after a reply) both flag "<name> said" for
two particular names: the instance's and its person's. Those used to be written
into the files, as the names of the household where the checks were first made.
In anyone else's home the first never fired and the second fired on ordinary
sentences about someone who happened to share the name.

Now a pattern says {instance} or {person} where a name goes, and the names are
read from the identity card when the check runs, through the reader the prompt
hook and `sill identity` use (plugin/hooks/_identity.py). These tests run each
check with a card that has both names, one, neither, with no card at all, with
cards that cannot be read, and with names made of characters that mean
something in a regular expression.

Every name and sentence here is invented.
"""
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import identity_card as ic

ROOT = Path(__file__).resolve().parents[2]
HOOKS = ROOT / "plugin" / "hooks"
RULE = ROOT / "plugin" / "response-patterns" / "authorship-attribution.md"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HOOKS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


identity = load("_identity_under_test", "_identity.py")
ac = load("attribution_check_under_test", "attribution-check.py")
rp = load("response_patterns_under_test", "response-patterns.py")

# What each check is asked to read: a claim about the instance, two about its person, one about nobody.
INSTANCE_CLAIM = "Wren concluded that the flower rota was complete."
PERSON_CLAIM = "Hester mentioned the vestry key on Tuesday."
QUOTED_CLAIM = "The parish minutes quoted Hester on the vestry key."
NOBODY_CLAIM = "You wrote the list and I concluded it holds up."
EVERYTHING = " ".join((INSTANCE_CLAIM, PERSON_CLAIM, QUOTED_CLAIM, NOBODY_CLAIM))

INSTANCE = ("instance-attribution", "Wren concluded")
PERSON = ("person-attribution", "Hester mentioned")
QUOTED = ("quoted-person", "quoted Hester")
NOBODY = [("you-wrote", "You wrote"), ("I-concluded", "I concluded")]

# Python refuses a whole number of more digits than this with a plain ValueError.
DIGITS = sys.get_int_max_str_digits() if hasattr(sys, "get_int_max_str_digits") else 0

# (what stands where the card should be, or None for nothing at all; the name and the person a check may use)
CARDS = [
    pytest.param(dict(name="Wren", person="Hester"), ("Wren", "Hester"), id="both-names"),
    pytest.param(dict(name="Wren", person=None), ("Wren", ""), id="the-instance-only"),
    pytest.param(dict(name="Wren"), ("Wren", ""), id="a-card-from-before-person-existed"),
    pytest.param(dict(name=None, person="Hester"), ("", "Hester"), id="the-person-only"),
    pytest.param(dict(name=None, person=None), ("", ""), id="neither-name"),
    pytest.param(dict(name="  ", person=""), ("", ""), id="blank-names"),
    pytest.param(None, ("", ""), id="no-card-at-all"),
    pytest.param("{ this is not json", ("", ""), id="unreadable-not-json"),
    pytest.param("[1, 2, 3]", ("", ""), id="unreadable-a-list"),
    pytest.param(json.dumps({"name": "Wren", "person": ["Hester"]}), ("", ""), id="unreadable-a-list-for-a-person"),
    pytest.param(json.dumps({"name": 5, "person": "Hester"}), ("", ""), id="unreadable-a-number-for-a-name"),
    pytest.param('{"name": "Wren", "person": "Hester", "lucky": ' + "7" * (DIGITS + 1) + "}", ("", ""),
                 marks=pytest.mark.skipif(not DIGITS, reason="this Python reads a whole number of any length"),
                 id="unreadable-a-number-too-long-for-python"),
]


def write_card(directory, card):
    """A card as `sill identity` leaves it, any text standing where one should be, or no file at all."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "identity.json"
    if card is not None:
        path.write_text(card if isinstance(card, str) else json.dumps(card, indent=2) + "\n", encoding="utf-8")
    return path


def expected_claims(name, person):
    """What attribution-check should flag in EVERYTHING, in the order of its patterns."""
    return ([INSTANCE] if name else []) + ([PERSON] if person else []) + NOBODY + ([QUOTED] if person else [])


@pytest.fixture(autouse=True)
def the_shipped_rules_and_a_log_of_the_tests_own(monkeypatch, tmp_path):
    """The two hook modules loaded above keep where they log and where the rules are from the
    moment they were imported. Point both at this test: the shipped rules, and no log in /tmp."""
    monkeypatch.setattr(rp, "PATTERNS_DIR", RULE.parent)
    monkeypatch.setattr(rp, "LOG_FILE", tmp_path / "in-process-log" / "response-patterns.log")
    monkeypatch.setattr(ac, "LOG_FILE", tmp_path / "in-process-log" / "attribution-check.log")


# --- the hooks as processes ----------------------------------------------------------------------

def run_hook(hook, payload, state_dir, tmp_path, *, hooks_dir=HOOKS, settings=None):
    """A hook as a client starts it. Its logs go under tmp_path, never to the default /tmp."""
    env = {name: value for name, value in os.environ.items()
           if not name.startswith(("SILL_", "CLAUDE_", "XDG_STATE"))}
    env.update(SILL_STATE_DIR=str(state_dir), SILL_LOG_DIR=str(tmp_path / "log"), SILL_INSIGHT_DETECT="0")
    env.update(settings or {})
    result = subprocess.run([sys.executable, str(hooks_dir / hook)], input=json.dumps(payload), capture_output=True,
                            text=True, env=env, cwd=str(tmp_path), timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stderr == "", result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


def stored(content, state_dir, tmp_path, **kwargs):
    """[(label, matched text)] that attribution-check flags in a memory about to be stored."""
    payload = {"hook_event_name": "PreToolUse", "tool_name": "mcp__sill__remember", "tool_input": {"content": content}}
    out = run_hook("attribution-check.py", payload, state_dir, tmp_path, **kwargs)
    if out is None:
        return []
    claims = re.findall(r'^- \[([^\]]+)\] "(.*?)" — …', out["hookSpecificOutput"]["additionalContext"], re.M | re.S)
    assert out["systemMessage"] == f"[attribution-check] {len(claims)} attribution claim(s)"
    return claims


def replied(text, state_dir, tmp_path, **kwargs):
    """The text the authorship-attribution rule matched in a reply, or None. The rule reports its first match."""
    out = run_hook("response-patterns.py", {"hook_event_name": "Stop", "last_assistant_message": text},
                   state_dir, tmp_path, **kwargs)
    if out is None:
        return None
    found = re.findall(r'authorship-attribution: "(.*?)"(?: \||$)', out["systemMessage"], re.S)
    assert len(found) <= 1
    return found[0] if found else None


# --- the same two questions asked in this process (the card is where SILL_STATE_DIR points) -------

def stored_here(content):
    return [(label, matched) for label, matched, _ in ac.check_authorship(content)]


def replied_here(text):
    found = [match["matched"] for match in rp.check_patterns(text, rp.load_patterns())
             if match["name"] == "authorship-attribution"]
    assert len(found) <= 1
    return found[0] if found else None


@pytest.mark.parametrize("card, names", CARDS)
def test_the_reader_gives_the_names_the_card_has_and_none_it_cannot_read(tmp_path, monkeypatch, card, names):
    write_card(tmp_path / "state", card)
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "state"))
    assert identity.names() == names == ic.session_names()


@pytest.mark.parametrize("card, names", CARDS)
def test_attribution_check_flags_the_cards_names_and_no_others(tmp_path, card, names):
    write_card(tmp_path / "state", card)
    assert stored(EVERYTHING, tmp_path / "state", tmp_path) == expected_claims(*names)


@pytest.mark.parametrize("card, names", CARDS)
def test_the_reply_rule_flags_the_cards_names_and_no_others(tmp_path, card, names):
    state = write_card(tmp_path / "state", card).parent
    name, person = names
    assert replied(INSTANCE_CLAIM, state, tmp_path) == ("wren concluded" if name else None)
    assert replied(PERSON_CLAIM, state, tmp_path) == ("hester mentioned" if person else None)
    assert replied(QUOTED_CLAIM, state, tmp_path) == ("quoted hester" if person else None)
    assert replied(NOBODY_CLAIM, state, tmp_path) == "you wrote", "a pattern that names nobody runs whatever the card is"


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read anything")
@pytest.mark.parametrize("locked", ["the card", "its folder"])
def test_a_card_this_account_may_not_read_gives_no_names_and_fails_nothing(tmp_path, locked):
    state = tmp_path / "state"
    card = write_card(state, dict(name="Wren", person="Hester"))
    target = card if locked == "the card" else state
    target.chmod(0)
    try:
        assert stored(EVERYTHING, state, tmp_path) == NOBODY
        assert replied(INSTANCE_CLAIM, state, tmp_path) is None
        assert replied(NOBODY_CLAIM, state, tmp_path) == "you wrote"
    finally:
        target.chmod(0o700)
    assert stored(EVERYTHING, state, tmp_path) == expected_claims("Wren", "Hester"), "readable again, the names are back"


def test_the_names_are_read_each_time_a_check_runs(tmp_path):
    """Not when the hook was installed: the christening may come weeks after."""
    state = tmp_path / "state"
    assert stored(EVERYTHING, state, tmp_path) == NOBODY
    write_card(state, dict(name=None, person="Hester"))
    assert stored(EVERYTHING, state, tmp_path) == expected_claims("", "Hester")
    write_card(state, dict(name="Wren", person="Hester"))
    assert stored(EVERYTHING, state, tmp_path) == expected_claims("Wren", "Hester")
    assert replied(INSTANCE_CLAIM, state, tmp_path) == "wren concluded"
    write_card(state, dict(name="Linnet", person="Hester"))           # renamed
    assert stored(EVERYTHING, state, tmp_path) == expected_claims("", "Hester")
    assert replied(INSTANCE_CLAIM, state, tmp_path) is None
    assert replied("Linnet stated the rota was complete.", state, tmp_path) == "linnet stated"


def test_the_checks_find_the_card_the_command_wrote(tmp_path):
    """One way of finding the card: `sill identity set` in one process, each check in another, one setting."""
    env = {name: value for name, value in os.environ.items() if not name.startswith(("SILL_", "XDG_STATE"))}
    env.update(SILL_STATE_DIR=str(tmp_path / "state"), PYTHONPATH=str(ROOT / "backend"))
    made = subprocess.run([sys.executable, "-m", "sill_cli", "identity", "set", "--name", "Wren", "--person", "Hester"],
                          capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=30)
    assert made.returncode == 0, made.stderr
    assert stored(EVERYTHING, tmp_path / "state", tmp_path) == expected_claims("Wren", "Hester")
    assert replied(PERSON_CLAIM, tmp_path / "state", tmp_path) == "hester mentioned"
    assert stored(EVERYTHING, tmp_path / "another-state", tmp_path) == NOBODY


def test_the_checks_and_the_prompt_hook_have_one_reader_and_one_place_to_look(tmp_path, monkeypatch, prompt_hook):
    """The prompt hook's [IDENTITY] line and the two checks' names: the same module, the same identity_path()."""
    assert prompt_hook.head().identity_card is ic
    card = write_card(tmp_path / "wherever-the-reader-says", dict(name="Wren", person="Hester"))
    monkeypatch.setattr(ic, "identity_path", lambda: card)
    assert ic.session_line() == "[IDENTITY] You are Wren, the Sill instance that works with Hester."
    assert identity.names() == ("Wren", "Hester")
    assert stored_here(EVERYTHING) == expected_claims("Wren", "Hester")
    assert replied_here(PERSON_CLAIM) == "hester mentioned"


SHELL_CONTENT = "Hester said the rota was complete and you wrote it down."


@pytest.mark.parametrize("payload", [
    {"tool_name": "Bash", "tool_input": {"command": f'sill.py notice "{SHELL_CONTENT}"'}},
    {"tool_name": "exec_command", "turn_id": "t1",
     "tool_input": {"cmd": f'sill.py notice "{SHELL_CONTENT}"', "workdir": "/tmp"}},
    {"tool_name": "shell", "turn_id": "t1",
     "tool_input": {"command": ["bash", "-lc", f'sill.py notice "{SHELL_CONTENT}"']}},
], ids=["claude-bash", "codex-exec_command", "codex-shell"])
def test_the_cards_names_are_flagged_alike_on_both_harnesses(tmp_path, payload):
    state = write_card(tmp_path / "state", dict(name="Wren", person="Hester")).parent
    out = run_hook("attribution-check.py", payload, state, tmp_path)
    assert out["systemMessage"] == "[attribution-check] 2 attribution claim(s)"
    context = out["hookSpecificOutput"]["additionalContext"]
    assert '[person-attribution] "Hester said"' in context and '[you-wrote] "you wrote"' in context
    assert run_hook("attribution-check.py", payload, tmp_path / "nobody", tmp_path)["systemMessage"] == \
        "[attribution-check] 1 attribution claim(s)"


# --- a name is literal text -----------------------------------------------------------------------

# Each means something in a regular expression, and as a name means only itself.
ODD_NAMES = ["Wr.n", "W(ren", "Wren)", "(Wren)", "W[ren", "W[a-z]en", "Wren+", "Wren*", "Wren?", "W|ren", "W\\ren",
             "W\\w+n", "^Wren$", "{Wren}", "Wren{2}", "W{1,3}", "{person}", "{instance}", "{matched}", "Wren #2",
             "W-ren", "Wren & Co.", "$Wren", "Wren\\", "(?i)wren", "Wren\\b", ".*", "W", "\\"]


PLAIN = "Wren said the rota was complete, and Wrrren said so too."


@pytest.mark.parametrize("odd", ODD_NAMES)
def test_a_name_with_regular_expression_characters_is_looked_for_as_written(tmp_path, monkeypatch, odd):
    said, quoted = f"It is true that {odd} said the rota was complete.", f"The parish minutes quoted {odd}. That is all."
    for role, card in (("instance-attribution", dict(name=odd, person="Hester")),
                       ("person-attribution", dict(name="Linnet", person=odd))):
        monkeypatch.setenv("SILL_STATE_DIR", str(write_card(tmp_path / role, card).parent))
        assert stored_here(said) == [(role, f"{odd} said")]
        assert replied_here(said) == f"{odd.lower()} said"
        assert stored_here(PLAIN) == [] and replied_here(PLAIN) is None, f"{odd!r} was read as a pattern, not as a name"
    assert stored_here(quoted) == [("quoted-person", f"quoted {odd}")]
    assert replied_here(quoted) == f"quoted {odd.lower()}"


@pytest.mark.parametrize("odd", ["Wr.n", "(Wren)", "W[a-z]en", "W\\w+n", "{person}", ".*", "\\"])
def test_the_same_holds_for_the_hooks_as_processes(tmp_path, odd):
    """Through the payload on stdin and the JSON each hook prints, where a backslash or a brace has more ways to go wrong."""
    said = f"It is true that {odd} said the rota was complete."
    as_instance = write_card(tmp_path / "instance", dict(name=odd, person="Hester")).parent
    assert stored(said, as_instance, tmp_path) == [("instance-attribution", f"{odd} said")]
    assert replied(said, as_instance, tmp_path) == f"{odd.lower()} said"
    assert stored(PLAIN, as_instance, tmp_path) == [] and replied(PLAIN, as_instance, tmp_path) is None
    as_person = write_card(tmp_path / "person", dict(name="Linnet", person=odd)).parent
    assert stored(f"The parish minutes quoted {odd}. {said}", as_person, tmp_path) == [
        ("person-attribution", f"{odd} said"), ("quoted-person", f"quoted {odd}")]


@pytest.mark.parametrize("odd", ODD_NAMES)
def test_literal_matches_the_name_and_only_the_name(odd):
    pattern = re.compile(identity.literal(odd))
    assert pattern.fullmatch(odd)
    assert not pattern.fullmatch("Wren") and not pattern.fullmatch(odd + odd) and not pattern.fullmatch("")
    assert identity.fill("said {instance} to {person}", odd, odd) == f"said (?:{identity.literal(odd)}) to (?:{identity.literal(odd)})"
    assert re.fullmatch(identity.fill("said {instance} to {person}", odd, odd), f"said {odd} to {odd}")


def test_a_name_of_several_words_matches_across_any_white_space_and_not_in_part(tmp_path):
    state = write_card(tmp_path / "state", dict(name="Wren of the Vestry", person="Hester Quill")).parent
    assert identity.literal("Hester  Quill") == r"Hester\s+Quill"
    for said in ("Hester Quill said so, as the rota shows.", "Hester  Quill said so, as the rota shows.",
                 "Hester\nQuill said so, as the rota shows.", "hester quill SAID so, as the rota shows."):
        matched = said[:said.index(" so,")]
        assert stored(said, state, tmp_path) == [("person-attribution", matched)]
        assert replied(said, state, tmp_path) == matched.lower()
    assert stored("Hester said so, and Quill said so, as the rota shows.", state, tmp_path) == []
    assert replied("Hester said so, and Quill said so, as the rota shows.", state, tmp_path) is None
    assert replied("Wren of the\nVestry wrote the rota out.", state, tmp_path) == "wren of the\nvestry wrote"
    assert stored("Wren wrote the rota out, and the Vestry wrote back.", state, tmp_path) == []


def test_a_name_is_not_found_inside_another_word(tmp_path):
    state = write_card(tmp_path / "state", dict(name="Wren", person="Art")).parent
    inside = "Wrenfield said so. McWren said so. The Art-said rumour. Bart said so. Arthur noted it. She quoted Arthur."
    assert stored(inside, state, tmp_path) == []
    assert replied(inside, state, tmp_path) is None
    edges = '"Wren said so," and (Art noted it); then: quoted Art.'
    assert stored(edges, state, tmp_path) == [("instance-attribution", "Wren said"), ("person-attribution", "Art noted"),
                                              ("quoted-person", "quoted Art")]


def test_a_name_in_another_script_is_found_in_either_case(tmp_path):
    state = write_card(tmp_path / "state", dict(name="Зяблик", person="María José")).parent
    assert stored("Зяблик wrote it down, and María José asked why.", state, tmp_path) == [
        ("instance-attribution", "Зяблик wrote"), ("person-attribution", "María José asked")]
    assert replied("ЗЯБЛИК wrote it down for the rota.", state, tmp_path) == "зяблик wrote"
    assert replied("MARÍA JOSÉ asked why, for the rota.", state, tmp_path) == "maría josé asked"
    # Lower-casing this capital gives two characters. The reply is searched in lower case, so the name is lowered too.
    dotted = write_card(tmp_path / "dotted", dict(name="İpek", person="Hester")).parent
    assert stored("İpek wrote the rota out in full.", dotted, tmp_path) == [("instance-attribution", "İpek wrote")]
    assert replied("İpek wrote the rota out in full.", dotted, tmp_path) == "İpek wrote".lower()


def test_the_names_a_check_uses_are_the_ones_the_session_was_told(tmp_path):
    """Cleaned and cut as the [IDENTITY] line cleans and cuts them, since that is the name a reply will use."""
    state = write_card(tmp_path / "state", dict(name="  Wren\n", person="Hester\tQuill " + "x" * 200)).parent
    assert ic.session_line(state / "identity.json").startswith("[IDENTITY] You are Wren, the Sill instance that works with Hester Quill x")
    assert stored("Wren said so, as the flower rota shows.", state, tmp_path) == [("instance-attribution", "Wren said")]
    cut = "Hester Quill " + "x" * 67
    assert len(cut) == ic.NAME_CAP
    assert stored(f"{cut} said so, as the rota shows.", state, tmp_path) == [("person-attribution", f"{cut} said")]


# --- every verb, for the one it belongs to ---------------------------------------------------------

INSTANCE_VERBS = ["wrote", "said", "claimed", "concluded", "authored", "stated", "observed"]
PERSON_VERBS = ["wrote", "said", "claimed", "concluded", "authored", "stated", "mentioned", "noted", "asked"]


def verbs_of(pattern):
    """The verbs a "<name> said" pattern lists, in the order it lists them."""
    return re.search(r"\\s\+\(([a-z|]+)\)", pattern).group(1).split("|")


def test_the_two_checks_list_the_same_verbs_for_the_instance_and_for_its_person():
    for patterns in ([pattern for pattern, _ in ac.F2_PATTERNS], shipped_rule()[0]["patterns"]):
        instance, = [pattern for pattern in patterns if pattern.startswith(r"(?<!\w){instance}")]
        person, = [pattern for pattern in patterns if pattern.startswith(r"(?<!\w){person}")]
        assert verbs_of(instance) == INSTANCE_VERBS and verbs_of(person) == PERSON_VERBS


@pytest.mark.parametrize("verb", sorted(set(INSTANCE_VERBS) | set(PERSON_VERBS)))
def test_each_verb_is_flagged_for_the_one_it_belongs_to_and_not_for_the_other(tmp_path, monkeypatch, verb):
    """One sentence for each verb of each pattern, through both checks. A verb taken out of either
    list used to go unnoticed: the other tests use three of the sixteen."""
    monkeypatch.setenv("SILL_STATE_DIR", str(write_card(tmp_path / "state", dict(name="Wren", person="Hester")).parent))
    for who, label, verbs in (("Wren", "instance-attribution", INSTANCE_VERBS),
                              ("Hester", "person-attribution", PERSON_VERBS)):
        said = f"It is on record that {who} {verb} the rota was complete."
        assert stored_here(said) == ([(label, f"{who} {verb}")] if verb in verbs else []), (who, verb)
        assert replied_here(said) == (f"{who.lower()} {verb}" if verb in verbs else None), (who, verb)


@pytest.mark.parametrize("who, verb", [("Wren", "observed"), ("Hester", "mentioned"), ("Hester", "noted"), ("Hester", "asked")])
def test_the_verbs_only_one_of_the_two_has_are_flagged_by_the_hooks_as_processes(tmp_path, who, verb):
    state = write_card(tmp_path / "state", dict(name="Wren", person="Hester")).parent
    said = f"It is on record that {who} {verb} the rota was complete."
    label = "instance-attribution" if who == "Wren" else "person-attribution"
    assert stored(said, state, tmp_path) == [(label, f"{who} {verb}")]
    assert replied(said, state, tmp_path) == f"{who.lower()} {verb}"
    other = "Hester" if who == "Wren" else "Wren"
    assert stored(said.replace(who, other), state, tmp_path) == [] and replied(said.replace(who, other), state, tmp_path) is None


# --- one claim is counted once ---------------------------------------------------------------------

# (the card; what is written; what attribution-check flags; what the reply rule reports)
ONE_CLAIM = [
    pytest.param(dict(name="Lee", person="Jane Lee"), "Jane Lee said the exam is on Tuesday.",
                 [("person-attribution", "Jane Lee said")], "jane lee said", id="the-instances-name-ends-its-persons"),
    pytest.param(dict(name="Jane Lee", person="Lee"), "Jane Lee said the exam is on Tuesday.",
                 [("instance-attribution", "Jane Lee said")], "jane lee said", id="the-persons-name-ends-the-instances"),
    pytest.param(dict(name="Lee", person="Lee"), "Lee said the exam is on Tuesday.",
                 [("instance-attribution", "Lee said")], "lee said", id="the-two-names-are-the-same"),
    pytest.param(dict(name="lee", person="LEE"), "Lee said the exam is on Tuesday.",
                 [("instance-attribution", "Lee said")], "lee said", id="the-same-but-for-their-case"),
    pytest.param(dict(name="Lee", person="Jane Lee"), "Jane\nLee  wrote the exam paper for Tuesday.",
                 [("person-attribution", "Jane\nLee  wrote")], "jane\nlee  wrote", id="across-a-line-break"),
    pytest.param(dict(name="Lee", person="Lee"), "Lee observed the exam and Lee noted the time.",
                 [("instance-attribution", "Lee observed"), ("person-attribution", "Lee noted")], "lee observed",
                 id="the-same-name-and-a-verb-only-one-pattern-has"),
    pytest.param(dict(name="Lee", person="Jane Lee"), "Lee said so at noon. Jane Lee said so at one.",
                 [("instance-attribution", "Lee said"), ("person-attribution", "Jane Lee said")], "lee said",
                 id="two-claims-stay-two"),
    pytest.param(dict(name="Lee", person="Jane Lee"), "Jane Lee said so at one. Lee said so at noon.",
                 [("instance-attribution", "Lee said"), ("person-attribution", "Jane Lee said")], "jane lee said",
                 id="two-claims-the-longer-first"),
    pytest.param(dict(name="You", person="Hester"), "You wrote the list for the flower rota.",
                 [("instance-attribution", "You wrote")], "you wrote", id="a-name-that-a-pattern-for-nobody-also-finds"),
    pytest.param(dict(name="Wren", person="Hester"), "The minutes quoted Hester said the vicar was late.",
                 [("person-attribution", "Hester said"), ("quoted-person", "quoted Hester")], "hester said",
                 id="two-matches-that-only-share-a-word-are-two-as-before"),
]


@pytest.mark.parametrize("card, written, flagged, reported", ONE_CLAIM)
def test_a_claim_found_inside_another_is_counted_once_and_both_checks_name_the_same_words(tmp_path, card, written,
                                                                                         flagged, reported):
    """An instance called Lee that works with Jane Lee: "Jane Lee said" is one claim. It used to be
    counted twice before a memory was stored, and after a reply it was reported as the instance's."""
    state = write_card(tmp_path / "state", card).parent
    assert stored(written, state, tmp_path) == flagged      # stored() also checks the count in the summary line
    assert replied(written, state, tmp_path) == reported
    longest = max((said for _, said in flagged), key=len)
    assert len(reported) <= len(longest), "never more than one pattern's own match"


def test_the_longer_match_is_chosen_only_among_patterns_that_ask_for_a_name(tmp_path, monkeypatch):
    """A rule that asks for no name reports what it always did: its first pattern's first match."""
    monkeypatch.setenv("SILL_STATE_DIR", str(write_card(tmp_path / "state", dict(name="Lee", person="Jane Lee")).parent))
    loaded = rules_in(tmp_path / "rules", monkeypatch,
                      plain=["hard to say", "it is hard to say for sure"],
                      asks=["{instance} agreed", "{person} agreed", "lee"])
    assert loaded == {"plain": ["hard to say", "it is hard to say for sure"],
                      "asks": ["(?:lee) agreed", "(?:jane\\s+lee) agreed", "lee"]}
    found = {match["name"]: match["matched"] for match in rp.check_patterns(
        "It is hard to say for sure, but Jane Lee agreed.", rp.load_patterns())}
    assert found == {"plain": "hard to say", "asks": "jane lee agreed"}
    by_name = {rule["name"]: rule for rule in rp.load_patterns()}
    assert by_name["plain"]["named"] == [] and by_name["asks"]["named"] == ["(?:lee) agreed", "(?:jane\\s+lee) agreed"]


def test_neither_check_leaves_more_of_a_sentence_in_its_logs_than_it_did(tmp_path):
    """What each check writes under SILL_LOG_DIR for one flagged sentence, field by field: the same
    as before the names came from the card. The words one pattern matched, the opening of the reply
    that the data log has always kept, and counts. Nothing of the rest of the sentence."""
    state = write_card(tmp_path / "state", dict(name="Lee", person="Jane Lee")).parent
    private = "the result came back clear on Tuesday and she has told nobody yet"
    sentence = f"Jane Lee said {private}."
    reply = "The rota is settled for the month. " * 8 + sentence
    assert reply.index(sentence) > 200
    (tmp_path / "log").mkdir()      # attribution-check logs only where the folder is already there

    assert stored(sentence, state, tmp_path) == [("person-attribution", "Jane Lee said")]
    out = run_hook("response-patterns.py", {"hook_event_name": "Stop", "last_assistant_message": reply,
                                            "session_id": "a-session-of-the-tests-own"}, state, tmp_path)
    assert out == {"systemMessage": '[sill] authorship-attribution: "jane lee said"'}

    logs = {path.name: path.read_text(encoding="utf-8") for path in (tmp_path / "log").iterdir()}
    sidecar, = [name for name in logs if name.startswith("response-patterns-last-")]
    assert set(logs) == {"attribution-check.log", "response-patterns.log", "response-patterns-data.jsonl", sidecar}
    assert re.fullmatch(r"\S+ \| FIRED on mcp__sill__remember: 0 beat, 1 attribution\n", logs["attribution-check.log"])
    assert re.fullmatch(r"\S+ \S+ \| MATCH: authorship-attribution - 'jane lee said'\n", logs["response-patterns.log"])
    entry = json.loads(logs["response-patterns-data.jsonl"])
    assert set(entry) == {"timestamp", "pattern", "matched", "context", "session_id", "cwd"}
    assert (entry["pattern"], entry["matched"], entry["context"]) == ("authorship-attribution", "jane lee said", reply[:200])
    warning, = json.loads(logs[sidecar])["warnings"]
    _, message = shipped_rule()
    assert warning == "**authorship-attribution**: " + message.replace("{matched}", "jane lee said")
    for name, text in logs.items():
        assert "came back clear" not in text and "told nobody" not in text, name


# --- a rule left out for want of a name is left out alone ------------------------------------------

STORE_LATER = "I'll store this tomorrow."
NOTED = 'Said "i\'ll store" but didn\'t actually store anything'


def rule_files(directory, **files):
    directory.mkdir()
    for name, (enabled, patterns) in files.items():
        listed = "".join(f'  - "{pattern}"\n' for pattern in patterns)
        (directory / f"{name}.md").write_text(
            f"---\nname: {name}\nenabled: {'true' if enabled else 'false'}\npatterns:\n{listed}---\nSaw {{matched}}.\n")
    return {"SILL_RESPONSE_PATTERNS_DIR": str(directory)}


def after_reply(text, state, tmp_path, settings):
    out = run_hook("response-patterns.py", {"hook_event_name": "Stop", "last_assistant_message": text},
                   state, tmp_path, settings=settings)
    return out and out["systemMessage"]


def test_a_rule_left_out_for_want_of_a_name_does_not_silence_the_hooks_own_checks(tmp_path):
    """The only rule asks for the person, and nobody has said yet what to call her. The rule has
    nothing to look for. The check for "I'll store this" that is no rule at all must still run: it
    ran when the rule held a name, and it went silent with it."""
    settings = rule_files(tmp_path / "rules", asks=(True, ["{person} agreed"]))
    nobody = tmp_path / "no-card"
    assert after_reply(STORE_LATER, nobody, tmp_path, settings) == f"[sill] {NOTED}"
    jane = write_card(tmp_path / "state", dict(name=None, person="Jane")).parent
    assert after_reply(STORE_LATER, jane, tmp_path, settings) == f"[sill] {NOTED}"
    assert after_reply("Jane agreed, and I'll store this tomorrow.", jane, tmp_path, settings) == \
        f'[sill] asks: "jane agreed" | {NOTED}'
    assert after_reply("Jane agreed, and I'll store this tomorrow.", nobody, tmp_path, settings) == f"[sill] {NOTED}"
    assert after_reply("A plain reply about the flower rota.", nobody, tmp_path, settings) is None


def test_a_rule_left_out_for_want_of_a_name_does_not_silence_another_rule(tmp_path):
    settings = rule_files(tmp_path / "rules", asks=(True, ["{person} agreed", "{instance} agreed"]),
                          plain=(True, ["tomorrow"]), also=(True, ["{instance} agreed", "store this"]))
    said = after_reply(STORE_LATER, tmp_path / "no-card", tmp_path, settings)
    assert said.startswith("[sill] ") and sorted(said[len("[sill] "):].split(" | ")) == sorted(
        ['plain: "tomorrow"', 'also: "store this"', NOTED])


@pytest.mark.parametrize("files", [{}, dict(off=(False, ["tomorrow"])), dict(off=(False, ["{person} agreed"])),
                                   dict(empty=(True, []))],
                         ids=["no-rule-file", "a-rule-switched-off", "a-rule-that-asks-switched-off", "a-rule-with-no-pattern"])
def test_a_directory_with_no_rule_to_run_is_still_the_hook_saying_nothing_as_before(tmp_path, files):
    """Not changed: with no rule at all the hook stops before its own checks, as v0.3.2 did."""
    settings = rule_files(tmp_path / "rules", **files)
    assert after_reply(STORE_LATER, tmp_path / "no-card", tmp_path, settings) is None
    log = (tmp_path / "log/response-patterns.log").read_text()
    assert log.count("No patterns loaded") == 1


def test_both_of_the_hooks_own_checks_are_reached_when_the_last_rule_is_left_out(tmp_path, monkeypatch, capsys):
    """In this process, where the second check (off unless a local model is configured) can be watched."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "no-card"))
    rule_files(tmp_path / "rules", asks=(True, ["{person} agreed"]))
    monkeypatch.setattr(rp, "PATTERNS_DIR", tmp_path / "rules")
    monkeypatch.setattr(rp, "_SILL_LOG_DIR", tmp_path / "in-process-log")
    monkeypatch.setattr(rp, "DATA_FILE", tmp_path / "in-process-log" / "response-patterns-data.jsonl")
    assert rp.load_rules() == ([], 1) and rp.load_patterns() == []
    reached = []
    monkeypatch.setattr(rp, "check_insight_with_model", lambda data, text: reached.append(text))
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(json.dumps(
        {"hook_event_name": "Stop", "last_assistant_message": STORE_LATER})))
    with pytest.raises(SystemExit) as stop:
        rp.main()
    assert stop.value.code == 0 and reached == [STORE_LATER]
    assert json.loads(capsys.readouterr().out) == {"systemMessage": f"[sill] {NOTED}"}


# --- what attribution-check reads, which docs/hooks.md now says plainly ----------------------------

LONG_CLAIM = "Hester said the deploy window closes on Friday at noon."
HOOKS_PAGE = ROOT / "docs" / "hooks.md"


def about_attribution_check():
    """The attribution-check section of docs/hooks.md, on one line."""
    return " ".join(HOOKS_PAGE.read_text(encoding="utf-8").split("\n## attribution-check\n", 1)[1].split("\n---\n", 1)[0].split())


@pytest.mark.parametrize("payload, claims, said", [
    ({"tool_name": "mcp__sill__remember", "tool_input": {"content": LONG_CLAIM}}, 1, "the `content` of `remember`"),
    ({"tool_name": "mcp__sill__remember_batch", "tool_input": {"memories": [
        {"content": LONG_CLAIM}, {"content": "You wrote the list of arrangers for Lent."}]}}, 2,
     "each memory's `content` in the `memories` of `remember_batch`"),
    ({"tool_name": "Bash", "tool_input": {"command": f'sill.py notice "{LONG_CLAIM}"'}}, 1,
     "a shell command that contains the words `sill.py notice`"),
    ({"tool_name": "Bash", "tool_input": {"command": f"python3 backend/sill.py notice {LONG_CLAIM} --importance 0.6"}}, 1,
     "quoted or up to the first option"),
    ({"tool_name": "Bash", "tool_input": {"command": f'sill notice "{LONG_CLAIM}"'}}, 0,
     "(`sill notice \"...\"`) does not contain `sill.py notice` and is not checked"),
    ({"tool_name": "mcp__sill__remember_batch_raw", "tool_input": {"contents": [LONG_CLAIM], "embeddings": [[0.1]]}}, 0,
     "`contents`, which is not read, so a raw batch is not checked"),
    ({"tool_name": "mcp__sill__remember", "tool_input": {"content": "Hester said yes."}}, 0,
     "Text shorter than 20 characters is not checked either"),
], ids=["remember", "remember_batch", "sill.py-notice-quoted", "sill.py-notice-unquoted", "the-console-script",
        "remember_batch_raw", "under-twenty-characters"])
def test_attribution_check_reads_what_the_hooks_page_says_it_reads_and_nothing_more(tmp_path, payload, claims, said):
    state = write_card(tmp_path / "state", dict(name="Wren", person="Hester")).parent
    out = run_hook("attribution-check.py", dict(payload, hook_event_name="PreToolUse"), state, tmp_path)
    assert (out["systemMessage"] if out else None) == (f"[attribution-check] {claims} attribution claim(s)" if claims else None)
    assert said in about_attribution_check()


def test_the_reply_rule_flags_a_short_claim_that_attribution_check_passes_as_the_page_says(tmp_path):
    state = write_card(tmp_path / "state", dict(name="Wren", person="Hester")).parent
    assert stored("Hester said yes.", state, tmp_path) == [] and replied("Hester said yes.", state, tmp_path) == "hester said"
    page = " ".join(HOOKS_PAGE.read_text(encoding="utf-8").split())
    assert "The two are not one check run twice." in page and "skips text under 20 characters" in page


def test_the_beat_check_is_not_quiet_without_a_sessions_directory_and_the_pages_say_so(tmp_path):
    """Three places said it was dormant on a fresh install. It warns about every citation there."""
    payload = {"hook_event_name": "PreToolUse", "tool_name": "mcp__sill__remember",
               "tool_input": {"content": "Look at beat 27 to check the measurement."}}
    out = run_hook("attribution-check.py", payload, tmp_path / "no-card", tmp_path,
                   settings={"SILL_PROJECT_ROOT": str(tmp_path)})
    assert not (tmp_path / "docs").exists()
    assert out["systemMessage"] == "[attribution-check] 1 beat-ref warning(s)"
    assert "'beat 27' cited but no file beat-027-*.md exists" in out["hookSpecificOutput"]["additionalContext"]
    assert "`'beat 27' cited but no file beat-027-*.md exists`" in about_attribution_check()
    for page in (HOOKS_PAGE, ROOT / "docs" / "extending.md"):
        text = " ".join(page.read_text(encoding="utf-8").split())
        for claim in ("is dormant on a fresh install", "F1 silently no-ops", "F1 silently skips",
                      "only fires when a `docs/gnomon-sessions/` directory exists"):
            assert claim not in text, f"{page.name} still says: {claim}"


# --- the shipped files name nobody ----------------------------------------------------------------

WORDS_THAT_NAME_NOBODY = {"you", "your", "i", "wrote", "said", "claimed", "concluded", "authored", "stated", "observed",
                          "mentioned", "noted", "asked", "quoted", "quote", "essay", "story", "book", "draft", "piece"}


def words_in(pattern):
    """The words a pattern looks for, its placeholders and its regular-expression escapes (\\b, \\s, \\w) set aside."""
    for placeholder in (identity.INSTANCE, identity.PERSON):
        pattern = pattern.replace(placeholder, " ")
    return {word.lower() for word in re.findall(r"[^\W\d_]+", re.sub(r"\\[A-Za-z]", " ", pattern))}


def shipped_rule():
    frontmatter, message = rp.parse_frontmatter(RULE.read_text(encoding="utf-8"))
    return frontmatter, message


def test_no_shipped_authorship_pattern_holds_a_name():
    shipped = [pattern for pattern, _ in ac.F2_PATTERNS] + shipped_rule()[0]["patterns"]
    assert len(shipped) == 16
    for pattern in shipped:
        assert words_in(pattern) <= WORDS_THAT_NAME_NOBODY, f"{pattern!r} looks for a word that may be somebody's name"
    assert words_in(r"\bWren\s+said\b") == {"wren", "said"}, "the check above would catch a name"
    for _, label in ac.F2_PATTERNS:
        assert words_in(label) <= WORDS_THAT_NAME_NOBODY | {"instance", "person", "attribution"}, label


def test_each_check_has_one_pattern_for_the_instance_and_two_for_the_person():
    for patterns in ([pattern for pattern, _ in ac.F2_PATTERNS], shipped_rule()[0]["patterns"]):
        assert sum("{instance}" in pattern for pattern in patterns) == 1
        assert sum("{person}" in pattern for pattern in patterns) == 2
        assert sum("{" not in pattern for pattern in patterns) == 5
    assert (identity.INSTANCE, identity.PERSON) == ("{instance}", "{person}") == ac.PLACEHOLDERS == rp.NAME_PLACEHOLDERS


def test_the_rule_file_says_in_its_own_text_what_the_placeholders_are():
    text = RULE.read_text(encoding="utf-8")
    comments = "\n".join(line for line in text.split("---")[1].splitlines() if line.lstrip().startswith("#"))
    assert re.search(r"\{instance\}\s+the name this instance was given\s+\(the card's `name`\)", comments)
    assert re.search(r"\{person\}\s+what its person is called\s+\(the card's `person`\)", comments)
    assert "identity card" in comments and "left out" in comments
    _, message = shipped_rule()
    assert "{instance}" not in message and "{person}" not in message, "the warning a model reads has no placeholder in it"
    assert "{matched}" in message


# --- the loader ------------------------------------------------------------------------------------

def authorship_rule():
    rules = {rule["name"]: rule for rule in rp.load_patterns()}
    assert len(rules) == len(list(RULE.parent.glob("*.md"))), "every shipped rule still loads"
    return rules["authorship-attribution"]["patterns"]


@pytest.mark.parametrize("card, names", CARDS)
def test_the_loader_fills_in_the_names_there_are_and_drops_the_patterns_that_ask_for_the_others(tmp_path, monkeypatch,
                                                                                                card, names):
    write_card(tmp_path / "state", card)
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "state"))
    name, person = names
    patterns = authorship_rule()
    assert len(patterns) == 5 + bool(name) + 2 * bool(person)
    assert not any("{" in pattern for pattern in patterns), "no placeholder is ever searched for as text"
    assert [pattern for pattern in patterns if "wren" in pattern] == (
        [r"(?<!\w)(?:wren)\s+(wrote|said|claimed|concluded|authored|stated|observed)\b"] if name else [])
    assert [pattern for pattern in patterns if "hester" in pattern] == (
        [r"(?<!\w)(?:hester)\s+(wrote|said|claimed|concluded|authored|stated|mentioned|noted|asked)\b",
         r"\bquoted\s+(?:hester)(?!\w)"] if person else [])
    for pattern in patterns:
        re.compile(pattern)


def test_the_other_shipped_rules_load_as_they_are_written(tmp_path, monkeypatch):
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "state"))
    write_card(tmp_path / "state", dict(name="Wren", person="Hester"))
    for rule in rp.load_patterns():
        if rule["name"] != "authorship-attribution":
            written = rp.parse_frontmatter((RULE.parent / rule["file"]).read_text(encoding="utf-8"))[0]["patterns"]
            assert rule["patterns"] == written


def rules_in(directory, monkeypatch, **files):
    directory.mkdir()
    for name, patterns in files.items():
        listed = "".join(f'  - "{pattern}"\n' for pattern in patterns)
        (directory / f"{name}.md").write_text(f"---\nname: {name}\nenabled: true\npatterns:\n{listed}---\nSaw {{matched}}.\n")
    monkeypatch.setattr(rp, "PATTERNS_DIR", directory)
    return {rule["name"]: rule["patterns"] for rule in rp.load_patterns()}


def test_a_rule_whose_every_pattern_asks_for_a_missing_name_is_not_loaded(tmp_path, monkeypatch):
    """Left in with its placeholder gone it would match every reply."""
    monkeypatch.setenv("SILL_STATE_DIR", str(tmp_path / "state"))
    write_card(tmp_path / "state", dict(name="Wren", person=None))
    loaded = rules_in(tmp_path / "rules", monkeypatch,
                      asks_person=["{person} agreed", "thanks, {person}"],
                      asks_both=["{instance} and {person} agreed", "{instance} agreed"],
                      counts=[r"a{2,3}\d{4}", "wren{1}"],
                      asks_nobody=["plain words"])
    assert loaded == {"asks_both": ["(?:wren) agreed"], "counts": [r"a{2,3}\d{4}", "wren{1}"],
                      "asks_nobody": ["plain words"]}
    assert rp.check_patterns("Wren agreed, and that was that.", [dict(name="asks_both", patterns=loaded["asks_both"],
                                                                      message="Saw {matched}.")])


def test_the_card_is_read_once_and_only_when_a_pattern_asks(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(rp._identity, "names", lambda: calls.append(1) or ("Wren", "Hester"))
    assert authorship_rule() and calls == [1], "the shipped rules ask three times and the card is read once"
    del calls[:]
    assert rules_in(tmp_path / "rules", monkeypatch, plain=["plain words", r"a{2}"]) == {"plain": ["plain words", r"a{2}"]}
    assert calls == [], "rules that ask for no name never touch the card"


# --- nothing fails ---------------------------------------------------------------------------------

@pytest.mark.parametrize("fault", ["names raises", "names is not a pair", "fill raises", "module missing"])
def test_a_fault_in_the_name_code_leaves_the_patterns_that_name_nobody(monkeypatch, fault):
    for module in (ac, rp):
        if fault == "module missing":
            monkeypatch.setattr(module, "_identity", None)
        else:
            broken = type("Broken", (), dict(
                names=staticmethod((lambda: 1 / 0) if fault == "names raises" else (lambda: "Wren")
                                   if fault == "names is not a pair" else (lambda: ("Wren", "Hester"))),
                fill=staticmethod((lambda *args: 1 / 0) if fault == "fill raises" else identity.fill)))
            monkeypatch.setattr(module, "_identity", broken)
    assert [label for _, label in ac.authorship_patterns()] == ["you-wrote", "you-said", "your-quote", "I-concluded", "I-wrote"]
    assert [(label, said) for label, said, _ in ac.check_authorship(EVERYTHING)] == NOBODY
    patterns = authorship_rule()
    assert len(patterns) == 5 and not any("{" in pattern for pattern in patterns)


def test_the_reader_never_raises_whatever_the_card_reader_does(monkeypatch, tmp_path):
    monkeypatch.setattr(ic, "session_names", lambda: 1 / 0)
    assert identity.names() == ("", "")
    monkeypatch.setattr(ic, "session_names", lambda: ("Wren", None))
    assert identity.names() == ("Wren", "")
    monkeypatch.setattr(ic, "session_names", lambda: None)
    assert identity.names() == ("", "")
    assert identity.fill("plain", "", "") == "plain" and identity.fill("{person} said", "Wren", "") is None
    assert identity.fill("{instance} said", "   ", "Hester") is None, "a name of nothing but space is no name"


def test_the_checks_still_run_where_the_name_module_is_not_installed(tmp_path):
    """A plugin folder with _identity.py gone: both hooks exit 0 and the patterns that name nobody still fire."""
    hooks = tmp_path / "plugin" / "hooks"
    hooks.mkdir(parents=True)
    for name in ("attribution-check.py", "response-patterns.py", "_harness.py"):
        shutil.copy(HOOKS / name, hooks / name)
    shutil.copytree(RULE.parent, tmp_path / "plugin" / "response-patterns")
    state = write_card(tmp_path / "state", dict(name="Wren", person="Hester")).parent
    assert stored(EVERYTHING, state, tmp_path, hooks_dir=hooks) == NOBODY
    assert replied(INSTANCE_CLAIM, state, tmp_path, hooks_dir=hooks) is None
    assert replied(NOBODY_CLAIM, state, tmp_path, hooks_dir=hooks) == "you wrote"


def imports_of(path):
    """The top-level names a Python file imports, wherever in the file it imports them."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.add((node.module or "").split(".")[0])
    return found


def test_the_name_code_needs_the_standard_library_and_the_card_reader_and_nothing_else():
    """These two hooks are run under whatever `python3` is (verify.sh starts one that way), which need
    not be the interpreter the backend's dependencies were installed for."""
    assert imports_of(HOOKS / "_identity.py") - set(sys.stdlib_module_names) == {"scripts"}
    reader = imports_of(ROOT / "backend/scripts/identity_card.py")
    assert reader <= set(sys.stdlib_module_names), f"the card reader imports {reader - set(sys.stdlib_module_names)}"
    for hook in ("attribution-check.py", "response-patterns.py"):
        assert imports_of(HOOKS / hook) <= set(sys.stdlib_module_names), hook
