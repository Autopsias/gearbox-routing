#!/usr/bin/env python3
"""Trusted caller policy, shared budget accounting, one-shot dispatch, and recursion guard for /council (S06).

Standard-library only. Derives permissions strictly from the closed 8-caller allowlist,
enforces shared cross-process call budgets (attempts, failures, nested requests), blocks
recursive guest invocation, and supports memo-loop per-seat one-shot dispatch.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from caller_budget import (  # noqa: E402, F401
    BUDGET_SCHEMA, COUNCIL_BUDGET_TOKEN_ENV, BudgetExceededError, CallerPolicyError,
    brief_digest, file_lock, finalize_budget, reserve_budget, resolve_budget_path,
    resolve_effective_budget_path,
)
from providers import (  # noqa: E402
    COUNCIL_RECURSION_GUARD_ENV, DEFAULT_EFFORTS, DEFAULT_MAX_OUTPUT_BYTES, DEFAULT_MODELS,
    DEFAULT_TIMEOUT_S, SUPPORTED_GUESTS, CouncilInputError, GuestResult, GuestSpec,
    PreparedGuest, PrivacyConfig, PrivacyGateError, _redact_prompt, invoke_prepared_guest,
    prepare_dispatch_plans, validate_guest_effort, validate_guest_model, validate_privacy_config,
)

ALLOWED_CALLERS: tuple[str, ...] = (
    "plan-builder", "plan-execute", "plan-harden", "adversarial-review",
    "worth-adopting", "repo-review", "memo-loop", "trust-review",
)
DELEGATED_CALLERS: dict[str, str] = {"trust-run": "trust-review"}
_SAFE_SEAT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class RecursionGuardError(PrivacyGateError):
    """Raised when a spawned council guest attempts to invoke council recursively."""


@dataclass(frozen=True)
class CallerPolicy:
    caller_id: str
    allowed_operations: frozenset[str]
    max_initial_guests: int
    max_followups: int
    max_total_calls: int
    allow_room: bool = True
    allow_build: bool = False
    allow_debate: bool = False
    allow_same_provider_seats: bool = False
    allow_distinct_seat_briefs: bool = False
    max_initial_inquiries: int | None = None
    # Codex names its model only in its session record: without one, its answer is refused as unverified.
    # The record keeps the brief on this Mac, so memo, board and standalone calls stay without it (owner).
    keep_codex_record: bool = False


@dataclass(frozen=True)
class SeatRequest:
    seat: str
    guest: str
    brief: str
    model: str | None = None
    effort: str | None = None


_STANDARD_OPS = frozenset({"ask", "one_shot", "follow", "replay", "record_decision", "reconcile"})
_ONE_SHOT_ONLY = frozenset({"one_shot"})
CALLER_POLICIES: dict[str, CallerPolicy] = {
    "plan-builder": CallerPolicy("plan-builder", _STANDARD_OPS, 2, 1, 3, keep_codex_record=True),
    "plan-execute": CallerPolicy("plan-execute", _ONE_SHOT_ONLY, 1, 0, 1, allow_room=False, keep_codex_record=True),
    "plan-harden": CallerPolicy("plan-harden", _STANDARD_OPS, 2, 1, 3, max_initial_inquiries=1, keep_codex_record=True),
    "adversarial-review": CallerPolicy("adversarial-review", _STANDARD_OPS, 2, 1, 3, max_initial_inquiries=1, keep_codex_record=True),
    "worth-adopting": CallerPolicy("worth-adopting", _STANDARD_OPS, 2, 1, 3, keep_codex_record=True),
    "repo-review": CallerPolicy("repo-review", _STANDARD_OPS, 2, 1, 3, keep_codex_record=True),
    "memo-loop": CallerPolicy(
        "memo-loop", _ONE_SHOT_ONLY, 3, 0, 6, allow_room=False,
        allow_same_provider_seats=True, allow_distinct_seat_briefs=True,
    ),
    "trust-review": CallerPolicy("trust-review", _ONE_SHOT_ONLY, 1, 0, 5, allow_room=False),
}


def assert_not_recursive(env: dict[str, str] | None = None) -> None:
    """Fail closed if running inside a spawned council guest subprocess."""
    marker = (os.environ if env is None else env).get(COUNCIL_RECURSION_GUARD_ENV, "")
    if isinstance(marker, str) and marker.strip():
        raise RecursionGuardError(f"recursive council invocation blocked ({COUNCIL_RECURSION_GUARD_ENV} is active)")


def resolve_caller_policy(caller_id: Any) -> CallerPolicy:
    """Look up trusted policy from the closed 8-caller allowlist; refuse all others."""
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise CallerPolicyError("caller ID must be a non-empty string")
    norm = caller_id.strip().lower()
    if norm in DELEGATED_CALLERS:
        raise CallerPolicyError(f"unknown caller {norm!r}; {norm} must delegate through {DELEGATED_CALLERS[norm]!r}")
    policy = CALLER_POLICIES.get(norm)
    if policy is None:
        raise CallerPolicyError(f"unknown caller {caller_id!r}; allowed callers: {', '.join(ALLOWED_CALLERS)}")
    return policy


def _validate_seat_requests(seat_requests: list[SeatRequest]) -> list[SeatRequest]:
    if not isinstance(seat_requests, list) or not seat_requests:
        raise CouncilInputError("seat_requests must be a non-empty list of SeatRequest entries")
    validated, seen = [], set()
    for idx, req in enumerate(seat_requests):
        if not isinstance(req, SeatRequest):
            raise CouncilInputError(f"seat entry #{idx} must be a SeatRequest")
        if not isinstance(req.seat, str) or not _SAFE_SEAT_RE.fullmatch(req.seat.strip()):
            raise CouncilInputError(f"invalid seat identifier at index {idx}: {req.seat!r}")
        norm_seat = req.seat.strip()
        if norm_seat in seen:
            raise CouncilInputError(f"duplicate seat identifier {norm_seat!r}")
        seen.add(norm_seat)
        if not isinstance(req.guest, str) or req.guest.strip().lower() not in SUPPORTED_GUESTS:
            raise CouncilInputError(f"invalid guest {req.guest!r} for seat {norm_seat!r}")
        if not isinstance(req.brief, str) or not req.brief.strip():
            raise CouncilInputError(f"empty brief for seat {norm_seat!r}")
        if (req.model is not None and not isinstance(req.model, str)) or (req.effort is not None and not isinstance(req.effort, str)):
            raise CouncilInputError(f"invalid model/effort override for seat {norm_seat!r}")
        validated.append(
            SeatRequest(seat=norm_seat, guest=req.guest.strip().lower(), brief=req.brief, model=req.model, effort=req.effort)
        )
    return validated


def parse_seat_briefs_file(path_str: str) -> list[SeatRequest]:
    """Parse and validate a UTF-8 JSON file of per-seat briefs for memo-loop --one-shot."""
    try:
        raw = json.loads(Path(path_str).read_bytes().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise CouncilInputError(f"could not read --seat-briefs-json {path_str!r}: {exc}") from exc
    if not isinstance(raw, list) or not raw:
        raise CouncilInputError("--seat-briefs-json must be a non-empty JSON list of seat objects")
    reqs: list[SeatRequest] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise CouncilInputError(f"seat entry #{idx} must be a JSON object")
        reqs.append(
            SeatRequest(
                seat=item.get("seat"),  # type: ignore[arg-type]
                guest=item.get("guest"),  # type: ignore[arg-type]
                brief=item.get("brief"),  # type: ignore[arg-type]
                model=item.get("model"),
                effort=item.get("effort"),
            )
        )
    return _validate_seat_requests(reqs)


def validate_caller_operation(
    policy: CallerPolicy, *, operation: str, has_room: bool, has_seat_briefs: bool, requested_count: int,
) -> None:
    """Enforce trusted caller policy before any preview, budget reservation, or dispatch."""
    if operation == "build":
        raise CallerPolicyError(f"build/handoff is restricted to standalone /council and is denied for caller {policy.caller_id!r}")
    if operation == "debate" and not policy.allow_debate:
        raise CallerPolicyError(f"debate is not permitted for caller {policy.caller_id!r}")
    if operation not in policy.allowed_operations:
        raise CallerPolicyError(
            f"operation {operation!r} is not permitted for caller {policy.caller_id!r}; "
            f"allowed: {', '.join(sorted(policy.allowed_operations))}"
        )
    if has_room and not policy.allow_room:
        raise CallerPolicyError(f"caller {policy.caller_id!r} cannot use --room; use --one-shot instead")
    if has_seat_briefs and not (policy.allow_distinct_seat_briefs and operation == "one_shot"):
        raise CallerPolicyError(f"--seat-briefs-json is only permitted for memo-loop with --one-shot (denied for {policy.caller_id!r})")
    if operation in ("ask", "one_shot") and requested_count > policy.max_initial_guests:
        raise BudgetExceededError(f"caller {policy.caller_id!r} requested {requested_count} guest(s), exceeding limit {policy.max_initial_guests}")
    if operation == "follow" and policy.max_followups < 1:
        raise BudgetExceededError(f"caller {policy.caller_id!r} does not permit follow-up calls")


def _execute_seat_plans(seat_plans: list[tuple[str, PreparedGuest, str]]) -> dict[str, GuestResult]:
    results: dict[str, GuestResult] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(seat_plans)) as pool:
        fmap = {pool.submit(invoke_prepared_guest, p, b): (s, p, b) for s, p, b in seat_plans}
        for fut in concurrent.futures.as_completed(fmap):
            seat_id, plan, seat_brief = fmap[fut]
            try:
                results[seat_id] = fut.result()
            except Exception as exc:  # noqa: BLE001 — isolate sibling seat failures
                results[seat_id] = GuestResult(
                    guest=plan.spec.guest, status="error", requested_model=plan.spec.model,
                    input_transport=plan.input_transport, isolation=plan.isolation,
                    limitations=["guest failed; no silent retry or substitution performed"],
                    can_grant_permission=False, error_kind="exec_error",
                    error=f"{type(exc).__name__}: {_redact_prompt(str(exc), seat_brief)}"[:300],
                )
    return results


def _parse_one_shot_guests(raw_guests: list[str] | None, *, allow_duplicates: bool) -> list[str]:
    if not raw_guests:
        return []
    ordered, seen = [], set()
    for item in raw_guests:
        for part in item.split(","):
            name = part.strip().lower()
            if not name or name not in SUPPORTED_GUESTS:
                raise CouncilInputError(f"unknown guest {name!r}; supported guests: {', '.join(SUPPORTED_GUESTS)}")
            if not allow_duplicates and name in seen:
                raise CouncilInputError(f"duplicate guest {name!r}; each guest may be named once")
            seen.add(name)
            ordered.append(name)
    return ordered


def _run_seat_one_shot(
    *, seat_requests: list[SeatRequest], repo_root: Path, privacy: PrivacyConfig, policy: CallerPolicy | None,
    models: dict[str, str], efforts: dict[str, str], executables: dict[str, str],
    timeout_s: int, max_output_bytes: int, budget_token: str | None, state_root: Path | None,
) -> dict[str, Any]:
    seat_plans: list[tuple[str, PreparedGuest, str]] = []
    for req in seat_requests:
        spec = GuestSpec(
            guest=req.guest,
            model=validate_guest_model(req.guest, req.model or models.get(req.guest, DEFAULT_MODELS[req.guest])),
            effort=validate_guest_effort(req.guest, req.effort or efforts.get(req.guest, DEFAULT_EFFORTS[req.guest])),
            timeout_s=timeout_s, max_output_bytes=max_output_bytes, executable=executables.get(req.guest),
            ephemeral=not (req.guest == "codex" and policy is not None and policy.keep_codex_record),
        )
        seat_plans.append((req.seat, prepare_dispatch_plans(req.brief, repo_root, [spec], privacy)[0], req.brief))
    budget_path, budget_seq, budget_summary = None, None, None
    guests_list = [req.guest for req in seat_requests]
    combined_hash = brief_digest("\n---\n".join(req.brief for req in seat_requests))
    if policy is None:
        if budget_token is not None:
            raise CouncilInputError("--budget-token requires --caller <id>")
        if os.environ.get(COUNCIL_BUDGET_TOKEN_ENV, "").strip():
            raise CallerPolicyError("inherited workflow budget requires --caller <id>")
    else:
        budget_path = resolve_effective_budget_path(budget_token, repo_root, state_root=state_root, required=True)
        assert budget_path is not None
        budget_seq, budget_summary = reserve_budget(
            budget_path, policy, operation="one_shot", guests=guests_list,
            brief_sha256=combined_hash, repo_root=repo_root,
        )
    try:
        raw_results = _execute_seat_plans(seat_plans)
    except BaseException:
        if budget_path is not None and budget_seq is not None:
            finalize_budget(
                budget_path, budget_seq, succeeded=0, failed=len(seat_requests),
                status="error", repo_root=repo_root,
            )
        raise
    ordered_results = {
        req.seat: {**raw_results[req.seat].to_dict(), "session_id": None, "resume_command": [], "can_grant_permission": False}
        for req in seat_requests
    }
    succeeded = [req.seat for req in seat_requests if raw_results[req.seat].status == "ok"]
    failed = [req.seat for req in seat_requests if raw_results[req.seat].status != "ok"]
    status = "ok" if not failed else ("partial" if succeeded else "error")
    if budget_path is not None and budget_seq is not None:
        budget_summary = finalize_budget(
            budget_path, budget_seq, succeeded=len(succeeded), failed=len(failed),
            status=status, repo_root=repo_root,
        )
    out: dict[str, Any] = {
        "mode": "one_shot", "status": status, "caller": policy.caller_id if policy else None,
        "room_id": None, "reusable_transcript": False, "guests_requested": guests_list,
        "seats_requested": [req.seat for req in seat_requests], "succeeded_seats": succeeded, "failed_seats": failed,
        "providers_called": len(seat_requests), "brief_sha256": combined_hash, "isolation_mode": privacy.isolation_mode,
        "can_grant_permission": False, "results": ordered_results,
    }
    if budget_summary is not None:
        out["budget"] = budget_summary
    return out


def _verify_policy_auto_dispatch(
    dispatch_mode: str, grant: Any, *, caller: str | None, guests: list[str],
    repo_root: Path, brief: str, isolation_mode: str, has_seat_briefs: bool = False,
) -> None:
    if dispatch_mode == "explicit":
        return
    if dispatch_mode != "policy-auto":
        raise CallerPolicyError(f"unsupported dispatch mode {dispatch_mode!r}")
    if caller is None:
        raise CallerPolicyError("policy-auto requires an allowlisted caller; standalone /council requires explicit approval")
    if has_seat_briefs:
        raise CallerPolicyError("policy-auto does not permit --seat-briefs-json")
    if isolation_mode != "strict":
        raise CallerPolicyError("policy-auto requires strict isolation mode")
    if grant is None:
        raise CallerPolicyError("direct CLI --dispatch-mode policy-auto is refused without an in-process verified PolicyAutoGrant")
    from policy_auto_triggers import verify_policy_auto_grant  # noqa: PLC0415
    verify_policy_auto_grant(grant, caller=caller, guests=guests, repo_root=repo_root, brief=brief, isolation_mode=isolation_mode)


def run_one_shot(
    *, repo_root: Path, privacy: PrivacyConfig, caller: str | None = None, guests: list[str] | None = None,
    brief: str = "", seat_requests: list[SeatRequest] | None = None, models: dict[str, str] | None = None,
    efforts: dict[str, str] | None = None, executables: dict[str, str] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S, max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    budget_token: str | None = None, state_root: Path | None = None,
    dispatch_mode: str = "explicit", policy_auto_grant: Any = None,
) -> dict[str, Any]:
    """Run an isolated one-shot consultation leaving no reusable room transcript."""
    assert_not_recursive()
    validate_privacy_config(privacy)
    if not isinstance(repo_root, Path):
        raise CouncilInputError("repo_root must be a Path")
    policy = resolve_caller_policy(caller) if caller is not None else None
    model_map, effort_map, exe_map = models or {}, efforts or {}, executables or {}
    if seat_requests is not None:
        _verify_policy_auto_dispatch(
            dispatch_mode, policy_auto_grant, caller=policy.caller_id if policy else None,
            guests=[], repo_root=repo_root, brief=brief, isolation_mode=privacy.isolation_mode, has_seat_briefs=True,
        )
        if policy is None or not policy.allow_distinct_seat_briefs:
            raise CallerPolicyError("--seat-briefs-json requires --caller memo-loop with --one-shot")
        if guests:
            raise CouncilInputError("cannot combine --guest/--guests with --seat-briefs-json")
        seat_items = _validate_seat_requests(seat_requests)
        validate_caller_operation(policy, operation="one_shot", has_room=False, has_seat_briefs=True, requested_count=len(seat_items))
    else:
        ordered = _parse_one_shot_guests(guests, allow_duplicates=bool(policy and policy.allow_same_provider_seats))
        _verify_policy_auto_dispatch(
            dispatch_mode, policy_auto_grant, caller=policy.caller_id if policy else None,
            guests=ordered, repo_root=repo_root, brief=brief, isolation_mode=privacy.isolation_mode,
        )
        if policy is not None:
            validate_caller_operation(policy, operation="one_shot", has_room=False, has_seat_briefs=False, requested_count=len(ordered))
        if not ordered:
            return {
                "mode": "preview", "status": "preview", "caller": policy.caller_id if policy else None,
                "guests_requested": [], "providers_called": 0, "reusable_transcript": False,
                "can_grant_permission": False, "results": {},
            }
        seat_items = [
            SeatRequest(seat=g if ordered.count(g) == 1 else f"{g}-{i + 1}", guest=g, brief=brief, model=model_map.get(g), effort=effort_map.get(g))
            for i, g in enumerate(ordered)
        ]
    return _run_seat_one_shot(
        seat_requests=seat_items, repo_root=repo_root, privacy=privacy, policy=policy,
        models=model_map, efforts=effort_map, executables=exe_map,
        timeout_s=timeout_s, max_output_bytes=max_output_bytes, budget_token=budget_token, state_root=state_root,
    )


def _has_non_oneshot_mode(args: Any) -> bool:
    return any((
        args.room, args.follow, args.debate, args.build, args.replay, args.record_decision, args.reconcile,
        args.objection, args.allowed_files, args.confirm_build, args.scope_digest is not None,
        args.outcome is not None, args.host_evidence is not None, args.synthetic,
        args.unresolved_dispute, args.host_analysis, args.evidence_seq,
    ))


def _classify_operation(args: Any, *, one_shot: bool) -> str:
    if args.build is not None or args.allowed_files or args.confirm_build or args.scope_digest is not None:
        return "build"
    for flag, op in ((args.debate, "debate"), (args.follow is not None, "follow"), (args.replay, "replay"),
                     (args.record_decision is not None, "record_decision"), (args.reconcile is not None, "reconcile"), (one_shot, "one_shot")):
        if flag:
            return op
    return "ask"


def _requested_guests_for_op(args: Any, operation: str) -> list[str]:
    if operation == "follow":
        target = str(args.follow).strip().lower()
        if not target or target not in SUPPORTED_GUESTS:
            raise CouncilInputError(f"unknown guest {target!r}; supported guests: {', '.join(SUPPORTED_GUESTS)}")
        extra = [g for g in _parse_one_shot_guests(list(args.raw_guests), allow_duplicates=False) if g != target]
        if extra:
            raise CouncilInputError(f"--follow targets one guest ({target!r}), cannot also name {extra!r}")
        return [target]
    return _parse_one_shot_guests(list(args.raw_guests), allow_duplicates=False) if operation == "ask" else []


def _dispatch_standalone_entry(
    args: Any, brief: str, privacy: PrivacyConfig, models: dict[str, str], efforts: dict[str, str],
    *, standalone_dispatch: Any, executables: dict[str, str] | None,
) -> dict[str, Any]:
    if os.environ.get(COUNCIL_BUDGET_TOKEN_ENV, "").strip():
        raise CallerPolicyError("inherited workflow budget requires --caller <id>")
    if getattr(args, "budget_token", None) is not None:
        raise CouncilInputError("--budget-token requires --caller <id>")
    if getattr(args, "seat_briefs_json", None) is not None:
        raise CallerPolicyError("--seat-briefs-json requires --caller memo-loop with --one-shot")
    if bool(getattr(args, "one_shot", False)):
        if _has_non_oneshot_mode(args):
            raise CouncilInputError("--one-shot cannot be combined with room, follow, debate, replay, record-decision, reconcile, or build")
        return run_one_shot(
            repo_root=Path(args.repo_root), privacy=privacy, guests=list(args.raw_guests), brief=brief,
            models=models, efforts=efforts, executables=executables, timeout_s=args.timeout_s, max_output_bytes=args.max_output_bytes,
        )
    return standalone_dispatch()


def _dispatch_caller_oneshot(
    args: Any, policy: CallerPolicy, brief: str, privacy: PrivacyConfig, models: dict[str, str], efforts: dict[str, str],
    *, repo_root: Path, state_root: Path | None, budget_token: str | None, seat_briefs_json: str | None,
    executables: dict[str, str] | None, dispatch_mode: str = "explicit", policy_auto_grant: Any = None,
) -> dict[str, Any]:
    if seat_briefs_json is not None and not policy.allow_distinct_seat_briefs:
        raise CallerPolicyError("--seat-briefs-json requires --caller memo-loop with --one-shot")
    if seat_briefs_json is not None and args.raw_guests:
        raise CouncilInputError("cannot combine --guest/--guests with --seat-briefs-json")
    seats = parse_seat_briefs_file(seat_briefs_json) if seat_briefs_json else None
    return run_one_shot(
        repo_root=repo_root, privacy=privacy, caller=policy.caller_id, guests=list(args.raw_guests),
        brief=brief, seat_requests=seats, models=models, efforts=efforts, executables=executables,
        timeout_s=args.timeout_s, max_output_bytes=args.max_output_bytes, budget_token=budget_token, state_root=state_root,
        dispatch_mode=dispatch_mode, policy_auto_grant=policy_auto_grant,
    )


def _check_policy_auto_cli_args(args: Any, dispatch_mode: str, caller_id: str | None, privacy: PrivacyConfig, policy_auto_grant: Any) -> None:
    if dispatch_mode == "explicit":
        return
    if dispatch_mode != "policy-auto":
        raise CallerPolicyError(f"unsupported dispatch mode {dispatch_mode!r}")
    if caller_id is None:
        raise CallerPolicyError("policy-auto requires an allowlisted --caller; standalone /council requires explicit approval")
    if not bool(getattr(args, "one_shot", False)) or _has_non_oneshot_mode(args) or getattr(args, "seat_briefs_json", None) is not None:
        raise CallerPolicyError("policy-auto is restricted to bounded --one-shot without room, follow, debate, build, or seat-briefs")
    if privacy.isolation_mode != "strict":
        raise CallerPolicyError("policy-auto requires strict isolation mode")
    if policy_auto_grant is None:
        raise CallerPolicyError("direct CLI --dispatch-mode policy-auto is refused without an in-process verified PolicyAutoGrant")


def dispatch_with_caller(
    args: Any, brief: str, privacy: PrivacyConfig, models: dict[str, str], efforts: dict[str, str],
    *, standalone_dispatch: Any, executables: dict[str, str] | None = None, policy_auto_grant: Any = None,
) -> dict[str, Any]:
    """Entry point used by council.py to enforce recursion guard, caller policy, one-shot, and budget."""
    assert_not_recursive()
    dispatch_mode = str(getattr(args, "dispatch_mode", "explicit") or "explicit")
    caller_id: str | None = getattr(args, "caller", None)
    _check_policy_auto_cli_args(args, dispatch_mode, caller_id, privacy, policy_auto_grant)
    if caller_id is None:
        return _dispatch_standalone_entry(args, brief, privacy, models, efforts, standalone_dispatch=standalone_dispatch, executables=executables)
    one_shot, budget_token, seat_briefs_json = bool(getattr(args, "one_shot", False)), getattr(args, "budget_token", None), getattr(args, "seat_briefs_json", None)
    policy = resolve_caller_policy(caller_id)
    operation = _classify_operation(args, one_shot=one_shot)
    if one_shot and _has_non_oneshot_mode(args):
        raise CouncilInputError("--one-shot cannot be combined with room, follow, debate, replay, record-decision, reconcile, or build")
    repo_root, state_root = Path(args.repo_root), (Path(args.state_root) if args.state_root else None)
    if budget_token is not None:
        resolve_effective_budget_path(budget_token, repo_root, state_root=state_root, required=False)
    if operation == "one_shot":
        return _dispatch_caller_oneshot(
            args, policy, brief, privacy, models, efforts,
            repo_root=repo_root, state_root=state_root, budget_token=budget_token,
            seat_briefs_json=seat_briefs_json, executables=executables,
            dispatch_mode=dispatch_mode, policy_auto_grant=policy_auto_grant,
        )
    requested_guests = _requested_guests_for_op(args, operation)
    validate_caller_operation(policy, operation=operation, has_room=bool(args.room), has_seat_briefs=bool(seat_briefs_json), requested_count=len(requested_guests))
    if operation == "ask" and not requested_guests:
        res = standalone_dispatch()
        res["caller"], res["can_grant_permission"] = policy.caller_id, False
        return res
    budget_path, budget_seq = None, None
    if operation in ("ask", "follow"):
        budget_path = resolve_effective_budget_path(budget_token, repo_root, state_root=state_root, required=True)
        assert budget_path is not None
        budget_seq, _ = reserve_budget(
            budget_path, policy, operation=operation, guests=requested_guests,
            brief_sha256=brief_digest(brief), repo_root=repo_root,
        )
    try:
        res = standalone_dispatch()
    except BaseException:
        if budget_path is not None and budget_seq is not None:
            finalize_budget(
                budget_path, budget_seq, succeeded=0, failed=len(requested_guests),
                status="error", repo_root=repo_root,
            )
        raise
    if budget_path is not None and budget_seq is not None:
        succ, fail = ((1, 0) if res.get("status") == "ok" else (0, 1)) if operation == "follow" else (len(res.get("succeeded_guests", [])), len(res.get("failed_guests", [])))
        res["budget"] = finalize_budget(
            budget_path, budget_seq, succeeded=succ, failed=fail,
            status=str(res.get("status", "ok")), repo_root=repo_root,
        )
    res["caller"], res["can_grant_permission"] = policy.caller_id, False
    return res
