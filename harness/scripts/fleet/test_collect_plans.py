"""collect_plans.py against planted plans.

Part 1 builds REAL plan directories with plan-builder and reads them through the
in-repo run.py, so the decisions come from the same code the operator's plans use.
Part 2 uses a run_py stub to plant land states that are expensive to reach for
real, plus a status output with a renamed key.
"""

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RUN_PY = str(REPO / "skills" / "plan-execute" / "scripts" / "run.py")
sys.path.insert(0, str(HERE))

import collect_plans as cplans  # noqa: E402

HALT_REASON = "gate crashed: {\"exit\": 2} left a } dangling {"


# --------------------------------------------------------------------------
# Part 1 — real plans, real run.py
# --------------------------------------------------------------------------
def _spec(sessions):
    items = sorted({i for s in sessions for i in s["items"]})
    return {"title": "Fleet fixture", "categories": [{"key": "work", "label": "Work"}],
            "items": [{"id": i, "title": i.upper(), "category": "work"} for i in items],
            "phases": [], "sessions": sessions,
            "infographic": {"type": "phase-journey", "title": "t",
                            "phases": [{"num": 1, "name": "P1", "items": items[:1]}],
                            "anchor_now": {"name": "a", "tagline": "b"},
                            "anchor_goal": {"name": "c", "tagline": "d"}}}


def _two_sessions(checkpoint=None):
    s01 = {"id": "s01", "title": "S1", "model": "Sonnet", "items": ["w-01"], "prompt": "do"}
    if checkpoint:
        s01["dispatch"] = {"requires_human_checkpoint": True, "checkpoint": checkpoint}
    return [s01, {"id": "s02", "title": "S2", "model": "Sonnet", "items": ["w-02"], "prompt": "do",
                  "dispatch": {"depends_on": ["s01"], "requires_human_checkpoint": True,
                               "checkpoint": {"reason": "later", "decision": "later?"}}}]


def _plant_real_repo(root):
    scripts = [str(REPO / "skills" / "plan-execute" / "scripts"),
               str(REPO / "skills" / "plan-builder" / "scripts")]
    sys.path[:0] = scripts
    try:
        import article_block as ab
        import build_plan
        import closeout_pipeline as cp
        import run_state_io as rsi
    finally:
        del sys.path[:2]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / ".claude").mkdir()
    for name in ("deploy-targets.json", "eval-gates.json"):
        (root / ".claude" / name).write_text("{}")

    def plan(name, sessions):
        pd = root / "_plans" / name
        build_plan.build(_spec(sessions), pd, project_root=str(root))
        return pd

    halted = plan("halted", _two_sessions())
    rsi.set_halt(str(halted), HALT_REASON, "s01")

    post = plan("post", _two_sessions())
    ab.apply_mutation(post / "PLAN.html", "s01", status="AWAITS_REVIEW", note="parked")
    cp.persist(str(post), "s01", {
        "session": "s01", "result": "DONE", "items_completed": ["w-01"], "items_blocked": [],
        "notes": {}, "human_checkpoint_reason": "Ship the {new} index?",
        "deviations": ["used the cached corpus"]})

    pre = plan("pre", _two_sessions({"reason": "first paid traffic", "decision": "buy which way?",
                                     "options": ["Metered", "Stop"]}))
    ab.apply_mutation(pre / "PLAN.html", "s01", status="AWAITS_REVIEW", note="awaiting")

    stale = plan("stale", _two_sessions())
    old = time.time() - 20 * 86400
    os.utime(stale / "run_state.json", (old, old))
    return {"halted": halted, "post": post, "pre": pre, "stale": stale}


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    root = tmp_path_factory.mktemp("fleetrepo")
    with pytest.MonkeyPatch.context() as mp:
        # plan-builder's own unit-suite opt-out: skips ~2.4 s of eslint per plan build.
        mp.setenv("PLAN_EXECUTE_SKIP_BROWSER_CHECKS", "1")
        plans = _plant_real_repo(root)
    config = {"run_py": RUN_PY, "repos": [{"name": "fx", "path": str(root), "kind": "dev"}]}
    return {"root": root, "plans": plans, "config": config, "out": cplans.collect(config)}


def _q(path):
    return shlex.quote(str(path))


def _key(decisions):
    return sorted((d["plan"], d["kind"], d["session"]) for d in decisions)


def test_real_plans_produce_exactly_the_planted_decisions(real):
    out, p = real["out"], real["plans"]
    run = f"python3 {_q(RUN_PY)}"
    assert out["collector_failures"] == []
    assert _key(out["decisions"]) == [("halted", "halt", "s01"), ("post", "post_session", "s01"),
                                      ("pre", "pre_dispatch", "s01")]
    by_plan = {d["plan"]: d for d in out["decisions"]}

    halt = by_plan["halted"]
    assert halt["brief"]["reason"] == HALT_REASON  # decoded past the braces in HALT_NOTICE
    assert halt["resolve_command"] == f"{run} clear-halt {_q(p['halted'])}"
    assert halt["dependents"] == ["s02"]

    post = by_plan["post"]
    assert post["resolve_command"] == (f"{run} ack-checkpoint {_q(p['post'])} --session s01 "
                                       "--note '<option>: <note>'")
    assert "--decision" not in post["resolve_command"]
    assert post["brief"]["reason"] == "Ship the {new} index?"
    assert post["brief_source"] == "closeout.human_checkpoint_reason"
    assert post["closeout_flags"] == ["deviation: used the cached corpus"]
    assert [(o["label"], o["mutates"]) for o in post["options"]] == [("Approve", True),
                                                                     ("Not approved", False)]
    approve, reject = post["options"]
    assert approve["command"].startswith(f"{run} ack-checkpoint ") and approve["copy_command"] is None
    assert reject["command"] is None  # never runnable: redispatch resets the session
    assert reject["copy_command"] == f"{run} redispatch {_q(p['post'])} --session s01 --reason '<why>'"
    assert post["writable"] is True

    pre = by_plan["pre"]
    assert pre["resolve_command"] == f"/plan-execute {_q(p['pre'])} --resume"
    assert pre["writable"] is False
    assert pre["brief"] == {"reason": "first paid traffic", "decision": "buy which way?",
                            "options": ["Metered", "Stop"]}


def test_real_plan_rows_mark_stale_and_upcoming_gates(real):
    rows = {r["plan"]: r for r in real["out"]["plans"]}
    assert rows["stale"]["stale"] is True and rows["stale"]["run_state_age_days"] > 14
    assert [r["plan"] for r in rows.values() if r["stale"]] == ["stale"]  # the fresh ones are not
    assert rows["halted"]["halted"] is True
    # A TODO session that merely declares a checkpoint is an upcoming gate, not a decision.
    assert rows["stale"]["upcoming_gates"] == ["s02"]
    repo = real["out"]["repos"][0]
    assert (repo["plan_count"], repo["active_count"], repo["stale_count"], repo["error"]) == (4, 4, 1, None)


def test_collect_plans_runs_from_a_cwd_outside_the_repo(real, tmp_path):
    cfg = tmp_path / "fleet.config.json"
    cfg.write_text(json.dumps(real["config"]))
    r = subprocess.run([sys.executable, str(HERE / "collect_plans.py"), "--config", str(cfg)],
                       cwd=tmp_path, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["collector_failures"] == []
    assert _key(out["decisions"]) == _key(real["out"]["decisions"])


# --------------------------------------------------------------------------
# Part 2 — run_py stub
# --------------------------------------------------------------------------
STUB_RUN = '''import json, pathlib, sys
HERE = pathlib.Path(__file__).parent
def _awaits_review_kind(plan_dir, session_id):
    return "post_session"
if __name__ == "__main__":
    print("=" * 20 + " banner {not json" )
    print(json.dumps(json.loads((HERE / "responses.json").read_text())[sys.argv[1]]))
'''
STUB_VPK = "def pending_park(plan_dir, sid):\n    return None\n" \
           "def pending_gate(plan_dir, sid):\n    return None\n"
ON_BOX = "gate-on-box-verification"


@pytest.fixture
def stub(tmp_path):
    def make(land, status_land=None, drop_status_key=None, run_src=STUB_RUN, marker=None):
        bin_dir, repo = tmp_path / "bin", tmp_path / "stubrepo"
        plan_dir = repo / "_plans" / "landplan"
        for d in (bin_dir, plan_dir):
            d.mkdir(parents=True, exist_ok=True)
        (plan_dir / "manifest.json").write_text(json.dumps({"sessions": [{"id": "s01"}]}))
        if marker:
            (plan_dir / marker).write_text("superseded by another plan\n")
        brief = ("LAND PARKED — NO MODEL MAY REVIEW THIS MERGED TREE.\n\n"
                 "  cd /tmp/land-wt\n  git diff abc123..HEAD\n\n"
                 f"  run.py land-verify {plan_dir} --decision verified-on-box --note '<x>'\n")
        status = {"title": "Land plan", "halt": {"set": False}, "sessions_by_status": {"DONE": ["s01"]},
                  "next": {"action": "land", "hint": f"run.py land {plan_dir}",
                           "verify_with": f"run.py land-verify {plan_dir} --decision blocked|verified-on-box"},
                  "land": {"action": "land-status", "state": land["state"], "brief": brief,
                           **(status_land or {})}}
        if drop_status_key:
            del status[drop_status_key]
        row = {"plan": "landplan", "plan_dir": str(plan_dir), "lifecycle": "active",
               "needs_attention": False, "has_begun": True, "land": land}
        (bin_dir / "responses.json").write_text(json.dumps(
            {"plans-status": {"plans": [row]}, "status": status}))
        (bin_dir / "run.py").write_text(run_src)
        (bin_dir / "verifier_park.py").write_text(STUB_VPK)
        run_py = str(bin_dir / "run.py")
        config = {"run_py": run_py, "repos": [{"name": "stubrepo", "path": str(repo), "kind": "dev"}]}
        return cplans.collect(config), f"python3 {_q(run_py)}", _q(plan_dir)
    return make


def _land(state, park_kind):
    return {"state": state, "park_kind": park_kind, "parked_at": "2026-09-10T10:00:00Z",
            "land_worktree": "/tmp/land-wt", "awaiting_ack": state == "awaiting_review"}


def test_on_box_land_park_is_an_alert_with_the_concrete_sequence(stub):
    out, run, d = stub(_land("parked", ON_BOX))
    assert out["decisions"] == [] and out["collector_failures"] == []
    land_alerts = [a for a in out["alerts"] if a["text"].startswith("LAND PARKED")]
    assert len(land_alerts) == 1
    lines = land_alerts[0]["fix_command"].splitlines()
    assert "cd /tmp/land-wt" in lines and "git diff abc123..HEAD" in lines
    verified = f"{run} land-verify {d} --decision verified-on-box --note '<what you checked>'"
    blocked = f"{run} land-verify {d} --decision blocked --note '<why>'"
    assert lines.index(verified) < lines.index(f"{run} land {d}")
    assert lines.index(blocked) < lines.index(f"{run} land {d}")
    assert lines[-1] == f"{run} land {d}"
    assert not any("blocked|verified-on-box" in (a["fix_command"] or "") for a in out["alerts"])


def test_verified_land_awaiting_review_is_a_land_ack_decision(stub):
    out, run, d = stub(_land("awaiting_review", ON_BOX))  # park_kind survives the advance
    assert [(x["kind"], x["session"]) for x in out["decisions"]] == [("land_ack", None)]
    ack = out["decisions"][0]
    assert ack["resolve_command"] == f"{run} land-ack {d} --note '<why>'"
    assert [(o["label"], o["mutates"]) for o in ack["options"]] == [("Approve land", True), ("Hold", False)]
    assert ack["brief_source"] == "land.brief"
    assert not [a for a in out["alerts"] if a["text"].startswith("LAND PARKED")]


@pytest.mark.parametrize("marker", ["SUPERSEDED.md", "CLOSEOUT.md"])
def test_a_marker_file_closes_the_plan_for_the_fleet(stub, marker):
    """Same plant as the land_ack test above, which yields one decision without the file."""
    out, _, _ = stub(_land("awaiting_review", ON_BOX), marker=marker)
    assert out["decisions"] == [] and out["alerts"] == [] and out["collector_failures"] == []
    assert [(p["lifecycle"], p["stale"]) for p in out["plans"]] == [("done", False)]
    assert out["plans"][0]["closed_reason"] == "superseded by another plan"


def test_acked_land_is_an_approved_not_landed_alert(stub):
    out, run, d = stub(_land("acked", ON_BOX))
    assert out["decisions"] == []
    assert [(a["severity"], a["fix_command"]) for a in out["alerts"]
            if "approved, not landed" in a["text"]] == [("act", f"{run} land {d}")]


def test_renamed_status_key_fails_the_repo_loudly(stub):
    out, _, _ = stub(_land("awaiting_review", ON_BOX), drop_status_key="sessions_by_status")
    assert out["collector_failures"] == ["collect_plans:stubrepo"]
    assert out["decisions"] == [] and out["plans"] == []
    assert "sessions_by_status" in out["repos"][0]["error"]
    assert [a["source"] for a in out["alerts"]] == ["collector"]


def test_missing_discriminator_aborts_instead_of_re_deriving(stub):
    with pytest.raises(ImportError, match="_awaits_review_kind"):
        stub(_land("acked", None), run_src=STUB_RUN.replace("_awaits_review_kind", "renamed"))


def test_decode_tail_json_skips_a_banner_with_braces():
    text = "HALTED {because} of {\"a\": 1\n====\n" + json.dumps({"halt": {"reason": "x {y}"}}) + "\n"
    assert cplans.decode_tail_json(text) == {"halt": {"reason": "x {y}"}}
    with pytest.raises(cplans.RepoFailure):
        cplans.decode_tail_json('{"a": 1} trailing words')


def test_the_cleanup_leaves_a_module_the_caller_already_held(tmp_path, monkeypatch):
    """The cleanup once deleted every module loaded from run.py's directory, even
    ones the CALLER had imported first. The next import then built a second copy,
    whose classes were not the caller's: in the full test run, plan-execute's
    `pytest.raises(rsi.LockError)` stopped catching the LockError ship_locks raised."""
    (tmp_path / "fleet_test_held.py").write_text("class LockError(Exception): pass\n")
    (tmp_path / "fleet_test_added.py").write_text("")
    (tmp_path / "run.py").write_text(
        "import fleet_test_held, fleet_test_added\ndef _awaits_review_kind(*a): pass\n")
    (tmp_path / "verifier_park.py").write_text(
        "def pending_park(*a): pass\ndef pending_gate(*a): pass\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    import fleet_test_held as held
    try:
        with cplans.run_py_helpers(tmp_path / "run.py"):
            pass
        assert sys.modules.get("fleet_test_held") is held, "the caller's module was dropped"
        # The CONTROL: what the import itself added is still dropped, or this test
        # would pass just as well against a cleanup that drops nothing.
        assert "fleet_test_added" not in sys.modules
    finally:
        sys.modules.pop("fleet_test_held", None)
        sys.modules.pop("fleet_test_added", None)
