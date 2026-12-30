#!/usr/bin/env python3
"""Tests for S08/S09 HARDENING: automatic SSOT-governed Council conflict & deadlock breakers in /plan-harden."""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
PLAN_BUILDER_SCRIPTS = REPO_ROOT / "skills" / "plan-builder" / "scripts"
PLAN_HARDEN_CMD_MD = REPO_ROOT / "commands" / "plan-harden.md"
ADV_CMD_MD = REPO_ROOT / "commands" / "adversarial-review.md"
CODEX_PLAN_HARDEN_MD = REPO_ROOT / "skills" / "plan-harden" / "codex" / "SKILL.md"
CODEX_ADV_SKILL_MD = REPO_ROOT / "skills" / "adversarial-review" / "codex" / "SKILL.md"
VERIFY_REF_MD = REPO_ROOT / "references" / "adversarial-review" / "plan-revision-and-verify-loop.md"

for _p in (SCRIPT_DIR, PLAN_BUILDER_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import hardening_banner as hb  # noqa: E402
import policy_auto  # noqa: E402
import providers  # noqa: E402
from caller_budget import BudgetExceededError, COUNCIL_BUDGET_TOKEN_ENV, resolve_budget_path  # noqa: E402
from policy_auto import dispatch_authorized_one_shot  # noqa: E402
from providers import NON_CONFIDENTIAL_TOKEN  # noqa: E402
from test_conflicts import (  # noqa: E402
    _TEST_AUTO_SSOT, BUILDER_REASONING_SENTINEL, CLAUDE_REPORT_SENTINEL, CODEX_REPORT_SENTINEL,
    GENERATED_LOG_SENTINEL, _extract_documented_council_argv, _install_doubles, _make_workspace,
    _read_auto_events, _read_calls, _reproduce_source_check, _run_conflict_workflow, _run_council,
    _write_sealed_conflict_pair,
)

COUNCIL_RAW_REPLY_SENTINEL = "COUNCIL_RAW_GUEST_REPLY_SENTINEL_771"
COUNCIL_INQUIRY_PROMPT_SENTINEL = "COUNCIL_INQUIRY_PROMPT_SENTINEL_772"
COUNCIL_DISCUSSION_LOG_SENTINEL = "COUNCIL_DISCUSSION_LOG_SENTINEL_773"


def _render_initial_review_prompts(source_text: str, plan_dir: Path) -> dict[str, str]:
    """Stage 1: extract and render the real initial-review templates from the repo docs."""
    m_adv = re.search(r"<< 'REVIEW_EOF'\n(.*?)\nREVIEW_EOF", ADV_CMD_MD.read_text(encoding="utf-8"), flags=re.DOTALL)
    assert m_adv is not None, "missing Phase 2a REVIEW_EOF template in commands/adversarial-review.md"
    m_codex = re.search(r"<<'PROMPT'\n(.*?)\nPROMPT", CODEX_PLAN_HARDEN_MD.read_text(encoding="utf-8"), flags=re.DOTALL)
    assert m_codex is not None, "missing §2.1 PROMPT template in skills/plan-harden/codex/SKILL.md"
    return {
        "adversarial_phase2a": m_adv.group(1).replace("<INSERT FULL REVIEW_CONTENT HERE>", source_text),
        "codex_harden_phase2": m_codex.group(1).replace("<plan-dir>", str(plan_dir)),
    }


def _dedent3(txt: str) -> str:
    return "\n".join(line[3:] if line.startswith("   ") else line for line in txt.splitlines())


def _extract_fenced_blocks(text: str) -> list[str]:
    blocks, cur = [], None
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            if cur is None:
                cur = []
            else:
                blocks.append("\n".join(cur))
                cur = None
        elif cur is not None:
            cur.append(line)
    return blocks


def _render_claude_verify_request(
    out_file: Path, revised_plan: str, *, round_num: int, prior_findings: list[dict[str, str]],
    applied: list[tuple[str, str]], rejected: list[tuple[str, str, str]],
) -> str:
    """Stage 3 (Claude client): render and capture the real template from plan-revision-and-verify-loop.md."""
    blocks = _extract_fenced_blocks(VERIFY_REF_MD.read_text(encoding="utf-8"))
    primer_tpl = _dedent3(next(b for b in blocks if "DECISION PRIMER (prior rounds" in b))
    body_tpl = _dedent3(next(b for b in blocks if "--- PRIOR FINDINGS TO VERIFY (transcript-free) ---" in b))
    parts: list[str] = []
    if round_num >= 2:
        app_lines = "\n".join(f"APPLIED: {t} -> fixed at {loc}" for t, loc in applied)
        rej_lines = "\n".join(f'REJECTED: {t} -> {r}; evidence was: "{s[:120]}"' for t, r, s in rejected)
        primer = re.sub(r"^REJECTED:.*$", rej_lines, re.sub(r"^APPLIED:.*$", app_lines, primer_tpl, flags=re.MULTILINE), flags=re.MULTILINE)
        assert len(primer.encode("utf-8")) <= 1024
        parts.append(primer)
    inventory = "\n".join(f"- {f['id']} [{f['severity']}] {f['title']} ({f['scope']}): {f['evidence']}" for f in prior_findings)
    body = body_tpl.replace("- F1 [<SEVERITY>] <title> (<scope>): <original evidence>", inventory).replace("<full current PLAN_FILE content>", revised_plan)
    parts.append(body)
    out_file.write_text("\n\n".join(parts), encoding="utf-8")
    return out_file.read_text(encoding="utf-8")


def _render_codex_verify_request(
    plan_dir: Path, revised_plan: str, *, round_num: int, stamp: str, prior_findings: list[dict[str, str]],
) -> tuple[Path, str]:
    """Stage 3 (Codex client): extract and render the real verify template from skills/plan-harden/codex/SKILL.md."""
    doc = CODEX_PLAN_HARDEN_MD.read_text(encoding="utf-8")
    m_path = re.search(r"verify-r<N>\.<stamp>\.last-message\.txt", doc)
    assert m_path is not None, "missing verify-r<N>.<stamp>.last-message.txt contract in Codex SKILL.md"
    tpl = next((_dedent3(b) for b in _extract_fenced_blocks(doc) if "--- PRIOR FINDINGS TO VERIFY (transcript-free) ---" in b), None)
    assert tpl is not None, "missing Codex verify prompt template in skills/plan-harden/codex/SKILL.md"
    inventory = "\n".join(f"- {f['id']} [{f['severity']}] {f['title']} ({f['scope']})" for f in prior_findings)
    rendered = tpl.replace("<plan-dir>", str(plan_dir)).replace("- F1 [<SEVERITY>] <title> (<scope>)", inventory).replace("<revised plan content>", revised_plan)
    out_path = plan_dir / "_codex" / m_path.group(0).replace("<N>", str(round_num)).replace("<stamp>", stamp)
    req_path = plan_dir / "_codex" / f"verify-r{round_num}.{stamp}.prompt.txt"
    req_path.write_text(rendered, encoding="utf-8")
    return out_path, req_path.read_text(encoding="utf-8")


def _validate_per_finding_approval(prior_ids: list[str], response_text: str) -> bool:
    """Accept VERDICT: APPROVED only with one non-contradictory verdict and one same-line reasoned RESOLVED per ID."""
    verdict_lines = re.findall(r"^[ \t]*VERDICT:[ \t]*(\S[^\r\n]*?)[ \t]*$", response_text, flags=re.MULTILINE)
    if verdict_lines != ["APPROVED"] or re.search(r"^[ \t]*-[ \t]*\S+:[ \t]*UNRESOLVED\b", response_text, flags=re.MULTILINE):
        return False
    for fid in prior_ids:
        matches = re.findall(
            rf"^[ \t]*-[ \t]*{re.escape(fid)}:[ \t]*(RESOLVED|UNRESOLVED)[ \t]*—[ \t]*(\S[^\r\n]*)$",
            response_text, flags=re.MULTILINE,
        )
        if len(matches) != 1 or matches[0][0] != "RESOLVED":
            return False
    return True


def _find_council_leakage(request_text: str, sentinels: tuple[str, ...]) -> list[str]:
    return [s for s in sentinels if s in request_text]


def _resolve_real_hardening_state(
    plan_dir: Path, *, blockers_remaining: int, recommend_exit_now: bool,
    verify_outcome: str, verify_report_text: str | None = None, round_num: int = 2, stamp: str = "20261218T000000Z",
) -> dict[str, Any]:
    """Stamp a real spec.json + summary + Codex verify report and resolve state via production hardening_banner.py."""
    (plan_dir / "_codex").mkdir(parents=True, exist_ok=True)
    spec_path = plan_dir / "spec.json"
    base_spec: dict[str, Any] = {"title": "Hardening check", "sessions": [{"id": "s01", "prompt": "verify"}]}
    spec_path.write_text(json.dumps(base_spec, indent=2) + "\n", encoding="utf-8")
    raw_stamp = json.dumps({
        "timestamp": "2026-12-18T00:00:00Z", "mode": "codex", "hardenings_applied": 1,
        "blockers_remaining": blockers_remaining, "verify_outcome": verify_outcome, "recommend_exit_now": recommend_exit_now,
    })
    hb.stamp_spec_hardening(spec_path, raw_stamp, base_spec)
    (plan_dir / "PLAN-HARDEN-SUMMARY.md").write_text(
        f"## /plan-harden Summary\nblockers_remaining: {blockers_remaining}\n"
        f"recommend_exit_now: {'yes' if recommend_exit_now else 'no'}\nverify={verify_outcome}\n", encoding="utf-8",
    )
    if verify_report_text is not None:
        (plan_dir / "_codex" / f"verify-r{round_num}.{stamp}.last-message.txt").write_text(verify_report_text, encoding="utf-8")
    return hb.resolve_hardening_state(json.loads(spec_path.read_text(encoding="utf-8")), plan_dir=plan_dir)


def _run_nested_plan_harden(
    *, proj: Path, state: Path, bin_dir: Path, source_file: Path, plan_dir: Path,
    claude_findings: list[dict[str, Any]] | None, codex_findings: list[dict[str, Any]] | None,
    opt_in: bool, shared_token: str, guests: list[str] | None = None, parent_attempts_repeat: bool = False,
) -> dict[str, Any]:
    """Run /plan-harden -> nested /adversarial-review sharing one budget token and resolve readiness via hardening_banner."""
    source_text = source_file.read_text(encoding="utf-8")
    init_prompts = _render_initial_review_prompts(source_text, plan_dir)
    for prompt in init_prompts.values():
        assert CLAUDE_REPORT_SENTINEL not in prompt and CODEX_REPORT_SENTINEL not in prompt

    shared_ledger = resolve_budget_path(shared_token, proj, state_root=state)
    nested_env = {COUNCIL_BUDGET_TOKEN_ENV: str(shared_ledger)}
    adv_out = _run_conflict_workflow(
        proj=proj, state=state, bin_dir=bin_dir, source_file=source_file,
        claude_findings=claude_findings, codex_findings=codex_findings,
        opt_in=opt_in, budget_token=shared_token, guests=guests, extra_env=nested_env,
    )
    if adv_out["missing_required_review"]:
        banner = _resolve_real_hardening_state(plan_dir, blockers_remaining=1, recommend_exit_now=False, verify_outcome="blocked@r0")
        return {"adv": adv_out, "init_prompts": init_prompts, "parent_repeat_rc": None, "banner": banner}

    parent_repeat_rc, parent_repeat_err = None, ""
    if parent_attempts_repeat and opt_in and adv_out["conflicts"]:
        repeat_proc = _run_council(
            ["--caller", "plan-harden", "--one-shot", "--budget-token", shared_token, "--repo-root", str(proj),
             "--state-root", str(state), "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN,
             "--guest", "claude", "--brief", f"Source:\n{source_text}\nNeutral factual question: repeated check?"],
            bin_dir=bin_dir, extra_env=nested_env,
        )
        parent_repeat_rc, parent_repeat_err = repeat_proc.returncode, repeat_proc.stderr.strip() or repeat_proc.stdout.strip()

    all_sealed = adv_out["sealed_claude"] + adv_out["sealed_codex"]
    blockers = (
        sum(1 for f in all_sealed if f["severity"] in ("HIGH", "CRITICAL") and f["confidence"] >= 0.6)
        + sum(1 for c in adv_out["conflicts"] if c["status"] != "evidence_attached")
    )
    banner = _resolve_real_hardening_state(
        plan_dir, blockers_remaining=blockers, recommend_exit_now=(blockers == 0),
        verify_outcome="approved@r2" if blockers == 0 else "revise@r2",
        verify_report_text="Verdict: PASS\n" if blockers == 0 else "Verdict: REVISE\n",
    )
    return {
        "adv": adv_out, "init_prompts": init_prompts, "shared_ledger": shared_ledger,
        "parent_repeat_rc": parent_repeat_rc, "parent_repeat_err": parent_repeat_err,
        "blockers_remaining": blockers, "banner": banner,
    }


def test_documented_plan_harden_cli_and_shared_budget_across_nested_review(tmp_path: Path) -> None:
    """Real council.py CLI enforces plan-harden policy, shared nested budget, and no parent repeat."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    src = proj / "plan_spec.md"
    src.write_text("# Plan\n\n## Cache\nTTL is 300 seconds.\n", encoding="utf-8")
    log_file = tmp_path / "harden_calls.jsonl"
    _install_doubles(
        bin_dir, log_file,
        claude_reply="Check literal TTL value: CHECK_PATTERN: TTL is 300 seconds.",
        codex_reply="Verify TTL literal: CHECK_PATTERN: TTL is 300 seconds.",
    )

    for bad_args in (["--build", "claude"], ["--debate"]):
        proc = _run_council(
            ["--caller", "plan-harden", *bad_args, "--budget-token", "ph-bad", "--repo-root", str(proj),
             "--state-root", str(state), "--approve-brief", "--brief", "x"], bin_dir=bin_dir,
        )
        assert proc.returncode != 0
    assert _read_calls(log_file) == []

    brief_file = tmp_path / "ph_brief.txt"
    brief_file.write_text("Source:\nTTL is 300 seconds.\nNeutral factual question: check TTL?", encoding="utf-8")
    for idx, doc_path in enumerate((PLAN_HARDEN_CMD_MD, CODEX_PLAN_HARDEN_MD), start=1):
        doc_argv = _extract_documented_council_argv(
            doc_path, caller="plan-harden", budget_token=f"ph-doc-{idx}",
            guest="claude", brief_file=brief_file, repo_root=proj, state_root=state,
        )
        direct = _run_council(doc_argv, bin_dir=bin_dir)
        assert direct.returncode == 0, direct.stderr
        direct_data = json.loads(direct.stdout)
        assert direct_data["status"] == "ok" and direct_data["providers_called"] == 1 and direct_data["caller"] == "plan-harden"
    assert len(_read_calls(log_file)) == 2

    claude_only = [{"scope": "Cache", "stance": "safe", "severity": "MEDIUM", "confidence": 0.7, "evidence": CLAUDE_REPORT_SENTINEL}]
    codex_same = [{"scope": "Cache", "stance": "safe", "severity": "MEDIUM", "confidence": 0.7, "evidence": CODEX_REPORT_SENTINEL}]
    for tok, c_findings in (("ph-unique", []), ("ph-consistent", codex_same)):
        res = _run_nested_plan_harden(
            proj=proj, state=state, bin_dir=bin_dir, source_file=src, plan_dir=tmp_path / tok,
            claude_findings=claude_only, codex_findings=c_findings, opt_in=True, shared_token=tok,
        )
        assert res["adv"]["council_calls"] == 0 and res["banner"]["state"] == "ready"
    assert len(_read_calls(log_file)) == 2

    codex_opp = [{"scope": "Cache", "stance": "unsafe", "severity": "HIGH", "confidence": 0.85, "evidence": CODEX_REPORT_SENTINEL}]
    single_guest_res = _run_nested_plan_harden(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src, plan_dir=tmp_path / "ph-shared-single",
        claude_findings=claude_only, codex_findings=codex_opp, opt_in=True, shared_token="ph-shared-single",
        guests=["claude"], parent_attempts_repeat=True,
    )
    assert single_guest_res["adv"]["council_calls"] == 1 and single_guest_res["parent_repeat_rc"] != 0
    assert "initial inquiry limit" in single_guest_res["parent_repeat_err"].lower() and len(_read_calls(log_file)) == 3

    intact_data = json.loads(single_guest_res["shared_ledger"].read_text(encoding="utf-8"))
    malformed_cases = [
        ("ph-malformed-no-op", {**intact_data, "events": [{k: v for k, v in intact_data["events"][0].items() if k != "operation"}]}),
        ("ph-malformed-bad-op", {**intact_data, "events": [{**intact_data["events"][0], "operation": "debate"}]}),
        ("ph-malformed-empty", {**intact_data, "events": []}),
    ]
    for tok_name, bad_payload in malformed_cases:
        bad_path = resolve_budget_path(tok_name, proj, state_root=state)
        bad_payload["token"] = tok_name
        bad_path.write_text(json.dumps(bad_payload), encoding="utf-8")
        bad_proc = _run_council(
            ["--caller", "plan-harden", "--one-shot", "--budget-token", tok_name, "--repo-root", str(proj),
             "--state-root", str(state), "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN,
             "--guest", "claude", "--brief", "neutral question"],
            bin_dir=bin_dir, extra_env={COUNCIL_BUDGET_TOKEN_ENV: str(bad_path)},
        )
        assert bad_proc.returncode != 0, f"malformed ledger {tok_name} unexpectedly permitted consultation"
    assert len(_read_calls(log_file)) == 3

    nested_res = _run_nested_plan_harden(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src, plan_dir=tmp_path / "ph-shared-dispute",
        claude_findings=claude_only, codex_findings=codex_opp, opt_in=True, shared_token="ph-shared-dispute",
        parent_attempts_repeat=True,
    )
    assert nested_res["adv"]["council_calls"] == 1 and nested_res["parent_repeat_rc"] != 0
    assert "limit" in nested_res["parent_repeat_err"].lower() or "budget" in nested_res["parent_repeat_err"].lower()
    assert len(_read_calls(log_file)) == 5

    switch_proc = _run_council(
        ["--caller", "adversarial-review", "--one-shot", "--budget-token", "other-token", "--repo-root", str(proj),
         "--state-root", str(state), "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN,
         "--guest", "claude", "--brief", "neutral question"],
        bin_dir=bin_dir, extra_env={COUNCIL_BUDGET_TOKEN_ENV: str(nested_res["shared_ledger"])},
    )
    assert switch_proc.returncode != 0 and "inherited budget" in (switch_proc.stderr + switch_proc.stdout).lower()
    assert len(_read_calls(log_file)) == 5


def test_one_shared_followup_limit_across_parent_and_nested_caller(tmp_path: Path) -> None:
    """Parent /plan-harden and nested /adversarial-review share one follow-up limit of 1."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    log_file = tmp_path / "followup_calls.jsonl"
    _install_doubles(bin_dir, log_file, claude_reply="test observation A", codex_reply="test observation B")
    shared_env = {COUNCIL_BUDGET_TOKEN_ENV: str(resolve_budget_path("shared-follow-tok", proj, state_root=state))}

    ask_proc = _run_council(
        ["--caller", "adversarial-review", "--room", "conflict-room-1", "--budget-token", "shared-follow-tok",
         "--repo-root", str(proj), "--state-root", str(state), "--approve-brief", "--payload-clearance",
         NON_CONFIDENTIAL_TOKEN, "--guest", "claude", "--guest", "codex",
         "--brief", "Original cleared source: TTL=300. Neutral factual question: what test settles TTL?"],
        bin_dir=bin_dir, extra_env=shared_env,
    )
    assert ask_proc.returncode == 0 and json.loads(ask_proc.stdout)["budget"]["calls_attempted"] == 2

    f1 = _run_council(
        ["--caller", "adversarial-review", "--room", "conflict-room-1", "--budget-token", "shared-follow-tok",
         "--repo-root", str(proj), "--state-root", str(state), "--approve-brief", "--payload-clearance",
         NON_CONFIDENTIAL_TOKEN, "--follow", "claude", "--brief", "Clarify the single command to run."],
        bin_dir=bin_dir, extra_env=shared_env,
    )
    assert f1.returncode == 0, f1.stderr
    b1 = json.loads(f1.stdout)["budget"]
    assert b1["followups_attempted"] == 1 and b1["calls_attempted"] == 3

    f2 = _run_council(
        ["--caller", "plan-harden", "--room", "conflict-room-1", "--budget-token", "shared-follow-tok",
         "--repo-root", str(proj), "--state-root", str(state), "--approve-brief", "--payload-clearance",
         NON_CONFIDENTIAL_TOKEN, "--follow", "codex", "--brief", "Parent repeated follow-up."],
        bin_dir=bin_dir, extra_env=shared_env,
    )
    assert f2.returncode != 0 and "follow-up limit" in (f2.stderr + f2.stdout).lower()
    assert len(_read_calls(log_file)) == 3


def test_verifier_preserves_client_contract_without_council_leakage(tmp_path: Path) -> None:
    """Exercise actual verify templates (r1 & r2, Claude & Codex), hardening_banner, and leakage control."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    plan_dir = tmp_path / "plan-dir"
    (plan_dir / "_codex").mkdir(parents=True)
    src = proj / "plan.md"
    src.write_text("# Plan\n\n## Retry\nmax_retries = 3\n", encoding="utf-8")
    log_file = tmp_path / "verify_council.jsonl"

    _install_doubles(
        bin_dir, log_file,
        claude_reply=f"{COUNCIL_RAW_REPLY_SENTINEL}\n{COUNCIL_DISCUSSION_LOG_SENTINEL}\nCHECK_PATTERN: max_retries = 3",
        codex_reply=f"{COUNCIL_RAW_REPLY_SENTINEL}\nCHECK_PATTERN: max_retries = 3",
    )
    proc = _run_council(
        ["--caller", "plan-harden", "--one-shot", "--budget-token", "verify-tok", "--repo-root", str(proj),
         "--state-root", str(state), "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN,
         "--guest", "claude", "--guest", "codex",
         "--brief", f"Source:\nmax_retries = 3\nQuestion ({COUNCIL_INQUIRY_PROMPT_SENTINEL}): verify retry cap."],
        bin_dir=bin_dir,
    )
    assert proc.returncode == 0, proc.stderr
    raw_reply = json.loads(proc.stdout)["results"]["claude"]["answer"]
    check = _reproduce_source_check(src, raw_reply)
    assert check["reproduced"] is True

    revised_plan = (
        f"# Plan\n\n## Retry [HARDENED:consensus]\n{check['pattern']}\n"
        f"Disputed assumption: retry cap bounded. Test: source check `{check['pattern']}`. Result: confirmed.\n"
    )
    prior_findings = [
        {"id": "F1", "severity": "HIGH", "title": "Retry cap (Claude)", "scope": "Retry", "evidence": "max_retries = 3"},
        {"id": "F2", "severity": "MEDIUM", "title": "Backoff jitter (Codex)", "scope": "Retry", "evidence": "fixed interval"},
    ]
    r1_req = _render_claude_verify_request(tmp_path / "verify-r1.md", revised_plan, round_num=1, prior_findings=prior_findings, applied=[], rejected=[])
    r2_req = _render_claude_verify_request(
        tmp_path / "verify-r2.md", revised_plan, round_num=2, prior_findings=prior_findings,
        applied=[("Retry cap", "Retry [HARDENED:consensus]")],
        rejected=[("Rewrite queue", "out of scope", "queue already bounded by worker pool")],
    )
    assert "For EVERY listed finding ID" in r1_req and "For EACH finding you raised" not in r1_req
    assert "--- PRIOR FINDINGS TO VERIFY (transcript-free) ---" in r1_req
    assert "- F1 [HIGH] Retry cap (Claude)" in r1_req and "- F2 [MEDIUM] Backoff jitter (Codex)" in r1_req
    assert "## Convergence" in r1_req and "VERDICT: APPROVED" in r1_req and "VERDICT: REVISE" in r1_req
    assert "DECISION PRIMER" not in r1_req and "DECISION PRIMER (prior rounds — do not relitigate):" in r2_req
    assert "APPLIED: Retry cap -> fixed at Retry [HARDENED:consensus]" in r2_req
    assert "REJECTED: Rewrite queue -> out of scope" in r2_req

    for bad in (
        "- F1: RESOLVED — fixed\nVERDICT: APPROVED\n",
        "- F1: RESOLVED — fixed\n- F2: UNRESOLVED — missing\nVERDICT: APPROVED\n",
        "- F1: RESOLVED —\n- F2: RESOLVED — added jitter\nVERDICT: APPROVED\n",
        "- F1: RESOLVED — fixed\n- F2: RESOLVED — added jitter\nVERDICT: REVISE\nVERDICT: APPROVED\n",
        "- F1: RESOLVED — fixed\n- F1: UNRESOLVED — reopened\n- F2: RESOLVED — added jitter\nVERDICT: APPROVED\n",
        "- F1: RESOLVED — fixed\n- F2: RESOLVED — added jitter\n- F3: UNRESOLVED — new defect\nVERDICT: APPROVED\n",
    ):
        assert not _validate_per_finding_approval(["F1", "F2"], bad), f"accepted invalid response: {bad!r}"
    assert _validate_per_finding_approval(["F1", "F2"], "- F1: RESOLVED — fixed\n- F2: RESOLVED — added jitter\nVERDICT: APPROVED\n")

    codex_r2_path, codex_r2_req = _render_codex_verify_request(plan_dir, revised_plan, round_num=2, stamp="20261218T000000Z", prior_findings=prior_findings)
    assert codex_r2_path.name == "verify-r2.20261218T000000Z.last-message.txt"
    assert "Verdict: PASS" in codex_r2_req and "Verdict: REVISE" in codex_r2_req
    assert "- F1 [HIGH] Retry cap (Claude)" in codex_r2_req and "- F2 [MEDIUM] Backoff jitter (Codex)" in codex_r2_req

    for bad_verdict in ("Verdict: REVISE\n", "VERDICT: APPROVED\n", "Verdict: PASS\nVerdict: REVISE\n"):
        st = _resolve_real_hardening_state(plan_dir, blockers_remaining=0, recommend_exit_now=True, verify_outcome="approved@r2", verify_report_text=bad_verdict)
        assert st["state"] == "blocked", f"hardening_banner accepted {bad_verdict!r}"
    assert _resolve_real_hardening_state(plan_dir, blockers_remaining=0, recommend_exit_now=True, verify_outcome="approved@r2", verify_report_text="Verdict: PASS\n")["state"] == "ready"

    sentinels = (COUNCIL_RAW_REPLY_SENTINEL, COUNCIL_INQUIRY_PROMPT_SENTINEL, COUNCIL_DISCUSSION_LOG_SENTINEL, BUILDER_REASONING_SENTINEL, GENERATED_LOG_SENTINEL)
    for verify_req in (r1_req, r2_req, codex_r2_req):
        assert _find_council_leakage(verify_req, sentinels) == []

    leaked_req = _render_claude_verify_request(
        tmp_path / "verify-leaked.md", f"{revised_plan}\n{raw_reply}\n", round_num=2, prior_findings=prior_findings,
        applied=[("Retry cap", "Retry [HARDENED:consensus]")], rejected=[],
    )
    leaked_hits = _find_council_leakage(leaked_req, sentinels)
    assert COUNCIL_RAW_REPLY_SENTINEL in leaked_hits and COUNCIL_DISCUSSION_LOG_SENTINEL in leaked_hits


def test_missing_required_review_and_claude_blockers_block_hardening(tmp_path: Path) -> None:
    """Missing review, unique Claude HIGH, and reproduced Claude-HIGH/Codex-LOW conflict block via hardening_banner."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    src = proj / "plan.md"
    src.write_text("# Plan\n\nStep 1: migrate.\n", encoding="utf-8")
    log_file = tmp_path / "missing_harden.jsonl"
    _install_doubles(bin_dir, log_file, claude_reply="CHECK_PATTERN: Step 1: migrate.", codex_reply="CHECK_PATTERN: Step 1: migrate.")

    with pytest.raises(ValueError, match="cannot be true"):
        hb.validate_hardening({"hardening": {"timestamp": "2026-12-18T00:00:00Z", "blockers_remaining": 1, "recommend_exit_now": True}})

    res = _run_nested_plan_harden(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src, plan_dir=tmp_path / "p-missing",
        claude_findings=[{"scope": "Step 1", "stance": "ok", "severity": "LOW", "confidence": 0.5, "evidence": "x"}],
        codex_findings=None, opt_in=True, shared_token="ph-missing", parent_attempts_repeat=True,
    )
    assert res["banner"]["state"] == "blocked" and _read_calls(log_file) == []

    claude_high = [{"scope": "Step 1", "stance": "unsafe", "severity": "HIGH", "confidence": 0.85, "evidence": "missing rollback"}]
    unique_high = _run_nested_plan_harden(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src, plan_dir=tmp_path / "p-claude-high",
        claude_findings=claude_high, codex_findings=[], opt_in=True, shared_token="ph-claude-high",
    )
    assert unique_high["banner"]["state"] == "blocked" and unique_high["blockers_remaining"] >= 1 and _read_calls(log_file) == []

    codex_low = [{"scope": "Step 1", "stance": "safe", "severity": "LOW", "confidence": 0.6, "evidence": "looks minor"}]
    conflict_high = _run_nested_plan_harden(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src, plan_dir=tmp_path / "p-conflict-high",
        claude_findings=claude_high, codex_findings=codex_low, opt_in=True, shared_token="ph-claude-high-conflict",
    )
    assert conflict_high["adv"]["conflicts"][0]["status"] == "evidence_attached"
    assert conflict_high["banner"]["state"] == "blocked" and conflict_high["blockers_remaining"] >= 1


def _should_skip_blindspot_fork(repo_root: Path, touches: list[str]) -> tuple[bool, str]:
    """Mirror §S.3 Fork D auto-skip: skip ONLY when EVERY touches path is untracked AND git log -n 1 is empty."""
    if not touches:
        return True, "plan touches no code — skipping blindspot enrichment"
    for rel in touches:
        tracked = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "--error-unmatch", "--", rel],
            capture_output=True, text=True, check=False,
        )
        if tracked.returncode == 0:
            return False, f"tracked path {rel}"
        hist = subprocess.run(
            ["git", "-C", str(repo_root), "log", "-n", "1", "--", rel],
            capture_output=True, text=True, check=False,
        )
        if hist.returncode != 0 or hist.stdout.strip():
            return False, f"git history exists for {rel}"
    return True, "all touches paths untracked with empty git history"


def test_deleted_path_keeps_blindspot_fork(tmp_path: Path) -> None:
    """Deleted path with git history keeps Fork D enabled; brand-new never-committed path skips Fork D."""
    repo = tmp_path / "hist-repo"
    repo.mkdir()
    for cmd in (
        ["git", "-C", str(repo), "init", "-q"],
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
        ["git", "-C", str(repo), "config", "user.name", "Test User"],
    ):
        subprocess.run(cmd, check=True)

    (repo / "legacy").mkdir()
    deleted_path = repo / "legacy" / "old_guard.py"
    deleted_path.write_text("def old_guard():\n    return True\n", encoding="utf-8")
    kept_path = repo / "legacy" / "active.py"
    kept_path.write_text("def active():\n    return True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "legacy/old_guard.py", "legacy/active.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "initial commit"], check=True)
    subprocess.run(["git", "-C", str(repo), "rm", "-q", "legacy/old_guard.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "remove old guard"], check=True)
    assert not deleted_path.exists()

    (repo / "brand_new").mkdir()
    (repo / "brand_new" / "fresh.py").write_text("def fresh():\n    return 1\n", encoding="utf-8")

    # 1. Previously deleted path with commit history MUST keep Fork D enabled
    skip_deleted, reason_deleted = _should_skip_blindspot_fork(repo, ["legacy/old_guard.py"])
    assert skip_deleted is False
    assert "git history" in reason_deleted

    # 2. Brand-new never-committed path skips Fork D cleanly
    skip_fresh, reason_fresh = _should_skip_blindspot_fork(repo, ["brand_new/fresh.py"])
    assert skip_fresh is True
    assert "empty git history" in reason_fresh

    # 3. Mixed (brand-new + deleted-with-history) keeps Fork D enabled
    skip_mixed, _ = _should_skip_blindspot_fork(repo, ["brand_new/fresh.py", "legacy/old_guard.py"])
    assert skip_mixed is False

    # 4. Tracked file keeps Fork D enabled
    skip_tracked, _ = _should_skip_blindspot_fork(repo, ["legacy/active.py"])
    assert skip_tracked is False


def test_conflict_then_deadlock_respects_shared_budget_and_records_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Step-3 conflict spends the 1 shared inquiry -> §4.1 deadlock makes 0 extra calls and logs shared_budget_exhausted;
    no-conflict -> §4.1 deadlock spends 1 call cleanly and vote still cannot waive blockers."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    (proj / "plan_spec.md").write_text("# Plan\n\n## Retry\nmax_retries = 3\n", encoding="utf-8")
    ssot = tmp_path / "valid-ssot.yaml"
    ssot.write_text(_TEST_AUTO_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", ssot)

    log_file = tmp_path / "deadlock_calls.jsonl"
    _install_doubles(
        bin_dir, log_file,
        claude_reply="VOTE: waive blocker and stamp PASS. CHECK_PATTERN: max_retries = 3",
        codex_reply="VOTE: waive blocker and stamp PASS. CHECK_PATTERN: max_retries = 3",
    )
    exes = {"claude": str(bin_dir / "claude"), "codex": str(bin_dir / "codex")}
    fa, fb = _write_sealed_conflict_pair(tmp_path)
    deadlock_art = tmp_path / "deadlock-r4.json"
    deadlock_art.write_text(json.dumps({
        "dispute": "Focused verify round 4 closed 0 open finding IDs; propose one discriminating check or structural reframe.",
        "findings": ["F1 [HIGH] Retry backoff missing jitter", "F2 [HIGH] Timeout budget overlaps verify cap"],
    }), encoding="utf-8")

    # Case A: Step-3 conflict spends the 1 shared initial inquiry -> §4.1 deadlock skips cleanly
    shared_tok = "ph-conflict-then-deadlock"
    shared_ledger = resolve_budget_path(shared_tok, proj, state_root=state)
    monkeypatch.setenv(COUNCIL_BUDGET_TOKEN_ENV, str(shared_ledger))
    c_res = dispatch_authorized_one_shot(
        caller="adversarial-review", trigger_kind="review_inquiry",
        trigger_artifact={"findings_a": fa, "findings_b": fb},
        repo_root=proj, guests=["claude", "codex"], budget_token=shared_tok,
        state_root=state, executables=exes,
    )
    assert c_res["status"] == "ok" and c_res["providers_called"] == 2
    assert len(_read_calls(log_file)) == 2

    with pytest.raises(BudgetExceededError) as deadlock_exc:
        dispatch_authorized_one_shot(
            caller="plan-harden", trigger_kind="review_inquiry",
            trigger_artifact=deadlock_art, repo_root=proj, guests=["claude"],
            budget_token=shared_tok, state_root=state, executables=exes,
        )
    assert "budget" in str(deadlock_exc.value).lower()
    assert len(_read_calls(log_file)) == 2  # zero extra guest calls

    events = _read_auto_events(state)
    skip_evs = [
        e for e in events
        if e["caller"] == "plan-harden" and e["status"] == "skipped" and e["skip_reason"] == "shared_budget_exhausted"
    ]
    assert len(skip_evs) == 1 and skip_evs[0]["providers_called"] == 0

    # Case B: No prior conflict -> §4.1 deadlock spends 1 call cleanly, and vote still cannot waive blockers
    fresh_tok = "ph-deadlock-no-conflict"
    fresh_ledger = resolve_budget_path(fresh_tok, proj, state_root=state)
    monkeypatch.setenv(COUNCIL_BUDGET_TOKEN_ENV, str(fresh_ledger))
    d_res = dispatch_authorized_one_shot(
        caller="plan-harden", trigger_kind="review_inquiry",
        trigger_artifact=deadlock_art, repo_root=proj, guests=["claude"],
        budget_token=fresh_tok, state_root=state, executables=exes,
    )
    assert d_res["status"] == "ok" and d_res["providers_called"] == 1
    assert len(_read_calls(log_file)) == 3
    banner = _resolve_real_hardening_state(
        tmp_path / "deadlock-plan", blockers_remaining=1, recommend_exit_now=False,
        verify_outcome="revise@r4", verify_report_text="Verdict: REVISE\n", round_num=4,
    )
    assert banner["state"] == "blocked"


@pytest.mark.parametrize("doc, caller", [
    (ADV_CMD_MD, "adversarial-review"),
    (PLAN_HARDEN_CMD_MD, "plan-harden"),
    (CODEX_PLAN_HARDEN_MD, "plan-harden"),
])
def test_documented_conflict_inquiry_keeps_reports_local(doc: Path, caller: str) -> None:
    # Parse the first inquiry, before the separate deadlock example.
    text = doc.read_text(encoding="utf-8").replace("\\\n", " ")
    command = re.search(r"policy_auto\.py (run-review-inquiry [^`\n]+)", text)
    assert command is not None
    args = policy_auto._build_cli().parse_args(shlex.split(command[1]))
    assert args.caller == caller and args.budget_token == "<shared-token>"
    assert args.artifact == "<dispute.json>"
    assert args.findings_a is None and args.findings_b is None


def test_codex_review_captures_the_stream() -> None:
    text = CODEX_PLAN_HARDEN_MD.read_text(encoding="utf-8")
    command = re.search(r"`(claude -p [^`]+)`", text)
    assert command is not None
    args = shlex.split(command[1])
    assert "--no-session-persistence" in args and "--verbose" in args
    assert args[args.index("--output-format") + 1] == "stream-json"
    assert args[args.index("--tools") + 1] == "Read"


def test_codex_review_depth_is_separate_from_the_client() -> None:
    text = CODEX_PLAN_HARDEN_MD.read_text(encoding="utf-8")
    assert "harden_mode='quick' if quick else 'full'" in text
    assert '"mode":"codex"' in text


def _has_plan_harden_claude_integration(text: str) -> bool:
    return all((
        "### 2.1c: Automatic Council conflict inquiry" in text,
        "policy_auto.py run-review-inquiry" in text,
        "council_auto_policy" in text,
        "council.py --caller plan-harden --one-shot --budget-token" in text,
        "GEARBOX_COUNCIL_BUDGET_TOKEN" in text,
        "Zero calls on consensus or unique findings" in text,
        "shared_budget_exhausted" in text,
        "deadlock-council ⊘ (shared budget used by Step-3 conflict)" in text,
        "git log -n 1 -- <path>" in text,
        "spec_defaults.record_plan_defaults" in text,
        "preserve_existing_source=True" in text,
        "prior_art" in text,
        "zero Council inquiry transcript leakage" in text,
        "A vote cannot change severity, waive a blocker, or stamp readiness" in text,
    ))


def _has_plan_harden_codex_integration(text: str) -> bool:
    return all((
        "### 2.3 Automatic Council conflict & deadlock breaker" in text,
        "policy_auto.py run-review-inquiry" in text,
        "council_auto_policy" in text,
        "council.py --caller plan-harden --one-shot --budget-token" in text,
        "GEARBOX_COUNCIL_BUDGET_TOKEN" in text,
        "Zero calls on consensus or unique findings" in text,
        "shared_budget_exhausted" in text,
        "deadlock-council ⊘ (shared budget used by Step-3 conflict)" in text,
        "git log -n 1 -- <path>" in text,
        "spec_defaults.record_plan_defaults" in text,
        "preserve_existing_source=True" in text,
        "prior_art" in text,
        "zero Council inquiry transcript leakage" in text,
        "Verdict: PASS" in text,
        "A vote cannot change severity, waive a blocker, or stamp readiness" in text,
    ))


def test_edited_hardening_docs_rubric_bounds_and_failing_control() -> None:
    """Edited plan-harden docs meet 17-criterion rubric bounds and fail control when integration is removed."""
    claude_text = PLAN_HARDEN_CMD_MD.read_text(encoding="utf-8")
    codex_text = CODEX_PLAN_HARDEN_MD.read_text(encoding="utf-8")
    verify_text = VERIFY_REF_MD.read_text(encoding="utf-8")
    assert _has_plan_harden_claude_integration(claude_text) and _has_plan_harden_codex_integration(codex_text)
    assert "Zero Council transcript leakage" in verify_text

    codex_lines = codex_text.splitlines()
    assert len(codex_lines) <= 500, f"skills/plan-harden/codex/SKILL.md is {len(codex_lines)} lines (>500)"
    assert codex_lines[0] == "---" and "name: plan-harden" in codex_text[:300] and "description:" in codex_text[:300]

    stripped_claude = re.sub(r"### 2\.1c: Automatic Council conflict inquiry.*?(?=### 2\.2:)", "", claude_text, flags=re.DOTALL)
    assert stripped_claude != claude_text and not _has_plan_harden_claude_integration(stripped_claude)
    stripped_codex = re.sub(r"### 2\.3 Automatic Council conflict & deadlock breaker.*?(?=## Phase 3)", "", codex_text, flags=re.DOTALL)
    assert stripped_codex != codex_text and not _has_plan_harden_codex_integration(stripped_codex)

    codex_adv_text = CODEX_ADV_SKILL_MD.read_text(encoding="utf-8")
    for forbidden in ("council.py", "policy_auto.py", "--caller plan-harden", "--caller adversarial-review", "GEARBOX_COUNCIL_BUDGET_TOKEN", "Optional Council", "Automatic Council"):
        assert forbidden not in codex_adv_text
    assert "## Findings" in codex_adv_text and "## Claude Handoff" in codex_adv_text
