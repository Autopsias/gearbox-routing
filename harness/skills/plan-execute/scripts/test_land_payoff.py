"""Tests for LND-06 pay-off data check (`land_payoff.py`)."""

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parent.parent / "plan-builder" / "scripts"))

import land_carry as lc  # noqa: E402
import land_gate as lg_mod  # noqa: E402
import land_payoff as lpo  # noqa: E402
import land_phase2 as lp2  # noqa: E402
import land_pr_telemetry as lpt  # noqa: E402
import land_push as lpush  # noqa: E402
import land_state as lst  # noqa: E402
import safe_json as sj  # noqa: E402
from _land_fixture import build_repo, isolate, run_cli, work  # noqa: E402


def test_land_payoff_joins_real_land_attempt(tmp_path):
    """Run a real land attempt with a passing argv gate and join all four
    payoff fields from run.ndjson."""
    fx = build_repo(tmp_path, slugs=("payoff-plan",), gates={
        "marker-gate": {"kind": "argv", "cwd": ".", "timeout": 30, "argv": ["/usr/bin/true"]},
    })
    p = isolate(fx, "payoff-plan")
    work(p["tree"], "src/f.py", "F = 1\n")

    _, out = run_cli("land", p["plan_dir"])
    assert out["action"] == "land-awaits-review", out

    ndjson = Path(p["plan_dir"]) / "run.ndjson"
    data = lpo.extract_land_payoff(ndjson)
    assert data["terminal_cause"] == "land-awaits-review"
    assert isinstance(data["load_at_stop"], (int, float))
    assert data["review_carry_switch_mode"] in ("off", "shadow", "on")
    assert data["gate_decisions"] == {"marker-gate": "executed"}

    rendered = lpo.format_payoff(data)
    assert "terminal_cause: land-awaits-review" in rendered
    assert "marker-gate: executed" in rendered


@pytest.mark.parametrize("drop_field", [
    "terminal_cause",
    "load_at_stop",
    "review_carry_switch_mode",
    "gate_decisions",
])
def test_land_payoff_fails_when_any_field_is_missing(tmp_path, drop_field):
    ndjson = tmp_path / "run.ndjson"
    regate = {
        "event": "plan_land_regate",
        "gate_decisions": {"unit-gate": "executed"},
        "switch_mode": "shadow",
    }
    term = {
        "event": "plan_landed",
        "load1": 1.25,
    }
    if drop_field == "terminal_cause":
        events = [regate]
    elif drop_field == "load_at_stop":
        term.pop("load1")
        events = [regate, term]
    elif drop_field == "review_carry_switch_mode":
        regate.pop("switch_mode")
        events = [regate, term]
    else:
        regate.pop("gate_decisions")
        events = [regate, term]
    ndjson.write_text("\n".join(json.dumps(e) for e in events) + "\n")

    with pytest.raises(ValueError, match=drop_field):
        lpo.extract_land_payoff(ndjson)


def _events(plan_dir: Path, name: str) -> list[dict]:
    rows, _ = sj.load_rows((plan_dir / "run.ndjson").read_text())
    return [r for r in rows if r.get("event") == name]


def test_real_emitters_log_load1_on_parked_landed_and_complete(tmp_path):
    """Finding 4: real production emitters log numeric load1 on plan_land_parked,
    plan_landed, and plan_land_complete."""
    # 1. plan_land_parked (land_state.py:349) via a failing argv gate.
    fx_park = build_repo(
        tmp_path / "park", slugs=("park-plan",),
        gates={"fail-gate": {"kind": "argv", "cwd": ".", "timeout": 30,
                             "argv": ["/bin/sh", "-c", "test ! -f src/f.py"]}},
        plan_gates=("fail-gate",),
    )
    p_park = isolate(fx_park, "park-plan")
    work(p_park["tree"], "src/f.py", "F = 1\n")
    _, out_park = run_cli("land", p_park["plan_dir"])
    assert out_park["action"] == "land-parked", out_park
    parked_evs = _events(Path(p_park["plan_dir"]), "plan_land_parked")
    assert parked_evs and isinstance(parked_evs[-1].get("load1"), (int, float))
    payoff_park = lpo.extract_land_payoff(Path(p_park["plan_dir"]) / "run.ndjson")
    assert payoff_park["terminal_cause"] == "gate-failed"
    assert isinstance(payoff_park["load_at_stop"], (int, float))

    # 2. plan_landed (land_push.py:488) via real land + land-ack.
    fx_land = build_repo(
        tmp_path / "land", slugs=("land-plan",),
        gates={"pass-gate": {"kind": "argv", "cwd": ".", "timeout": 30, "argv": ["/usr/bin/true"]}},
        plan_gates=("pass-gate",),
    )
    p_land = isolate(fx_land, "land-plan")
    work(p_land["tree"], "src/f.py", "F = 2\n")
    _, out_wait = run_cli("land", p_land["plan_dir"])
    assert out_wait["action"] == "land-awaits-review", out_wait
    _, out_landed = run_cli("land-ack", p_land["plan_dir"], "--note", "ok")
    assert out_landed["action"] == "landed", out_landed
    landed_evs = _events(Path(p_land["plan_dir"]), "plan_landed")
    assert landed_evs and isinstance(landed_evs[-1].get("load1"), (int, float))
    payoff_land = lpo.extract_land_payoff(Path(p_land["plan_dir"]) / "run.ndjson")
    assert payoff_land["terminal_cause"] == "landed"
    assert isinstance(payoff_land["load_at_stop"], (int, float))

    # 3. plan_land_complete (land_pr_telemetry.py:51).
    lpt._complete(
        Path(p_land["plan_dir"]),
        {"slug": "land-plan"},
        {"started_at": lst.now(), "restarts": 0},
        True,
        {"action": "landed"},
    )
    complete_evs = _events(Path(p_land["plan_dir"]), "plan_land_complete")
    assert complete_evs and isinstance(complete_evs[-1].get("load1"), (int, float))


def test_real_land_carry_emitter_logs_switch_mode(tmp_path):
    """Finding 4: real land_carry.apply emits switch_mode matching land_phase2.mode()."""
    fx = build_repo(tmp_path, slugs=("carry-plan",), gates={
        "pass-gate": {"kind": "argv", "cwd": ".", "timeout": 30, "argv": ["/usr/bin/true"]},
    })
    p = isolate(fx, "carry-plan")
    plan_dir = Path(p["plan_dir"])
    ctx = lst.context(plan_dir)
    st = lst.load(plan_dir, ctx) or {}
    lc.apply(
        plan_dir, ctx, st,
        [("pass-gate", {"kind": "argv", "cwd": ".", "timeout": 30, "argv": ["/usr/bin/true"]})],
        "new-key",
        {"decision": "reset", "reason": "test-reset", "classes": []},
    )
    carry_evs = _events(plan_dir, "land_carry")
    assert carry_evs and carry_evs[-1].get("switch_mode") == lp2.mode()


def test_real_step_gate_logs_carried_reused_cached_and_executed_decisions(tmp_path):
    """Finding 4: real land_gate.step_gate records executed, cached, carried,
    and reused gate_decisions for both skill and argv gates."""
    gates_cfg = {
        "av-exec": {"kind": "argv", "cwd": ".", "timeout": 30, "argv": ["/usr/bin/true"]},
        "av-cache": {"kind": "argv", "cwd": ".", "timeout": 30, "argv": ["/usr/bin/true"]},
        "av-carry": {"kind": "argv", "cwd": ".", "timeout": 30, "argv": ["/usr/bin/true"]},
        "av-reuse": {"kind": "argv", "cwd": ".", "timeout": 30, "argv": ["/usr/bin/true"]},
        "sk-exec": {"kind": "skill", "skill": "code-review"},
        "sk-carry": {"kind": "skill", "skill": "code-review"},
        "sk-reuse": {"kind": "skill", "skill": "code-review"},
    }
    fx = build_repo(tmp_path, slugs=("decisions-plan",), gates=gates_cfg,
                    plan_gates=tuple(gates_cfg.keys()))
    p = isolate(fx, "decisions-plan")
    work(p["tree"], "src/f.py", "F = 3\n")
    plan_dir = Path(p["plan_dir"])
    ctx = lst.context(plan_dir)
    st = lst.load(plan_dir, ctx) or {}

    import lease_guard as lg  # noqa: PLC0415
    import ship_locks as sl  # noqa: PLC0415

    sl.acquire_ship_lock(plan_dir, ctx["resource"], guarded_timeout=1800, holder_kind=lg.LAND)
    try:
        for step in (lpush.step_sync, lpush.step_worktree, lpush.step_merge, lpush.step_record):
            assert step(plan_dir, ctx, st) is None
        resolved = lg_mod._resolve_all(plan_dir, ctx, st)
        set_key = lg_mod._gate_set_digest(resolved)
        key = f"{st['expected']}:{st.get('plan_head')}:{st.get('merge_sha')}:{set_key}"
        st["gate_key"] = key
        st["argv_gates"] = {
            "av-cache": {"gate_id": "av-cache", "outcome": "pass", "gate_key": key},
            "av-carry": {"gate_id": "av-carry", "outcome": "pass", "gate_key": key, "carried_from": "old-key"},
            "av-reuse": {"gate_id": "av-reuse", "outcome": "pass", "gate_key": key, "reused_from": "prior-key"},
        }
        st["skill_gates"] = {
            "sk-exec": {"gate_id": "sk-exec", "outcome": "pass", "gate_key": key},
            "sk-carry": {"gate_id": "sk-carry", "outcome": "pass", "gate_key": key, "carried_from": "old-key"},
            "sk-reuse": {"gate_id": "sk-reuse", "outcome": "pass", "gate_key": key, "reused_from": "prior-key"},
        }
        lst.save(plan_dir, ctx, st)

        out = lg_mod.step_gate(plan_dir, ctx, st)
        assert out is None, out
    finally:
        sl.release_ship_lock(plan_dir, ctx["resource"])

    regate_evs = _events(plan_dir, "plan_land_regate")
    assert regate_evs
    assert regate_evs[-1]["gate_decisions"] == {
        "av-exec": "executed",
        "av-cache": "cached",
        "av-carry": "carried",
        "av-reuse": "reused",
        "sk-exec": "executed",
        "sk-carry": "carried",
        "sk-reuse": "reused",
    }


@pytest.mark.parametrize("boundary_event", [
    {"event": "plan_land_awaits_review", "load1": 1.1},
    {"event": "plan_land_start", "attempt": 2},
])
def test_land_payoff_does_not_borrow_gates_across_attempts(tmp_path, boundary_event):
    """Finding 5: an attempt that parks before gates must not borrow
    gate_decisions from an earlier attempt."""
    ndjson = tmp_path / "run.ndjson"
    events = [
        {"event": "plan_land_regate", "gate_decisions": {"g": "executed"}, "switch_mode": "shadow"},
        boundary_event,
        {"event": "plan_land_parked", "kind": "lease-lost", "load1": 1.5},
    ]
    ndjson.write_text("\n".join(json.dumps(e) for e in events) + "\n")

    with pytest.raises(ValueError, match="gate_decisions"):
        lpo.extract_land_payoff(ndjson)


def test_land_payoff_handles_parked_plus_complete_in_same_attempt(tmp_path):
    """Two-lane land emits plan_land_parked followed by plan_land_complete in the
    same attempt; _attempt_window must include the attempt's prior events up to
    plan_land_start without borrowing across attempts."""
    ndjson = tmp_path / "run.ndjson"
    same_attempt = [
        {"event": "plan_land_start", "attempt": 1},
        {"event": "plan_land_regate", "gate_decisions": {"g": "executed"}, "switch_mode": "shadow"},
        {"event": "plan_land_parked", "kind": "gate-failed", "load1": 2.1},
        {"event": "plan_land_complete", "park_reason": "gate-failed", "load1": 2.3},
    ]
    ndjson.write_text("\n".join(json.dumps(e) for e in same_attempt) + "\n")

    data = lpo.extract_land_payoff(ndjson)
    assert data["terminal_cause"] == "gate-failed"
    assert data["load_at_stop"] == 2.3
    assert data["review_carry_switch_mode"] == "shadow"
    assert data["gate_decisions"] == {"g": "executed"}

    cross_attempt = [
        {"event": "plan_land_start", "attempt": 1},
        {"event": "plan_land_regate", "gate_decisions": {"g": "executed"}, "switch_mode": "shadow"},
        {"event": "plan_land_awaits_review", "load1": 1.1},
        {"event": "plan_land_start", "attempt": 2},
        {"event": "plan_land_parked", "kind": "lease-lost", "load1": 1.5},
    ]
    ndjson.write_text("\n".join(json.dumps(e) for e in cross_attempt) + "\n")

    with pytest.raises(ValueError, match="gate_decisions"):
        lpo.extract_land_payoff(ndjson)
