"""The merge questions at the start of a plan (start_merge.py): they ask earlier and never say yes.

    pytest skills/plan-execute/scripts/test_start_merge.py -q
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import auto_policy as ap  # noqa: E402
import land_gate_parallel as lgp  # noqa: E402
import land_pr  # noqa: E402
import land_waive as lw  # noqa: E402
import manifest_io as mio  # noqa: E402
import start_check as sc  # noqa: E402
import start_merge as sm  # noqa: E402
import test_land_pr as tp  # noqa: E402

GATES = ".claude/eval-gates.json"
OLD_TEST = "def test_a():\n    assert 1 + 1 == 2\n\n\ndef test_b():\n    assert 2 + 2 == 4\n"
WEAK_TEST = "def test_a():\n    assert 1 + 1 == 2\n"
CRITERIA = ("## Acceptance criteria\n\n1. **After the merge** the page shows the new line.\n"
            "2. After-landing: the next run is green.\n3. The list of tests on the plan branch is complete, also after the merge.\n"
            "4. Once deployed, the hook answers.\n")


def _declare(plan_dir, touches, **session):
    m = json.loads((plan_dir / "manifest.json").read_text())
    m["items"] = [{"id": "w-01", "touches": touches}]
    m["sessions"][0].update(session)
    (plan_dir / "manifest.json").write_text(json.dumps(m))
    return m


def _answer(plan_dir, tmp_path, text="Yes to all points.\n"):
    f = tmp_path / "words.md"
    f.write_text(text)
    return sc.save_answer(str(plan_dir), sc.check(str(plan_dir))["merge_yes"]["answer_id"], str(f))


def _plan(tmp_path, monkeypatch, touches):
    """A plan whose branch changes its own failing gate and takes a test out of an old test file."""
    fx = tp.fix.build_repo(tmp_path, gates={"marker-gate": tp.gate("exit 1")}, plan_gates=("marker-gate",))
    tp.fix.work(fx["root"], ".github/workflows/verify.yml", tp.WORKFLOW, "ci")
    tp.fix.work(fx["root"], "tests/test_old.py", OLD_TEST, "tests")
    tp.git(["push", "-q", "origin", "main"], fx["root"], check=True)
    iso = tp.fix.isolate(fx, "plan-a")
    _declare(iso["plan_dir"], touches)
    reg = json.loads((iso["tree"] / GATES).read_text())
    tp.fix.work(iso["tree"], GATES, json.dumps({**reg, "marker-gate": {**tp.gate("true"), "at_land": True}}))
    tp.fix.work(iso["tree"], "tests/test_old.py", WEAK_TEST)
    edge = tp.Edge(tp.lst.state_path(fx["root"], "plan-a")).install(monkeypatch)
    return iso, edge


def test_the_questions_name_what_the_plan_declares(tmp_path, monkeypatch):
    plan = tp.make(tmp_path, monkeypatch)[1]["plan_dir"]
    (plan / "sessions").mkdir()
    (plan / "sessions" / "s01.prompt.md").write_text(CRITERIA)
    m = _declare(plan, f"src/a.py, settings.json, {GATES}, conftest.py, tests/test_x.py", acceptance_review=True)
    asked = [(q["kind"], q["names"]) for q in sm.questions(plan, m)]
    assert asked == [(sm.RESTRICTED, ["settings.json"]), (sm.GATES, [GATES]), (sm.TESTS, ["conftest.py"]),
                     (sm.TESTS, ["tests/test_x.py"]), (sm.CRITERION, ["1"]), (sm.CRITERION, ["4"])]
    assert sm.check(plan, _declare(plan, "src/a.py", acceptance_review=False)) == {}


def test_an_early_yes_is_shown_and_the_merge_still_stops(tmp_path, monkeypatch):
    """The stop, its rail and the pull request stay as they were: only the pointer to the owner's words is new."""
    iso, edge = _plan(tmp_path, monkeypatch, f"{GATES}, tests/test_old.py")
    before = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert before.get("kind") == "auto-land-gate-change" and "early_answer" not in before, before
    saved = _answer(iso["plan_dir"], tmp_path)
    after = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (after["action"], after["kind"], after["rail"]) == ("land-parked", before["kind"], before["rail"]), after
    assert after["early_answer"] == saved and saved in after["brief"] and "'marker-gate'" in after["brief"]
    assert edge.merged is None and not edge.helper
    assert not Path(saved).is_relative_to(iso["plan_dir"]), "a session could write its own yes in the plan folder"


def test_one_cause_that_nobody_asked_about_hides_the_early_yes(tmp_path, monkeypatch):
    iso, edge = _plan(tmp_path, monkeypatch, GATES)      # tests/test_old.py is changed, but not declared
    _answer(iso["plan_dir"], tmp_path)
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out.get("kind") == "auto-land-gate-change" and "early_answer" not in out and edge.merged is None, out


def test_changed_words_are_no_answer(tmp_path, monkeypatch):
    iso, _ = _plan(tmp_path, monkeypatch, f"{GATES}, tests/test_old.py")
    Path(_answer(iso["plan_dir"], tmp_path, "No.\n")).write_text("Yes to all points.\n")
    assert "early_answer" not in land_pr.land_pr(iso["plan_dir"], auto=True)


def test_a_protected_file_is_covered_only_by_its_own_name(tmp_path, monkeypatch):
    fx, iso, _ = tp.make(tmp_path, monkeypatch)
    _declare(iso["plan_dir"], "settings.json")
    tp.fix.work(iso["tree"], "settings.json", "{}\n")
    saved = _answer(iso["plan_dir"], tmp_path)
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out.get("early_answer") == saved, out
    tp.fix.work(iso["tree"], "home/settings.json", "{}\n")
    monkeypatch.setattr(ap, "find_restricted_or_secret_paths", lambda paths, *_a, **_k: [
        p for p in paths if p.endswith("settings.json")])
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["kind"] == "auto-land-restricted-path" and "early_answer" not in out, out


def test_an_answer_to_an_older_list_is_refused(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan, words = iso["plan_dir"], tmp_path / "words.md"
    words.write_text("Yes.\n")
    old = sm.check(plan, _declare(plan, "settings.json"))["answer_id"]
    _declare(plan, f"settings.json, {GATES}")
    with pytest.raises(SystemExit, match="Nothing was written"):
        sc.save_answer(str(plan), old, str(words))
    assert sm._saved(plan) is None


def _waive(plan, criterion, words):
    return lw.cli(str(plan), SimpleNamespace(criterion=criterion, words_file=str(words)))


def test_the_acceptance_stop_takes_early_words_only_for_an_untested_criterion_in_its_present_text(tmp_path, monkeypatch):
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan = iso["plan_dir"]
    prompt, report = plan / "sessions" / "s01.prompt.md", plan / "_evidence" / "acceptance-review.md"
    long = CRITERIA.replace("the new line.", "the new line" + " and more" * 60 + ".")
    for f, text in ((prompt, long), (report, "C1: NEVER CHECKED\nC3: NEVER CHECKED\nC4: GAP\nCLOSEOUT: PARTIAL\n")):
        f.parent.mkdir(exist_ok=True)
        f.write_text(text)
    _declare(plan, "src/a.py", acceptance_review=True)
    # The gate output can hold an agent's text, so it never decides which criterion the words answer.
    stop = {"excerpt": "criterion 4 is NEVER CHECKED"}
    assert "before the start" not in lgp.closeout_brief(plan, stop)
    saved = _answer(plan, tmp_path)
    assert sm.early_words(plan) == (saved, [1]) and "for criterion 1." in lgp.closeout_brief(plan, stop)
    refused = "Ask the owner now"
    assert refused in _waive(plan, 3, saved)["message"] and refused in _waive(plan, 4, saved)["message"]
    assert refused not in _waive(plan, 1, saved).get("message", "")
    assert refused not in _waive(plan, 4, tmp_path / "words.md").get("message", ""), "the owner's own new words"
    prompt.write_text(long.replace("and more.", "and less."))       # far behind the start of the criterion
    assert sm.early_words(plan) == (saved, []) and refused in _waive(plan, 1, saved)["message"]
    assert mio.load_manifest(str(plan))["sessions"][0]["acceptance_review"]


def test_saved_merge_words_are_no_new_answer(tmp_path, monkeypatch):
    """An old yes must not become the yes to a new list, to a session's question or to another plan's criterion."""
    _, iso, _ = tp.make(tmp_path, monkeypatch)
    plan = iso["plan_dir"]
    _declare(plan, "settings.json")
    saved = _answer(plan, tmp_path)
    _declare(plan, f"settings.json, {GATES}")
    with pytest.raises(SystemExit, match="reserved name"):
        sc.save_answer(str(plan), sc.check(str(plan))["merge_yes"]["answer_id"], saved)
    with pytest.raises(SystemExit, match="refusing to resume"):
        sc.require_unchanged(str(plan), "s01", saved, Path(saved).read_bytes())
    other = tmp_path / "other.early.md"
    other.write_text("Yes.\n")
    assert "Ask the owner now" in _waive(plan, 1, other)["message"]
