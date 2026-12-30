#!/usr/bin/env python3
"""Thin CLI router for /council: ask named Claude, Codex, and Gemini guests the same brief.

- Unique named guests only; no names -> preview only (zero provider calls).
- Explicit brief approval + destination-aware privacy preflight for ALL guests before ANY call.
- Preserves all successful answers, exposes failures visibly, never substitutes or retries silently.
- Outcome counting and reporting live in council_outcomes.py (`council.py report`).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from callers import (  # noqa: E402, F401
    ALLOWED_CALLERS, BudgetExceededError, CallerPolicyError, RecursionGuardError,
    dispatch_with_caller, resolve_caller_policy, run_one_shot,
)
from candidate import (  # noqa: E402, F401
    DEFAULT_MAX_FILE_BYTES, CandidateValidationError, build_candidate, preview_build_scope,
)
from follow import ask_in_room, debate_room, follow_guest  # noqa: E402, F401
from council_outcomes import (  # noqa: E402, F401
    build_outcome_report, parse_host_evidence_json, record_case_outcome, run_report_cli,
)
from providers import (  # noqa: E402
    DEFAULT_DENY_TERMS, DEFAULT_EFFORTS, DEFAULT_MAX_OUTPUT_BYTES, DEFAULT_MODELS, DEFAULT_TIMEOUT_S,
    SUPPORTED_GUESTS, CouncilError, CouncilInputError, GuestResult, GuestSpec, PrivacyConfig,
    _redact_prompt, invoke_prepared_guest, prepare_dispatch_plans, validate_privacy_config,
)
from room import (  # noqa: E402, F401
    PendingCallError, RoomError, RoomProjectMismatchError,
    reconcile_pending_call, record_host_decision, replay_room,
)


def parse_guest_names(raw_guests: list[str] | tuple[str, ...] | None) -> list[str]:
    """Parse unique guest names in requested order; reject unknown, non-string, or duplicate names."""
    if raw_guests is None:
        return []
    if not isinstance(raw_guests, (list, tuple)):
        raise CouncilInputError("guests must be a list or tuple of guest names")
    ordered: list[str] = []
    seen: set[str] = set()
    for item in raw_guests:
        if not isinstance(item, str):
            raise CouncilInputError("each guest name must be a string")
        for part in item.split(","):
            name = part.strip().lower()
            if not name:
                raise CouncilInputError("empty guest name in guest list")
            if name not in SUPPORTED_GUESTS:
                raise CouncilInputError(f"unknown guest {name!r}; supported guests: {', '.join(SUPPORTED_GUESTS)}")
            if name in seen:
                raise CouncilInputError(f"duplicate guest {name!r}; each guest may be named once")
            seen.add(name)
            ordered.append(name)
    return ordered


def _brief_hash(brief: str) -> str:
    try:
        return hashlib.sha256(brief.encode("utf-8")).hexdigest()[:16]
    except UnicodeEncodeError as exc:
        raise CouncilInputError("brief must be valid UTF-8 text") from exc


def build_preview(brief: str, repo_root: Path, privacy: PrivacyConfig) -> dict[str, Any]:
    """Return a non-dispatching preview when no guests are named."""
    validate_privacy_config(privacy)
    if not isinstance(brief, str):
        raise CouncilInputError("brief must be a string")
    if not isinstance(repo_root, Path):
        raise CouncilInputError("repo_root must be a Path")
    resolved_root = str(Path(os.path.realpath(str(repo_root)))) if repo_root.exists() else str(repo_root)
    return {
        "mode": "preview", "status": "preview", "guests_requested": [],
        "available_guests": list(SUPPORTED_GUESTS), "project_root": resolved_root,
        "brief_approved": privacy.brief_approved is True,
        "brief_length_chars": len(brief), "brief_sha256": _brief_hash(brief),
        "isolation_mode": privacy.isolation_mode, "providers_called": 0,
        "can_grant_permission": False, "results": {},
        "note": "No guests named; preview only. Pass --guest claude|codex|gemini to dispatch.",
    }


def _checked_guest_map(mapping: dict[str, str] | None, label: str) -> dict[str, str]:
    if mapping is None:
        return {}
    if not isinstance(mapping, dict):
        raise CouncilInputError(f"{label} must be a mapping")
    unknown = [k for k in mapping if not isinstance(k, str) or k not in SUPPORTED_GUESTS]
    if unknown:
        raise CouncilInputError(f"unknown guest key(s) in {label}: {unknown!r}")
    return mapping


def _build_specs(
    ordered_guests: list[str], *, models: dict[str, str] | None, efforts: dict[str, str] | None,
    executables: dict[str, str] | None, timeout_s: int, max_output_bytes: int,
) -> list[GuestSpec]:
    model_map = _checked_guest_map(models, "models")
    effort_map = _checked_guest_map(efforts, "efforts")
    exe_map = _checked_guest_map(executables, "executables")
    return [
        GuestSpec(
            guest=guest, model=model_map.get(guest, DEFAULT_MODELS[guest]),
            effort=effort_map.get(guest, DEFAULT_EFFORTS[guest]),
            timeout_s=timeout_s, max_output_bytes=max_output_bytes, executable=exe_map.get(guest),
        )
        for guest in ordered_guests
    ]


def ask_council(
    brief: str, repo_root: Path, guests: list[str] | None, privacy: PrivacyConfig, *,
    models: dict[str, str] | None = None, efforts: dict[str, str] | None = None,
    executables: dict[str, str] | None = None, timeout_s: int = DEFAULT_TIMEOUT_S,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> dict[str, Any]:
    """Ask named guests the same approved brief, or return preview if none are named."""
    validate_privacy_config(privacy)
    if not isinstance(brief, str):
        raise CouncilInputError("brief must be a string")
    if not isinstance(repo_root, Path):
        raise CouncilInputError("repo_root must be a Path")
    ordered_guests = parse_guest_names(guests)
    if not ordered_guests:
        return build_preview(brief, repo_root, privacy)

    specs = _build_specs(
        ordered_guests, models=models, efforts=efforts, executables=executables,
        timeout_s=timeout_s, max_output_bytes=max_output_bytes,
    )
    plans = prepare_dispatch_plans(brief, repo_root, specs, privacy)
    results_by_guest: dict[str, GuestResult] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(plans)) as pool:
        future_map = {pool.submit(invoke_prepared_guest, plan, brief): plan for plan in plans}
        for fut in concurrent.futures.as_completed(future_map):
            plan = future_map[fut]
            guest_name = plan.spec.guest
            try:
                results_by_guest[guest_name] = fut.result()
            except Exception as exc:  # noqa: BLE001 — preserve sibling guest answers
                results_by_guest[guest_name] = GuestResult(
                    guest=guest_name, status="error", requested_model=plan.spec.model,
                    input_transport=plan.input_transport, isolation=plan.isolation,
                    limitations=["guest failed; no silent retry or substitution performed"],
                    can_grant_permission=False, error_kind="exec_error",
                    error=f"{type(exc).__name__}: {_redact_prompt(str(exc), brief)}"[:300],
                )

    ordered_results = {g: results_by_guest[g].to_dict() for g in ordered_guests}
    succeeded = [g for g in ordered_guests if results_by_guest[g].status == "ok"]
    failed = [g for g in ordered_guests if results_by_guest[g].status != "ok"]
    status = "ok" if not failed else ("partial" if succeeded else "error")
    return {
        "mode": "ask", "status": status, "guests_requested": ordered_guests,
        "succeeded_guests": succeeded, "failed_guests": failed,
        "brief_length_chars": len(brief), "brief_sha256": _brief_hash(brief),
        "isolation_mode": privacy.isolation_mode, "can_grant_permission": False,
        "results": ordered_results,
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Ask named Claude, Codex, and Gemini guests the same approved brief (or run `council.py report`)."
    )
    ap.add_argument("--guest", dest="raw_guests", action="append", default=[], help="Guest name (repeatable)")
    ap.add_argument("--guests", dest="raw_guests", action="append", default=[], help="Comma-separated guest names (repeatable)")
    ap.add_argument("--brief", default=None, help="Brief text (prefer --brief-file or --brief-stdin)")
    ap.add_argument("--brief-file", default=None, help="Path to UTF-8 brief file")
    ap.add_argument("--brief-stdin", action="store_true", help="Read brief text from stdin")
    ap.add_argument("--repo-root", default=str(Path.cwd()), help="Original project root to gate")
    ap.add_argument("--approve-brief", action="store_true", help="Explicit approval to send brief")
    ap.add_argument("--payload-clearance", default="", help="Affirmative non-confidential token")
    ap.add_argument("--allow-gemini-project", action="append", default=[], help="Project-specific consumer approval path for Gemini")
    ap.add_argument("--deny-term", action="append", default=[], help="Extra confidential deny term")
    ap.add_argument("--isolation-mode", default="strict", help="Isolation mode (only 'strict')")
    ap.add_argument("--claude-model", default=None)
    ap.add_argument("--codex-model", default=None)
    ap.add_argument("--gemini-model", default=None)
    ap.add_argument("--claude-effort", default=None)
    ap.add_argument("--codex-effort", default=None)
    ap.add_argument("--gemini-effort", default=None)
    ap.add_argument("--timeout-s", type=int, default=DEFAULT_TIMEOUT_S)
    ap.add_argument("--max-output-bytes", type=int, default=DEFAULT_MAX_OUTPUT_BYTES)
    ap.add_argument("--room", default=None, help="Private room ID for persistent multi-turn conversation")
    ap.add_argument("--state-root", default=None, help="Private state root outside the repository")
    ap.add_argument("--replay", action="store_true", help="Reopen --room and display turns with 0 model calls")
    ap.add_argument("--follow", default=None, help="Send one targeted follow-up to this guest in --room")
    ap.add_argument("--debate", action="store_true", help="Expressly request bounded objection debate in --room")
    ap.add_argument("--max-rounds", type=int, default=2, help="Finite round limit for --debate")
    ap.add_argument("--objection", action="append", default=[], help="Selected objection as guest:text (repeatable)")
    ap.add_argument("--record-decision", default=None, help="Record a separate host decision in --room")
    ap.add_argument("--host-analysis", default="", help="Optional host analysis accompanying --record-decision")
    ap.add_argument("--evidence-seq", type=int, action="append", default=[], help="Evidence turn seq for --record-decision")
    ap.add_argument("--outcome", default=None, help="Decision outcome: changed, confirmed, or unknown")
    ap.add_argument("--host-evidence", default=None, help="Structured JSON host verification evidence (required when --outcome changed)")
    ap.add_argument("--unresolved-dispute", action="append", default=[], help="Unresolved dispute to record with --record-decision")
    ap.add_argument("--synthetic", action="store_true", help="Mark case synthetic so report excludes it from real counts")
    ap.add_argument("--reconcile", default=None, help="Reconcile unknown call as guest:keep_original|abandon_guest")
    ap.add_argument("--build", default=None, help="Prepare an isolated candidate change with one guest in --room")
    ap.add_argument("--file", dest="allowed_files", action="append", default=[], help="Allowed relative file for --build")
    ap.add_argument("--confirm-build", action="store_true", help="Confirm --build scope and invoke the restricted guest")
    ap.add_argument("--scope-digest", default=None, help="64-char SHA-256 scope_digest from --build preview")
    ap.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_FILE_BYTES, help="Max bytes per file for --build")
    ap.add_argument("--caller", default=None, help="Trusted workflow caller ID from the 8-caller allowlist")
    ap.add_argument("--dispatch-mode", default="explicit", choices=("explicit", "policy-auto"), help="Dispatch mode (policy-auto requires in-process grant)")
    ap.add_argument("--one-shot", action="store_true", help="Fresh isolated consultation leaving no reusable room transcript")
    ap.add_argument("--budget-token", default=None, help="Shared budget path or token ID for nested call accounting")
    ap.add_argument("--seat-briefs-json", default=None, help="UTF-8 JSON list of per-seat briefs (memo-loop --one-shot only)")
    ap.add_argument("--out-json", default=None, help="Write JSON response to this file")
    return ap


def _parse_objection_args(raw_items: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for raw in raw_items:
        if ":" not in raw:
            raise CouncilInputError(f"invalid --objection {raw!r}; expected guest:text")
        guest, text = raw.split(":", 1)
        g = guest.strip().lower()
        if not text.strip():
            raise CouncilInputError(f"empty objection text for guest {g!r}")
        out.setdefault(g, []).append(text.strip())
    return out


def _assert_single_target(flag: str, target: str, raw_guests: list[str], models: dict[str, str], efforts: dict[str, str]) -> None:
    extra_guests = [g for g in parse_guest_names(raw_guests) if g != target]
    if extra_guests:
        raise CouncilInputError(f"{flag} targets one guest ({target!r}), cannot also name {extra_guests!r}")
    extra_models = sorted(set(models) - {target})
    if extra_models:
        raise CouncilInputError(f"model override(s) specified for non-target guest(s) in {flag}: {extra_models!r}")
    extra_efforts = sorted(set(efforts) - {target})
    if extra_efforts:
        raise CouncilInputError(f"effort override(s) specified for non-target guest(s) in {flag}: {extra_efforts!r}")


def _dispatch_decision_cli(args: argparse.Namespace, repo_root: Path, state_root: Path | None) -> dict[str, Any]:
    disputes = list(args.unresolved_dispute)
    if args.outcome is not None or args.host_evidence is not None or args.synthetic:
        parsed_ev = parse_host_evidence_json(args.host_evidence) if args.host_evidence is not None else None
        entry = record_case_outcome(
            args.room, repo_root, decision=args.record_decision, outcome=args.outcome or "unknown",
            host_evidence=parsed_ev, analysis=args.host_analysis,
            evidence_turn_seqs=list(args.evidence_seq), unresolved_disputes=disputes,
            synthetic=args.synthetic is True, state_root=state_root,
        )
    else:
        entry = record_host_decision(
            args.room, repo_root, decision=args.record_decision, analysis=args.host_analysis,
            evidence_turn_seqs=list(args.evidence_seq), unresolved_disputes=disputes, state_root=state_root,
        )
    return {"mode": "host_decision", "status": "ok", "room_id": args.room, "decision": entry}


def _validate_cli_flags(args: argparse.Namespace) -> None:
    room_modes = sum(
        1 for active in (
            bool(args.replay), args.follow is not None, bool(args.debate),
            args.record_decision is not None, args.reconcile is not None, args.build is not None,
        ) if active
    )
    if room_modes > 1:
        raise CouncilInputError("choose at most one of --replay, --follow, --debate, --record-decision, --reconcile, or --build")
    if room_modes == 1 and not args.room:
        raise CouncilInputError("--room is required for replay, follow, debate, record-decision, reconcile, or build")
    if args.build is None and (args.allowed_files or args.confirm_build or args.scope_digest is not None):
        raise CouncilInputError("--file, --confirm-build, and --scope-digest require --build <guest>")
    if args.record_decision is None and (
        args.outcome is not None or args.host_evidence is not None or args.synthetic or args.unresolved_dispute
    ):
        raise CouncilInputError("--outcome, --host-evidence, --unresolved-dispute, and --synthetic require --record-decision")


def _dispatch_cli(
    args: argparse.Namespace, brief: str, privacy: PrivacyConfig,
    models: dict[str, str], efforts: dict[str, str],
) -> dict[str, Any]:
    _validate_cli_flags(args)
    repo_root = Path(args.repo_root)
    state_root = Path(args.state_root) if args.state_root else None
    if args.replay:
        return replay_room(args.room, repo_root, state_root=state_root)
    if args.record_decision is not None:
        return _dispatch_decision_cli(args, repo_root, state_root)
    if args.reconcile is not None:
        if ":" not in args.reconcile:
            raise CouncilInputError("invalid --reconcile; expected guest:keep_original or guest:abandon_guest")
        r_guest, r_res = args.reconcile.split(":", 1)
        out = reconcile_pending_call(args.room, repo_root, r_guest.strip().lower(), resolution=r_res.strip(), state_root=state_root)
        return {"mode": "reconcile", "status": "ok", **out}
    if args.follow is not None:
        target = args.follow.strip().lower()
        _assert_single_target("--follow", target, list(args.raw_guests), models, efforts)
        return follow_guest(
            args.room, repo_root, target, brief, privacy, state_root=state_root,
            model=models.get(target), effort=efforts.get(target),
            timeout_s=args.timeout_s, max_output_bytes=args.max_output_bytes,
        )
    if args.build is not None:
        if args.scope_digest is not None and not args.confirm_build:
            raise CouncilInputError("--scope-digest requires --confirm-build")
        target = args.build.strip().lower()
        _assert_single_target("--build", target, list(args.raw_guests), models, efforts)
        return build_candidate(
            args.room, repo_root, target, brief, list(args.allowed_files), privacy,
            build_approved=args.confirm_build is True, expected_scope_digest=args.scope_digest,
            state_root=state_root, model=models.get(target), effort=efforts.get(target),
            timeout_s=args.timeout_s, max_output_bytes=args.max_output_bytes, max_file_bytes=args.max_file_bytes,
        )
    if args.debate:
        return debate_room(
            args.room, repo_root, list(args.raw_guests), _parse_objection_args(list(args.objection)), privacy,
            explicit_debate=True, max_rounds=args.max_rounds, state_root=state_root,
            models=models, efforts=efforts, timeout_s=args.timeout_s, max_output_bytes=args.max_output_bytes,
        )
    if args.room:
        return ask_in_room(
            args.room, brief, repo_root, list(args.raw_guests), privacy, state_root=state_root,
            models=models, efforts=efforts, timeout_s=args.timeout_s, max_output_bytes=args.max_output_bytes,
        )
    return ask_council(
        brief, repo_root, list(args.raw_guests), privacy,
        models=models, efforts=efforts, timeout_s=args.timeout_s, max_output_bytes=args.max_output_bytes,
    )


def _read_brief(args: argparse.Namespace) -> str:
    sources = sum(1 for flag in (args.brief is not None, args.brief_file is not None, bool(args.brief_stdin)) if flag)
    if sources > 1:
        raise CouncilInputError("pass at most one of --brief, --brief-file, or --brief-stdin")
    if args.brief_file is not None:
        try:
            return Path(args.brief_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CouncilInputError(f"could not read --brief-file {args.brief_file!r}: {exc}") from exc
    if args.brief_stdin:
        try:
            return sys.stdin.read()
        except (OSError, UnicodeDecodeError) as exc:
            raise CouncilInputError(f"could not read brief from stdin: {exc}") from exc
    return args.brief or ""


def main(argv: list[str] | None = None) -> int:
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if raw_argv and raw_argv[0] == "report":
        return run_report_cli(raw_argv[1:])

    args = _build_arg_parser().parse_args(raw_argv)
    models = {k: v for k, v in (("claude", args.claude_model), ("codex", args.codex_model), ("gemini", args.gemini_model)) if v is not None}
    efforts = {k: v for k, v in (("claude", args.claude_effort), ("codex", args.codex_effort), ("gemini", args.gemini_effort)) if v is not None}
    brief = ""
    try:
        _validate_cli_flags(args)
        brief = _read_brief(args)
        privacy = PrivacyConfig(
            brief_approved=args.approve_brief is True, payload_clearance_token=args.payload_clearance,
            gemini_approved_projects=tuple(args.allow_gemini_project),
            deny_terms=DEFAULT_DENY_TERMS + tuple(args.deny_term), isolation_mode=args.isolation_mode,
        )
        result = dispatch_with_caller(
            args, brief, privacy, models, efforts,
            standalone_dispatch=lambda: _dispatch_cli(args, brief, privacy, models, efforts),
        )
    except CouncilError as exc:
        err_payload = {"status": "refused", "error_type": type(exc).__name__, "error": _redact_prompt(str(exc), brief)}
        print(json.dumps(err_payload, indent=2), file=sys.stderr)
        return 2

    encoded = json.dumps(result, indent=2) + "\n"
    if args.out_json:
        try:
            Path(args.out_json).write_text(encoded, encoding="utf-8")  # single-writer: caller-specified CLI output
        except OSError as exc:
            print(json.dumps({"status": "refused", "error_type": "OSError", "error": f"could not write --out-json: {exc}"}), file=sys.stderr)
            return 2
    else:
        sys.stdout.write(encoded)
    return 0 if result["status"] in ("preview", "ok") else 1


if __name__ == "__main__":
    sys.exit(main())
