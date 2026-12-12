"""GAT-01 — which land gates run again on a moved main and which keep their recorded pass.

A review gate carries; every other gate runs again after a main move (LND-03). The registry
field ``phase2`` still names a gate's class, and a missing or unknown value is ``fast``: when in
doubt the gate runs again. A carried gate is never invoked: its recorded pass is copied to the
new key with ``carried_from``. Only a settled pass reaches here (the caller filters on the
outcome), so a failed gate never carries.

A test gate (``ci-check``, ``full-suite-gate``) used to carry in an open phase-2 window, at most
four times in a row and never past 24 h. It no longer carries on any route: a window that keeps
a test result across a main move is the silent pass this plan removes.
"""

import verify_pass as vp


def phase2(g):
    """"carry" or "fast". Anything but an explicit "carry" on a non-review gate is fast."""
    return "carry" if vp.is_review_gate(g) or g.get("phase2") == "carry" else "fast"


def carry(rec, g, key, old_key):
    """The record for the new ``key``, copied from ``rec``; None when the gate must run.
    Only a review gate is copied: a test gate always runs again after a main move."""
    if not vp.is_review_gate(g):
        return None
    return {**rec, "gate_key": key, "carried_from": old_key, "carried_n": int(rec.get("carried_n") or 0)}


def note(st):
    """The brief and record lines: what carried from the first main, what ran on the new one."""
    carried = st.get("carried_gates")
    if not carried:
        return None
    old, new = st.get("carried_from_main"), st.get("expected")
    lines = [f"carried from {str(old)[:12]}: {', '.join(carried)}",
             f"ran on {str(new)[:12]}: {', '.join(st.get('ran_gates') or []) or 'none'}"]
    if st.get("moved_since_ack"):
        lines.append("files that moved since the ack: " + ", ".join(st["moved_since_ack"]))
    return "\n".join(lines)
