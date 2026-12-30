"""`land_covered_by` inside one session: a gate another gate of the same list already covers does not run.

Read as the land reads it (land_gate): only an `at_land` gate covers, and an `at_land` gate is never covered. The
registry is the one session gates resolve from (the outer checkout), so the covering entry is the trusted one.
The covered gate waits behind the covering one and is recorded `covered`, never `passed`, and only while the
covering gate has passed on the code as it is now. In every other case it runs.
"""
import run_state_io as rsi
import shipping as shp
from verify_pass import GATE_COVERED, GATE_PASSED, next_to_run
from verify_paths import _save_state


def covers(plan_dir, gates):
    """{covered gate name: covering gate name} for one session's resolved gates."""
    registry = shp.eval_gates(plan_dir)
    by_name = {g["name"]: g for g in gates}

    def at_land(g):
        return (registry.get(g["name"].removeprefix("gate:")) or {}).get("at_land") is True

    out = {}
    for name, g in by_name.items():
        y = by_name.get(f"gate:{g.get('land_covered_by')}")
        if (y and y is not g and g["kind"] == y["kind"] == "argv" and g.get("cwd") == y.get("cwd")
                and at_land(y) and not at_land(g)):
            out[name] = y["name"]
    return out


def order(plan_dir, gates):
    """`gates` with each covered gate moved to just behind the gate that covers it."""
    cover = covers(plan_dir, gates)
    out = []
    for g in (g for g in gates if g["name"] not in cover):
        out += [g, *(x for x in gates if cover.get(x["name"]) == g["name"])]
    return out


def _revision(plan_dir, sid):
    import verify_query as vq  # noqa: PLC0415 -- verify_query imports this module
    return vq.correction_revision(plan_dir, sid)


def note_revision(plan_dir, sid, state, gates, gate):
    """Before `gate` runs: keep the code it is about to judge, if it covers another gate."""
    if gate in covers(plan_dir, gates).values():
        state.setdefault("gate_revision", {})[gate] = _revision(plan_dir, sid)


def next_gate(plan_dir, sid, gates, state, *, write=True):
    """`next_to_run`, after marking each gate whose turn it is and whose cover holds. `write=False`
    (the verify-begin query) changes only a copy."""
    if not write:
        state = {**state, "gate_status": dict(state["gate_status"]), "covered": dict(state.get("covered") or {})}
    cover = covers(plan_dir, gates)
    while (name := next_to_run(state)) in cover:
        by = cover[name]
        ran_on = (state.get("gate_revision") or {}).get(by)
        if state["gate_status"].get(by) != GATE_PASSED or not ran_on or ran_on != _revision(plan_dir, sid):
            break
        reason = f"land_covered_by: {by} passed on the same code"
        state["gate_status"][name] = GATE_COVERED
        state.setdefault("covered", {})[name] = {"by": by, "revision": ran_on, "reason": reason}
        if write:
            _save_state(plan_dir, sid, state)
            rsi.log_event(plan_dir, "verify_gate_covered", session_ids=[sid], gate=name, by=by, reason=reason)
    return name


def note(state):
    """The part of the session note that names the gates that did not run."""
    return "".join(f"; {x} covered, not run ({c['reason']})" for x, c in (state.get("covered") or {}).items()
                   if state["gate_status"].get(x) == GATE_COVERED)
