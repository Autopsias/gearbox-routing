"""Tests for land carrying prior session owner-accepted decisions (`llm_review_accept.py`)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import llm_review_ledger as L  # noqa: E402


def test_land_loads_session_accepts_and_surfaces_them_in_prompt_section(tmp_path):
    plan = tmp_path / "plan"
    vs = plan / "_verify_state"
    vs.mkdir(parents=True)
    (tmp_path / "app.py").write_text("x = 1\n")
    (vs / "s02.accepted.json").write_text(json.dumps({"accepted": [
        {"file": "app.py", "contains": "parser non-goal", "severity": "medium",
         "reason": "Owner accepted in s02"},
    ]}))
    # land inherits s02.accepted.json, clears matching findings, and surfaces them on attempt 1
    land_ctx = L.context(str(plan), "land.high.codex", str(tmp_path), ["app.py"],
                         floor={"high", "medium"})
    assert len(land_ctx.accepted) == 1
    assert "OWNER-ACCEPTED DECISIONS" in land_ctx.section
    assert "Owner accepted in s02" in land_ctx.section
    fail, _, recs = L.judge(land_ctx, [
        {"file": "app.py", "line": 1, "severity": "medium", "summary": "Parser non-goal probe"}
    ])
    assert fail is False and recs[0]["status"] == "accepted"
    # control: a peer session does NOT inherit s02.accepted.json or emit an attempt-1 section
    s03_ctx = L.context(str(plan), "s03.medium.codex", str(tmp_path), ["app.py"],
                        floor={"high", "medium"})
    assert s03_ctx.accepted == [] and s03_ctx.section == ""


def test_land_attempt_two_keeps_both_prior_review_and_owner_accepts(tmp_path):
    plan = tmp_path / "plan"
    vs = plan / "_verify_state"
    vs.mkdir(parents=True)
    (tmp_path / "app.py").write_text("x = 1\n")
    (vs / "s01.accepted.json").write_text(json.dumps({"accepted": [
        {"file": "app.py", "contains": "canary exemption", "severity": "high",
         "reason": "Deliberate exemption"},
    ]}))
    first = L.context(str(plan), "land.high.codex", str(tmp_path), ["app.py"])
    L.record(first, [])
    (tmp_path / "app.py").write_text("x = 2\n")
    second = L.context(str(plan), "land.high.codex", str(tmp_path), ["app.py"])
    assert second.attempt == 2
    assert "===PRIOR REVIEW (attempt 1)" in second.section
    assert "===OWNER-ACCEPTED DECISIONS" in second.section
    assert "Deliberate exemption" in second.section
