"""Regression tests for clearing on_box_review when a resumed gate returns rework."""

from __future__ import annotations

import verifier_park_state as vpks


def test_resumed_parked_gate_rework_clears_on_box_review(tmp_path):
    """A resumed parked gate that runs and returns rework must clear on_box_review."""
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    state = {
        "on_box_review": {"gate": "gate:cross-family-review-medium", "cause": "cross_family_unavailable"},
        "on_box_prior_checkpoint": None,
        "human_checkpoint_reason": "quota-exhausted",
        "outcome": "rework",
        "gate_status": {"gate:cross-family-review-medium": "failed"},
    }
    assert vpks.is_active_park(state) is False
    vpks.automated_fail(plan_dir, "s08", state, "gate:cross-family-review-medium")
    assert "on_box_review" not in state
    assert state["human_checkpoint_reason"] is None
    assert state["on_box_resolved"] == "automated_rework"

    still_parked = {
        "on_box_review": {"gate": "gate:cross-family-review-medium", "cause": "cross_family_unavailable"},
        "outcome": "awaits-review",
        "gate_status": {"gate:cross-family-review-medium": "pending"},
    }
    assert vpks.is_active_park(still_parked) is True

    no_park: dict = {}
    vpks.automated_fail(plan_dir, "s08", no_park, "")
    assert no_park == {}
