"""Cross-session wiring regression tests for auto-land budget overrides and review finding counts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import auto_land as al  # noqa: E402
import auto_rework as arw  # noqa: E402
import land  # noqa: E402
import land_pr_repair as lpr  # noqa: E402
import land_state as lst  # noqa: E402
import run_parsers as rp  # noqa: E402
import test_land_pr as tp  # noqa: E402


def _parse_run_land(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    rp._add_land_parsers(sub)
    return p.parse_args(argv)


def _seed_plan_clock_seconds(plan_dir: str | Path, seconds: float) -> None:
    p = Path(plan_dir) / "_auto_clock.json"
    p.write_text(json.dumps({
        "paused": True,
        "sessions": {"s01": {"intervals": [[1000.0, 1000.0 + seconds]]}},
    }))


def _make_review_log(path: Path, n_findings: int, prefix: str) -> str:
    items = [
        {"file": f"src/mod_{i}.py", "line": i + 1, "severity": "high", "rule": 1, "summary": f"{prefix} bug {i}"}
        for i in range(n_findings)
    ]
    path.write_text(f"```json\n{json.dumps(items)}\n```\n")
    return str(path)


def test_land_honors_auto_plan_budget_override_both_directions(tmp_path, monkeypatch):
    # Direction 1: budget 600 min, 200 min on clock -> lands (does not park at default 180 min)
    _, iso_big, edge_big = tp.make(tmp_path / "big", monkeypatch)
    plan_big = str(iso_big["plan_dir"])
    arw.sync_auto_overrides(plan_big, argparse.Namespace(auto_plan_budget_min=600.0))
    _seed_plan_clock_seconds(plan_big, 200 * 60.0)
    out_big = land.CLI["land"](plan_big, _parse_run_land(["land", plan_big, "--auto", "--auto-plan-budget-min", "600"]))
    assert out_big["action"] == "landed", out_big
    assert edge_big.merged is not None

    # Direction 2: budget 30 min, 100 min on clock -> parks auto-clock-expired (does not merge)
    _, iso_small, edge_small = tp.make(tmp_path / "small", monkeypatch)
    plan_small = str(iso_small["plan_dir"])
    _seed_plan_clock_seconds(plan_small, 100 * 60.0)
    out_small = land.CLI["land"](plan_small, _parse_run_land(["land", plan_small, "--auto", "--auto-plan-budget-min", "30"]))
    assert out_small["action"] == "land-parked" and out_small["kind"] == "auto-clock-expired", out_small
    assert edge_small.merged is None

    # Standalone land.py parser accepts all 3 --auto-* budget flags identically to run_parsers.py
    sp_standalone = argparse.ArgumentParser()
    al.add_land_flags(sp_standalone)
    parsed = sp_standalone.parse_args([
        "--auto", "--auto-max-rework", "3", "--auto-session-budget-min", "60", "--auto-plan-budget-min", "240",
    ])
    assert parsed.auto is True and parsed.auto_max_rework == 3
    assert parsed.auto_session_budget_min == 60.0 and parsed.auto_plan_budget_min == 240.0


def test_review_repair_uses_real_finding_counts_for_shrinking_and_stagnating(tmp_path, monkeypatch):
    gates = {"llm-review-medium": {"kind": "argv", "argv": ["true"], "env_allowlist": ["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"]}}
    # 1. Shrinking findings 10 -> 5 -> 1: runs repair rounds 1, 2, AND 3 (no false stagnation)
    _, iso_shrink, _ = tp.make(tmp_path / "shrink", monkeypatch)
    plan_s = iso_shrink["plan_dir"]
    ctx_s = lst.context(str(plan_s))
    assert ctx_s is not None
    st_s: dict[str, Any] = {**lst.new_state(ctx_s), "auto": True, "lane": "pr", "reviewed_sha": lst.rev(ctx_s["plan_tree"], "HEAD")}
    view_s = {"land_path": ctx_s["plan_tree"], "expected": lst.rev(ctx_s["root"], ctx_s["upstream"])}
    monkeypatch.setattr(lpr, "_dry_run", lambda p, add: None)
    monkeypatch.setattr(lpr, "_status", lambda p, sid: "DONE")

    log10 = _make_review_log(plan_s / "r1.log", 10, "r1")
    assert al.gate_findings_count("llm-review-medium", gates["llm-review-medium"], "fail", Path(log10).read_text()) == 10
    for idx, (n_find, key) in enumerate(((10, "k1"), (5, "k2"), (1, "k3")), start=1):
        st_s["gate_key"] = key
        log_path = _make_review_log(plan_s / f"shrink_{idx}.log", n_find, f"round{idx}")
        rec = {"gate_id": "llm-review-medium", "outcome": "fail", "findings_count": 1, "log": log_path}
        res = lpr.local_gate_repair(str(plan_s), ctx_s, st_s, view_s, [rec], gates)
        assert res is not None and res["action"] == "land-repair" and res["round"] == idx, (idx, res)
    assert [e["count"] for e in st_s["auto_review_history"]["llm-review-medium"]] == [10, 5, 1]

    # 2. Stagnating findings 2 -> 2 -> 2: parks repair-stagnated on round 3
    _, iso_stag, _ = tp.make(tmp_path / "stag", monkeypatch)
    plan_t = iso_stag["plan_dir"]
    ctx_t = lst.context(str(plan_t))
    assert ctx_t is not None
    st_t: dict[str, Any] = {**lst.new_state(ctx_t), "auto": True, "lane": "pr", "reviewed_sha": lst.rev(ctx_t["plan_tree"], "HEAD")}
    view_t = {"land_path": ctx_t["plan_tree"], "expected": lst.rev(ctx_t["root"], ctx_t["upstream"])}
    for idx, key in enumerate(("k1", "k2", "k3"), start=1):
        st_t["gate_key"] = key
        log_path = _make_review_log(plan_t / f"stag_{idx}.log", 2, f"stag{idx}")
        rec = {"gate_id": "llm-review-medium", "outcome": "fail", "findings_count": 1, "log": log_path}
        res = lpr.local_gate_repair(str(plan_t), ctx_t, st_t, view_t, [rec], gates)
        if idx < 3:
            assert res is not None and res["action"] == "land-repair" and res["round"] == idx, (idx, res)
        else:
            assert res is not None and res["action"] == "land-parked" and res["kind"] == "repair-stagnated", res


def test_plan_no_auto_disables_prior_land_auto_and_no_auto_land_preserves_auto_mode(tmp_path, monkeypatch):
    import auto_policy as ap  # noqa: PLC0415
    import land_route as lrt  # noqa: PLC0415

    # Case 1: land.json {auto:true} -> plan --no-auto -> plain land-resume & answer() do NOT auto-merge
    _, iso, edge = tp.make(tmp_path / "no_auto", monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ctx = lst.context(plan_dir)
    assert ctx is not None
    st = {**lst.new_state(ctx), "lane": "pr", "auto": True}
    lst.save(plan_dir, ctx, st)
    ap.set_auto_mode(plan_dir, True)

    arw.sync_plan_auto_mode(plan_dir, argparse.Namespace(auto=False, no_auto=True, no_auto_land=False))
    assert ap.get_auto_mode(plan_dir) is False
    assert arw.get_auto_overrides(plan_dir).get("no_auto_land") is True
    assert al.is_auto_active(plan_dir, st) is False

    out_resume = land.CLI["land-resume"](plan_dir, _parse_run_land(["land-resume", plan_dir]))
    assert out_resume["action"] in ("pr-ready", "land-parked"), out_resume
    assert edge.merged is None

    out_ans = lrt.answer(plan_dir, {"action": "recorded"}, land.land)
    assert out_ans["action"] in ("pr-ready", "land-parked"), out_ans
    assert edge.merged is None

    # Case 2: plan --auto --no-auto-land preserves run_state.json["auto_mode"] == True while blocking auto-land
    _, iso2, edge2 = tp.make(tmp_path / "no_auto_land", monkeypatch)
    plan_dir2 = str(iso2["plan_dir"])
    arw.sync_plan_auto_mode(plan_dir2, argparse.Namespace(auto=True, no_auto=False, no_auto_land=True))
    out2 = land.CLI["land"](plan_dir2, _parse_run_land(["land", plan_dir2]))
    assert out2["action"] in ("pr-ready", "land-parked", "land-awaits-review"), out2
    assert edge2.merged is None
    assert ap.get_auto_mode(plan_dir2) is True
    assert arw.get_auto_overrides(plan_dir2).get("no_auto_land") is True


def test_shipping_runtime_guard_blocks_prod_deploy_under_auto_only(tmp_path):
    import auto_policy as ap  # noqa: PLC0415
    import shipping as shp  # noqa: PLC0415

    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    deploy_step = {"name": "deploy", "kind": "argv", "target": "prod", "argv": ["deploy-prod.sh"]}
    assert shp._runtime_guard(str(plan_dir), {}, "s01", [deploy_step], {}, False, False) is None
    ap.set_auto_mode(plan_dir, True)
    hit = shp._runtime_guard(str(plan_dir), {}, "s01", [deploy_step], {}, False, False)
    assert hit is not None and hit["reason"] == "auto-safety-rail"
    assert hit["extra"]["rail"] == ap.RAIL_IRREVERSIBLE_EXTERNAL


def test_pre_publish_blocks_secret_file_inside_plan_record(tmp_path, monkeypatch):
    import auto_land_guards as alg  # noqa: PLC0415
    import auto_policy as ap  # noqa: PLC0415

    _, iso, _ = tp.make(tmp_path / "sec", monkeypatch)
    plan_dir = iso["plan_dir"]
    ctx = lst.context(str(plan_dir))
    assert ctx is not None
    (plan_dir / "leak.key").write_text("PRIVATE KEY\n")
    base = lst.rev(ctx["root"], ctx["upstream"])
    head = lst.rev(ctx["plan_tree"], "HEAD")
    hit = alg.pre_publish_check(plan_dir, ctx, lst.new_state(ctx), base, head, ctx["plan_tree"])
    assert hit is not None and hit[0] == "auto-land-restricted-path" and hit[2] == ap.RAIL_SECURITY_EGRESS_WAIVER


def test_pre_publish_restricted_path_names_files_and_hint(tmp_path, monkeypatch):
    import auto_land_guards as alg  # noqa: PLC0415
    import auto_policy as ap  # noqa: PLC0415

    _, iso, _ = tp.make(tmp_path / "rpath", monkeypatch)
    plan_dir = iso["plan_dir"]
    ctx = lst.context(str(plan_dir))
    assert ctx is not None
    base = lst.rev(ctx["root"], ctx["upstream"])
    head = lst.rev(ctx["plan_tree"], "HEAD")
    fake_hits = [f"hooks/h{i}.py" for i in range(6)]
    monkeypatch.setattr(lst, "range_files", lambda *_a: fake_hits)
    monkeypatch.setattr(ap, "find_restricted_or_secret_paths", lambda *_a, **_k: fake_hits)
    hit = alg.pre_publish_check(plan_dir, ctx, lst.new_state(ctx), base, head, ctx["plan_tree"])
    assert hit is not None and hit[0] == "auto-land-restricted-path" and hit[2] == ap.RAIL_SECURITY_EGRESS_WAIVER
    assert "hooks/h0.py" in hit[1] and "(+1 more)" in hit[1] and "--no-auto-land" in hit[1]

    monkeypatch.setattr(ap, "find_restricted_or_secret_paths", lambda *_a, **_k: None)
    hit_closed = alg.pre_publish_check(plan_dir, ctx, lst.new_state(ctx), base, head, ctx["plan_tree"])
    assert hit_closed is not None and hit_closed[0] == "auto-land-restricted-path"
    assert "fail-closed" in hit_closed[1] and "--no-auto-land" in hit_closed[1]


def test_auto_rework_halts_immediately_on_rail3_auth_required(tmp_path):
    import auto_policy as ap  # noqa: PLC0415

    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    state: dict[str, Any] = {"rework_count": 0, "max_rework": 4, "on_fail": "rework"}
    arw.record_gate_telemetry(plan_dir, "s01", state, "pytest", "Error: authentication required (401)", 1, passed=False)
    res = arw.evaluate_auto_failure(plan_dir, "s01", state, "pytest", "authentication required", plan_dir / "fb.md")
    assert res is not None and res[0] == "halt" and ap.RAIL_AUTH_CREDENTIALS in res[1]["reason"]


def test_auto_rework_ignores_bare_auth_required_identifier_in_review_prose(tmp_path):
    import auto_policy as ap  # noqa: PLC0415

    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    ap.set_auto_mode(plan_dir, True)
    state: dict[str, Any] = {"rework_count": 0, "max_rework": 4, "on_fail": "rework"}
    prose = "Structured safety flags bypass retry restrictions: tested prod_deploy and auth_required in closeout_normalize.py."
    arw.record_gate_telemetry(plan_dir, "s02", state, "gate:llm-review-medium", prose, 1, passed=False)
    res = arw.evaluate_auto_failure(plan_dir, "s02", state, "gate:llm-review-medium", prose, plan_dir / "fb.md")
    assert res is not None and res[0] != "halt" or (res is not None and ap.RAIL_AUTH_CREDENTIALS not in res[1].get("reason", ""))


def test_land_record_never_passes_when_blocking_findings_positive(tmp_path, monkeypatch):
    import land_answer as la  # noqa: PLC0415
    import land_pr as lp  # noqa: PLC0415

    _, iso, _ = tp.make(tmp_path / "f8", monkeypatch)
    plan_dir = str(iso["plan_dir"])
    ctx = lst.context(plan_dir)
    assert ctx is not None
    st = {**lst.new_state(ctx), "gate_key": "gk-1"}
    lst.save(plan_dir, ctx, st)
    monkeypatch.setattr(land.lrg, "refusal", lambda *_a, **_kw: None)
    rec = land.land_record(plan_dir, "adversarial-review", "passed", findings_count=2)
    assert rec["action"] == "error" and "findings-count" in rec["message"]
    assert not lst.load(plan_dir, ctx).get("skill_gates")
    assert la.effective_gate_outcome({"outcome": "pass", "findings_count": 1}) == "fail"
    try:
        lp._gate_verdict(plan_dir, [{"gate_id": "adversarial-review", "outcome": "pass", "findings_count": 1}])
    except lp.Stop as stop:
        assert stop.kind == "gate-failed"
    else:
        raise AssertionError("expected Stop(gate-failed) for positive findings_count")


def test_land_pr_and_local_track_active_clock_interval(tmp_path, monkeypatch):
    import auto_policy as ap  # noqa: PLC0415
    import land_local as lloc  # noqa: PLC0415

    _, iso, _ = tp.make(tmp_path / "clk", monkeypatch)
    plan_dir = iso["plan_dir"]
    ap.set_auto_mode(plan_dir, True)
    land.CLI["land"](str(plan_dir), _parse_run_land(["land", str(plan_dir), "--auto"]))
    clock = json.loads((plan_dir / "_auto_clock.json").read_text())
    assert "land" in clock["sessions"] and len(clock["sessions"]["land"]["intervals"]) >= 1
    assert clock["sessions"]["land"]["intervals"][-1][1] is not None

    _, iso2, _ = tp.make(tmp_path / "clk_loc", monkeypatch)
    plan_dir2 = iso2["plan_dir"]
    ap.set_auto_mode(plan_dir2, True)
    lloc.land_local(str(plan_dir2), auto=True)
    clock2 = json.loads((plan_dir2 / "_auto_clock.json").read_text())
    assert "land" in clock2["sessions"] and clock2["sessions"]["land"]["intervals"][-1][1] is not None


def _land_auto(iso):
    plan = str(iso["plan_dir"])
    return land.CLI["land"](plan, _parse_run_land(["land", plan, "--auto"]))


def test_a_plan_that_rewrites_its_failing_gate_does_not_land_under_auto(tmp_path, monkeypatch):
    """The plan's gate fails on main. The plan branch replaces it with `true` as an at_land entry."""
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates={"marker-gate": tp.gate("exit 1")})
    reg = iso["tree"] / ".claude" / "eval-gates.json"
    tp.fix.work(iso["tree"], ".claude/eval-gates.json",
                json.dumps({**json.loads(reg.read_text()), "marker-gate": {**tp.gate("true"), "at_land": True}}))
    out = _land_auto(iso)
    assert (out["action"], out["kind"]) == ("land-parked", "auto-land-gate-change"), out
    assert "'marker-gate'" in out["brief"] and "--no-auto-land" in out["brief"]
    assert edge.merged is None and tp.pushed(fx, iso) is None


def test_a_plan_that_adds_a_new_gate_still_lands_under_auto(tmp_path, monkeypatch):
    _, iso, edge = tp.make(tmp_path, monkeypatch)
    reg = iso["tree"] / ".claude" / "eval-gates.json"
    tp.fix.work(iso["tree"], ".claude/eval-gates.json",
                json.dumps({**json.loads(reg.read_text()), "one-more": {**tp.gate("true"), "at_land": True}}))
    out = _land_auto(iso)
    assert out["action"] == "landed" and edge.merged is not None, out
