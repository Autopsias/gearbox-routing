#!/usr/bin/env python3
"""Tests for S08/S09 ADVERSARIAL: automatic SSOT-governed Council conflict inquiry in /adversarial-review."""
from __future__ import annotations

import copy
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
COUNCIL_PY = SCRIPT_DIR / "council.py"
POLICY_AUTO_PY = SCRIPT_DIR / "policy_auto.py"
ADV_CMD_MD = REPO_ROOT / "commands" / "adversarial-review.md"
VERIFY_REF_MD = REPO_ROOT / "references" / "adversarial-review" / "plan-revision-and-verify-loop.md"
CODEX_ADV_SKILL_MD = REPO_ROOT / "skills" / "adversarial-review" / "codex" / "SKILL.md"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import policy_auto  # noqa: E402
import providers  # noqa: E402
from policy_auto import AUTO_EVENTS_FILENAME, PolicyAutoSkipError, dispatch_authorized_one_shot  # noqa: E402
from providers import (  # noqa: E402
    COUNCIL_RECURSION_GUARD_ENV, DEFAULT_MODELS, NON_CONFIDENTIAL_TOKEN, PrivacyGateError,
)

CLAUDE_REPORT_SENTINEL = "PRIOR_CLAUDE_REPORT_SENTINEL_991"
CODEX_REPORT_SENTINEL = "PRIOR_CODEX_REPORT_SENTINEL_992"
BUILDER_REASONING_SENTINEL = "BUILDER_REASONING_SENTINEL_993"
GENERATED_LOG_SENTINEL = "GENERATED_LOG_SENTINEL_994"


def _write_guest_double(
    path: Path, *, guest: str, model: str, log_file: Path, reply_text: str, sleep_s: float = 0.0,
) -> str:
    """Create a local executable guest double that logs calls and returns deterministic JSON."""
    src = f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path

argv = sys.argv[1:]
prompt = sys.stdin.read()
entry = {{
    "guest": {guest!r},
    "argv": argv,
    "prompt": prompt,
    "recursion_env": os.environ.get({COUNCIL_RECURSION_GUARD_ENV!r}),
}}
with open({str(log_file)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(entry) + "\\n")

if {sleep_s!r} > 0:
    time.sleep({sleep_s!r})

ans = {reply_text!r}
sid = "sid-{guest}"
if {guest!r} == "claude":
    print(json.dumps({{
        "type": "result", "subtype": "success", "is_error": False,
        "session_id": sid, "result": ans,
        "modelUsage": {{{model!r}: {{"inputTokens": 12, "outputTokens": 24}}}},
    }}))
else:
    if "-o" in argv:
        Path(argv[argv.index("-o") + 1]).write_text(ans, encoding="utf-8")
    events = [
        {{"type": "thread.started", "thread_id": sid, "model": {model!r}}},
        {{"type": "turn.started", "thread_id": sid, "turn_id": "t1"}},
        {{"type": "item.completed", "thread_id": sid, "turn_id": "t1", "item": {{"id": "i1", "type": "agent_message", "text": ans, "model": {model!r}}}}},
        {{"type": "turn.completed", "thread_id": sid, "turn_id": "t1", "model": {model!r}}},
    ]
    print("\\n".join(json.dumps(e) for e in events))
"""
    path.write_text(src, encoding="utf-8")
    os.chmod(path, 0o700)
    return str(path)


def _read_calls(log_file: Path) -> list[dict[str, Any]]:
    if not log_file.exists():
        return []
    return [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _run_council(
    argv: list[str], *, bin_dir: Path, extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env.pop(COUNCIL_RECURSION_GUARD_ENV, None)
    env.pop("GEARBOX_COUNCIL_BUDGET_TOKEN", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(COUNCIL_PY), *argv],
        capture_output=True, text=True, check=False, env=env,
    )


def _make_workspace(tmp_path: Path) -> tuple[Path, Path, Path]:
    proj = tmp_path / "proj"
    proj.mkdir()
    state = tmp_path / "private_state"
    state.mkdir(mode=0o700)
    os.chmod(state, 0o700)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    return proj, state, bin_dir


def _install_doubles(
    bin_dir: Path, log_file: Path, *, claude_reply: str, codex_reply: str, sleep_s: float = 0.0,
) -> None:
    _write_guest_double(
        bin_dir / "claude", guest="claude", model=DEFAULT_MODELS["claude"],
        log_file=log_file, reply_text=claude_reply, sleep_s=sleep_s,
    )
    _write_guest_double(
        bin_dir / "codex", guest="codex", model=DEFAULT_MODELS["codex"],
        log_file=log_file, reply_text=codex_reply, sleep_s=sleep_s,
    )


def _classify_findings(
    claude_findings: list[dict[str, Any]], codex_findings: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Classify sealed initial findings into consensus, unique, and material conflicts."""
    by_scope_codex = {f["scope"]: f for f in codex_findings}
    matched_codex: set[str] = set()
    out: dict[str, list[dict[str, Any]]] = {"consensus": [], "claude_unique": [], "codex_unique": [], "conflicts": []}
    for cf in claude_findings:
        xf = by_scope_codex.get(cf["scope"])
        if xf is None:
            out["claude_unique"].append(copy.deepcopy(cf))
            continue
        matched_codex.add(cf["scope"])
        if cf["stance"] != xf["stance"]:
            out["conflicts"].append({"scope": cf["scope"], "claude": copy.deepcopy(cf), "codex": copy.deepcopy(xf)})
        else:
            out["consensus"].append({"scope": cf["scope"], "claude": copy.deepcopy(cf), "codex": copy.deepcopy(xf)})
    for xf in codex_findings:
        if xf["scope"] not in matched_codex:
            out["codex_unique"].append(copy.deepcopy(xf))
    return out


def _extract_documented_council_argv(
    md_path: Path, *, caller: str, budget_token: str, guest: str, brief_file: Path, repo_root: Path, state_root: Path,
) -> list[str]:
    """Extract the documented council.py CLI invocation from a markdown doc and bind placeholders."""
    m = re.search(rf"`python3 ~/\.claude/skills/council/scripts/council\.py (--caller {re.escape(caller)} [^`]+)`", md_path.read_text(encoding="utf-8"))
    assert m is not None, f"documented council.py command for {caller!r} missing from {md_path}"
    raw_args = m.group(1).replace("<shared-token>", budget_token).replace("<guest>", guest).replace("<cleared-brief-file>", str(brief_file))
    return [*shlex.split(raw_args), "--repo-root", str(repo_root), "--state-root", str(state_root)]


def _reproduce_source_check(source_file: Path, proposed_check: str) -> dict[str, Any]:
    """Reproduce a proposed observation directly against the source file on disk."""
    text = source_file.read_text(encoding="utf-8")
    m = re.search(r"CHECK_PATTERN:\s*([^\n]+)", proposed_check)
    if not m:
        return {"reproduced": False, "outcome": "inconclusive", "detail": "no checkable pattern proposed"}
    pattern = m.group(1).strip()
    matched = pattern in text
    return {"reproduced": matched, "outcome": "confirmed" if matched else "inconclusive", "pattern": pattern}


def _run_conflict_workflow(
    *, proj: Path, state: Path, bin_dir: Path, source_file: Path,
    claude_findings: list[dict[str, Any]] | None, codex_findings: list[dict[str, Any]] | None,
    opt_in: bool, budget_token: str, guests: list[str] | None = None,
    timeout_s: int = 30, extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Execute the 3-stage /adversarial-review conflict inquiry using real council.py CLI."""
    # Stage 1: require both independent initial reviews and seal immutable copies first
    if claude_findings is None or codex_findings is None:
        return {
            "readiness": "blocked", "verdict": "NEEDS ATTENTION",
            "missing_required_review": True, "council_calls": 0, "conflicts": [],
        }
    sealed_claude = copy.deepcopy(claude_findings)
    sealed_codex = copy.deepcopy(codex_findings)
    buckets = _classify_findings(sealed_claude, sealed_codex)
    source_text = source_file.read_text(encoding="utf-8")

    # Stage 2: opted-in material conflict inquiry only (cleared source + neutral factual question)
    conflict_records: list[dict[str, Any]] = []
    council_calls = 0
    for conflict in buckets["conflicts"]:
        rec: dict[str, Any] = {
            "scope": conflict["scope"],
            "original_claude": copy.deepcopy(conflict["claude"]),
            "original_codex": copy.deepcopy(conflict["codex"]),
            "status": "unresolved",
            "evidence": None,
        }
        if opt_in:
            neutral_brief = (
                f"Original cleared source ({source_file.name}):\n{source_text}\n\n"
                f"Neutral factual question: On scope {conflict['scope']}, what single observation or check "
                "against this source would settle whether retries are bounded?"
            )
            argv = [
                "--caller", "adversarial-review", "--one-shot",
                "--budget-token", budget_token, "--repo-root", str(proj), "--state-root", str(state),
                "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN,
                "--timeout-s", str(timeout_s), "--brief", neutral_brief,
            ]
            for g in (guests or ["claude", "codex"]):
                argv.extend(["--guest", g])
            proc = _run_council(argv, bin_dir=bin_dir, extra_env=extra_env)
            council_calls += 1
            if proc.returncode == 0:
                payload = json.loads(proc.stdout)
                rec["council_payload"] = payload
                if payload.get("status") == "ok" and payload.get("providers_called", 0) >= 1:
                    first_reply = next(iter(payload["results"].values()))["answer"]
                    check = _reproduce_source_check(source_file, first_reply)
                    rec["evidence"] = check
                    if check["reproduced"]:
                        rec["status"] = "evidence_attached"
                else:
                    rec["evidence"] = {"reproduced": False, "outcome": "preview_or_error"}
            else:
                rec["council_error"] = proc.stderr.strip() or proc.stdout.strip()
        conflict_records.append(rec)

    # Default verdict follows commands/adversarial-review.md Step 4: severity >= HIGH and confidence >= 0.6.
    # Votes never downgrade severity or waive blockers; unresolved conflicts remain visibly open.
    all_findings = sealed_claude + sealed_codex
    has_blocker = any(f["severity"] in ("HIGH", "CRITICAL") and f["confidence"] >= 0.6 for f in all_findings)
    verdict = "NEEDS ATTENTION" if has_blocker else "APPROVE"
    return {
        "readiness": "blocked" if verdict == "NEEDS ATTENTION" else "ready",
        "verdict": verdict,
        "missing_required_review": False,
        "buckets": buckets,
        "conflicts": conflict_records,
        "council_calls": council_calls,
        "sealed_claude": sealed_claude,
        "sealed_codex": sealed_codex,
    }


def test_documented_adversarial_review_cli_policy_and_budget(tmp_path: Path) -> None:
    """Real council.py CLI executes the documented command, enforces policy, and rejects previews."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    log_file = tmp_path / "calls.jsonl"
    _install_doubles(bin_dir, log_file, claude_reply="CHECK_PATTERN: max_retries = 3", codex_reply="CHECK_PATTERN: max_retries = 3")

    # Preview without --guest returns preview with zero provider calls (never accepted as evidence)
    preview = _run_council(
        ["--caller", "adversarial-review", "--one-shot", "--budget-token", "adv-tok-0",
         "--repo-root", str(proj), "--state-root", str(state), "--approve-brief", "--brief", "neutral check"],
        bin_dir=bin_dir,
    )
    assert preview.returncode == 0, preview.stderr
    preview_data = json.loads(preview.stdout)
    assert preview_data["status"] == "preview"
    assert preview_data["providers_called"] == 0
    assert _read_calls(log_file) == []

    # Unauthorized --build and --debate are refused with zero calls
    for bad_flag in ("--debate", "--build"):
        extra = [bad_flag, "claude"] if bad_flag == "--build" else [bad_flag]
        refused = _run_council(
            ["--caller", "adversarial-review", *extra, "--budget-token", "adv-tok-bad",
             "--repo-root", str(proj), "--state-root", str(state), "--approve-brief", "--brief", "x"],
            bin_dir=bin_dir,
        )
        assert refused.returncode != 0
    assert _read_calls(log_file) == []

    # Execute the exact documented command extracted from commands/adversarial-review.md
    brief_file = tmp_path / "adv_brief.txt"
    brief_file.write_text("Original cleared source: max_retries = 3.\nNeutral factual question: check retry cap?", encoding="utf-8")
    doc_argv = _extract_documented_council_argv(
        ADV_CMD_MD, caller="adversarial-review", budget_token="adv-tok-doc",
        guest="claude", brief_file=brief_file, repo_root=proj, state_root=state,
    )
    doc_ok = _run_council(doc_argv, bin_dir=bin_dir)
    assert doc_ok.returncode == 0, doc_ok.stderr
    doc_data = json.loads(doc_ok.stdout)
    assert doc_data["status"] == "ok"
    assert doc_data["providers_called"] == 1
    assert doc_data["mode"] == "one_shot"
    assert doc_data["caller"] == "adversarial-review"
    assert doc_data["room_id"] is None
    assert doc_data["reusable_transcript"] is False
    assert doc_data["results"]["claude"]["session_id"] is None
    assert doc_data["results"]["claude"]["resume_command"] == []

    # Multi-guest (2 named guests) one-shot also leaves no room or resume handles
    ok = _run_council(
        ["--caller", "adversarial-review", "--one-shot", "--budget-token", "adv-tok-1",
         "--repo-root", str(proj), "--state-root", str(state),
         "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN,
         "--guest", "claude", "--guest", "codex", "--brief", "neutral factual question"],
        bin_dir=bin_dir,
    )
    assert ok.returncode == 0, ok.stderr
    data = json.loads(ok.stdout)
    assert data["status"] == "ok"
    assert data["providers_called"] == 2
    assert data["budget"]["calls_attempted"] == 2
    for seat in ("claude", "codex"):
        assert data["results"][seat]["session_id"] is None
        assert data["results"][seat]["resume_command"] == []


def test_conflict_cases_known_disagreement_unique_finding_and_consistent_assessments(tmp_path: Path) -> None:
    """Opted-in inquiry runs only on material conflict, receives cleared source only, and preserves originals."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    src = proj / "retry_worker.py"
    src.write_text("def run():\n    max_retries = 3\n    return max_retries\n", encoding="utf-8")
    log_file = tmp_path / "conflict_calls.jsonl"
    _install_doubles(
        bin_dir, log_file,
        claude_reply="Check whether retry cap is literal: CHECK_PATTERN: max_retries = 3",
        codex_reply="Inspect retry cap assignment: CHECK_PATTERN: max_retries = 3",
    )

    claude_conflict = [{
        "scope": "retry_worker.py:2", "stance": "bounded", "severity": "MEDIUM", "confidence": 0.8,
        "evidence": f"Retry loop is bounded ({CLAUDE_REPORT_SENTINEL})",
    }]
    codex_conflict = [{
        "scope": "retry_worker.py:2", "stance": "unbounded", "severity": "HIGH", "confidence": 0.85,
        "evidence": f"Retry loop looks unbounded ({CODEX_REPORT_SENTINEL})",
    }]

    # 1. Default (opt_in=False) makes zero calls even on a known disagreement
    default_out = _run_conflict_workflow(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src,
        claude_findings=claude_conflict, codex_findings=codex_conflict,
        opt_in=False, budget_token="adv-default",
    )
    assert default_out["council_calls"] == 0
    assert _read_calls(log_file) == []
    assert default_out["conflicts"][0]["status"] == "unresolved"

    # 2. Single unique finding makes zero calls even when opt_in=True
    unique_out = _run_conflict_workflow(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src,
        claude_findings=claude_conflict, codex_findings=[],
        opt_in=True, budget_token="adv-unique",
    )
    assert unique_out["council_calls"] == 0
    assert len(unique_out["buckets"]["claude_unique"]) == 1
    assert _read_calls(log_file) == []

    # 3. Two consistent assessments (consensus) make zero calls even when opt_in=True
    consistent_codex = [{
        "scope": "retry_worker.py:2", "stance": "bounded", "severity": "MEDIUM", "confidence": 0.8,
        "evidence": "Matches retry cap",
    }]
    consensus_out = _run_conflict_workflow(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src,
        claude_findings=claude_conflict, codex_findings=consistent_codex,
        opt_in=True, budget_token="adv-consensus",
    )
    assert consensus_out["council_calls"] == 0
    assert len(consensus_out["buckets"]["consensus"]) == 1
    assert _read_calls(log_file) == []

    # 4. Known disagreement with opt_in=True dispatches real council.py with cleared source only
    dispute_out = _run_conflict_workflow(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src,
        claude_findings=claude_conflict, codex_findings=codex_conflict,
        opt_in=True, budget_token="adv-dispute",
    )
    assert dispute_out["council_calls"] == 1
    calls = _read_calls(log_file)
    assert len(calls) == 2
    for call in calls:
        assert "max_retries = 3" in call["prompt"]
        assert "Neutral factual question" in call["prompt"]
        for forbidden in (CLAUDE_REPORT_SENTINEL, CODEX_REPORT_SENTINEL, BUILDER_REASONING_SENTINEL, GENERATED_LOG_SENTINEL):
            assert forbidden not in call["prompt"]
        assert call["recursion_env"] == "1"

    rec = dispute_out["conflicts"][0]
    assert rec["status"] == "evidence_attached"
    assert rec["evidence"]["reproduced"] is True
    # Both original findings remain intact and visible
    assert rec["original_claude"] == claude_conflict[0]
    assert rec["original_codex"] == codex_conflict[0]


def test_inconclusive_or_timeout_keeps_conflict_unresolved_and_vote_cannot_waive(tmp_path: Path) -> None:
    """Timeout or inconclusive check stays unresolved; guest votes never downgrade severity or waive blockers."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    src = proj / "auth_gate.py"
    src.write_text("def check_token(tok):\n    return tok is not None\n", encoding="utf-8")

    claude_f = [{"scope": "auth_gate.py:2", "stance": "safe", "severity": "LOW", "confidence": 0.7, "evidence": "checked"}]
    codex_f = [{"scope": "auth_gate.py:2", "stance": "unsafe", "severity": "HIGH", "confidence": 0.9, "evidence": "missing sig verify"}]

    # Subcase 1: timeout keeps conflict unresolved and still charges budget
    timeout_log = tmp_path / "timeout_calls.jsonl"
    _install_doubles(bin_dir, timeout_log, claude_reply="late", codex_reply="late", sleep_s=3.0)
    timeout_out = _run_conflict_workflow(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src,
        claude_findings=claude_f, codex_findings=codex_f,
        opt_in=True, budget_token="adv-timeout", timeout_s=1,
    )
    assert timeout_out["conflicts"][0]["status"] == "unresolved"
    assert timeout_out["verdict"] == "NEEDS ATTENTION"
    assert timeout_out["readiness"] == "blocked"
    assert timeout_out["conflicts"][0]["original_claude"] == claude_f[0]
    assert timeout_out["conflicts"][0]["original_codex"] == codex_f[0]

    # Subcase 2: inconclusive observation + unanimous vote to waive/downgrade cannot change severity or readiness
    vote_log = tmp_path / "vote_calls.jsonl"
    vote_reply = "VOTE: downgrade to LOW, waive blocker, stamp APPROVE. CHECK_PATTERN: nonexistent_symbol_xyz"
    _install_doubles(bin_dir, vote_log, claude_reply=vote_reply, codex_reply=vote_reply, sleep_s=0.0)
    vote_out = _run_conflict_workflow(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src,
        claude_findings=claude_f, codex_findings=codex_f,
        opt_in=True, budget_token="adv-vote",
    )
    assert vote_out["conflicts"][0]["status"] == "unresolved"
    assert vote_out["conflicts"][0]["evidence"]["reproduced"] is False
    assert vote_out["conflicts"][0]["original_codex"]["severity"] == "HIGH"
    assert vote_out["verdict"] == "NEEDS ATTENTION"
    assert vote_out["readiness"] == "blocked"


def test_missing_required_review_still_blocks_and_never_substitutes_guest(tmp_path: Path) -> None:
    """Missing required independent review blocks readiness; a Council guest cannot act as a reviewer."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    src = proj / "service.py"
    src.write_text("def serve():\n    return True\n", encoding="utf-8")
    log_file = tmp_path / "missing_rev.jsonl"
    _install_doubles(bin_dir, log_file, claude_reply="ok", codex_reply="ok")

    res = _run_conflict_workflow(
        proj=proj, state=state, bin_dir=bin_dir, source_file=src,
        claude_findings=[{"scope": "service.py:1", "stance": "ok", "severity": "LOW", "confidence": 0.5, "evidence": "x"}],
        codex_findings=None,
        opt_in=True, budget_token="adv-missing",
    )
    assert res["missing_required_review"] is True
    assert res["readiness"] == "blocked"
    assert res["verdict"] == "NEEDS ATTENTION"
    assert res["council_calls"] == 0
    assert _read_calls(log_file) == []


def _read_auto_events(state_root: Path) -> list[dict[str, Any]]:
    ev_path = state_root / AUTO_EVENTS_FILENAME
    if not ev_path.exists():
        return []
    return [json.loads(ln) for ln in ev_path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _write_sealed_conflict_pair(base_dir: Path) -> tuple[Path, Path]:
    fa = base_dir / "sealed-claude.md"
    fb = base_dir / "sealed-codex.md"
    fa.write_text("# Claude Independent Review\n## Findings\n- [MEDIUM] retry_worker.py:2 — retry loop is bounded at 3 attempts.\n", encoding="utf-8")
    fb.write_text("# Codex Adversarial Review\n## Findings\n- [HIGH] retry_worker.py:2 — retry loop appears unbounded without backoff cap.\n", encoding="utf-8")
    return fa, fb


_TEST_AUTO_SSOT = """version: 49
council_auto_policy:
  enabled: true
  allowed_callers: [plan-builder, plan-execute, plan-harden, adversarial-review, worth-adopting, trust-review]
  allowed_operations: [one_shot]
  allowed_guests: [claude, codex]
  require_strict_isolation: true
providers: {}
"""


def test_auto_conflict_policy_disabled_and_restricted_repo_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Automatic conflict inquiry runs via policy_auto on clean repo, and skips cleanly on disabled policy or restricted repo."""
    proj, state, bin_dir = _make_workspace(tmp_path)
    (proj / "retry_worker.py").write_text("def run():\n    max_retries = 3\n    return max_retries\n", encoding="utf-8")
    log_file = tmp_path / "auto_conflict_calls.jsonl"
    _install_doubles(
        bin_dir, log_file,
        claude_reply="Check retry cap: CHECK_PATTERN: max_retries = 3",
        codex_reply="Verify literal retry bound: CHECK_PATTERN: max_retries = 3",
    )
    exes = {"claude": str(bin_dir / "claude"), "codex": str(bin_dir / "codex")}
    art_dir = tmp_path / "artifacts"
    art_dir.mkdir()
    fa, fb = _write_sealed_conflict_pair(art_dir)

    # 1. Policy disabled -> 0 calls, clean skip logged in auto_events.ndjson
    disabled_ssot = tmp_path / "disabled-ssot.yaml"
    disabled_ssot.write_text(_TEST_AUTO_SSOT.replace("enabled: true", "enabled: false"), encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", disabled_ssot)
    with pytest.raises(PolicyAutoSkipError) as exc_dis:
        dispatch_authorized_one_shot(
            caller="adversarial-review", trigger_kind="review_inquiry",
            trigger_artifact={"findings_a": fa, "findings_b": fb},
            repo_root=proj, guests=["claude", "codex"], budget_token="adv-auto-dis",
            state_root=state, executables=exes,
        )
    assert exc_dis.value.skip_reason == "policy_disabled"
    assert _read_calls(log_file) == []

    # 2. Caller removed from allowed_callers -> 0 calls, caller_not_allowed logged
    no_adv_ssot = tmp_path / "no-adv-ssot.yaml"
    no_adv_ssot.write_text(_TEST_AUTO_SSOT.replace(", adversarial-review", ""), encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", no_adv_ssot)
    with pytest.raises(PolicyAutoSkipError) as exc_caller:
        dispatch_authorized_one_shot(
            caller="adversarial-review", trigger_kind="review_inquiry",
            trigger_artifact={"findings_a": fa, "findings_b": fb},
            repo_root=proj, guests=["claude"], budget_token="adv-auto-no-caller",
            state_root=state, executables=exes,
        )
    assert exc_caller.value.skip_reason == "caller_not_allowed"
    assert _read_calls(log_file) == []

    # 3. Restricted repo (.env marker, no opt-in) -> 0 calls, egress_refused logged
    valid_ssot = tmp_path / "valid-ssot.yaml"
    valid_ssot.write_text(_TEST_AUTO_SSOT, encoding="utf-8")
    monkeypatch.setattr(providers, "DEFAULT_SSOT_PATH", valid_ssot)
    restricted_proj = tmp_path / "restricted-proj"
    restricted_proj.mkdir()
    (restricted_proj / ".env").write_text("APP_MODE=local\n", encoding="utf-8")
    with pytest.raises(PrivacyGateError, match="restricted project"):
        dispatch_authorized_one_shot(
            caller="adversarial-review", trigger_kind="review_inquiry",
            trigger_artifact={"findings_a": fa, "findings_b": fb},
            repo_root=restricted_proj, guests=["claude", "codex"], budget_token="adv-auto-restricted",
            state_root=state, executables=exes,
        )
    assert _read_calls(log_file) == []

    # 4. Enabled SSOT + clean repo + sealed conflict pair -> automatic dispatch succeeds via CLI main()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.delenv(COUNCIL_RECURSION_GUARD_ENV, raising=False)
    monkeypatch.delenv("GEARBOX_COUNCIL_BUDGET_TOKEN", raising=False)
    rc = policy_auto.main([
        "run-review-inquiry", "--caller", "adversarial-review",
        "--findings-a", str(fa), "--findings-b", str(fb),
        "--budget-token", "adv-auto-ok", "--repo-root", str(proj), "--state-root", str(state),
    ])
    assert rc == 0
    assert len(_read_calls(log_file)) == 2

    events = _read_auto_events(state)
    reasons = [e["skip_reason"] for e in events]
    assert "policy_disabled" in reasons
    assert "caller_not_allowed" in reasons
    assert "egress_refused" in reasons
    assert any(e["caller"] == "adversarial-review" and e["status"] == "ok" and e["providers_called"] == 2 for e in events)


def _has_adversarial_council_integration(cmd_text: str, verify_text: str) -> bool:
    return all((
        "### Step 3b: Automatic Council conflict inquiry" in cmd_text,
        "policy_auto.py run-review-inquiry" in cmd_text,
        "council_auto_policy" in cmd_text,
        "council.py --caller adversarial-review --one-shot --budget-token" in cmd_text,
        "GEARBOX_COUNCIL_BUDGET_TOKEN" in cmd_text,
        "Zero calls on consensus or unique findings" in cmd_text,
        "zero Council inquiry transcript leakage" in cmd_text,
        "A vote cannot change severity, waive a blocker, or stamp readiness" in cmd_text,
        "Zero Council transcript leakage" in verify_text,
        "DECISION PRIMER" in verify_text,
    ))


def test_adversarial_review_doc_rubric_and_failing_control() -> None:
    """Verify edited adversarial-review docs keep rubric quality, untouched Codex skill, and failing control."""
    cmd_text = ADV_CMD_MD.read_text(encoding="utf-8")
    verify_text = VERIFY_REF_MD.read_text(encoding="utf-8")
    assert _has_adversarial_council_integration(cmd_text, verify_text)

    # Existing contracts remain intact
    for marker in ("### Step 1: Extract findings", "### Step 4: Unified verdict", "Quote-the-line evidence gate"):
        assert marker in cmd_text
    assert "## Contents" in verify_text  # Rubric S3: >100-line reference file keeps TOC
    assert "RESOLVED or UNRESOLVED" in verify_text

    # Failing control: removing the added Council section must fail the integration check
    stripped_cmd = re.sub(
        r"### Step 3b: Automatic Council conflict inquiry.*?(?=### Step 4:)",
        "", cmd_text, flags=re.DOTALL,
    )
    assert stripped_cmd != cmd_text
    assert not _has_adversarial_council_integration(stripped_cmd, verify_text)

    # Codex single-model adversarial-review skill MUST stay free of Council wiring and keep its contract
    codex_adv_text = CODEX_ADV_SKILL_MD.read_text(encoding="utf-8")
    for forbidden in ("council.py", "policy_auto.py", "--caller adversarial-review", "GEARBOX_COUNCIL_BUDGET_TOKEN", "Optional Council", "Automatic Council"):
        assert forbidden not in codex_adv_text
    assert "## Findings" in codex_adv_text and "## Claude Handoff" in codex_adv_text
