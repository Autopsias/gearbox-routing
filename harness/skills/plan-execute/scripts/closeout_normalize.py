"""Zero-cost closeout normalization and 1-shot schema-repair marking (SH-01).

Split out of `closeout_pipeline.py` to keep that module under the 500 LOC bound
and keep `parse_and_validate_schema` within the complexity limit.
"""

from __future__ import annotations

import json
import re
from typing import Any

import safe_json as sj

DEFAULT_NOT_RUN_REASON = "not run (no reason provided)"

_HARMLESS_TAIL_RE = re.compile(r'^(?:[\s"\'}\],;.:`\\/-]+|(?:</[A-Za-z0-9_-]+>\s*)+)$')
_CLOSEOUT_FIELDS = frozenset({
    "result", "session", "items_completed", "items_blocked", "notes",
    "human_checkpoint_reason", "decision_brief", "plan_impact", "evidence",
    "dispatch_next", "review_base", "verify_skill",
})


def _contains_closeout_key(obj: Any) -> bool:
    if isinstance(obj, dict):
        return any(k in _CLOSEOUT_FIELDS or _contains_closeout_key(v) for k, v in obj.items())
    if isinstance(obj, list):
        return any(_contains_closeout_key(v) for v in obj)
    return False


def is_harmless_trailing_debris(tail: str) -> bool:
    """True when trailing text after a single closeout block is non-substantive debris."""
    if _HARMLESS_TAIL_RE.fullmatch(tail):
        return True
    if not tail.startswith('"'):
        return False
    cand = '{"_": "' + tail
    for _ in range(4):
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return not _contains_closeout_key(parsed)
        except json.JSONDecodeError:
            if not cand.endswith(("}", "]")):
                break
            cand = cand[:-1].rstrip()
    return False


def try_strip_tail(blocks: list[Any], inner: str, tail: str) -> dict[str, Any] | None:
    """Recover a single valid closeout block followed only by harmless trailing debris."""
    if len(blocks) != 1 or not is_harmless_trailing_debris(tail):
        return None
    if not isinstance(sj.load_dict(inner), dict):
        return None
    return {
        "status": "ok",
        "json_text": inner,
        "warnings": [f"closeout_normalized: stripped harmless trailing debris ({len(tail)} chars)"],
    }


def normalize_schema_fields(data: dict[str, Any]) -> list[str]:
    """Supply default non-empty `verify_skill.reason` when `result` is `not_run`."""
    warnings: list[str] = []
    vs = data.get("verify_skill")
    if isinstance(vs, dict) and vs.get("result") == "not_run":
        reason = vs.get("reason")
        if reason is None or (isinstance(reason, str) and not reason.strip()):
            vs["reason"] = DEFAULT_NOT_RUN_REASON
            warnings.append("closeout_normalized: defaulted empty verify_skill.reason for not_run")
    return warnings


def _normalize_notes(
    data: dict[str, Any], scope: set[str], by_fold: dict[str, list[str]],
) -> list[str]:
    """Case-fold matching item keys in notes without overwriting an existing canonical key."""
    notes = data.get("notes")
    if not isinstance(notes, dict):
        return []
    warnings: list[str] = []
    rebuilt: dict[str, Any] = {}
    for k, v in notes.items():
        if isinstance(k, str) and k not in scope:
            matches = by_fold.get(k.casefold(), [])
            if len(matches) == 1 and matches[0] not in notes and matches[0] not in rebuilt:
                rebuilt[matches[0]] = v
                warnings.append(f"closeout_normalized: notes {k!r} -> {matches[0]!r}")
                continue
        rebuilt[k] = v
    data["notes"] = rebuilt
    return warnings


def normalize_item_ids(
    data: dict[str, Any], session_items: list[str] | set[str],
) -> tuple[list[str], list[str]]:
    """Case-fold item IDs in items_completed/items_blocked/notes on unique scope match.

    Returns ``(warnings, violations)``; any duplicate produced by case-folding is
    reported as a semantic violation instead of silently double-counting.
    """
    scope = set(session_items)
    by_fold: dict[str, list[str]] = {}
    for item in session_items:
        by_fold.setdefault(item.casefold(), []).append(item)
    warnings: list[str] = []
    violations: list[str] = []
    for key in ("items_completed", "items_blocked"):
        normalized: list[str] = []
        sources_by_target: dict[str, list[str]] = {}
        for item in data[key]:
            matches = by_fold.get(item.casefold(), []) if item not in scope else []
            target = matches[0] if len(matches) == 1 else item
            if target != item:
                warnings.append(f"closeout_normalized: {key} {item!r} -> {target!r}")
            normalized.append(target)
            sources_by_target.setdefault(target, []).append(item)
        for target, raws in sources_by_target.items():
            if len(raws) > 1 and any(r != target for r in raws):
                violations.append(
                    f"{key} has duplicate item {target!r} after case-folding {raws!r}"
                )
        data[key] = normalized
    warnings.extend(_normalize_notes(data, scope, by_fold))
    return warnings, violations


def mark_retryable_schema(
    step: dict[str, Any], session_id: str, plan_dir: Any, schema_repair_attempts: int,
    *, args: Any = None,
) -> dict[str, Any]:
    """Mark first remaining schema error retryable after rail/breaker checks under --auto."""
    if step.get("status") != "schema_error":
        return step
    if schema_repair_attempts >= 1 or plan_dir is None:
        step["retryable_schema_error"] = False
        return step
    import auto_policy as ap  # noqa: PLC0415
    import auto_rework as arw  # noqa: PLC0415

    if not ap.get_auto_mode(plan_dir, args):
        step["retryable_schema_error"] = False
        return step
    rail = ap.classify_safety_rail("closeout_repair", {"session_id": session_id})
    if not rail.allowed_auto:
        step["retryable_schema_error"] = False
        step["auto_rail_blocked"] = rail.to_dict()
        return step
    counts = ap.get_auto_action_counts(plan_dir, session_id)
    elapsed = ap.clock_elapsed(plan_dir, session_id)
    verdict = ap.evaluate_breaker(
        {
            **counts,
            "session_active_elapsed_s": elapsed["session_active_elapsed_s"],
            "plan_active_elapsed_s": elapsed["plan_active_elapsed_s"],
        },
        arw.build_breaker_config(plan_dir, args),
    )
    if verdict["action"] == "halt":
        step["retryable_schema_error"] = False
        step["auto_breaker_halted"] = verdict
        return step
    step["auto_action_charge"] = ap.charge_auto_action(plan_dir, session_id, "repair")
    ap.record_auto_decision(
        plan_dir, session_id, "closeout_repair", "retry_schema_repair",
        ("retry_schema_repair", "halt"), rail,
        f"1-shot schema repair retry for {session_id}: {step.get('error', 'schema_error')}",
    )
    step["retryable_schema_error"] = True
    return step
