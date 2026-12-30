"""Keep a local verification failure separate from a decision about the whole plan."""

from pathlib import Path
from typing import Any

import article_block as ab
import auto_dispatch as ad
import auto_policy as ap
import auto_triage as at
import manifest_io as mio
import run_state_io as rsi
import ship_state_io as ssio
from verify_paths import verify_state_path


def verification_stop(plan_dir: str | Path, sid: str, info: dict[str, Any] | None) -> dict[str, Any]:
    """Only a known session limit can leave an independent branch runnable."""
    if not info:
        return {}
    kind = info.get("kind")
    local = kind in ("rework_exhausted", "stagnation_halt", "review_format_exhausted") or (
        kind == "action_budget" and info.get("budget_scope") == "session"
    )
    if not local:
        return {"next": "stop", "owner_required": True, "kind": kind or "protected_or_unknown"}
    err, context = at.manifest_rail_context(plan_dir, sid)
    if err or not ap.classify_safety_rail("rework", context).allowed_auto:
        return {"next": "stop", "owner_required": True, "kind": "protected_or_unknown"}
    manifest = mio.load_manifest(plan_dir)
    statuses = ab.read_all_statuses((Path(plan_dir) / "PLAN.html").read_text())
    blocked = {s["id"] for s in manifest["sessions"] if statuses.get(s["id"]) == "BLOCKED"}
    if sid not in blocked or ad.active_plan_wide_stop(plan_dir, manifest, statuses):
        return {"next": "stop", "owner_required": True, "kind": "plan_wide_stop"}
    excluded = blocked | ad.compute_blocked_by_upstream(manifest, blocked)
    running = any(s["id"] not in excluded and statuses.get(s["id"]) == "DOING" for s in manifest["sessions"])
    can_continue = running or bool(ad._strict_ready_sessions(manifest, statuses, excluded, set()))
    if can_continue:
        at._record_local_block(plan_dir, sid, info["reason"], ap.RAIL_CIRCUIT_BREAKER, kind=kind)
    return {"next": "continue_independent" if can_continue else "report_blocker",
            "owner_required": False, "kind": kind, "remaining_retries": 0}


def report(halt: dict[str, Any]) -> dict[str, Any]:
    """A repeated plan query must not turn a technical report into a new owner request."""
    if halt.get("kind") != "verification_limit":
        return {}
    return {"hint": "Keep the failed session blocked until the cause is resolved.",
            "recovery": {"next": "report_blocker", "owner_required": False,
                         "remaining_retries": 0, "session": halt["by_session"]}}


def settle(plan_dir: str | Path, action: dict[str, Any], statuses: dict[str, str]) -> None:
    """Restore the named clear-halt target once independent work is complete."""
    if action.get("action") != "blocked" or action.get("ack_required") or "DOING" in statuses.values():
        return
    ids = action.get("sessions") or []
    if not ids or rsi.lock_holder(plan_dir):
        return
    local = rsi.load_state(plan_dir).get("local_blocks") or {}
    if any(not local.get(sid, {}).get("kind") or local[sid].get("rail") != ap.RAIL_CIRCUIT_BREAKER for sid in ids):
        return
    sid = ids[0]
    state = rsi.set_halt(plan_dir, local[sid]["reason"], sid, kind="verification_limit")
    action.update(report(state["halt"]))
    action["reason"] = local[sid]["reason"]


def describe_batch(plan_dir: str | Path, manifest: dict[str, Any], action: dict[str, Any], args: Any = None) -> None:
    """Preview only the chosen batch. Never rewrite a manifest during a run."""
    import auto_rework  # noqa: PLC0415
    import review_scope  # noqa: PLC0415

    for member in action.get("batch", []):
        sid = member["id"]
        cfg = auto_rework.build_breaker_config(plan_dir, args, session_id=sid)
        counts = ap.get_auto_action_counts(plan_dir, sid)
        elapsed = ap.clock_elapsed(plan_dir)["plan_active_elapsed_s"]
        prior = ssio.read_json_with_bak(verify_state_path(plan_dir, sid)) or {}
        used = prior.get("rework_count", 0)
        member["recovery_limits"] = {
            "max_rework": cfg.max_rework, "source": cfg.max_rework_source,
            "rework_left": max(0, cfg.max_rework - used) if type(used) is int and used >= 0 else None,
            "consolidation_round": cfg.consolidation_round if cfg.max_rework else None,
            "session_actions_left": max(0, cfg.max_session_auto_actions - counts["session_auto_actions"]),
            "plan_actions_left": max(0, cfg.max_plan_auto_actions - counts["plan_auto_actions"]),
            "plan_seconds_left": max(0, int(cfg.plan_stop_s - elapsed)),
        }
        member["review_scope"] = review_scope.preview(manifest, sid)
