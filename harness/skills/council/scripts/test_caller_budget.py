#!/usr/bin/env python3
"""Focused security and invariant tests for Council shared budget ledgers (S06)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import caller_budget  # noqa: E402
import callers  # noqa: E402
from callers import (  # noqa: E402
    COUNCIL_BUDGET_TOKEN_ENV,
    BudgetExceededError,
    CallerPolicy,
    CallerPolicyError,
    resolve_budget_path,
    resolve_caller_policy,
    run_one_shot,
)
from providers import (  # noqa: E402
    CouncilInputError,
    PrivacyGateError,
)
from test_callers import _make_proj_and_state, _read_calls, _write_instrumented_guest  # noqa: E402


def test_budget_token_id_symlink_and_inherited_state_root_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj, state_a, privacy = _make_proj_and_state(tmp_path)
    state_b = tmp_path / "state_b"
    state_b.mkdir(mode=0o700)
    os.chmod(state_b, 0o700)
    log_file = tmp_path / "iso_budget.jsonl"
    claude_exe = _write_instrumented_guest(
        tmp_path / "iso_claude.py", guest="claude", model="claude-opus-4-6", log_file=log_file,
    )
    budgets_dir = state_a / "budgets"
    budgets_dir.mkdir(mode=0o700)
    os.chmod(budgets_dir, 0o700)
    decoy = tmp_path / "decoy.json"
    decoy.write_text("{}", encoding="utf-8")
    (budgets_dir / "sym-live.json").symlink_to(decoy)
    (budgets_dir / "sym-dangling.json").symlink_to(tmp_path / "missing_target.json")
    (budgets_dir / "dir-target.json").mkdir(mode=0o700)

    for bad_token in ("sym-live", "sym-dangling"):
        with pytest.raises(PrivacyGateError, match="symlinked"):
            resolve_budget_path(bad_token, proj, state_root=state_a)
    with pytest.raises(PrivacyGateError, match="regular file"):
        resolve_budget_path("dir-target", proj, state_root=state_a)

    for non_abs in ("shared-run-01", "./budget.json", "~/budget.json"):
        monkeypatch.setenv(COUNCIL_BUDGET_TOKEN_ENV, non_abs)
        with pytest.raises(CallerPolicyError, match="absolute"):
            run_one_shot(
                repo_root=proj, privacy=privacy, caller="plan-execute", guests=["claude"],
                brief="b", executables={"claude": claude_exe}, state_root=state_a,
            )
    assert _read_calls(log_file) == []

    parent_ledger = resolve_budget_path("shared-tok", proj, state_root=state_a)
    monkeypatch.setenv(COUNCIL_BUDGET_TOKEN_ENV, str(parent_ledger))
    res = run_one_shot(
        repo_root=proj, privacy=privacy, caller="plan-execute", guests=["claude"],
        brief="p", executables={"claude": claude_exe}, budget_token="shared-tok", state_root=state_a,
    )
    assert res["status"] == "ok"
    with pytest.raises(BudgetExceededError):
        run_one_shot(
            repo_root=proj, privacy=privacy, caller="plan-execute", guests=["claude"],
            brief="r", executables={"claude": claude_exe}, state_root=state_b,
        )
    with pytest.raises(CallerPolicyError, match="inherited budget"):
        run_one_shot(
            repo_root=proj, privacy=privacy, caller="plan-builder", guests=["claude"],
            brief="s", executables={"claude": claude_exe}, budget_token="shared-tok", state_root=state_b,
        )
    assert len(_read_calls(log_file)) == 1
    assert not (state_b / "budgets").exists()


def test_budget_path_traversal_and_symlink_ancestor_never_create_dirs(tmp_path: Path) -> None:
    proj, state, _ = _make_proj_and_state(tmp_path)

    # Traversal via '..' through project root must fail closed and NEVER create directories inside proj
    traversal_token = f"{proj}/new_inside/../outside_new/b.json"
    with pytest.raises(PrivacyGateError, match=r"\.\."):
        resolve_budget_path(traversal_token, proj, state_root=state)
    assert not (proj / "new_inside").exists()
    assert not (proj / "outside_new").exists()

    # Direct _ensure_private_parent call with '..' also fails closed
    with pytest.raises(PrivacyGateError, match=r"\.\."):
        caller_budget._ensure_private_parent(Path(f"{proj}/new_inside/../outside_new"), proj.resolve())
    assert not (proj / "new_inside").exists()

    # Symlinked ancestor inside project root pointing outside must fail closed and create nothing
    link_out = proj / "link_out"
    link_out.symlink_to(state)
    with pytest.raises(PrivacyGateError):
        resolve_budget_path(str(link_out / "new_sub" / "b.json"), proj, state_root=state)
    assert not (state / "new_sub").exists()


def test_symlinked_lock_and_ledger_inside_same_parent_refused(tmp_path: Path) -> None:
    _, state, _ = _make_proj_and_state(tmp_path)
    policy = resolve_caller_policy("plan-builder")

    # Symlinked lock file pointing to another file inside the SAME private directory must NOT defeat O_NOFOLLOW
    decoy_lock = state / "decoy_lock_target"
    decoy_lock.write_text("decoy", encoding="utf-8")
    locked_budget = state / "symlink_lock_budget.json"
    (state / "symlink_lock_budget.json.lock").symlink_to(decoy_lock)
    with pytest.raises(PrivacyGateError, match="symlinked"):
        callers.reserve_budget(locked_budget, policy, operation="ask", guests=["claude"], brief_sha256="abc123")
    assert not locked_budget.exists()

    # Dangling symlinked lock file is also refused
    dangling_budget = state / "dangling_lock_budget.json"
    (state / "dangling_lock_budget.json.lock").symlink_to(state / "nonexistent_lock_target")
    with pytest.raises(PrivacyGateError, match="symlinked"):
        callers.reserve_budget(dangling_budget, policy, operation="ask", guests=["claude"], brief_sha256="abc123")

    # Symlinked ledger file inside the same private directory is refused on read and write
    decoy_ledger = state / "decoy_ledger.json"
    decoy_ledger.write_text("{}", encoding="utf-8")
    sym_ledger = state / "sym_ledger.json"
    sym_ledger.symlink_to(decoy_ledger)
    with pytest.raises(PrivacyGateError, match="symlinked"):
        callers.reserve_budget(sym_ledger, policy, operation="ask", guests=["claude"], brief_sha256="abc123")


def test_corrupt_or_incomplete_ledger_and_multi_guest_followup(tmp_path: Path) -> None:
    _, state, _ = _make_proj_and_state(tmp_path)
    policy = resolve_caller_policy("plan-builder")

    # Incomplete ledger missing initial_calls_attempted must fail closed (never reset limit to 0)
    corrupt_budget = state / "corrupt_budget.json"
    base_ledger = {
        "schema": callers.BUDGET_SCHEMA,
        "token": "corrupt_budget",
        "root_caller": "plan-builder",
        "effective_max_total_calls": 3,
        "effective_max_followups": 1,
        "effective_max_initial_guests": 2,
        "effective_max_initial_calls": 2,
        "calls_attempted": 2,
        "calls_succeeded": 2,
        "calls_failed": 0,
        "followups_attempted": 0,
        "events": [],
    }
    corrupt_budget.write_text(json.dumps(base_ledger), encoding="utf-8")
    with pytest.raises(CallerPolicyError, match="initial_calls_attempted"):
        callers.reserve_budget(corrupt_budget, policy, operation="one_shot", guests=["claude"], brief_sha256="abc123")

    # Inconsistent counters (initial + followups != calls_attempted) also fail closed
    mismatch_ledger = {**base_ledger, "initial_calls_attempted": 0}
    corrupt_budget.write_text(json.dumps(mismatch_ledger), encoding="utf-8")
    with pytest.raises(CallerPolicyError, match="inconsistent attempt counters"):
        callers.reserve_budget(corrupt_budget, policy, operation="one_shot", guests=["claude"], brief_sha256="abc123")

    # Boolean counter value fails closed
    bool_ledger = {**base_ledger, "initial_calls_attempted": True}
    corrupt_budget.write_text(json.dumps(bool_ledger), encoding="utf-8")
    with pytest.raises(CallerPolicyError, match="initial_calls_attempted"):
        callers.reserve_budget(corrupt_budget, policy, operation="one_shot", guests=["claude"], brief_sha256="abc123")

    # Multi-guest follow-up consumes len(guests) follow-up allowance, not 1
    follow_budget = state / "multi_follow_budget.json"
    with pytest.raises(BudgetExceededError, match="follow-up limit"):
        callers.reserve_budget(follow_budget, policy, operation="follow", guests=["claude", "codex"], brief_sha256="abc123")
    assert not follow_budget.exists()

    # Policy with max_followups=2 records followups_attempted == 2 for a 2-guest follow-up
    two_follow_policy = CallerPolicy("plan-builder", frozenset({"follow"}), 2, 2, 4)
    _, summary = callers.reserve_budget(
        follow_budget, two_follow_policy, operation="follow", guests=["claude", "codex"], brief_sha256="abc123",
    )
    assert summary["followups_attempted"] == 2
    assert summary["calls_attempted"] == 2

    # Unsupported operation string is refused
    with pytest.raises(CouncilInputError, match="unsupported budget operation"):
        callers.reserve_budget(follow_budget, policy, operation="debate", guests=["claude"], brief_sha256="abc123")


def test_parent_directory_replacement_blocked_before_and_during_lock(tmp_path: Path) -> None:
    proj, state, _ = _make_proj_and_state(tmp_path)
    policy = resolve_caller_policy("plan-builder")

    # 1) Existing child directory under a symlinked ancestor must still be refused
    existing_sub = state / "existing_sub"
    existing_sub.mkdir(mode=0o700)
    os.chmod(existing_sub, 0o700)
    link_ancestor = proj / "sym_ancestor"
    link_ancestor.symlink_to(state)
    with pytest.raises(PrivacyGateError, match="symlinked"):
        resolve_budget_path(str(link_ancestor / "existing_sub" / "b.json"), proj, state_root=state)

    # 2) Replacing a validated budget parent directory with a symlink before lock/reserve/finalize fails closed
    real_dir = tmp_path / "budget_real"
    real_dir.mkdir(mode=0o700)
    os.chmod(real_dir, 0o700)
    decoy_dir = tmp_path / "budget_decoy"
    decoy_dir.mkdir(mode=0o700)
    os.chmod(decoy_dir, 0o700)

    budget_path = resolve_budget_path(str(real_dir / "shared.json"), proj, state_root=state)
    seq, _ = callers.reserve_budget(budget_path, policy, operation="one_shot", guests=["claude"], brief_sha256="a1", repo_root=proj)

    moved_dir = tmp_path / "budget_real_moved"
    os.rename(real_dir, moved_dir)
    real_dir.symlink_to(decoy_dir)
    with pytest.raises(PrivacyGateError, match="symlinked"):
        callers.finalize_budget(budget_path, seq, succeeded=1, failed=0, status="ok", repo_root=proj)
    with pytest.raises(PrivacyGateError, match="symlinked"):
        callers.reserve_budget(budget_path, policy, operation="one_shot", guests=["codex"], brief_sha256="a2", repo_root=proj)
    assert list(decoy_dir.iterdir()) == []

    # Restore real_dir; widen permissions to 0755 -> lock must refuse without touching ledger
    real_dir.unlink()
    os.rename(moved_dir, real_dir)
    os.chmod(real_dir, 0o755)
    with pytest.raises(PrivacyGateError, match="0700"):
        callers.finalize_budget(budget_path, seq, succeeded=1, failed=0, status="ok", repo_root=proj)
    os.chmod(real_dir, 0o700)

    # 3) Parent directory inside repo_root refused even when reserve_budget is called directly
    in_repo_dir = proj / "private_in_repo"
    in_repo_dir.mkdir(mode=0o700)
    os.chmod(in_repo_dir, 0o700)
    with pytest.raises(PrivacyGateError, match="outside project root"):
        callers.reserve_budget(in_repo_dir / "b.json", policy, operation="one_shot", guests=["claude"], brief_sha256="a3", repo_root=proj)

    # 4) Parent directory swap MID-LOCK cannot divert read or atomic write to the replacement symlink
    with caller_budget.file_lock(budget_path, repo_root=proj) as dir_fd:
        ledger = caller_budget._read_budget_locked(dir_fd, budget_path.name)
        assert ledger is not None
        os.rename(real_dir, moved_dir)
        real_dir.symlink_to(decoy_dir)
        ledger["events"][0]["succeeded"], ledger["events"][0]["failed"], ledger["events"][0]["status"] = 1, 0, "ok"
        ledger["calls_succeeded"] = 1
        caller_budget._write_budget_atomic_locked(dir_fd, budget_path.name, ledger)
        reloaded = caller_budget._read_budget_locked(dir_fd, budget_path.name)
        assert reloaded is not None and reloaded["calls_succeeded"] == 1
    assert list(decoy_dir.iterdir()) == []
    assert json.loads((moved_dir / "shared.json").read_text(encoding="utf-8"))["calls_succeeded"] == 1


def test_finalize_rejects_unknown_repeated_and_mismatched_outcomes(tmp_path: Path) -> None:
    proj, state, _ = _make_proj_and_state(tmp_path)
    policy = resolve_caller_policy("plan-builder")
    budget_path = resolve_budget_path(str(state / "finalize_guard.json"), proj, state_root=state)

    seq1, _ = callers.reserve_budget(
        budget_path, policy, operation="one_shot", guests=["claude"], brief_sha256="h1", repo_root=proj,
    )
    summary1 = callers.finalize_budget(budget_path, seq1, succeeded=1, failed=0, status="ok", repo_root=proj)
    assert summary1["calls_attempted"] == 1
    assert summary1["calls_succeeded"] == 1
    assert summary1["calls_failed"] == 0

    # Repeated finalization of already-finalized seq must fail without mutating counters
    with pytest.raises(CallerPolicyError, match="already finalized"):
        callers.finalize_budget(budget_path, seq1, succeeded=1, failed=0, status="ok", repo_root=proj)

    # Unknown reservation seq must fail without mutating counters
    with pytest.raises(CallerPolicyError, match="unknown budget reservation"):
        callers.finalize_budget(budget_path, 99, succeeded=1, failed=0, status="ok", repo_root=proj)

    # Invalid inputs (non-terminal status, negative, bool) fail before touching ledger
    with pytest.raises(CouncilInputError, match="final budget status"):
        callers.finalize_budget(budget_path, seq1, succeeded=1, failed=0, status="in_progress", repo_root=proj)
    with pytest.raises(CouncilInputError, match="finalize counts"):
        callers.finalize_budget(budget_path, seq1, succeeded=-1, failed=1, status="error", repo_root=proj)
    with pytest.raises(CouncilInputError, match="finalize counts"):
        callers.finalize_budget(budget_path, seq1, succeeded=True, failed=0, status="ok", repo_root=proj)

    # Mismatched outcome totals for an active reservation fail without mutating counters
    seq2, _ = callers.reserve_budget(
        budget_path, policy, operation="one_shot", guests=["codex"], brief_sha256="h2", repo_root=proj,
    )
    with pytest.raises(CallerPolicyError, match="do not match reserved attempts"):
        callers.finalize_budget(budget_path, seq2, succeeded=2, failed=0, status="ok", repo_root=proj)
    with pytest.raises(CallerPolicyError, match="do not match reserved attempts"):
        callers.finalize_budget(budget_path, seq2, succeeded=0, failed=0, status="ok", repo_root=proj)

    raw_mid = json.loads(budget_path.read_text(encoding="utf-8"))
    assert raw_mid["calls_succeeded"] == 1
    assert raw_mid["calls_failed"] == 0
    assert raw_mid["events"][1]["status"] == "in_progress"

    # Legitimate finalization of seq2 still succeeds cleanly
    summary2 = callers.finalize_budget(budget_path, seq2, succeeded=0, failed=1, status="error", repo_root=proj)
    assert summary2["calls_attempted"] == 2
    assert summary2["calls_succeeded"] == 1
    assert summary2["calls_failed"] == 1
