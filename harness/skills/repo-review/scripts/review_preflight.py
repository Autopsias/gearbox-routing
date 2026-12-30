"""review_preflight.py — per-provider egress verdicts before any owner question.

Reuses review_packet_policy.authorize_destination; adds no new decision logic.
"""
from __future__ import annotations

import datetime
import os
from pathlib import Path
from typing import Any

import review_packet_fs as rpf
import review_packet_policy as rpp
import review_packet_scan as rps

OPT_IN_DAYS = 7


def opt_in_entry(real_root: str, day: str) -> dict[str, str]:
    """The exact entry to add under the provider's opt-in block (owner fills approved_by)."""
    expiry = (datetime.date.fromisoformat(day) + datetime.timedelta(days=OPT_IN_DAYS)).isoformat()
    return {"repo_path": real_root, "approved_by": "<owner name>", "date": day, "expiry": expiry}


def evaluate(policy: rpp.TrustedPolicy, sensitivity: Any) -> dict[str, Any]:
    """Return {provider: {allowed, reason, add_entry?}} for every external provider."""
    day = rpp.current_date_iso()
    out: dict[str, Any] = {}
    for dest in sorted(rpp.CONFIGURED_EXTERNAL_PROVIDERS):
        auth = rpp.authorize_destination(dest, policy, sensitivity)
        row: dict[str, Any] = {"status": "allowed" if auth.allowed else "refused", "reason": auth.reason}
        block = rpp._OPT_IN_BLOCKS.get(dest)
        if not auth.allowed and block is not None and "missing unexpired" in auth.reason:
            row["add_to_block"] = f"codex_peer.data_sensitivity_guard.{block[0]}"
            row["add_entry"] = opt_in_entry(os.path.realpath(sensitivity.real_root), day)
        out[dest] = row
    return out


def run(repo: str, routing_path: str | None) -> dict[str, Any]:
    """Load the policy, scan the repository once, and evaluate every provider."""
    policy = rpp.load_trusted_policy(routing_path, target_root=repo) if routing_path else None
    if policy is None or not policy.loaded:
        return {"error": (policy.error if policy else None) or "unknown_policy: routing file not found"}
    with rpf.PrivateWorkspace(repo, prefix="rr-pre-") as priv_tmp:
        sens = rps.scan_repo_sensitivity(Path(repo), policy, temp_parent=priv_tmp)
    return {"repo": sens.real_root, "clean": sens.is_clean, "providers": evaluate(policy, sens)}
