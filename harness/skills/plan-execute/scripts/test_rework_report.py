"""rework_report: each measure has a planted case that counts and one that does not."""
import json
import time

import rework_report as rr
import rework_notes as rn
from test_main_conflict import _commit, _plan
from _land_fixture import main_side
import main_conflict as mc
from test_rework_notes import ID, LOCAL, World, commit, git, no_machine_speed, sibling  # noqa: F401 (autouse fixture)
from worktree import git as wgit

GATES = [{"name": "redx", "kind": "argv"}]


def _report(plans_dir):
    return rr.report(0 + time.time() - 86400, time.time() + 60, [plans_dir])


def _plant(plan, event, at=None, **fields):
    rec = {"ts": at or rr.dt.datetime.now(rr.dt.timezone.utc).isoformat(), "event": event, **fields}
    with open(plan / "run.ndjson", "a") as fh:
        fh.write(json.dumps(rec) + "\n")


def _passed(plan):
    """The session ends: only then can the log say that nothing failed again."""
    _plant(plan, "verify_passed", session_ids=["s01"], then="DONE")


def _claim(plan, branch):
    """The plan's own record of its branch: without it no reflog can be asked."""
    (plan / "_plan_worktree.json").write_text(json.dumps({"branch": branch}))


def _fail(plan, state, attempt, tests=None):
    """One failed attempt through the real writers: record, then append."""
    tests = LOCAL if tests is None else tests
    state["rework_count"] = attempt - 1
    rn.record(plan, "s01", state, "redx", tests, GATES)
    state["rework_count"] = attempt
    fb = plan / "fb.md"
    fb.write_text("brief\n")
    rn.append(plan, "s01", state, "redx", fb)


def test_noted_gate_counts_why_and_repeat_and_unnoted_does_not(tmp_path):
    w = World(tmp_path)
    w.main_moves()
    sibling(w.plan.parent, "other-plan")
    state = {}
    _fail(w.plan, state, 1)
    _fail(w.plan, state, 2)
    _fail(w.plan, state, 3, "FAILED src/mod.py::test_y - boom")   # no commit on main: no note
    _passed(w.plan)
    n = _report(w.plan.parent)["notes"]
    assert (n["gates"], n["noted"], n["both"], n["main"], n["repeat_noted"]) == (3, 2, 2, 0, 1), n
    assert (n["unnoted"], n["repeat_unnoted"]) == (1, 0), n


def test_noted_test_that_passes_without_a_merge_is_counted(tmp_path):
    w = World(tmp_path)
    git(w.root, "branch", "-m", "plan/fixture")
    _claim(w.plan, "plan/fixture")
    w.main_moves()
    time.sleep(1.1)     # the reflog has whole seconds: the branch exists before the failure
    _plant(w.plan, "dispatch_started", session_ids=["s01"])
    _fail(w.plan, {}, 1)
    n = _report(w.plan.parent)["notes"]
    assert (n["passed_without_merge"], n["next_unknown"], n["no_next_attempt"]) == (rr.NOT_MEASURED, 1, 0), n
    _plant(w.plan, "gate_run", session_ids=["s01"], gate="gate:redx", outcome="pass")
    n = _report(w.plan.parent)["notes"]
    assert (n["passed_without_merge"], n["noted_tests"]) == (1, 1), n


def test_noted_test_after_a_merge_of_main_is_not_counted(tmp_path):
    w = World(tmp_path)
    git(w.root, "branch", "-m", "plan/fixture")
    commit(w.root, "src/own.py", "o\n")     # a plan branch with work of its own: no fast-forward
    w.main_moves()
    _plant(w.plan, "dispatch_started", session_ids=["s01"])
    _fail(w.plan, {}, 1)
    git(w.root, "fetch", "-q", "origin")
    time.sleep(1.1)     # a merge in the second of the failure or of the pass proves nothing
    git(w.root, "merge", "-q", "--no-ff", "-m", "Merge origin/main into plan/fixture", "origin/main")
    time.sleep(1.1)
    _plant(w.plan, "gate_run", session_ids=["s01"], gate="gate:redx", outcome="pass")
    assert _report(w.plan.parent)["notes"]["passed_without_merge"] == 0


def test_two_attempts_with_two_files_keep_their_own_commits(tmp_path):
    w = World(tmp_path)
    first = w.main_moves()
    second = w.main_moves("src/mod.py")
    state = {}
    _fail(w.plan, state, 1)
    _fail(w.plan, state, 2, "FAILED src/mod.py::t - boom")
    _passed(w.plan)
    notes = [r for r in w.events("rework_note")]
    assert [n["tests"][0]["main_commit"] for n in notes] == [first, second]
    n = _report(w.plan.parent)["notes"]
    assert (n["noted"], n["main"], n["repeat_noted"]) == (2, 2, 0), n


def test_remote_rule_counts_an_outside_repeat_and_not_an_inside_one(tmp_path):
    plan = tmp_path / "_plans" / "p"
    plan.mkdir(parents=True)
    (plan / "manifest.json").write_text(json.dumps({"items": [{"touches": "tests/test_in.py"}]}))
    for file, session in (("tests/test_out.py", "s01"), ("tests/test_in.py", "s02")):
        for _ in range(2):
            _plant(plan, "gate_remote", phase="verify", key_session=session, failed_tests=[[file + "::t", file]])
    _plant(plan, "gate_remote", phase="land", key_session="s01", failed_tests=[["x::t", "x.py"]])
    data = _report(tmp_path / "_plans")
    assert data["remote_rule"] == {"runs": 4, "classified": 4, "outside": 2, "repeated": 1, "repeat_unknown": 1}
    assert data["notes"] == rr.NOT_MEASURED and data["errors"]      # no repository here
    assert data["merges"] == rr.NOT_MEASURED


def _merged_plan(tmp_path, rel="shared.txt", warn=True):
    fx, plan_dir, tree = _plan(tmp_path)
    _commit(tree, rel, "plan\n")
    main_side(fx, rel, "main\n")
    if warn:
        mc.attach(plan_dir, {})          # the real writer
    else:
        wgit(["fetch", "-q", "origin"], tree, check=True)
    time.sleep(1.1)                      # a commit time has whole seconds
    wgit(["merge", "-q", "--no-ff", "-X", "ours", "-m", "Merge origin/main into plan/plan-a", "origin/main"],
         tree, check=True)
    _plant(plan_dir, "dispatch_started", at="2000-01-01T00:00:00+00:00")
    _plant(plan_dir, "plan_landed")      # the plan is closed: no later session can come
    return plan_dir, tree


def test_conflicted_merge_at_the_end_of_a_plan_is_named(tmp_path):
    fx_plan, _ = _merged_plan(tmp_path)
    m = _report(fx_plan.parent)["merges"]
    assert (m["end"]["merges"], m["end"]["conflicted"], m["end"]["named"]) == (1, 1, 1), m
    assert m["later"] == m["nolog"] == rr.NOT_MEASURED
    _plant(fx_plan, "dispatch_started", at="2999-01-01T00:00:00+00:00")
    assert _report(fx_plan.parent)["merges"]["later"]["conflicted"] == 1


def test_clean_merge_is_no_conflict_and_no_warning_is_not_measured(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    _commit(tree, "src/new.py", "N = 1\n")
    main_side(fx, "src/a.py", "A = 2\n")
    wgit(["fetch", "-q", "origin"], tree, check=True)
    wgit(["merge", "-q", "--no-ff", "-m", "Merge origin/main into plan/plan-a", "origin/main"], tree, check=True)
    (plan_dir / "run.ndjson").unlink(missing_ok=True)
    data = _report(plan_dir.parent)
    m = data["merges"]["nolog"]
    assert (m["merges"], m["conflicted"], m["errors"]) == (1, 0, 0), data
    assert "named by an earlier main_conflict: not measured" in rr.text(data)


def test_git_error_is_not_a_clean_merge(tmp_path, monkeypatch):
    plan_dir, _ = _merged_plan(tmp_path, warn=False)

    def broken(*a, **k):
        raise mc._Unknown("merge-tree exited 128")

    monkeypatch.setattr(mc, "_merge_conflicts", broken)
    data = _report(plan_dir.parent)
    m = data["merges"]["end"]
    assert (m["merges"], m["errors"], m["conflicted"]) == (1, 1, rr.NOT_MEASURED) and "exited 128" in data["errors"][0], data


def _planted(root, name="p", touches="tests/test_in.py"):
    plan = root / "_plans" / name
    plan.mkdir(parents=True)
    if touches:
        (plan / "manifest.json").write_text(json.dumps({"items": [{"touches": touches}]}))
    return plan


def _remote(plan, at=None, file="tests/test_out.py", **fields):
    _plant(plan, "gate_remote", at=at, phase="verify", key_session="s01",
           **(fields or {"failed_tests": [[file + "::t", file]]}))


def test_no_manifest_is_not_measured_and_not_zero(tmp_path):
    plan = _planted(tmp_path, touches=None)
    _remote(plan)
    data = _report(plan.parent)
    assert data["remote_rule"] == {"runs": 1, "classified": 0, "outside": rr.NOT_MEASURED,
                                   "repeated": rr.NOT_MEASURED, "repeat_unknown": 0}, data


def test_failed_remote_run_without_tests_is_counted_and_no_runs_is_not_measured(tmp_path):
    plan = _planted(tmp_path)
    _remote(plan, cirun_exit=1)
    _remote(plan, cirun_exit=0)
    data = _report(plan.parent)
    assert data["remote_rule"] == rr.NOT_MEASURED, data
    assert data["skipped"]["failed remote runs that named no test"] == 1, data


def test_same_slug_in_two_roots_of_one_repository_merges_and_counts_a_copy_once(tmp_path):
    git(tmp_path, "init", "-q")
    first, copy = _planted(tmp_path / "a"), _planted(tmp_path / "b")
    _remote(first, at="2026-01-01T00:00:00+00:00")
    (copy / "run.ndjson").write_text((first / "run.ndjson").read_text())
    _remote(copy, at="2026-01-02T00:00:00+00:00")     # only the second copy holds the repeat
    _passed(copy)
    data = rr.report(0, time.time(), [first.parent, copy.parent])
    assert data["remote_rule"] == {"runs": 2, "classified": 2, "outside": 2, "repeated": 1,
                                   "repeat_unknown": 0}, data
    assert data["skipped"]["records repeated in a copy of a run log"] == 1, data


def test_same_slug_in_two_repositories_stays_two_plans(tmp_path):
    roots = []
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        git(tmp_path / name, "init", "-q")
        plan = _planted(tmp_path / name)
        _remote(plan, at="2026-01-01T00:00:00+00:00")
        _passed(plan)
        roots.append(plan.parent)
    data = rr.report(0, time.time(), roots)
    assert data["plans_read"] == 2 and data["remote_rule"]["repeated"] == 0, data


def test_counts_with_nothing_to_count_from_are_not_measured(tmp_path):
    plan = _planted(tmp_path)
    _plant(plan, "test_failures", session_ids=["s01"], gate="redx", tests=[["x::t", "x.py"], 5])
    _plant(plan, "rework_note", session_ids=["s01"], gate="redx", tests=[{"id": "x::t", "noted": False}])
    _passed(plan)
    data = _report(plan.parent)
    n = data["notes"]
    assert n["main"] == n["repeat_noted"] == n["passed_without_merge"] == rr.NOT_MEASURED, n
    assert n["repeat_unnoted"] == rr.NOT_MEASURED and n["repeat_unnoted_unknown"] == 1     # a list half read
    assert data["skipped"]["test entries that could not be read"] == 1, data


def test_unreadable_log_and_unlistable_root_are_errors(tmp_path):
    plan = _planted(tmp_path)
    (plan / "run.ndjson").mkdir()
    (tmp_path / "file").write_text("x")
    errors = _report(plan.parent)["errors"] + _report(tmp_path / "file")["errors"]
    assert any("run.ndjson" in e for e in errors) and any("NotADirectory" in e for e in errors), errors


def test_merge_of_an_unreadable_plan_is_not_put_under_no_run_log(tmp_path):
    plan_dir, _ = _merged_plan(tmp_path, warn=False)
    (plan_dir / "run.ndjson").unlink()
    (plan_dir / "run.ndjson").mkdir()
    data = _report(plan_dir.parent)
    assert data["merges"]["nolog"] == rr.NOT_MEASURED, data
    assert data["skipped"]["merges of plans whose run log cannot say where they fall"] == 1, data
