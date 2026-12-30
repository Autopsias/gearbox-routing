"""DR-01 & DR-02 tests: autonomous blocker triage, audited requeue, DAG continuation, and end-to-end --auto wiring."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
BUILD_PLAN = SCRIPTS.parent.parent / "plan-builder" / "scripts"
for p in (SCRIPTS, BUILD_PLAN):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import article_block as ab  # noqa: E402
import auto_policy as ap  # noqa: E402
import auto_triage as at  # noqa: E402
import begin_guard as bg  # noqa: E402
import build_plan as bp  # noqa: E402
import closeout_pipeline as cp  # noqa: E402
import dispatch as dsp  # noqa: E402
import land  # noqa: E402
import land_local  # noqa: E402
import land_pr  # noqa: E402
import manifest_io as mio  # noqa: E402
import plan_mutate as pm  # noqa: E402
import run  # noqa: E402
import run_parsers as rp  # noqa: E402
import run_state_io as rsi  # noqa: E402
import test_land_pr as tp  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(root, "add", "app.py")
    _git(root, "commit", "-m", "init")
    return root


def _make_full_plan(root: Path, slug: str, sessions: list[dict[str, Any]], items: list[dict[str, Any]]) -> Path:
    plan_dir = root / "_plans" / slug
    plan_dir.mkdir(parents=True, exist_ok=True)
    spec = {
        "title": f"Plan {slug}",
        "slug": slug,
        "subtitle": "Test plan",
        "created": "2026-12-08",
        "categories": [{"key": "work", "label": "Work"}],
        "items": items,
        "sessions": sessions,
        "phases": [{"id": "p1", "title": "Phase 1", "sessions": [s["id"] for s in sessions]}],
        "infographic": {
            "type": "phase-journey", "title": "t",
            "phases": [{"num": 1, "name": "P1", "items": [i["id"] for i in items]}],
            "anchor_now": {"name": "a", "tagline": "b"},
            "anchor_goal": {"name": "c", "tagline": "d"},
        },
    }
    bp.build(spec, plan_dir, project_root=str(root))
    return plan_dir


def _item(iid: str, touches: str = "app.py") -> dict[str, Any]:
    return {"id": iid, "title": f"Item {iid}", "category": "work", "summary": f"Do {iid}", "touches": touches}


def _sess(sid: str, items: list[str], *, deps: list[str] | None = None, dispatch_extra: dict[str, Any] | None = None) -> dict[str, Any]:
    disp: dict[str, Any] = {"depends_on": list(deps or [])}
    if dispatch_extra:
        disp.update(dispatch_extra)
    return {
        "id": sid, "title": f"Session {sid}", "items": items, "model": "Sonnet",
        "task_class": "standard_build", "human_summary": f"Run {sid}", "prompt": f"Work on {sid}.",
        "dispatch": disp,
    }


def _write_closeout_file(path: Path, sid: str, result: str, completed: list[str], blocked: list[str], **extra: Any) -> Path:
    payload: dict[str, Any] = {
        "session": sid, "result": result, "items_completed": completed, "items_blocked": blocked,
        "notes": {sid: extra.pop("note", f"{sid} {result}")},
    }
    if result == "BLOCKED" and "decision_brief" not in extra:
        payload["decision_brief"] = {
            "attempts": ["Ran pytest on local module"],
            "findings": [{"source": "pytest", "takeaway": "Local test fixture mismatch"}],
            "options": ["Update test import", "Halt"],
            "recommendation": "Update test import",
            "owner_call": None,
        }
    payload.update(extra)
    path.write_text(f"Done.\n\n<plan-execute-closeout>\n{json.dumps(payload)}\n</plan-execute-closeout>\n", encoding="utf-8")
    return path


def _call_json(fn: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*args, **kwargs)
    return json.loads(buf.getvalue())


def _record_receipt(plan_dir: Path, sid: str) -> None:
    rsi.record_receipt(plan_dir, sid, agent_id=f"ag-{sid}", generation=0, attempt=1)


# ---------------------------------------------------------------------------
# DR-01: Pre-triage telemetry, safety rails, fail-closed, caps, audited requeue
# ---------------------------------------------------------------------------

def test_first_attempt_blocked_cmd_apply_writes_pre_triage_and_dispatches_triage(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-triage", [_sess("s01", ["it-1"]), _sess("s02", ["it-2"])], [_item("it-1"), _item("it-2")])
    ap.set_auto_mode(plan_dir, True)
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    out_file = _write_closeout_file(tmp_path / "co.txt", "s01", "BLOCKED", [], ["it-1"])

    res = _call_json(run.cmd_apply, str(plan_dir), "s01", str(out_file))
    assert res["applied"] is True
    assert res["halted"] is False, "eligible local block must NOT set global halt"
    assert (plan_dir / "_verify_state" / "s01.pre_triage.json").is_file()
    triage = res["auto_triage"]
    assert triage["action"] == "auto-triage"
    assert triage["model"] == "Opus" and triage["task_class"] == "deep_reasoning"
    dec = Path(triage["decision_file"])
    assert dec.is_file() and dec.parent.name == "_decisions" and dec.name.startswith("s01.auto-")
    assert 'kind: "auto_triage"' in dec.read_text(encoding="utf-8")
    events = [json.loads(ln) for ln in (plan_dir / "run.ndjson").read_text(encoding="utf-8").splitlines()]
    assert any(e.get("event") == "auto_triage_dispatched" for e in events)


def test_euphemistic_prose_overridden_by_deterministic_telemetry(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-euph", [_sess("s01", ["it-1"])], [_item("it-1")])
    ap.set_auto_mode(plan_dir, True)
    parsed = {"session": "s01", "result": "BLOCKED", "items_completed": [], "items_blocked": ["it-1"], "notes": {"s01": "tiny config tweak"}, "decision_brief": {"summary": "minor config tweak"}}

    # 1. .env dirty file in pre_triage overrides euphemistic prose -> Rail 2 halt
    (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    at.write_pre_triage_telemetry(plan_dir, "s01", parsed, mio.load_manifest(plan_dir))
    v1 = at.evaluate_blocked_triage(plan_dir, "s01", parsed)
    assert v1["action"] == "halt" and v1["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER and v1["plan_wide_stop"] is True
    (root / ".env").unlink()

    # 2. gitleaks in _verify_state/<sid>.json overrides euphemistic prose -> Rail 2 halt
    vpath = plan_dir / "_verify_state" / "s01.json"
    vpath.write_text(json.dumps({"last_gate_telemetry": {"exit_code": 1, "safety_verdict": {"allowed_auto": False, "rail": ap.RAIL_SECURITY_EGRESS_WAIVER, "reason": "gitleaks hit"}}}), encoding="utf-8")
    v2 = at.evaluate_blocked_triage(plan_dir, "s01", parsed)
    assert v2["action"] == "halt" and v2["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER
    vpath.unlink()

    # 3. guards_irreversible in manifest_flags overrides euphemistic prose -> Rail 4 halt
    m = mio.load_manifest(plan_dir)
    m["sessions"][0]["dispatch"]["guards_irreversible"] = True
    at.write_pre_triage_telemetry(plan_dir, "s01", parsed, m)
    v3 = at.evaluate_blocked_triage(plan_dir, "s01", parsed, m)
    assert v3["action"] == "halt" and v3["rail"] == ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT


def test_missing_or_corrupt_telemetry_fails_closed(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-failclosed", [_sess("s01", ["it-1"])], [_item("it-1")])
    ap.set_auto_mode(plan_dir, True)
    parsed = {"session": "s01", "result": "BLOCKED", "items_completed": [], "items_blocked": ["it-1"], "notes": {"s01": "local snag"}}

    # Missing telemetry -> fail closed
    v_miss = at.evaluate_blocked_triage(plan_dir, "s01", parsed)
    assert v_miss["action"] == "halt" and v_miss["rail"] == ap.RAIL_UNKNOWN_FAIL_CLOSED

    # Corrupt pre_triage.json -> fail closed
    vdir = plan_dir / "_verify_state"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "s01.pre_triage.json").write_text("{corrupt", encoding="utf-8")
    v_corrupt_pre = at.evaluate_blocked_triage(plan_dir, "s01", parsed)
    assert v_corrupt_pre["action"] == "halt" and v_corrupt_pre["rail"] == ap.RAIL_UNKNOWN_FAIL_CLOSED

    # Corrupt _verify_state/s01.json -> fail closed
    (vdir / "s01.json").write_text("{corrupt", encoding="utf-8")
    v_corrupt_v = at.evaluate_blocked_triage(plan_dir, "s01", parsed)
    assert v_corrupt_v["action"] == "halt" and v_corrupt_v["rail"] == ap.RAIL_UNKNOWN_FAIL_CLOSED


def test_session_clock_past_threshold_does_not_halt_triage(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-clock", [_sess("s01", ["it-1"])], [_item("it-1")])
    ap.set_auto_mode(plan_dir, True)
    ap.clock_start(plan_dir, "s01", now=time.time() - 120 * 60)  # 2x the 45 min session threshold
    assert at._check_triage_eligibility(plan_dir, "s01", mio.load_manifest(plan_dir)) is None
    assert "session_clock_notice" in (plan_dir / "run.ndjson").read_text()


def test_requeue_amend_and_add_session_remediation_ineligible_and_begin_refusal(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-requeue", [_sess("s01", ["it-1"]), _sess("s02", ["it-2"])], [_item("it-1"), _item("it-2")])
    ap.set_auto_mode(plan_dir, True)

    # Path A: amend-session on s01
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    co1 = _write_closeout_file(tmp_path / "co1.txt", "s01", "BLOCKED", [], ["it-1"])
    _call_json(run.cmd_apply, str(plan_dir), "s01", str(co1))
    # Refuses while batch lock is still held
    with pytest.raises(pm.MutationError, match="batch lock"):
        pm.requeue_blocked_for_triage(plan_dir, "s01", mode="amend-session", prompt="Fixed prompt.")
    rsi.release_lock(plan_dir)
    res_a = pm.requeue_blocked_for_triage(plan_dir, "s01", mode="amend-session", prompt="Fixed prompt.")
    assert res_a["mode"] == "amend-session" and res_a["triage_depth"] == 1
    assert any("_closeouts/s01.r1.json" in x for x in res_a["archived"])
    assert ab.read_all_statuses((plan_dir / "PLAN.html").read_text(encoding="utf-8"))["s01"] == "TODO"

    # 2nd block on s01 hits per-session cap (1) -> halts cleanly
    parsed_s01 = {"session": "s01", "result": "BLOCKED", "items_completed": [], "items_blocked": ["it-1"], "notes": {"s01": "second snag"}}
    at.write_pre_triage_telemetry(plan_dir, "s01", parsed_s01)
    v_cap = at.evaluate_blocked_triage(plan_dir, "s01", parsed_s01)
    assert v_cap["action"] == "halt" and "per-session triage cap" in v_cap["reason"]

    # Path B: add-session remediation prerequisite on s02
    _call_json(run.cmd_begin, str(plan_dir), ["s02"], isolate=False)
    _record_receipt(plan_dir, "s02")
    co2 = _write_closeout_file(tmp_path / "co2.txt", "s02", "BLOCKED", [], ["it-2"])
    _call_json(run.cmd_apply, str(plan_dir), "s02", str(co2))
    rsi.release_lock(plan_dir)
    res_b = pm.requeue_blocked_for_triage(
        plan_dir, "s02", mode="add-session",
        remediation={"sid": "s02r", "title": "Fix prereq", "new_items": ["it-2r|work|Fix prereq"], "prompt": "Fix it.", "infographic_group": "P1"},
    )
    assert res_b["remediation_session"] == "s02r"
    assert any("_closeouts/s02.r1.json" in x for x in res_b["archived"])
    m = mio.load_manifest(plan_dir)
    by_id = mio.session_by_id(m)
    assert by_id["s02r"]["triage_eligible"] is False
    assert by_id["s02r"]["triage_depth"] == 1
    assert by_id["s02r"]["origin_triage_for"] == "s02"
    assert "s02r" in by_id["s02"]["dispatch"]["depends_on"]

    # Direct begin on requeued original s02 refuses while remediation prereq s02r is still TODO
    statuses = ab.read_all_statuses((plan_dir / "PLAN.html").read_text(encoding="utf-8"))
    refusal = bg.check(str(plan_dir), by_id, statuses, ["s02"])
    assert refusal is not None and "s02r" in refusal
    with pytest.raises(SystemExit, match="s02r"):
        run.cmd_begin(str(plan_dir), ["s02"], isolate=False)

    # Blocked remediation session s02r is permanently refused triage even while plan triage budget remains (2/3)
    parsed_rem = {"session": "s02r", "result": "BLOCKED", "items_completed": [], "items_blocked": ["it-2r"], "notes": {"s02r": "snag"}}
    at.write_pre_triage_telemetry(plan_dir, "s02r", parsed_rem, m)
    v_rem = at.evaluate_blocked_triage(plan_dir, "s02r", parsed_rem, m)
    assert v_rem["action"] == "halt" and "permanently triage-ineligible" in v_rem["reason"]


def test_plan_level_triage_cap_halts_cleanly(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    sessions = [_sess(f"s0{i}", [f"it-{i}"]) for i in range(1, 5)]
    items = [_item(f"it-{i}") for i in range(1, 5)]
    plan_dir = _make_full_plan(root, "p-cap3", sessions, items)
    ap.set_auto_mode(plan_dir, True)
    for i in range(1, 5):
        sid = f"s0{i}"
        parsed = {"session": sid, "result": "BLOCKED", "items_completed": [], "items_blocked": [f"it-{i}"], "notes": {sid: "local snag"}}
        at.write_pre_triage_telemetry(plan_dir, sid, parsed)
        verdict = at.evaluate_blocked_triage(plan_dir, sid, parsed)
        if i <= 3:
            assert verdict["action"] == "auto-triage" and verdict["plan_triage_count"] == i
        else:
            assert verdict["action"] == "halt" and "plan triage cap" in verdict["reason"]


# ---------------------------------------------------------------------------
# DR-02: DAG continuation, completed_or_terminal, parallel_group, hygiene, land guards, plan-wide stops
# ---------------------------------------------------------------------------

def test_full_apply_plan_begin_diamond_dag_continuation_and_consolidated_halt(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    sessions = [
        _sess("s01", ["it-1"]),
        _sess("s02", ["it-2"]),
        _sess("s03", ["it-3"], deps=["s01"]),
        _sess("s04", ["it-4"], deps=["s01", "s02"], dispatch_extra={"depends_on_policy": "completed_or_terminal"}),
    ]
    items = [_item(f"it-{i}") for i in range(1, 5)]
    plan_dir = _make_full_plan(root, "p-dag", sessions, items)
    ap.set_auto_mode(plan_dir, True)

    # s01 hits local auth blocker (Rail 3 -> local block, no global halt)
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    co1 = _write_closeout_file(tmp_path / "co1.txt", "s01", "BLOCKED", [], ["it-1"], note="missing api key for branch A")
    res1 = _call_json(run.cmd_apply, str(plan_dir), "s01", str(co1))
    assert res1["halted"] is False
    rsi.release_lock(plan_dir)

    # plan --auto continues with independent branch s02
    act1 = _call_json(run.cmd_plan, str(plan_dir), False, None, True)
    assert act1["action"] == "dispatch" and [m["id"] for m in act1["batch"]] == ["s02"]
    assert act1["continuing_past_local_block"] == ["s01"]
    assert set(act1["blocked_by_upstream"]) == {"s03", "s04"}

    # begin & complete s02
    _call_json(run.cmd_begin, str(plan_dir), ["s02"], isolate=False)
    _record_receipt(plan_dir, "s02")
    co2 = _write_closeout_file(tmp_path / "co2.txt", "s02", "DONE", ["it-2"], [])
    _call_json(run.cmd_apply, str(plan_dir), "s02", str(co2))
    rsi.release_lock(plan_dir)

    # Next plan --auto does NOT dispatch completed_or_terminal s04 over BLOCKED s01; emits consolidated blocked payload
    act2 = _call_json(run.cmd_plan, str(plan_dir), False, None, True)
    assert act2["action"] == "blocked"
    assert act2["sessions"] == ["s01"]
    assert set(act2["blocked_by_upstream"]) == {"s03", "s04"}
    assert act2["completed"] == ["s02"]

    # Direct begin refuses s01 (BLOCKED) and s04 (completed_or_terminal over BLOCKED under --auto)
    by_id = mio.session_by_id(mio.load_manifest(plan_dir))
    statuses = ab.read_all_statuses((plan_dir / "PLAN.html").read_text(encoding="utf-8"))
    assert bg.check(str(plan_dir), by_id, statuses, ["s01"], auto_mode=True) is not None
    assert bg.check(str(plan_dir), by_id, statuses, ["s04"], auto_mode=True) is not None

    # Non---auto fail-fast behavior unchanged
    act_non_auto = dsp.next_action(mio.load_manifest(plan_dir), statuses, auto_mode=False)
    assert act_non_auto["action"] == "blocked" and act_non_auto["sessions"] == ["s01"]


def test_land_entrypoints_all_refuse_blocked_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, iso, _edge = tp.make(tmp_path / "land_blocked", monkeypatch)
    plan_dir = iso["plan_dir"]
    ap.set_auto_mode(plan_dir, True)
    (plan_dir / "manifest.json").write_text(json.dumps({"plan_schema_version": 7, "title": "t", "items": [], "sessions": [{"id": "s01", "dispatch": {}}]}), encoding="utf-8")
    (plan_dir / "PLAN.html").write_text('<!-- ARTICLE:s01:BEGIN -->\n<article data-id="s01" data-status="BLOCKED"><span class="badge">BLOCKED</span></article>\n<!-- ARTICLE:s01:END -->\n', encoding="utf-8")

    def _parse(argv: list[str]) -> argparse.Namespace:
        p = argparse.ArgumentParser()
        sub = p.add_subparsers(dest="cmd", required=True)
        rp._add_land_parsers(sub)
        return p.parse_args(argv)

    out_land = land.CLI["land"](str(plan_dir), _parse(["land", str(plan_dir), "--auto"]))
    out_resume = land.CLI["land-resume"](str(plan_dir), _parse(["land-resume", str(plan_dir), "--auto"]))
    out_local = land_local.land_local(str(plan_dir), auto=True)
    out_pr = land_pr.land_pr(str(plan_dir), auto=True)
    for out in (out_land, out_resume, out_local, out_pr):
        assert out["action"] == "land-parked" and out["kind"] == "blocked-session", out


def test_parallel_group_integrates_group_and_surviving_sibling_worktrees(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    sessions = [
        _sess("s01", ["it-1"], dispatch_extra={"parallel_group": "g1", "isolation": "worktree"}),
        _sess("s02", ["it-2"], dispatch_extra={"parallel_group": "g1", "isolation": "worktree"}),
        _sess("s03", ["it-3"], deps=["s01", "s02"], dispatch_extra={"integrates_group": "g1"}),
    ]
    plan_dir = _make_full_plan(root, "p-pg", sessions, [_item("it-1", "a.py"), _item("it-2", "b.py"), _item("it-3", "c.py")])
    wt_dir = plan_dir / "_worktrees" / "s02"
    wt_dir.mkdir(parents=True, exist_ok=True)
    (wt_dir / "marker.txt").write_text("keep me\n", encoding="utf-8")
    (plan_dir / "_worktrees" / "g1.json").write_text(json.dumps({"group": "g1", "members": {"s02": {"path": str(wt_dir)}}}), encoding="utf-8")

    manifest = mio.load_manifest(plan_dir)
    statuses = {"s01": "BLOCKED", "s02": "DONE", "s03": "TODO"}
    act = dsp.next_action(manifest, statuses, auto_mode=True, plan_dir=str(plan_dir))
    assert act["action"] == "blocked"
    assert "s03" in act["blocked_by_upstream"]
    assert any(w["session"] == "s02" and Path(w["path"]).resolve() == wt_dir.resolve() for w in act["surviving_worktrees"])
    assert wt_dir.is_dir() and (wt_dir / "marker.txt").is_file(), "surviving sibling worktree must NEVER be deleted"


def test_non_worktree_blocked_staged_and_unstaged_edits_quarantined_before_begin(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-hyg", [_sess("s01", ["it-1"]), _sess("s02", ["it-2"])], [_item("it-1"), _item("it-2")])
    ap.set_auto_mode(plan_dir, True)
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="BLOCKED", note="blocked")

    # Create BOTH staged and unstaged tracked edits plus untracked scratch
    (root / "app.py").write_text("x = 2  # staged\n", encoding="utf-8")
    _git(root, "add", "app.py")
    (root / "app.py").write_text("x = 3  # unstaged\n", encoding="utf-8")
    (root / "scratch.tmp").write_text("temp\n", encoding="utf-8")

    out = _call_json(run.cmd_begin, str(plan_dir), ["s02"], isolate=False)
    assert out["action"] == "dispatch" and [m["id"] for m in out["batch"]] == ["s02"]
    import auto_hygiene_git as ahg  # noqa: PLC0415
    tracked, untracked, _, _ = ahg.parse_porcelain_z(root)
    assert tracked == [] and untracked == []
    assert (root / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    assert not (root / "scratch.tmp").exists()


def test_every_plan_wide_stop_halts_all_branches_even_with_ready_sibling(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    manifest = {"sessions": [_sess("s01", ["it-1"]), _sess("s02", ["it-2"])], "items": [_item("it-1"), _item("it-2")]}

    # 1. Rail 2 security/egress stop
    p1 = _make_full_plan(root, "p-stop-rail2", manifest["sessions"], manifest["items"])
    (p1 / "_verify_state").mkdir(exist_ok=True)
    (p1 / "_verify_state" / "s01.json").write_text(json.dumps({"last_gate_telemetry": {"exit_code": 1, "safety_verdict": {"allowed_auto": False, "rail": ap.RAIL_SECURITY_EGRESS_WAIVER, "reason": "gitleaks"}}}), encoding="utf-8")
    a1 = dsp.next_action(mio.load_manifest(p1), {"s01": "BLOCKED", "s02": "TODO"}, auto_mode=True, plan_dir=str(p1))
    assert a1["action"] == "halted" and a1["plan_wide_stop"]["kind"] == "rail2_security_egress"

    # 2. Restricted verifier park (on_box_review) even when status is AWAITS_REVIEW
    p2 = _make_full_plan(root, "p-stop-onbox", manifest["sessions"], manifest["items"])
    (p2 / "_verify_state").mkdir(exist_ok=True)
    (p2 / "_verify_state" / "s01.json").write_text(json.dumps({"on_box_review": {"gate": "llm-review", "cause": "restricted", "reason": "restricted tree"}}), encoding="utf-8")
    a2 = dsp.next_action(mio.load_manifest(p2), {"s01": "AWAITS_REVIEW", "s02": "TODO"}, auto_mode=True, plan_dir=str(p2))
    assert a2["action"] == "halted" and a2["plan_wide_stop"]["kind"] == "on_box_review"

    # 3. Shared action-budget exhaustion
    p3 = _make_full_plan(root, "p-stop-budget", manifest["sessions"], manifest["items"])
    st3 = rsi.load_state(p3)
    st3["auto_actions"] = {"plan": 25, "sessions": {"s01": 5}}
    rsi.save_state(p3, st3)
    a3 = dsp.next_action(mio.load_manifest(p3), {"s01": "BLOCKED", "s02": "TODO"}, auto_mode=True, plan_dir=str(p3))
    assert a3["action"] == "halted" and a3["plan_wide_stop"]["kind"] == "budget_exhausted"

    # 4. Plan active wall-clock expiry
    p4 = _make_full_plan(root, "p-stop-clock", manifest["sessions"], manifest["items"])
    (p4 / "_auto_clock.json").write_text(json.dumps({"paused": True, "sessions": {"s01": {"intervals": [[1000.0, 1000.0 + 1250 * 60.0]]}}}), encoding="utf-8")
    a4 = dsp.next_action(mio.load_manifest(p4), {"s01": "BLOCKED", "s02": "TODO"}, auto_mode=True, plan_dir=str(p4))
    assert a4["action"] == "halted" and a4["plan_wide_stop"]["kind"] == "wall_clock_expired"


def test_schema_gate_existing_plans_zero_refused_and_positive_probe(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[3]
    plans_root = repo_root / "_plans"
    manifests = sorted(plans_root.glob("*/manifest.json")) if plans_root.is_dir() else []
    refused: list[str] = []
    for mp in manifests:
        try:
            m = mio.load_manifest(mp.parent)
            statuses = {s["id"]: "TODO" for s in m.get("sessions", [])}
            act = dsp.next_action(m, statuses, auto_mode=False)
            assert act["action"] in {"dispatch", "checkpoint", "blocked", "complete", "verify-pending"}
        except Exception as exc:  # noqa: BLE001
            refused.append(f"{mp}: {exc}")
    assert not refused, f"Existing plans unexpectedly refused: {refused}"

    # Positive probe: invalid / rail-violating input IS refused
    bad_co = cp.run_pipeline("<plan-execute-closeout>\n{\"session\": \"s01\", \"result\": \"BOGUS\"}\n</plan-execute-closeout>", "s01", ["it-1"])
    assert bad_co["status"] == "schema_error"
    rail_bad = ap.classify_safety_rail("auto_triage", {"gitleaks": True})
    assert rail_bad.allowed_auto is False and rail_bad.rail == ap.RAIL_SECURITY_EGRESS_WAIVER


def test_cmd_apply_or03_auto_continue_with_auto_mode(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-or03", [_sess("s01", ["it-1"])], [_item("it-1")])
    ap.set_auto_mode(plan_dir, True)
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    co = _write_closeout_file(tmp_path / "co_or03.txt", "s01", "DONE", ["it-1"], [], human_checkpoint_reason="FYI review")
    res = _call_json(run.cmd_apply, str(plan_dir), "s01", str(co))
    assert res["applied"] is True
    assert ab.read_all_statuses((plan_dir / "PLAN.html").read_text(encoding="utf-8"))["s01"] == "DONE"
    assert any(p.name.startswith("s01.auto-") for p in (plan_dir / "_decisions").iterdir())


# ---------------------------------------------------------------------------
# Rework Round-2 Regression Tests (HIGH 1-4, MEDIUM 1-3, LOW 1-2)
# ---------------------------------------------------------------------------

def test_high1_non_worktree_blocked_quarantine_once_preserves_done_work(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    sessions = [_sess("s01", ["it-1"]), _sess("s02", ["it-2"]), _sess("s03", ["it-3"])]
    plan_dir = _make_full_plan(root, "p-high1", sessions, [_item("it-1"), _item("it-2"), _item("it-3")])
    ap.set_auto_mode(plan_dir, True)

    # s01 closes BLOCKED with a dirty edit on app.py
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    (root / "app.py").write_text("x = 99  # s01 broken\n", encoding="utf-8")
    co1 = _write_closeout_file(tmp_path / "co1.txt", "s01", "BLOCKED", [], ["it-1"], note="missing api key")
    _call_json(run.cmd_apply, str(plan_dir), "s01", str(co1))
    rsi.release_lock(plan_dir)

    # begin s02 quarantines s01's dirty edit once
    _call_json(run.cmd_begin, str(plan_dir), ["s02"], isolate=False)
    assert (root / "app.py").read_text(encoding="utf-8") == "x = 1\n"

    # s02 writes x = 42 (uncommitted) and closes DONE
    _record_receipt(plan_dir, "s02")
    (root / "app.py").write_text("x = 42  # s02 work\n", encoding="utf-8")
    co2 = _write_closeout_file(tmp_path / "co2.txt", "s02", "DONE", ["it-2"], [])
    _call_json(run.cmd_apply, str(plan_dir), "s02", str(co2))
    rsi.release_lock(plan_dir)
    assert (root / "app.py").read_text(encoding="utf-8") == "x = 42  # s02 work\n"

    # begin s03 MUST NOT re-quarantine s01 or revert s02's uncommitted work
    out3 = _call_json(run.cmd_begin, str(plan_dir), ["s03"], isolate=False)
    assert out3["action"] == "dispatch" and [m["id"] for m in out3["batch"]] == ["s03"]
    assert (root / "app.py").read_text(encoding="utf-8") == "x = 42  # s02 work\n"


def test_high2_stale_verify_state_and_sticky_rail2_telemetry(tmp_path: Path) -> None:
    import auto_dispatch as ad  # noqa: PLC0415

    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-high2", [_sess("s01", ["it-1"]), _sess("s02", ["it-2"])], [_item("it-1"), _item("it-2")])
    ap.set_auto_mode(plan_dir, True)
    vdir = plan_dir / "_verify_state"
    vdir.mkdir(parents=True, exist_ok=True)

    # Probe A: stale _verify_state/s01.json from earlier attempt with allowed_auto=True + dirty .env
    (vdir / "s01.json").write_text(json.dumps({
        "closeout_digest": "old-attempt-digest",
        "last_gate_telemetry": {"exit_code": 0, "safety_verdict": {"allowed_auto": True, "rail": None, "reason": "ok"}},
    }), encoding="utf-8")
    (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    parsed = {"session": "s01", "result": "BLOCKED", "items_completed": [], "items_blocked": ["it-1"], "notes": {"s01": "tiny tweak"}}
    verdict = at.handle_apply_blocked(plan_dir, "s01", parsed, mio.load_manifest(plan_dir))
    assert verdict is not None
    assert (vdir / "s01.pre_triage.json").is_file(), "must write fresh pre_triage.json when verify state is stale"
    assert verdict["action"] == "halt" and verdict["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER and verdict["plan_wide_stop"] is True
    assert rsi.is_halted(plan_dir) is True
    (root / ".env").unlink()

    # Probe B: sticky Rail-2 verdict survives a later passing gate in last_gate_telemetry
    (vdir / "s02.json").write_text(json.dumps({
        "rail2_verdicts": [{"gate": "gitleaks", "exit_code": 1, "safety_verdict": {"allowed_auto": False, "rail": ap.RAIL_SECURITY_EGRESS_WAIVER, "reason": "gitleaks hit"}}],
        "last_gate_telemetry": {"gate": "pytest", "exit_code": 0, "safety_verdict": {"allowed_auto": True, "rail": None, "reason": "ok"}},
    }), encoding="utf-8")
    stop = ad._scan_verify_stops(plan_dir, mio.load_manifest(plan_dir), {"s01": "DONE", "s02": "BLOCKED"})
    assert stop is not None and stop["kind"] == "rail2_security_egress" and stop["session"] == "s02"
    v_sticky = at.evaluate_blocked_triage(plan_dir, "s02", {"session": "s02", "result": "BLOCKED", "notes": {"s02": "tiny tweak"}})
    assert v_sticky["action"] == "halt" and v_sticky["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER


def test_high3_requeue_refuses_rail2_halt_and_missing_dispatch(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-high3", [_sess("s01", ["it-1"])], [_item("it-1")])
    ap.set_auto_mode(plan_dir, True)
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    (root / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    co = _write_closeout_file(tmp_path / "co.txt", "s01", "BLOCKED", [], ["it-1"], note="tiny tweak")
    res = _call_json(run.cmd_apply, str(plan_dir), "s01", str(co))
    assert res["halted"] is True and res["auto_triage"]["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER
    rsi.release_lock(plan_dir)

    # Requeue MUST refuse over Rail-2 halt
    with pytest.raises(pm.MutationError, match="globally halted"):
        pm.requeue_blocked_for_triage(plan_dir, "s01", mode="amend-session", prompt="again")

    # Even if global halt were cleared manually, missing active auto-triage dispatch MUST still refuse
    rsi.clear_halt(plan_dir)
    with pytest.raises(pm.MutationError, match="no active auto-triage dispatch"):
        pm.requeue_blocked_for_triage(plan_dir, "s01", mode="amend-session", prompt="again")
    assert ab.read_all_statuses((plan_dir / "PLAN.html").read_text(encoding="utf-8"))["s01"] == "BLOCKED"


def test_high4_cli_requeue_blocked_for_triage_end_to_end(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-high4", [_sess("s01", ["it-1"])], [_item("it-1")])
    ap.set_auto_mode(plan_dir, True)
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    co = _write_closeout_file(tmp_path / "co.txt", "s01", "BLOCKED", [], ["it-1"])
    res = _call_json(run.cmd_apply, str(plan_dir), "s01", str(co))
    assert "requeue-blocked-for-triage" in res["auto_triage"]["prompt"]
    assert res["auto_triage"]["requeue_command"] == "requeue-blocked-for-triage"
    rsi.release_lock(plan_dir)

    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "run.py"), "requeue-blocked-for-triage", str(plan_dir),
         "--session", "s01", "--mode", "amend-session", "--prompt", "Fixed via CLI."],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["mode"] == "amend-session" and out["triage_depth"] == 1
    assert ab.read_all_statuses((plan_dir / "PLAN.html").read_text(encoding="utf-8"))["s01"] == "TODO"


def test_medium1_plan_auto_resume_agrees_with_begin_over_blocked(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    sessions = [
        _sess("s01", ["it-1"]),
        _sess("s02", ["it-2"]),
        _sess("s03", ["it-3"], deps=["s01"], dispatch_extra={"depends_on_policy": "completed_or_terminal"}),
    ]
    plan_dir = _make_full_plan(root, "p-med1", sessions, [_item("it-1"), _item("it-2"), _item("it-3")])
    ap.set_auto_mode(plan_dir, True)
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="BLOCKED", note="local block")
    ab.apply_mutation(plan_dir / "PLAN.html", "s02", status="DONE", note="done")

    # plan --auto --resume MUST NOT dispatch s03 over BLOCKED s01
    act = _call_json(run.cmd_plan, str(plan_dir), True, None, True)
    assert act["action"] == "blocked" and "s03" in act["blocked_by_upstream"]
    # And begin_guard agrees
    by_id = mio.session_by_id(mio.load_manifest(plan_dir))
    statuses = ab.read_all_statuses((plan_dir / "PLAN.html").read_text(encoding="utf-8"))
    assert bg.check(str(plan_dir), by_id, statuses, ["s03"], auto_mode=True) is not None


def test_medium2_requeue_validates_before_archiving(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-med2", [_sess("s01", ["it-1"])], [_item("it-1")])
    ap.set_auto_mode(plan_dir, True)
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    co = _write_closeout_file(tmp_path / "co.txt", "s01", "BLOCKED", [], ["it-1"])
    _call_json(run.cmd_apply, str(plan_dir), "s01", str(co))
    rsi.release_lock(plan_dir)

    with pytest.raises(pm.MutationError, match="invalid or duplicate remediation session id"):
        pm.requeue_blocked_for_triage(plan_dir, "s01", mode="add-session", remediation={})
    # Canonical files MUST remain untouched, with zero archived r1 files
    assert (plan_dir / "_closeouts" / "s01.json").is_file()
    assert (plan_dir / "_verify_state" / "s01.pre_triage.json").is_file()
    assert not list((plan_dir / "_closeouts").glob("s01.r*"))
    assert not list((plan_dir / "_verify_state").glob("s01.r*"))


def test_medium3_passing_gitleaks_no_leaks_found_not_rail2(tmp_path: Path) -> None:
    import auto_dispatch as ad  # noqa: PLC0415
    import auto_rework as arw  # noqa: PLC0415

    v1 = arw.classify_gate_safety("secrets", "INF no leaks found", 0)
    assert v1["allowed_auto"] is True and v1["rail"] is None
    v2 = arw.classify_gate_safety("gitleaks", "INF no leaks found", 0)
    assert v2["allowed_auto"] is True and v2["rail"] is None
    # Passing gate with legacy bad verdict in verify state is ignored by _scan_verify_stops
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-med3", [_sess("s01", ["it-1"])], [_item("it-1")])
    (plan_dir / "_verify_state").mkdir(exist_ok=True)
    (plan_dir / "_verify_state" / "s01.json").write_text(json.dumps({
        "last_gate_telemetry": {"gate": "secrets", "exit_code": 0, "safety_verdict": {"allowed_auto": False, "rail": ap.RAIL_SECURITY_EGRESS_WAIVER, "reason": "legacy"}},
    }), encoding="utf-8")
    assert ad._scan_verify_stops(plan_dir, mio.load_manifest(plan_dir), {"s01": "PARTIAL"}) is None


def test_low1_parked_auto_land_emits_notice_and_event(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import auto_land_guards as alg  # noqa: PLC0415

    _, iso, _edge = tp.make(tmp_path / "land_notice", monkeypatch)
    plan_dir = iso["plan_dir"]
    ap.set_auto_mode(plan_dir, True)
    (plan_dir / "manifest.json").write_text(json.dumps({"plan_schema_version": 7, "title": "t", "items": [], "sessions": [{"id": "s01", "dispatch": {}}]}), encoding="utf-8")
    (plan_dir / "PLAN.html").write_text('<!-- ARTICLE:s01:BEGIN -->\n<article data-id="s01" data-status="BLOCKED"><span class="badge">BLOCKED</span></article>\n<!-- ARTICLE:s01:END -->\n', encoding="utf-8")

    out = alg.enforce_auto_land_entry(plan_dir, auto=True)
    assert out is not None and out["action"] == "land-parked" and out["kind"] == "blocked-session"
    assert (plan_dir / "LAND_NOTICE.txt").is_file()
    assert "BLOCKED" in (plan_dir / "LAND_NOTICE.txt").read_text(encoding="utf-8")
    events = [json.loads(ln) for ln in (plan_dir / "run.ndjson").read_text(encoding="utf-8").splitlines()]
    assert any(e.get("event") == "plan_land_complete" and e.get("outcome") == "parked" for e in events)


def test_low2_consolidated_blocked_emits_halt_notice_and_event(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    sessions = [_sess("s01", ["it-1"]), _sess("s02", ["it-2"], deps=["s01"])]
    plan_dir = _make_full_plan(root, "p-low2", sessions, [_item("it-1"), _item("it-2")])
    ap.set_auto_mode(plan_dir, True)
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="BLOCKED", note="auth missing")

    act = _call_json(run.cmd_plan, str(plan_dir), False, None, True)
    assert act["action"] == "blocked"
    notice = plan_dir / "HALT_NOTICE.txt"
    assert notice.is_file()
    body = notice.read_text(encoding="utf-8")
    assert "s01" in body and "s02" in body
    events = [json.loads(ln) for ln in (plan_dir / "run.ndjson").read_text(encoding="utf-8").splitlines()]
    assert any(e.get("event") == "auto_consolidated_blocked" for e in events)


# ---------------------------------------------------------------------------
# Rework Round-3 Regression Tests (HIGH 1-3, MEDIUM 1, LOW 1)
# ---------------------------------------------------------------------------

def test_r3_high1_cmd_apply_always_writes_pre_triage_despite_old_verify_state(tmp_path: Path) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-r3-h1", [_sess("s01", ["it-1"])], [_item("it-1")])
    ap.set_auto_mode(plan_dir, True)
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    vdir = plan_dir / "_verify_state"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "s01.json").write_text(json.dumps({
        "closeout_digest": "old",
        "outcome": "rework",
        "last_gate_telemetry": {"exit_code": 1, "safety_verdict": {"allowed_auto": True, "rail": None, "reason": "ok"}},
    }), encoding="utf-8")
    (root / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    co = _write_closeout_file(tmp_path / "co.txt", "s01", "BLOCKED", [], ["it-1"], note="tiny local snag")

    res = _call_json(run.cmd_apply, str(plan_dir), "s01", str(co))
    assert (vdir / "s01.pre_triage.json").is_file(), "cmd_apply must always write fresh pre_triage.json on BLOCKED"
    assert res["halted"] is True
    assert res["auto_triage"]["action"] == "halt"
    assert res["auto_triage"]["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER


def test_r3_high2_requeue_quarantines_non_worktree_edits_and_refuses_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-r3-h2", [_sess("s01", ["it-1"]), _sess("s02", ["it-2"])], [_item("it-1"), _item("it-2")])
    ap.set_auto_mode(plan_dir, True)
    _call_json(run.cmd_begin, str(plan_dir), ["s01"], isolate=False)
    _record_receipt(plan_dir, "s01")
    (root / "app.py").write_text("x = 99  # broken s01\n", encoding="utf-8")
    (root / "scratch.tmp").write_text("junk\n", encoding="utf-8")
    co = _write_closeout_file(tmp_path / "co.txt", "s01", "BLOCKED", [], ["it-1"])
    res = _call_json(run.cmd_apply, str(plan_dir), "s01", str(co))
    assert res["auto_triage"]["action"] == "auto-triage"
    rsi.release_lock(plan_dir)

    # Quarantine failure must refuse requeue and keep s01 BLOCKED
    import auto_hygiene as ah  # noqa: PLC0415
    orig_q = ah.quarantine_blocked_session_edits
    monkeypatch.setattr(ah, "quarantine_blocked_session_edits", lambda *_a, **_kw: {"status": "refused", "reason": "simulated_fail"})
    with pytest.raises(pm.MutationError, match="could not quarantine"):
        pm.requeue_blocked_for_triage(plan_dir, "s01", mode="amend-session", prompt="Fixed.")
    assert ab.read_all_statuses((plan_dir / "PLAN.html").read_text(encoding="utf-8"))["s01"] == "BLOCKED"
    monkeypatch.setattr(ah, "quarantine_blocked_session_edits", orig_q)

    # Real requeue quarantines edits before BLOCKED -> TODO, so s02 starts on a clean tree
    pm.requeue_blocked_for_triage(plan_dir, "s01", mode="amend-session", prompt="Fixed.")
    _call_json(run.cmd_begin, str(plan_dir), ["s02"], isolate=False)
    assert (root / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    assert not (root / "scratch.tmp").exists()


def test_r3_high3_exit_zero_failed_gate_preserves_rail2_signal(tmp_path: Path) -> None:
    import auto_dispatch as ad  # noqa: PLC0415
    import auto_rework as arw  # noqa: PLC0415

    v_fail = arw.classify_gate_safety("secrets-scan", "secret detected in config.py", 0, passed=False)
    assert v_fail["allowed_auto"] is False and v_fail["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER

    v_pass = arw.classify_gate_safety("secrets", "INF no leaks found", 0, passed=True)
    assert v_pass["allowed_auto"] is True and v_pass["rail"] is None

    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-r3-h3", [_sess("s01", ["it-1"])], [_item("it-1")])
    state: dict[str, Any] = {"rework_count": 0}
    tel = arw.record_gate_telemetry(plan_dir, "s01", state, "secrets-scan", "secret detected in config.py", 0, passed=False)
    assert tel is not None and tel["passed"] is False and tel["exit_code"] == 0
    assert len(state.get("rail2_verdicts") or []) == 1
    found = ad.find_rail2_in_verify_state(state)
    assert found is not None and found["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER


def test_r3_medium1_pre_triage_collection_error_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import auto_hygiene_git as ahg  # noqa: PLC0415

    root = _init_repo(tmp_path / "repo")
    plan_dir = _make_full_plan(root, "p-r3-m1", [_sess("s01", ["it-1"])], [_item("it-1")])
    ap.set_auto_mode(plan_dir, True)
    (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    monkeypatch.setattr(ahg, "parse_porcelain_z", lambda _tree: (_ for _ in ()).throw(RuntimeError("git status boom")))
    parsed = {"session": "s01", "result": "BLOCKED", "items_completed": [], "items_blocked": ["it-1"], "notes": {"s01": "local snag"}}

    verdict = at.handle_apply_blocked(plan_dir, "s01", parsed, mio.load_manifest(plan_dir))
    pre = json.loads((plan_dir / "_verify_state" / "s01.pre_triage.json").read_text(encoding="utf-8"))
    assert pre.get("collection_error") and "git status boom" in pre["collection_error"]
    assert verdict is not None and verdict["action"] == "halt" and verdict["plan_wide_stop"] is True
    assert rsi.is_halted(plan_dir) is True


def test_r3_low1_bare_gitleaks_word_in_llm_review_not_rail2() -> None:
    import auto_rework as arw  # noqa: PLC0415

    v_prose = arw.classify_gate_safety("llm-review", "finding: the gitleaks pattern is too broad", 1, passed=False)
    assert v_prose["allowed_auto"] is True and v_prose["rail"] is None

    v_real = arw.classify_gate_safety("gitleaks", "leaks found: 1", 1, passed=False)
    assert v_real["allowed_auto"] is False and v_real["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER
