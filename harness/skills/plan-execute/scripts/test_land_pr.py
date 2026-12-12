"""The PR Lane (land_pr.py): real git against a local bare origin; only `gh`, the merge helper
and the remote's URL are faked, at the subprocess edge."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import _land_fixture as fix  # noqa: E402
import land  # noqa: E402
import land_lane as ll  # noqa: E402
import land_pr  # noqa: E402
import land_pr_body as lpb  # noqa: E402
import land_state as lst  # noqa: E402
import safe_json as sj  # noqa: E402
import ship_locks as sl  # noqa: E402
from worktree import git  # noqa: E402

GH_URL = "git@github.com:acme/app.git"
PR_URL = "https://github.com/acme/app/pull/7"
WORKFLOW = "name: Verify\non:\n  pull_request:\njobs: {}\n"


class Edge:
    """The outside world: GitHub (through `gh`) and the merge helper. Everything else is real."""

    def __init__(self, state_path):
        self.state_path = state_path
        self.prs, self.made, self.helper, self.gh_calls = [], [], [], []
        self.helper_exit, self.helper_out = 0, f"merge-when-green: MERGED {PR_URL} as {'c' * 40} (PR head x)\n"
        self.state, self.rows = "active", {}   # rows: more workflows GitHub lists, path -> state
        self.url, self.at_list = PR_URL, lambda: None   # at_list: runs between the push and the gates
        self.at_merge = None   # land.json and the gate log, as they were when the helper was called
        self.merged = None     # the merge commit GitHub reports once the pull request is merged
        self.head = None       # the merged pull request's head, when it is not the reviewed commit
        self.is_private = True
        self.repo_view_rc = 0

    def pr(self, **kw):
        return {"number": 7, "url": self.url, "baseRefName": "main", "isDraft": False,
                "isCrossRepository": False, **kw}

    def gh(self, argv):
        self.gh_calls.append(argv)
        if argv[1] == "api":
            rows = {".github/workflows/verify.yml": self.state, **self.rows}
            return 0, "".join(json.dumps({"path": p, "state": s}) + "\n" for p, s in rows.items())
        if argv[1] == "repo" and argv[2] == "view":
            if self.repo_view_rc != 0:
                return self.repo_view_rc, ""
            if self.is_private is None:
                return 0, "{}\n"
            return 0, json.dumps({"isPrivate": self.is_private}) + "\n"
        verb = argv[2]
        if verb == "list":
            self.at_list()
            return 0, "".join(json.dumps(p) + "\n" for p in self.prs)
        if verb == "create":
            self.made.append(argv)
            return 0, self.url + "\n"
        if verb == "view":
            seen = {"state": "OPEN"}
            if self.merged:
                head = self.head or state(self.state_path).get("reviewed_sha")
                seen = {"state": "MERGED", "mergeCommit": {"oid": self.merged}, "headRefOid": head}
            return 0, json.dumps(self.pr(**seen)) + "\n"
        raise AssertionError(f"unexpected gh call: {argv}")

    def merge_helper(self, argv):
        self.helper.append(argv)
        self.at_merge = state(self.state_path)
        if self.helper_exit == 0 and "--dry-run" not in argv:
            self.merged = "c" * 40
        return self.helper_exit, self.helper_out

    def install(self, monkeypatch):
        real = subprocess.run

        def run(argv, *a, **kw):
            if argv[0] == "gh":
                rc, out = self.gh(list(argv))
            elif len(argv) > 1 and str(argv[1]).endswith("merge_when_green.py"):
                rc, out = self.merge_helper(list(argv))
            elif argv[0] == "git" and "get-url" in argv:
                rc, out = 0, GH_URL + "\n"
            else:
                return real(argv, *a, **kw)
            return subprocess.CompletedProcess(argv, rc, out, "")
        monkeypatch.setattr(subprocess, "run", run)
        return self


def state(path):
    return sj.load_dict(path.read_text())


def gate(script, **kw):
    return {"kind": "argv", "argv": ["/bin/sh", "-c", script], "cwd": ".", "timeout": 120, **kw}


def make(tmp_path, monkeypatch, *, gates=None, plan_gates=("marker-gate",), workflow=WORKFLOW, session=None):
    fx = fix.build_repo(tmp_path, gates=gates or {}, plan_gates=plan_gates)
    root, plan_dir = fx["root"], fx["plans"]["plan-a"]
    if workflow:
        fix.work(root, ".github/workflows/verify.yml", workflow, "ci")
        git(["push", "-q", "origin", "main"], root, check=True)
    if session:
        manifest = json.loads((plan_dir / "manifest.json").read_text())
        manifest["sessions"][0].update(session)
        (plan_dir / "manifest.json").write_text(json.dumps(manifest))
    iso = fix.isolate(fx, "plan-a")
    fix.work(iso["tree"], "src/feature.py", "F = 1\n")
    iso["state"] = lst.state_path(root, "plan-a")
    return fx, iso, Edge(iso["state"]).install(monkeypatch)


def events(plan_dir, name):
    rows, _ = sj.load_rows((plan_dir / "run.ndjson").read_text())
    return [r for r in rows if r.get("event") == name or r.get("type") == name]


def pushed(fx, iso):
    rc, out, _ = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{iso['branch']}"], fx["origin"])
    return out if rc == 0 else None


# --- the straight path --------------------------------------------------------------------

def test_auto_lands_the_reviewed_commit_and_records_the_pr_first(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    for name in ("LAND_NOTICE.txt", "_worktrees/x.json", "kept.md"):
        (iso["plan_dir"] / name).parent.mkdir(exist_ok=True)
        (iso["plan_dir"] / name).write_text("{}\n")
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "landed" and out["merge_sha"] == "c" * 40, out
    head = pushed(fx, iso)
    assert head == out["reviewed_sha"] and len(edge.made) == 1
    argv = edge.helper[0]
    assert argv[argv.index("--expect-head") + 1] == head and argv[-1] == PR_URL
    assert argv[argv.index("--expect-base") + 1] == "main"
    assert "--no-land-wait" not in argv and "--dry-run" not in argv and len(edge.helper) == 1
    assert (edge.at_merge["pr_url"], edge.at_merge["pr_number"], edge.at_merge["reviewed_sha"]) == (PR_URL, 7, head)
    assert not iso["tree"].exists(), "a merged plan's worktree is removed"
    tracked = git(["ls-tree", "-r", "--name-only", head, "_plans/plan-a"], fx["origin"], check=True)[1]
    assert "_plans/plan-a/kept.md" in tracked
    assert not [n for n in ("LAND_NOTICE", "_worktrees", ".land-run.lock") if n in tracked]
    start, done = events(iso["plan_dir"], "plan_land_start"), events(iso["plan_dir"], "plan_land_complete")
    assert len(start) == len(done) == 1 and start[0]["lane"] == "pr" and done[0]["outcome"] == "landed"
    assert (done[0]["reviewed_sha"], done[0]["pr_url"]) == (head, PR_URL)
    assert sl.held_ship_locks(iso["plan_dir"]) in ([], {}), "the PR Lane takes no land lease"


def test_review_gate_sees_the_base_and_exclusions_after_the_push(tmp_path, monkeypatch):
    seen = tmp_path / "seen"
    script = (f'echo "$PLAN_EXECUTE_REVIEW_BASE|$PLAN_EXECUTE_REVIEW_EXCLUDE" > {seen}; '
              f'git --git-dir={tmp_path}/origin.git rev-parse refs/heads/plan/plan-a >> {seen}')
    review = gate(script, env_allowlist=["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"],)
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"llm-review-high": review},
                         plan_gates=("llm-review-high",))
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    env, remote_head = seen.read_text().splitlines()
    base, excluded = env.split("|")
    assert base == fix.origin_main(fx) and base != out["reviewed_sha"]
    assert "_plans/plan-a" in excluded and remote_head == out["reviewed_sha"]


@pytest.mark.parametrize("extra", [
    {"ci_covered_by_workflow": "verify.yml"}, {}, {"land_covered_by": "full-suite-gate"}])
def test_the_pr_lane_never_skips_a_local_gate(tmp_path, monkeypatch, extra):
    """Neither a workflow's name nor the Local Lane's `land_covered_by` cover skips a gate here."""
    gates = {"ci-check": gate("exit 1", **extra), "full-suite-gate": gate("true", at_land=True)}
    fx, iso, edge = make(tmp_path, monkeypatch, plan_gates=("ci-check",), gates=gates)
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    # The gate is red on the base too, silently, so nothing proves who broke it.
    assert (out["action"], out["kind"]) == ("land-parked", "gate-base-differs") and not edge.helper, out


# --- nothing merges unless every condition holds ------------------------------------------

@pytest.mark.parametrize("script,kind", [
    ("exit 1", "gate-base-differs"),
    ("echo 'VERIFIER: on_box_human'; exit 2", "gate-on-box-verification"),
    ("exit 2", "gate-indeterminate"),
])
def test_the_helper_is_never_called_while_a_gate_is_not_green(tmp_path, monkeypatch, script, kind):
    review = gate(script, indeterminate_exit=2,
                  env_allowlist=["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"])
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"llm-review-high": review},
                         plan_gates=("llm-review-high",))
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out["kind"]) == ("land-parked", kind), out
    assert not edge.helper and pushed(fx, iso), "pushed for CI, never merged"
    done = events(iso["plan_dir"], "plan_land_complete")
    assert [(d["outcome"], d["park_reason"]) for d in done] == [("parked", kind)]


def test_a_verified_on_box_review_leaves_the_merge_to_a_person(tmp_path, monkeypatch):
    review = gate("echo 'VERIFIER: on_box_human'; exit 2", indeterminate_exit=2,
                  env_allowlist=["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"])
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"llm-review-high": review},
                         plan_gates=("llm-review-high",))
    assert land_pr.land_pr(iso["plan_dir"], auto=True)["kind"] == "gate-on-box-verification"
    st = state(iso["state"])
    st["on_box_gates"] = {"llm-review-high": {"gate_id": "llm-review-high", "outcome": "verified-on-box",
                                              "gate_key": st["gate_key"]}}
    iso["state"].write_text(json.dumps(st))
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "pr-ready" and "on-box" in out["held"], out
    assert all("--dry-run" in a for a in edge.helper)
    fix.work(iso["tree"], "src/feature.py", "F = 2\n")   # new code: the old answer does not cover it
    assert land_pr.land_pr(iso["plan_dir"], auto=True)["kind"] == "gate-on-box-verification"
    assert len(edge.helper) == 1


@pytest.mark.parametrize("first", ["parked", "another-gate-red", "the-gate-moves-the-tree"])
def test_no_retry_auto_merges_after_an_on_box_park(tmp_path, monkeypatch, first):
    """The reviewer refuses once, then passes: the same land still leaves the merge to a person."""
    dirty = "echo x > junk; " if first == "the-gate-moves-the-tree" else ""
    once = f"test -e {tmp_path}/a && exit 0; touch {tmp_path}/a; "
    gates = {"llm-review-high": gate(
        once + dirty + "echo 'VERIFIER: on_box_human'; exit 2", indeterminate_exit=2,
        env_allowlist=["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"])}
    if first == "another-gate-red":
        gates["other"] = gate(f"test -e {tmp_path}/b && exit 0; touch {tmp_path}/b; exit 1")
    fx, iso, edge = make(tmp_path, monkeypatch, gates=gates, plan_gates=tuple(gates))
    kind = {"parked": "gate-on-box-verification", "another-gate-red": "gate-failed",
            "the-gate-moves-the-tree": "head-moved"}[first]
    assert land_pr.land_pr(iso["plan_dir"], auto=True)["kind"] == kind
    (iso["tree"] / "junk").unlink(missing_ok=True)
    reviewed = state(iso["state"])["reviewed_sha"]
    for n, auto in enumerate((True, False, True)):
        (iso["plan_dir"] / f"note{n}.md").write_text("x\n")   # a new record commit, the same code
        out = land_pr.land_pr(iso["plan_dir"], auto=auto)
        assert out["action"] == "pr-ready" and "on-box" in out["held"], out
        assert out["reviewed_sha"] != reviewed
    assert edge.helper and all("--dry-run" in a for a in edge.helper)


def test_an_on_box_park_from_another_lane_holds_the_merge(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    ctx = lst.context(iso["plan_dir"])
    lst.park(iso["plan_dir"], ctx, lst.new_state(ctx), "gate-on-box-verification", "no model",
             on_box=["llm-review-high"])
    lst.park(iso["plan_dir"], ctx, state(iso["state"]), "gate-failed", "red")   # a later park overwrites it
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "pr-ready" and "on-box" in out["held"], out


@pytest.mark.parametrize("answer", ["the-owner-answers-the-park", "a-person-merges-after-one-answer"])
def test_no_model_gate_runs_after_an_on_box_verdict(tmp_path, monkeypatch, answer):
    """A human has to read this tree; deterministic gates still run. The review gates no model was
    asked are on-box too: the owner's answer covers them, and a merge without it is not accepted."""
    model, plain = tmp_path / "model", tmp_path / "plain"
    refuse = gate("echo 'VERIFIER: on_box_human'; exit 2", indeterminate_exit=2,
                  env_allowlist=["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"])
    other = gate(f"touch {model}")
    other["argv"].append("llm_review_gate.py")      # what marks a gate as a reviewer
    gates = {"llm-review-high": refuse, "m-model": other, "n-skill": {"kind": "skill", "skill": "review"},
             "z-test": gate(f"touch {plain}")}
    fx, iso, edge = make(tmp_path, monkeypatch, gates=gates, plan_gates=tuple(gates))
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out.get("kind") == "gate-on-box-verification", out
    assert not model.exists() and plain.exists()
    assert sorted(out["on_box"]) == ["llm-review-high", "m-model", "n-skill"], out
    if answer == "the-owner-answers-the-park":
        out = land.CLI["land-verify"](str(iso["plan_dir"]), SimpleNamespace(decision="verified-on-box", note="read"))
        assert out["action"] == "pr-ready" and "on-box" in out["held"], out
        assert not model.exists(), "no model reads the tree after the owner's answer either"
        return
    st = state(iso["state"])
    st["on_box_gates"] = {"llm-review-high": {"gate_id": "llm-review-high", "outcome": "verified-on-box",
                                              "gate_key": st["gate_key"]}}
    iso["state"].write_text(json.dumps(st))
    edge.merged = "c" * 40
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out.get("kind") == "pr-merged-unexpected" and "m-model" in out["brief"], out


@pytest.mark.parametrize("verb", ["land-record", "land-verify"])
def test_the_owners_answer_continues_in_the_pr_lane(tmp_path, monkeypatch, verb):
    if verb == "land-record":
        gates = {"my-gate": {"kind": "skill", "skill": "review"}}
        answer = SimpleNamespace(gate="my-gate", status="passed", findings_count=None, result_file=None)
    else:
        gates = {"my-gate": gate("echo 'VERIFIER: on_box_human'; exit 2", indeterminate_exit=2)}
        answer = SimpleNamespace(decision="verified-on-box", note="read it")
    fx, iso, edge = make(tmp_path, monkeypatch, gates=gates, plan_gates=("my-gate",))
    land_pr.land_pr(iso["plan_dir"], auto=True)
    out = land.CLI[verb](str(iso["plan_dir"]), answer)
    assert out["action"] == ("landed" if verb == "land-record" else "pr-ready"), out
    assert out["pr_url"] == PR_URL and out["recorded"]


@pytest.mark.parametrize("scoped", [False, True])
def test_only_a_gate_that_leaves_the_plan_record_out_reuses_its_pass(tmp_path, monkeypatch, scoped):
    """The record (its event log too) changes on every land, so a gate that may read it runs again."""
    ran = tmp_path / "ran"
    env = {"env_allowlist": ["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"]} if scoped else {}
    gates = {"reader": gate(f"echo x >> {ran}; grep -qs planted-line _plans/plan-a/run.ndjson && exit 1; true", **env)}
    fx, iso, edge = make(tmp_path, monkeypatch, gates=gates, plan_gates=("reader",))
    for _ in range(2):          # only the run log grew
        assert land_pr.land_pr(iso["plan_dir"])["action"] == "pr-ready"
    assert ran.read_text() == ("x\n" if scoped else "x\nx\n")
    if not scoped:
        with (iso["plan_dir"] / "run.ndjson").open("a") as log:
            log.write('{"event": "planted-line"}\n')  # not hex: "bad" also matched a random sha in the log
        assert land_pr.land_pr(iso["plan_dir"])["action"] != "pr-ready"


@pytest.mark.parametrize("move", [["commit", "-q", "--allow-empty", "-m", "moved"], None])
def test_no_gate_starts_on_a_checkout_that_is_not_the_reviewed_commit(tmp_path, monkeypatch, move):
    ran = tmp_path / "ran"
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"marker-gate": gate(f"touch {ran}")})
    edge.at_list = lambda: (git(move, iso["tree"], check=True) if move
                            else (iso["tree"] / "src/feature.py").write_text("F = 2\n"))
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["kind"] == "head-moved" and not ran.exists() and not edge.helper, out


@pytest.mark.parametrize("existing", [False, True])
def test_the_pr_url_may_spell_the_repo_in_githubs_capitals(tmp_path, monkeypatch, existing):
    fx, iso, edge = make(tmp_path, monkeypatch)
    edge.url = "https://github.com/Acme/App/pull/7"
    edge.prs = [edge.pr()] if existing else []
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "landed" and out["pr_url"] == edge.url, out


@pytest.mark.parametrize("auto,session", [
    (False, None),
    (True, {"dispatch": {"requires_human_checkpoint": True}}),
    (True, {"post_session": {"require_human_checkpoint": True}}),
])
def test_without_auto_or_after_a_checkpoint_the_helper_only_waits(tmp_path, monkeypatch, auto, session):
    fx, iso, edge = make(tmp_path, monkeypatch, session=session)
    out = land_pr.land_pr(iso["plan_dir"], auto=auto)
    if auto and session:
        # RL-02: under --auto, open human checkpoints block BEFORE _publish (never push a PR branch).
        assert out["action"] == "land-parked" and out["kind"] == "auto-land-checkpoint-open", out
        assert "--no-auto-land" in out["brief"], out
        assert not edge.made and not edge.helper
        return
    assert out["action"] == "pr-ready" and out["pr_url"] == PR_URL and out["checks_green"], out
    assert len(edge.helper) == 1 and "--dry-run" in edge.helper[0]
    assert events(iso["plan_dir"], "plan_land_complete")[0]["outcome"] == "pr-ready"


@pytest.mark.parametrize("prs", [[{"isDraft": True}], [{"baseRefName": "dev"}]])
def test_a_draft_or_wrong_base_pr_parks(tmp_path, monkeypatch, prs):
    fx, iso, edge = make(tmp_path, monkeypatch)
    edge.prs = [edge.pr(**p) for p in prs]
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["kind"] == "pr-unusable" and not edge.helper and not edge.made, out


def test_an_open_ready_pr_is_reused(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    edge.prs = [edge.pr()]
    assert land_pr.land_pr(iso["plan_dir"], auto=True)["action"] == "landed"
    assert not edge.made
    assert not [c for c in edge.gh_calls if len(c) > 2 and c[1] == "pr" and c[2] == "edit"], (
        "reusing an existing open PR must preserve its existing body"
    )


@pytest.mark.parametrize("code,said,action,kind", [
    (1, "merge-when-green: NO MERGE x: head commit moved", "land-parked", "head-moved"),
    (1, "merge-when-green: NO MERGE x: draft", "land-parked", "pr-not-merged"),
    (1, "merge-when-green: NO MERGE x: base branch moved", "land-parked", "pr-unusable"),
    (2, "timed out", "land-parked", "pr-not-merged"),
    (4, "queued", "pr-queued", None),
    (1, "merge-when-green: NO MERGE x: merge not confirmed, needs a person: GitHub reports OPEN", "land-parked", "pr-not-merged"),
])
def test_the_helper_answer_decides_the_outcome(tmp_path, monkeypatch, code, said, action, kind):
    fx, iso, edge = make(tmp_path, monkeypatch)
    edge.helper_exit, edge.helper_out = code, said + "\n"
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("kind")) == (action, kind), out


@pytest.mark.parametrize("moves", ["once", "every-time"])
def test_a_base_that_moved_after_the_gates_is_not_merged(tmp_path, monkeypatch, moves):
    ran = tmp_path / "ran"
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"marker-gate": gate(f"echo x >> {ran}")})
    helper, moved = edge.merge_helper, []

    def bound(argv):        # the real helper's rule: the base tip must be the commit the gates ran on
        if not moved or moves == "every-time":
            moved.append(fix.main_side(fx, f"src/other{len(moved)}.py", "O = 1\n"))   # after the gates
        if argv[argv.index("--expect-base-sha") + 1] != fix.origin_main(fx):
            edge.helper.append(argv)
            return 1, "merge-when-green: NO MERGE x: base commit moved\n"
        return helper(argv)
    edge.merge_helper = bound
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    bases = [a[a.index("--expect-base-sha") + 1] for a in edge.helper]
    done = events(iso["plan_dir"], "plan_land_complete")
    assert len(events(iso["plan_dir"], "plan_land_start")) == len(done) == 1
    if moves == "every-time":
        assert (out["action"], out["kind"]) == ("land-parked", "base-moved") and edge.merged is None, out
        assert len(bases) == land_pr.MAX_BASE_RESTARTS + 1 and done[0]["restart_reason"] == "base-moved"
        return
    assert out["action"] == "landed" and edge.merged, out
    assert len(bases) == 2 and bases[0] != bases[1] == moved[0], bases
    assert ran.read_text() == "x\nx\n", "the gates ran again on the new base"
    assert git(["merge-base", "--is-ancestor", moved[0], out["reviewed_sha"]], fx["origin"])[0] == 0
    assert (done[0]["restarts"], done[0]["restart_reason"]) == (1, "base-moved"), done


def test_a_gate_red_then_green_on_the_same_tree_parks_flaky(tmp_path, monkeypatch):
    green = tmp_path / "green"
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"marker-gate": gate(f"test -e {green}")})
    first = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert first["kind"] == "gate-base-differs", first      # red on the base too: no repair round
    before = state(iso["state"])
    green.touch()
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out["kind"]) == ("land-parked", "gate-flaky") and not edge.helper, out
    after = state(iso["state"])
    assert after["base_sha"] == before["base_sha"]
    changed = git(["diff", "--name-only", before["reviewed_sha"], after["reviewed_sha"]], iso["tree"])[1]
    assert all(p.startswith("_plans/plan-a/") for p in changed.split()), changed
    fix.work(iso["tree"], "src/feature.py", "F = 2\n")    # the plan changes: the hold clears
    assert land_pr.land_pr(iso["plan_dir"], auto=True)["action"] == "landed"


def test_a_gate_that_moves_the_branch_stops_the_merge(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch, plan_gates=("mover",),
                         gates={"mover": gate("git commit -q --allow-empty -m moved")})
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["kind"] == "head-moved" and not edge.helper, out


def test_a_retargeted_pr_is_never_reported_ready(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    edge.helper_exit, edge.helper_out = 1, "merge-when-green: NO MERGE x: base branch moved\n"
    assert land_pr.land_pr(iso["plan_dir"])["kind"] == "pr-unusable"


def test_a_gate_cannot_pass_on_a_checkout_a_later_gate_restores(tmp_path, monkeypatch):
    gates = {"a-edit": gate("echo 'F = 2' > src/feature.py"), "b-check": gate("grep -q 'F = 2' src/feature.py"),
             "c-restore": gate("git checkout -q -- src/feature.py")}
    fx, iso, edge = make(tmp_path, monkeypatch, gates=gates, plan_gates=tuple(gates))
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["kind"] == "head-moved" and "a-edit" in out["brief"] and not edge.helper, out
    assert not state(iso["state"]).get("argv_gates"), "a pass on a changed checkout is never cached"


def test_changed_skill_arguments_drop_the_recorded_pass(tmp_path, monkeypatch):
    skill = {"kind": "skill", "skill": "review", "args": "--old"}
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"my-skill": skill}, plan_gates=("my-skill",))
    first = land_pr.land_pr(iso["plan_dir"], auto=True)
    st = state(iso["state"])
    st["skill_gates"] = {"my-skill": {"outcome": "pass", "gate_key": first["gate_key"]}}
    iso["state"].write_text(json.dumps(st))
    registry = fx["root"] / ".claude" / "eval-gates.json"
    registry.write_text(registry.read_text().replace("--old", "--new"))
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "invoke-skill" and out["args"].startswith("--new") and not edge.helper, out
    # The stop says what already left the machine (2026-12-10: a session reported "pushed no").
    assert out["pushed"] is True and out["pr_url"] == state(iso["state"])["pr_url"], out


def test_a_skill_gate_is_told_the_scope_and_its_pass_is_keyed_on_it(tmp_path, monkeypatch):
    skill = {"kind": "skill", "skill": "review", "args": "--deep"}
    fx, iso, edge = make(tmp_path, monkeypatch, gates={"my-skill": skill}, plan_gates=("my-skill",))
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    base = fix.origin_main(fx)
    assert (out["review_base"], out["review_exclude"]) == (base, ["_plans/plan-a"]), out
    assert out["args"].startswith("--deep") and base in out["args"] and "_plans/plan-a" in out["args"], out
    assert base in out["gate_key"] and "_plans/plan-a" in out["gate_key"], out


def test_a_switched_off_workflow_parks_before_any_push(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    edge.state = "disabled_manually"
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["kind"] == "workflow-disabled" and not pushed(fx, iso) and not edge.helper, out
    assert not events(iso["plan_dir"], "plan_land_start")
    assert events(iso["plan_dir"], "plan_land_complete")[0]["lane"] == "park"


def test_a_switched_off_workflow_that_only_the_plan_record_matches_parks(tmp_path, monkeypatch):
    """The helper waits for every workflow the whole pull request matches, record included."""
    fx, iso, edge = make(tmp_path, monkeypatch)
    fix.main_side(fx, ".github/workflows/records.yml",
                  "name: Records\non:\n  pull_request:\n    paths:\n      - '_plans/**'\njobs: {}\n")
    edge.rows = {".github/workflows/records.yml": "disabled_manually"}
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["kind"] == "workflow-disabled" and "records.yml" in out["brief"], out
    assert not pushed(fx, iso) and not edge.helper


# --- the sync with the default branch -----------------------------------------------------

def test_a_conflict_with_the_default_branch_parks_and_leaves_the_branch_clean(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    fix.work(iso["tree"], "shared.txt", "plan\n")
    fix.main_side(fx, "shared.txt", "main\n")
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["kind"] == "sync-conflict" and out["conflicts"] == ["shared.txt"], out
    assert not git(["status", "--porcelain"], iso["tree"])[1] and not pushed(fx, iso) and not edge.gh_calls


def test_the_lane_is_picked_after_the_default_branch_is_merged_in(tmp_path, monkeypatch):
    """GitHub reads pull_request workflows from the merge ref: one added only on main counts."""
    fx, iso, edge = make(tmp_path, monkeypatch, workflow=None)
    fix.main_side(fx, ".github/workflows/verify.yml", WORKFLOW)
    assert ll.classify_range(iso["tree"], "main")["lane"] == "local"
    assert land_pr.land_pr(iso["plan_dir"], auto=True)["action"] == "landed"


def test_a_repo_without_a_pr_workflow_is_left_to_the_local_lane(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch, workflow=None)
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out["lane"]) == ("lane-not-pr", "local"), out
    assert not pushed(fx, iso) and not events(iso["plan_dir"], "plan_land_complete")


def remote_urls(monkeypatch, urls):
    """Per-remote answers to `git remote get-url` on top of the Edge: {(name, is_push): [url]}."""
    real, calls = subprocess.run, []

    def run(argv, *a, **kw):
        if argv[0] == "git" and "get-url" in argv:
            key = (argv[-1], "--push" in argv)
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, "".join(u + "\n" for u in urls.get(key, [GH_URL])), "")
        if argv[0] == "git":
            calls.append(list(argv))
        return real(argv, *a, **kw)
    monkeypatch.setattr(subprocess, "run", run)
    return calls


@pytest.mark.parametrize("side", ["fetch", "second-push"])
def test_fetch_and_push_that_name_two_repositories_park(tmp_path, monkeypatch, side):
    fx, iso, edge = make(tmp_path, monkeypatch)
    other = "git@github.com:acme/fork.git"
    remote_urls(monkeypatch, {("origin", False): [other]} if side == "fetch"
                else {("origin", True): [GH_URL, other]})
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("kind")) == ("land-parked", "mixed-repository"), out
    assert not pushed(fx, iso) and not edge.made and not edge.helper


def test_one_remote_is_used_for_the_fetch_and_the_push(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    git(["remote", "add", "upstream", str(fx["origin"])], fx["root"], check=True)
    git(["fetch", "-q", "upstream"], fx["root"], check=True)
    calls = remote_urls(monkeypatch, {("origin", True): [GH_URL, "DISABLED://x"]})
    land_pr.land_pr(iso["plan_dir"], auto=True)
    used = {next(a for a in c[c.index(verb) + 1:] if not a.startswith("-"))
            for c in calls for verb in ("fetch", "push") if verb in c}
    assert used == {"upstream"}, used
    reads = [(c[-1], "--push" in c) for c in calls if "get-url" in c]
    resolved = reads.index(("upstream", False))      # the one read that only `one_repository` makes
    assert reads.count(("upstream", False)) == 1 and not reads[resolved + 1:], f"read again: {reads}"


def test_a_plan_tree_switched_during_the_fetch_is_not_merged_into(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    real = land_pr.git
    head = git(["rev-parse", "HEAD"], iso["tree"])[1]
    fix.main_side(fx, "src/other.py", "O = 1\n")

    def switching(args, *a, **kw):
        out = real(args, *a, **kw)
        if args[0] == "fetch":
            git(["checkout", "-q", "-b", "other"], iso["tree"], check=True)
        return out
    monkeypatch.setattr(land_pr, "git", switching)
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out.get("kind") == "plan-branch-not-checked-out", out
    assert git(["rev-parse", "HEAD"], iso["tree"])[1] == head


# --- PR body generation, safety gate, and ship-tail intent threading ----------------------

def _created_body(edge):
    assert len(edge.made) == 1, edge.made
    return edge.made[0][edge.made[0].index("--body") + 1]


def test_pr_body_populated_private_plan_emits_all_sections(tmp_path, monkeypatch):
    fx, iso, edge = make(tmp_path, monkeypatch)
    pdir = iso["plan_dir"]
    (pdir / "spec.json").write_text(json.dumps({
        "title": "Harden sensitive path checks", "subtitle": "Block leaks before PR publication",
        "infographic": {"narrative": "Both plan-execute and ship-tail share one gate."},
    }))
    (pdir / "_decisions").mkdir()
    (pdir / "_decisions" / "01-gate.md").write_text("# Shared egress gate\nUse egress._text_hit on final PR bodies.\n")
    (pdir / "run.ndjson").write_text(json.dumps({"event": "checkpoint_reached", "kind": "pre_dispatch", "ts": "2026-12-01T10:00:00+00:00", "session_ids": ["s01"]}) + "\n")
    (pdir / "_checkpoint_answers.ndjson").write_text(json.dumps({"at": "2026-12-01T10:05:00+00:00", "session": "s01", "answers_checkpoint": "2026-12-01T10:00:00+00:00", "given": True, "answer": "Proceed with option A"}) + "\n")
    (pdir / "_verify_state").mkdir()
    (pdir / "_verify_state" / "s01.findings.ndjson").write_text(json.dumps({"kind": "finding", "fid": "f-open-1", "attempt": 1, "status": "open", "severity": "medium", "file": "src/feature.py", "summary": "Edge case still needs follow-up"}) + "\n")
    (pdir / "_closeouts").mkdir()
    (pdir / "_closeouts" / "s01.json").write_text(json.dumps({"result": "BLOCKED", "owner_call": "Confirm retention window"}))
    (pdir / "run_state.json").write_text(json.dumps({"sessions": {"s01": "BLOCKED"}}))

    assert land_pr.land_pr(pdir, auto=True)["action"] == "landed"
    body = _created_body(edge)
    for expected in (
        "## Intent", "Harden sensitive path checks.", "Block leaks before PR publication.",
        "## Decisions", "Shared egress gate", "Proceed with option A",
        "## Review Conflicts / Open Calls (pre-land-gate snapshot at PR creation)",
        "f-open-1", "Confirm retention window",
    ):
        assert expected in body, f"missing {expected!r} in:\n{body}"


def test_pr_body_reduces_out_of_order_findings_and_skips_invalid_rows(tmp_path):
    pdir = tmp_path / "plan-x"
    (pdir / "_verify_state").mkdir(parents=True)
    (pdir / "manifest.json").write_text(json.dumps({"title": "Order check"}))
    rows = [
        '{"kind": "attempt", "attempt": 1, "note": "metadata"}', "not-json-at-all", '["a", "list"]',
        json.dumps({"kind": "finding", "fid": "", "attempt": 1, "status": "open", "summary": "empty fid"}),
        json.dumps({"kind": "finding", "fid": "f-bad-att", "attempt": True, "status": "open", "summary": "bool attempt"}),
        json.dumps({"kind": "finding", "fid": "f-fixed", "attempt": 2, "status": "fixed", "summary": "Resolved in r2"}),
        json.dumps({"kind": "finding", "fid": "f-fixed", "attempt": 1, "status": "open", "summary": "Stale r1 open"}),
        json.dumps({"kind": "finding", "fid": "f-unver", "attempt": 1, "status": "unverifiable", "summary": "Needs check"}),
    ]
    (pdir / "_verify_state" / "s01.findings.ndjson").write_text("\n".join(rows) + "\n")
    body = lpb.render_plan_pr_body(pdir, {"slug": "plan-x"})
    assert "f-fixed" not in body and "Stale r1 open" not in body and "f-bad-att" not in body
    assert "f-unver" in body and "Needs check" in body


def test_pr_body_omits_retired_answers_and_archived_blockers(tmp_path):
    pdir = tmp_path / "plan-life"
    (pdir / "_closeouts").mkdir(parents=True)
    (pdir / "manifest.json").write_text(json.dumps({
        "title": "Lifecycle check", "sessions": [{"id": s} for s in ("s01", "s02", "s03", "s04")],
    }))
    (pdir / "run.ndjson").write_text("\n".join(
        json.dumps({"event": "checkpoint_reached", "kind": "pre_dispatch", "ts": f"2026-12-01T1{i}:00:00+00:00", "session_ids": [sid]})
        for i, sid in enumerate(("s01", "s02", "s03"))
    ) + "\n")
    (pdir / "_changelog.ndjson").write_text(json.dumps({"op": "redispatch", "session": "s01", "at": "2026-12-01T10:30:00+00:00"}) + "\n")
    (pdir / "_checkpoint_answers.ndjson").write_text("\n".join([
        "corrupt-line", "42",
        json.dumps({"at": "2026-12-01T10:05:00+00:00", "session": "s01", "answers_checkpoint": "2026-12-01T10:00:00+00:00", "given": True, "answer": "Retired answer text"}),
        json.dumps({"at": "2026-12-01T11:05:00+00:00", "session": "s02", "answers_checkpoint": "2026-12-01T11:00:00+00:00", "given": False, "answer": None}),
        json.dumps({"at": "2026-12-01T12:05:00+00:00", "session": "s03", "answers_checkpoint": "2026-12-01T12:00:00+00:00", "given": True, "answer": "Current active answer"}),
    ]) + "\n")
    for fname, payload in (
        ("s01.r1.json", {"owner_call": "Archived blocker"}), ("s02.json", {"owner_call": "Wontfix blocker"}),
        ("s03.json", {"decision_brief": "Done blocker"}), ("s04.json", {"owner_call": "Live awaits-review call"}),
    ):
        (pdir / "_closeouts" / fname).write_text(json.dumps(payload))
    (pdir / "run_state.json").write_text(json.dumps({
        "sessions": {"s01": "BLOCKED", "s02": "WONTFIX", "s03": "DONE", "s04": "AWAITS_REVIEW"},
    }))

    body = lpb.render_plan_pr_body(pdir, {"slug": "plan-life"})
    assert "Retired answer text" not in body and "Archived blocker" not in body
    assert "Wontfix blocker" not in body and "Done blocker" not in body
    assert "resumed without an answer" in body and "Current active answer" in body and "Live awaits-review call" in body


@pytest.mark.parametrize("cause", ["public_repo", "visibility_unverified", "egress_blocked", "egress_error"])
def test_pr_publication_falls_back_when_body_cannot_be_cleared(tmp_path, monkeypatch, cause):
    fx, iso, edge = make(tmp_path, monkeypatch)
    pdir = iso["plan_dir"]
    (pdir / "spec.json").write_text(json.dumps({"title": "Secret-sensitive plan plan-a"}))
    (pdir / "_decisions").mkdir()
    (pdir / "_decisions" / "01-d.md").write_text("# Internal decision\nKeep details private.\n")
    if cause == "public_repo":
        edge.is_private = False
    elif cause == "visibility_unverified":
        edge.repo_view_rc = 1
    elif cause == "egress_blocked":
        monkeypatch.setattr(lpb.egress, "_text_hit", lambda text, name: f"{name} (gitleaks rule generic-api-key, line 1)")
    elif cause == "egress_error":
        monkeypatch.setattr(lpb.egress, "_text_hit", lambda text, name: lpb.egress._NO_GITLEAKS)

    assert land_pr.land_pr(pdir, auto=True)["action"] == "landed"
    body = _created_body(edge)
    assert body == lpb.FALLBACK_BODY and "plan-a" not in body and "Internal decision" not in body
    fb = events(pdir, "pr_body_fallback")
    assert len(fb) == 1 and (fb[0]["route"], fb[0]["reason_code"], fb[0]["pr_url"], fb[0]["pr_number"]) == ("plan-execute-pr", cause, PR_URL, 7)


def test_pr_body_minimal_manifest_only_plan(tmp_path):
    pdir = tmp_path / "plan-min"
    pdir.mkdir()
    (pdir / "manifest.json").write_text(json.dumps({"title": "Minimal manifest plan"}))
    body = lpb.render_plan_pr_body(pdir, {"slug": "plan-min"})
    assert body == "## Intent\n\nMinimal manifest plan." and "## Decisions" not in body and "## Review Conflicts" not in body


def test_pr_body_truncates_oversized_inputs_under_6000_chars(tmp_path):
    pdir = tmp_path / "plan-big"
    for sub in ("_decisions", "_verify_state", "_closeouts"):
        (pdir / sub).mkdir(parents=True)
    (pdir / "spec.json").write_text(json.dumps({"title": "Oversized", "subtitle": "S" * 3000, "infographic": {"narrative": "N" * 4000}}))
    for idx in range(8):
        (pdir / "_decisions" / f"0{idx}.md").write_text(f"# Decision {idx}\n" + ("D" * 500) + "\n")
    (pdir / "run.ndjson").write_text(json.dumps({"event": "checkpoint_reached", "kind": "pre_dispatch", "ts": "2026-12-01T10:00:00+00:00", "session_ids": ["s01"]}) + "\n")
    (pdir / "_checkpoint_answers.ndjson").write_text(json.dumps({"at": "2026-12-01T10:05:00+00:00", "session": "s01", "answers_checkpoint": "2026-12-01T10:00:00+00:00", "given": True, "answer": "Active checkpoint answer survives long intent"}) + "\n")
    (pdir / "_verify_state" / "s01.findings.ndjson").write_text("\n".join(
        json.dumps({"kind": "finding", "fid": f"f-{i:02d}", "attempt": 1, "status": "open", "summary": f"Open finding {i}"}) for i in range(12)
    ) + "\n")
    (pdir / "_closeouts" / "s01.json").write_text(json.dumps({"result": "BLOCKED", "owner_call": "Closeout owner call not starved"}))
    (pdir / "run_state.json").write_text(json.dumps({"sessions": {"s01": "BLOCKED"}}))
    body = lpb.render_plan_pr_body(pdir, {"slug": "plan-big"})
    assert len(body) <= lpb.MAX_BODY_CHARS
    for expected in ("## Intent", "## Decisions", "Decision 0", "Active checkpoint answer survives long intent", "## Review Conflicts", "Closeout owner call not starved"):
        assert expected in body, f"missing {expected!r} in:\n{body}"
    assert len([ln for ln in body.split("## Review Conflicts", 1)[1].splitlines() if ln.startswith("- ")]) <= lpb.MAX_CONFLICT_ITEMS
    capped = lpb._cap_body("x\n" * 4000)
    assert len(capped) <= lpb.MAX_BODY_CHARS and lpb.TRUNCATION_NOTE.strip() in capped


def _make_gh_stub(tmp_path):
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    capture = tmp_path / "captured.json"
    gh_stub = stub_bin / "gh"
    gh_stub.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\nargv = sys.argv[1:]\n"
        "if argv[:2] == ['repo', 'view']:\n"
        "    m = os.environ.get('STUB_VIS', 'private')\n"
        "    if m in ('private', 'public'):\n"
        "        print(json.dumps({'isPrivate': m == 'private'})); raise SystemExit(0)\n"
        "    raise SystemExit(1)\n"
        "if argv[:2] == ['pr', 'create']:\n"
        "    open(os.environ['STUB_CAPTURE'], 'w').write(json.dumps(argv))\n"
        "    if os.environ.get('STUB_CREATE_FAIL') == '1': raise SystemExit(1)\n"
        "    print('https://github.com/acme/app/pull/42'); raise SystemExit(0)\n"
        "raise SystemExit(2)\n"
    )
    gh_stub.chmod(0o755)
    return stub_bin, capture


def test_ship_tail_passes_intent_file_to_pr_create(tmp_path):
    import os

    stub_bin, capture = _make_gh_stub(tmp_path)

    def run_cli(content, vis="private", create_fail=False, tag="a"):
        intent_file = tmp_path / f"intent-{vis}-{create_fail}-{tag}.txt"
        if content is not None:
            intent_file.write_text(content)
            intent_file.chmod(0o600)
        env = {**os.environ, "PATH": f"{stub_bin}{os.pathsep}{os.environ.get('PATH', '')}",
               "STUB_VIS": vis, "STUB_CAPTURE": str(capture), "STUB_CREATE_FAIL": "1" if create_fail else "0"}
        cmd = [sys.executable, str(SCRIPTS / "land_pr_body.py"), "--publish-intent-file", str(intent_file),
               "--repo", "acme/app", "--head", "feat/x", "--base", "main", "--title", "feat: x"]
        return subprocess.run(cmd, cwd=str(tmp_path), env=env, capture_output=True, text=True, check=False), intent_file

    proc, f1 = run_cli("## Intent\n\nINTENT_MARKER_OK\n", vis="private")
    argv = json.loads(capture.read_text())
    assert proc.returncode == 0 and not f1.exists() and "INTENT_MARKER_OK" in argv[argv.index("--body") + 1]

    proc, f2 = run_cli("## Intent\n\nPRIVATE_ONLY_TEXT\n", vis="public")
    argv = json.loads(capture.read_text())
    fb2 = json.loads(proc.stderr.strip().splitlines()[-1])
    assert proc.returncode == 0 and not f2.exists() and argv[argv.index("--body") + 1] == lpb.FALLBACK_BODY
    assert (fb2["reason_code"], fb2["pr_number"]) == ("public_repo", 42)

    synth_token = "ghp_" + "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7cF0iL3oR6"
    proc, f3 = run_cli(f"## Intent\n\ntoken = {synth_token}\n", vis="private", tag="tok")
    argv = json.loads(capture.read_text())
    assert proc.returncode == 0 and not f3.exists() and argv[argv.index("--body") + 1] == lpb.FALLBACK_BODY
    assert synth_token not in argv[argv.index("--body") + 1] and json.loads(proc.stderr.strip().splitlines()[-1])["reason_code"] == "egress_blocked"

    proc, f4 = run_cli("## Intent\n\nWill fail create\n", vis="private", create_fail=True)
    assert proc.returncode == 1 and not f4.exists()

    for tag, content in (("empty", "   \n"), ("missing", None)):
        proc, fx_file = run_cli(content, vis="private", tag=tag)
        argv = json.loads(capture.read_text())
        fb = json.loads(proc.stderr.strip().splitlines()[-1])
        assert proc.returncode == 0 and not fx_file.exists() and argv[argv.index("--body") + 1] == lpb.FALLBACK_BODY
        assert (fb["reason_code"], fb["pr_number"]) == ("intent_unreadable", 42)


def test_pr_dispatch_boundary_routes_intent_file_to_normal_create(tmp_path):
    intent_file = tmp_path / "ship-tail-intent.txt"
    intent_file.write_text("Line 1 mentions --fast flag\nLine 2 has more text\n")
    parsed = lpb.parse_pr_args(f"create --intent-file {intent_file}")
    assert (parsed["action"], parsed["mode"], parsed["fast"], parsed["intent_file"]) == ("create", "delegate", False, str(intent_file))
    assert "\n" not in parsed["task_description"]
    assert lpb.parse_pr_args("create fix --fast handling")["fast"] is False
    assert (lpb.parse_pr_args("--fast")["mode"], lpb.parse_pr_args("--fast")["fast"]) == ("fast", True)
    cli_out = json.loads(subprocess.run(
        [sys.executable, str(SCRIPTS / "land_pr_body.py"), "--parse-pr-args", f"create --intent-file {intent_file}"],
        capture_output=True, text=True, check=True,
    ).stdout)
    assert cli_out["action"] == "create" and cli_out["fast"] is False and "\n" not in cli_out["task_description"]
