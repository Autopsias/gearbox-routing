"""Regression tests for the 6 HIGH findings from the PR #686 land-gate adversarial review."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import adversarial_parser as advp
import adversarial_parser_json as advpj
import auto_delta_closeout as adc
import auto_policy as ap
import auto_policy_accept as apa
import closeout_pipeline as cp
import llm_review_ledger as lrl
import test_auto_delta_closeout as tadc


def _block(payload: dict) -> str:
    return f"<plan-execute-closeout>\n{json.dumps(payload)}\n</plan-execute-closeout>"


def test_adversarial_location_function_and_oauth_unauthenticated_block_auto_accept() -> None:
    cases = [
        ("src/app.py::verify_auth", "off-by-one in handler", True),
        ("src/app.py::checkAuth (line 10)", "missing branch in handler", True),
        ("src/app.py:10", "OAuth callback skips state check", False),
        ("src/app.py:10", "Unauthenticated route allows read", False),
    ]
    for loc, summary, expect_loc in cases:
        raw_json = {"findings": [
            {"severity": "medium", "location": loc, "summary": summary},
        ]}
        parsed = advpj.parse_json_payload(raw_json)
        assert parsed is not None, (loc, summary)
        rows = parsed[0]
        if expect_loc:
            assert rows[0].get("location") == loc
        why, accepted = apa.eval_gate_accept("adv", rows, {}, set())
        assert why is not None and "security/secret/egress/auth" in why, (loc, summary, why)
        assert accepted == []

        md = f"### Consensus Findings\n\n**[MEDIUM] -- {summary}**\nScope: `{loc}`\n"
        md_parsed = advp.parse_adversarial_result(md)
        assert md_parsed is not None and len(md_parsed[0]) == 1
        why_md, _ = apa.eval_gate_accept("adv", md_parsed[0], {}, set())
        assert why_md is not None and "security/secret/egress/auth" in why_md, (loc, summary, why_md)

    benign = advpj.parse_json_payload({"findings": [
        {"severity": "medium", "location": "src/parser.py::parse_row", "summary": "off-by-one in column count"},
    ]})
    assert benign is not None
    why_ok, accepted_ok = apa.eval_gate_accept("adv", benign[0], {}, set())
    assert why_ok is None and len(accepted_ok) == 1


def test_delta_closeout_blocks_manifest_rail4_flags(tmp_path: Path) -> None:
    flag_cases = [
        {"dispatch": {"guards_irreversible": True}},
        {"dispatch": {"requires_human_checkpoint": True}},
        {"guards_irreversible": True},
        {"requires_human_checkpoint": True},
    ]
    cfg = ap.CircuitBreakerConfig(max_rework=1)
    for idx, patch in enumerate(flag_cases):
        plan_dir = tadc._make_plan(tmp_path, name=f"rail4_{idx}")
        mpath = plan_dir / "manifest.json"
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        manifest["sessions"][0].update(patch)
        mpath.write_text(json.dumps(manifest), encoding="utf-8")
        tadc._write_ledger_attempt(plan_dir, 1, [tadc._finding("f1", "high")])
        tadc._write_ledger_attempt(plan_dir, 2, [
            tadc._finding("f1", "high", status="fixed"),
            tadc._finding("f2", "high", summary="new null check"),
        ])
        state = tadc._base_state(plan_dir=plan_dir, rework_count=1)
        got = adc.delta_closeout_eligibility(plan_dir, "s01", state, [tadc.LLM_GATE], cfg)
        assert got["eligible"] is False, (patch, got)
        assert "safety rail blocked" in got["reason"], (patch, got)

    clean_plan = tadc._make_plan(tmp_path, name="rail4_clean")
    tadc._write_ledger_attempt(clean_plan, 1, [tadc._finding("f1", "high")])
    tadc._write_ledger_attempt(clean_plan, 2, [
        tadc._finding("f1", "high", status="fixed"),
        tadc._finding("f2", "high", summary="new null check"),
    ])
    got_clean = adc.delta_closeout_eligibility(
        clean_plan, "s01", tadc._base_state(plan_dir=clean_plan, rework_count=1), [tadc.LLM_GATE], cfg,
    )
    assert got_clean["eligible"] is True, got_clean


def test_closeout_rejects_duplicate_json_keys_before_normalization(tmp_path: Path) -> None:
    payloads = [
        '{"session":"s01","result":"DONE","items_completed":["wake-02"],"items_blocked":[],"notes":{"s01":"ok"},'
        '"verify_skill":{"result":"fail","reason":"pytest failed","result":"ok"}}',
        '{"session":"s01","result":"BLOCKED","result":"DONE","items_completed":["wake-02"],"items_blocked":[],"notes":{"s01":"ok"}}',
    ]
    for attempt in (0, 1):
        for idx, raw_json in enumerate(payloads):
            plan_dir = tmp_path / f"dup_{attempt}_{idx}"
            plan_dir.mkdir()
            ap.set_auto_mode(plan_dir, True)
            raw = f"<plan-execute-closeout>\n{raw_json}\n</plan-execute-closeout>"
            got = cp.run_pipeline(raw, "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=attempt)
            assert got["status"] == "json_error", (attempt, got)
            assert "duplicate JSON key" in got.get("error", ""), got
            assert got.get("retryable_schema_error") is False, got
            assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 0


def test_nested_prose_owner_call_cannot_erase_credentials_rail(tmp_path: Path) -> None:
    cases = [
        {"owner_call": "credentials", "detail": {"owner_call": "taste"}},
        {"owner_call": "taste", "detail": {"owner_call": "credentials"}},
    ]
    for idx, extra in enumerate(cases):
        plan_dir = tmp_path / f"nested_{idx}"
        plan_dir.mkdir()
        ap.set_auto_mode(plan_dir, True)
        payload = {
            "session": "s01", "result": "DONE", "items_completed": [],
            "items_blocked": [], "notes": {"s01": "incomplete"}, **extra,
        }
        got = cp.run_pipeline(_block(payload), "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
        assert got["status"] == "semantic_error", got
        assert got.get("retryable_schema_error") is False, got
        assert got.get("auto_rail_blocked", {}).get("rail") == ap.RAIL_AUTH_CREDENTIALS, got
        assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 0


def test_closeout_repair_screens_restricted_evidence_paths(tmp_path: Path) -> None:
    for idx, ev in enumerate(([".claude/settings.json"], ".claude/settings.json")):
        plan_dir = tmp_path / f"ev_bad_{idx}"
        plan_dir.mkdir()
        ap.set_auto_mode(plan_dir, True)
        payload = {
            "session": "s01", "result": "DONE", "items_completed": [],
            "items_blocked": [], "notes": {"s01": "incomplete"}, "evidence": ev,
        }
        got = cp.run_pipeline(_block(payload), "s01", ["wake-02"], plan_dir=plan_dir, schema_repair_attempts=0)
        assert got["status"] == "semantic_error", got
        assert got.get("retryable_schema_error") is False, got
        assert got.get("auto_rail_blocked", {}).get("rail") == ap.RAIL_SECURITY_EGRESS_WAIVER, got
        assert ap.get_auto_action_counts(plan_dir, "s01")["session_auto_actions"] == 0

    ok_root = tmp_path / "ev_ok_repo"
    ok_root.mkdir()
    subprocess.run(["git", "init", "-q", str(ok_root)], check=True, stdin=subprocess.DEVNULL)
    ok_dir = ok_root / "_plans" / "ev_ok"
    ok_dir.mkdir(parents=True)
    ap.set_auto_mode(ok_dir, True)
    ok_payload = {
        "session": "s01", "result": "DONE", "items_completed": [],
        "items_blocked": [], "notes": {"s01": "incomplete"}, "evidence": ["src/normal.py"],
    }
    got_ok = cp.run_pipeline(_block(ok_payload), "s01", ["wake-02"], plan_dir=ok_dir, schema_repair_attempts=0)
    assert got_ok.get("retryable_schema_error") is True, got_ok


def test_llm_review_ledger_redacts_credentials_and_blocks_auto_accept(tmp_path: Path) -> None:
    plan_dir = tmp_path / "ledger_redact"
    plan_dir.mkdir()
    secrets = [
        "Bearer synthetic_tok_9876543210abcdef",
        "ghp_" + "A" * 24,
    ]
    for idx, secret in enumerate(secrets):
        sid = f"s0{idx + 1}"
        ctx = SimpleNamespace(
            plan_dir=plan_dir, session=sid, attempt=1, priors=[], records=[],
            delta=set(), hashes={"src/app.py": "abc"}, floor="medium", rule="",
        )
        parsed = [{
            "file": "src/app.py", "line": 42, "severity": "medium",
            "summary": "unexpected header format",
            "evidence": f"captured value: {secret}",
        }]
        failed, _counts, recs = lrl.judge(ctx, parsed)
        assert failed is True and len(recs) == 1
        assert secret not in json.dumps(recs)
        assert "***REDACTED***" in recs[0]["evidence"]
        assert recs[0].get("credential_redacted") is True

        lrl.record(ctx, recs)
        lpath = lrl.ledger_path(plan_dir, sid)
        disk_text = lpath.read_text(encoding="utf-8")
        assert secret not in disk_text
        assert "***REDACTED***" in disk_text

        lines = [json.loads(ln) for ln in disk_text.splitlines() if ln.strip()]
        finding_rows = [r for r in lines if r.get("kind") == "finding"]
        surface = [r for r in lines if r.get("kind") == "surface"][-1]
        expected_sha = hashlib.sha256(
            json.dumps(finding_rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        assert surface["rows_sha256"] == expected_sha

        why, accepted = apa.eval_gate_accept("llm-review-medium", lines, {}, set())
        assert why is not None and "redacted credential" in why, why
        assert accepted == []
