"""The PR Lane's two ends (land_pr_repair.py): which refusals repair, who is to blame, the
three rounds, and what happens after a merge. Real git; only `gh` and the merge helper are faked."""
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import _land_fixture as fix  # noqa: E402
import land_pr  # noqa: E402
import land_pr_merged as lpm  # noqa: E402
import land_pr_repair as lpr  # noqa: E402
import land_state as lst  # noqa: E402
import plan_mutate as pm  # noqa: E402
import registry_plans  # noqa: E402
import run_state_io as rsi  # noqa: E402
import test_land_pr as tp  # noqa: E402
from land_test_support import inproc_cli  # noqa: E402
from worktree import git  # noqa: E402

NO_MERGE = f"merge-when-green: NO MERGE {tp.PR_URL}: "
RED = "not green: test=failure"
REVIEW_ENV = ["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"]


class GitHub(tp.Edge):
    """Adds the pull request's checks and the Actions runs: 100 is the PR's, 50 the base's."""

    def __init__(self, state_path):
        super().__init__(state_path)
        self.view, self.base_conclusion, self.twins = {}, "success", set()   # twins: runs naming each job twice
        self.jobs = {"100": {"test": ["tests/a.py::test_x"]}, "50": {"test": ["tests/a.py::test_x"]}}

    def gh(self, argv):
        if argv[1] == "run":
            self.gh_calls.append(argv)
            if argv[2] == "list":
                return 0, json.dumps({"databaseId": 50, "conclusion": self.base_conclusion}) + "\n"
            jobs = self.jobs[argv[3]]
            if "--log-failed" in argv:
                return 0, "".join(f"{job}\tpytest\t2026-01-01T00:00:00.000Z FAILED {t} - boom\n"
                                  for job, tests in jobs.items() for t in tests)
            return 0, json.dumps({"workflowDatabaseId": 9, "jobs": [
                {"name": job, "conclusion": "failure"} for job in jobs
                for _ in range(2 if argv[3] in self.twins else 1)]})
        if argv[1:3] == ["pr", "view"] and "statusCheckRollup" in argv[argv.index("--json") + 1]:
            self.gh_calls.append(argv)
            check = {"name": "test", "workflowName": "Verify", "conclusion": "FAILURE",
                     "detailsUrl": "https://github.com/acme/app/actions/runs/100/job/1"}
            return 0, json.dumps({
                "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "UNSTABLE",
                "reviewDecision": "", "baseRefName": "main", "statusCheckRollup": [check],
                "headRefOid": tp.state(self.state_path)["reviewed_sha"], **self.view})
        return super().gh(argv)

    def ran(self):
        return [c for c in self.gh_calls if c[1] == "run"]


def make(tmp_path, monkeypatch, **kw):
    monkeypatch.setattr(tp, "Edge", GitHub)
    return tp.make(tmp_path, monkeypatch, **kw)


def built(tmp_path, monkeypatch, gates=None, plan_gates=("marker-gate",)):
    """`make` on a plan-builder plan, so `add-session` and `retire-session` run on it."""
    gates = gates or {"code-review-gate": tp.gate("true")}
    fx = fix.build_repo(tmp_path, gates=gates, plan_gates=plan_gates, built=True)
    fix.work(fx["root"], ".github/workflows/verify.yml", tp.WORKFLOW, "ci")
    git(["push", "-q", "origin", "main"], fx["root"], check=True)
    iso = fix.isolate(fx, "plan-a")
    fix.work(iso["tree"], "src/feature.py", "F = 1\n")
    iso["state"] = lst.state_path(fx["root"], "plan-a")
    return fx, iso, GitHub(iso["state"]).install(monkeypatch)


def red(edge, reasons=RED, code=1):
    edge.helper_exit, edge.helper_out = code, NO_MERGE + reasons + "\n"


def land(iso, auto=True):
    return land_pr.land_pr(iso["plan_dir"], auto=auto)


# --- every exit code ----------------------------------------------------------------------

@pytest.mark.parametrize("code,reasons,kind", [
    (1, "draft", "pr-not-merged"),
    (1, "merge conflict", "pr-not-merged"),
    (1, RED + "; mergeStateStatus BLOCKED", "pr-not-merged"),
    (1, RED + "; changes requested by bob", "pr-not-merged"),
    (1, "zero checks; no check concluded success", "pr-not-merged"),
    (1, "missing completed workflow run: Verify", "pr-not-merged"),
    (1, "head commit moved", "head-moved"),
    (2, "timed out", "pr-not-merged"),
    (3, "gh error", "pr-not-merged"),
])
def test_a_refusal_that_is_not_red_ci_parks_and_never_repairs(tmp_path, monkeypatch, code, reasons, kind):
    fx, iso, edge = make(tmp_path, monkeypatch)
    red(edge, reasons, code)
    out = land(iso)
    assert (out["action"], out["kind"]) == ("land-parked", kind), out
    assert reasons in out["brief"] and not edge.ran() and "repair" not in tp.state(iso["state"])


def test_exit_4_is_queued_not_repaired(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    edge.helper_exit = 4
    assert land(iso)["action"] == "pr-queued" and not edge.ran()
    assert tp.state(iso["state"])["state"] == "pr-queued" and iso["tree"].exists()


def test_exit_0_takes_the_merge_commit_from_github_not_from_the_helpers_words(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    edge.helper_out = "merged, trust me\n"
    out = land(iso)
    assert (out["action"], out["merge_sha"]) == ("landed", "c" * 40), out
    assert tp.state(iso["state"])["landed_sha"] == "c" * 40


@pytest.mark.parametrize("view", [
    {"isDraft": True}, {"mergeable": "CONFLICTING"}, {"mergeStateStatus": "BLOCKED"},
    {"reviewDecision": "CHANGES_REQUESTED"}, {"statusCheckRollup": []}, {"headRefOid": "d" * 40},
    {"statusCheckRollup": [{"context": "external/scan", "state": "FAILURE"}]},
    {"statusCheckRollup": [{"name": "test", "workflowName": "Verify", "conclusion": "CANCELLED",
                            "detailsUrl": "https://github.com/acme/app/actions/runs/100/job/1"}]},
])
def test_githubs_own_view_can_still_forbid_the_repair(tmp_path, monkeypatch, view):
    fx, iso, edge = make(tmp_path, monkeypatch)
    red(edge)
    edge.view = view
    out = land(iso)
    assert (out["action"], out["kind"]) == ("land-parked", "pr-not-merged") and not edge.ran(), out


# --- who is to blame ----------------------------------------------------------------------

def test_red_ci_on_a_green_base_returns_the_repair_round(tmp_path, monkeypatch):
    fx, iso, edge = built(tmp_path, monkeypatch)
    red(edge)
    out = land(iso)
    assert (out["action"], out["round"], out["max_rounds"]) == ("land-repair", 1, 3), out
    add = out["add_session"]
    assert (add["sid"], add["gates"], add["task_class"]) == ("lr1", ["code-review-gate"], "agentic_build")
    assert "start" not in out and "start_pending" not in tp.state(iso["state"])
    assert out["failing"][0]["tests"] == ["tests/a.py::test_x"] and "tests/a.py::test_x" in add["prompt"]
    [listed] = [c for c in edge.ran() if c[2] == "list"]
    for flag, value in (("--branch", "main"), ("--event", "push"), ("--workflow", "9"),
                        ("--status", "completed"), ("--limit", "1")):
        assert listed[listed.index(flag) + 1] == value
    assert "--commit" not in listed, "a harvest tip has no run of its own"
    assert land(iso) == out, "the same code is the same round"
    done = tp.events(iso["plan_dir"], "plan_land_complete")
    assert [d["outcome"] for d in done] == ["repair", "repair"]


@pytest.mark.parametrize("conclusion,base,kind", [
    ("failure", {"test": ["tests/a.py::test_x", "tests/a.py::test_y"]}, "gate-inherited"),
    ("failure", {"test": ["tests/a.py::test_y"]}, "gate-base-differs"),
    ("failure", {"lint": []}, "gate-base-differs"),
    ("cancelled", {}, "gate-base-unknown"),
])
def test_a_red_base_parks_by_what_it_fails(tmp_path, monkeypatch, conclusion, base, kind):
    fx, iso, edge = make(tmp_path, monkeypatch)
    red(edge)
    edge.base_conclusion, edge.jobs["50"] = conclusion, base
    out = land(iso)
    assert (out["action"], out["kind"]) == ("land-parked", kind), out
    assert "repair" not in tp.state(iso["state"]) or not tp.state(iso["state"])["repair"].get("rounds")


@pytest.mark.parametrize("mine,base,kind", [
    ({"test": []}, {"test": []}, "gate-base-unknown"),
    ({"test": []}, {"test": ["tests/a.py::test_y"]}, "gate-base-unknown"),
    ({"test": [], "lint": []}, {"test": []}, "gate-base-differs"),
])
def test_a_job_name_alone_never_proves_an_inherited_failure(tmp_path, monkeypatch, mine, base, kind):
    fx, iso, edge = make(tmp_path, monkeypatch)
    red(edge)
    edge.base_conclusion, edge.jobs["100"], edge.jobs["50"] = "failure", mine, base
    out = land(iso)
    assert (out["action"], out.get("kind")) == ("land-parked", kind), out


@pytest.mark.parametrize("twins", [{"100"}, {"50"}])
def test_two_jobs_with_one_name_are_never_proof_of_an_inherited_failure(tmp_path, monkeypatch, twins):
    fx, iso, edge = make(tmp_path, monkeypatch)
    red(edge)
    edge.base_conclusion, edge.twins = "failure", twins
    out = land(iso)
    assert out["action"] == "land-parked" and out["kind"] != "gate-inherited", out


@pytest.mark.parametrize("script,action,kind", [
    ('test ! -f src/feature.py || { echo "FAILED t.py::a - x"; exit 1; }', "land-repair", None),
    ('echo "FAILED t.py::a - x"; exit 1', "land-parked", "gate-inherited"),
    ('test -f src/feature.py && echo "FAILED t.py::a - x" || echo "FAILED t.py::b - x"; exit 1',
     "land-parked", "gate-base-differs"),
])
def test_a_red_local_gate_is_compared_with_the_base(tmp_path, monkeypatch, script, action, kind):
    fx, iso, edge = built(tmp_path, monkeypatch, gates={"marker-gate": tp.gate(script)})
    out = land(iso)
    assert (out["action"], out.get("kind")) == (action, kind), out
    assert not edge.helper
    assert not [p for p in (Path(fx["root"]) / ".worktrees").glob("*__base-*")]


def test_a_red_review_gate_is_repaired_without_a_base_run(tmp_path, monkeypatch):
    ran = tmp_path / "ran"
    review = tp.gate(f"echo x >> {ran}; exit 1", env_allowlist=REVIEW_ENV, at_land=True)
    review["argv"].append("llm_review_gate.py")      # what marks a gate as a reviewer
    fx, iso, edge = built(tmp_path, monkeypatch, gates={"llm-review-high": review},
                          plan_gates=("llm-review-high",))
    out = land(iso)
    assert out["action"] == "land-repair" and ran.read_text() == "x\n", out.get("brief")


# --- three rounds -------------------------------------------------------------------------

def test_three_rounds_then_a_park_and_an_open_round_blocks_the_merge(tmp_path, monkeypatch):
    fx, iso, edge = built(tmp_path, monkeypatch)
    plan_dir = iso["plan_dir"]
    for n in (1, 2, 3):
        fix.work(iso["tree"], "src/feature.py", f"F = {n}0\n", msg=f"change {n}")
        red(edge)
        out = land(iso)
        assert (out["action"], out["round"], out["add_session"]["sid"]) == ("land-repair", n, f"lr{n}"), out
        add = out["add_session"]
        pm.add_session(plan_dir, **{**add, "new_items": [json.dumps(i) for i in add["new_items"]]})
        edge.helper_exit = 0
        blocked = land(iso)
        assert blocked["kind"] == "repair-in-progress" and not edge.merged, blocked
        assert inproc_cli("retire-session", plan_dir, "--session", f"lr{n}", "--reason", "done")[0] == 0
    fix.work(iso["tree"], "src/feature.py", "F = 40\n", msg="change 4")
    red(edge)
    out = land(iso)
    assert (out["action"], out["kind"], out["rounds"]) == ("land-parked", "repair-exhausted", 3), out
    assert tp.state(iso["state"])["restart_reason"] == "repair-round"


# --- a merge a person made ----------------------------------------------------------------

def merged_by_hand(tmp_path, monkeypatch):
    """A ready pull request, then merged on the remote by someone else."""
    fx, iso, edge = make(tmp_path, monkeypatch)
    (iso["plan_dir"] / "kept.md").write_text("x\n")
    assert land(iso, auto=False)["action"] == "pr-ready"
    assert lpr.reconcile_merged_pr(iso["plan_dir"]) is None, "open is not merged"
    side = tmp_path / "person"
    git(["clone", "-q", str(fx["origin"]), str(side)], tmp_path, check=True)
    git(["-c", "user.name=p", "-c", "user.email=p@x", "merge", "-q", "--no-ff", "-m", "merge pr",
         f"origin/{iso['branch']}"], side, check=True)
    git(["push", "-q", "origin", "main"], side, check=True)
    edge.merged = git(["rev-parse", "HEAD"], side, check=True)[1]
    return fx, iso, edge


def test_a_manual_merge_is_finished_and_the_checkout_fast_forwarded(tmp_path, monkeypatch):
    fx, iso, edge = merged_by_hand(tmp_path, monkeypatch)
    root, plan_dir = Path(fx["root"]), iso["plan_dir"]
    events_before = (plan_dir / "run.ndjson").read_text()
    out = lpr.reconcile_merged_pr(plan_dir)
    assert (out["action"], out["merge_sha"]) == ("landed", edge.merged), out
    assert out["checkout"]["status"] == "fast-forwarded", out["checkout"]
    assert git(["rev-parse", "HEAD"], root)[1] == edge.merged and not iso["tree"].exists()
    assert (plan_dir / "run.ndjson").read_text().startswith(events_before), "no event is lost"
    assert tp.state(iso["state"])["landed_sha"] == edge.merged
    finished = tp.sj.load_dict((iso["state"].parent / "finish.json").read_text())
    assert finished["finished_at"] and finished["landed_sha"] == edge.merged
    assert not registry_plans._finish_unfinished(plan_dir)
    done = [d["outcome"] for d in tp.events(plan_dir, "plan_land_complete")]
    assert done == ["pr-ready", "landed"]
    calls = len(edge.gh_calls)
    assert lpr.reconcile_merged_pr(plan_dir)["action"] == "landed" and len(edge.gh_calls) == calls
    assert [d["outcome"] for d in tp.events(plan_dir, "plan_land_complete")] == done


@pytest.mark.parametrize("queued", [False, True])
def test_a_pr_merged_by_someone_else_is_seen_without_a_second_push_or_pr(tmp_path, monkeypatch, queued):
    fx, iso, edge = make(tmp_path, monkeypatch)
    edge.helper_exit = 4 if queued else 0
    assert land(iso, auto=queued)["action"] == ("pr-queued" if queued else "pr-ready")
    head, made = tp.pushed(fx, iso), len(edge.made)
    edge.merged = "c" * 40
    assert land(iso)["action"] == "landed"
    assert tp.pushed(fx, iso) in (head, None) and len(edge.made) == made


def test_a_merged_pr_with_another_head_is_not_accepted(tmp_path, monkeypatch):
    fx, iso, edge = merged_by_hand(tmp_path, monkeypatch)
    edge.head = "d" * 40
    brokers = [fake_broker(d) for d in (iso["tree"], tmp_path)]
    try:
        out = lpr.reconcile_merged_pr(iso["plan_dir"])
        assert (out["action"], out["kind"]) == ("land-parked", "pr-merged-unexpected"), out
        assert iso["tree"].exists() and not tp.state(iso["state"]).get("landed_sha")
        assert brokers[0].wait(timeout=10) and brokers[1].poll() is None, "only this plan's broker stops"
    finally:
        for b in brokers:
            b.kill()


def fake_broker(cwd):
    """A process whose command line reads like a Codex companion broker serving `cwd`."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)",
                             "/scripts/app-server-broker.mjs", "serve", "--cwd", str(cwd)])


def test_saved_files_are_not_written_back_into_a_checkout_with_other_edits(tmp_path, monkeypatch):
    fx, iso, edge = merged_by_hand(tmp_path, monkeypatch)
    root, plan_dir = Path(fx["root"]), iso["plan_dir"]
    with monkeypatch.context() as patch:
        die_at(patch, lpm, "git", "before", merging)
        with pytest.raises(Killed):
            lpr.reconcile_merged_pr(plan_dir)
    assert not (plan_dir / "kept.md").exists(), "moved aside"
    mine_in_the_way(root)
    out = lpr.reconcile_merged_pr(plan_dir)
    saved = lpm._saved_dir(lst.context(plan_dir))
    assert out["action"] == "landed" and not (plan_dir / "kept.md").exists(), out
    assert (saved / "_plans/plan-a/kept.md").read_text() == "x\n" and str(saved) in out["message"]
    assert [d["outcome"] for d in tp.events(plan_dir, "plan_land_complete")].count("landed") == 1


def mine_in_the_way(root):
    """A local file on a path the merge brings: the checkout may not move over it."""
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "feature.py").write_text("mine, and only here\n")


@pytest.mark.parametrize("rel", ["src/feature.py", "_plans/plan-a/kept.md"])
def test_a_checkout_that_could_lose_something_is_left_untouched(tmp_path, monkeypatch, rel):
    fx, iso, edge = merged_by_hand(tmp_path, monkeypatch)
    root = Path(fx["root"])
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text("mine, and only here\n")
    head = git(["rev-parse", "HEAD"], root)[1]
    manifest = (iso["plan_dir"] / "manifest.json").read_bytes()
    out = lpr.reconcile_merged_pr(iso["plan_dir"])
    checkout = out["checkout"]
    assert out["action"] == "landed" and checkout["status"] == "blocked" and rel in checkout["blocking"]
    assert "merge --ff-only --no-overwrite-ignore origin/main" in checkout["command"] and checkout["command"] in out["message"]
    assert git(["rev-parse", "HEAD"], root)[1] == head
    assert (root / rel).read_text() == "mine, and only here\n"
    assert (iso["plan_dir"] / "manifest.json").read_bytes() == manifest


# --- a land killed during or after the merge ----------------------------------------------

class Killed(BaseException):
    """The process dies here."""


def die_at(patch, owner, name, when, match=lambda *a: True):
    real = getattr(owner, name)

    def dying(*a, **kw):
        if not match(*a):
            return real(*a, **kw)
        if when == "after":
            real(*a, **kw)
        raise Killed

    patch.setattr(owner, name, dying)


def merging(argv, *_):
    return argv[:2] == ["merge", "--ff-only"]


def landed_event(plan_dir, event, *_):
    return event == "plan_land_complete"


@pytest.mark.parametrize("owner,name,when,match", [
    (lpm.lst, "save", "before", lambda p, c, st: st.get("state") == "landed"),
    (lpm.lst, "save", "after", lambda p, c, st: st.get("state") == "landed"),
    (rsi, "log_event", "before", landed_event),
    (rsi, "log_event", "after", landed_event),
    (lpm.pt, "step_cleanup", "before", lambda *a: True),
    (lpm.pt, "step_cleanup", "after", lambda *a: True),
    (lpm, "git", "before", merging),      # untracked plan files already moved aside
    (lpm, "git", "after", merging),       # merged, the grown event log not yet put back
    (lpm, "_finish_record", "before", lambda ctx, *sha: bool(sha)),
])
def test_a_land_run_again_finishes_from_every_interruption(tmp_path, monkeypatch, owner, name, when, match):
    fx, iso, edge = merged_by_hand(tmp_path, monkeypatch)
    root, plan_dir = Path(fx["root"]), iso["plan_dir"]
    events_before = (plan_dir / "run.ndjson").read_text()
    with monkeypatch.context() as patch:
        die_at(patch, owner, name, when, match)
        with pytest.raises(Killed):
            lpr.reconcile_merged_pr(plan_dir)
    rsi.log_event(plan_dir, "written_after_the_kill")      # as a dying run's own `finally` may
    for _ in range(2):
        out = land(iso)
        assert (out["action"], out["merge_sha"]) == ("landed", edge.merged), out
        assert not iso["tree"].exists() and git(["rev-parse", "HEAD"], root)[1] == edge.merged
        finished = tp.sj.load_dict((iso["state"].parent / "finish.json").read_text())
        assert finished["finished_at"] and finished["landed_sha"] == edge.merged
        done = [d["outcome"] for d in tp.events(plan_dir, "plan_land_complete")]
        assert done.count("landed") == 1, done
        log = (plan_dir / "run.ndjson").read_text()
        assert log.startswith(events_before) and log.count("written_after_the_kill") == 1, "no event is lost"
        assert (plan_dir / "kept.md").read_text() == "x\n"


def test_recovery_never_overwrites_a_plan_file_made_again_since(tmp_path, monkeypatch):
    fx, iso, edge = merged_by_hand(tmp_path, monkeypatch)
    plan_dir = iso["plan_dir"]
    with monkeypatch.context() as patch:
        die_at(patch, lpm, "git", "before", merging)
        with pytest.raises(Killed):
            lpr.reconcile_merged_pr(plan_dir)
    (plan_dir / "kept.md").write_text("made again\n")     # untracked: git diff does not see it
    out = lpr.reconcile_merged_pr(plan_dir)
    saved = lpm._saved_dir(lst.context(plan_dir))
    assert out["action"] == "landed" and (plan_dir / "kept.md").read_text() == "made again\n", out
    assert (saved / "_plans/plan-a/kept.md").read_text() == "x\n" and str(saved) in out["message"]


def test_a_failed_fetch_is_reported_with_the_manual_command(tmp_path, monkeypatch):
    fx, iso, edge = merged_by_hand(tmp_path, monkeypatch)
    root = Path(fx["root"])
    head = git(["rev-parse", "HEAD"], root)[1]
    git(["remote", "set-url", "origin", str(tmp_path / "gone.git")], root, check=True)
    out = lpr.reconcile_merged_pr(iso["plan_dir"])
    checkout = out["checkout"]
    assert out["action"] == "landed" and checkout["status"] == "fetch-failed", checkout
    assert "gone.git" in out["message"] and "merge --ff-only --no-overwrite-ignore origin/main" in checkout["command"]
    assert checkout["command"] in out["message"] and git(["rev-parse", "HEAD"], root)[1] == head
    assert checkout["command"] in (iso["plan_dir"] / "LAND_NOTICE.txt").read_text()
    odd = lpm.safe_fast_forward({**lst.context(iso["plan_dir"]), "remote": "o r"}, "offline")["command"]
    assert {"o r", "o r/main"} <= set(shlex.split(odd)), odd


def test_a_manual_merge_after_a_red_local_gate_is_not_accepted(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"marker-gate": tp.gate("! test -f src/feature.py")})
    assert land(iso)["action"] != "landed"
    edge.merged = "c" * 40                              # a person merges the pushed head anyway
    out = land(iso)
    assert (out["action"], out.get("kind")) == ("land-parked", "pr-merged-unexpected"), out
    assert "local gate" in out["brief"] and iso["tree"].exists()


def test_a_manual_merge_after_an_owners_on_box_answer_is_accepted(tmp_path, monkeypatch):
    review = tp.gate("echo 'VERIFIER: on_box_human'; exit 2", indeterminate_exit=2)
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"marker-gate": review})
    assert land(iso)["kind"] == "gate-on-box-verification"
    edge.merged = "c" * 40
    assert land(iso)["kind"] == "pr-merged-unexpected", "no answer yet"
    st = tp.state(iso["state"])
    st["on_box_gates"] = {"marker-gate": {"outcome": "verified-on-box", "gate_key": st["gate_key"]}}
    iso["state"].write_text(json.dumps(st))
    assert land(iso)["action"] == "landed"


@pytest.mark.parametrize("when", ["before-the-merge", "after-the-print"])
def test_a_checkout_that_switches_branch_is_never_caught_up(tmp_path, monkeypatch, when):
    fx, iso, edge = merged_by_hand(tmp_path, monkeypatch)
    root = Path(fx["root"])
    head = git(["rev-parse", "HEAD"], root)[1]

    def switch():
        git(["checkout", "-q", "-b", "other"], root, check=True)
    if when == "before-the-merge":
        real = lpm._removable
        monkeypatch.setattr(lpm, "_removable", lambda *a: (switch(), real(*a))[1])
        out = lpr.reconcile_merged_pr(iso["plan_dir"])
        assert out["checkout"]["status"] == "ff-failed", out["checkout"]
    else:
        mine_in_the_way(root)
        command = lpr.reconcile_merged_pr(iso["plan_dir"])["checkout"]["command"]
        (root / "src" / "feature.py").unlink()
        (root / "_plans").rename(tmp_path / "record-aside")
        switch()
        assert subprocess.run(command, shell=True, check=False).returncode != 0, command
    assert git(["rev-parse", "HEAD"], root)[1] == head and (when != "before-the-merge" or (iso["plan_dir"] / "kept.md").is_file())


def test_land_repair_prompts_ignore_not_blocking_findings():
    import land_repair as lr_local
    failing = [{"gate": "llm-review-high", "tests": [], "excerpt": "not blocking: x.py:1", "log": "/tmp/x.log"}]
    pr_prompt = lpr._prompt(1, "abc123", failing)
    loc_prompt = lr_local._prompt(1, {"expected": "abc123", "head": "def456"}, failing)
    for prompt in (pr_prompt, loc_prompt):
        assert "not blocking" in prompt and "blocking findings only" in prompt, prompt


def test_a_project_without_the_fast_gate_gets_a_repair_session_without_it(tmp_path, monkeypatch):
    """The bundled default of that name always fails, so the repair could never pass its check."""
    fx, iso, edge = built(tmp_path, monkeypatch, gates={"other-gate": tp.gate("true")})
    red(edge)
    out = land(iso)
    assert out["action"] == "land-repair" and out["add_session"]["gates"] == [], out
