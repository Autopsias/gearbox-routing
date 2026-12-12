"""State predicates and rework-clearing helpers for on_box_review verifier parks."""

from __future__ import annotations

from typing import Any


def is_active_park(state: dict[str, Any] | None) -> bool:
    """True when `on_box_review` is an open park, not superseded by a real rework failure."""
    obr = (state or {}).get("on_box_review")
    if not obr:
        return False
    if (state or {}).get("outcome") == "rework" and isinstance(obr, dict):
        if ((state or {}).get("gate_status") or {}).get(obr.get("gate")) == "failed":
            return False
    return True


def automated_fail(plan_dir: Any, session_id: str, state: dict[str, Any], gate: str) -> None:
    """Clear an open on_box_review park when a resumed gate runs and returns a real failure."""
    obr = state.get("on_box_review")
    if not isinstance(obr, dict) or not gate or obr.get("gate") != gate:
        return
    import run_state_io as rsi  # noqa: PLC0415

    state.pop("on_box_review")
    state["human_checkpoint_reason"] = state.get("on_box_prior_checkpoint")
    state["on_box_resolved"] = "automated_rework"
    rsi.log_event(plan_dir, "verifier_retry_failed", session_ids=[session_id], gate=gate)
