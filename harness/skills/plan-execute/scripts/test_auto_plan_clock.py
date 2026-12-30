"""The plan clock warns once at plan_wall_min and stops at twice that, at every stop place."""

from __future__ import annotations

from argparse import Namespace
import json
from pathlib import Path
import time
from typing import Any

import auto_delta_closeout as adc
import auto_dispatch as ad
import auto_land_guards as alg
import auto_policy as ap
import auto_rework as arw
import auto_triage as at
import pytest
import session_recovery

ARGS = Namespace(auto_plan_budget_min=10.0)  # warns at 600 s, stops at 1200 s


def _plan(tmp_path: Path, elapsed_s: float) -> Path:
    plan = tmp_path / "plan"
    plan.mkdir()
    ap.set_auto_mode(plan, True)
    ap.clock_start(plan, "s01", now=time.time() - elapsed_s)
    return plan


def _events(plan: Path) -> list[str]:
    log = plan / "run.ndjson"
    return [json.loads(line)["event"] for line in log.read_text().split("\n") if line] if log.exists() else []


def _stops(plan: Path, monkeypatch) -> dict[str, bool]:
    """True per stop place that refuses to go on."""
    cfg = arw.build_breaker_config(plan, ARGS)
    elapsed = ap.clock_elapsed(plan)["plan_active_elapsed_s"]
    member: dict[str, Any] = {"id": "s01"}
    monkeypatch.setattr(session_recovery, "verify_state_path", lambda p, s: Path(p) / "none.json")
    monkeypatch.setattr("review_scope.preview", lambda *a: None)
    session_recovery.describe_batch(plan, {}, {"batch": [member]}, ARGS)
    triage = at._check_triage_eligibility(plan, "s01", None, args=ARGS)
    monkeypatch.setattr(arw.sc, "has_cross_family_dissent", lambda *a: False)
    monkeypatch.setattr(arw.sc, "run_host_diagnosis", lambda *a, **k: {"status": "ok"})
    diagnosis = arw._try_stagnation_diagnosis(
        plan, "s01", {"consolidation_done": True}, "g", "", plan / "fb", cfg, {}, {}, "r", {"class": "x"})
    return {
        "breaker": ap.evaluate_breaker({"plan_active_elapsed_s": elapsed}, cfg)["action"] == "halt",
        "dispatch": ad.active_plan_wide_stop(plan, args=ARGS) is not None,
        "delta_closeout": not adc._reserve_delta_closeout(plan, "s02", cfg),
        "land": not alg.plan_clock_remaining_s(plan, args=ARGS)[0],
        "triage": triage is not None,
        "stagnation_diagnosis": diagnosis is None,
        "recovery_seconds_left": member["recovery_limits"]["plan_seconds_left"] == 0,
        "verify": arw.check_wall_clock_expiry(plan, "s01", args=ARGS) is not None,  # last: it halts the plan
    }


def test_past_the_warning_limit_every_place_goes_on_with_one_notice(tmp_path, monkeypatch):
    plan = _plan(tmp_path, 900)
    monkeypatch.setattr(arw.ab, "apply_mutation", lambda *a, **k: None)
    assert not any(_stops(plan, monkeypatch).values())
    assert arw.check_wall_clock_expiry(plan, "s01", args=ARGS) is None
    assert _events(plan).count("plan_clock_notice") == 1
    assert len([f for f in (plan / "_decisions").iterdir() if "plan_clock_notice" in f.read_text()]) == 1
    told = arw.with_plan_notice(plan, {}, True, ARGS)["plan_clock_notice"]
    assert "warning limit 600s" in told and "stop limit 1200s" in told
    assert arw.with_plan_notice(plan, {}, True, ARGS) == {}
    assert _events(plan).count("plan_clock_notice") == 1


def test_plan_call_records_the_notice_when_no_other_path_did(tmp_path):
    plan = _plan(tmp_path, 900)
    assert "plan_clock_notice" in arw.with_plan_notice(plan, {}, True, ARGS)
    assert _events(plan).count("plan_clock_notice") == 1
    assert arw.with_plan_notice(plan, {}, False, ARGS) == {}


def test_at_twice_the_limit_every_place_stops(tmp_path, monkeypatch):
    plan = _plan(tmp_path, 1300)
    monkeypatch.setattr(arw.ab, "apply_mutation", lambda *a, **k: None)
    got = _stops(plan, monkeypatch)
    assert len(got) == 8 and all(got.values()), got
    reason = alg.plan_clock_remaining_s(plan, args=ARGS)[2]
    assert "warning limit 600s, stop limit 1200s" in reason


# Written by origin/main's auto_policy_state.py (cd6e44d35): open and closed intervals, a session
# notice, closed question waits, one open question, and the paused variant.
_OLD_RUNNING = ('{"schema_version":1,"paused":false,"sessions":{"s01":{"intervals":[[0.0,1000.0]],"clock_notices":[2700.0]},'
                '"s02":{"intervals":[[1500.0,null]]}},"waits":[[100.0,400.0],[1600.0,1700.0]],"ask_open":2100.0}')
_OLD_PAUSED = ('{"schema_version":1,"paused":true,"sessions":{"s01":{"intervals":[[0.0,1000.0]],"clock_notices":[2700.0]},'
               '"s02":{"intervals":[[1500.0,2000.0]]}},"waits":[[100.0,400.0],[1600.0,1700.0]]}')


@pytest.mark.parametrize("clock,paused,plan_s,s01_s,s02_s", [
    (_OLD_RUNNING, False, 2100.0, 700.0, 1400.0), (_OLD_PAUSED, True, 1100.0, 700.0, 400.0)])
def test_a_clock_file_from_the_old_version_reads_the_same(tmp_path, clock, paused, plan_s, s01_s, s02_s):
    (tmp_path / "_auto_clock.json").write_text(clock)
    for sid, session_s in (("s01", s01_s), ("s02", s02_s)):
        assert ap.clock_elapsed(tmp_path, sid, now=3000) == {
            "session_active_elapsed_s": session_s, "plan_active_elapsed_s": plan_s, "paused": paused}
    assert arw.with_plan_notice(tmp_path, {}, True, ARGS)["plan_clock_notice"]
    assert ap.clock_elapsed(tmp_path, "s01", now=3000)["session_active_elapsed_s"] == s01_s


def test_a_corrupt_clock_never_loses_the_plan_answer(tmp_path):
    plan = _plan(tmp_path, 900)
    (plan / "_auto_clock.json").write_text("not json")
    halted = {"action": "halted", "plan_wide_stop": {"kind": "corrupt_state"}}
    assert arw.with_plan_notice(plan, dict(halted), True, ARGS) == halted
