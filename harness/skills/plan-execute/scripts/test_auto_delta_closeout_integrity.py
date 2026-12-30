"""Integrity, sibling noted-safety, and metadata-row tests for RV-02 delta closeout."""

from __future__ import annotations

from argparse import Namespace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import adversarial_ledger as advl
import auto_accept_open as aao
import auto_delta_closeout as adc
import auto_policy as ap
import llm_review_ledger as lrl
from test_auto_delta_closeout import (
    CROSS_GATE, LLM_GATE, RULE, _base_state, _bind_ledger, _finding, _make_plan, _write_ledger_attempt,
)
from test_verify import write_closeout
import verify as vfy

ADV_GATE = {"name": "gate:adversarial-review", "kind": "skill", "skill": "adversarial-review"}


@pytest.fixture(autouse=True)
def _followup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOLLOWUP_LEDGER", str(tmp_path / "followups.json"))


def _converging_pair(tmp_path: Path, name: str) -> tuple[Path, dict]:
    gates_map = {
        "llm-review-medium": {"kind": "argv", "argv": LLM_GATE["argv"]},
        "cross-family-review-medium": {"kind": "argv", "argv": CROSS_GATE["argv"]},
    }
    plan_dir = _make_plan(tmp_path, name, gates=gates_map)
    _write_ledger_attempt(plan_dir, 1, [_finding("p1", "high")])
    _write_ledger_attempt(plan_dir, 2, [_finding("p1", "high", status="fixed"), _finding("n1", "high")])
    state = _base_state(
        rework_count=4, consolidation_done=True, plan_dir=plan_dir,
        extra_gate_status={"gate:cross-family-review-medium": "passed"},
    )
    return plan_dir, state


@pytest.mark.parametrize(("label", "row", "expect_substr"), [
    ("nonblocking_security_summary",
     {**_finding("s1", "high", status="noted", summary="leaks auth token"), "non_blocking": True}, "security"),
    ("nonblocking_security_evidence",
     {**_finding("s1", "medium", status="noted", summary="fallback drift"), "non_blocking": True,
      "evidence": "prints api_key to stderr"}, "security"),
    ("nonblocking_restricted_path",
     {**_finding("s1", "high", status="noted", file=".env"), "non_blocking": True}, "restricted"),
    ("nonblocking_critical",
     {**_finding("s1", "critical", status="noted"), "non_blocking": True}, "critical"),
    ("followup_policy_security",
     {**_finding("s1", "high", status="noted", summary="password logged"), "policy": "followup"}, "security"),
    ("uppercase_noted_security",
     {**_finding("s1", "high", status="NOTED", summary="egress bypass"), "non_blocking": True}, "security"),
])
def test_sibling_noted_safety_blocks_delta_closeout(
    tmp_path: Path, label: str, row: dict, expect_substr: str,
) -> None:
    """Sibling noted follow-ups apply check_noted_safety and shared restricted-path scanning (closes f50f81b895)."""
    plan_dir, state = _converging_pair(tmp_path, f"sib_noted_{label}")
    _write_ledger_attempt(plan_dir, 1, [_finding("x1", "high"), row], reviewer="codex")
    _write_ledger_attempt(plan_dir, 2, [_finding("x1", "high", status="fixed")], reviewer="codex")
    _bind_ledger(plan_dir, state, "gate:cross-family-review-medium", reviewer="codex")
    verdict = adc.delta_closeout_eligibility(
        plan_dir, "s01", state, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4),
    )
    assert verdict["eligible"] is False and expect_substr in verdict["reason"].lower(), (label, verdict)


def test_sibling_benign_noted_and_adversarial_approve_evidence_safety(tmp_path: Path) -> None:
    """Safe sibling noted follow-up passes; adversarial APPROVE security evidence or restricted path blocks."""
    # Positive: benign non-blocking follow-up and plain rule:none advisory note on argv sibling.
    plan_ok, state_ok = _converging_pair(tmp_path, "sib_noted_ok")
    _write_ledger_attempt(plan_ok, 1, [
        _finding("x1", "high"),
        {**_finding("nb1", "high", status="noted", summary="refactor helper later"), "non_blocking": True},
        _finding("ad1", "low", status="noted", summary="header field formatting", rule="none"),
    ], reviewer="codex")
    _write_ledger_attempt(plan_ok, 2, [_finding("x1", "high", status="fixed")], reviewer="codex")
    _bind_ledger(plan_ok, state_ok, "gate:cross-family-review-medium", reviewer="codex")
    v_ok = adc.delta_closeout_eligibility(
        plan_ok, "s01", state_ok, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4),
    )
    assert v_ok["eligible"] is True, v_ok

    # Negative: adversarial APPROVE sibling with security wording only in Evidence (preserved on _record_done_pass).
    gates_map = {
        "llm-review-medium": {"kind": "argv", "argv": LLM_GATE["argv"]},
        "adversarial-review": {"kind": "skill", "skill": "adversarial-review"},
    }
    plan_adv = _make_plan(tmp_path, "sib_adv_sec_ev", gates=gates_map)
    _write_ledger_attempt(plan_adv, 1, [_finding("p1", "high")])
    _write_ledger_attempt(plan_adv, 2, [_finding("p1", "high", status="fixed"), _finding("n1", "high")])
    st_adv = _base_state(
        rework_count=4, consolidation_done=True, plan_dir=plan_adv,
        extra_gate_status={"gate:adversarial-review": "passed"},
    )
    rf = plan_adv / "_adv_approve_sec.md"
    rf.write_text(
        "## DUAL-MODEL ADVERSARIAL REVIEW\n\n### Verdict: APPROVE\n\n"
        "### Consensus Findings\n\n**[MEDIUM] -- incorrect fallback** (Claude, confidence: 0.80)\n"
        "FID: m1\nScope: src/parser.py:9\nEvidence: writes authentication details into log\n"
    )
    gates_list = [LLM_GATE, ADV_GATE]
    assert advl.record_verify_result(plan_adv, "s01", st_adv, "gate:adversarial-review", gates_list, "done", rf, rf.read_text()) is None
    v_adv = adc.delta_closeout_eligibility(plan_adv, "s01", st_adv, gates_list, ap.CircuitBreakerConfig(max_rework=4))
    assert v_adv["eligible"] is False and "security" in v_adv["reason"].lower(), v_adv


def test_argv_sibling_missing_rows_and_digest_tampering_refused(tmp_path: Path) -> None:
    """Missing rows, count/signature drift, stripped surfaces, and unbound/tampered argv ledgers all fail closed (closes a9735f94cc)."""
    # 1. Missing finding row in attempt 1 (even if _argv_ledger_sha is recomputed to match the stripped file!).
    plan1, st1 = _converging_pair(tmp_path, "argv_missing_row")
    led1 = _write_ledger_attempt(plan1, 1, [], reviewer="codex")
    _write_ledger_attempt(plan1, 2, [], reviewer="codex")
    st1[aao.ARGV_DIGEST_KEY]["gate:cross-family-review-medium"] = advl._file_sha256(led1)
    st1["findings_by_gate"]["gate:cross-family-review-medium"] = [
        {"attempt": 1, "count": 1, "signature": ap.canonical_finding_signature(["x1"]), "ledger_attempt": 1},
        {"attempt": 2, "count": 0, "signature": None},
    ]
    v1 = adc.delta_closeout_eligibility(plan1, "s01", st1, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4))
    assert v1["eligible"] is False and "expected 1" in v1["reason"], v1

    # 2. Same count (1) but swapped fid (signature mismatch).
    plan2, st2 = _converging_pair(tmp_path, "argv_sig_mismatch")
    led2 = _write_ledger_attempt(plan2, 1, [_finding("other", "high")], reviewer="codex")
    _write_ledger_attempt(plan2, 2, [_finding("other", "high", status="fixed")], reviewer="codex")
    st2[aao.ARGV_DIGEST_KEY]["gate:cross-family-review-medium"] = advl._file_sha256(led2)
    st2["findings_by_gate"]["gate:cross-family-review-medium"] = [
        {"attempt": 1, "count": 1, "signature": ap.canonical_finding_signature(["x1"]), "ledger_attempt": 1},
        {"attempt": 2, "count": 0, "signature": None},
    ]
    v2 = adc.delta_closeout_eligibility(plan2, "s01", st2, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4))
    assert v2["eligible"] is False and "signature mismatch" in v2["reason"], v2

    # 3. Missing state-bound _argv_ledger_sha digest on sibling ledger -> refused.
    plan3, st3 = _converging_pair(tmp_path, "argv_unbound")
    _write_ledger_attempt(plan3, 1, [_finding("x1", "high")], reviewer="codex")
    _write_ledger_attempt(plan3, 2, [_finding("x1", "high", status="fixed")], reviewer="codex")
    _bind_ledger(plan3, st3, "gate:cross-family-review-medium", reviewer="codex")
    del st3[aao.ARGV_DIGEST_KEY]["gate:cross-family-review-medium"]
    v3 = adc.delta_closeout_eligibility(plan3, "s01", st3, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4))
    assert v3["eligible"] is False and "integrity digest" in v3["reason"], v3

    # 4. Deleted non-open row from an lrl.record surface-digested ledger (caught by finding_count/rows_sha256).
    plan4, st4 = _converging_pair(tmp_path, "argv_surface_count")
    ctx1 = SimpleNamespace(plan_dir=plan4, session="s01.medium.codex", attempt=1, hashes={"src/a.py": "h1"}, rule=RULE)
    lrl.record(ctx1, [{**_finding("x1", "low", status="noted", rule="none"), "attempt": 1}])
    led4 = lrl.ledger_path(plan4, "s01.medium.codex")
    surf_only = [ln for ln in led4.read_text(encoding="utf-8").splitlines() if '"surface"' in ln]
    led4.write_text("\n".join(surf_only) + "\n", encoding="utf-8")
    st4[aao.ARGV_DIGEST_KEY]["gate:cross-family-review-medium"] = advl._file_sha256(led4)
    v4 = adc.delta_closeout_eligibility(plan4, "s01", st4, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4))
    assert v4["eligible"] is False and "unreadable ledger" in v4["reason"], v4

    # 5. Passed entry after failed attempt with no newer ledger attempt (and not in accepted_open).
    plan5, st5 = _converging_pair(tmp_path, "argv_passed_no_new")
    led5 = _write_ledger_attempt(plan5, 1, [_finding("x1", "high")], reviewer="codex")
    _bind_ledger(plan5, st5, "gate:cross-family-review-medium", reviewer="codex")
    with open(led5, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({**_finding("x1", "high", status="noted"), "policy": "followup", "attempt": 1}) + "\n")
    st5[aao.ARGV_DIGEST_KEY]["gate:cross-family-review-medium"] = advl._file_sha256(led5)
    st5["findings_by_gate"]["gate:cross-family-review-medium"].append({"attempt": 2, "count": 0, "signature": None})
    v5 = adc.delta_closeout_eligibility(plan5, "s01", st5, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4))
    assert v5["eligible"] is False and "no newer ledger attempt" in v5["reason"], v5


@pytest.mark.parametrize(("label", "parsed", "rule_on", "expect_substr"), [
    ("rule_none_security_summary",
     [{"file": "src/parser.py", "line": 4, "severity": "high", "summary": "leaks auth token", "rule": "none"}],
     True, "security"),
    ("rule_none_security_evidence",
     [{"file": "src/parser.py", "line": 4, "severity": "medium", "summary": "minor drift",
       "evidence": "prints api_key to stderr", "rule": "none"}],
     True, "security"),
    ("rule_none_restricted_path",
     [{"file": ".env", "line": 1, "severity": "low", "summary": "formatting drift", "rule": "none"}],
     True, "restricted"),
    ("rule_none_critical",
     [{"file": "src/parser.py", "line": 4, "severity": "critical", "summary": "data loss", "rule": "none"}],
     True, "critical"),
    ("rule_none_blocker",
     [{"file": "src/parser.py", "line": 4, "severity": "blocker", "summary": "hard failure", "rule": "none"}],
     True, "blocker"),
    ("rule_none_unknown_severity",
     [{"file": "src/parser.py", "line": 4, "severity": "serious", "summary": "unclassified", "rule": "none"}],
     True, "serious"),
    ("rule_none_missing_severity",
     [{"file": "src/parser.py", "line": 4, "summary": "omitted severity", "rule": "none"}],
     True, "missing"),
    ("below_floor_security_no_markers",
     [{"file": "src/parser.py", "line": 4, "severity": "low", "summary": "password printed in debug"}],
     False, "security"),
])
def test_unmarked_argv_judge_noted_rows_fail_closed(
    tmp_path: Path, label: str, parsed: list[dict], rule_on: bool, expect_substr: str,
) -> None:
    """Plain `lrl.judge` noted rows (no `non_blocking` or `policy` marker) are checked on sibling, failed, and accept-open paths (closes f50f81b895, 65dac4e8bb)."""
    plan_dir, state = _converging_pair(tmp_path, f"unmarked_{label}")
    ctx = SimpleNamespace(
        plan_dir=plan_dir, session="s01.medium.codex", attempt=1, priors=[], records=[],
        hashes={"src/parser.py": "h1"}, delta={"src/parser.py"}, floor=lrl.BLOCKING_SEVERITY, rule=RULE,
    )
    fail, _, recs = lrl.judge(ctx, parsed, rule_on=rule_on)
    assert fail is False and len(recs) == 1 and recs[0]["status"] == "noted"
    assert not recs[0].get("non_blocking") and "policy" not in recs[0]
    lrl.record(ctx, recs)
    _bind_ledger(plan_dir, state, "gate:cross-family-review-medium", reviewer="codex")
    state["findings_by_gate"].pop("gate:cross-family-review-medium", None)
    verdict = adc.delta_closeout_eligibility(
        plan_dir, "s01", state, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4),
    )
    assert verdict["eligible"] is False and expect_substr in verdict["reason"].lower(), (label, verdict)

    # Also blocked directly in accept_open_eligibility alongside an otherwise eligible open MEDIUM finding.
    acc = ap.accept_open_eligibility(
        {"gate:llm-review-medium": [recs[0], {**_finding("m1", "medium"), "attempt": 1}]},
        RULE, frozenset({".env"}),
    )
    assert acc["eligible"] is False and expect_substr in acc["reason"].lower(), (label, acc)


def test_noted_row_citing_rail2_rule_or_forged_accepted_status_blocked(tmp_path: Path) -> None:
    """A noted row citing a Rails 1-4 rule condition or a forged `accepted` gate status without `accepted_open` fails closed."""
    plan_r, st_r = _converging_pair(tmp_path, "noted_rail2")
    _write_ledger_attempt(plan_r, 1, [_finding("n2", "low", status="noted", summary="writes raw line", rule=2)], reviewer="codex")
    _bind_ledger(plan_r, st_r, "gate:cross-family-review-medium", reviewer="codex")
    st_r["findings_by_gate"].pop("gate:cross-family-review-medium", None)
    vr = adc.delta_closeout_eligibility(plan_r, "s01", st_r, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4))
    assert vr["eligible"] is False and "condition 2" in vr["reason"], vr

    # Forged gate_status == "accepted" without an `accepted_open` entry refuses noted relabel of a prior open finding.
    plan_a, st_a = _converging_pair(tmp_path, "forged_acc")
    led_a = _write_ledger_attempt(plan_a, 1, [_finding("x1", "medium")], reviewer="codex")
    _bind_ledger(plan_a, st_a, "gate:cross-family-review-medium", reviewer="codex")
    with open(led_a, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({**_finding("x1", "medium", status="noted"), "policy": "followup", "attempt": 1}) + "\n")
    st_a[aao.ARGV_DIGEST_KEY]["gate:cross-family-review-medium"] = advl._file_sha256(led_a)
    st_a["gate_status"]["gate:cross-family-review-medium"] = "accepted"
    va = adc.delta_closeout_eligibility(plan_a, "s01", st_a, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4))
    assert va["eligible"] is False and "not verified resolved" in va["reason"], va

    # Re-reported floor-demoted noted prior carrying security evidence via `lrl.judge` is preserved and blocks delta closeout.
    plan_re, st_re = _converging_pair(tmp_path, "rereport_noted_ev")
    ctx1 = SimpleNamespace(
        plan_dir=plan_re, session="s01.medium.codex", attempt=1, priors=[], records=[],
        hashes={"src/parser.py": "h1"}, delta={"src/parser.py"}, floor=lrl.BLOCKING_SEVERITY, rule="",
    )
    _, _, r1 = lrl.judge(ctx1, [{"file": "src/parser.py", "line": 4, "severity": "low", "summary": "odd spacing"}])
    lrl.record(ctx1, r1)
    prior_recs = lrl.load(plan_re, "s01.medium.codex")
    ctx2 = SimpleNamespace(
        plan_dir=plan_re, session="s01.medium.codex", attempt=2, priors=[], records=prior_recs,
        hashes={"src/parser.py": "h2"}, delta={"src/parser.py"}, floor=lrl.BLOCKING_SEVERITY, rule="",
    )
    _, _, r2 = lrl.judge(ctx2, [{
        "prior_id": r1[0]["fid"], "file": "src/parser.py", "line": 4, "severity": "low",
        "summary": "odd spacing", "evidence": "leaks auth token",
    }])
    assert r2[0]["status"] == "noted" and "auth token" in (r2[0].get("evidence") or "")
    lrl.record(ctx2, r2)
    _bind_ledger(plan_re, st_re, "gate:cross-family-review-medium", reviewer="codex")
    st_re["findings_by_gate"].pop("gate:cross-family-review-medium", None)
    vre = adc.delta_closeout_eligibility(plan_re, "s01", st_re, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4))
    assert vre["eligible"] is False and "security" in vre["reason"].lower(), vre

    # Unmarked security noted row on the primary FAILED gate itself also blocks delta closeout.
    plan_fg = _make_plan(tmp_path, "failed_gate_unmarked_noted")
    _write_ledger_attempt(plan_fg, 1, [_finding("p1", "high")])
    _write_ledger_attempt(plan_fg, 2, [
        _finding("p1", "high", status="fixed"),
        _finding("n1", "high", summary="boundary bug"),
        _finding("nt1", "low", status="noted", summary="leaks password", rule="none"),
    ])
    st_fg = _base_state(rework_count=4, consolidation_done=True, plan_dir=plan_fg)
    vfg = adc.delta_closeout_eligibility(plan_fg, "s01", st_fg, [LLM_GATE], ap.CircuitBreakerConfig(max_rework=4))
    assert vfg["eligible"] is False and "security" in vfg["reason"].lower(), vfg


@pytest.mark.parametrize(("label", "entries", "expect_substr"), [
    ("passed_sibling_unrecorded_failure_only",
     [{"attempt": 1, "count": 1, "signature": "sig_missing"}],
     "no recorded ledger attempt"),
    ("passed_sibling_unrecorded_then_pass",
     [{"attempt": 1, "count": 1, "signature": "sig_missing"}, {"attempt": 2, "count": 0, "signature": None}],
     "no recorded ledger attempt"),
    ("passed_sibling_unrecorded_then_linked",
     [{"attempt": 1, "count": 1, "signature": "sig_missing"},
      {"attempt": 2, "count": 1, "signature": ap.canonical_finding_signature(["x1"]), "ledger_attempt": 1},
      {"attempt": 3, "count": 0, "signature": None}],
     "no recorded ledger attempt"),
    ("duplicate_ledger_attempt_mismatch",
     [{"attempt": 1, "count": 1, "signature": ap.canonical_finding_signature(["x1"]), "ledger_attempt": 1},
      {"attempt": 2, "count": 2, "signature": "sig_two", "ledger_attempt": 1},
      {"attempt": 3, "count": 0, "signature": None}],
     "not strictly newer"),
    ("duplicate_ledger_attempt_same_count",
     [{"attempt": 1, "count": 1, "signature": ap.canonical_finding_signature(["x1"]), "ledger_attempt": 1},
      {"attempt": 2, "count": 1, "signature": ap.canonical_finding_signature(["x1"]), "ledger_attempt": 1},
      {"attempt": 3, "count": 0, "signature": None}],
     "not strictly newer"),
    ("missing_count_on_linked_entry",
     [{"attempt": 1, "ledger_attempt": 1}],
     "malformed findings_by_gate"),
    ("missing_count_on_unlinked_entry",
     [{"attempt": 1}],
     "malformed findings_by_gate"),
    ("unlinked_zero_count_with_signature",
     [{"attempt": 1, "count": 0, "signature": "forged"}],
     "carries a signature"),
    ("linked_zero_count_with_signature",
     [{"attempt": 1, "count": 1, "signature": ap.canonical_finding_signature(["x1"]), "ledger_attempt": 1},
      {"attempt": 2, "count": 0, "signature": "forged", "ledger_attempt": 2}],
     "carries a signature"),
    ("pass_without_intermediate_clean_surface",
     [{"attempt": 1, "count": 1, "signature": ap.canonical_finding_signature(["x1"]), "ledger_attempt": 1},
      {"attempt": 2, "count": 0, "signature": None},
      {"attempt": 3, "count": 0, "signature": None, "ledger_attempt": 2}],
     "no newer ledger attempt"),
    ("non_list_findings_by_gate_value",
     "corrupt",
     "malformed findings_by_gate"),
])
def test_passed_sibling_rejects_unrecorded_or_malformed_findings_history(
    tmp_path: Path, label: str, entries: object, expect_substr: str,
) -> None:
    """Every `findings_by_gate` entry is enforced regardless of `gate_status == 'passed'` (closes a9735f94cc, 59a8de7d69)."""
    plan_dir, state = _converging_pair(tmp_path, f"hist_{label}")
    led = _write_ledger_attempt(plan_dir, 1, [_finding("x1", "high")], reviewer="codex")
    _write_ledger_attempt(plan_dir, 2, [_finding("x1", "high", status="fixed")], reviewer="codex")
    state[aao.ARGV_DIGEST_KEY]["gate:cross-family-review-medium"] = advl._file_sha256(led)
    state["findings_by_gate"]["gate:cross-family-review-medium"] = entries
    verdict = adc.delta_closeout_eligibility(
        plan_dir, "s01", state, [LLM_GATE, CROSS_GATE], ap.CircuitBreakerConfig(max_rework=4),
    )
    assert verdict["eligible"] is False and expect_substr in verdict["reason"].lower(), (label, verdict)


def test_real_reviewer_metadata_rows_accepted_for_argv_and_rejected_for_adversarial(tmp_path: Path) -> None:
    """Real `llm_review_gate` `reviewer` (no attempt) and `size_accepted` rows are accepted; adversarial ledgers reject them."""
    plan_dir = _make_plan(tmp_path, "meta_rows")
    led = lrl.ledger_path(plan_dir, "s01.medium.claude")
    led.parent.mkdir(parents=True, exist_ok=True)
    with open(led, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": "size_accepted", "attempt": 1, "lines": 600, "limit": 500, "reason": "ok"}) + "\n")
        fh.write(json.dumps({"kind": "reviewer", "family": "codex", "level": "medium", "ts": "2026-12-18T00:00:00+0000"}) + "\n")
        fh.write(json.dumps({**_finding("p1", "high"), "attempt": 1}) + "\n")
        fh.write(json.dumps({"kind": "surface", "attempt": 1, "hashes": {"src/parser.py": "h1"}, "rule": RULE}) + "\n")
        fh.write(json.dumps({"kind": "reviewer", "family": "codex", "level": "medium", "ts": "2026-12-18T00:05:00+0000"}) + "\n")
        fh.write(json.dumps({**_finding("p1", "high", status="fixed"), "attempt": 2}) + "\n")
        fh.write(json.dumps({**_finding("n1", "high"), "attempt": 2}) + "\n")
        fh.write(json.dumps({"kind": "surface", "attempt": 2, "hashes": {"src/parser.py": "h2"}, "rule": RULE}) + "\n")
    state = _base_state(rework_count=4, consolidation_done=True, plan_dir=plan_dir)
    assert adc.delta_closeout_eligibility(plan_dir, "s01", state, [LLM_GATE], ap.CircuitBreakerConfig(max_rework=4))["eligible"] is True

    # Negative: `reviewer` row carrying an `attempt` field fails closed.
    with open(led, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": "reviewer", "attempt": 2}) + "\n")
    assert aao._gate_ledger(plan_dir, "s01", "gate:llm-review-medium", [LLM_GATE]) is None

    # Negative: adversarial skill ledger rejects `reviewer` metadata rows.
    adv_recs = [
        {"kind": "reviewer", "family": "codex"},
        {"kind": "surface", "attempt": 1, "hashes": {}},
    ]
    assert aao._ledger_attempts_intact(adv_recs, allow_meta=False) is False


def test_verify_run_argv_binds_sibling_digest_and_catches_post_run_deletion(tmp_path: Path) -> None:
    """End-to-end via verify_run_argv: digest is recorded on fail and pass, and deleting a row afterwards blocks delta."""
    marker = tmp_path / "cf_pass"
    cf_argv = ["sh", "-c", f"test -f '{marker}'", "llm_review_gate.py", "--level", "medium", "--reviewer", "codex"]
    gates_map = {
        "llm-review-medium": {"kind": "argv", "argv": LLM_GATE["argv"]},
        "cross-family-review-medium": {"kind": "argv", "argv": cf_argv},
    }
    plan_dir = _make_plan(tmp_path, "e2e_argv_digest", gates=gates_map)
    args = Namespace(auto=True)
    vfy.verify_begin(plan_dir, "s01", args=args)

    _write_ledger_attempt(plan_dir, 1, [_finding("p1", "high")])
    _write_ledger_attempt(plan_dir, 1, [_finding("x1", "high")], reviewer="codex")
    assert vfy.verify_run_argv(plan_dir, "s01", "gate:cross-family-review-medium", args=args)["action"] == "run-argv"
    assert vfy.verify_run_argv(plan_dir, "s01", "gate:llm-review-medium", args=args)["action"] == "rework"

    write_closeout(plan_dir, "s01")
    vfy.verify_begin(plan_dir, "s01", args=args)
    # The reviewer stamps its identity before writing the new attempt.
    for reviewer in ("codex", "claude"):
        ledger = lrl.ledger_path(plan_dir, f"s01.medium.{reviewer}")
        stamp = {"kind": "reviewer", "family": "codex", "verifier": "cross_family", "level": "medium"}
        ledger.write_bytes(ledger.read_bytes() + json.dumps(stamp).encode() + b"\n")
    _write_ledger_attempt(plan_dir, 2, [_finding("x1", "high", status="fixed")], reviewer="codex")
    marker.write_text("ok")
    assert vfy.verify_run_argv(plan_dir, "s01", "gate:cross-family-review-medium", args=args)["action"] == "run-argv"

    st_path = plan_dir / "_verify_state" / "s01.json"
    st = json.loads(st_path.read_text(encoding="utf-8"))
    assert "gate:cross-family-review-medium" in (st.get(aao.ARGV_DIGEST_KEY) or {})

    # Advance primary gate to a converging attempt 2 at the default limit (rework_count=2) -> delta closeout succeeds.
    _write_ledger_attempt(plan_dir, 2, [_finding("p1", "high", status="fixed"), _finding("n1", "high")])
    st["rework_count"] = 2
    st["consolidation_done"] = True
    st_path.write_text(json.dumps(st), encoding="utf-8")
    res_ok = vfy.verify_run_argv(plan_dir, "s01", "gate:llm-review-medium", args=args)
    assert res_ok["action"] == "rework" and res_ok["max_rework"] == 3, res_ok

    # Tamper: deleting the attempt-2 fixed row from the passed sibling ledger after pass blocks delta closeout.
    cf_led = lrl.ledger_path(plan_dir, "s01.medium.codex")
    kept = [ln for ln in cf_led.read_text(encoding="utf-8").splitlines() if '"fixed"' not in ln]
    cf_led.write_text("\n".join(kept) + "\n", encoding="utf-8")
    st2 = json.loads(st_path.read_text(encoding="utf-8"))
    st2["delta_closeout_done"] = False
    st2["rework_count"] = 4
    st2["gate_status"]["gate:llm-review-medium"] = "failed"
    gates_list = [LLM_GATE, {**CROSS_GATE, "argv": cf_argv}]
    v_bad = adc.delta_closeout_eligibility(plan_dir, "s01", st2, gates_list, ap.CircuitBreakerConfig(max_rework=4))
    assert v_bad["eligible"] is False and "integrity digest" in v_bad["reason"], v_bad


def test_legacy_reviewer_prefix_and_new_attempt_must_both_be_intact(tmp_path: Path) -> None:
    gate = "gate:llm-review-medium"
    led = _write_ledger_attempt(tmp_path, 1, [_finding("old")])
    stamp = b'{"kind":"reviewer","family":"codex","verifier":"cross_family"}\n'
    prefix = stamp + led.read_bytes()
    led.write_bytes(prefix)
    saved = advl._file_sha256(led)
    state = {aao.ARGV_DIGEST_KEY: {gate: saved}}
    led.write_bytes(prefix + stamp)
    _write_ledger_attempt(tmp_path, 2, [_finding("new")])
    valid = led.read_bytes()
    for bad in (
        prefix, prefix + stamp, valid.replace(b"codex", b"other", 1),
        valid.replace(b'"attempt": 2', b'"attempt": 3'), valid + stamp,
        valid + valid[len(prefix):], valid.rsplit(b"\n", 2)[0] + b"\n",
    ):
        led.write_bytes(bad)
        assert not aao.record_argv_ledger_binding(tmp_path, "s01", state, gate, [LLM_GATE])
        assert state == {aao.ARGV_DIGEST_KEY: {gate: saved}}
    led.write_bytes(valid)
    bound = aao.record_argv_ledger_binding(tmp_path, "s01", state, gate, [LLM_GATE])
    assert bound == {"ledger_attempt": 2, "ledger_sha256": advl._file_sha256(led)}
    assert state["_argv_ledger_bytes"][gate] == len(valid)
    assert not aao.record_argv_ledger_binding(tmp_path, "s01", state, gate, [LLM_GATE])


def test_argv_first_review_after_a_size_approval_binds_both_stamps(tmp_path: Path) -> None:
    gate = "gate:llm-review-medium"
    led = _write_ledger_attempt(tmp_path, 1, [_finding("old")])
    led.write_bytes(
        b'{"kind":"size_accepted","attempt":1,"lines":600,"limit":500,"reason":"cohesive module"}\n'
        b'{"kind":"reviewer","family":"codex","verifier":"cross_family"}\n' + led.read_bytes()
    )
    state = {}
    bound = aao.record_argv_ledger_binding(tmp_path, "s01", state, gate, [LLM_GATE])
    assert bound == {"ledger_attempt": 1, "ledger_sha256": advl._file_sha256(led)}
    assert state["_argv_ledger_bytes"][gate] == led.stat().st_size


def test_argv_policy_write_cannot_sign_changed_review_history(tmp_path: Path) -> None:
    gate = "gate:llm-review-medium"
    finding = {**_finding("old"), "attempt": 1}
    led = _write_ledger_attempt(tmp_path, 1, [finding])
    state = {}
    aao.record_argv_ledger_binding(tmp_path, "s01", state, gate, [LLM_GATE])
    saved = advl._file_sha256(led)
    prefix = led.read_bytes()
    policy = json.dumps({**finding, "policy": "followup", "status": "noted"}).encode() + b"\n"
    led.write_bytes(b" " + prefix + policy)
    aao.record_argv_policy_digests(state, [gate], {gate: led})
    assert state[aao.ARGV_DIGEST_KEY][gate] == saved
    assert state["_argv_ledger_bytes"][gate] == len(prefix)
    led.write_bytes(prefix + policy)
    aao.record_argv_policy_digests(state, [gate], {gate: led})
    assert state[aao.ARGV_DIGEST_KEY][gate] == advl._file_sha256(led)
    assert state["_argv_ledger_bytes"][gate] == led.stat().st_size
