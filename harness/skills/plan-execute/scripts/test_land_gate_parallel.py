"""Concurrent execution of disjoint ``argv`` land gates (`land_gate_parallel`).

    pytest skills/plan-execute/scripts/test_land_gate_parallel.py -q
"""

import json
import sys
import threading
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land_gate_parallel as lgp  # noqa: E402
import land_state as lst  # noqa: E402


def _pass_rec(gid, wall_s=0.1):
    return {"gate_id": gid, "outcome": "pass", "findings_count": 0, "returncode": 0, "wall_s": wall_s}


def test_lane_classification():
    assert lgp.lane_for("ci-check", {"kind": "argv", "remote": "ci", "argv": ["make"]}) == "remote"
    assert lgp.lane_for("llm-review-high", {"kind": "argv", "argv": ["/bin/sh", "-c", "true"]}) == "review"
    assert lgp.lane_for("custom-rev", {"kind": "argv", "argv": ["python3", "llm_review_gate.py"]}) == "review"
    assert lgp.lane_for("full-suite-gate", {"kind": "argv", "argv": ["bash", "scripts/sqg.sh"]}) == "local"


def test_disjoint_lanes_run_concurrently():
    gates = [
        ("ci-check", {"kind": "argv", "remote": "ci", "argv": ["true"]}),
        ("full-suite-gate", {"kind": "argv", "argv": ["true"]}),
        ("llm-review-high", {"kind": "argv", "argv": ["python3", "llm_review_gate.py"]}),
    ]

    def run_one(gid, g, lock):
        time.sleep(0.4)
        return _pass_rec(gid, 0.4)

    t0 = time.monotonic()
    results, ran, directive = lgp.run_gates(
        gates,
        skill_handler=lambda gid, g: (None, None),
        cached_lookup=lambda gid: None,
        run_one=run_one,
        bare=lambda r: {k: v for k, v in r.items() if k != "gate_key"},
    )
    elapsed = time.monotonic() - t0
    assert directive is None
    assert ran == 3
    assert elapsed < 0.9, f"expected 3x0.4s disjoint lanes to overlap (<0.9s), took {elapsed:.2f}s"
    assert [r["gate_id"] for r in results] == ["ci-check", "full-suite-gate", "llm-review-high"]


def test_local_gates_run_sequentially_never_overlap():
    gates = [
        ("ci-check", {"kind": "argv", "remote": "ci", "argv": ["true"]}),
        ("local-a", {"kind": "argv", "argv": ["true"]}),
        ("local-b", {"kind": "argv", "argv": ["true"]}),
        ("llm-review-high", {"kind": "argv", "argv": ["true"]}),
    ]
    state_lock = threading.Lock()
    active_local = 0
    max_active_local = 0
    local_events = []

    def run_one(gid, g, lock):
        nonlocal active_local, max_active_local
        if lgp.lane_for(gid, g) == "local":
            with state_lock:
                active_local += 1
                max_active_local = max(max_active_local, active_local)
                local_events.append(("start", gid))
            time.sleep(0.2)
            with state_lock:
                local_events.append(("end", gid))
                active_local -= 1
        else:
            time.sleep(0.2)
        return _pass_rec(gid)

    results, ran, directive = lgp.run_gates(
        gates,
        skill_handler=lambda gid, g: (None, None),
        cached_lookup=lambda gid: None,
        run_one=run_one,
        bare=lambda r: r,
    )
    assert directive is None and ran == 4
    assert max_active_local == 1, f"local gates overlapped: max_active_local={max_active_local}"
    assert local_events == [("start", "local-a"), ("end", "local-a"), ("start", "local-b"), ("end", "local-b")]
    assert [r["gate_id"] for r in results] == ["ci-check", "local-a", "local-b", "llm-review-high"]


def test_deterministic_results_order_and_gate_digest_stability():
    delays = {"ci-check": 0.25, "full-suite-gate": 0.15, "llm-review-high": 0.05}
    gates = [
        ("ci-check", {"kind": "argv", "remote": "ci", "argv": ["true"]}),
        ("full-suite-gate", {"kind": "argv", "argv": ["true"]}),
        ("llm-review-high", {"kind": "argv", "argv": ["true"]}),
    ]

    def run_one(gid, g, lock):
        time.sleep(delays[gid])
        return _pass_rec(gid, delays[gid])

    results, _, directive = lgp.run_gates(
        gates,
        skill_handler=lambda gid, g: (None, None),
        cached_lookup=lambda gid: None,
        run_one=run_one,
        bare=lambda r: r,
    )
    assert directive is None
    assert [r["gate_id"] for r in results] == ["ci-check", "full-suite-gate", "llm-review-high"]
    seq_results = [{"wall_s": None, **_pass_rec(gid, delays[gid])} for gid, _ in gates]
    assert lst.gate_digest(results) == lst.gate_digest(seq_results)


def test_concurrent_saves_do_not_corrupt_land_json(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(lst, "state_path", lambda root, slug: state_dir / "land.json")
    ctx = {"root": str(tmp_path), "slug": "plan-x"}
    argv_gates: dict[str, dict] = {}
    st = {"plan_slug": "plan-x", "state": "gating", "argv_gates": argv_gates}
    pending = [
        ("ci-check", {"kind": "argv", "remote": "ci", "argv": ["true"]}),
        ("full-suite-gate", {"kind": "argv", "argv": ["true"]}),
        ("llm-review-high", {"kind": "argv", "argv": ["true"]}),
    ]

    def run_one(gid, g, lock):
        rec = _pass_rec(gid)
        for i in range(5):
            with lock:
                argv_gates[gid] = {**rec, "step": i}
                lst.save(str(tmp_path), ctx, st)
            time.sleep(0.01)
        return rec

    outcomes, park_dir = lgp.run_argv_batch(pending, run_one)
    assert park_dir is None
    assert sorted(outcomes) == ["ci-check", "full-suite-gate", "llm-review-high"]
    saved = json.loads((state_dir / "land.json").read_text())
    assert sorted(saved["argv_gates"]) == ["ci-check", "full-suite-gate", "llm-review-high"]
    assert all(saved["argv_gates"][k]["step"] == 4 for k in saved["argv_gates"])


def test_park_directive_returns_first_in_gates_order_and_waits_for_inflight():
    finished = []
    fin_lock = threading.Lock()
    pending = [
        ("a-remote", {"kind": "argv", "remote": "ci", "argv": ["true"]}),
        ("b-review", {"kind": "argv", "argv": ["python3", "llm_review_gate.py"]}),
        ("c-local", {"kind": "argv", "argv": ["true"]}),
    ]

    def run_one(gid, g, lock):
        if gid == "a-remote":
            time.sleep(0.15)
            rec = {"action": "land-parked", "reason": "park-a"}
        elif gid == "b-review":
            rec = {"action": "land-parked", "reason": "park-b"}
        else:
            time.sleep(0.25)
            rec = _pass_rec(gid)
        with fin_lock:
            finished.append(gid)
        return rec

    _, park_dir = lgp.run_argv_batch(pending, run_one)
    assert park_dir == {"action": "land-parked", "reason": "park-a"}
    assert set(finished) == {"a-remote", "b-review", "c-local"}


def test_path_deadline_is_thread_local():
    barrier = threading.Barrier(2)
    observed = {}

    def worker(name, bound):
        with lst.path_deadline(bound):
            barrier.wait(timeout=5)
            observed[name] = lst.timeout_for(1000)
            barrier.wait(timeout=5)
        observed[f"{name}_after"] = lst.timeout_for(1000)

    t1 = threading.Thread(target=worker, args=("short", 10))
    t2 = threading.Thread(target=worker, args=("long", 500))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert 0 < observed["short"] <= 10.5
    assert 400 < observed["long"] <= 500.5
    assert observed["short_after"] == 1000 and observed["long_after"] == 1000


def test_skill_directive_includes_delta_scope_on_second_round(tmp_path, monkeypatch):
    monkeypatch.setattr(lgp, "save", lambda *_a, **_kw: None)
    monkeypatch.setattr(lgp.lbk, "stale_cwd_pids", lambda _p: [])
    g = {"skill": "adversarial-review", "args": "Review-only gate."}
    st = {"land_path": str(tmp_path), "skill_gates": {}}

    rec1, d1 = lgp.skill_directive(str(tmp_path), {}, st, "adversarial-review", g, "m1:p1:c1:d1", 5)
    assert rec1 is None and "prior_plan_head" not in d1 and "git diff" not in d1["args"]
    assert "Blocking rule: only a finding that breaks" in d1["args"]  # round 1 carries the rule too

    st["skill_gates"]["adversarial-review"] = {"gate_key": "m1:p1:c1:d1", "outcome": "fail"}
    rec2, d2 = lgp.skill_directive(str(tmp_path), {}, st, "adversarial-review", g, "m1:p2:c2:d1", 5)
    assert rec2 is None and d2["prior_plan_head"] == "p1"
    assert "git diff p1..HEAD" in d2["args"]
    assert "verify-gates.md §Land review stop rules" in d2["args"]


def test_repair_session_invalid_includes_failing_gate_excerpts(tmp_path, monkeypatch):
    import land_repair as lrp

    monkeypatch.setattr(lrp, "_cand", lambda _s: {"expected": "e1", "head": "h1", "plan_head": "p1"})
    monkeypatch.setattr(lrp, "_directive", lambda *_a, **_kw: {"add_session": {"sid": "lr1"}})
    monkeypatch.setattr(lrp, "_dry_run", lambda *_a, **_kw: ("repair-session-invalid", "legacy s06 drift"))
    monkeypatch.setattr(lrp, "park", lambda _pd, _c, _s, kind, brief, **kw: {"kind": kind, "brief": brief, **kw})
    st = {"land_head": "h1", "expected": "e1", "plan_head": "p1"}
    failing = [{"gate": "llm-review-high", "tests": ["t.py::test_a"], "excerpt": "boom", "log": "/l", "fingerprint": "f"}]
    out = lrp._round(str(tmp_path), {}, st, failing, {})
    assert out["kind"] == "repair-session-invalid"
    assert "Failing:" in out["brief"] and "t.py::test_a" in out["brief"]
    assert out["failing"] and out["failing"][0]["gate"] == "llm-review-high"


def test_plan_mutate_downgrades_preexisting_validate_spec_drift_only(tmp_path, monkeypatch):
    import plan_mutate as pm
    import pytest

    spec = {"slug": "p", "items": [], "sessions": []}
    monkeypatch.setattr(pm, "project_root_for", lambda _d: str(tmp_path))
    monkeypatch.setattr(pm.bp, "validate_shipping_resolves", lambda *_a: None)
    monkeypatch.setattr(pm.bp, "validate_verify_resolves", lambda *_a: None)
    monkeypatch.setattr(pm.bp, "validate_peer_triggers", lambda *_a: None)
    monkeypatch.setattr(pm.bp, "acceptance_gate_violations", lambda *_a: [])
    monkeypatch.setattr(pm.bp.pl, "plan_risk_warnings", lambda *_a: [])
    monkeypatch.setattr(pm.bp, "validate_spec", lambda _s: (_ for _ in ()).throw(ValueError("legacy s06 drift")))

    baseline = pm._baseline_ok(spec, str(tmp_path))
    warnings = pm._validate(spec, str(tmp_path), baseline_ok=baseline)
    assert any("legacy s06 drift" in w for w in warnings)

    monkeypatch.setattr(pm.bp, "validate_spec", lambda _s: (_ for _ in ()).throw(ValueError("brand new error")))
    with pytest.raises(pm.MutationError, match="brand new error"):
        pm._validate(spec, str(tmp_path), baseline_ok=baseline)


import pytest  # noqa: E402


@pytest.mark.parametrize(
    "gid,rec_key,outcome,expect_action,expect_kind,expect_ran,expect_called",
    [
        ("adversarial-review", "m1:p2:c2:d1", "fail", "land-parked", "skill-gate-failed", 0, []),
        ("adversarial-review", "m1:p2:c2:d1", "pass", None, None, 2, ["ci-check", "full-suite-gate"]),
        ("adversarial-review", "m1:p1:c1:d1", "fail", "invoke-skill", None, 0, []),
        ("eval-smoke-baseline", "m1:p2:c2:d1", "fail", None, None, 2, ["ci-check", "full-suite-gate"]),
    ],
    ids=["adversarial-fail-parks", "adversarial-pass-runs-batch", "stale-key-reasks", "other-skill-fail-continues"],
)
def test_skill_gate_fail_fast_behaviour(
    tmp_path, monkeypatch, gid, rec_key, outcome, expect_action, expect_kind, expect_ran, expect_called
):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(lst, "state_path", lambda _root, _slug: state_dir / "land.json")
    monkeypatch.setattr(lgp.lbk, "stale_cwd_pids", lambda _p: [])
    ctx = {"root": str(tmp_path), "slug": "plan-x", "branch": "plan/plan-x"}
    key = "m1:p2:c2:d1"
    st = {
        "plan_slug": "plan-x",
        "land_path": str(tmp_path),
        "gate_key": key,
        "skill_gates": {
            gid: {
                "gate_key": rec_key,
                "outcome": outcome,
                "findings_count": 1 if outcome == "fail" else 0,
                "result_file": "/tmp/review-findings.md",
            }
        },
    }
    gates = [
        (gid, {"kind": "skill", "skill": gid, "args": "Review-only gate."}),
        ("ci-check", {"kind": "argv", "remote": "ci", "argv": ["true"]}),
        ("full-suite-gate", {"kind": "argv", "argv": ["true"]}),
    ]
    called = []

    def run_one(bgid, _bg, _lock):
        called.append(bgid)
        return _pass_rec(bgid)

    results, ran, directive = lgp.run_gates(
        gates,
        skill_handler=lambda sgid, sg: lgp.skill_directive(str(tmp_path), ctx, st, sgid, sg, key, 5),
        cached_lookup=lambda _gid: None,
        run_one=run_one,
        bare=lambda r: {k: v for k, v in r.items() if k != "gate_key"},
    )
    assert ran == expect_ran
    assert sorted(called) == sorted(expect_called)
    if expect_action is None:
        assert directive is None
        assert [r["gate_id"] for r in results] == [gid, "ci-check", "full-suite-gate"]
    else:
        assert directive is not None and directive["action"] == expect_action
        if expect_kind is not None:
            assert directive["kind"] == expect_kind
            assert gid in directive["brief"]
            assert "/tmp/review-findings.md" in directive["brief"]
            assert f"run.py land {tmp_path}" in directive["brief"]
        else:
            assert directive["gate"] == gid
            assert directive.get("prior_plan_head") == "p1"
            assert directive.get("review_id")


def test_argv_gates_before_skill_gate_still_run_before_fail_park(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(lst, "state_path", lambda _root, _slug: state_dir / "land.json")
    monkeypatch.setattr(lgp.lbk, "stale_cwd_pids", lambda _p: [])
    ctx = {"root": str(tmp_path), "slug": "plan-x", "branch": "plan/plan-x"}
    key = "m1:p2:c2:d1"
    st = {
        "plan_slug": "plan-x",
        "land_path": str(tmp_path),
        "gate_key": key,
        "skill_gates": {"adversarial-review": {"gate_key": key, "outcome": "fail", "result_file": "/tmp/r.md"}},
    }
    gates = [
        ("aa-pre-argv", {"kind": "argv", "argv": ["true"]}),
        ("adversarial-review", {"kind": "skill", "skill": "adversarial-review", "args": ""}),
        ("zz-post-argv", {"kind": "argv", "argv": ["true"]}),
    ]
    called = []

    def run_one(bgid, _bg, _lock):
        called.append(bgid)
        return _pass_rec(bgid)

    results, ran, directive = lgp.run_gates(
        gates,
        skill_handler=lambda sgid, sg: lgp.skill_directive(str(tmp_path), ctx, st, sgid, sg, key, 3),
        cached_lookup=lambda _gid: None,
        run_one=run_one,
        bare=lambda r: {k: v for k, v in r.items() if k != "gate_key"},
    )
    assert called == ["aa-pre-argv"]
    assert ran == 1
    assert directive is not None and directive["kind"] == "skill-gate-failed"
    assert [r["gate_id"] for r in results] == ["aa-pre-argv"]


def test_skill_gate_precedes_every_argv_gate_in_resolved_order(tmp_path, monkeypatch):
    import land_gate as lgt

    repo_root = Path(__file__).resolve().parents[3]
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    manifest = {
        "plan_schema_version": 7,
        "slug": "p",
        "sessions": [{"id": "s01", "verify": {"gates": ["adversarial-review", "land-tests", "llm-review-medium"]}}],
    }
    (plan_dir / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(lgt.shp, "find_project_root", lambda _p: repo_root)
    monkeypatch.setattr(lgt.lal, "brief_note", lambda *_a: None)
    monkeypatch.setattr(lgt.lal, "origin_registry", lambda *_a: {})
    ctx = {"plan_tree": str(repo_root)}
    st = {"land_path": str(repo_root), "expected": "HEAD"}
    resolved = lgt._resolve_all(str(plan_dir), ctx, st)
    ids = [gid for gid, _ in resolved]
    assert "adversarial-review" in ids
    idx = ids.index("adversarial-review")
    preceding_argv = [gid for gid, g in resolved[:idx] if g.get("kind") == "argv"]
    assert preceding_argv == [], f"argv gates sorted before adversarial-review: {preceding_argv}"


def test_failed_answer_parks_without_fetch(tmp_path, monkeypatch):
    import land
    import land_route as lrt
    import land_steps

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ctx = {
        "root": str(tmp_path),
        "slug": "plan-x",
        "branch": "plan/plan-x",
        "default": "main",
        "remote": "origin",
        "resource": f"git:{tmp_path}",
        "plan_tree": str(tmp_path),
        "upstream": "origin/main",
    }
    st = {
        "plan_slug": "plan-x",
        "land_path": str(tmp_path),
        "gate_key": "m1:p1:c1:d1",
        "state": "gating",
        "review_ids": {"adversarial-review": "rev-abc123"},
        "last_review_id": "rev-abc123",
    }
    monkeypatch.setattr(lst, "state_path", lambda _root, _slug: state_dir / "land.json")
    monkeypatch.setattr(lst, "context", lambda _p: ctx)
    monkeypatch.setattr(land, "context", lambda _p: ctx)
    monkeypatch.setattr(land.lrg, "refusal", lambda *_a, **_kw: None)
    lst.save(str(plan_dir), ctx, st)

    fetch_called = []

    def fail_git(args, *_a, **_kw):
        if args and args[0] == "fetch":
            fetch_called.append(args)
        raise AssertionError(f"git must not be called on failed answer: {args}")

    monkeypatch.setattr(land_steps, "git", fail_git)
    monkeypatch.setattr(land, "land", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("land() must not run")))

    recorded = land.land_record(str(plan_dir), "adversarial-review", "failed", result_file="/tmp/findings.md")
    out = lrt.answer(str(plan_dir), recorded, land.land)

    assert fetch_called == []
    assert out["action"] == "land-parked"
    assert out["kind"] == "skill-gate-failed"
    assert out["gate"] == "adversarial-review"
    assert out["result_file"] == "/tmp/findings.md"
    assert out["recorded"]["outcome"] == "fail"
    assert out.get("review_id") == "rev-abc123"


def test_a_failed_acceptance_closeout_stops_before_any_model_gate():
    asked = []
    gates = [("a11y-review", {"kind": "skill"}),
             ("acceptance-closeout", {"kind": "argv", "argv": ["true"]}),
             ("llm-review-high", {"kind": "argv", "argv": ["true"]})]

    def run_one(gid, g, lock):
        asked.append(gid)
        return {"action": "land-parked"}

    results, _, directive = lgp.run_gates(
        gates, skill_handler=lambda gid, g: (asked.append(gid), None),
        cached_lookup=lambda gid: None, run_one=run_one, bare=dict)
    assert directive == {"action": "land-parked"} and asked == ["acceptance-closeout"], asked
