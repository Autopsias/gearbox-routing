#!/usr/bin/env python3
"""Canonical room-state integrity validation for /council (S02).

Standard-library only. Treats the append-only turn log as the single source of truth
for confirmed conversation identities, verifies byte-level answer_sha256 digests,
enforces canonical per-guest workspace paths inside room_dir, and rejects any
conflicting, forged, ambiguous, or cross-guest-shared session state.
"""
from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from protocol import ProviderProtocolError, _require_safe_id  # noqa: E402
from providers import SUPPORTED_GUESTS, CouncilError, CouncilInputError, validate_guest_model  # noqa: E402

ROOM_SCHEMA_VERSION = 1
_VALID_TURN_STATUSES: frozenset[str] = frozenset({"ok", "error", "unknown"})
_VALID_GUEST_STATUSES: frozenset[str] = frozenset({"ready", "failed", "abandoned"})
_VALID_PENDING_STATUSES: frozenset[str] = frozenset({"in_flight", "unknown"})


class RoomError(CouncilError):
    """Base error for room persistence and locking."""


class RoomProjectMismatchError(RoomError):
    """Raised when a room is opened or used from a different project root."""


class PendingCallError(RoomError):
    """Raised when an interrupted/unknown guest call has not been reconciled."""


@dataclass(frozen=True)
class ConfirmedGuest:
    """Canonical confirmed guest identity derived strictly from the turn ledger."""

    guest: str
    session_id: str
    guest_dir: Path
    requested_model: str


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_guest_ws(room_dir: Path, guest: str) -> Path:
    """Return the canonical path for `guest`'s isolated workspace inside `room_dir`."""
    if guest not in SUPPORTED_GUESTS:
        raise CouncilInputError(f"unsupported guest: {guest!r}")
    return Path(os.path.realpath(str(room_dir))) / "guests" / guest / "ws"


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _assert_canonical_guest_dir(room_dir: Path, guest: str, raw_dir: Any, label: str) -> Path:
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise RoomError(f"{label} lacks a valid guest_dir")
    expected = canonical_guest_ws(room_dir, guest)
    candidate = Path(raw_dir)
    if candidate.is_symlink():
        raise RoomError(f"{label} guest_dir must not be a symlink")
    actual = Path(os.path.realpath(raw_dir)) if candidate.exists() else Path(os.path.abspath(raw_dir))
    if actual != expected:
        raise RoomError(f"{label} guest_dir mismatch: expected {str(expected)!r}, found {raw_dir!r}")
    return expected


def _require_safe_room_sid(raw_sid: Any, label: str) -> str:
    try:
        return _require_safe_id(raw_sid, label)
    except ProviderProtocolError as exc:
        raise RoomError(str(exc)) from exc


def _require_valid_model(guest: str, raw_model: Any, label: str) -> str:
    try:
        return validate_guest_model(guest, raw_model)
    except CouncilError as exc:
        raise RoomError(f"{label} has invalid model: {exc}") from exc


def _validate_object_list(state: dict[str, Any], key: str, *, optional: bool = False) -> None:
    items = state.get(key, []) if optional else state.get(key)
    if not isinstance(items, list):
        raise RoomError(f"room state field {key!r} must be a list")
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict):
            raise RoomError(f"{key}[{idx}] must be an object")


def _validate_top_level(state: Any, room_id: str, real_repo: Path) -> int:
    if not isinstance(state, dict):
        raise RoomError("room state must be a JSON object")
    schema_ver = state.get("schema_version")
    if not _is_strict_int(schema_ver) or schema_ver != ROOM_SCHEMA_VERSION:
        raise RoomError(f"unsupported room schema_version: {schema_ver!r}")
    stored_id = state.get("room_id")
    if not isinstance(stored_id, str) or stored_id != room_id:
        raise RoomError(f"room state identity mismatch: expected {room_id!r}, found {stored_id!r}")
    bound = state.get("project_root")
    if not isinstance(bound, str) or bound != str(real_repo):
        raise RoomProjectMismatchError(
            f"room {stored_id!r} is bound to project {bound!r}, not {str(real_repo)!r}"
        )
    next_seq = state.get("next_seq")
    if not _is_strict_int(next_seq) or next_seq < 1:
        raise RoomError(f"invalid next_seq in room state: {next_seq!r}")
    for key, typ in (("guests", dict), ("turns", list), ("pending_calls", dict)):
        if not isinstance(state.get(key), typ):
            raise RoomError(f"room state field {key!r} must be a {typ.__name__}")
    _validate_object_list(state, "host_decisions")
    _validate_object_list(state, "debates")
    _validate_object_list(state, "candidates", optional=True)
    return next_seq


def _validate_turn_answer_digest(turn: dict[str, Any], seq: int) -> str | None:
    answer = turn.get("answer")
    stored_sha = turn.get("answer_sha256")
    if answer is None:
        if stored_sha is not None:
            raise RoomError(f"turn {seq} has answer_sha256 without answer")
        return None
    if not isinstance(answer, str):
        raise RoomError(f"turn {seq} answer must be string or null")
    expected_sha = sha256_text(answer)
    if not isinstance(stored_sha, str) or stored_sha != expected_sha:
        raise RoomError(f"turn {seq} answer integrity mismatch: stored bytes do not match answer_sha256")
    return answer


def _validate_single_turn(
    turn: Any, idx: int, next_seq: int, seen_seqs: set[int], room_dir: Path,
    confirmed: dict[str, ConfirmedGuest], sid_owner: dict[str, str],
) -> tuple[str, str, bool, str | None]:
    if not isinstance(turn, dict):
        raise RoomError(f"turns[{idx}] must be an object")
    seq = turn.get("seq")
    if not _is_strict_int(seq) or seq < 1 or seq >= next_seq or seq in seen_seqs:
        raise RoomError(f"turns[{idx}] has invalid or duplicate seq: {seq!r}")
    seen_seqs.add(seq)
    speaker = turn.get("speaker")
    if not isinstance(speaker, str) or speaker not in SUPPORTED_GUESTS:
        raise RoomError(f"turn {seq} has invalid speaker: {speaker!r}")
    status = turn.get("status")
    if not isinstance(status, str) or status not in _VALID_TURN_STATUSES:
        raise RoomError(f"turn {seq} has invalid status: {status!r}")
    if not isinstance(turn.get("model_verified"), bool):
        raise RoomError(f"turn {seq} model_verified must be a strict boolean")
    guest_ws = _assert_canonical_guest_dir(room_dir, speaker, turn.get("guest_dir"), f"turn {seq}")
    answer = _validate_turn_answer_digest(turn, seq)

    if status == "ok":
        if turn["model_verified"] is not True or not isinstance(answer, str) or not answer.strip():
            raise RoomError(f"turn {seq} marked ok without verified model and non-empty answer")
        clean_sid = _require_safe_room_sid(turn.get("session_id"), f"turn {seq} session_id")
        clean_model = _require_valid_model(speaker, turn.get("requested_model"), f"turn {seq}")
        prev = confirmed.get(speaker)
        if prev is not None:
            if prev.session_id != clean_sid:
                raise RoomError(
                    f"conflicting confirmed session_id for {speaker!r}: {prev.session_id!r} vs {clean_sid!r}"
                )
            if prev.requested_model != clean_model:
                raise RoomError(
                    f"conflicting confirmed model for {speaker!r}: {prev.requested_model!r} vs {clean_model!r}"
                )
        else:
            other = sid_owner.get(clean_sid)
            if other is not None and other != speaker:
                raise RoomError(f"session_id {clean_sid!r} is ambiguously shared by {other!r} and {speaker!r}")
            sid_owner[clean_sid] = speaker
            confirmed[speaker] = ConfirmedGuest(
                guest=speaker, session_id=clean_sid, guest_dir=guest_ws, requested_model=clean_model,
            )
    reconciled = turn.get("reconciled") is True
    call_id = turn.get("call_id") if isinstance(turn.get("call_id"), str) else None
    return speaker, status, reconciled, call_id


def _validate_pending_calls(
    state: dict[str, Any], room_dir: Path, confirmed: dict[str, ConfirmedGuest],
    unreconciled_unknown: list[tuple[str, str | None]],
) -> None:
    pending = state["pending_calls"]
    for cid, entry in pending.items():
        if not isinstance(cid, str) or not cid.strip() or not isinstance(entry, dict):
            raise RoomError(f"invalid pending_calls entry for key {cid!r}")
        guest = entry.get("guest")
        if not isinstance(guest, str) or guest not in SUPPORTED_GUESTS:
            raise RoomError(f"pending call {cid!r} has invalid guest: {guest!r}")
        p_status = entry.get("status")
        if not isinstance(p_status, str) or p_status not in _VALID_PENDING_STATUSES:
            raise RoomError(f"pending call {cid!r} has invalid status: {p_status!r}")
        _assert_canonical_guest_dir(room_dir, guest, entry.get("guest_dir"), f"pending call {cid!r}")
        exp_sid = entry.get("expected_session_id")
        if exp_sid is not None:
            clean_exp = _require_safe_room_sid(exp_sid, f"pending call {cid!r} expected_session_id")
            if guest not in confirmed or confirmed[guest].session_id != clean_exp:
                raise RoomError(
                    f"pending call {cid!r} expected_session_id {clean_exp!r} conflicts with confirmed turn ledger"
                )
    for speaker, call_id in unreconciled_unknown:
        p_entry = pending.get(call_id) if call_id else None
        if not isinstance(p_entry, dict) or p_entry.get("guest") != speaker:
            raise RoomError(
                f"unreconciled unknown turn for {speaker!r} (call_id={call_id!r}) missing matching pending_calls record"
            )


def _validate_single_guest_record(
    g: Any, rec: Any, room_dir: Path, confirmed: dict[str, ConfirmedGuest], seen_sids: dict[str, str],
) -> None:
    if not isinstance(g, str) or g not in SUPPORTED_GUESTS or not isinstance(rec, dict) or rec.get("guest") != g:
        raise RoomError(f"invalid guest record key/object for {g!r}")
    g_status = rec.get("status")
    if not isinstance(g_status, str) or g_status not in _VALID_GUEST_STATUSES:
        raise RoomError(f"guest {g!r} has invalid status: {g_status!r}")
    _assert_canonical_guest_dir(room_dir, g, rec.get("guest_dir"), f"guest {g!r}")
    clean_model = _require_valid_model(g, rec.get("requested_model"), f"guest {g!r}")
    raw_sid = rec.get("session_id")
    cand = confirmed.get(g)
    if cand is None:
        if raw_sid is not None:
            raise RoomError(f"guest {g!r} claims session_id {raw_sid!r} with no confirmed turn in room history")
        if g_status == "ready":
            raise RoomError(f"guest {g!r} marked 'ready' without a confirmed turn in room history")
        return
    if not isinstance(raw_sid, str) or raw_sid != cand.session_id:
        raise RoomError(
            f"guest {g!r} saved session_id {raw_sid!r} conflicts with confirmed turn ledger {cand.session_id!r}"
        )
    if clean_model != cand.requested_model:
        raise RoomError(
            f"guest {g!r} saved model {clean_model!r} conflicts with confirmed turn ledger {cand.requested_model!r}"
        )
    if g_status == "failed":
        raise RoomError(f"guest {g!r} status 'failed' conflicts with confirmed session {cand.session_id!r}")
    other = seen_sids.get(raw_sid)
    if other is not None and other != g:
        raise RoomError(f"session_id {raw_sid!r} is shared between {other!r} and {g!r}")
    seen_sids[raw_sid] = g


def _validate_guest_records(
    state: dict[str, Any], room_dir: Path, confirmed: dict[str, ConfirmedGuest],
) -> None:
    guests = state["guests"]
    seen_sids: dict[str, str] = {}
    for g, rec in guests.items():
        _validate_single_guest_record(g, rec, room_dir, confirmed, seen_sids)
    for g in confirmed:
        if g not in guests:
            raise RoomError(f"confirmed guest {g!r} missing from room guests index")


def validate_room_state(
    state: Any, *, room_id: str, real_repo: Path, room_dir: Path,
) -> dict[str, ConfirmedGuest]:
    """Validate entire room state fail-closed and return canonical confirmed guest identities."""
    next_seq = _validate_top_level(state, room_id, real_repo)
    seen_seqs: set[int] = set()
    confirmed: dict[str, ConfirmedGuest] = {}
    sid_owner: dict[str, str] = {}
    unreconciled_unknown: list[tuple[str, str | None]] = []
    for idx, turn in enumerate(state["turns"]):
        speaker, status, reconciled, call_id = _validate_single_turn(
            turn, idx, next_seq, seen_seqs, room_dir, confirmed, sid_owner,
        )
        if status == "unknown" and not reconciled:
            unreconciled_unknown.append((speaker, call_id))
    _validate_guest_records(state, room_dir, confirmed)
    _validate_pending_calls(state, room_dir, confirmed, unreconciled_unknown)
    return confirmed
