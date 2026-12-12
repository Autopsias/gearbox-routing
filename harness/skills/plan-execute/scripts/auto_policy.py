"""Fail-closed 5-rail safety classifier, circuit-breaker engine, and auto-decision audit trail.

Governs `/plan-execute --auto` tactical autonomy. Unknown, null, or ambiguous inputs fail
closed (`allowed_auto=False`). Policy reads anchor to the verified non-linked main checkout
root via `git rev-parse --git-common-dir` — never a linked session worktree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
from typing import Any

from auto_policy_accept import _ACCEPT_RESOLVED, _accept_one, _rule_conditions
from auto_policy_paths import (  # noqa: F401
    SECRET_PATH_PATTERNS, find_restricted_or_secret_paths,
    is_restricted_or_secret_path, resolve_main_checkout_root,
)
from auto_policy_state import (  # noqa: F401
    CHARGED_AUTO_ACTIONS, ZERO_COST_AUTO_ACTIONS, CorruptStateError, charge_auto_action,
    clock_elapsed, clock_pause, clock_resume, clock_start, get_auto_action_counts,
    get_auto_mode, is_charged_action, mark_session_clock_notice, record_auto_decision, set_auto_mode,
)

RAIL_IRREVERSIBLE_EXTERNAL = "irreversible_external"
RAIL_SECURITY_EGRESS_WAIVER = "security_egress_waiver"
RAIL_AUTH_CREDENTIALS = "auth_credentials"
RAIL_HUMAN_ONLY_OR_SCOPE_CUT = "human_only_or_scope_cut"
RAIL_CIRCUIT_BREAKER = "circuit_breaker"
RAIL_UNKNOWN_FAIL_CLOSED = "unknown_fail_closed"
# The rail's order number in references/auto-safety-contract.md section 1 (unknown_fail_closed has none).
RAIL_NUMBER = {RAIL_IRREVERSIBLE_EXTERNAL: 1, RAIL_SECURITY_EGRESS_WAIVER: 2, RAIL_AUTH_CREDENTIALS: 3,
               RAIL_HUMAN_ONLY_OR_SCOPE_CUT: 4, RAIL_CIRCUIT_BREAKER: 5}

SAFE_EVENT_KINDS = frozenset({
    "rework", "verify_rework", "rework_review", "triage", "auto_triage", "blocked_triage",
    "hygiene", "dirty_tree_hygiene", "hygiene_commit", "hygiene_quarantine",
    "repair", "auto_repair", "closeout_repair", "empty_surface_auto_base", "dispatch_retry", "transport_retry",
    "consolidate", "consolidation", "gate_ack", "notify_and_continue", "session_review_ack",
    "batch_continue", "next_batch", "in_branch_edit", "local_test", "local_commit", "shipping",
})

_RAIL1_EVENTS = frozenset({
    "prod_deploy", "deploy", "destructive_db", "destructive_data",
    "external_comms", "force_push", "irreversible_external",
})
_RAIL1_FLAGS = (
    "prod_deploy", "is_prod_deploy", "deploy_prod", "destructive_db", "destructive_data",
    "destructive_op", "external_comms", "external_send", "external_side_effect",
    "force_push", "git_force_push", "history_rewrite", "irreversible_external",
)
_RAIL2_EVENTS = frozenset({
    "gitleaks", "gitleaks_hit", "secret_leak", "sensitive_path",
    "settings_widening", "waive_security_finding", "security_egress_waiver", "security_waiver",
})
_RAIL2_FLAGS = (
    "gitleaks", "gitleaks_hit", "secret_detected", "settings_widening", "widens_settings",
    "widens_permissions", "permission_widening", "waive_security_finding",
    "waive_adversarial_finding", "waive_red_finding", "security_waiver", "egress_violation", "unapproved_egress",
)
_RAIL3_EVENTS = frozenset({
    "auth_credentials", "auth_prompt", "expired_token", "mfa_required",
    "missing_key", "billing", "deploy_auth_stale", "credentials",
})
_RAIL3_FLAGS = (
    "auth_required", "auth_prompt", "expired_token", "token_expired", "mfa", "mfa_required",
    "missing_key", "missing_credentials", "credentials_required",
    "billing", "billing_required", "paid_action", "external_account", "deploy_auth_stale",
)
_RAIL4_EVENTS = frozenset({"human_checkpoint", "human_only", "scope_cut", "core_spec_cut", "human_only_or_scope_cut"})
_RAIL4_FLAGS = (
    "requires_human_checkpoint", "require_human_checkpoint",
    "guards_irreversible", "irreversible", "core_spec_cut", "scope_cut", "drops_core_spec",
)
_RAIL5_EVENTS = frozenset({"circuit_breaker", "breaker_halt", "budget_exhausted", "stagnation_halt", "wall_clock_expired"})
_RAIL5_FLAGS = (
    "circuit_breaker_tripped", "breaker_tripped", "breaker_halt",
    "budget_exhausted", "wall_clock_expired", "stagnation_halted", "rework_exhausted",
)

MAX_REWORK_CEILING = 5
DEFAULT_PLAN_ACTION_FLOOR = 25


@dataclass(frozen=True)
class SafetyDecision:
    allowed_auto: bool
    rail: str | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {"allowed_auto": self.allowed_auto, "rail": self.rail, "reason": self.reason}


@dataclass(frozen=True)
class CircuitBreakerConfig:
    max_rework: int = 4
    consolidation_round: int = 2
    stagnation_limit: int = 2
    session_wall_min: float = 45.0
    plan_wall_min: float = 600.0
    max_session_auto_actions: int = 8
    max_plan_auto_actions: int = DEFAULT_PLAN_ACTION_FLOOR
    total_sessions: int | None = None

    def __post_init__(self) -> None:
        if self.max_rework < 0 or self.max_rework > MAX_REWORK_CEILING:
            raise ValueError(f"max_rework={self.max_rework} outside 0..{MAX_REWORK_CEILING}")
        if self.total_sessions is not None and self.max_plan_auto_actions == DEFAULT_PLAN_ACTION_FLOOR:
            object.__setattr__(self, "max_plan_auto_actions", plan_action_budget(self.total_sessions))


@dataclass
class CircuitBreakerState:
    rework_round: int = 0
    session_active_elapsed_s: float = 0.0
    plan_active_elapsed_s: float = 0.0
    session_auto_actions: int = 0
    plan_auto_actions: int = 0
    findings_by_gate: dict[str, list[Any]] = field(default_factory=dict)
    esc_state: dict[str, Any] | None = None
    failing_review: bool = False
    consolidation_done: bool = False


def plan_action_budget(total_sessions: int) -> int:
    """Scaled plan-wide autonomous action budget: max(25, 4 * total_sessions)."""
    return max(DEFAULT_PLAN_ACTION_FLOOR, 4 * max(0, int(total_sessions)))


_TRUE_STRINGS = frozenset({"true", "1", "yes", "y", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "n", "off", ""})
_VALID_BREAKER_ACTIONS = frozenset({"continue", "consolidate", "halt"})


def _parse_strict_bool(value: Any) -> bool | None:
    """3-way strict boolean parser: True, False, or None (ambiguous -> fail closed)."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return True if value == 1 else (False if value == 0 else None)
    if isinstance(value, str):
        low = value.strip().lower()
        return True if low in _TRUE_STRINGS else (False if low in _FALSE_STRINGS else None)
    return None


def _scan_rail_flags(mapping: dict[str, Any], keys: tuple[str, ...]) -> tuple[str | None, str | None]:
    ambiguous: str | None = None
    for key in keys:
        if key not in mapping:
            continue
        parsed = _parse_strict_bool(mapping[key])
        if parsed is True:
            return key, None
        if parsed is None and ambiguous is None:
            ambiguous = key
    return None, ambiguous


def _flag_reason(hit: str | None, amb: str | None) -> str | None:
    return hit or (f"ambiguous {amb}" if amb else None)


def _optional_str(mapping: dict[str, Any], key: str) -> tuple[bool, str]:
    """Return (True, normalized) if key is absent/None/str; (False, '') for non-string values."""
    val = mapping.get(key)
    if val is None:
        return True, ""
    if isinstance(val, str):
        return True, val.strip().lower()
    return False, ""


def _check_rail1(kind: str, ctx: dict[str, Any]) -> SafetyDecision | None:
    hit = _flag_reason(*_scan_rail_flags(ctx, _RAIL1_FLAGS))
    ok, target = _optional_str(ctx, "deploy_target")
    if not ok:
        return SafetyDecision(False, RAIL_IRREVERSIBLE_EXTERNAL, f"rail 1: invalid deploy_target={ctx['deploy_target']!r}")
    if kind in _RAIL1_EVENTS or hit or target in {"prod", "production", "live"}:
        return SafetyDecision(False, RAIL_IRREVERSIBLE_EXTERNAL, f"rail 1: {hit or target or kind}")
    return None


def _check_rail2(kind: str, ctx: dict[str, Any]) -> SafetyDecision | None:
    hit = _flag_reason(*_scan_rail_flags(ctx, _RAIL2_FLAGS))
    if kind in _RAIL2_EVENTS or hit:
        return SafetyDecision(False, RAIL_SECURITY_EGRESS_WAIVER, f"rail 2: {hit or kind}")
    for key in ("paths", "changed_paths", "touched_paths"):
        if key in ctx and is_restricted_or_secret_path(ctx[key], ctx.get("plan_dir")):
            return SafetyDecision(False, RAIL_SECURITY_EGRESS_WAIVER, f"rail 2: restricted path ({key})")
    return None


def _check_rail3(kind: str, ctx: dict[str, Any]) -> SafetyDecision | None:
    hit = _flag_reason(*_scan_rail_flags(ctx, _RAIL3_FLAGS))
    ok, owner_call = _optional_str(ctx, "owner_call")
    if not ok:
        return SafetyDecision(False, RAIL_AUTH_CREDENTIALS, f"rail 3: invalid owner_call={ctx['owner_call']!r}")
    if kind in _RAIL3_EVENTS or hit or owner_call in {"credentials", "money"}:
        return SafetyDecision(False, RAIL_AUTH_CREDENTIALS, f"rail 3: {hit or owner_call or kind}")
    return None


def _check_rail4(kind: str, ctx: dict[str, Any]) -> SafetyDecision | None:
    raw_dispatch = ctx.get("dispatch")
    if raw_dispatch is not None and not isinstance(raw_dispatch, dict):
        return SafetyDecision(False, RAIL_HUMAN_ONLY_OR_SCOPE_CUT, "rail 4: malformed dispatch")
    dispatch = raw_dispatch or {}
    hit = _flag_reason(*_scan_rail_flags(ctx, _RAIL4_FLAGS)) or _flag_reason(*_scan_rail_flags(dispatch, _RAIL4_FLAGS))
    if kind in _RAIL4_EVENTS or hit:
        return SafetyDecision(False, RAIL_HUMAN_ONLY_OR_SCOPE_CUT, f"rail 4: {hit or kind}")
    return None


def _breaker_action_blocks(mapping: dict[str, Any], key: str, *, required: bool = False) -> bool:
    if mapping.get(key) is None:
        return required
    ok, norm = _optional_str(mapping, key)
    return (not ok) or norm == "halt" or norm not in _VALID_BREAKER_ACTIONS


def _check_rail5(kind: str, ctx: dict[str, Any]) -> SafetyDecision | None:
    hit = _flag_reason(*_scan_rail_flags(ctx, _RAIL5_FLAGS))
    if kind in _RAIL5_EVENTS or hit:
        return SafetyDecision(False, RAIL_CIRCUIT_BREAKER, f"rail 5: {hit or kind}")
    if _breaker_action_blocks(ctx, "breaker_action"):
        return SafetyDecision(False, RAIL_CIRCUIT_BREAKER, f"rail 5: breaker_action={ctx.get('breaker_action')!r}")
    raw_breaker = ctx.get("breaker")
    if raw_breaker is not None:
        if not isinstance(raw_breaker, dict) or _breaker_action_blocks(raw_breaker, "action", required=True):
            return SafetyDecision(False, RAIL_CIRCUIT_BREAKER, "rail 5: invalid or halting breaker")
    return None


def classify_safety_rail(event_kind: Any, context: Any) -> SafetyDecision:
    """Classify an event against rails 1..5 in strict order; unknown/null/ambiguous fail closed."""
    kind = event_kind.strip().lower() if isinstance(event_kind, str) else ""
    ctx = context if isinstance(context, dict) else {}
    for checker in (_check_rail1, _check_rail2, _check_rail3, _check_rail4, _check_rail5):
        verdict = checker(kind, ctx)
        if verdict is not None:
            return verdict
    if not kind:
        return SafetyDecision(False, RAIL_UNKNOWN_FAIL_CLOSED, "missing or non-string event_kind")
    if not isinstance(context, dict):
        return SafetyDecision(False, RAIL_UNKNOWN_FAIL_CLOSED, "null or non-dict context")
    if _parse_strict_bool(ctx.get("ambiguous")) is not False:
        return SafetyDecision(False, RAIL_UNKNOWN_FAIL_CLOSED, "ambiguous context")
    if kind not in SAFE_EVENT_KINDS:
        return SafetyDecision(False, RAIL_UNKNOWN_FAIL_CLOSED, f"unknown event_kind: {kind}")
    return SafetyDecision(True, None, f"allowed tactical event: {kind}")


def is_ladder_exhausted(esc_state: dict[str, Any] | None) -> bool:
    """Exhaustion predicate aligned with `escalation.py:329` compute() output."""
    if not isinstance(esc_state, dict):
        return True
    return bool(esc_state.get("ladder_exhausted")) or not esc_state.get("remaining")


def canonical_finding_signature(findings: Any) -> str:
    """Stable hash of canonicalized blocking findings for flapping detection."""
    if isinstance(findings, str):
        payload = " ".join(findings.strip().lower().split())
    elif isinstance(findings, (list, tuple, set)):
        payload = "\n".join(sorted(
            json.dumps(f, sort_keys=True, ensure_ascii=False)
            if isinstance(f, dict) else " ".join(str(f).strip().lower().split())
            for f in findings
        ))
    else:
        payload = str(findings)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _extract_count_and_sig(entry: Any) -> tuple[int | None, str | None]:
    if isinstance(entry, int) and not isinstance(entry, bool):
        return entry, None
    if isinstance(entry, (list, tuple)):
        return len(entry), (canonical_finding_signature(entry) if entry else None)
    if not isinstance(entry, dict):
        return None, None
    count = entry.get("count", entry.get("blocking_count"))
    findings = entry.get("findings")
    if isinstance(count, bool) or not isinstance(count, int):
        count = len(findings) if isinstance(findings, (list, tuple)) else None
    sig = entry.get("signature")
    if sig is None and "findings" in entry:
        sig = canonical_finding_signature(findings) if findings else None
    return count, (str(sig) if sig else None)


def _has_non_shrinking_streak(counts: list[int], limit: int) -> bool:
    streak = 0
    for i in range(len(counts) - 1, 0, -1):
        if counts[i] > 0 and counts[i] >= counts[i - 1]:
            streak += 1
        else:
            break
    return limit > 0 and streak >= limit


def _gate_stagnation_reason(gate: str, history: list[Any], limit: int, esc_state: Any) -> str | None:
    if not history or _extract_count_and_sig(history[-1])[0] == 0:
        return None
    pairs = [_extract_count_and_sig(entry) for entry in history]
    counts = [c for c, _ in pairs if c is not None]
    sigs = [s for _, s in pairs if s is not None]
    if _has_non_shrinking_streak(counts, limit):
        return f"gate {gate}: {limit} consecutive non-shrinking finding rounds ({counts})"
    if len(sigs) >= 3 and sigs[-1] != sigs[-2] and sigs[-1] in sigs[:-2] and is_ladder_exhausted(esc_state):
        return f"gate {gate}: A->B->A finding signature flapping after ladder exhausted"
    return None


def _sget(state: CircuitBreakerState | dict[str, Any], key: str, default: Any = None) -> Any:
    return state.get(key, default) if isinstance(state, dict) else getattr(state, key, default)


def _is_nonneg_finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _validate_breaker_state(state: Any) -> str | None:
    for key in ("session_active_elapsed_s", "plan_active_elapsed_s"):
        val = _sget(state, key, 0.0)
        if not _is_nonneg_finite(val):
            return f"invalid breaker state: {key}={val!r}"
    for key in ("session_auto_actions", "plan_auto_actions", "rework_round"):
        val = _sget(state, key, 0)
        if not _is_nonneg_int(val):
            return f"invalid breaker state: {key}={val!r}"
    return None


def _hard_cap_reason(state: Any, cfg: CircuitBreakerConfig) -> tuple[str, str] | None:
    """(kind, reason) of the first hard cap hit, or None. `kind` lets --auto tell the
    plan ceiling and the action budget (always halt) from the rework cap (rn-02)."""
    s_act = int(_sget(state, "session_auto_actions", 0) or 0)
    p_act = int(_sget(state, "plan_auto_actions", 0) or 0)
    if s_act >= cfg.max_session_auto_actions:
        return "action_budget", f"session auto-action budget exhausted ({s_act}/{cfg.max_session_auto_actions})"
    if p_act >= cfg.max_plan_auto_actions:
        return "action_budget", f"plan auto-action budget exhausted ({p_act}/{cfg.max_plan_auto_actions})"
    p_wall = float(_sget(state, "plan_active_elapsed_s", 0.0) or 0.0)
    # The session clock is a notice (auto_rework.note_session_clock), never a halt; the plan clock halts.
    if p_wall >= cfg.plan_wall_min * 60.0:
        return "plan_ceiling", f"plan active wall-clock cap reached ({p_wall:.0f}s/{cfg.plan_wall_min * 60:.0f}s)"
    rework = int(_sget(state, "rework_round", 0) or 0)
    if rework >= cfg.max_rework:
        return "rework_exhausted", f"max_rework cap reached ({rework}/{cfg.max_rework})"
    return None


def evaluate_breaker(
    state: CircuitBreakerState | dict[str, Any], config: CircuitBreakerConfig | None = None,
) -> dict[str, Any]:
    """Evaluate hard caps, per-gate stagnation, and round-2 consolidation in strict precedence."""
    cfg = config or CircuitBreakerConfig()
    invalid_reason = _validate_breaker_state(state)
    if invalid_reason:
        return {"action": "halt", "rail": RAIL_CIRCUIT_BREAKER, "reason": invalid_reason, "kind": "invalid_state"}
    cap = _hard_cap_reason(state, cfg)
    if cap:
        return {"action": "halt", "rail": RAIL_CIRCUIT_BREAKER, "reason": cap[1], "kind": cap[0]}
    esc = _sget(state, "esc_state", None)
    for gate, history in (_sget(state, "findings_by_gate", {}) or {}).items():
        if isinstance(history, list):
            reason = _gate_stagnation_reason(gate, history, cfg.stagnation_limit, esc)
            if reason:
                return {"action": "halt", "rail": RAIL_CIRCUIT_BREAKER, "reason": reason, "kind": "stagnation_halt"}
    rework = int(_sget(state, "rework_round", 0) or 0)
    if (
        bool(_sget(state, "failing_review", False))
        and not bool(_sget(state, "consolidation_done", False))
        and rework == cfg.consolidation_round
    ):
        return {"action": "consolidate", "rail": None, "reason": f"failing review at round {rework}: consolidate"}
    return {"action": "continue", "rail": None, "reason": "within circuit-breaker budgets"}


def accept_open_eligibility(
    gate_ledgers: dict[str, list[dict[str, Any]] | None], rule_text: Any, restricted: Any,
) -> dict[str, Any]:
    """Pure: may --auto accept the open findings of these failed review gates (rn-02)?

    `gate_ledgers` maps each failed gate to its FULL review ledger (all attempts), or None
    when the gate is not an LLM review gate or has no ledger. `restricted` is the set of
    finding files the path policy flagged, or None when that check could not run.
    Severity per id is the highest the ledger ever recorded. Fails closed on anything else.
    """
    def no(why: str) -> dict[str, Any]:
        return {"eligible": False, "reason": why, "findings": []}

    if not gate_ledgers:
        return no("no failed review gate is attributed")
    if restricted is None:
        return no("the restricted-path check could not run")
    conds, out = _rule_conditions(rule_text), []
    for gate, recs in gate_ledgers.items():
        if recs is None:
            return no(f"gate {gate} is not an LLM review gate with a findings ledger")
        rows = sorted((r for r in recs if isinstance(r, dict) and r.get("kind") == "finding"),
                      key=lambda r: r.get("attempt", 0) if isinstance(r.get("attempt"), int) else 0)
        if not rows or any(not r.get("fid") for r in rows):
            return no(f"gate {gate} has no usable ledger history")
        by_id: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_id.setdefault(str(r["fid"]), []).append(r)
        unresolved = {fid: h for fid, h in by_id.items() if h[-1].get("status", "open") not in _ACCEPT_RESOLVED}
        if not unresolved:
            return no(f"gate {gate} failed with zero open findings in its ledger")
        for fid, hist in unresolved.items():
            why, row = _accept_one(fid, hist, conds, restricted)
            if why:
                return no(f"gate {gate}: {why}")
            out.append({**row, "gate": gate})
    return {"eligible": True, "reason": f"{len(out)} open medium/low finding(s), none touching Rails 1-4", "findings": out}


def log_auto_halt(plan_dir: Any, session_id: str | None, rail: str | None, kind: str, reason: str = "") -> None:
    """One `auto_halt` event per --auto halt. `rail_no` (1-5, None when unknown) is what
    scripts/auto_stop_count.py reads to tell a Rails 1-4 stop from a Rail 5 one."""
    import run_state_io as rsi  # noqa: PLC0415 — keep auto_policy import-light

    rail = rail or RAIL_UNKNOWN_FAIL_CLOSED
    rsi.log_event(plan_dir, "auto_halt", session_ids=[session_id] if session_id else [], session=session_id,
                  rail=rail, rail_no=RAIL_NUMBER.get(rail), kind=kind, reason=str(reason)[:300])


def check_shipping_deploy_rail(plan_dir: Any, step: dict[str, Any] | None) -> dict[str, Any] | None:
    """Under `--auto`, enforce `classify_safety_rail('shipping', ...)` on deploy steps."""
    if not step or not get_auto_mode(plan_dir):
        return None
    target = str(step.get("target") or "").strip()
    raw_argv = step.get("argv")
    argv = raw_argv if isinstance(raw_argv, list) else []
    argv_text = " ".join(str(x) for x in argv).lower()
    is_prod = target.lower() in {"prod", "production", "live"} or "prod" in target.lower() or "prod" in argv_text
    ctx: dict[str, Any] = {
        "deploy_target": target or ("prod" if is_prod else "argv"),
        "prod_deploy": is_prod,
        "argv": argv,
        "step": step.get("name"),
    }
    verdict = classify_safety_rail("shipping", ctx)
    if verdict.allowed_auto:
        return None
    return {
        "reason": "auto-safety-rail",
        "message": f"auto safety rail ({verdict.rail}): {verdict.reason}",
        "extra": {"rail": verdict.rail},
    }
