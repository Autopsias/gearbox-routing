"""Shared synthetic observation builders for test_compare_reviews.py."""
from __future__ import annotations

from typing import Any


def make_reviewer(
    *,
    status: str = "completed",
    provider: str = "anthropic",
    model: str = "claude-opus-5-5",
    cost_usd: float | None = 0.05,
    level: str = "high",
    obs_level: str | None = "high",
    level_conf: str = "confirmed",
    process_started: bool = True,
    bytes_sent: int = 2048,
    model_conf: str = "confirmed",
) -> dict[str, Any]:
    return {
        "provider": provider,
        "model": model,
        "observed_model": model,
        "requested_thinking_level": level,
        "observed_thinking_level": obs_level,
        "status": status,
        "model_confirmation": model_conf,
        "thinking_level_confirmation": level_conf,
        "cost_usd": cost_usd,
        "process_started": process_started,
        "bytes_sent": bytes_sent,
    }


def make_trial(
    case_id: str,
    arm: str,
    *,
    scenario: str = "hidden_nested_project",
    status: str = "completed",
    reviewers: list[dict[str, Any]] | None = None,
    verified_issues: list[dict[str, Any]] | None = None,
    plan_items: list[dict[str, Any]] | None = None,
    snapshot_digest: str | None = "sha256:snap-1",
    evidence_digest: str | None = "sha256:ev-1",
    packet_digest: str | None = "sha256:pkt-1",
    level: str = "high",
    trial_limits: dict[str, Any] | None = None,
    elapsed_seconds: float = 1.0,
    replicate_id: str | None = None,
    execution_mode: str | None = None,
    replay_stub_used: bool | None = None,
) -> dict[str, Any]:
    default_revs = {
        "single_a": [make_reviewer()],
        "repeat_a": [make_reviewer(), make_reviewer()],
        "single_b": [make_reviewer(provider="openai", model="gpt-6.2-sol", cost_usd=None)],
        "pair_ab": [make_reviewer(), make_reviewer(provider="openai", model="gpt-6.2-sol", cost_usd=None)],
        "pair_ba": [make_reviewer(provider="openai", model="gpt-6.2-sol", cost_usd=None), make_reviewer()],
    }
    row: dict[str, Any] = {
        "case_id": case_id,
        "scenario": scenario,
        "arm": arm,
        "status": status,
        "capped": False,
        "shared_thinking_level": level,
        "trial_limits": {"timeout_seconds": 30.0, "max_files": 200} if trial_limits is None else trial_limits,
        "snapshot_digest": snapshot_digest,
        "evidence_digest": evidence_digest,
        "packet_digest": packet_digest,
        "elapsed_seconds": elapsed_seconds,
        "reviewer_results": default_revs[arm] if reviewers is None else reviewers,
        "verified_issues": verified_issues or [],
        "plan_items": plan_items or [],
    }
    if replicate_id is not None:
        row["replicate_id"] = replicate_id
    if execution_mode is not None:
        row["execution_mode"] = execution_mode
    if replay_stub_used is not None:
        row["replay_stub_used"] = replay_stub_used
    return row


def make_obs(
    trials: list[dict[str, Any]],
    *,
    source_kind: str = "offline_replay",
    level: str = "high",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": "repo-review-eval-observations/v1",
        "source_kind": source_kind,
        "shared_thinking_level": level,
        "limits": {"timeout_seconds": 30.0},
        "trials": trials,
    }
    if extra:
        payload.update(extra)
    return payload


def make_auth_issue(issue_id: str = "RR-AUTH", line: int = 4) -> tuple[dict[str, Any], dict[str, Any]]:
    issue = {
        "id": issue_id,
        "locations": [{"path": "packages/webhook-worker/worker.py", "start_line": line, "end_line": line}],
    }
    item = {
        "issue_id": issue_id,
        "title": "Webhook signature check bypassed by constant True",
        "likely_files": ["packages/webhook-worker/worker.py"],
        "evidence": f"packages/webhook-worker/worker.py:{line} always accepts forged signatures.",
    }
    return issue, item
