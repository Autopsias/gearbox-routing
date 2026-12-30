"""Verify progress on flat reviews without treating changed counts as approval."""

import json

import pytest

import auto_policy as ap
import auto_rework as arw
from test_auto_delta_closeout import LLM_GATE, _finding, _make_plan, _write_ledger_attempt
from test_verify import write_closeout
import verify as vfy


def test_flat_reviews_with_verified_fixes_receive_a_bounded_repair(tmp_path):
    plan = _make_plan(tmp_path)
    arw.sync_auto_overrides(plan, {"auto_max_rework": 4})
    for i, current in enumerate(("a", "b", "c"), 1):
        if i > 1:
            write_closeout(plan, "s01")
        vfy.verify_begin(plan, "s01")
        rows = [_finding("persistent"), _finding(current)]
        if i > 1:
            rows.append(_finding("ab"[i - 2], status="fixed"))
        _write_ledger_attempt(plan, i, rows)
        result = vfy.verify_run_argv(plan, "s01", LLM_GATE["name"])
        if i < 3:
            assert result["action"] == "rework", result
    assert result["action"] == "rework" and result["consolidation"]
    state = json.loads((plan / "_verify_state" / "s01.json").read_text())
    entry = state["findings_by_gate"][LLM_GATE["name"]][-1]
    assert entry["progress"] == {"new": ["c"], "persistent": ["persistent"], "resolved": ["b"]}
    assert result["finding_progress"] == entry["progress"]


def test_missing_or_stale_progress_is_never_replayed():
    assert arw.finding_progress({}, "gate:review") == {}
    stale = {"attempt": 1, "ledger_sha256": "a" * 64, "progress": {"new": ["a"], "persistent": [], "resolved": []}}
    state = {"rework_count": 2, "findings_by_gate": {"gate:review": [stale]}}
    assert arw.finding_progress(state, "gate:review") == {}


@pytest.mark.parametrize("resolution", ["open", "unverifiable", "missing", "damaged", "noted", "changed-rule"])
def test_unchanged_or_unproven_fixes_still_halt(tmp_path, resolution):
    state = {}
    for i, current in enumerate(("a", "b", "c"), 1):
        state["rework_count"] = i - 1
        rows = [_finding("persistent"), _finding(current if resolution != "open" else "a")]
        if i > 1 and resolution not in ("open", "missing"):
            status = "fixed" if resolution in ("damaged", "changed-rule") else resolution
            rows.append(_finding("ab"[i - 2], status=status))
        rule = f"rule {i}" if resolution == "changed-rule" else "same rule"
        _write_ledger_attempt(tmp_path, i, rows, include_surface=resolution != "damaged" or i == 1, rule=rule)
        arw.record_gate_attempt(tmp_path, "s01", state, str(LLM_GATE["name"]), "failed", "failed", 1, gates=[LLM_GATE])
    result = ap.evaluate_breaker(state)
    assert result["action"] == "halt" and "non-shrinking" in result["reason"]
