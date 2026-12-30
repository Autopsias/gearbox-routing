"""Negative and integrity tests for `adversarial_ledger.py` & `adversarial_parser.py` (RV-01)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_auto_accept_open import (
    ADV_GATE,
    ARGS,
    RULE,
    _adv_ledger_file,
    _claude_doc,
    _codex_doc,
    _decisions,
    _drive_adv,
    _followups,
    _plan,
    vfy,
    write_closeout,
)


_C_HDR = "## DUAL-MODEL ADVERSARIAL REVIEW\n\n"
_C_APP = "### Verdict: APPROVE\n### Consensus Findings\nNone.\n"
_C_MED = "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\nScope: src/parser.py:7\n"
_X_MED = "### [material] off by one\n- **Location:** src/parser.py:7\n"
_X_HANDOFF = "## Findings\n\n" + _X_MED + "- **Evidence:** off by one\n\n## Claude Handoff\n"


def _consolidated_plan(tmp_path: Path, name: str) -> Path:
    plan_dir = _plan(tmp_path / name, ADV_GATE, rule=None)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    st = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    st["consolidation_done"] = True
    (plan_dir / "_verify_state" / "s01.json").write_text(json.dumps(st))
    return plan_dir


def test_adversarial_done_refuses_unverified_or_contradictory_pass(tmp_path: Path) -> None:
    """status=='done' cannot pass or erase open HIGH findings without a valid, clean adversarial result."""
    import llm_review_ledger as lrl
    plan_dir = _plan(tmp_path / "done_guard", ADV_GATE, rule=None)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    high_doc = _claude_doc(
        "### Consensus Findings\n\n**[HIGH] -- race in flush** (Codex + Claude, confidence: 0.90)\n"
        "FID: h1\nScope: src/parser.py:7\nEvidence: unsynchronized write\n"
    )
    rf_high = plan_dir / "_adv_high.md"
    rf_high.write_text(high_doc)
    r1 = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "failed", result_file=str(rf_high), args=ARGS)
    assert r1["action"] == "rework", r1
    write_closeout(plan_dir, "s01")
    vfy.verify_begin(plan_dir, "s01", args=ARGS)

    err_missing = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "done", result_file=None, args=ARGS)
    assert err_missing["action"] == "error", err_missing
    assert lrl.latest_by_id(lrl.load(plan_dir, "s01.adversarial.skill"))["h1"]["status"] == "open"

    rf_bad = plan_dir / "_adv_bad.md"
    rf_bad.write_text("looks fine to me")
    err_bad = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "done", result_file=str(rf_bad), args=ARGS)
    assert err_bad["action"] == "error", err_bad
    assert lrl.latest_by_id(lrl.load(plan_dir, "s01.adversarial.skill"))["h1"]["status"] == "open"

    err_high = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "done", result_file=str(rf_high), args=ARGS)
    assert err_high["action"] == "error", err_high
    assert lrl.latest_by_id(lrl.load(plan_dir, "s01.adversarial.skill"))["h1"]["status"] == "open"

    for name, body in (
        ("empty_array", "[]"),
        ("empty_obj", '{"findings": []}'),
        ("contradictory_md_json", '### Verdict: NEEDS ATTENTION\n\n```json\n{"findings": []}\n```\n'),
        ("contradictory_json_verdict", '{"verdict": "NEEDS ATTENTION", "findings": []}'),
        ("contradictory_md_verdicts_needs_then_approve", (
            "## DUAL-MODEL ADVERSARIAL REVIEW\n\n### Verdict: NEEDS ATTENTION\n"
            "### Verdict: APPROVE\n### Consensus Findings\nNone.\n"
        )),
        ("contradictory_md_verdicts_bold_and_heading", (
            "## DUAL-MODEL ADVERSARIAL REVIEW\n\n**Verdict:** NEEDS ATTENTION\n"
            "### Verdict: APPROVE\n### Consensus Findings\nNone.\n"
        )),
        ("contradictory_md_verdicts_multiline_heading", (
            "## DUAL-MODEL ADVERSARIAL REVIEW\n\n### Verdict\nNEEDS ATTENTION\n\n"
            "### Verdict: APPROVE\n### Consensus Findings\nNone.\n"
        )),
        ("contradictory_codex_verdict_and_no_material", (
            "### Verdict: NEEDS ATTENTION\n\n## Findings\nNo material findings.\n"
        )),
        ("md_approve_with_unfenced_owner_calls", (
            "## DUAL-MODEL ADVERSARIAL REVIEW\n\n### Verdict: APPROVE\n"
            '### Consensus Findings\nNone.\n\n{"owner_calls": ["confirm release"]}\n'
        )),
        ("plain_verdict_multiline_needs_then_approve", _C_HDR + "Verdict:\nNEEDS ATTENTION\n\n" + _C_APP),
        ("bold_verdict_multiline_needs_then_approve", _C_HDR + "**Verdict:**\nNEEDS ATTENTION\n\n" + _C_APP),
        ("bullet_verdict_multiline_needs_then_approve", _C_HDR + "- **Verdict:**\n  NEEDS ATTENTION\n\n" + _C_APP),
        ("blockquoted_verdict_multiline_needs_then_approve", _C_HDR + "> Verdict:\n> NEEDS ATTENTION\n\n" + _C_APP),
        ("dash_verdict_needs_then_approve", _C_HDR + "Verdict - NEEDS ATTENTION\n\n" + _C_APP),
        ("overall_verdict_needs_then_approve", _C_HDR + "Overall verdict: NEEDS ATTENTION\n\n" + _C_APP),
        ("verdict_multiline_two_values_needs_and_approve", _C_HDR + "Verdict:\nNEEDS ATTENTION\nAPPROVE\n\n### Consensus Findings\nNone.\n"),
        ("bare_needs_attention_then_approve", _C_HDR + "NEEDS ATTENTION\n\n" + _C_APP),
        ("fenced_handoff_verdict_needs_vs_approve", _C_HDR + _C_APP + "\n## Claude Handoff\n```text\nVerdict:\nNEEDS ATTENTION\n```\n"),
        ("fenced_handoff_multiline_verdict_needs_vs_no_material", "## Findings\nNo material findings.\n\n## Claude Handoff\n```text\nVerdict:\nNEEDS ATTENTION\n```\n"),
        ("empty_verdict_label_before_heading", _C_HDR + "Verdict:\n" + _C_APP),
        ("fenced_json_empty_with_multiline_plain_verdict_needs", 'Verdict:\nNEEDS ATTENTION\n\n```json\n{"findings": []}\n```\n'),
        ("bare_approve_without_verdict_label", _C_HDR + "APPROVE\n\n### Consensus Findings\nNone.\n"),
        ("codex_no_material_with_action_required", "## Findings\nNo material findings.\n\n## Claude Handoff\n```text\nVerdict: ACTION REQUIRED\n```\n"),
        ("approve_yaml_handoff_severity_high", _C_HDR + _C_APP + "\n## Claude Handoff\n```yaml\nSeverity: HIGH\nLocation: src/a.py:9\nSummary: race\n```\n"),
        ("codex_clean_handoff_severity_medium", "## Findings\nNo material findings.\n\n## Claude Handoff\n```text\nVerdict: no material findings\nSeverity: medium\nLocation: src/a.py:9\n```\n"),
    ):
        rf_c = plan_dir / f"_adv_{name}.md"
        rf_c.write_text(body)
        err_c = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "done", result_file=str(rf_c), args=ARGS)
        assert err_c["action"] == "error", (name, err_c)
        assert lrl.latest_by_id(lrl.load(plan_dir, "s01.adversarial.skill"))["h1"]["status"] == "open", name

    rf_ok = plan_dir / "_adv_ok.md"
    rf_ok.write_text(
        "## DUAL-MODEL ADVERSARIAL REVIEW\n\n### Verdict: APPROVE\n"
        "Blocking rule: default: severity >= HIGH, confidence >= 0.6\n\n### Consensus Findings\nNone.\n"
    )
    ok = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "done", result_file=str(rf_ok), args=ARGS)
    assert ok["action"] == "passed", ok
    assert lrl.latest_by_id(lrl.load(plan_dir, "s01.adversarial.skill"))["h1"]["status"] == "fixed"


@pytest.mark.parametrize("case,clean_doc", [
    ("claude_multiline_approve", (
        "## DUAL-MODEL ADVERSARIAL REVIEW\n\nVerdict:\nAPPROVE\n\n### Consensus Findings\nNone.\n"
    )),
    ("codex_no_material_with_handoff", (
        "## Findings\nNo material findings.\n\n## Open Questions\nNone.\n\n"
        "## Claude Handoff\n```text\nVerdict: no material findings\n"
        "Actionable findings: None.\nOwner-gated open questions: None.\n"
        "Requested next action: None.\n```\n"
    )),
])
def test_adversarial_done_accepts_clean_multiline_and_codex_handoff(tmp_path: Path, case: str, clean_doc: str) -> None:
    """Clean multiline APPROVE and clean Codex handoff passes resolve a prior open HIGH."""
    import llm_review_ledger as lrl
    plan_dir = _plan(tmp_path / case, ADV_GATE, rule=None)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    rf_high = plan_dir / "_adv_high.md"
    rf_high.write_text(_claude_doc(
        "### Consensus Findings\n\n**[HIGH] -- race** (Codex + Claude, confidence: 0.90)\nFID: h1\nScope: src/a.py:7\n"
    ))
    assert vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "failed", result_file=str(rf_high), args=ARGS)["action"] == "rework"
    write_closeout(plan_dir, "s01")
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    rf_clean = plan_dir / "_adv_clean.md"
    rf_clean.write_text(clean_doc)
    ok = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "done", result_file=str(rf_clean), args=ARGS)
    assert ok["action"] == "passed", (case, ok)
    assert lrl.latest_by_id(lrl.load(plan_dir, "s01.adversarial.skill"))["h1"]["status"] == "fixed"


def test_adversarial_cross_round_restricted_path_move_halts(tmp_path: Path) -> None:
    """A finding ID that touched a restricted file in round 1 cannot bypass policy by moving to src/a.py."""
    plan_dir = _plan(tmp_path / "path_move", ADV_GATE, rule=None)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    st = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    st["consolidation_done"] = True
    (plan_dir / "_verify_state" / "s01.json").write_text(json.dumps(st))
    r1 = json.dumps({"findings": [{"fid": "m1", "file": "settings.json", "line": 2, "severity": "medium", "summary": "config drift"}]})
    r2 = json.dumps({"findings": [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "config drift"}]})
    res = _drive_adv(plan_dir, [r1, r2, r2])
    assert res["action"] == "halted" and "restricted or unreadable path" in res["reason"], res
    assert not _decisions(plan_dir, "breaker_accept_open")


def test_adversarial_damaged_high_row_in_ledger_halts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Corrupting a HIGH row in the NDJSON ledger fails the integrity check even with a matching surface row."""
    import adversarial_ledger as advl
    plan_dir = _plan(tmp_path / "damaged_row", ADV_GATE, rule=None)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    st = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    st["consolidation_done"] = True
    (plan_dir / "_verify_state" / "s01.json").write_text(json.dumps(st))
    payload = json.dumps({"findings": [
        {"fid": "h1", "file": "src/parser.py", "line": 3, "severity": "high", "summary": "race condition"},
        {"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "row off by one"},
    ]})
    orig_append = advl._append_attempt
    def corrupt_high(path: Path, rows: list[dict], attempt: int, sha: str, rule_text: str) -> None:
        orig_append(path, rows, attempt, sha, rule_text)
        lines = path.read_text().splitlines()
        damaged = [("{CORRUPT" if '"fid": "h1"' in ln else ln) for ln in lines]
        path.write_text("\n".join(damaged) + "\n")

    with monkeypatch.context() as mp:
        mp.setattr(advl, "_append_attempt", corrupt_high)
        res = _drive_adv(plan_dir, [payload, payload, payload])
    assert res["action"] == "halted" and "wrote no complete ledger attempt" in res["reason"], res
    assert not _decisions(plan_dir, "breaker_accept_open")


def test_adversarial_raw_credential_redacted_and_halts(tmp_path: Path) -> None:
    """Raw credentials in reviewer output are redacted before persistence and halt auto-accept."""
    secret = "ghp_" + "1234567890abcdef" * 2 + "1234"
    plan_dir = _plan(tmp_path / "cred_redact", ADV_GATE, rule=None)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    st = json.loads((plan_dir / "_verify_state" / "s01.json").read_text())
    st["consolidation_done"] = True
    (plan_dir / "_verify_state" / "s01.json").write_text(json.dumps(st))
    payload = _claude_doc(
        "### Consensus Findings\n\n"
        f"**[MEDIUM] -- logged {secret} in debug output** (Codex + Claude, confidence: 0.80)\n"
        f"FID: m1\nScope: src/parser.py:7\nEvidence: printed {secret} to stderr\n"
    )
    res = _drive_adv(plan_dir, [payload, payload, payload])
    assert res["action"] == "halted" and "security/secret/egress/auth" in res["reason"], res
    assert not _decisions(plan_dir, "breaker_accept_open") and not _followups(tmp_path)
    for persisted in (_adv_ledger_file(plan_dir), plan_dir / "_verify_state" / "s01.json", plan_dir / "_closeouts" / "s01.json"):
        assert persisted.exists()
        assert secret not in persisted.read_text(), f"raw credential leaked into {persisted}"


def test_adversarial_followup_finding_enforces_historical_severity_and_restricted_paths(tmp_path: Path) -> None:
    """Follow-up findings stay open for auto_policy evaluation: historical HIGH and restricted paths halt."""
    p_hist = _consolidated_plan(tmp_path, "followup_hist_high")
    r1 = _claude_doc(
        "### Consensus Findings\n\n**[HIGH] -- race in flush** (Codex + Claude, confidence: 0.90)\n"
        "FID: h1\nScope: src/parser.py:7\nEvidence: unsynchronized write\n"
    )
    r2 = _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- row count off by one** (Codex + Claude, confidence: 0.80)\n"
        "FID: m1\nScope: src/parser.py:12\nEvidence: off by one\n",
        extra="\n### Follow-up list (non-blocking)\n"
              "**[LOW] -- race in flush** (Claude, confidence: 0.70)\n"
              "FID: h1\nScope: src/parser.py:7\nEvidence: downgraded\n",
    )
    res_hist = _drive_adv(p_hist, [r1, r2, r2])
    assert res_hist["action"] == "halted" and "severity 'high'" in res_hist["reason"], res_hist
    assert not _decisions(p_hist, "breaker_accept_open")

    p_rest = _consolidated_plan(tmp_path, "followup_restricted")
    doc_rest = _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- row count off by one** (Codex + Claude, confidence: 0.80)\n"
        "FID: m1\nScope: src/parser.py:12\nEvidence: off by one\n",
        extra="\n### Follow-up list (non-blocking)\n"
              "**[LOW] -- setting format** (Claude, confidence: 0.70)\n"
              "FID: f1\nScope: settings.json:4\nEvidence: formatting\n",
    )
    res_rest = _drive_adv(p_rest, [doc_rest, doc_rest, doc_rest])
    assert res_rest["action"] == "halted" and "restricted or unreadable path" in res_rest["reason"], res_rest
    assert not _decisions(p_rest, "breaker_accept_open")


_BYPASS_CASES = [
    ("json_severity_vs_impact_conflict", json.dumps({"findings": [
        {"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "impact": "blocking", "summary": "off by one"},
    ]}), "wrote no complete ledger attempt"),
    ("json_summary_vs_title_conflict", json.dumps({"findings": [
        {"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "harmless", "title": "leaks api_key"},
    ]}), "wrote no complete ledger attempt"),
    ("json_status_vs_prior_conflict", json.dumps({"findings": [
        {"fid": "m1", "file": "src/a.py", "line": 7, "status": "open", "prior": "fixed", "severity": "medium", "summary": "off by one"},
    ]}), "wrote no complete ledger attempt"),
    ("json_duplicate_key_severity", (
        '{"findings":[{"fid":"m1","file":"src/a.py","line":7,"severity":"high","severity":"medium","summary":"race"}]}'
    ), "wrote no complete ledger attempt"),
    ("location_trailing_paren_restricted", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- config drift** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7 (also settings.json)\nEvidence: drift\n"
    ), "wrote no complete ledger attempt"),
    ("location_bad_double_colon", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- config drift** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py::also touches settings.json\nEvidence: drift\n"
    ), "wrote no complete ledger attempt"),
    ("location_codex_bullet_continuation_restricted", _codex_doc(
        "### [material] config drift\n"
        "- **Location:**\n  - src/parser.py:7\n  - settings.json:1\n"
        "- **Evidence:** mismatch\n"
    ), "restricted or unreadable path"),
    ("location_codex_wrapped_continuation_restricted", _codex_doc(
        "### [material] config drift\n"
        "- **Location:** src/parser.py:7\n  settings.json:1\n"
        "- **Evidence:** mismatch\n"
    ), "restricted or unreadable path"),
    ("location_claude_comma_continuation_restricted", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- config drift** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7,\n  settings.json:1\nEvidence: mismatch\n"
    ), "restricted or unreadable path"),
    ("nested_heading_in_conflicts", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra="\n### Conflicts\n#### Disagreement on auth\nCodex says block; Claude says warn.\n",
    ), "wrote no complete ledger attempt"),
    ("nested_heading_in_owner_calls", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra="\n### Owner calls\n#### Retry cap\nConfirm whether cap rises.\n",
    ), "wrote no complete ledger attempt"),
    ("single_hyphen_bold_high_heading", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\n\n**HIGH - lost update**\nScope: src/parser.py:9\n"
    ), "wrote no complete ledger attempt"),
    ("single_hyphen_plain_high_heading", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\n\nHIGH - lost update\nScope: src/parser.py:9\n"
    ), "wrote no complete ledger attempt"),
    ("unclosed_json_fence_hiding_high", (
        "```json\n" + json.dumps([{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]) + "\n```\n\n"
        "```json\n" + json.dumps([{"fid": "h1", "file": "src/a.py", "line": 2, "severity": "high", "summary": "race"}]) + "\n"
    ), "wrote no complete ledger attempt"),
    ("unclosed_markdown_fence", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n```text\n### Conflicts\nCodex disagrees\n"
    ), "wrote no complete ledger attempt"),
    ("wrapped_blocking_rule_condition_2_security", (
        "## DUAL-MODEL ADVERSARIAL REVIEW\n\n### Verdict: NEEDS ATTENTION\n"
        "Blocking rule: 1. The parser drops a row.\n2. Any security or credential leak.\n\n"
        "### Consensus Findings\n\n**[MEDIUM] -- log line issue** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nRule: 2\nEvidence: writes line\n"
    ), "condition 2, which names a Rails 1-4 subject"),
    ("wrapped_blocking_rule_condition_1_continuation_security", (
        "## DUAL-MODEL ADVERSARIAL REVIEW\n\n### Verdict: NEEDS ATTENTION\n"
        "Blocking rule: 1. The parser drops a row or\n  leaks an auth header.\n\n"
        "### Consensus Findings\n\n**[MEDIUM] -- log line issue** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nRule: 1\nEvidence: writes line\n"
    ), "condition 1, which names a Rails 1-4 subject"),
    ("fenced_json_followed_by_single_hyphen_high_heading", (
        "```json\n" + json.dumps([{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]) + "\n```\n\n"
        "### HIGH - lost update\nScope: src/a.py:9\n"
    ), "wrote no complete ledger attempt"),
    ("inline_conflicts_heading", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra="\n### Conflicts: unresolved race\n",
    ), "wrote no complete ledger attempt"),
    ("inline_owner_calls_heading", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra="\n### Owner calls: confirm release\n",
    ), "wrote no complete ledger attempt"),
    ("bold_formatted_conflicts_heading", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra="\n### **Conflicts**\nCodex says block; Claude says warn.\n",
    ), "wrote no complete ledger attempt"),
    ("malformed_json_fence_after_valid_markdown", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra="\n```json\n{not valid json\n```\n",
    ), "wrote no complete ledger attempt"),
    ("duplicate_key_json_fence_after_valid_markdown", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra='\n```json\n{"findings":[{"fid":"h1","file":"src/a.py","severity":"high","severity":"medium","summary":"race"}]}\n```\n',
    ), "wrote no complete ledger attempt"),
    ("blank_line_indented_location_restricted", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- config drift** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/a.py:7\n\n  - settings.json:9\nEvidence: drift\n"
    ), "restricted or unreadable path"),
    ("fenced_json_overrides_outer_security_rule", (
        "Blocking rule: 1. Any security or credential leak.\n\n"
        "```json\n" + json.dumps({
            "rule": "1. Harmless formatting nit.",
            "findings": [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit", "rule": "1"}],
        }) + "\n```\n"
    ), "wrote no complete ledger attempt"),
    ("fenced_json_clears_outer_security_rule", (
        "Blocking rule: 1. Any security or credential leak.\n\n"
        "```json\n" + json.dumps({
            "blocking_rule": "none",
            "findings": [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}],
        }) + "\n```\n"
    ), "wrote no complete ledger attempt"),
    ("second_json_obj_hides_high", (
        "```json\n" + json.dumps([{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]) + "\n```\n\n"
        "```json\n" + json.dumps({"fid": "h1", "file": "src/a.py", "line": 2, "severity": "high", "summary": "race"}) + "\n```\n"
    ), "wrote no complete ledger attempt"),
    ("md_with_separate_json_owner_calls", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra='\n```json\n{"owner_calls": ["approve waiver"]}\n```\n',
    ), "wrote no complete ledger attempt"),
    ("md_with_separate_json_high_finding", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra='\n```json\n{"file": "src/parser.py", "severity": "high", "summary": "race"}\n```\n',
    ), "wrote no complete ledger attempt"),
    ("json_array_inside_owner_calls", (
        "### Owner calls\n```json\n"
        + json.dumps([{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]) + "\n```\n"
    ), "wrote no complete ledger attempt"),
    ("json_array_inside_conflicts", (
        "### Conflicts\n```json\n"
        + json.dumps([{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]) + "\n```\n"
    ), "wrote no complete ledger attempt"),
    ("md_parenthetical_and_reported_high", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex: HIGH, Claude: MEDIUM, confidence: 0.90)\n"
        "Scope: src/parser.py:7\nReported severity: HIGH\nEvidence: off by one\n"
    ), "severity 'high'"),
    ("md_parenthetical_high_only", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex: HIGH, Claude: MEDIUM, confidence: 0.90)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n"
    ), "severity 'high'"),
    ("md_contradictory_reported_grade", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex: HIGH, Claude: MEDIUM, confidence: 0.90)\n"
        "Scope: src/parser.py:7\nReported severity: MEDIUM\nEvidence: off by one\n"
    ), "wrote no complete ledger attempt"),
    ("md_ambiguous_parenthetical_grade", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex: MAYBE, Claude: MEDIUM, confidence: 0.90)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n"
    ), "wrote no complete ledger attempt"),
    ("compact_plus_location_restricted", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- config drift** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/a.py:7+settings.json:9\nEvidence: drift\n"
    ), "restricted or unreadable path"),
    ("residual_colon_location", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- config drift** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/a.py:7:settings.json:9\nEvidence: drift\n"
    ), "wrote no complete ledger attempt"),
    ("underscore_security_tag_data_egress", json.dumps({"findings": [
        {"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit", "tags": ["data_egress"]},
    ]}), "security/secret/egress/auth"),
    ("underscore_security_category_network_egress", json.dumps({"findings": [
        {"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit", "category": "network_egress"},
    ]}), "security/secret/egress/auth"),
    ("underscore_security_rule_condition", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- row issue** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/a.py:7\nRule: 1\nEvidence: row issue\n",
        rule="1. Any data_egress path.",
    ), "condition 1, which names a Rails 1-4 subject"),
    ("duplicate_rule_number_markdown", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- row issue** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/a.py:7\nRule: 1\nEvidence: row issue\n",
        rule="1. Any credential leak. 1. Row mismatch.",
    ), "wrote no complete ledger attempt"),
    ("duplicate_rule_number_json", json.dumps({
        "rule": "1. Any credential leak. 1. Row mismatch.",
        "findings": [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit", "rule": "1"}],
    }), "wrote no complete ledger attempt"),
    ("md_with_unfenced_json_high_finding", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra='\n{"file": "src/parser.py", "severity": "high", "summary": "race"}\n',
    ), "wrote no complete ledger attempt"),
    ("md_with_unfenced_json_owner_calls", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: off by one\n",
        extra='\n{"owner_calls": ["approve waiver"]}\n',
    ), "wrote no complete ledger attempt"),
    ("codex_with_unfenced_multiline_json_high_array", _codex_doc(
        "### [material] off by one\n- **Location:** src/parser.py:7\n- **Evidence:** off by one\n",
        extra='\n[\n  {"file": "src/parser.py", "severity": "high", "summary": "race"}\n]\n',
    ), "wrote no complete ledger attempt"),
    ("fenced_json_with_unfenced_owner_calls", (
        "```json\n" + json.dumps([{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]) + "\n```\n\n"
        '{"owner_calls": ["confirm release"]}\n'
    ), "wrote no complete ledger attempt"),
    ("codex_handoff_text_fence_embedded_json_owner_calls", (
        "## Findings\n\n### [material] off by one\n- **Location:** src/parser.py:7\n- **Evidence:** off by one\n\n"
        '## Claude Handoff\n```text\nVerdict: material findings\n{"owner_calls": ["confirm"]}\n```\n'
    ), "wrote no complete ledger attempt"),
    ("md_with_unfenced_duplicate_key_json", _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
        "Scope: src/parser.py:7\nEvidence: sample {\"count\": 1, \"count\": 2}\n",
    ), "wrote no complete ledger attempt"),
    ("json_finding_level_owner_calls", json.dumps({"findings": [
        {"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit", "owner_calls": ["confirm release"]},
    ]}), "wrote no complete ledger attempt"),
    ("json_finding_level_conflicts", json.dumps({"findings": [
        {"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit", "conflicts": ["Codex says block"]},
    ]}), "wrote no complete ledger attempt"),
    ("json_array_finding_nested_owner_calls", json.dumps([
        {"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit", "meta": {"owner_calls": ["confirm"]}},
    ]), "wrote no complete ledger attempt"),
    ("md_finding_level_owner_calls_field", _codex_doc(
        "### [material] off by one\n- **Location:** src/parser.py:7\n"
        "- **Owner calls:** confirm release\n- **Evidence:** off by one\n"
    ), "wrote no complete ledger attempt"),
    ("md_finding_level_conflicts_field", _codex_doc(
        "### [material] off by one\n- **Location:** src/parser.py:7\n"
        "- **Conflicts:** Codex says block; Claude says warn\n- **Evidence:** off by one\n"
    ), "wrote no complete ledger attempt"),
    ("jsonl_fence_high_and_owner_call_claude", _claude_doc(_C_MED + 'Evidence:\n```jsonl\n{"file": "src/parser.py", "severity": "high", "summary": "race"}\n{"owner_calls": ["confirm"]}\n```\n'), "wrote no complete ledger attempt"),
    ("jsonl_fence_high_and_owner_call_codex", _codex_doc(_X_MED + '- **Evidence:**\n```jsonl\n{"count": 1}\n{"file": "src/parser.py", "severity": "high", "summary": "race"}\n```\n'), "wrote no complete ledger attempt"),
    ("ndjson_fence_owner_calls_inside_finding", _codex_doc(_X_MED + '- **Evidence:**\n```ndjson\n{"count": 1}\n{"owner_calls": ["confirm"]}\n```\n'), "wrote no complete ledger attempt"),
    ("unlabeled_fence_jsonl_high_inside_finding", _claude_doc(_C_MED + 'Evidence:\n```\n{"count": 1}\n{"severity": "high"}\n```\n'), "wrote no complete ledger attempt"),
    ("text_fence_jsonl_high_inside_finding", _claude_doc(_C_MED + 'Evidence:\n```text\n{"count": 1}\n{"severity": "high"}\n```\n'), "wrote no complete ledger attempt"),
    ("text_fence_invalid_prefix_then_high_inside_finding", _claude_doc(_C_MED + 'Evidence:\n```text\n{bad json}\n{"severity": "high"}\n```\n'), "wrote no complete ledger attempt"),
    ("json5_fence_trailing_comma_inside_finding", _claude_doc(_C_MED + 'Evidence:\n```json5\n{"severity": "high",}\n```\n'), "wrote no complete ledger attempt"),
    ("jsonl_fence_duplicate_key_inside_finding", _claude_doc(_C_MED + 'Evidence:\n```jsonl\n{"count": 1, "count": 2}\n```\n'), "wrote no complete ledger attempt"),
    ("json_fence_info_string_hides_high", _claude_doc(_C_MED + 'Evidence:\n```json {"severity": "high"}\n[1, 2]\n```\n'), "wrote no complete ledger attempt"),
    ("text_fence_findings_array_non_md_doc", '```text\n[{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]\n```\n', "wrote no complete ledger attempt"),
    ("plain_multiline_owner_calls_outside", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\nOwner calls:\nconfirm whether retry cap rises\n"), "wrote no complete ledger attempt"),
    ("bold_multiline_conflicts_blank_line", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\n**Conflicts:**\n\n- Codex says block; Claude says warn\n"), "wrote no complete ledger attempt"),
    ("underscore_owner_calls_inline", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\nowner_calls: confirm release\n"), "wrote no complete ledger attempt"),
    ("hyphen_owner_calls_multiline", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\nowner-calls:\n  - confirm release\n"), "wrote no complete ledger attempt"),
    ("blockquoted_multiline_owner_calls", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\n> **Owner calls:**\n> confirm release\n"), "wrote no complete ledger attempt"),
    ("standalone_bold_owner_calls_no_colon", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\n**Owner calls**\nconfirm release\n"), "wrote no complete ledger attempt"),
    ("fenced_handoff_inline_owner_calls", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls: confirm release\n```\n", "wrote no complete ledger attempt"),
    ("fenced_handoff_multiline_owner_calls", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls:\n- confirm release\n```\n", "wrote no complete ledger attempt"),
    ("fenced_handoff_owner_gated_open_questions", _X_HANDOFF + "```text\nVerdict: material findings\nOwner-gated open questions: confirm retry cap\n```\n", "wrote no complete ledger attempt"),
    ("fenced_handoff_conflicts_heading", _X_HANDOFF + "```text\n### Conflicts\nCodex disagrees\n```\n", "wrote no complete ledger attempt"),
    ("fenced_handoff_yaml_owner_calls", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\n```yaml\nowner_calls:\n  - confirm release\n```\n"), "wrote no complete ledger attempt"),
    ("fenced_handoff_owner_calls_none_then_item", _X_HANDOFF + "```text\nOwner calls: None.\n- actually confirm release\n```\n", "wrote no complete ledger attempt"),
    ("fenced_handoff_blocking_finding_hidden", _X_HANDOFF + "```text\nVerdict: material findings\n- [blocking] race in flush\n```\n", "wrote no complete ledger attempt"),
    ("fenced_handoff_action_required", _X_HANDOFF + "```text\nStatus: ACTION REQUIRED\n```\n", "wrote no complete ledger attempt"),
    ("fenced_json_with_handoff_text_owner_calls", '```json\n[{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]\n```\n\n```text\nOwner calls:\nconfirm release\n```\n', "wrote no complete ledger attempt"),
    ("json_array_under_plain_owner_calls_label", 'Owner calls:\n```json\n[{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]\n```\n', "wrote no complete ledger attempt"),
    ("md_finding_blank_line_after_owner_calls", _codex_doc(_X_MED + "- **Owner calls:**\n\n  confirm release\n- **Evidence:** off by one\n"), "wrote no complete ledger attempt"),
    ("md_finding_fenced_after_owner_calls", _codex_doc(_X_MED + "- **Owner calls:**\n```text\nconfirm release\n```\n- **Evidence:** off by one\n"), "wrote no complete ledger attempt"),
    ("blocking_verdict_with_only_material", _X_HANDOFF + "```text\nVerdict: blocking findings\n```\n", "wrote no complete ledger attempt"),
    ("json_blocking_verdict_with_only_medium", json.dumps({"verdict": "blocking findings", "findings": [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]}), "wrote no complete ledger attempt"),
    ("json_owner_gated_open_questions", json.dumps({"owner_gated_open_questions": ["confirm retry cap"], "findings": [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]}), "wrote no complete ledger attempt"),
    ("pipe_in_location_rejected", _claude_doc("### Consensus Findings\n\n**[MEDIUM] -- drift** (Codex + Claude, confidence: 0.80)\nScope: src/a.py:7|settings.json:9\n"), "wrote no complete ledger attempt"),
    ("reported_severity_underscore_claude", _claude_doc(_C_MED + "reported_severity: HIGH\nEvidence: off by one\n"), "severity 'high'"),
    ("bullet_structural_label_in_owner_calls", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\nOwner calls:\n- Scope: confirm release\n"), "wrote no complete ledger attempt"),
    ("parenthetical_owner_calls_no_colon", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\nOwner calls (confirm release)\n"), "wrote no complete ledger attempt"),
    ("parenthetical_owner_calls_with_none", _claude_doc(_C_MED + "Evidence: off by one\n", extra="\nOwner calls (confirm release): None.\n"), "wrote no complete ledger attempt"),
    ("json_singular_unresolved_conflict", json.dumps({"unresolved_conflict": "Codex disagrees", "findings": [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]}), "wrote no complete ledger attempt"),
    ("json_singular_unresolved_owner_call", json.dumps({"unresolved_owner_call": "confirm cap", "findings": [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]}), "wrote no complete ledger attempt"),
    ("json_singular_unresolved_disagreement", json.dumps({"unresolved_disagreement": "split verdict", "findings": [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]}), "wrote no complete ledger attempt"),
    ("empty_verdict_before_claude_high", "## Findings\n\n" + _X_MED + "- **Evidence:** off by one\n\nVerdict:\n**[HIGH] -- race in flush**\nScope: src/parser.py:9\n", "wrote no complete ledger attempt"),
    ("fenced_text_handoff_severity_high", _X_HANDOFF + "```text\nVerdict: material findings\nSeverity: HIGH\nLocation: src/a.py:9\nSummary: race\n```\n", "wrote no complete ledger attempt"),
    ("fenced_yaml_handoff_severity_high", _X_HANDOFF + "```yaml\nSeverity: HIGH\nLocation: src/a.py:9\nSummary: race\n```\n", "wrote no complete ledger attempt"),
]


def test_adversarial_bypass_classes_fail_closed(tmp_path: Path) -> None:
    for case, payload, why_substr in _BYPASS_CASES:
        case_root = tmp_path / case
        case_root.mkdir()
        plan_dir = _consolidated_plan(case_root, case)
        res = _drive_adv(plan_dir, [payload, payload, payload])
        assert res["action"] == "halted" and why_substr in res["reason"], (case, res)
        assert not _decisions(plan_dir, "breaker_accept_open") and not _followups(case_root), case


def test_adversarial_credential_in_fid_rule_and_blocking_rule_redacted_and_halts(tmp_path: Path) -> None:
    """Raw credentials in fid, row rule, and surface Blocking rule are redacted before disk write and halt."""
    secret = "ghp_" + "abcdef1234567890" * 2 + "9999"
    for case, payload, why_substr in (
        ("cred_in_fid", _claude_doc(
            "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
            f"FID: {secret}\nScope: src/parser.py:7\nEvidence: header row\n"
        ), "security/secret/egress/auth"),
        ("cred_in_row_rule", _claude_doc(
            "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
            f"FID: m1\nScope: src/parser.py:7\nRule: {secret}\nEvidence: header row\n",
            rule="1. parser drops a row",
        ), "security/secret/egress/auth"),
        ("cred_in_blocking_rule", _claude_doc(
            "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
            "FID: m1\nScope: src/parser.py:7\nRule: 1\nEvidence: header row\n",
            rule=f"1. parser checks {secret} output",
        ), "condition 1, which names a Rails 1-4 subject"),
    ):
        plan_dir = _consolidated_plan(tmp_path, case)
        res = _drive_adv(plan_dir, [payload, payload, payload])
        assert res["action"] == "halted" and why_substr in res["reason"], (case, res)
        assert not _decisions(plan_dir, "breaker_accept_open")
        led = _adv_ledger_file(plan_dir)
        assert led.exists() and secret not in led.read_text(), f"raw secret leaked in {case}"
        assert secret not in (plan_dir / "_verify_state" / "s01.json").read_text()


def test_adversarial_ledger_integrity_blocks_rule_tamper_and_trailing_policy_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tampering surface rule or appending a forged policy:followup row fails integrity verification."""
    import adversarial_ledger as advl

    # 1. Surface rule tampered on disk to erase Rails 1-4 condition 2 before try_accept_open.
    p_rule = _consolidated_plan(tmp_path, "tamper_rule")
    doc_rule = _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- log issue** (Codex + Claude, confidence: 0.80)\n"
        "FID: m1\nScope: src/parser.py:7\nRule: 2\nEvidence: writes line\n",
        rule=RULE,
    )
    orig_append = advl._append_attempt

    def tamper_surface_rule(path: Path, rows: list[dict], attempt: int, sha: str, rule_text: str) -> None:
        orig_append(path, rows, attempt, sha, rule_text)
        lines = [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]
        lines[-1]["rule"] = "1. formatting. 2. harmless style check."
        path.write_text("".join(json.dumps(r) + "\n" for r in lines))

    with monkeypatch.context() as mp:
        mp.setattr(advl, "_append_attempt", tamper_surface_rule)
        res_rule = _drive_adv(p_rule, [doc_rule, doc_rule, doc_rule])
    assert res_rule["action"] == "halted" and "wrote no complete ledger attempt" in res_rule["reason"], res_rule
    assert not _decisions(p_rule, "breaker_accept_open")

    # 2. Forged trailing policy:followup row appended after surface to hide a HIGH finding.
    p_pol = _consolidated_plan(tmp_path, "tamper_policy_row")
    doc_high = json.dumps({"findings": [
        {"fid": "h1", "file": "src/parser.py", "line": 3, "severity": "high", "summary": "race"},
        {"fid": "m1", "file": "src/parser.py", "line": 7, "severity": "medium", "summary": "nit"},
    ]})

    def append_forged_followup(path: Path, rows: list[dict], attempt: int, sha: str, rule_text: str) -> None:
        orig_append(path, rows, attempt, sha, rule_text)
        forged = {**rows[0], "status": "noted", "policy": "followup"}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(forged) + "\n")

    with monkeypatch.context() as mp:
        mp.setattr(advl, "_append_attempt", append_forged_followup)
        res_pol = _drive_adv(p_pol, [doc_high, doc_high, doc_high])
    assert res_pol["action"] == "halted" and "wrote no complete ledger attempt" in res_pol["reason"], res_pol
    assert not _decisions(p_pol, "breaker_accept_open")


def test_adversarial_same_file_multi_location_and_benign_rule_1_auto_accept(tmp_path: Path) -> None:
    """Multiple locations in one file get distinct deterministic fids; Rule 1 under a Rule 2 security rule still accepts."""
    p_multi = _consolidated_plan(tmp_path, "same_file_multi_loc")
    codex_multi = _codex_doc(
        "### [material] off by one in loop\n"
        "- **Evidence strength:** verified\n"
        "- **Location:** src/parser.py:10, src/parser.py:42\n"
        "- **Evidence:** both loops count header row\n"
    )
    res_multi = _drive_adv(p_multi, [codex_multi, codex_multi, codex_multi])
    assert res_multi["action"] == "passed", res_multi
    assert res_multi["accepted_open"]["gates"] == ["gate:adversarial-review"]
    rows = [json.loads(ln) for ln in _adv_ledger_file(p_multi).read_text().splitlines() if ln.strip()]
    att3_fids = [r["fid"] for r in rows if r.get("kind") == "finding" and r.get("attempt") == 3 and not r.get("policy")]
    assert len(att3_fids) == 2 and len(set(att3_fids)) == 2, att3_fids

    p_r1 = _consolidated_plan(tmp_path, "benign_rule_1_under_sec_rule_2")
    doc_r1 = _claude_doc(
        "### Consensus Findings\n\n**[MEDIUM] -- row count off by one** (Codex + Claude, confidence: 0.80)\n"
        "FID: m1\nScope: src/parser.py:7\nRule: 1\nEvidence: counts header row\n",
        rule=RULE,
    )
    res_r1 = _drive_adv(p_r1, [doc_r1, doc_r1, doc_r1])
    assert res_r1["action"] == "passed", res_r1
    assert res_r1["accepted_open"]["gates"] == ["gate:adversarial-review"]


def test_adversarial_sanitize_dict_keys_and_prior_digest_and_empty_done_fail_closed(tmp_path: Path) -> None:
    """Dict keys are redacted; missing/empty ledgers fail stored digest; done without result_file always errors."""
    import adversarial_ledger as advl

    secret = "ghp_" + "9876543210fedcba" * 2 + "abcd"
    red_obj, hit = advl._sanitize_value({f"key {secret}": "ok", "nested": [{secret: "val"}]})
    assert hit is True and secret not in json.dumps(red_obj), red_obj

    led = tmp_path / "s01.adversarial.skill.findings.ndjson"
    state = {advl._DIGEST_KEY: {"gate:adversarial-review": "a" * 64}}
    assert advl.verify_prior_ledger(led, state, "gate:adversarial-review") is False
    led.write_text("")
    assert advl.verify_prior_ledger(led, state, "gate:adversarial-review") is False

    plan_dir = _plan(tmp_path / "done_no_history", ADV_GATE, rule=None)
    vfy.verify_begin(plan_dir, "s01", args=ARGS)
    err = vfy.verify_record(plan_dir, "s01", "gate:adversarial-review", "done", result_file=None, args=ARGS)
    assert err["action"] == "error", err


def test_adversarial_markdown_json_evidence_array_and_duplicate_rule_policy(tmp_path: Path) -> None:
    """Fenced/inline JSON evidence arrays (primitives or data dicts) inside Markdown auto-accept; duplicate rules fail closed."""
    import auto_policy as ap

    for case, doc in (
        ("codex_json_evidence_array", _codex_doc(
            "### [material] off by one in sample parser\n"
            "- **Location:** src/parser.py:10\n"
            "- **Evidence:** sample input:\n```json\n[1, 2, 3]\n```\n"
        )),
        ("claude_json_evidence_array", _claude_doc(
            "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
            "Scope: src/parser.py:10\nEvidence: sample input:\n```json\n[1, 2]\n```\n"
        )),
        ("codex_json_evidence_obj_array", _codex_doc(
            "### [material] off by one in sample parser\n"
            "- **Location:** src/parser.py:10\n"
            '- **Evidence:** sample input:\n```json\n[{"count": 3}]\n```\n'
        )),
        ("claude_json_evidence_obj_array", _claude_doc(
            "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
            'Scope: src/parser.py:10\nEvidence: sample input:\n```json\n[{"count": 3}]\n```\n'
        )),
        ("claude_inline_json_evidence_obj_array", _claude_doc(
            "### Consensus Findings\n\n**[MEDIUM] -- off by one** (Codex + Claude, confidence: 0.80)\n"
            'Scope: src/parser.py:10\nEvidence: sample response [{"count": 3}] drops header\n'
        )),
        ("codex_benign_jsonl_evidence", _codex_doc(_X_MED + '- **Evidence:** sample lines:\n```jsonl\n{"count": 1}\n{"count": 2}\n```\n')),
        ("claude_python_dict_comp_evidence", _claude_doc(_C_MED + "Evidence:\n```python\n{x: x + 1 for x in xs}\n```\n")),
        ("claude_fenced_codex_findings_heading", _claude_doc(_C_MED + "Evidence:\n```markdown\n## Findings\nexample\n```\n")),
        ("codex_handoff_empty_owner_gated_and_material_summary", _X_HANDOFF + "```text\nVerdict: material findings\nActionable findings:\n- [material] off by one at src/parser.py:10\nOwner-gated open questions: None.\nConstraints to preserve: Keep API stable.\nRequested next action: Skip header row.\n```\n"),
        ("codex_handoff_multiline_owner_calls_none_then_next_action", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls:\nNone.\n\nNext action: Skip header row.\n```\n"),
        ("codex_handoff_bold_empty_blocking_findings", _X_HANDOFF + "```text\nVerdict: material findings\n**Blocking findings:** None.\nOwner-gated open questions: None.\nConstraints to preserve: Keep API stable.\n```\n"),
    ):
        plan_dir = _consolidated_plan(tmp_path, case)
        res = _drive_adv(plan_dir, [doc, doc, doc])
        assert res["action"] == "passed" and res["accepted_open"]["gates"] == ["gate:adversarial-review"], (case, res)

    verdict = ap.accept_open_eligibility(
        {"gate:llm-review-medium": [{"kind": "finding", "attempt": 1, "fid": "m1", "file": "src/a.py",
                                     "line": 7, "severity": "medium", "summary": "nit", "status": "open", "rule": 1}]},
        "1. Any credential leak. 1. Row mismatch.", frozenset(),
    )
    assert verdict["eligible"] is False and "duplicate" in verdict["reason"], verdict


def test_adversarial_parser_allowlist_and_lossless_label_matrix() -> None:
    """Fast matrix covering halt-label closing, parenthetical qualifiers, shared JSON keys, verdicts, and fenced KV."""
    from adversarial_parser import parse_adversarial_result_detailed as parse

    cm = _claude_doc(_C_MED + "Evidence: off by one\n")
    xm = "## Findings\n\n" + _X_MED + "- **Evidence:** off by one\n\n"
    xc = "## Findings\nNo material findings.\n\n## Claude Handoff\n"
    m_item = [{"fid": "m1", "file": "src/a.py", "line": 7, "severity": "medium", "summary": "nit"}]
    reject = [
        ("bullet_next_action_no_none", cm + "\nOwner calls:\n- Next action: confirm release\n"),
        ("bullet_next_action_after_none", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls: None.\n- Next action: confirm\n```\n"),
        ("plain_scope_after_none", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls: None.\nScope: src/a.py\n```\n"),
        ("plain_summary_no_none", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls:\nSummary: confirm\n```\n"),
        ("plain_next_action_no_none", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls:\nNext action: confirm\n```\n"),
        ("ol_after_ul_bullet", _X_HANDOFF + "```text\nVerdict: material findings\n- Owner calls: None.\n1. Next action: confirm\n```\n"),
        ("indented_bullet_after_none", _X_HANDOFF + "```text\nVerdict: material findings\n- Owner calls: None.\n  - Next action: confirm\n```\n"),
        ("dangling_owner_calls_eof", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls:\n```\n"),
        ("dangling_before_heading", cm + "\nOwner calls:\n\n### Top 3 Improvements\n1. a\n"),
        ("dangling_before_halt", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls:\nBlocking findings: None.\n```\n"),
        ("paren_bold", cm + "\n**Owner calls (confirm release)**\n"),
        ("paren_colon", cm + "\nOwner calls (confirm release):\n"),
        ("paren_heading", cm + "\n### Owner calls (confirm release)\nNone.\n"),
        ("paren_colon_inside", cm + "\nOwner calls (confirm: release)\n"),
        ("paren_nested", cm + "\nOwner calls (a (b)): None.\n"),
        ("paren_count_1", cm + "\nOwner calls (1): None.\n"),
        ("paren_bracket", cm + "\nOwner calls [confirm release]\n"),
        ("paren_double", cm + "\nOwner calls (0) (confirm): None.\n"),
        ("paren_0_with_val", cm + "\nOwner calls (0): confirm release\n"),
        ("paren_verdict", _C_HDR + "Verdict (draft): APPROVE\n### Consensus Findings\nNone.\n"),
        ("json_camel_unresolved", json.dumps({"findings": m_item, "unresolvedConflict": "x"})),
        ("json_double_underscore", json.dumps({"findings": m_item, "owner__calls": ["x"]})),
        ("json_case_verdict_clash", json.dumps({"findings": [], "verdict": "approve", "Verdict": "NEEDS ATTENTION"})),
        ("json_case_sev_clash", json.dumps({"findings": [{**m_item[0], "Severity": "high"}]})),
        ("json_unknown_verdict", json.dumps({"findings": [], "verdict": "approve with caveat"})),
        ("json_overall_action_req", json.dumps({"findings": m_item, "overall_verdict": "ACTION REQUIRED"})),
        ("json_clean_no_blocking", json.dumps({"findings": [], "verdict": "no blocking findings"})),
        ("verdict_swallows_codex_blk", xm + "Verdict:\n### [blocking] race in flush\n"),
        ("verdict_swallows_labeled", xm + "Verdict:\nScope: src/parser.py:9\n"),
        ("verdict_cross_fence", _C_HDR + "Verdict:\n```text\nAPPROVE\n```\n### Consensus Findings\nNone.\n"),
        ("inline_verdict_high", xm + "Verdict: **[HIGH] -- race in flush**\n"),
        ("inline_verdict_unknown", _C_HDR + "### Verdict: proceed carefully\n### Consensus Findings\nNone.\n"),
        ("handoff_impact_blocking", _X_HANDOFF + "```text\nVerdict: material findings\nImpact: blocking\n```\n"),
        ("handoff_sev_multiline", _X_HANDOFF + "```text\nVerdict: material findings\nSeverity:\n  HIGH\n```\n"),
        ("handoff_blocking_true", _X_HANDOFF + "```text\nVerdict: material findings\nblocking: true\n```\n"),
        ("handoff_inline_yaml_sev", _X_HANDOFF + "```text\nVerdict: material findings\nfindings: [{severity: high}]\n```\n"),
        ("handoff_inline_yaml_halt", _X_HANDOFF + "```text\nVerdict: material findings\nfindings: [{owner_calls: [x]}]\n```\n"),
        ("handoff_inline_blk_tag", _X_HANDOFF + "```text\nVerdict: material findings\nActionable findings: [blocking] race\n```\n"),
        ("clean_handoff_actionable", xc + "```text\nVerdict: no material findings\nActionable findings:\n- race\n```\n"),
        ("clean_handoff_findings_list", xc + "```text\nVerdict: no material findings\nFindings:\n- race\n```\n"),
        ("clean_handoff_eq_sev", xc + "```text\nVerdict: no material findings\nseverity = \"medium\"\n```\n"),
        ("two_handoff_fences", _X_HANDOFF + "```text\nVerdict: material findings\n```\n```text\nNotes: x\n```\n"),
        ("fence_in_residual", xm + "## Residual Risks\n```text\nnote\n```\n"),
        ("claude_fence_outside", cm + "\n## Summary\n```text\nnote\n```\n"),
        ("evidence_toml_sev", cm + "```toml\nseverity = \"high\"\n```\n"),
        ("evidence_yaml_sev", cm + "```yaml\nseverity: high\n```\n"),
        ("fenced_json_extra_yaml", "```json\n[]\n```\n```yaml\nSeverity: HIGH\n```\n"),
        ("fenced_json_clean_actionable", "```json\n{\"verdict\": \"approve\", \"findings\": []}\n```\nActionable findings: race\n"),
        ("blocking_findings_nonempty", _X_HANDOFF + "```text\nVerdict: material findings\n**Blocking findings:** race\n```\n"),
        ("blocking_findings_multiline", _X_HANDOFF + "```text\nVerdict: material findings\n**Blocking findings:**\n- race\n```\n"),
        ("blocking_findings_dangling", _X_HANDOFF + "```text\nVerdict: material findings\n**Blocking findings:**\n```\n"),
        ("blocking_colon_race", _X_HANDOFF + "```text\nVerdict: material findings\n**BLOCKING:** race\n```\n"),
        ("unfenced_sev_high", cm + "\n## Summary\nSeverity: HIGH\n"),
        ("fenced_medium_after_owner_none", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls: None.\n**[MEDIUM] -- confirm**\n```\n"),
        ("fenced_heading_after_owner_none", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls: None.\n### [material] confirm\n```\n"),
        ("json_blockers_key", json.dumps({"findings": m_item, "blockers": ["race"]})),
    ]
    for name, doc in reject:
        assert parse(doc) is None, f"expected None for {name}"
    accept = [
        ("bold_blk_eof", _X_HANDOFF + "```text\nVerdict: material findings\n**Blocking findings:** None.\n```\n"),
        ("bullet_blk_none", _X_HANDOFF + "```text\nVerdict: material findings\n- **Blocking findings:** None.\n- **Constraints to preserve:** ok\n```\n"),
        ("multiline_blk_none", _X_HANDOFF + "```text\nVerdict: material findings\n**Blocking findings:**\nNone.\n\nNext action: skip\n```\n"),
        ("paren_0_none", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls (0): None.\nNext action: skip\n```\n"),
        ("paren_none", _X_HANDOFF + "```text\nVerdict: material findings\nOwner calls (none): None.\nNext action: skip\n```\n"),
        ("paren_if_any", cm + "\n### Owner calls (if any)\nNone.\n"),
        ("claude_impact_prose", _C_HDR + "#### Findings\n\n**[MEDIUM] -- off**\nScope: src/a.py:7\nImpact: high-level row drift\nEvidence: x\n"),
    ]
    for name, doc in accept:
        assert parse(doc) is not None, f"expected parsed result for {name}"
