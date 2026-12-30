"""The first verify pass hears every reviewer.

Measured on s01 of a-correctness-goal-for-repo-health-2026-12-02: gates ran one after
another and stopped at the first failure, so the adversarial review first ran after four
medium-review rounds, and its HIGH (in the classifier the medium review had flagged in
round 1) landed with the rework budget spent. On the FIRST pass a failed review gate is
now held while the pass's other review gates run; one rework then carries every
reviewer's findings. Later passes keep stop-at-first-failure: by then every reviewer has
had one look.
"""
import run_state_io as rsi
from verify_pass import GATE_DEFERRED, GATE_PASSED, gate_by_name, is_review_gate
from verify_paths import GATE_FAILED, _save_state


def hold(plan_dir, session_id, state, gates, gate, excerpt):
    """Hold `gate`'s failure when it is a review gate on the first pass and another
    review gate of the pass has not run. True when held (state saved, event logged)."""
    if gate is None or state.get("rework_count", 0) != 0:
        return False
    g = gate_by_name(gates, gate)
    later = [n for n in state["gates"] if n != gate
             and state["gate_status"].get(n) not in (GATE_PASSED, GATE_DEFERRED)
             and (x := gate_by_name(gates, n)) is not None and is_review_gate(x)]
    if g is None or not is_review_gate(g) or not later:
        return False
    state.setdefault("deferred", {})[gate] = excerpt
    state["gate_status"][gate] = GATE_DEFERRED
    _save_state(plan_dir, session_id, state)
    rsi.log_event(plan_dir, "verify_review_deferred", session_ids=[session_id],
                  gate=gate, next_reviews=later)
    return True


def merge_held(state, gate, excerpt):
    """(gate, excerpt) for the one rework: held failures marked failed and their output
    joined ahead of this one. `gate` None = every review ran and only held ones failed."""
    held = state.pop("deferred", None) or {}
    if not held:
        return gate, excerpt
    for name in held:
        state["gate_status"][name] = GATE_FAILED
    parts = [*held.items(), *([(gate, excerpt)] if gate is not None else [])]
    return (gate if gate is not None else next(iter(held)),
            "\n\n".join(f"=== {n} ===\n{x}" for n, x in parts))


def unsafe_verdict(state):
    """The verdict of a gate that failed in this pass and does not allow automatic work, or None.

    Saved from the full output of EVERY failed gate: the excerpt is cut, and after
    ``merge_held`` one failure stands for several gates."""
    attempt = int(state.get("rework_count", 0)) + 1
    for runs in (state.get("gate_telemetry") or {}).values():
        last = runs[-1] if runs else {}
        verdict = last.get("safety_verdict") or {"allowed_auto": False, "reason": "no safety verdict was saved"}
        if last.get("attempt") == attempt and not last.get("passed") and verdict.get("allowed_auto") is not True:
            return verdict
    return None
