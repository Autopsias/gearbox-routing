"""Automatic verification stops only the affected dependency branch."""
from argparse import Namespace
import json
from pathlib import Path

import article_block as ab
import auto_policy as ap
import run
import run_state_io as rsi
from test_verify import GATE_SKILL, SESS, _begin_doing, _status, _verify_sess, make_plan, write_closeout
import verify


def _exhaust(tmp_path, text="failed unit check", *, protected=False, inflight=False):
    first = _verify_sess(["rev"], dispatch={"guards_irreversible": protected})
    dependent = {**SESS, "id": "s02", "items": ["it-2"], "dispatch": {"depends_on": ["s01"]}}
    independent = {**SESS, "id": "s03", "items": ["it-3"]}
    plan = make_plan(tmp_path, [first, dependent, independent], gates=GATE_SKILL)
    ap.set_auto_mode(plan, True)
    write_closeout(plan, "s01")
    _begin_doing(plan, "s01")
    if inflight:
        _begin_doing(plan, "s03")
        ap.clock_start(plan, "s03")
    verify.verify_begin(plan, "s01", args=Namespace(auto_max_rework=0))
    report = tmp_path / "failure.txt"
    report.write_text(text)
    return plan, verify.verify_record(plan, "s01", "gate:rev", "failed", str(report))


def test_local_limit_keeps_independent_work_available(tmp_path, capsys):
    plan, result = _exhaust(tmp_path)
    assert result["action"] == "blocked", result.get("recovery")
    assert result["recovery"]["next"] == "continue_independent"
    assert result["recovery"]["owner_required"] is False
    assert _status(plan, "s01") == "BLOCKED"
    assert not rsi.is_halted(plan)
    capsys.readouterr()
    run.cmd_plan(plan, False, None, auto=True)
    action = json.loads(capsys.readouterr().out)
    assert [s["id"] for s in action["batch"]] == ["s03"]
    assert action["blocked_by_upstream"] == ["s02"]
    assert ap.get_auto_action_counts(plan, "s01")["session_auto_actions"] == 0


def test_dispatch_shows_effective_limits_without_changing_existing_work(tmp_path, capsys):
    from verify_paths import _save_state

    plan = make_plan(tmp_path, [_verify_sess(["rev"])], gates=GATE_SKILL)
    state = rsi.load_state(plan)
    state["auto_overrides"] = {"auto_max_rework": 2}
    rsi.save_state(plan, state)
    _save_state(plan, "s01", {"rework_count": 1})
    original = (plan / "manifest.json").read_bytes()
    capsys.readouterr()
    run.cmd_plan(plan, False, None, auto=True)
    session = json.loads(capsys.readouterr().out)["batch"][0]
    assert session["recovery_limits"]["max_rework"] == 2
    assert session["recovery_limits"]["source"] == "plan"
    assert session["recovery_limits"]["consolidation_round"] == 1
    assert session["recovery_limits"]["rework_left"] == 1
    assert session["recovery_limits"]["plan_seconds_left"] == 1200 * 60
    assert session["review_scope"]["declared_files"] == 0
    assert (plan / "manifest.json").read_bytes() == original


def test_safety_and_irreversible_stops_never_continue(tmp_path):
    for protected, text in [(False, "gitleaks found secret-shaped content"), (True, "test failed")]:
        root = tmp_path / str(protected)
        root.mkdir()
        plan, result = _exhaust(root, text, protected=protected)
        assert result["action"] == "halted"
        assert result["recovery"]["owner_required"]
        assert rsi.is_halted(plan)


def test_limit_does_not_interrupt_an_independent_worker(tmp_path):
    plan, result = _exhaust(tmp_path, inflight=True)
    assert result["recovery"]["next"] == "continue_independent"
    assert not rsi.is_halted(plan)
    assert not ap.clock_elapsed(plan, "s03")["paused"]
    assert _status(plan, "s03") == "DOING"


def test_local_stop_is_recoverable_after_other_work_finishes(tmp_path, capsys):

    plan, _ = _exhaust(tmp_path)
    ab.apply_mutation(plan / "PLAN.html", "s03", status="DONE", note=None)
    capsys.readouterr()
    run.cmd_plan(plan, False, None, auto=True)
    blocked = json.loads(capsys.readouterr().out)
    assert blocked["action"] == "blocked"
    assert blocked["recovery"]["next"] == "report_blocker"
    assert not blocked["recovery"]["owner_required"]
    assert rsi.load_state(plan)["halt"]["by_session"] == "s01"
    run.cmd_plan(plan, False, None, auto=True)
    again = json.loads(capsys.readouterr().out)
    assert again["recovery"] == blocked["recovery"]
    run.cmd_plan(plan, True, None, auto=True)
    assert json.loads(capsys.readouterr().out)["recovery"] == blocked["recovery"]
    assert not any(e["event"] == "halt_cleared" for e in map(json.loads, (plan / "run.ndjson").read_text().splitlines()))
    rsi.clear_halt(plan, decision="repair the failed check")
    run.cmd_plan(plan, False, None, auto=True)
    assert not rsi.is_halted(plan)


def test_settle_does_not_override_a_lock_or_an_unrelated_block(tmp_path, capsys):
    plan, _ = _exhaust(tmp_path)
    ab.apply_mutation(plan / "PLAN.html", "s03", status="DONE", note=None)
    rsi.acquire_lock(plan)
    try:
        run.cmd_plan(plan, False, None, auto=True)
        assert not rsi.is_halted(plan)
    finally:
        rsi.release_lock(plan)
    ab.apply_mutation(plan / "PLAN.html", "s03", status="BLOCKED", note=None)
    capsys.readouterr()
    run.cmd_plan(plan, False, None, auto=True)
    assert "recovery" not in json.loads(capsys.readouterr().out)
    assert not rsi.is_halted(plan)


def test_both_harnesses_follow_the_same_stop_and_split_rules():
    skill = Path(__file__).resolve().parents[1]
    for path in (skill / "SKILL.md", skill / "codex/SKILL.md"):
        instructions = path.read_text()
        for field in ("continue_independent", "report_blocker", "format_retry", "owner_wait.py"):
            assert field in instructions, (path, field)
        assert "The operator fixes the cause" not in instructions
    for path in (skill.parent / "plan-harden/codex/SKILL.md", skill.parents[1] / "commands/plan-harden.md"):
        instructions = path.read_text()
        assert "Never split automatically" not in instructions
        assert "review_size_reason" in instructions and "--preserve-state" in instructions
