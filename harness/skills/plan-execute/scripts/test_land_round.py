"""Land round tracking, stamping, and telemetry correlation (`land_round`).

    pytest skills/plan-execute/scripts/test_land_round.py -q
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land  # noqa: E402
import land_gate_parallel as lgp  # noqa: E402
import land_round as lrd  # noqa: E402
import land_state as lst  # noqa: E402
import land_steps  # noqa: E402


def _git(args, cwd):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return r.stdout.strip()


def _events(plan_dir):
    nd = Path(plan_dir) / "run.ndjson"
    if not nd.is_file():
        return []
    return [json.loads(line) for line in nd.read_text().splitlines() if line.strip()]


def test_round_1_adds_no_line_or_fields():
    st = {"land_rounds": []}
    park_out = {"action": "land-parked", "kind": "gate-failed", "brief": "LAND PARKED — red"}
    dir_out = {"action": "invoke-skill", "skill": "adversarial-review", "args": "Review this."}
    assert lrd.round_number(st) == 1
    assert lrd.stamp(st, park_out) == {"action": "land-parked", "kind": "gate-failed", "brief": "LAND PARKED — red"}
    assert "round" not in park_out and "minutes_since_round_1" not in park_out
    assert not park_out["brief"].startswith("Land round ")
    assert lrd.stamp(st, dir_out) == {"action": "invoke-skill", "skill": "adversarial-review", "args": "Review this."}
    assert "round" not in dir_out and "minutes_since_round_1" not in dir_out


def test_failed_review_then_fix_commit_advances_to_round_2_and_stamps():
    st = {}
    assert lrd.record_failed_round(st, "m1:p1:c1:d1", now_ts="2026-12-06T10:00:00Z") is True
    # Repeated failed answer for the same gate_key adds no round.
    assert lrd.record_failed_round(st, "m1:p1:c1:d1", now_ts="2026-12-06T10:05:00Z") is False
    assert lrd.round_number(st) == 2

    park_out = {"action": "land-parked", "kind": "skill-gate-failed", "brief": "LAND PARKED — failed"}
    lrd.stamp(st, park_out, now_ts="2026-12-06T10:14:00Z")
    assert park_out["round"] == 2
    assert park_out["minutes_since_round_1"] == 14
    assert park_out["brief"].startswith("Land round 2, 14 min since round 1.\n\nLAND PARKED — failed")

    # Idempotent if stamped again.
    lrd.stamp(st, park_out, now_ts="2026-12-06T10:15:00Z")
    assert park_out["brief"].count("Land round ") == 1

    dir_out = {"action": "invoke-skill", "skill": "adversarial-review", "args": "Review delta."}
    lrd.stamp(st, dir_out, now_ts="2026-12-06T10:20:00Z")
    assert dir_out["round"] == 2
    assert dir_out["minutes_since_round_1"] == 20
    assert dir_out["args"].startswith("Land round 2, 20 min since round 1.\n\nReview delta.")

    # A failed review for a new gate_key (after a fix commit) advances to round 3.
    assert lrd.record_failed_round(st, "m1:p2:c2:d1", now_ts="2026-12-06T10:25:00Z") is True
    assert lrd.round_number(st) == 3
    assert lrd.minutes_since_round_1(st, now_ts="2026-12-06T10:30:00Z") == 30


def test_upstream_only_merge_adds_no_round(tmp_path, monkeypatch):
    """A real main-only merge through ``step_sync`` changes ``plan_head`` without adding a round."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "Test"], repo)
    (repo / "base.txt").write_text("base\n")
    _git(["add", "base.txt"], repo)
    _git(["commit", "-m", "base"], repo)

    plan_tree = tmp_path / "plan-wt"
    _git(["worktree", "add", "-b", "plan/p1", str(plan_tree), "main"], repo)
    (plan_tree / "plan.txt").write_text("plan work\n")
    _git(["add", "plan.txt"], plan_tree)
    _git(["commit", "-m", "plan work"], plan_tree)
    head_before = _git(["rev-parse", "HEAD"], plan_tree)

    # Advance main with an unrelated commit.
    (repo / "upstream.txt").write_text("main moved\n")
    _git(["add", "upstream.txt"], repo)
    _git(["commit", "-m", "main moved"], repo)

    plan_dir = tmp_path / "plan-dir"
    plan_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(lst, "state_path", lambda _root, _slug: state_dir / "land.json")

    ctx = {
        "root": str(repo),
        "slug": "p1",
        "branch": "plan/p1",
        "plan_tree": str(plan_tree),
        "default": "main",
        "remote": None,
        "upstream": "main",
    }
    st = lst.new_state(ctx)
    st["plan_head"] = head_before
    assert lrd.round_number(st) == 1

    res = land_steps.step_sync(str(plan_dir), ctx, st)
    assert res is None
    assert st["plan_head"] != head_before
    assert lrd.round_number(st) == 1
    assert not st.get("land_rounds")

    attempts = [e for e in _events(plan_dir) if e.get("event") == "plan_land_attempt_start"]
    assert len(attempts) == 1
    assert attempts[0]["attempt_id"]
    assert attempts[0]["plan_head"] == head_before


def test_resume_and_passed_review_add_no_round(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ctx = {"root": str(tmp_path), "slug": "p-res", "branch": "plan/p-res"}
    st = {
        "plan_slug": "p-res",
        "land_path": str(tmp_path),
        "gate_key": "m1:p1:c1:d1",
        "state": "gating",
    }
    monkeypatch.setattr(lst, "state_path", lambda _root, _slug: state_dir / "land.json")
    monkeypatch.setattr(lst, "context", lambda _p: ctx)
    monkeypatch.setattr(land, "context", lambda _p: ctx)
    monkeypatch.setattr(land.lrg, "refusal", lambda *_a, **_kw: None)
    monkeypatch.setattr(lgp.lbk, "stale_cwd_pids", lambda _p: [])
    lst.save(str(plan_dir), ctx, st)

    # First invoke-skill request (round 1).
    g = {"skill": "adversarial-review", "args": "Review."}
    rec, d1 = lgp.skill_directive(str(plan_dir), ctx, st, "adversarial-review", g, "m1:p1:c1:d1", 4)
    assert rec is None and d1["action"] == "invoke-skill" and d1["review_id"]
    assert lrd.round_number(st) == 1
    assert "round" not in d1

    # Simulated crash / resume re-entering skill_directive on the same key adds no round.
    rec_res, d_res = lgp.skill_directive(str(plan_dir), ctx, st, "adversarial-review", g, "m1:p1:c1:d1", 4)
    assert rec_res is None and d_res["action"] == "invoke-skill"
    assert d_res["review_id"] != d1["review_id"]
    assert lrd.round_number(st) == 1

    # Passing review adds no round and echoes the latest review_id.
    recorded = land.land_record(str(plan_dir), "adversarial-review", "passed")
    assert recorded["outcome"] == "pass"
    assert recorded["review_id"] == d_res["review_id"]
    st_after = lst.load(str(plan_dir), ctx)
    assert lrd.round_number(st_after) == 1
    assert not st_after.get("land_rounds")

    evs = _events(plan_dir)
    round_starts = [e for e in evs if e.get("event") == "plan_land_round_start"]
    assert len(round_starts) == 1 and round_starts[0]["round"] == 1
    req_evs = [e for e in evs if e.get("event") == "plan_land_review_requested"]
    assert len(req_evs) == 2 and req_evs[1]["review_id"] == d_res["review_id"]
    rec_evs = [e for e in evs if e.get("event") == "plan_land_gate_recorded"]
    assert len(rec_evs) == 1 and rec_evs[0]["review_id"] == d_res["review_id"]


def test_review_id_correlates_across_request_record_and_park(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ctx = {"root": str(tmp_path), "slug": "p-corr", "branch": "plan/p-corr", "resource": f"git:{tmp_path}"}
    st = {"plan_slug": "p-corr", "land_path": str(tmp_path), "state": "gating"}
    monkeypatch.setattr(lst, "state_path", lambda _root, _slug: state_dir / "land.json")
    monkeypatch.setattr(lst, "context", lambda _p: ctx)
    monkeypatch.setattr(land, "context", lambda _p: ctx)
    monkeypatch.setattr(land.lrg, "refusal", lambda *_a, **_kw: None)
    monkeypatch.setattr(lgp.lbk, "stale_cwd_pids", lambda _p: [])
    lst.save(str(plan_dir), ctx, st)

    g = {"skill": "adversarial-review", "args": "Review."}
    _, d1 = lgp.skill_directive(str(plan_dir), ctx, st, "adversarial-review", g, "m1:p1:c1:d1", 4)
    rid = d1["review_id"]

    recorded = land.land_record(str(plan_dir), "adversarial-review", "failed", result_file="/tmp/rev.md")
    assert recorded["review_id"] == rid

    st_loaded = lst.load(str(plan_dir), ctx)
    parked = lgp.park_skill_gate_failed(str(plan_dir), ctx, st_loaded, "adversarial-review",
                                        st_loaded["skill_gates"]["adversarial-review"])
    assert parked["kind"] == "skill-gate-failed"
    assert parked["review_id"] == rid
    assert parked["round"] == 2
    assert parked["brief"].startswith("Land round 2, ")

    evs = _events(plan_dir)
    by_ev = {e["event"]: e for e in evs}
    assert by_ev["plan_land_review_requested"]["review_id"] == rid
    assert by_ev["plan_land_gate_recorded"]["review_id"] == rid
    assert by_ev["plan_land_parked"]["review_id"] == rid


def test_land_repair_stamps_round_2_without_overwriting_repair_round(tmp_path, monkeypatch):
    import land_repair as lrp

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ctx = {"root": str(tmp_path), "slug": "p-rep", "branch": "plan/p-rep", "plan_tree": str(tmp_path)}
    cand = {"expected": "e1", "head": "h1", "plan_head": "p1", "merge_sha": "m1"}
    monkeypatch.setattr(lst, "state_path", lambda _root, _slug: state_dir / "land.json")
    monkeypatch.setattr(lrp, "_cand", lambda _s: cand)
    monkeypatch.setattr(lrp, "_dry_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        lrp, "_directive",
        lambda _pd, _c, n, c, _f, _r=None: {
            "action": "land-repair", "round": n, "max_rounds": 3, "candidate": c,
            "add_session": {"sid": f"lr{n}"},
            "start": {"plan_tree": str(tmp_path), "command": "git merge --ff-only m1"},
        },
    )
    failing = [{"gate": "unit-tests", "tests": ["t.py::test_a"], "excerpt": "fail", "log": "/tmp/l", "fingerprint": "fp"}]

    # Round 1: no land-round stamp added.
    st1: dict[str, Any] = {"plan_slug": "p-rep", "land_path": str(tmp_path), "state": "gating"}
    d1 = lrp._round(str(plan_dir), ctx, st1, failing, {"unit-tests": {"candidate": 1.0, "base": None}})
    assert d1["action"] == "land-repair" and d1["round"] == 1
    assert "land_round" not in d1 and "minutes_since_round_1" not in d1
    assert not st1["brief"].startswith("Land round ")

    # Round 2 (one failed review recorded): fresh repair directive + saved brief/notice are stamped,
    # while repair round (`round` and `start_pending.round`) stays 1.
    st2: dict[str, Any] = {
        "plan_slug": "p-rep", "land_path": str(tmp_path), "state": "gating",
        "land_rounds": [{"gate_key": "m1:p0:c0:d1", "failed_at": "2026-12-06T10:00:00Z"}],
    }
    d2 = lrp._round(str(plan_dir), ctx, st2, failing, {"unit-tests": {"candidate": 1.0, "base": None}})
    assert d2["action"] == "land-repair"
    assert d2["round"] == 1
    assert d2["land_round"] == 2
    assert isinstance(d2["minutes_since_round_1"], int)
    assert d2["brief"].startswith("Land round 2, ")
    assert "LAND REPAIR — round 1 of 3" in d2["brief"]
    assert st2["start_pending"]["round"] == 1
    assert st2["brief"].startswith("Land round 2, ")
    assert (plan_dir / lst.NOTICE_FILE).read_text().startswith("Land round 2, ")

    # Same-candidate re-entry stays stamped without double-prefixing or clobbering repair round.
    d2_again = lrp._round(str(plan_dir), ctx, st2, failing, {"unit-tests": {"candidate": 1.0, "base": None}})
    assert d2_again["round"] == 1 and d2_again["land_round"] == 2
    assert d2_again["brief"].count("Land round ") == 1
    assert st2["start_pending"]["round"] == 1

    # Same-candidate re-entry when stored directive was unstamped (created before round 2) still stamps it.
    st1["land_rounds"] = [{"gate_key": "m1:p0:c0:d1", "failed_at": "2026-12-06T10:00:00Z"}]
    d1_re = lrp._round(str(plan_dir), ctx, st1, failing, {"unit-tests": {"candidate": 1.0, "base": None}})
    assert d1_re["round"] == 1 and d1_re["land_round"] == 2
    assert isinstance(d1_re["minutes_since_round_1"], int)
    assert d1_re["brief"].startswith("Land round 2, ")
    assert st1["brief"].startswith("Land round 2, ")


def test_late_failed_record_on_landed_plan_does_not_park(tmp_path, monkeypatch):
    import land_answer as la

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ctx = {"root": str(tmp_path), "slug": "p-done", "branch": "plan/p-done", "resource": f"git:{tmp_path}"}
    st = {
        "plan_slug": "p-done",
        "land_path": str(tmp_path),
        "gate_key": "m1:p1:c1:d1",
        "state": "landed",
        "landed_sha": "abc123",
        "landed_on": "main",
        "brief": "LANDED — pushed to main.",
    }
    monkeypatch.setattr(lst, "state_path", lambda _root, _slug: state_dir / "land.json")
    monkeypatch.setattr(lst, "context", lambda _p: ctx)
    monkeypatch.setattr(land, "context", lambda _p: ctx)
    monkeypatch.setattr(land.lrg, "refusal", lambda *_a, **_kw: None)
    lst.save(str(plan_dir), ctx, st)

    recorded = land.land_record(str(plan_dir), "adversarial-review", "failed")
    assert recorded["outcome"] == "fail"
    res = la.then_land(str(plan_dir), recorded, lambda _p, answered=True: {"action": "landed", "merge_sha": "abc123"})
    assert res["action"] == "landed"
    st_after = lst.load(str(plan_dir), ctx)
    assert st_after["state"] == "landed"
    assert st_after["brief"] == "LANDED — pushed to main."
    assert not st_after.get("land_rounds")


def test_round_3_line_counts_the_lines_the_fixes_added(tmp_path):
    def commit(name, lines):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("x\n" * lines)
        _git(["add", name], tmp_path)
        _git(["commit", "-m", name], tmp_path)
        return _git(["rev-parse", "HEAD"], tmp_path)

    _git(["init", "-b", "main"], tmp_path)
    _git(["config", "user.email", "t@example.com"], tmp_path)
    _git(["config", "user.name", "Test"], tmp_path)
    commit("base.txt", 1)
    _git(["checkout", "-b", "plan/p1"], tmp_path)
    st: dict[str, Any] = {"default_branch": "main", "remote": None, "plan_head": commit("work.py", 50)}
    lrd.record_failed_round(st, "k1", root=str(tmp_path))
    commit("fix1.py", 3)
    _git(["checkout", "main"], tmp_path)
    commit("upstream.py", 100)                      # main's lines are not fix lines
    _git(["checkout", "plan/p1"], tmp_path)
    _git(["merge", "--no-edit", "main"], tmp_path)
    commit("_plans/record.md", 9)                   # nor are the plan's records
    st["plan_head"] = commit("fix2.py", 4)
    assert "Fixes added" not in lrd.stamp(st, {})["brief"]          # round 2
    lrd.record_failed_round(st, "k2", root=str(tmp_path))
    assert [r["plan_head"] for r in st["land_rounds"]][1] == st["plan_head"]
    brief = lrd.stamp(st, {"brief": "LAND PARKED"})["brief"]
    assert "Fixes added 7 lines since the round-1 head" in brief
    assert "offer to cut the added code" in brief and brief.endswith("LAND PARKED")
