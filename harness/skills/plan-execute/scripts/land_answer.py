"""R6 §17.2 inv. 5 and §17.3 — the owner's answer goes straight on with the land.

``land-ack``, ``land-record`` and ``land-verify`` are short-lived processes, so a lease they
take dies with them. Each therefore (a) takes the per-plan run lock at its CLI entry, (b)
records the answer, then (c) runs ``land(answered=True)`` in the SAME process: that takes the
lease and ends this plan's reservation in one host-mutex hold, so no other plan's land can
slip between the answer and the next step. For ``land-ack`` the next step is the push, through
the one existing push path (``land_push.STEPS``); there is no second one.
"""

from pathlib import Path

import auto_land as al
import land_gate_parallel as lgp
import land_reservation as lr
import land_round as lrd
import land_state as lst
import lease_guard as lg
import run_state_io as rsi


def effective_gate_outcome(rec):
    """Force `outcome='fail'` if a gate record carries positive blocking findings."""
    if int(rec.get("findings_count") or 0) > 0 or int(rec.get("blocking_findings") or 0) > 0:
        return "fail"
    return rec.get("outcome")


def record_skill(plan_dir, ctx, st, gate, outcome, findings_count, result_file):
    """Persist a skill-gate outcome, update ``land_rounds`` on fail, and log with ``review_id``."""
    st["red_parks"] = 0     # a recorded verdict is new information: no cost line needed after it
    fc = int(findings_count or (0 if outcome == "pass" else 1))
    if outcome == "pass" and fc > 0:
        outcome = "fail"
    review_id = (st.get("review_ids") or {}).get(gate) or st.get("last_review_id")
    rec = {
        "outcome": outcome, "gate_key": st["gate_key"],
        "findings_count": fc,
        "result_file": str(result_file) if result_file else None,
        "recorded_at": lst.now(),
    }
    if review_id:
        rec["review_id"] = review_id
    st.setdefault("skill_gates", {})[gate] = rec
    if outcome == "fail" and st.get("state") != "landed":
        lrd.record_failed_round(st, st["gate_key"], root=str(ctx["root"]))
    st.pop("gate_digest", None)
    lst.save(plan_dir, ctx, st)
    ev = {"gate": gate, "outcome": outcome, "gate_key": st["gate_key"],
          "result_file": str(result_file) if result_file else None}
    if review_id:
        ev["review_id"] = review_id
    rsi.log_event(plan_dir, "plan_land_gate_recorded", session_ids=[], slug=ctx["slug"], **ev)
    out = {"action": "land-gate-recorded", "gate": gate, "outcome": outcome,
           "gate_key": st["gate_key"]}
    if review_id:
        out["review_id"] = review_id
    return out


def run_locked(plan_dir, fn):
    """``fn(resolved plan dir)`` under the per-plan run lock, or the ``land-running`` park
    when another process of this plan holds it. Nothing is recorded in that case."""
    plan_dir = str(Path(plan_dir).resolve())
    if lst.context(plan_dir) is None:     # not a real isolated plan: no lock file, fn explains
        return fn(plan_dir)
    try:
        with lg.run_lock(plan_dir):
            return fn(plan_dir)
    except lg.RunLocked:
        return {"action": "land-parked", "kind": "land-running",
                "brief": f"LAND NOT STARTED — another process of this plan is running land "
                         f"({plan_dir}). Nothing was recorded. Re-run this command once that "
                         "run has ended."}


def then_land(plan_dir, recorded, land_fn):
    """After a recorded answer other than a refusal, continue the land in this process."""
    if recorded.get("action") == "error":
        return recorded
    ctx = lst.context(plan_dir)
    st = (lst.load(plan_dir, ctx) or {}) if ctx else {}
    if st.get("lane") == "pr":
        import land_pr  # noqa: PLC0415 — land_pr imports this module; the run lock is already held
        return {**land_pr._land(plan_dir, al.is_auto_active(plan_dir, st)), "recorded": recorded}
    if st.get("lane") == "local":
        import land_local  # noqa: PLC0415 — as above
        return {**land_local._land(plan_dir, al.is_auto_active(plan_dir, st)), "recorded": recorded}
    if (ctx and st.get("state") != "landed"
            and recorded.get("action") == "land-gate-recorded"
            and recorded.get("gate") == lrd.STOP_ON_FAIL_SKILL
            and recorded.get("outcome") == "fail"):
        lr.end(plan_dir, ctx["resource"], "answered")
        rec = (st.get("skill_gates") or {}).get(recorded["gate"]) or {}
        return {**lgp.park_skill_gate_failed(plan_dir, ctx, st, recorded["gate"], rec),
                "recorded": recorded}
    return {**land_fn(plan_dir, answered=True), "recorded": recorded}


def ack_push(plan_dir, note, ack_fn, land_fn):
    """Record the ack, then push it (or say why it was not pushed) in the same step."""
    rec = ack_fn(plan_dir, note)
    if rec.get("action") != "land-acked":
        return rec
    ctx = lst.context(plan_dir)
    st = (lst.load(plan_dir, ctx) or {}) if ctx else {}
    lane = st.get("lane")
    if lane == "pr":
        import land_pr  # noqa: PLC0415 — land_pr imports this module; the run lock is already held
        out = land_pr._land(plan_dir, al.is_auto_active(plan_dir, st))
    elif lane == "local":
        import land_local  # noqa: PLC0415 — as above
        out = land_local._land(plan_dir, al.is_auto_active(plan_dir, st))
    else:
        out = land_fn(plan_dir, answered=True)
    ctx = lst.context(plan_dir)
    st = (lst.load(plan_dir, ctx) or {}) if ctx else {}
    action = out.get("action")
    moved = None
    if action == "landed":
        outcome = "carried" if (st.get("ack") or {}).get("carries") else "pushed"
    elif action == "pr-ready":
        outcome = "pr-ready"
    elif action == "land-awaits-review":
        outcome, moved = "awaits-review", (st.get("last_carry") or {}).get("reason") or "ack-binding"
    elif action == "land-locked" or out.get("kind") == "land-reserved":
        outcome = "locked"
    else:
        outcome = out.get("kind") or action
    rsi.log_event(plan_dir, "land_ack_push", session_ids=[], slug=Path(plan_dir).name,
                  outcome=outcome, moved=moved)
    return {**out, "ack": st.get("ack") or rec["ack"], "outcome": outcome, **({"moved": moved} if moved else {})}
