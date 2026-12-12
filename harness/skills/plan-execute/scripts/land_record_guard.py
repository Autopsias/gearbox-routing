"""`land-record` refuses a gate it cannot record.

An argv gate is run by `land`/`land-resume` itself, so a recorded verdict is never read: `step_gate` runs it
again whatever `land-record` said. Answering "recorded pass" would be false, so it is refused with the reason.
The kind is read BEFORE coverage filtering (a gate covered by an at-land gate is still an argv gate), and a
registry that cannot be resolved refuses too: no path ends in "recorded pass" without knowing the gate's kind.
"""
import copy

import land_gate as lgt


def refusal(plan_dir, ctx, st, gate):
    """The error to return when `gate` is not a recordable skill gate, else None."""
    try:
        view = copy.deepcopy(st)                    # resolving writes notes into the view, never into st
        view.setdefault("land_path", ctx["plan_tree"])     # the PR lane saves no land_path (land_pr._gates builds one)
        view.setdefault("expected", st.get("base_sha"))
        gates = dict(lgt._resolve_all(plan_dir, ctx, view, cover=False))
    except Exception as e:  # noqa: BLE001 — cannot tell the gate's kind: refuse, never record blind
        return {"action": "error", "gate": gate,
                "message": f"{gate}: the gate registry could not be resolved ({e}), so its kind is unknown. "
                           "Nothing was recorded. Run `run.py land` to see the park."}
    kind = (gates.get(gate) or {}).get("kind")
    if kind == "argv":
        return {"action": "error", "gate": gate,
                "message": f"{gate} is an argv gate: `run.py land {plan_dir}` runs it itself, and a verdict "
                           "recorded here would be ignored and the gate run again. Nothing was recorded. Only a "
                           "skill gate takes `land-record`."}
    if kind is None:
        return {"action": "error", "gate": gate,
                "message": f"{gate} is not a gate of this plan's land. Nothing was recorded."}
    return None
