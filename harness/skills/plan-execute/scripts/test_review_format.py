"""One format correction for failed adversarial reviews, never a hand-pass."""

from __future__ import annotations

from argparse import Namespace
import json
from pathlib import Path

import auto_policy as ap
import pytest
import run_state_io as rsi
from test_auto_accept_open import ADV_GATE, ARGS, _adv_ledger_file, _events, _plan, vfy
from test_verify import SESS, _begin_doing, _status, _verify_sess, make_plan, write_closeout

GATE = "gate:adversarial-review"


def test_format_correction_refuses_changed_sources(tmp_path):
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "failure.md"
    report.write_text("HIGH: wrong count")
    assert vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)["format_retry"]
    (tmp_path / "proj" / "changed.py").write_text("value = 1")
    assert vfy.verify_begin(plan, "s01", resume=True, dry_run=True, args=ARGS)["action"] == "error"
    result = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert result["action"] == "error" and not _events(plan, "verify_rework")


def test_repair_failed_review_format_before_charging_code_rework(tmp_path: Path) -> None:
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "failure.md"
    report.write_text("# Round 4 review\nHigh: incorrect count in src/parser.py:7")
    retry = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert retry["action"] == "invoke-skill" and retry["format_retry"] is True
    assert retry["gate"] == GATE and retry["skill"] == "adversarial-review"
    assert not _events(plan, "verify_rework") and not _adv_ledger_file(plan).exists()
    assert vfy.verify_begin(plan, "s01", resume=True, dry_run=True, args=ARGS) == retry
    resume = vfy.verify_begin(plan, "s01", resume=True, args=ARGS)
    assert resume["format_retry"] and resume["source_sha256"] == retry["source_sha256"]
    assert vfy.verify_status(plan, "s01")["state"]["rework_count"] == 0
    corrected = {"findings": [{"fid": "f1", "severity": "high", "summary": "incorrect count",
                                "file": "src/parser.py", "line": 7}]}
    report.write_text(json.dumps(corrected))
    decision = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert decision["action"] == "rework", decision
    assert vfy.verify_status(plan, "s01")["state"]["rework_count"] == 1
    assert len(_events(plan, "verify_format_retry")) == 1
    assert json.loads(_adv_ledger_file(plan).read_text().splitlines()[0])["severity"] == "high"


def test_bad_correction_cannot_become_a_pass_or_trigger_another_retry(tmp_path: Path) -> None:
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "failure.md"
    report.write_text("HIGH: wrong count")
    assert vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)["format_retry"]
    report.write_text('{"verdict":"APPROVE","findings":[]}')
    assert vfy.verify_record(plan, "s01", GATE, "done", str(report), args=ARGS)["action"] == "error"
    result = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert result["action"] == "halted" and result["recovery"]["kind"] == "review_format_exhausted"
    assert vfy.verify_status(plan, "s01")["state"]["rework_count"] == 0
    assert len(_events(plan, "verify_format_retry")) == 1
    assert not _events(plan, "verify_rework") and not _adv_ledger_file(plan).exists()
    resume = vfy.verify_begin(plan, "s01", resume=True, args=ARGS)
    assert not resume.get("format_retry"), resume


def test_malformed_report_with_a_protected_failure_gets_no_retry(tmp_path: Path) -> None:
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "failure.md"
    report.write_text("gitleaks failed: secret detected")
    result = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert result["action"] == "halted" and "safety rail" in result["reason"]
    assert not _events(plan, "verify_format_retry")


def test_format_correction_respects_an_explicit_zero_limit(tmp_path: Path) -> None:
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    args = Namespace(auto=True, auto_max_rework=0)
    vfy.verify_begin(plan, "s01", args=args)
    report = tmp_path / "failure.md"
    report.write_text("HIGH: wrong count")
    result = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=args)
    assert result["action"] == "halted" and "max_rework" in result["reason"]
    assert not _events(plan, "verify_format_retry")


def test_format_correction_refuses_a_replaced_closeout(tmp_path: Path) -> None:
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "failure.md"
    report.write_text("HIGH: wrong count")
    assert vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)["format_retry"]
    write_closeout(plan, "s01", checkpoint="new work")
    assert vfy.verify_begin(plan, "s01", resume=True, dry_run=True, args=ARGS)["action"] == "error"
    assert vfy.verify_begin(plan, "s01", resume=True, args=ARGS)["action"] == "error"
    result = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert result["action"] == "error" and "same failed review" in result["message"]
    assert not _events(plan, "verify_rework") and not _adv_ledger_file(plan).exists()


def test_safety_failure_during_correction_cannot_resume_a_retry(tmp_path: Path) -> None:
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "failure.md"
    report.write_text("HIGH: wrong count")
    assert vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)["format_retry"]
    report.write_text("gitleaks failed: secret detected")
    result = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert result["action"] == "halted" and "safety rail" in result["reason"]
    assert not vfy.verify_begin(plan, "s01", resume=True, dry_run=True, args=ARGS).get("format_retry")


def test_unreadable_correction_blocks_only_this_session(tmp_path: Path) -> None:
    import subprocess
    first = _verify_sess(list(ADV_GATE))
    sibling = {**SESS, "id": "s02", "items": ["it-2"]}
    plan = make_plan(tmp_path, [first, sibling], gates=ADV_GATE)
    subprocess.run(["git", "init", "-q", str(tmp_path / "proj")], check=True)
    ap.set_auto_mode(plan, True)
    write_closeout(plan, "s01")
    _begin_doing(plan, "s01")
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "failure.md"
    report.write_text("HIGH: wrong count")
    assert vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)["format_retry"]
    result = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert result["action"] == "blocked" and _status(plan, "s01") == "BLOCKED"
    assert not rsi.is_halted(plan) and result["recovery"]["next"] == "continue_independent"
    assert result["recovery"]["owner_required"] is False
    assert ap.get_auto_action_counts(plan, "s01")["session_auto_actions"] == 0


@pytest.mark.parametrize("body", [
    '{"findings":[],"unresolved_owner_call":"approve releasing data"}',
    '{"findings":[{"conflicts":["unresolved disagreement"]}]}',
    "### Owner calls\n\n- Approve releasing data.\n",
])
def test_unresolved_owner_call_cannot_disappear_in_a_format_retry(tmp_path: Path, body: str) -> None:
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "failure.md"
    report.write_text(body)
    result = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert result["action"] == "halted" and result["recovery"]["owner_required"]
    assert not _events(plan, "verify_format_retry") and not _events(plan, "verify_rework")


def test_empty_owner_section_does_not_make_a_technical_failure_an_owner_call(tmp_path: Path) -> None:
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "failure.md"
    report.write_text("Owner calls: None.\nHIGH: wrong count")
    result = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert result.get("format_retry"), result


@pytest.mark.parametrize("verdict", ["REJECT", "REJECTED", "reject", "rejected"])
def test_reject_verdict_parses_findings_without_format_retry(tmp_path: Path, verdict: str) -> None:
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    report = tmp_path / "reject.json"
    report.write_text(json.dumps({
        "verdict": verdict,
        "findings": [{
            "fid": "f1", "severity": "high", "summary": "missing null check",
            "file": "src/parser.py", "line": 12,
        }],
    }))
    decision = vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    assert decision["action"] == "rework" and not decision.get("format_retry"), decision
    assert not _events(plan, "verify_format_retry")
    assert json.loads(_adv_ledger_file(plan).read_text().splitlines()[0])["severity"] == "high"


def test_reject_verdict_with_empty_findings_still_refuses_clean_parse() -> None:
    import adversarial_parser as parser

    assert parser.parse_adversarial_result_detailed('{"verdict": "REJECT", "findings": []}') is None


def test_resolved_that_names_no_known_id_is_refused(tmp_path: Path) -> None:
    """A title (or a typo) in `resolved` was ignored without a word; the finding stayed open and halted the run."""
    import llm_review_ledger as lrl
    plan = _plan(tmp_path, ADV_GATE, rule=None)
    vfy.verify_begin(plan, "s01", args=ARGS)
    high = {"fid": "h1", "file": "src/parser.py", "line": 7, "severity": "high", "summary": "race in flush"}
    report = tmp_path / "result.json"
    report.write_text(json.dumps({"findings": [high]}))
    vfy.verify_record(plan, "s01", GATE, "failed", str(report), args=ARGS)
    write_closeout(plan, "s01")
    vfy.verify_begin(plan, "s01", args=ARGS)
    before = lrl.load(plan, "s01.adversarial.skill")

    report.write_text(json.dumps({"findings": [], "resolved": ["race in flush"]}))
    for status in ("failed", "done"):
        res = vfy.verify_record(plan, "s01", GATE, status, str(report), args=ARGS)
        assert res["action"] == "error" and "race in flush" in res["message"] and "h1" in res["message"], res
    assert lrl.load(plan, "s01.adversarial.skill") == before

    report.write_text(json.dumps({"verdict": "APPROVE", "findings": [], "resolved": ["h1"]}))
    res = vfy.verify_record(plan, "s01", GATE, "done", str(report), args=ARGS)
    assert res["action"] != "error", res
    assert lrl.latest_by_id(lrl.load(plan, "s01.adversarial.skill"))["h1"]["status"] == "fixed"
