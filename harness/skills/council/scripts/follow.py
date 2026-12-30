#!/usr/bin/env python3
"""Room-bound ask, targeted single-guest follow-up, and bounded objection debate for /council (S02).

Standard-library only. Rechecks every outgoing message through S01 privacy/egress preflight,
preserves original replies/IDs on failure, never falls back to a fresh thread, never votes,
and stops bounded debates at early convergence or the agreed round cap.
"""
from __future__ import annotations

import concurrent.futures
import copy
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from protocol import _require_safe_id  # noqa: E402
from providers import (  # noqa: E402
    DEFAULT_EFFORTS, DEFAULT_MAX_OUTPUT_BYTES, DEFAULT_MODELS, DEFAULT_TIMEOUT_S, SUPPORTED_GUESTS,
    CouncilInputError, GuestResult, GuestSpec, PreparedGuest, PrivacyConfig,
    _redact_prompt, invoke_prepared_guest, validate_privacy_config,
)
from resume import (  # noqa: E402
    assert_project_alias, invoke_resumed_guest, prepare_room_plans, resolved_gemini_projects, validate_guest_dir,
)
from room import (  # noqa: E402
    RoomError, _room_dir_for, assert_no_pending_call, begin_guest_call, canonical_guest_ws,
    ensure_guest_dir, finish_guest_call, load_or_create_room_locked, resolve_private_state_root,
    state_lock, validate_room_id, validate_room_state, write_room_json_atomic,
)

MAX_DEBATE_ROUNDS = 5
DEFAULT_EARLY_STOP_MARKERS: tuple[str, ...] = ("CONVERGED:", "NO_FURTHER_OBJECTION", "AGREED_STOP")


def _parse_unique_guests(raw_guests: list[str] | tuple[str, ...] | None) -> list[str]:
    if raw_guests is None:
        return []
    if not isinstance(raw_guests, (list, tuple)):
        raise CouncilInputError("guests must be a list or tuple of guest names")
    ordered, seen = [], set()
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


def _checked_map(mapping: dict[str, str] | None, label: str) -> dict[str, str]:
    if mapping is None:
        return {}
    if not isinstance(mapping, dict):
        raise CouncilInputError(f"{label} must be a mapping")
    bad = [k for k in mapping if not isinstance(k, str) or k not in SUPPORTED_GUESTS]
    if bad:
        raise CouncilInputError(f"unknown guest key(s) in {label}: {bad!r}")
    return mapping


def _validate_resumable_guest(
    state: dict[str, Any], guest: str, real_repo: Path, room_dir: Path, *, requested_model: str | None = None,
) -> tuple[str, Path, str]:
    """Derive confirmed session_id from canonical turn ledger and verify isolation and model lock."""
    if guest not in SUPPORTED_GUESTS:
        raise CouncilInputError(f"unsupported guest: {guest!r}")
    assert_no_pending_call(state, guest)
    confirmed = validate_room_state(
        state, room_id=str(state.get("room_id", "")), real_repo=real_repo, room_dir=room_dir,
    )
    rec = state["guests"].get(guest)
    if not isinstance(rec, dict) or rec.get("guest") != guest:
        raise RoomError(f"guest {guest!r} has no recorded conversation in room {state['room_id']!r}")
    if rec.get("status") == "abandoned":
        raise RoomError(f"guest {guest!r} was abandoned after reconciliation and cannot be resumed")
    cand = confirmed.get(guest)
    if cand is None:
        raise RoomError(f"guest {guest!r} lacks a confirmed session_id; refusing to start a fresh thread")
    clean_sid = _require_safe_id(cand.session_id, f"{guest} saved session_id")
    guest_dir = validate_guest_dir(cand.guest_dir, repo_root=real_repo)
    if guest_dir != canonical_guest_ws(room_dir, guest):
        raise RoomError(f"guest {guest!r} workspace does not match canonical room workspace")
    saved_model = cand.requested_model
    if requested_model is not None and requested_model.strip().lower() != saved_model.strip().lower():
        raise CouncilInputError(
            f"provider/model substitution rejected for {guest!r}: room uses {saved_model!r}, got {requested_model!r}"
        )
    return clean_sid, guest_dir, saved_model


def _run_ask_pool(
    plans: list[PreparedGuest], brief: str, state: dict[str, Any], room_dir: Path,
    guest_dirs: dict[str, Path], call_ids: dict[str, str], real_repo: Path,
) -> tuple[dict[str, GuestResult], dict[str, dict[str, Any]]]:
    results_by_guest: dict[str, GuestResult] = {}
    turns_by_guest: dict[str, dict[str, Any]] = {}
    persist_mu = threading.Lock()
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(plans)) as pool:
        future_map = {
            pool.submit(
                invoke_prepared_guest, plan, brief,
                guest_dir=guest_dirs[plan.spec.guest], repo_root=real_repo,
            ): plan
            for plan in plans
        }
        for fut in concurrent.futures.as_completed(future_map):
            plan = future_map[fut]
            g = plan.spec.guest
            try:
                res = fut.result()
            except Exception as exc:  # noqa: BLE001 — preserve sibling replies
                res = GuestResult(
                    guest=g, status="error", requested_model=plan.spec.model,
                    input_transport=plan.input_transport, isolation=plan.isolation,
                    limitations=["guest failed; no silent retry or substitution performed"],
                    can_grant_permission=False, error_kind="exec_error",
                    error=f"{type(exc).__name__}: {_redact_prompt(str(exc), brief)}"[:300],
                )
            with persist_mu:
                results_by_guest[g] = res
                turns_by_guest[g] = finish_guest_call(
                    state, call_id=call_ids[g], result=res, kind="ask", prompt=brief, guest_dir=guest_dirs[g],
                )
                write_room_json_atomic(room_dir, state)
    return results_by_guest, turns_by_guest


def ask_in_room(
    room_id: str, brief: str, repo_root: Path, guests: list[str] | tuple[str, ...] | None,
    privacy: PrivacyConfig, *, state_root: Path | None = None, models: dict[str, str] | None = None,
    efforts: dict[str, str] | None = None, executables: dict[str, str] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S, max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> dict[str, Any]:
    """Run an independent blind initial ask inside a project-bound private room."""
    clean_id = validate_room_id(room_id)
    validate_privacy_config(privacy)
    if not isinstance(brief, str):
        raise CouncilInputError("brief must be a string")
    if not isinstance(repo_root, Path):
        raise CouncilInputError("repo_root must be a Path")
    ordered = _parse_unique_guests(guests)
    if not ordered:
        return {"mode": "preview", "status": "preview", "room_id": clean_id, "guests_requested": [], "providers_called": 0, "can_grant_permission": False, "results": {}}
    model_map, effort_map, exe_map = _checked_map(models, "models"), _checked_map(efforts, "efforts"), _checked_map(executables, "executables")
    specs = [
        GuestSpec(
            guest=g, model=model_map.get(g, DEFAULT_MODELS[g]), effort=effort_map.get(g, DEFAULT_EFFORTS[g]),
            timeout_s=timeout_s, max_output_bytes=max_output_bytes, executable=exe_map.get(g),
        )
        for g in ordered
    ]
    real_repo = Path(os.path.realpath(str(repo_root)))
    plans = prepare_room_plans(brief, repo_root, real_repo, specs, privacy, initial_gemini=resolved_gemini_projects(privacy))
    real_repo, real_state = resolve_private_state_root(real_repo, state_root, create=True)
    room_dir = _room_dir_for(real_state, clean_id)
    with state_lock(room_dir):
        assert_project_alias(repo_root, str(real_repo), privacy, ordered)
        state = load_or_create_room_locked(room_dir, clean_id, real_repo, create=True)
        for plan in plans:
            g = plan.spec.guest
            assert_no_pending_call(state, g)
            existing = state["guests"].get(g)
            if isinstance(existing, dict) and existing.get("status") == "abandoned":
                raise RoomError(f"guest {g!r} was abandoned after reconciliation and cannot be re-asked")
            if isinstance(existing, dict) and existing.get("session_id"):
                raise RoomError(f"guest {g!r} already has an active session in room {clean_id!r}; use follow instead")
        guest_dirs = {
            plan.spec.guest: validate_guest_dir(ensure_guest_dir(room_dir, plan.spec.guest), repo_root=real_repo)
            for plan in plans
        }
        call_ids = {
            plan.spec.guest: begin_guest_call(
                state, guest=plan.spec.guest, kind="ask", prompt=brief,
                requested_model=plan.spec.model, guest_dir=guest_dirs[plan.spec.guest],
            )
            for plan in plans
        }
        write_room_json_atomic(room_dir, state)
        results_by_guest, turns_by_guest = _run_ask_pool(plans, brief, state, room_dir, guest_dirs, call_ids, real_repo)

    succeeded = [g for g in ordered if results_by_guest[g].status == "ok"]
    failed = [g for g in ordered if results_by_guest[g].status != "ok"]
    status = "ok" if not failed else ("partial" if succeeded else "error")
    return {
        "mode": "ask", "status": status, "room_id": clean_id, "project_root": str(real_repo),
        "guests_requested": ordered, "succeeded_guests": succeeded, "failed_guests": failed,
        "providers_called": len(ordered), "can_grant_permission": False,
        "results": {g: results_by_guest[g].to_dict() for g in ordered},
        "turns": [turns_by_guest[g] for g in ordered],
    }


def follow_guest(
    room_id: str, repo_root: Path, guest: str, message: str, privacy: PrivacyConfig, *,
    state_root: Path | None = None, model: str | None = None, effort: str | None = None,
    executable: str | None = None, timeout_s: int = DEFAULT_TIMEOUT_S,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> dict[str, Any]:
    """Send one targeted follow-up to a single guest in its existing room conversation."""
    clean_id = validate_room_id(room_id)
    validate_privacy_config(privacy)
    if not isinstance(guest, str) or guest.strip().lower() not in SUPPORTED_GUESTS:
        raise CouncilInputError(f"unsupported guest: {guest!r}")
    norm_guest = guest.strip().lower()
    if not isinstance(message, str) or not message.strip():
        raise CouncilInputError("follow-up message must be a non-empty string")
    real_repo, real_state = resolve_private_state_root(repo_root, state_root, create=False)
    assert_project_alias(repo_root, str(real_repo), privacy, [norm_guest])
    initial_gemini = resolved_gemini_projects(privacy)
    room_dir = _room_dir_for(real_state, clean_id)
    if not (room_dir / "room.json").exists():
        raise RoomError(f"room {clean_id!r} does not exist")

    with state_lock(room_dir):
        assert_project_alias(repo_root, str(real_repo), privacy, [norm_guest])
        state = load_or_create_room_locked(room_dir, clean_id, real_repo, create=False)
        bound_repo = Path(state["project_root"])
        saved_sid, guest_dir, saved_model = _validate_resumable_guest(
            state, norm_guest, bound_repo, room_dir, requested_model=model,
        )
        spec = GuestSpec(
            guest=norm_guest, model=saved_model, effort=effort or DEFAULT_EFFORTS[norm_guest],
            timeout_s=timeout_s, max_output_bytes=max_output_bytes, executable=executable,
        )
        plan = prepare_room_plans(message, repo_root, bound_repo, [spec], privacy, initial_gemini=initial_gemini)[0]
        call_id = begin_guest_call(
            state, guest=norm_guest, kind="follow", prompt=message,
            requested_model=saved_model, guest_dir=guest_dir, expected_session_id=saved_sid,
        )
        write_room_json_atomic(room_dir, state)
        result = invoke_resumed_guest(plan, message, expected_session_id=saved_sid, guest_dir=guest_dir, repo_root=bound_repo)
        turn = finish_guest_call(state, call_id=call_id, result=result, kind="follow", prompt=message, guest_dir=guest_dir)
        write_room_json_atomic(room_dir, state)

    return {
        "mode": "follow", "status": turn["status"], "room_id": clean_id, "project_root": str(real_repo),
        "guest": norm_guest, "session_id": turn["session_id"] if turn["status"] == "ok" else None,
        "providers_called": 1, "can_grant_permission": False, "result": result.to_dict(), "turn": turn,
    }


def _clean_objections_map(
    raw_map: Any, ordered: list[str], label: str, *, require_non_empty: bool,
) -> dict[str, list[str]]:
    if not isinstance(raw_map, dict) or (require_non_empty and not raw_map):
        raise CouncilInputError(f"{label} must be a {'non-empty ' if require_non_empty else ''}dict of guest -> list[str]")
    cleaned: dict[str, list[str]] = {}
    for target, items in raw_map.items():
        if not isinstance(target, str) or target.strip().lower() not in ordered:
            raise CouncilInputError(f"{label} target {target!r} is not in participating guests {ordered!r}")
        if not isinstance(items, list) or (require_non_empty and not items) or not all(isinstance(x, str) and x.strip() for x in items):
            raise CouncilInputError(f"{label} items for {target!r} must be non-empty strings")
        if items:
            cleaned[target.strip().lower()] = [x.strip() for x in items]
    return cleaned


def _validate_debate_inputs(
    guests: list[str] | tuple[str, ...], selected_objections: dict[str, list[str]], *,
    explicit_debate: bool, max_rounds: int,
) -> tuple[list[str], dict[str, list[str]]]:
    if explicit_debate is not True:
        raise CouncilInputError("bounded debate must be expressly requested (explicit_debate=True)")
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds < 1 or max_rounds > MAX_DEBATE_ROUNDS:
        raise CouncilInputError(f"max_rounds must be an integer between 1 and {MAX_DEBATE_ROUNDS}, got {max_rounds!r}")
    ordered = _parse_unique_guests(guests)
    if len(ordered) < 2:
        raise CouncilInputError("bounded debate requires at least two unique participating guests")
    return ordered, _clean_objections_map(selected_objections, ordered, "selected_objections", require_non_empty=True)


def _format_objection_prompt(round_num: int, max_rounds: int, objections: list[str]) -> str:
    bullet_lines = "\n".join(f"- {obj}" for obj in objections)
    return (
        f"Debate round {round_num} of {max_rounds}. Respond ONLY to the selected objection(s) below. "
        "Do not vote. If a substantive objection remains for another guest, put each on its own line "
        "starting with 'OBJECTION: '. If no substantive disagreement remains, start a line with NO_FURTHER_OBJECTION.\n"
        f"Selected objections:\n{bullet_lines}"
    )


def _extract_explicit_objections(answer: str | None) -> list[str]:
    """Extract only explicit line-initial 'OBJECTION: ...' items; never relay unselected prose."""
    if not isinstance(answer, str) or not answer.strip():
        return []
    found: list[str] = []
    for raw_line in answer.splitlines():
        line = raw_line.strip()
        if len(line) > 10 and line[:10].upper() == "OBJECTION:":
            item = line[10:].strip()
            if item:
                found.append(item)
    return found


def _reply_signals_convergence(answer: str | None, markers: tuple[str, ...]) -> bool:
    """True only when a marker starts a line cleanly and the reply raises no explicit OBJECTION."""
    if not isinstance(answer, str) or not answer.strip() or _extract_explicit_objections(answer):
        return False
    norm_markers = tuple(m.strip().upper() for m in markers if isinstance(m, str) and m.strip())
    for raw_line in answer.splitlines():
        line = raw_line.strip().upper()
        if any(
            line == m or line.startswith(f"{m} ") or line.startswith(f"{m}:") or (m.endswith(":") and line.startswith(m))
            for m in norm_markers
        ):
            return True
    return False


def _validate_early_stop_markers(markers: Any) -> tuple[str, ...]:
    if not isinstance(markers, (tuple, list)) or not all(isinstance(m, str) and m.strip() for m in markers):
        raise CouncilInputError("early_stop_markers must be a tuple or list of non-empty strings")
    return tuple(m.strip() for m in markers)


def _select_next_round_objections(
    round_num: int, ordered: list[str], round_targets: list[str],
    current_round_turns: dict[str, dict[str, Any]], objection_selector: Any | None,
) -> dict[str, list[str]]:
    """Build next-round objections from explicit selector (on detached copies) or explicit OBJECTION: lines only."""
    if objection_selector is not None:
        detached = copy.deepcopy(current_round_turns)
        return _clean_objections_map(objection_selector(round_num, detached, list(ordered)), ordered, "objection_selector", require_non_empty=False)
    next_map: dict[str, list[str]] = {}
    for g in ordered:
        relayed = [
            f"{peer} (round {round_num}): {obj}"
            for peer in round_targets
            if peer != g
            for obj in _extract_explicit_objections(current_round_turns[peer].get("answer"))
        ]
        if relayed:
            next_map[g] = relayed
    return next_map


def _run_debate_round(
    state: dict[str, Any], room_dir: Path, orig_repo: Path, bound_repo: Path, round_num: int, max_rounds: int,
    round_targets: list[str], round_objections: dict[str, list[str]],
    guest_meta: dict[str, tuple[str, Path, str]], privacy: PrivacyConfig, *,
    initial_gemini: tuple[str, ...], effort_map: dict[str, str], exe_map: dict[str, str],
    timeout_s: int, max_output_bytes: int,
) -> tuple[dict[str, dict[str, Any]], bool]:
    prompts = {g: _format_objection_prompt(round_num, max_rounds, round_objections[g]) for g in round_targets}
    plans = {
        g: prepare_room_plans(
            prompts[g], orig_repo, bound_repo,
            [GuestSpec(guest=g, model=guest_meta[g][2], effort=effort_map.get(g, DEFAULT_EFFORTS[g]), timeout_s=timeout_s, max_output_bytes=max_output_bytes, executable=exe_map.get(g))],
            privacy, initial_gemini=initial_gemini,
        )[0]
        for g in round_targets
    }
    current_round_turns: dict[str, dict[str, Any]] = {}
    had_error = False
    for g in round_targets:
        assert_project_alias(orig_repo, str(bound_repo), privacy, [g])
        saved_sid, guest_dir, saved_model = guest_meta[g]
        call_id = begin_guest_call(
            state, guest=g, kind="debate", prompt=prompts[g], requested_model=saved_model,
            guest_dir=guest_dir, expected_session_id=saved_sid, round_num=round_num,
            relayed_objections=round_objections[g],
        )
        write_room_json_atomic(room_dir, state)
        res = invoke_resumed_guest(
            plans[g], prompts[g], expected_session_id=saved_sid, guest_dir=guest_dir, repo_root=bound_repo,
        )
        turn = finish_guest_call(
            state, call_id=call_id, result=res, kind="debate", prompt=prompts[g],
            guest_dir=guest_dir, round_num=round_num, relayed_objections=round_objections[g],
        )
        write_room_json_atomic(room_dir, state)
        current_round_turns[g] = turn
        if turn["status"] != "ok":
            had_error = True
    return current_round_turns, had_error


def _build_debate_record(
    debate_id: str, started_at: str, ordered: list[str], max_rounds: int,
    rounds_completed: int, stop_reason: str, last_round_turns: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    unresolved = (
        [
            {
                "guest": g, "turn_seq": turn["seq"], "status": turn["status"],
                "position": (turn.get("answer") or turn.get("error") or "")[:300],
            }
            for g, turn in last_round_turns.items()
        ]
        if stop_reason != "early_stop"
        else []
    )
    return {
        "debate_id": debate_id, "started_at": started_at,
        "completed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "guests": ordered, "max_rounds": max_rounds, "rounds_completed": rounds_completed,
        "stop_reason": stop_reason, "voting_used": False, "unresolved_disputes": unresolved,
    }


def debate_room(
    room_id: str, repo_root: Path, guests: list[str] | tuple[str, ...],
    selected_objections: dict[str, list[str]], privacy: PrivacyConfig, *,
    explicit_debate: bool = False, max_rounds: int = 2,
    early_stop_markers: tuple[str, ...] = DEFAULT_EARLY_STOP_MARKERS,
    objection_selector: Any | None = None,
    state_root: Path | None = None, models: dict[str, str] | None = None,
    executables: dict[str, str] | None = None, efforts: dict[str, str] | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S, max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> dict[str, Any]:
    """Run an expressly requested, finite-round selective objection exchange with no voting."""
    clean_id = validate_room_id(room_id)
    validate_privacy_config(privacy)
    ordered, clean_obj = _validate_debate_inputs(
        guests, selected_objections, explicit_debate=explicit_debate, max_rounds=max_rounds,
    )
    clean_markers = _validate_early_stop_markers(early_stop_markers)
    model_map = _checked_map(models, "models")
    extra_models = sorted(set(model_map) - set(ordered))
    if extra_models:
        raise CouncilInputError(f"model override(s) specified for non-participating guest(s): {extra_models!r}")
    exe_map, effort_map = _checked_map(executables, "executables"), _checked_map(efforts, "efforts")
    real_repo, real_state = resolve_private_state_root(repo_root, state_root, create=False)
    assert_project_alias(repo_root, str(real_repo), privacy, ordered)
    initial_gemini = resolved_gemini_projects(privacy)
    room_dir = _room_dir_for(real_state, clean_id)
    if not (room_dir / "room.json").exists():
        raise RoomError(f"room {clean_id!r} does not exist")

    debate_id = f"debate-{secrets.token_hex(6)}"
    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    all_turns: list[dict[str, Any]] = []
    round_objections = dict(clean_obj)
    rounds_completed, stop_reason, providers_called = 0, "round_cap", 0
    latest_debate_turns: dict[str, dict[str, Any]] = {}

    with state_lock(room_dir):
        assert_project_alias(repo_root, str(real_repo), privacy, ordered)
        state = load_or_create_room_locked(room_dir, clean_id, real_repo, create=False)
        bound_repo = Path(state["project_root"])
        guest_meta = {g: _validate_resumable_guest(state, g, bound_repo, room_dir, requested_model=model_map.get(g)) for g in ordered}
        for r in range(1, max_rounds + 1):
            round_targets = [g for g in ordered if round_objections.get(g)]
            if not round_targets:
                stop_reason = "no_selected_objections" if rounds_completed > 0 else "early_stop"
                break
            current_round_turns, had_error = _run_debate_round(
                state, room_dir, repo_root, bound_repo, r, max_rounds, round_targets, round_objections,
                guest_meta, privacy, initial_gemini=initial_gemini, effort_map=effort_map, exe_map=exe_map,
                timeout_s=timeout_s, max_output_bytes=max_output_bytes,
            )
            providers_called += len(current_round_turns)
            all_turns.extend(current_round_turns.values())
            rounds_completed = r
            latest_debate_turns.update(current_round_turns)
            if had_error:
                stop_reason = "guest_error"
                break
            if all(_reply_signals_convergence(t.get("answer"), clean_markers) for t in current_round_turns.values()):
                stop_reason = "early_stop"
                break
            if r < max_rounds:
                round_objections = _select_next_round_objections(
                    r, ordered, round_targets, current_round_turns, objection_selector,
                )
                if not any(round_objections.get(g) for g in ordered):
                    stop_reason = "no_selected_objections"
                    break
        ordered_latest = {g: latest_debate_turns[g] for g in ordered if g in latest_debate_turns}
        debate_record = _build_debate_record(
            debate_id, started_at, ordered, max_rounds, rounds_completed, stop_reason, ordered_latest,
        )
        state["debates"].append(debate_record)
        write_room_json_atomic(room_dir, state)

    return {
        "mode": "debate", "status": "error" if stop_reason == "guest_error" else "ok",
        "room_id": clean_id, "project_root": str(real_repo), "debate": debate_record,
        "providers_called": providers_called, "can_grant_permission": False, "turns": all_turns,
    }
