"""Unit tests for S06 bounded auto-rework, round-2 consolidation, active-clock, and OR-03 verify wiring."""

from __future__ import annotations

from argparse import Namespace
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

import article_block as ab
import auto_policy as ap
import auto_rework as arw
import run as runner
import run_state_io as rsi
from test_verify import _begin_doing, _verify_sess, make_plan, write_closeout
import verify as vfy

SCRIPTS_DIR = Path(__file__).resolve().parent


def _findings_json(items: list[tuple[str, str]]) -> str:
    payload = [{"file": f, "line": i + 1, "severity": "high", "summary": s} for i, (f, s) in enumerate(items)]
    return "```json\n" + json.dumps(payload) + "\n```"


def _make_findings(n: int, prefix: str = "issue") -> str:
    return _findings_json([(f"mod_{i}.py", f"{prefix}_{i}") for i in range(n)])


def _read_events(plan_dir: Path, event_type: str | None = None) -> list[dict]:
    path = plan_dir / "run.ndjson"
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [r for r in rows if r.get("event") == event_type] if event_type else rows


def _decision_files(plan_dir: Path, sid: str) -> list[Path]:
    ddir = plan_dir / "_decisions"
    if not ddir.exists():
        return []
    return sorted(ddir.glob(f"{sid}.auto-*.md"))


def _review_plan(tmp_path: Path, *, max_rework: int = 1, gates: dict | None = None,
                 gate_ids: list[str] | None = None, dispatch: dict | None = None, rounds: int | None = None) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    gdict = gates or {"rev": {"kind": "skill", "skill": "code-review", "args": ""}}
    gids = gate_ids or list(gdict.keys())
    sess = _verify_sess(gids, max_rework=max_rework)
    sess["prompt"] = "Deliver bounded auto-rework circuit breaker"
    sess["deliverable"] = "Deliver bounded auto-rework circuit breaker"
    sess["human_summary"] = "Bounded auto-rework summary"
    if dispatch is not None:
        sess["dispatch"] = dispatch
    plan_dir = make_plan(tmp_path, [sess], gates=gdict)
    arw.sync_auto_overrides(plan_dir, {"auto_max_rework": rounds})  # None: the default limit
    write_closeout(plan_dir, "s01")
    _begin_doing(plan_dir, "s01")
    return plan_dir


def _run_skill_fail(plan_dir: Path, tmp_path: Path, tag: str, body: str, *, gate: str = "gate:rev", args=None) -> dict:
    rf = tmp_path / f"{tag}.txt"
    rf.write_text(body)
    return vfy.verify_record(plan_dir, "s01", gate, "failed", str(rf), args=args)


def _next_pass(plan_dir: Path, sid: str = "s01", *, args=None) -> dict:
    write_closeout(plan_dir, sid)
    return vfy.verify_begin(plan_dir, sid, args=args)


# ---------------------------------------------------------------------------
# 1. Shrinking findings (8 -> 3 -> 1 -> 0) passes unattended + audit trail
# ---------------------------------------------------------------------------
def test_shrinking_rounds_8_3_1_0_passes_unattended(tmp_path: Path) -> None:
    plan_dir = _review_plan(tmp_path, max_rework=1, rounds=4)
    ap.set_auto_mode(plan_dir, True)
    vfy.verify_begin(plan_dir, "s01")

    r1 = _run_skill_fail(plan_dir, tmp_path, "r1", _make_findings(8, "r1"))
    assert r1["action"] == "rework" and r1["attempt"] == 1 and r1["max_rework"] == 4
    assert not r1.get("consolidation")

    _next_pass(plan_dir)
    r2 = _run_skill_fail(plan_dir, tmp_path, "r2", _make_findings(3, "r2"))
    assert r2["action"] == "rework" and r2["attempt"] == 2
    assert not r2.get("consolidation")

    _next_pass(plan_dir)
    r3 = _run_skill_fail(plan_dir, tmp_path, "r3", _make_findings(1, "r3"))
    assert r3["action"] == "rework" and r3["attempt"] == 3
    assert r3.get("consolidation") is True

    _next_pass(plan_dir)
    r4 = vfy.verify_record(plan_dir, "s01", "gate:rev", "done")
    assert r4["action"] == "passed"
    fin = vfy.verify_finalize(plan_dir, "s01", skip_evidence=True)
    assert fin["action"] == "done" and fin["final_status"] == "DONE"

    decisions = _read_events(plan_dir, "auto_decision")
    assert [d["chosen_option"] for d in decisions] == ["continue", "continue", "consolidate"]
    assert len(_decision_files(plan_dir, "s01")) == 3
    assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 3


# --- 2. Default-2 vs explicit --auto-max-rework 5 boundary (and >5 refused) ---

def test_default_2_vs_explicit_auto_max_rework_5_boundary(tmp_path: Path) -> None:
    d2 = _review_plan(tmp_path / "p2", max_rework=1)
    ap.set_auto_mode(d2, True)
    vfy.verify_begin(d2, "s01")
    for idx, count in enumerate((10, 8), 1):
        out = _run_skill_fail(d2, tmp_path, f"d2_{idx}", _make_findings(count, f"d2_{idx}"))
        assert out["action"] == "rework" and out["attempt"] == idx and out["max_rework"] == 2
        _next_pass(d2)
    before = ap.get_auto_action_counts(d2, "s01")
    halted = _run_skill_fail(d2, tmp_path, "d2_3", _make_findings(6, "d2_3"))
    assert halted["action"] == "halted" and "max_rework cap reached" in halted["reason"]
    assert ap.get_auto_action_counts(d2, "s01") == before

    d5 = _review_plan(tmp_path / "p5", max_rework=1)
    ap.set_auto_mode(d5, True)
    args5 = Namespace(auto=True, no_auto=False, auto_max_rework=5)
    vfy.verify_begin(d5, "s01", args=args5)
    for idx, count in enumerate((10, 8, 6, 4, 2), 1):
        out = _run_skill_fail(d5, tmp_path, f"d5_{idx}", _make_findings(count, f"d5_{idx}"), args=args5)
        assert out["action"] == "rework" and out["attempt"] == idx and out["max_rework"] == 5
        _next_pass(d5, args=args5)
    halted5 = _run_skill_fail(d5, tmp_path, "d5_6", _make_findings(1, "d5_6"), args=args5)
    assert halted5["action"] == "halted" and "max_rework cap reached (5/5)" in halted5["reason"]

    with pytest.raises(ValueError, match="outside 0..5"):
        arw.build_breaker_config(d5, Namespace(auto_max_rework=6))


# ---------------------------------------------------------------------------
# 3. Round-2 consolidation brief with TWO review gates keeping separate histories
# ---------------------------------------------------------------------------
def test_round2_consolidation_with_two_review_gates_separate_histories(tmp_path: Path) -> None:
    med_body = _make_findings(4, "med_r1")
    gates = {
        "med": {"kind": "argv", "argv": ["sh", "-c", f"printf '%s' '{med_body}'; exit 1", "llm_review_gate.py"]},
        "rev": {"kind": "skill", "skill": "code-review", "args": ""},
    }
    plan_dir = _review_plan(tmp_path, max_rework=2, gates=gates, gate_ids=["med", "rev"], rounds=4)
    ap.set_auto_mode(plan_dir, True)
    vfy.verify_begin(plan_dir, "s01")

    held = vfy.verify_run_argv(plan_dir, "s01", "gate:med")
    assert held["action"] != "rework"
    r1 = _run_skill_fail(plan_dir, tmp_path, "rev_r1", _make_findings(3, "rev_r1"))
    assert r1["action"] == "rework" and r1["attempt"] == 1
    assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 1

    st1 = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    assert set(st1["gate_reports"].keys()) == {"gate:med", "gate:rev"}
    assert [e["count"] for e in st1["findings_by_gate"]["gate:med"]] == [4]
    assert [e["count"] for e in st1["findings_by_gate"]["gate:rev"]] == [3]

    # Round 1 -> shrinking rev (3 -> 2), med passes
    _next_pass(plan_dir)
    vfy.verify_record(plan_dir, "s01", "gate:rev", "failed", str(_write_tmp(tmp_path, "rev_r2.txt", _make_findings(2, "rev_r2"))))

    # Round 2 -> shrinking rev (2 -> 1) -> consolidation brief emitted ONCE
    _next_pass(plan_dir)
    r3 = _run_skill_fail(plan_dir, tmp_path, "rev_r3", _make_findings(1, "rev_r3"))
    assert r3["action"] == "rework" and r3.get("consolidation") is True
    brief = Path(r3["feedback_file"]).read_text()
    assert "Original Session Contract & Deliverable" in brief
    assert "Deliver bounded auto-rework circuit breaker" in brief
    assert "gate:med" in brief and "gate:rev" in brief
    assert "Root-Cause-First & End-to-End Test-Matrix Directive" in brief
    assert "end-to-end test matrix" in brief.lower()

    # Round 3 -> consolidation_done=True, so no second consolidation brief
    _next_pass(plan_dir)
    st3 = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    assert st3["consolidation_done"] is True
    r4 = _run_skill_fail(plan_dir, tmp_path, "rev_r4", _make_findings(1, "rev_r4_new"))
    assert r4["action"] == "rework" and not r4.get("consolidation")


def _write_tmp(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text)
    return p


# ---------------------------------------------------------------------------
# 4. Per-gate count stagnation (4->4->5 halts even with ladder remaining) + cross-gate isolation
# ---------------------------------------------------------------------------
def test_per_gate_count_stagnation_halts_even_with_ladder_remaining(tmp_path: Path) -> None:
    plan_dir = _review_plan(tmp_path, max_rework=1, rounds=4)
    ap.set_auto_mode(plan_dir, True)
    vfy.verify_begin(plan_dir, "s01")
    st_path = plan_dir / "_verify_state" / "s01.json"
    st = json.loads(st_path.read_text())
    st["esc_state"] = {"ladder_exhausted": False, "remaining": [{"model": "opus", "reasoning": "high"}]}
    st_path.write_text(json.dumps(st))

    assert _run_skill_fail(plan_dir, tmp_path, "s1", _make_findings(4, "a"))["action"] == "rework"
    _next_pass(plan_dir)
    assert _run_skill_fail(plan_dir, tmp_path, "s2", _make_findings(4, "b"))["action"] == "rework"
    _next_pass(plan_dir)
    before = ap.get_auto_action_counts(plan_dir, "s01")
    halted = _run_skill_fail(plan_dir, tmp_path, "s3", _make_findings(5, "c"))
    assert halted["action"] == "halted" and "non-shrinking" in halted["reason"]
    assert ap.get_auto_action_counts(plan_dir, "s01") == before

    # Cross-gate counts do NOT false-trip stagnation
    cb = ap.evaluate_breaker(ap.CircuitBreakerState(
        rework_round=1, findings_by_gate={"gate:med": [4], "gate:rev": [5]},
    ), ap.CircuitBreakerConfig())
    assert cb["action"] == "continue"


# ---------------------------------------------------------------------------
# 5. A->B->A signature flapping gated on ladder_exhausted
# ---------------------------------------------------------------------------
def test_aba_flapping_respects_ladder_exhaustion(tmp_path: Path) -> None:
    # Ladder still has remaining rungs -> A->B->A does NOT halt
    d_rem = _review_plan(tmp_path / "rem", max_rework=1)
    ap.set_auto_mode(d_rem, True)
    vfy.verify_begin(d_rem, "s01")
    st_p = d_rem / "_verify_state" / "s01.json"
    st = json.loads(st_p.read_text())
    st["esc_state"] = {"ladder_exhausted": False, "remaining": [{"model": "opus", "reasoning": "high"}]}
    st["findings_by_gate"] = {"gate:rev": [
        {"attempt": 1, "count": 3, "signature": "sigA"},
        {"attempt": 2, "count": 2, "signature": "sigB"},
    ]}
    st_p.write_text(json.dumps(st))
    # 3rd attempt shrinks count to 1 but repeats sigA (inject via canonical signature match)
    body_a = _make_findings(1, "same_sig")
    sig_a = arw.extract_blocking_findings(body_a)[1]
    st["findings_by_gate"]["gate:rev"][0]["signature"] = sig_a
    st_p.write_text(json.dumps(st))
    res_rem = _run_skill_fail(d_rem, tmp_path, "aba_rem", body_a)
    assert res_rem["action"] == "rework"

    # Ladder exhausted (remaining=[]) -> A->B->A HALTS without charging budget
    d_ex = _review_plan(tmp_path / "ex", max_rework=1)
    ap.set_auto_mode(d_ex, True)
    vfy.verify_begin(d_ex, "s01")
    st_p2 = d_ex / "_verify_state" / "s01.json"
    st2 = json.loads(st_p2.read_text())
    st2["esc_state"] = {"ladder_exhausted": False, "remaining": []}
    st2["findings_by_gate"] = {"gate:rev": [
        {"attempt": 1, "count": 3, "signature": sig_a},
        {"attempt": 2, "count": 2, "signature": "sigB"},
    ]}
    st_p2.write_text(json.dumps(st2))
    before = ap.get_auto_action_counts(d_ex, "s01")
    res_ex = _run_skill_fail(d_ex, tmp_path, "aba_ex", body_a)
    assert res_ex["action"] == "halted" and "flapping" in res_ex["reason"]
    assert ap.get_auto_action_counts(d_ex, "s01") == before


# ---------------------------------------------------------------------------
# 6. Active wall-clock expiry on failing, passing, and no-verify apply paths + clock hooks
# ---------------------------------------------------------------------------
def test_wall_clock_expiry_on_no_verify_apply_and_passing_verify(tmp_path: Path) -> None:
    # A. No-verify session completing in cmd_apply over the 1200m plan stop limit -> BLOCKED + halted BEFORE DONE
    nv_root = tmp_path / "nv"
    nv_root.mkdir(parents=True, exist_ok=True)
    sess_nv = {"id": "s01", "title": "No verify", "items": ["it-1"], "model": "Sonnet", "prompt": "do it"}
    plan_nv = make_plan(nv_root, [sess_nv], gates={})
    ap.set_auto_mode(plan_nv, True)
    _begin_doing(plan_nv, "s01")
    now = time.time()
    ap.clock_start(plan_nv, "s01", now=now - 1201 * 60)
    co_file = tmp_path / "co_nv.txt"
    co_file.write_text(
        "<plan-execute-closeout>\n"
        + json.dumps({
            "session": "s01", "result": "DONE", "items_completed": ["it-1"],
            "items_blocked": [], "notes": {"it-1": "ok", "s01": "done"},
            "dispatch_next": True, "human_checkpoint_reason": None,
        })
        + "\n</plan-execute-closeout>\n"
    )
    before = ap.get_auto_action_counts(plan_nv, "s01")
    with pytest.raises(SystemExit) as exc:
        runner.cmd_apply(plan_nv, "s01", str(co_file))
    assert exc.value.code == 1
    assert rsi.is_halted(plan_nv)
    assert ab.read_all_statuses((plan_nv / "PLAN.html").read_text())["s01"] == "BLOCKED"
    assert ap.get_auto_action_counts(plan_nv, "s01") == before
    assert len(_decision_files(plan_nv, "s01")) == 2  # session_clock_notice + circuit_breaker halt

    # B. Passing verify session crossing the plan-wide wall clock -> still passes (cap only stops new rework)
    plan_pass = _review_plan(tmp_path / "pass180", max_rework=1)
    ap.set_auto_mode(plan_pass, True)
    vfy.verify_begin(plan_pass, "s01")
    ap.clock_start(plan_pass, "s00", now=now - 200 * 60)
    ap.clock_pause(plan_pass, "s00", now=now - 19 * 60)  # 181 min active elapsed
    res_pass = vfy.verify_record(plan_pass, "s01", "gate:rev", "done")
    assert res_pass["action"] == "passed"
    assert not rsi.is_halted(plan_pass)
    st = json.loads((plan_pass / "_verify_state" / "s01.json").read_text())
    assert st["outcome"] == "passed"
    assert ap.get_auto_action_counts(plan_pass, "s01")["session_auto_actions"] == 0

    # C. Clock lifecycle hooks: non-auto on_begin writes no clock; auto on_begin -> set_halt -> on_resume
    plan_clk = _review_plan(tmp_path / "clk", max_rework=1)
    arw.on_begin(plan_clk, ["s01"])
    assert not (plan_clk / "_auto_clock.json").exists()
    assert not (plan_clk / "_auto_clock.json.lock").exists()
    arw.on_resume(plan_clk, "s01")
    assert not (plan_clk / "_auto_clock.json").exists()
    arw.on_begin(plan_clk, ["s01"], args=Namespace(auto=True, no_auto=False))
    assert ap.get_auto_mode(plan_clk) is True
    assert ap.clock_elapsed(plan_clk, "s01")["paused"] is False
    rsi.set_halt(plan_clk, "test halt", "s01")
    assert ap.clock_elapsed(plan_clk, "s01")["paused"] is True
    arw.on_resume(plan_clk, "s01")
    assert ap.clock_elapsed(plan_clk, "s01")["paused"] is False


# ---------------------------------------------------------------------------
# 7. Shared action-budget halt (session 8 / plan 25)
# ---------------------------------------------------------------------------
def test_shared_action_budget_halt_without_charging(tmp_path: Path) -> None:
    plan_dir = _review_plan(tmp_path, max_rework=1)
    ap.set_auto_mode(plan_dir, True)
    vfy.verify_begin(plan_dir, "s01")
    for _ in range(8):
        ap.charge_auto_action(plan_dir, "s01", "rework")
    before = ap.get_auto_action_counts(plan_dir, "s01")
    halted = _run_skill_fail(plan_dir, tmp_path, "bud", _make_findings(1, "bud"))
    assert halted["action"] == "halted" and "session auto-action budget exhausted" in halted["reason"]
    assert ap.get_auto_action_counts(plan_dir, "s01") == before
    assert _read_events(plan_dir, "auto_decision")[-1]["chosen_option"] == "halt"


# ---------------------------------------------------------------------------
# 8. OR-03 verify.py fail-closed on manifest error / missing session / None dispatch + audit
# ---------------------------------------------------------------------------
def test_verify_or03_fail_closed_and_auto_continue_audit(tmp_path: Path) -> None:
    # A. Valid dispatch={} + auto_mode=True -> auto-continues to DONE + atomic decision
    p_ok = _review_plan(tmp_path / "ok", max_rework=1, dispatch={})
    ap.set_auto_mode(p_ok, True)
    write_closeout(p_ok, "s01", checkpoint="please ack")
    vfy.verify_begin(p_ok, "s01")
    vfy.verify_record(p_ok, "s01", "gate:rev", "done")
    fin = vfy.verify_finalize(p_ok, "s01", skip_evidence=True)
    assert fin["final_status"] == "DONE" and fin.get("gate_auto_continue") is True
    assert len(_decision_files(p_ok, "s01")) == 1
    assert _read_events(p_ok, "auto_decision")[-1]["kind"] == "or03_ack"

    # B. Explicit dispatch=None in manifest -> fail closed to AWAITS_REVIEW even under --auto
    p_none = _review_plan(tmp_path / "none_disp", max_rework=1, dispatch=None)
    m_path = p_none / "manifest.json"
    m_data = json.loads(m_path.read_text())
    m_data["sessions"][0]["dispatch"] = None
    m_path.write_text(json.dumps(m_data))
    ap.set_auto_mode(p_none, True)
    write_closeout(p_none, "s01", checkpoint="please ack")
    vfy.verify_begin(p_none, "s01")
    vfy.verify_record(p_none, "s01", "gate:rev", "done")
    fin_none = vfy.verify_finalize(p_none, "s01", skip_evidence=True)
    assert fin_none["final_status"] == "AWAITS_REVIEW"

    # B2. requires_human_checkpoint=True -> fail closed to AWAITS_REVIEW even under --auto
    p_req = _review_plan(tmp_path / "req_hc", max_rework=1, dispatch={
        "requires_human_checkpoint": True,
        "checkpoint": {"reason": "irreversible step", "decision": "confirm proceed?"},
    })
    ap.set_auto_mode(p_req, True)
    write_closeout(p_req, "s01", checkpoint="must confirm")
    vfy.verify_begin(p_req, "s01")
    vfy.verify_record(p_req, "s01", "gate:rev", "done")
    fin_req = vfy.verify_finalize(p_req, "s01", skip_evidence=True)
    assert fin_req["final_status"] == "AWAITS_REVIEW"

    # C. Corrupt manifest / missing session -> fail closed (False, False)
    p_bad = tmp_path / "bad_manifest"
    p_bad.mkdir()
    ap.set_auto_mode(p_bad, True)
    (p_bad / "manifest.json").write_text("{corrupt")
    assert arw.resolve_verify_hc_auto_continue(p_bad, "s01", "ack") == (False, False)
    assert arw.resolve_verify_hc_auto_continue(p_ok, "s99_missing", "ack") == (False, False)


# ---------------------------------------------------------------------------
# 9. Pre-redaction exit_code + typed safety_verdict persistence
# ---------------------------------------------------------------------------
def test_pre_redaction_exit_code_and_safety_verdict_persisted(tmp_path: Path) -> None:
    gates = {
        "sec": {"kind": "argv", "argv": [
            "sh", "-c", "echo 'gitleaks: leaks found finding_count=1'; exit 3",
        ]},
    }
    plan_dir = _review_plan(tmp_path, max_rework=2, gates=gates, gate_ids=["sec"])
    vfy.verify_begin(plan_dir, "s01")
    vfy.verify_run_argv(plan_dir, "s01", "gate:sec")
    st = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    tele = st["last_gate_telemetry"]
    assert tele["gate"] == "gate:sec"
    assert tele["exit_code"] == 3
    assert tele["safety_verdict"]["allowed_auto"] is False
    assert tele["safety_verdict"]["rail"] == ap.RAIL_SECURITY_EGRESS_WAIVER
    assert st["gate_telemetry"]["gate:sec"][-1] == tele


# ---------------------------------------------------------------------------
# 10. Explicit --no-auto and budget overrides via run.py CLI + parser surface
# ---------------------------------------------------------------------------
def test_cli_no_auto_and_budget_overrides_reach_breaker(tmp_path: Path) -> None:
    # A. --no-auto overrides persisted auto_mode=True -> halts at authored max_rework=1
    plan_dir = _review_plan(tmp_path / "cli_no_auto", max_rework=1)
    ap.set_auto_mode(plan_dir, True)
    vfy.verify_begin(plan_dir, "s01")
    rf = _write_tmp(tmp_path, "cli_fail.txt", _make_findings(2, "cli"))
    p1 = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "run.py"), "verify-record", str(plan_dir),
         "--session", "s01", "--gate", "gate:rev", "--status", "failed", "--result-file", str(rf), "--no-auto"],
        capture_output=True, text=True, check=False,
    )
    assert p1.returncode == 0, p1.stderr
    assert json.loads(p1.stdout)["max_rework"] == 1
    _next_pass(plan_dir)
    p2 = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "run.py"), "verify-record", str(plan_dir),
         "--session", "s01", "--gate", "gate:rev", "--status", "failed", "--result-file", str(rf), "--no-auto"],
        capture_output=True, text=True, check=False,
    )
    assert p2.returncode == 0, p2.stderr
    assert json.loads(p2.stdout)["action"] == "halted"

    # B. --auto --auto-plan-budget-min 10 reaches breaker via CLI (the session budget is only a notice)
    plan_bud = _review_plan(tmp_path / "cli_bud", max_rework=1)
    vfy.verify_begin(plan_bud, "s01")
    ap.clock_start(plan_bud, "s01", now=time.time() - 21 * 60)
    p3 = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "run.py"), "verify-record", str(plan_bud),
         "--session", "s01", "--gate", "gate:rev", "--status", "failed", "--result-file", str(rf),
         "--auto", "--auto-plan-budget-min", "10"],
        capture_output=True, text=True, check=False,
    )
    assert p3.returncode == 0, p3.stderr
    out3 = json.loads(p3.stdout)
    assert out3["action"] == "halted" and "plan active wall-clock cap reached" in out3["reason"]

    # C. All required subcommands accept --auto, --no-auto, --no-auto-land, budget flags
    for cmd in ("plan", "begin", "apply", "verify-begin", "verify-run",
                "verify-record", "verify-finalize", "land", "land-resume"):
        help_res = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "run.py"), cmd, "--help"],
            capture_output=True, text=True, check=False,
        )
        assert help_res.returncode == 0, cmd
        for flag in ("--auto", "--no-auto", "--no-auto-land", "--auto-max-rework",
                     "--auto-session-budget-min", "--auto-plan-budget-min"):
            assert flag in help_res.stdout, f"{cmd} missing {flag}"


# ---------------------------------------------------------------------------
# 11. Non---auto backward compatibility
# ---------------------------------------------------------------------------
def test_non_auto_backward_compatibility(tmp_path: Path) -> None:
    plan_dir = _review_plan(tmp_path, max_rework=1)
    assert ap.get_auto_mode(plan_dir) is False
    vfy.verify_begin(plan_dir, "s01")
    r1 = _run_skill_fail(plan_dir, tmp_path, "na1", _make_findings(4, "na1"))
    assert r1["action"] == "rework" and r1["max_rework"] == 1
    _next_pass(plan_dir)
    r2 = _run_skill_fail(plan_dir, tmp_path, "na2", _make_findings(2, "na2"))
    assert r2["action"] == "halted"
    assert _decision_files(plan_dir, "s01") == []
    assert _read_events(plan_dir, "auto_decision") == []
    assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 0


# ---------------------------------------------------------------------------
# 12. Regression: blocking filter (prior=fixed, rule=none, below-floor) & stable signatures
# ---------------------------------------------------------------------------
def test_blocking_filter_and_stable_signature_regressions(tmp_path: Path) -> None:
    # A. Converging 5 -> 4 -> 3 with prior=fixed echoes + rule=none continues (blocking rule active)
    p_conv = _review_plan(tmp_path / "conv", max_rework=1, rounds=4)
    ap.set_auto_mode(p_conv, True)
    vfy.verify_begin(p_conv, "s01")
    r1_items = [{"file": f"f{i}.py", "line": i + 1, "severity": "high", "rule": 1, "summary": f"bug {i}"} for i in range(5)]
    r2_items = (
        [{"file": "f0.py", "line": 1, "severity": "high", "prior": "fixed", "rule": 1, "summary": "bug 0"}]
        + [{"file": f"f{i}.py", "line": i + 1, "severity": "high", "rule": 1, "summary": f"bug {i}"} for i in range(1, 5)]
        + [{"file": "note.py", "line": 9, "severity": "medium", "rule": "none", "summary": "advisory"}]
    )
    r3_items = (
        [{"file": f"f{i}.py", "line": i + 1, "severity": "high", "prior": "fixed", "rule": 1, "summary": f"bug {i}"} for i in range(2)]
        + [{"file": f"f{i}.py", "line": i + 1, "severity": "high", "rule": 1, "summary": f"bug {i}"} for i in range(2, 5)]
        + [{"file": "note2.py", "line": 4, "severity": "low", "rule": "none", "summary": "advisory"}]
    )
    assert _run_skill_fail(p_conv, tmp_path, "c1", "```json\n" + json.dumps(r1_items) + "\n```")["action"] == "rework"
    _next_pass(p_conv)
    assert _run_skill_fail(p_conv, tmp_path, "c2", "```json\n" + json.dumps(r2_items) + "\n```")["action"] == "rework"
    _next_pass(p_conv)
    res_c3 = _run_skill_fail(p_conv, tmp_path, "c3", "```json\n" + json.dumps(r3_items) + "\n```")
    assert res_c3["action"] == "rework"
    st_conv = json.loads((p_conv / "_verify_state" / "s01.json").read_text())
    assert [e["count"] for e in st_conv["findings_by_gate"]["gate:rev"]] == [5, 4, 3]
    # Without a blocking rule, low/medium are below the default high floor; with --blocking-severity, medium blocks
    no_rule_json = "```json\n" + json.dumps([
        {"file": "hi.py", "line": 1, "severity": "high", "summary": "real bug"},
        {"file": "low.py", "line": 3, "severity": "low", "summary": "minor style"},
        {"file": "med.py", "line": 4, "severity": "medium", "summary": "below floor"},
    ]) + "\n```"
    assert arw.extract_blocking_findings(no_rule_json)[0] == 1
    assert arw.extract_blocking_findings(
        no_rule_json, gate_spec={"argv": ["llm_review_gate.py", "--blocking-severity", "high,medium"]},
    )[0] == 2
    # Under a blocking rule, an untagged finding (missing "rule") blocks
    untagged_under_rule = "```json\n" + json.dumps([
        {"file": "a.py", "line": 1, "severity": "high", "rule": 1, "summary": "tagged"},
        {"file": "b.py", "line": 2, "severity": "low", "summary": "untagged blocks"},
    ]) + "\n```"
    assert arw.extract_blocking_findings(untagged_under_rule)[0] == 2

    # B. Stagnant 2, 2, 2 (round 1 also has rule=none) halts on round 3
    p_stag = _review_plan(tmp_path / "stag", max_rework=1, rounds=4)
    ap.set_auto_mode(p_stag, True)
    vfy.verify_begin(p_stag, "s01")
    s1 = [
        {"file": "a.py", "line": 1, "severity": "high", "rule": 1, "summary": "defect one"},
        {"file": "b.py", "line": 2, "severity": "high", "rule": 2, "summary": "defect two"},
        {"file": "c.py", "line": 3, "severity": "medium", "rule": "none", "summary": "ignored"},
    ]
    s23 = s1[:2]
    assert _run_skill_fail(p_stag, tmp_path, "st1", "```json\n" + json.dumps(s1) + "\n```")["action"] == "rework"
    _next_pass(p_stag)
    assert _run_skill_fail(p_stag, tmp_path, "st2", "```json\n" + json.dumps(s23) + "\n```")["action"] == "rework"
    _next_pass(p_stag)
    halted_stag = _run_skill_fail(p_stag, tmp_path, "st3", "```json\n" + json.dumps(s23) + "\n```")
    assert halted_stag["action"] == "halted" and "non-shrinking" in halted_stag["reason"]

    # C. Same finding moved by 2 lines produces identical signature and trips A->B->A flapping
    f_a1 = "```json\n" + json.dumps([{"file": "a.py", "line": 10, "severity": "high", "rule": 1, "summary": "Crash at line 10 on None"}]) + "\n```"
    f_a2 = "```json\n" + json.dumps([{"file": "a.py", "line": 12, "severity": "high", "rule": 1, "summary": "Crash at line 12 on None"}]) + "\n```"
    assert arw.extract_blocking_findings(f_a1)[1] == arw.extract_blocking_findings(f_a2)[1]
    p_flap = _review_plan(tmp_path / "flap", max_rework=1, rounds=4)
    ap.set_auto_mode(p_flap, True)
    vfy.verify_begin(p_flap, "s01")
    st_p = p_flap / "_verify_state" / "s01.json"
    st = json.loads(st_p.read_text())
    st["esc_state"] = {"ladder_exhausted": True, "remaining": []}
    st["findings_by_gate"] = {"gate:rev": [
        {"attempt": 1, "count": 3, "signature": arw.extract_blocking_findings(f_a1)[1]},
        {"attempt": 2, "count": 2, "signature": "other_sig"},
    ]}
    st_p.write_text(json.dumps(st))
    res_flap = _run_skill_fail(p_flap, tmp_path, "flap3", f_a2)
    assert res_flap["action"] == "halted" and "flapping" in res_flap["reason"]


# ---------------------------------------------------------------------------
# 13. Regression: consolidation brief keeps tail, preserves all gates, and keeps STUCK PROTOCOL
# ---------------------------------------------------------------------------
def test_consolidation_brief_preserves_tail_all_gates_and_stuck_protocol(tmp_path: Path) -> None:
    plan_dir = _review_plan(tmp_path, max_rework=1, rounds=4)
    ap.set_auto_mode(plan_dir, True)
    vfy.verify_begin(plan_dir, "s01")

    # Long output (>4000 chars) with finding at the TAIL
    tail_marker = "CRITICAL_TAIL_FINDING_999"
    long_body = ("x" * 5200) + "\n" + _findings_json([("tail.py", tail_marker)])
    r1 = _run_skill_fail(plan_dir, tmp_path, "long1", long_body)
    assert r1["action"] == "rework"
    st1 = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    assert tail_marker in st1["gate_reports"]["gate:rev"][0]["excerpt"]

    # Inject a second gate with >4000 chars each across attempts -> BOTH must survive in brief
    st1["gate_reports"]["gate:med"] = [
        {"attempt": 1, "excerpt": ("m" * 3500) + "\nMED_GATE_FINDING_ALPHA", "exit_code": 1},
        {"attempt": 2, "excerpt": ("m" * 3500) + "\nMED_GATE_FINDING_BETA", "exit_code": 1},
    ]
    st1["gate_reports"]["gate:rev"].append(
        {"attempt": 2, "excerpt": ("r" * 3500) + "\nREV_GATE_FINDING_GAMMA", "exit_code": 1}
    )
    (plan_dir / "_verify_state" / "s01.json").write_text(json.dumps(st1))

    # Round 2 with identical error signature so STUCK PROTOCOL arms on consolidation round
    _next_pass(plan_dir)
    same_err = "TypeError: boom in parser.py\n" + _make_findings(2, "same_err")
    _run_skill_fail(plan_dir, tmp_path, "stk2", same_err)
    _next_pass(plan_dir)
    same_err_shrunk = "TypeError: boom in parser.py\n" + _make_findings(1, "same_err")
    r3 = _run_skill_fail(plan_dir, tmp_path, "stk3", same_err_shrunk)
    assert r3["action"] == "rework" and r3.get("consolidation") is True
    assert r3.get("stuck_protocol", {}).get("triggered") is True
    brief = Path(r3["feedback_file"]).read_text()
    assert "### Gate `gate:med`" in brief and "MED_GATE_FINDING_BETA" in brief
    assert "### Gate `gate:rev`" in brief and "same_err_0" in brief
    assert "## STUCK PROTOCOL — ARMED" in brief


# ---------------------------------------------------------------------------
# 14. Regression: locked-check refusal forwards CLI auto flags + argparse range validation
# ---------------------------------------------------------------------------
def test_locked_check_refusal_forwards_auto_flags_and_parser_validates_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import locked_checks as lc

    monkeypatch.setattr(lc, "locked_paths", lambda _m, _s: ["tests/locked_test.py"])
    monkeypatch.setattr(lc, "check", lambda _p, _s: [("tests/locked_test.py", "changed", "locked check")])

    # A. --no-auto overrides persisted auto_mode=True
    p1 = _review_plan(tmp_path / "lc_no_auto", max_rework=1)
    ap.set_auto_mode(p1, True)
    r_no = vfy.verify_begin(p1, "s01", args=Namespace(auto=False, no_auto=True, auto_max_rework=None))
    assert r_no["action"] == "rework" and r_no["max_rework"] == 1
    assert ap.get_auto_action_counts(p1, "s01")["session_auto_actions"] == 0

    # B. --auto with nothing persisted engages breaker and charges 1 action
    p2 = _review_plan(tmp_path / "lc_auto", max_rework=1)
    r_yes = vfy.verify_begin(p2, "s01", args=Namespace(auto=True, no_auto=False, auto_max_rework=None))
    assert r_yes["action"] == "rework" and r_yes["max_rework"] == 2
    assert ap.get_auto_action_counts(p2, "s01")["session_auto_actions"] == 1

    # C. --auto-max-rework 0 halts immediately without charging
    p3 = _review_plan(tmp_path / "lc_zero", max_rework=1)
    ap.set_auto_mode(p3, True)
    r_zero = vfy.verify_begin(p3, "s01", args=Namespace(auto=True, no_auto=False, auto_max_rework=0))
    assert r_zero["action"] == "halted" and "max_rework cap reached" in r_zero["reason"]
    assert ap.get_auto_action_counts(p3, "s01")["session_auto_actions"] == 0

    # D. Parser rejects --auto-max-rework 6 and non-positive budgets cleanly (exit 2, no traceback)
    for bad_flag in (["--auto-max-rework", "6"], ["--auto-max-rework", "-1"],
                     ["--auto-session-budget-min", "0"], ["--auto-plan-budget-min", "-10"]):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "run.py"), "verify-record", str(p3),
             "--session", "s01", "--gate", "gate:rev", "--status", "failed", *bad_flag],
            capture_output=True, text=True, check=False,
        )
        assert proc.returncode == 2, f"{bad_flag}: {proc.stderr}"
        assert "Traceback" not in proc.stderr


# ---------------------------------------------------------------------------
# 15. Regression: open priors + empty [], ledger source-of-truth, reworded sig, non-review gate
# ---------------------------------------------------------------------------
def test_open_priors_ledger_reworded_sig_and_non_review_gate(tmp_path: Path) -> None:
    # A. Open prior header + empty JSON fence [] -> count 1 (never 0)
    omitted_prior = (
        "[llm-review-gate] open prior findings (1):\n"
        "  - 068a3035cc  a.py:1  [high]  boom\n"
        "--- reviewer findings (0) ---\n```json\n[]\n```"
    )
    cnt, sig_p, _ = arw.extract_blocking_findings(omitted_prior)
    assert cnt == 1 and sig_p

    # B. Reworded summary without prior_id -> identical signature
    w1 = "```json\n" + json.dumps([{"file": "a.py", "line": 1, "severity": "high", "rule": 1, "summary": "null deref on foo"}]) + "\n```"
    w2 = "```json\n" + json.dumps([{"file": "a.py", "line": 9, "severity": "high", "rule": 1, "summary": "completely different wording"}]) + "\n```"
    assert arw.extract_blocking_findings(w1)[1] == arw.extract_blocking_findings(w2)[1]

    # C. Ledger file is primary source of truth when reviewer returns [] with open prior
    p_led = _review_plan(
        tmp_path / "led", max_rework=1,
        gates={"llm-review-medium": {"kind": "argv", "argv": [
            "sh", "-c", "printf '```json\\n[]\\n```'; exit 1", "llm_review_gate.py", "--level", "medium",
        ]}},
        gate_ids=["llm-review-medium"], rounds=4,
    )
    ap.set_auto_mode(p_led, True)
    led_path = p_led / "_verify_state" / "s01.medium.claude.findings.ndjson"
    led_path.parent.mkdir(parents=True, exist_ok=True)
    vfy.verify_begin(p_led, "s01")
    for att in (1, 2, 3):
        with open(led_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "kind": "finding", "attempt": att, "fid": "068a3035cc",
                "file": "a.py", "line": 1, "severity": "high", "summary": "boom", "status": "open",
            }) + "\n")
            fh.write(json.dumps({"kind": "surface", "attempt": att, "hashes": {"a.py": f"h{att}"}}) + "\n")
        res = vfy.verify_run_argv(p_led, "s01", "gate:llm-review-medium")
        if att < 3:
            assert res["action"] == "rework"
            _next_pass(p_led)
        else:
            assert res["action"] == "halted" and "non-shrinking" in res["reason"]

    # D. Non-review gate with 3 distinct errors is NOT halted by review stagnation before max_rework=4
    err_file = tmp_path / "err_msg.txt"
    p_nr = _review_plan(
        tmp_path / "nonrev", max_rework=1,
        gates={"tests": {"kind": "argv", "argv": ["sh", "-c", f"cat '{err_file}'; exit 1"]}},
        gate_ids=["tests"], rounds=4,
    )
    ap.set_auto_mode(p_nr, True)
    vfy.verify_begin(p_nr, "s01")
    for idx, msg in enumerate(("ImportError: no mod", "AssertionError: 1!=2", "KeyError: 'x'", "ValueError: bad"), 1):
        err_file.write_text(msg)
        out = vfy.verify_run_argv(p_nr, "s01", "gate:tests")
        assert out["action"] == "rework" and out["attempt"] == idx
        _next_pass(p_nr)
    err_file.write_text("RuntimeError: fifth")
    final_nr = vfy.verify_run_argv(p_nr, "s01", "gate:tests")
    assert final_nr["action"] == "halted" and "max_rework cap reached (4/4)" in final_nr["reason"]
    st_nr = json.loads((p_nr / "_verify_state" / "s01.json").read_text())
    assert "gate:tests" not in (st_nr.get("findings_by_gate") or {})


# ---------------------------------------------------------------------------
# 16. Regression: parallel session checkpoint pauses ONLY that session's clock
# ---------------------------------------------------------------------------
def test_parallel_checkpoint_pauses_only_parked_session_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p_par = tmp_path / "par"
    p_par.mkdir()
    gdict = {"rev": {"kind": "skill", "skill": "code-review", "args": ""}}
    s1 = _verify_sess(["rev"], max_rework=1)
    s1["id"] = "s01"
    s2 = _verify_sess(["rev"], max_rework=1)
    s2["id"] = "s02"
    plan_dir = make_plan(p_par, [s1, s2], gates=gdict)
    m_path = plan_dir / "manifest.json"
    m_data = json.loads(m_path.read_text())
    m_data["sessions"][0]["dispatch"] = None  # force s01 to park at AWAITS_REVIEW
    m_path.write_text(json.dumps(m_data))

    t0 = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: t0)
    ap.set_auto_mode(plan_dir, True)
    arw.on_begin(plan_dir, ["s01", "s02"])
    write_closeout(plan_dir, "s01", checkpoint="needs human review")
    write_closeout(plan_dir, "s02")
    _begin_doing(plan_dir, "s01")
    _begin_doing(plan_dir, "s02")

    vfy.verify_begin(plan_dir, "s01")
    vfy.verify_record(plan_dir, "s01", "gate:rev", "done")
    fin1 = vfy.verify_finalize(plan_dir, "s01", skip_evidence=True)
    assert fin1["final_status"] == "AWAITS_REVIEW"

    # 3 hours later: s02's clock is still running and MUST trip the wall-clock cap
    monkeypatch.setattr(time, "time", lambda: t0 + 10_800.0)
    el2 = ap.clock_elapsed(plan_dir, "s02")
    assert el2["paused"] is False and el2["session_active_elapsed_s"] >= 10_800.0
    vfy.verify_begin(plan_dir, "s02")
    res2 = vfy.verify_record(plan_dir, "s02", "gate:rev", "done")
    assert res2["action"] == "passed"  # all gates passed: the cap no longer halts


# ---------------------------------------------------------------------------
# 17. Regression: auto budget overrides persisted from begin/plan + telemetry on indeterminate & _gate_failed
# ---------------------------------------------------------------------------
def test_persisted_auto_overrides_and_complete_gate_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import locked_checks as lc

    # A. on_begin with auto_max_rework=0 persists override -> verify_record with no flags halts with max_rework=0
    p_ov = _review_plan(tmp_path / "ov", max_rework=1)
    arw.on_begin(p_ov, ["s01"], args=Namespace(
        auto=True, no_auto=False, auto_max_rework=0,
        auto_session_budget_min=15.0, auto_plan_budget_min=90.0,
    ))
    cfg = arw.build_breaker_config(p_ov)
    assert cfg.max_rework == 0 and cfg.session_wall_min == 15.0 and cfg.plan_wall_min == 90.0
    vfy.verify_begin(p_ov, "s01")
    halted = _run_skill_fail(p_ov, tmp_path, "ov_f", _make_findings(1, "ov"))
    assert halted["action"] == "halted" and "max_rework cap reached (0/0)" in halted["reason"]

    # B. Indeterminate path records pre-redaction exit_code + safety_verdict (auth_credentials)
    p_ind = _review_plan(
        tmp_path / "ind", max_rework=2,
        gates={"authg": {
            "kind": "argv",
            "indeterminate_exit": 2,
            "argv": ["sh", "-c", "echo '401 unauthorized: token=sk-secret-abc'; exit 2"],
        }},
        gate_ids=["authg"],
    )
    vfy.verify_begin(p_ind, "s01")
    out_ind = vfy.verify_run_argv(p_ind, "s01", "gate:authg")
    assert out_ind["action"] == "indeterminate"
    st_ind = json.loads((p_ind / "_verify_state" / "s01.json").read_text())
    tele_ind = st_ind["last_gate_telemetry"]
    assert tele_ind["gate"] == "gate:authg" and tele_ind["exit_code"] == 2
    assert tele_ind["safety_verdict"]["allowed_auto"] is False
    assert tele_ind["safety_verdict"]["rail"] == ap.RAIL_AUTH_CREDENTIALS
    assert st_ind["gate_telemetry"]["gate:authg"][-1] == tele_ind

    # C. Direct _gate_failed caller (locked_checks.refusal) writes fresh telemetry
    monkeypatch.setattr(lc, "locked_paths", lambda _m, _s: ["tests/locked.py"])
    monkeypatch.setattr(lc, "check", lambda _p, _s: [("tests/locked.py", "changed", "locked check")])
    p_lc = _review_plan(tmp_path / "lc_tele", max_rework=2)
    res_lc = vfy.verify_begin(p_lc, "s01")
    assert res_lc["action"] == "rework"
    st_lc = json.loads((p_lc / "_verify_state" / "s01.json").read_text())
    tele_lc = st_lc["last_gate_telemetry"]
    assert tele_lc["gate"] == "locked-checks" and tele_lc["exit_code"] == 1
    assert isinstance(tele_lc["safety_verdict"], dict)
    assert st_lc["gate_telemetry"]["locked-checks"][-1] == tele_lc
