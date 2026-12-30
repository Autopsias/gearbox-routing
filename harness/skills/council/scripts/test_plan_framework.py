#!/usr/bin/env python3
"""Tests for S07: /plan-builder design comparison and /plan-execute repeated-failure diagnosis."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
PLAN_BUILDER_SCRIPTS = REPO_ROOT / "skills" / "plan-builder" / "scripts"
PLAN_EXECUTE_SCRIPTS = REPO_ROOT / "skills" / "plan-execute" / "scripts"
COUNCIL_PY = SCRIPT_DIR / "council.py"
BUILD_PLAN_PY = PLAN_BUILDER_SCRIPTS / "build_plan.py"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
for _p in (PLAN_BUILDER_SCRIPTS, PLAN_EXECUTE_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.append(str(_p))

import build_plan as bp  # noqa: E402
import run_state_io as rsi  # noqa: E402
import stuck_protocol as sp  # noqa: E402
from providers import COUNCIL_RECURSION_GUARD_ENV, DEFAULT_MODELS, NON_CONFIDENTIAL_TOKEN  # noqa: E402


def _write_guest_double(
    path: Path, *, guest: str, model: str, log_file: Path, reply_text: str,
) -> str:
    """Create a local executable guest double that logs calls and returns deterministic JSON."""
    src = f"""#!{sys.executable}
import json, os, sys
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


def _run_council(argv: list[str], *, bin_dir: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env.pop(COUNCIL_RECURSION_GUARD_ENV, None)
    env.pop("GEARBOX_COUNCIL_BUDGET_TOKEN", None)
    return subprocess.run(
        [sys.executable, str(COUNCIL_PY), *argv],
        capture_output=True, text=True, check=False, env=env,
    )


def _make_v9_spec(alternatives: list[str], rationale: str) -> dict[str, Any]:
    """Build a valid schema-v9 spec carrying Council alternatives without prescribing a model."""
    return {
        "plan_schema_version": 9,
        "title": "Design Trade-Off Plan",
        "subtitle": "Compare storage layouts before locking implementation",
        "date": "2026-12-18",
        "slug": "design-tradeoff",
        "owner_request": "Compare two feasible cache designs and keep the owner decision open.",
        "out_of_scope": ["Rewriting unrelated storage backends"],
        "open_questions": [
            "Owner choice: accept 2x disk overhead for append-only recovery or keep compact snapshots?"
        ],
        "categories": [{"key": "core", "label": "Core Design"}],
        "items": [
            {
                "id": "cache-01",
                "category": "core",
                "title": "Choose checkpoint persistence layout",
                "human_summary": "Pick a durable checkpoint format before implementing recovery.",
                "deliverable": "Checkpoint persistence passes crash-replay verification.",
                "description": "Compare append-only journal versus periodic atomic snapshots.",
                "why": rationale,
                "tweak_likelihood": "high",
                "alternatives": alternatives,
                "prior_art": {
                    "decision": "adapt",
                    "source": "SQLite WAL and existing run_state_io atomic write",
                    "note": "Checked existing atomic write helpers before requesting Council options.",
                },
                "touches": ["scripts/checkpoint_store.py"],
            }
        ],
        "sessions": [
            {
                "id": "s01",
                "title": "Implement selected checkpoint store",
                "human_summary": "Build the chosen checkpoint store with crash-replay tests.",
                "deliverable": "Crash-replay tests pass on the chosen layout.",
                "task_class": "agentic_build",
                "effort": "S",
                "items": ["cache-01"],
                "prompt": "Implement checkpoint_store.py after the owner picks the layout and run the discriminating crash-replay benchmark.",
                "dispatch": {"depends_on": [], "subagent_type": None},
                "verify": {"gates": ["code-review-gate"], "on_fail": "rework"},
            }
        ],
        "infographic": {
            "type": "phase-journey",
            "narrative": "Pick a durable layout with a discriminating crash-replay test before coding.",
            "phases": [{"id": "p1", "label": "Phase 1", "items": ["cache-01"]}],
        },
        "acceptance_criteria": ["Crash-replay test passes on the owner-selected layout."],
        "prototypes": [{"id": "PT1", "kind": "technical", "question": "Which layout survives a crash?",
                        "status": "skipped", "why_skipped": "the first test of s01 is the same trial"}],
    }


def _assert_v9_plan_renders_designs(tmp_path: Path, alternatives: list[str], rationale: str) -> None:
    """Validate and build a real schema-v9 plan carrying Council alternatives without prescribing a model."""
    spec = _make_v9_spec(alternatives, rationale)
    bp.validate_spec(spec)
    manifest = bp.gen_manifest(spec)
    assert manifest["sessions"][0]["task_class"] == "agentic_build"
    assert manifest["sessions"][0]["model"] == ""  # Never prescribes a model in the plan

    spec_file = tmp_path / "spec.json"
    plan_dir = tmp_path / "plan-out"
    spec_file.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    built = subprocess.run(
        [sys.executable, str(BUILD_PLAN_PY), str(spec_file), str(plan_dir)],
        capture_output=True, text=True, check=False,
    )
    assert built.returncode == 0, built.stderr
    html = (plan_dir / "PLAN.html").read_text(encoding="utf-8")
    assert "Option A (Append-only WAL)" in html
    assert "Option B (Atomic full-file snapshot)" in html
    assert "Discriminating test:" in html
    assert "Owner choice:" in html


def test_plan_builder_design_tradeoff_and_real_planner(tmp_path: Path) -> None:
    """/plan-builder: 0 calls by default; opt-in compares 2 independent designs, enforces cap, and builds a valid v9 plan."""
    repo_root, state_root, bin_dir = tmp_path / "repo", tmp_path / "council_state", tmp_path / "bin"
    repo_root.mkdir()
    bin_dir.mkdir()
    log_file = tmp_path / "calls.jsonl"

    opt_a = (
        "Option A (Append-only WAL): Evidence: linear sequential fsync avoids full-file rewrites. "
        "Decision impact: fast writes, requires compaction. "
        "Discriminating test: kill writer mid-batch after 1000 ops and assert zero lost records."
    )
    opt_b = (
        "Option B (Atomic full-file snapshot): Evidence: matches existing run_state_io pattern with zero compaction code. "
        "Decision impact: simple reader, slower on large state. "
        "Discriminating test: measure p95 write latency at 5000 records under crash-replay."
    )
    _write_guest_double(bin_dir / "claude", guest="claude", model=DEFAULT_MODELS["claude"], log_file=log_file, reply_text=opt_a)
    _write_guest_double(bin_dir / "codex", guest="codex", model=DEFAULT_MODELS["codex"], log_file=log_file, reply_text=opt_b)

    constraints = (
        "Material open choice: checkpoint persistence layout. "
        "Constraints: stdlib-only Python, atomic crash safety, <20ms p95 write. "
        "Return evidence, decision impact, and one discriminating test."
    )

    # Disabled / no guests named -> preview only, 0 calls
    prev = _run_council(
        ["--caller", "plan-builder", "--repo-root", str(repo_root), "--state-root", str(state_root),
         "--brief", constraints, "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN],
        bin_dir=bin_dir,
    )
    assert prev.returncode == 0, prev.stderr
    assert json.loads(prev.stdout)["mode"] == "preview"
    assert json.loads(prev.stdout)["providers_called"] == 0
    assert _read_calls(log_file) == []

    # Opt-in design comparison: 2 named guests with identical constraints
    ask = _run_council(
        ["--caller", "plan-builder", "--budget-token", "pb-design-01", "--room", "pb-tradeoff",
         "--repo-root", str(repo_root), "--state-root", str(state_root),
         "--guest", "claude", "--guest", "codex", "--brief", constraints,
         "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN],
        bin_dir=bin_dir,
    )
    assert ask.returncode == 0, ask.stderr
    ask_data = json.loads(ask.stdout)
    assert ask_data["providers_called"] == 2
    calls = _read_calls(log_file)
    assert len(calls) == 2 and calls[0]["prompt"] == calls[1]["prompt"]
    assert all(c["recursion_env"] == "1" for c in calls)

    # 1 targeted follow-up allowed (total = 3 calls); 4th call blocked by caller budget
    follow = _run_council(
        ["--caller", "plan-builder", "--budget-token", "pb-design-01", "--room", "pb-tradeoff",
         "--repo-root", str(repo_root), "--state-root", str(state_root),
         "--follow", "claude", "--brief", "Clarify compaction threshold in the discriminating test.",
         "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN],
        bin_dir=bin_dir,
    )
    assert follow.returncode == 0, follow.stderr
    assert len(_read_calls(log_file)) == 3

    over_cap = _run_council(
        ["--caller", "plan-builder", "--budget-token", "pb-design-01", "--room", "pb-tradeoff",
         "--repo-root", str(repo_root), "--state-root", str(state_root),
         "--follow", "codex", "--brief", "One more follow-up beyond cap.",
         "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN],
        bin_dir=bin_dir,
    )
    assert over_cap.returncode == 2
    assert json.loads(over_cap.stderr)["error_type"] == "BudgetExceededError"
    assert len(_read_calls(log_file)) == 3

    # Unauthorized --build refused with 0 added calls
    build_refused = _run_council(
        ["--caller", "plan-builder", "--budget-token", "pb-design-01", "--room", "pb-tradeoff",
         "--repo-root", str(repo_root), "--state-root", str(state_root),
         "--build", "claude", "--file", "scripts/checkpoint_store.py", "--confirm-build",
         "--brief", "Write code", "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN],
        bin_dir=bin_dir,
    )
    assert build_refused.returncode == 2
    assert json.loads(build_refused.stderr)["error_type"] == "CallerPolicyError"
    assert len(_read_calls(log_file)) == 3

    alternatives = [ask_data["results"]["claude"]["answer"], ask_data["results"]["codex"]["answer"]]
    rationale = "Council compared WAL vs atomic snapshot; owner decides after the discriminating test."
    _assert_v9_plan_renders_designs(tmp_path, alternatives, rationale)


def test_plan_execute_stuck_protocol_and_one_shot_diagnosis(tmp_path: Path) -> None:
    """/plan-execute: 1 failure, different failure, 2 matching failures (disabled vs opt-in), and repeated feedback cap."""
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    state_root = tmp_path / "council_state"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "exec_calls.jsonl"

    diag_reply = (
        "Falsifiable diagnosis: chunk index assumes 1-based shard keys while parser emits 0-based keys. "
        "Confirming test: assert parse_shards([b'a'])[0]['chunk_id'] == 0."
    )
    _write_guest_double(bin_dir / "codex", guest="codex", model=DEFAULT_MODELS["codex"], log_file=log_file, reply_text=diag_reply)

    # 1. One failure -> not armed, not eligible, 0 calls
    err_a = "Traceback:\n  File '/app/a.py', line 10\nValueError: invalid shard offset 4"
    r1 = sp.record_failure(plan_dir, "s07", err_a)
    assert r1["consecutive"] == 1
    assert sp.armed(r1) is False
    assert sp.can_request_council_diagnosis(plan_dir, "s07", r1, err_a, opt_in=True) == (False, "not_armed")

    # 2. Different failure -> consecutive resets to 1, not armed, 0 calls
    err_b = "Traceback:\n  File '/app/b.py', line 22\nKeyError: 'chunk_id'"
    r2 = sp.record_failure(plan_dir, "s07", err_b)
    assert r2["consecutive"] == 1
    assert sp.armed(r2) is False
    assert sp.can_request_council_diagnosis(plan_dir, "s07", r2, err_b, opt_in=True) == (False, "not_armed")

    # 3. Two consecutive matching technical failures -> armed
    r3 = sp.record_failure(plan_dir, "s07", err_b)
    assert r3["consecutive"] == 2
    assert sp.armed(r3) is True
    # Explicit opt_in=False still refuses with opt_in_required; default is SSOT-governed policy-auto
    assert sp.can_request_council_diagnosis(plan_dir, "s07", r3, err_b, opt_in=False) == (False, "opt_in_required")
    assert sp.can_request_council_diagnosis(plan_dir, "s07", r3, err_b) == (True, "eligible")
    prompt_text = sp.research_prompt(r3)
    assert "10 minutes, hard stop" in prompt_text
    assert "Perplexity" in prompt_text
    assert _read_calls(log_file) == []

    # Explicit opt-in -> eligible for 1 fresh one-shot guest diagnosis
    assert sp.can_request_council_diagnosis(plan_dir, "s07", r3, err_b, opt_in=True) == (True, "eligible")
    brief = sp.council_diagnosis_brief(r3, session_id="s07")
    assert "falsifiable" in brief.lower()
    assert "discriminating test" in brief.lower()
    assert "waive" in brief.lower()
    assert "do not edit files" in brief.lower()
    review_brief = sp.council_diagnosis_brief({"class": "review-findings", "sig": "rev123", "consecutive": 2, "locus": "a.py|<n>|high|missing check"}, session_id="s07", stagnation_or_dissent=True)
    assert "review-findings stagnation" in review_brief.lower() and "do not vote to waive" in review_brief.lower()

    diag = _run_council(
        ["--caller", "plan-execute", "--one-shot", "--budget-token", "pe-s07-ep1",
         "--repo-root", str(repo_root), "--state-root", str(state_root),
         "--guest", "codex", "--brief", brief,
         "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN],
        bin_dir=bin_dir,
    )
    assert diag.returncode == 0, diag.stderr
    diag_data = json.loads(diag.stdout)
    assert diag_data["providers_called"] == 1
    assert diag_data["results"]["codex"]["session_id"] is None
    assert not diag_data["results"]["codex"]["resume_command"]
    assert "Falsifiable diagnosis:" in diag_data["results"]["codex"]["answer"]
    assert len(_read_calls(log_file)) == 1

    rec_state = sp.record_council_diagnosis(plan_dir, "s07", r3, guest="codex", budget_token="pe-s07-ep1")
    assert rec_state["calls"] == 1

    # Second CLI call on same budget token refused by caller budget
    second_cli = _run_council(
        ["--caller", "plan-execute", "--one-shot", "--budget-token", "pe-s07-ep1",
         "--repo-root", str(repo_root), "--state-root", str(state_root),
         "--guest", "codex", "--brief", brief,
         "--approve-brief", "--payload-clearance", NON_CONFIDENTIAL_TOKEN],
        bin_dir=bin_dir,
    )
    assert second_cli.returncode == 2
    assert json.loads(second_cli.stderr)["error_type"] == "BudgetExceededError"
    assert len(_read_calls(log_file)) == 1

    # 4. Repeated feedback (3rd matching failure in same episode) -> armed stays True, episode cap blocks further calls
    r4 = sp.record_failure(plan_dir, "s07", err_b)
    assert r4["consecutive"] == 3
    assert sp.armed(r4) is True
    assert sp.council_diagnosis_episode_id(r4) == sp.council_diagnosis_episode_id(r3)
    assert sp.can_request_council_diagnosis(plan_dir, "s07", r4, err_b, opt_in=True) == (False, "episode_cap_reached")
    with pytest.raises(ValueError, match="cap already reached"):
        sp.record_council_diagnosis(plan_dir, "s07", r4, guest="codex", budget_token="pe-s07-ep1-retry")
    assert len(_read_calls(log_file)) == 1

    # Clear resets both stuck and council_diagnosis state cleanly
    sp.clear(plan_dir, "s07")
    assert sp.last_failure(plan_dir, "s07") is None
    assert sp.council_diagnosis_used(plan_dir, "s07", r3) is False


@pytest.mark.parametrize(
    ("label", "excerpt", "closeout_result", "expected_reason"),
    [
        ("permission", "PermissionError: [Errno 13] Permission denied: '/etc/shadow'", None, "excluded_permission"),
        ("perm_screaming_snake", "RuntimeError: PERMISSION_DENIED", None, "excluded_permission"),
        ("insufficient_scope_snake", "RuntimeError: insufficient_scope", None, "excluded_permission"),
        ("wrapped_perm_multiline", "PermissionError: cannot open file\nRuntimeError: build failed", None, "excluded_permission"),
        ("wrapped_perm_inline", "RuntimeError: wrapped PermissionError: cannot open file", None, "excluded_permission"),
        ("camel_access_denied", "RuntimeError: AccessDeniedException on bucket", None, "excluded_permission"),
        ("http_403_snake", "RuntimeError: HTTP_403 from upstream", None, "excluded_permission"),
        ("status_eq_403", "AssertionError: status_code == 403", None, "excluded_permission"),
        ("insufficient_perms", "RuntimeError: insufficient permissions", None, "excluded_permission"),
        ("authz_failed", "RuntimeError: authorization failed", None, "excluded_permission"),
        ("authz_uk", "RuntimeError: user not authorised for repository", None, "excluded_permission"),
        ("http_403_client", "HTTPError: HTTP 403 Client Error for url: https://api.example.com/v1", None, "excluded_permission"),
        ("http_403_bare", "HTTPError: 403", None, "excluded_permission"),
        ("access_forbidden", "RuntimeError: access forbidden by workspace policy", None, "excluded_permission"),
        ("privileges", "RuntimeError: insufficient privileges to write lock", None, "excluded_permission"),
        ("scope_missing", "RuntimeError: missing required scope repo:write", None, "excluded_permission"),
        ("write_access_blocked", "RuntimeError: write access blocked on branch", None, "excluded_permission"),
        ("command_denied", "RuntimeError: command denied by host", None, "excluded_permission"),
        ("sandbox_violation", "RuntimeError: blocked by sandbox boundary", None, "excluded_permission"),
        ("auth", "AuthenticationError: 401 unauthorized invalid api key", None, "excluded_auth"),
        ("wrapped_auth_err", "AuthenticationError: invalid key\nRuntimeError: request failed", None, "excluded_auth"),
        ("http_401_snake", "RuntimeError: HTTP_401 from upstream", None, "excluded_auth"),
        ("token_expired_snake", "RuntimeError: TOKEN_EXPIRED", None, "excluded_auth"),
        ("http_401_client", "HTTPError: HTTP 401 Client Error for url: https://api.example.com/v1", None, "excluded_auth"),
        ("http_401_bare", "HTTPError: 401", None, "excluded_auth"),
        ("unauthenticated", "RuntimeError: unauthenticated request", None, "excluded_auth"),
        ("auth_failed", "RuntimeError: auth failed on upstream", None, "excluded_auth"),
        ("bad_credentials", "RuntimeError: bad credentials for registry", None, "excluded_auth"),
        ("expired_token", "RuntimeError: expired token for client", None, "excluded_auth"),
        ("indeterminate", "[llm-review-gate] level=medium verdict=indeterminate\nreviewer timed out", None, "excluded_indeterminate"),
        ("indeterminate_bare", "RuntimeError: indeterminate verdict from gate", None, "excluded_indeterminate"),
        ("no_reviewer", "RuntimeError: no reviewer configured for lane", None, "excluded_indeterminate"),
        ("policy", "CallerPolicyError: LOCKED_CHECK_EDITED policy refusal", None, "excluded_policy"),
        ("policy_blocked", "RuntimeError: blocked by policy check", None, "excluded_policy"),
        ("egress_guard", "RuntimeError: egress guard refused command", None, "excluded_policy"),
        ("blocked_closeout", "ValueError: schema mismatch", "BLOCKED", "excluded_blocked_closeout"),
        ("blocked_excerpt", 'ValueError: worker returned {"result": "BLOCKED", "owner_call": "authorization"}', None, "excluded_blocked_closeout"),
        ("blocked_kv", "RuntimeError: result=BLOCKED on session s07", None, "excluded_blocked_closeout"),
        ("blocked_prefix", "BLOCKED: missing DBA approval\nRuntimeError: migration stopped", None, "excluded_blocked_closeout"),
        (
            "review_findings",
            '```json\n[{"file": "a.py", "line": 10, "severity": "high", "summary": "missing check"}]\n```',
            None,
            "excluded_non_technical",
        ),
    ],
)
def test_plan_execute_excludes_non_technical_and_governance_failures(
    tmp_path: Path, label: str, excerpt: str, closeout_result: str | None, expected_reason: str,
) -> None:
    """Permission, auth, indeterminate, policy, BLOCKED-closeout, and review-findings never trigger Council calls."""
    plan_dir = tmp_path / label
    plan_dir.mkdir()
    sp.record_failure(plan_dir, "s07", excerpt, closeout_result=closeout_result)
    rec = sp.record_failure(plan_dir, "s07", excerpt, closeout_result=closeout_result)
    assert rec["consecutive"] == 2
    assert rec["technical_consecutive"] == 0
    ok, reason = sp.can_request_council_diagnosis(
        plan_dir, "s07", rec, excerpt, opt_in=True, closeout_result=closeout_result,
    )
    assert ok is False
    assert reason == expected_reason
    assert sp.council_diagnosis_eligible(rec, excerpt, opt_in=True, closeout_result=closeout_result) is False
    # Even when caller omits excerpt, persisted council_exclusion + technical_consecutive=0 still refuse
    if closeout_result is None:
        ok_no_ex, reason_no_ex = sp.can_request_council_diagnosis(plan_dir, "s07", rec, "", opt_in=True)
        assert ok_no_ex is False and reason_no_ex == expected_reason


def test_excluded_failure_does_not_count_toward_technical_threshold(tmp_path: Path) -> None:
    """Excluded attempts (permission, BLOCKED closeout, persisted closeout, halt) never count toward the 2x threshold."""
    plan_dir = tmp_path / "mixed"
    plan_dir.mkdir()

    # 1. Permission failure followed by matching technical failure sharing last-line signature
    perm_then_build = "Permission denied while opening lock\nRuntimeError: build failed"
    tech_then_build = "invalid index in manifest\nRuntimeError: build failed"
    r1 = sp.record_failure(plan_dir, "s07", perm_then_build)
    r2 = sp.record_failure(plan_dir, "s07", tech_then_build)
    assert r1["technical_consecutive"] == 0
    assert r2["consecutive"] == 2 and sp.armed(r2) is True  # existing stuck_protocol armed() unchanged
    assert r2["technical_consecutive"] == 1
    assert sp.can_request_council_diagnosis(plan_dir, "s07", r2, tech_then_build, opt_in=True) == (
        False, "not_enough_technical_failures",
    )
    assert sp.council_diagnosis_eligible(r2, tech_then_build, opt_in=True) is False

    # Second consecutive qualifying technical failure reaches the threshold
    r3 = sp.record_failure(plan_dir, "s07", tech_then_build)
    assert r3["technical_consecutive"] == 2
    assert sp.can_request_council_diagnosis(plan_dir, "s07", r3, tech_then_build, opt_in=True) == (True, "eligible")

    # Intervening excluded failure inside an already-diagnosed episode cannot reset the per-episode cap
    sp.record_council_diagnosis(plan_dir, "s07", r3, guest="codex", budget_token="ep-cap-1")
    sp.record_failure(plan_dir, "s07", perm_then_build)
    sp.record_failure(plan_dir, "s07", tech_then_build)
    r6 = sp.record_failure(plan_dir, "s07", tech_then_build)
    assert r6["technical_consecutive"] == 2
    assert sp.can_request_council_diagnosis(plan_dir, "s07", r6, tech_then_build, opt_in=True) == (
        False, "episode_cap_reached",
    )

    # 2. BLOCKED closeout (explicit arg) followed by one matching technical failure -> NOT eligible
    err_schema = "ValueError: schema mismatch"
    b1 = sp.record_failure(plan_dir, "s09", err_schema, closeout_result="BLOCKED")
    b2 = sp.record_failure(plan_dir, "s09", err_schema)
    assert b1["technical_consecutive"] == 0 and b2["consecutive"] == 2 and b2["technical_consecutive"] == 1
    assert sp.can_request_council_diagnosis(plan_dir, "s09", b2, err_schema, opt_in=True) == (
        False, "not_enough_technical_failures",
    )

    # 3. Persisted _closeouts/<sid>.json BLOCKED on attempt 1 -> updated to PARTIAL on attempt 2 -> NOT eligible
    co_dir = plan_dir / "_closeouts"
    co_dir.mkdir()
    co_file = co_dir / "s10.json"
    co_file.write_text(json.dumps({"session": "s10", "result": "BLOCKED"}), encoding="utf-8")
    p1 = sp.record_failure(plan_dir, "s10", err_schema)
    assert p1["technical_consecutive"] == 0 and p1["council_exclusion"] == "excluded_blocked_closeout"
    co_file.write_text(json.dumps({"session": "s10", "result": "PARTIAL"}), encoding="utf-8")
    p2 = sp.record_failure(plan_dir, "s10", err_schema)
    assert p2["consecutive"] == 2 and p2["technical_consecutive"] == 1
    assert sp.can_request_council_diagnosis(plan_dir, "s10", p2, err_schema, opt_in=True) == (
        False, "not_enough_technical_failures",
    )
    # Persisted BLOCKED closeout still blocks even after 2 clean technical attempts
    p3 = sp.record_failure(plan_dir, "s10", err_schema)
    assert p3["technical_consecutive"] == 2
    co_file.write_text(json.dumps({"session": "s10", "result": "BLOCKED"}), encoding="utf-8")
    assert sp.can_request_council_diagnosis(plan_dir, "s10", p3, err_schema, opt_in=True) == (
        False, "excluded_blocked_closeout",
    )

    # 4. Halt + clear_halt between attempt 1 and attempt 2 breaks the technical streak
    halt_plan = tmp_path / "halt_plan"
    halt_plan.mkdir()
    h1 = sp.record_failure(halt_plan, "s11", err_schema)
    assert h1["technical_consecutive"] == 1
    rsi.set_halt(halt_plan, "s11: BLOCKED closeout", "s11")
    assert sp.can_request_council_diagnosis(halt_plan, "s11", h1, err_schema, opt_in=True) == (False, "excluded_halted")
    rsi.clear_halt(halt_plan)
    h2 = sp.record_failure(halt_plan, "s11", err_schema)
    assert h2["consecutive"] == 2 and h2["technical_consecutive"] == 1
    assert sp.can_request_council_diagnosis(halt_plan, "s11", h2, err_schema, opt_in=True) == (
        False, "not_enough_technical_failures",
    )

    # 5. Legacy/synthetic record lacking technical_consecutive fails closed
    legacy = {"sig": "abc123", "class": "ValueError", "locus": "valueerror: bad", "consecutive": 2, "attempts": 2, "armable": True}
    assert sp.council_diagnosis_reason(legacy, "ValueError: bad", opt_in=True) == "not_enough_technical_failures"
    assert sp.council_diagnosis_eligible(legacy, "ValueError: bad", opt_in=True) is False

    # 6. Positive controls: line 403/401 tracebacks, ConnectionError refused, and UnboundLocalError stay eligible
    for sid, tech_err in (
        ("s08", "Traceback:\n  File '/app/a.py', line 403\nValueError: bad shard index"),
        ("s12", "Traceback:\n  File '/app/a.py', line 401\nConnectionError: Connection refused on port 5432"),
        ("s13", "UnboundLocalError: cannot access local variable 'cursor' where it is not associated with a value"),
    ):
        sp.record_failure(plan_dir, sid, tech_err)
        rec_ok = sp.record_failure(plan_dir, sid, tech_err)
        assert rec_ok["technical_consecutive"] == 2
        assert sp.can_request_council_diagnosis(plan_dir, sid, rec_ok, tech_err, opt_in=True) == (True, "eligible")


def test_unreadable_closeout_and_state_fail_closed(tmp_path: Path) -> None:
    """Corrupt, missing-result, broken-symlink, or chmod-000 closeouts and corrupt state fail closed."""
    err_schema = "ValueError: schema mismatch"
    for label, payload in (
        ("corrupt_json", "{not valid json"),
        ("non_dict_json", '["BLOCKED"]'),
        ("missing_result", '{"session": "s07"}'),
        ("unknown_result", '{"session": "s07", "result": "MAYBE"}'),
    ):
        pdir = tmp_path / label
        pdir.mkdir()
        (pdir / "_closeouts").mkdir()
        r1 = sp.record_failure(pdir, "s07", err_schema)
        r2 = sp.record_failure(pdir, "s07", err_schema)
        assert r1["technical_consecutive"] == 1 and r2["technical_consecutive"] == 2
        (pdir / "_closeouts" / "s07.json").write_text(payload, encoding="utf-8")
        assert sp.can_request_council_diagnosis(pdir, "s07", r2, err_schema, opt_in=True) == (
            False, "excluded_unreadable_closeout",
        )
        with pytest.raises(ValueError, match="excluded_unreadable_closeout"):
            sp.record_council_diagnosis(pdir, "s07", r2, guest="codex")

    # Unreadable closeout on attempt 1 cannot count toward the 2-failure threshold
    streak_dir = tmp_path / "corrupt_attempt1"
    streak_dir.mkdir()
    (streak_dir / "_closeouts").mkdir()
    co_file = streak_dir / "_closeouts" / "s07.json"
    co_file.write_text("{truncated", encoding="utf-8")
    a1 = sp.record_failure(streak_dir, "s07", err_schema)
    assert a1["technical_consecutive"] == 0 and a1["council_exclusion"] == "excluded_unreadable_closeout"
    co_file.write_text(json.dumps({"session": "s07", "result": "PARTIAL"}), encoding="utf-8")
    a2 = sp.record_failure(streak_dir, "s07", err_schema)
    assert a2["technical_consecutive"] == 1
    assert sp.can_request_council_diagnosis(streak_dir, "s07", a2, err_schema, opt_in=True) == (
        False, "not_enough_technical_failures",
    )

    # Broken symlink and unreadable file (chmod 000) both fail closed
    sym_dir = tmp_path / "broken_symlink"
    sym_dir.mkdir()
    (sym_dir / "_closeouts").mkdir()
    sp.record_failure(sym_dir, "s07", err_schema)
    s2 = sp.record_failure(sym_dir, "s07", err_schema)
    (sym_dir / "_closeouts" / "s07.json").symlink_to(sym_dir / "does-not-exist.json")
    assert sp.can_request_council_diagnosis(sym_dir, "s07", s2, err_schema, opt_in=True) == (
        False, "excluded_unreadable_closeout",
    )

    chmod_dir = tmp_path / "chmod_closeout"
    chmod_dir.mkdir()
    (chmod_dir / "_closeouts").mkdir()
    sp.record_failure(chmod_dir, "s07", err_schema)
    c2 = sp.record_failure(chmod_dir, "s07", err_schema)
    locked_co = chmod_dir / "_closeouts" / "s07.json"
    locked_co.write_text(json.dumps({"session": "s07", "result": "BLOCKED"}), encoding="utf-8")
    os.chmod(locked_co, 0o000)
    try:
        assert sp.can_request_council_diagnosis(chmod_dir, "s07", c2, err_schema, opt_in=True) == (
            False, "excluded_unreadable_closeout",
        )
    finally:
        os.chmod(locked_co, 0o600)

    # Corrupt run_state.json and malformed halt object fail closed
    bad_state = tmp_path / "bad_state"
    bad_state.mkdir()
    sp.record_failure(bad_state, "s07", err_schema)
    bs2 = sp.record_failure(bad_state, "s07", err_schema)
    (bad_state / "run_state.json").write_text("{corrupt", encoding="utf-8")
    assert sp.can_request_council_diagnosis(bad_state, "s07", bs2, err_schema, opt_in=True) == (
        False, "excluded_unreadable_state",
    )
    assert sp.council_diagnosis_used(bad_state, "s07", bs2) is True

    bad_halt = tmp_path / "bad_halt"
    bad_halt.mkdir()
    sp.record_failure(bad_halt, "s07", err_schema)
    bh2 = sp.record_failure(bad_halt, "s07", err_schema)
    st = rsi.load_state(bad_halt)
    st["halt"] = {"set": "false"}
    rsi.save_state(bad_halt, st)
    assert sp.can_request_council_diagnosis(bad_halt, "s07", bh2, err_schema, opt_in=True) == (
        False, "excluded_halted",
    )


def test_stale_and_tampered_records_cannot_bypass_persisted_exclusions(tmp_path: Path) -> None:
    """Stale, cleared, post-halt-clear, or tampered rec snapshots cannot bypass authoritative run_state.json."""
    tech = "invalid index in manifest\nRuntimeError: build failed"
    perm = "Permission denied while opening lock\nRuntimeError: build failed"

    # 1. Two technical failures followed by a permission denial sharing the final error line -> stale r2 refused
    p1 = tmp_path / "stale_perm"
    p1.mkdir()
    sp.record_failure(p1, "s07", tech)
    r2 = sp.record_failure(p1, "s07", tech)
    assert sp.can_request_council_diagnosis(p1, "s07", r2, tech, opt_in=True) == (True, "eligible")
    r3 = sp.record_failure(p1, "s07", perm)
    assert r3["council_exclusion"] == "excluded_permission" and r3["technical_consecutive"] == 0
    assert sp.can_request_council_diagnosis(p1, "s07", r2, tech, opt_in=True) == (False, "excluded_permission")
    with pytest.raises(ValueError, match="stale"):
        sp.record_council_diagnosis(p1, "s07", r2, guest="codex")
    # Tampering r3 in memory also cannot bypass persisted exclusion
    tampered = dict(r3, technical_consecutive=2, council_exclusion=None)
    assert sp.can_request_council_diagnosis(p1, "s07", tampered, tech, opt_in=True) == (False, "excluded_permission")

    # 2. Stale r2 after a different technical failure, clear(), halt+clear_halt, or newer technical attempt
    p2 = tmp_path / "stale_transitions"
    p2.mkdir()
    sp.record_failure(p2, "s07", tech)
    t2 = sp.record_failure(p2, "s07", tech)
    t3 = sp.record_failure(p2, "s07", tech)
    assert sp.can_request_council_diagnosis(p2, "s07", t2, tech, opt_in=True) == (False, "stale_failure_record")
    assert sp.can_request_council_diagnosis(p2, "s07", t3, tech, opt_in=True) == (True, "eligible")

    rsi.set_halt(p2, "operator pause", "s07")
    rsi.clear_halt(p2, decision="continue with fresh diagnosis after operator review")
    assert sp.can_request_council_diagnosis(p2, "s07", t3, tech, opt_in=True) == (False, "stale_failure_record")

    sp.record_failure(p2, "s07", "KeyError: 'other'")
    assert sp.can_request_council_diagnosis(p2, "s07", t2, tech, opt_in=True) == (False, "not_armed")

    sp.clear(p2, "s07")
    assert sp.can_request_council_diagnosis(p2, "s07", t2, tech, opt_in=True) == (False, "stale_failure_record")

    # 3. Pure helper still rejects lowercased wrapped PermissionError in locus even when excerpt is empty
    low_wrapped = {
        "sig": "deadbeef", "class": "RuntimeError",
        "locus": "runtimeerror: permissionerror: cannot open file",
        "consecutive": 2, "technical_consecutive": 2, "attempts": 2, "armable": True,
    }
    assert sp.council_diagnosis_reason(low_wrapped, "", opt_in=True) == "excluded_permission"


def test_paused_council_authorization_cannot_trigger_more_calls(tmp_path: Path) -> None:
    """A paused Council authorization refusal (missing --approve-brief) produces 0 calls and cannot re-trigger diagnosis."""
    plan_dir = tmp_path / "plan"
    plan_dir.mkdir()
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    state_root = tmp_path / "council_state"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "auth_calls.jsonl"

    _write_guest_double(bin_dir / "codex", guest="codex", model=DEFAULT_MODELS["codex"], log_file=log_file, reply_text="unreachable")

    # Attempt Council call without explicit brief approval -> refused fail-closed, 0 provider calls
    refused = _run_council(
        ["--caller", "plan-execute", "--one-shot", "--budget-token", "pe-paused-auth",
         "--repo-root", str(repo_root), "--state-root", str(state_root),
         "--guest", "codex", "--brief", "Diagnose failure",
         "--payload-clearance", NON_CONFIDENTIAL_TOKEN],
        bin_dir=bin_dir,
    )
    assert refused.returncode == 2
    err = json.loads(refused.stderr)
    assert err["error_type"] == "PrivacyGateError"
    assert _read_calls(log_file) == []

    # Even if that refusal output repeats twice in stuck_protocol, eligibility stays False
    paused_excerpt = f"{err['error_type']}: Council authorization paused ({err['error']})"
    sp.record_failure(plan_dir, "s07", paused_excerpt)
    rec = sp.record_failure(plan_dir, "s07", paused_excerpt)
    assert sp.armed(rec) is True
    assert sp.can_request_council_diagnosis(plan_dir, "s07", rec, paused_excerpt, opt_in=True) == (False, "excluded_permission")
    assert _read_calls(log_file) == []


def _check_skill_integration(text: str, required_markers: tuple[str, ...]) -> list[str]:
    low = text.lower()
    return [m for m in required_markers if m.lower() not in low]


def test_edited_skills_rubric_bounds_and_failing_control() -> None:
    """Verify edited SKILL.md files preserve rubric bounds and fail a control when the Council section is stripped."""
    specs = [
        (
            REPO_ROOT / "skills" / "plan-builder" / "SKILL.md",
            300,
            ("policy_auto.py run-design-comparison", "--budget-token <plan-slug>-<item-id>", "--caller plan-builder", "alternatives", "make 0 calls", "never prescribe a model"),
            "Condition-driven Council",
        ),
        (
            REPO_ROOT / "skills" / "plan-builder" / "codex" / "SKILL.md",
            300,
            ("policy_auto.py run-design-comparison", "--budget-token <plan-slug>-<item-id>", "--caller plan-builder", "alternatives", "make 0 calls", "never prescribe a model"),
            "Condition-driven Council",
        ),
        (
            REPO_ROOT / "skills" / "plan-execute" / "SKILL.md",
            300,
            ("stuck_council.run_host_diagnosis()", "--caller plan-execute --one-shot", "PLAN_EXECUTE_COUNCIL_AUTO=0", "research pass", "BLOCKED"),
            "Automatic host-side Council",
        ),
        (
            REPO_ROOT / "skills" / "plan-execute" / "codex" / "SKILL.md",
            500,
            ("stuck_council.run_host_diagnosis()", "--caller plan-execute --one-shot", "PLAN_EXECUTE_COUNCIL_AUTO=0", "research pass", "BLOCKED"),
            "Automatic host-side Council",
        ),
    ]
    guide = REPO_ROOT / "skills" / "plan-builder" / "references" / "interview-guide.md"
    assert "--budget-token <plan-slug>-<item-id>" in guide.read_text(encoding="utf-8")  # without it each call is refused
    for path, max_lines, markers, header in specs:
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert len(lines) <= max_lines, f"{path} exceeded {max_lines} lines ({len(lines)})"
        assert re.search(r"^name:\s+[a-z0-9-]{1,64}\s*$", text, re.M), f"{path} invalid frontmatter name"
        assert re.search(r"^description:\s+\S+", text, re.M), f"{path} missing description"
        assert _check_skill_integration(text, markers) == [], f"{path} missing Council markers"

        # Failing control: stripping the Council bullet MUST fail the integration check
        stripped = "\n".join(ln for ln in lines if header not in ln)
        missing_without = _check_skill_integration(stripped, markers)
        assert missing_without, f"control did not fail for {path} after stripping {header} section"
