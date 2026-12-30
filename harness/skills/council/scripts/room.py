#!/usr/bin/env python3
"""Private local conversation room storage for /council (S02).

Standard-library only. Stores rooms strictly outside the repository with 0700/0600
permissions, exclusive flock serialization, atomic writes, project binding, exact
original reply preservation, separate host decisions, and interrupted-call recovery.
"""
from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import os
import re
import secrets
import stat
import sys
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from protocol import ProviderProtocolError, _require_safe_id, parse_strict_json_object  # noqa: E402
from providers import (  # noqa: E402
    SUPPORTED_GUESTS, CouncilInputError, GuestResult, PrivacyGateError, validate_guest_model,
)
from room_state import (  # noqa: E402, F401
    ROOM_SCHEMA_VERSION, ConfirmedGuest, PendingCallError, RoomError, RoomProjectMismatchError,
    canonical_guest_ws, sha256_text, validate_room_state,
)

_ROOM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_VALID_RECONCILE_RESOLUTIONS: frozenset[str] = frozenset({"keep_original", "abandon_guest"})


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha256_text(text: str) -> str:
    return sha256_text(text)


def default_state_root() -> Path:
    """Return the default private state directory outside any repository."""
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(os.path.expanduser(xdg)) if xdg else (Path.home() / ".local" / "state")
    return base / "gearbox-council" / "rooms"


def validate_room_id(room_id: str) -> str:
    if not isinstance(room_id, str) or not _ROOM_ID_RE.fullmatch(room_id) or ".." in room_id:
        raise CouncilInputError(f"invalid room_id {room_id!r}; use 1-64 chars of [A-Za-z0-9._-] without '..'")
    return room_id


def _ensure_private_dir(path: Path) -> Path:
    """Create directory with 0700 if absent, and reject symlinks or group/other access."""
    if path.is_symlink():
        raise PrivacyGateError(f"refusing symlinked private directory: {path}")
    if not path.exists():
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(path, 0o700)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise PrivacyGateError(f"private state path is not a regular directory: {path}")
    if (st.st_mode & 0o077) != 0:
        raise PrivacyGateError(f"private directory {path} has unsafe mode {stat.S_IMODE(st.st_mode):o}; expected 0700")
    return path


def resolve_private_state_root(
    repo_root: Path, state_root: Path | None = None, *, create: bool = True,
) -> tuple[Path, Path]:
    """Validate that private state_root is strictly outside repo_root and owner-only."""
    if not isinstance(repo_root, Path):
        raise CouncilInputError("repo_root must be a Path")
    real_repo = Path(os.path.realpath(str(repo_root)))
    if not real_repo.is_dir():
        raise PrivacyGateError(f"project root does not exist: {repo_root}")
    target = default_state_root() if state_root is None else state_root
    if not isinstance(target, Path):
        raise CouncilInputError("state_root must be a Path")
    if target.is_symlink():
        raise PrivacyGateError(f"state_root must not be a symlink: {target}")
    real_state = Path(os.path.realpath(str(target)))
    if real_state == real_repo or real_state.is_relative_to(real_repo) or real_repo.is_relative_to(real_state):
        raise PrivacyGateError("room state_root must be strictly outside the project repository")
    if not create and not target.exists():
        return real_repo, real_state
    _ensure_private_dir(target)
    real_state = Path(os.path.realpath(str(target)))
    if real_state == real_repo or real_state.is_relative_to(real_repo) or real_repo.is_relative_to(real_state):
        raise PrivacyGateError("room state_root resolved inside or overlapping project repository")
    return real_repo, real_state


def _room_dir_for(state_root: Path, room_id: str) -> Path:
    clean_id = validate_room_id(room_id)
    room_dir = (state_root / clean_id).resolve()
    if not room_dir.is_relative_to(state_root.resolve()) or room_dir == state_root.resolve():
        raise PrivacyGateError(f"room path escaped state_root: {room_id!r}")
    return state_root / clean_id


def ensure_guest_dir(room_dir: Path, guest: str) -> Path:
    """Create or return the persistent 0700 empty guest working directory inside room_dir."""
    if guest not in SUPPORTED_GUESTS:
        raise CouncilInputError(f"unsupported guest: {guest!r}")
    ws_dir = _ensure_private_dir(_ensure_private_dir(_ensure_private_dir(room_dir / "guests") / guest) / "ws")
    real_ws = Path(os.path.realpath(str(ws_dir)))
    if real_ws != canonical_guest_ws(room_dir, guest):
        raise PrivacyGateError(f"guest_dir escaped canonical room workspace for {guest!r}")
    return real_ws


@contextlib.contextmanager
def state_lock(room_dir: Path) -> Generator[None, None, None]:
    """Acquire an exclusive flock on room.lock with strict cleanup in finally."""
    _ensure_private_dir(room_dir)
    lock_path = room_dir / "room.lock"
    if lock_path.is_symlink():
        raise PrivacyGateError(f"refusing symlinked room lock: {lock_path}")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PrivacyGateError(f"room lock is not a regular file: {lock_path}")
        if (st.st_mode & 0o077) != 0:
            os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


room_lock = state_lock


def _read_room_json(room_dir: Path) -> dict[str, Any]:
    path = room_dir / "room.json"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as exc:
        raise RoomError(f"room does not exist: {room_dir.name!r}") from exc
    except OSError as exc:
        raise RoomError(f"could not open room state: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PrivacyGateError("room state file is not a regular file")
        if (st.st_mode & 0o077) != 0:
            raise PrivacyGateError(f"room state has unsafe mode {stat.S_IMODE(st.st_mode):o}; expected 0600")
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        raw_bytes = fh.read()
    try:
        return parse_strict_json_object(raw_bytes.decode("utf-8"), context="room.json")
    except (UnicodeDecodeError, ProviderProtocolError) as exc:
        raise RoomError(f"corrupt room state: {exc}") from exc


def _fsync_dir(path: Path) -> None:
    try:
        dfd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def write_room_json_atomic(room_dir: Path, state: dict[str, Any]) -> None:
    """Validate and atomically write room.json with 0600 mode, fsync, and os.replace (caller holds state_lock)."""
    _ensure_private_dir(room_dir)
    resolved_dir = room_dir.resolve()
    if (resolved_dir / "room.json").is_symlink():
        raise PrivacyGateError("refusing to overwrite symlinked room.json")
    validate_room_state(
        state,
        room_id=str(state.get("room_id", "")),
        real_repo=Path(str(state.get("project_root", ""))),
        room_dir=resolved_dir,
    )
    state["updated_at"] = _utc_now()
    payload = (json.dumps(state, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp_path = (resolved_dir / f".room.json.tmp.{os.getpid()}.{secrets.token_hex(6)}").resolve()
    target = (resolved_dir / "room.json").resolve()
    if not tmp_path.is_relative_to(resolved_dir) or not target.is_relative_to(resolved_dir):
        raise PrivacyGateError("room state path escaped room_dir")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(tmp_path, flags, 0o600)  # single-writer: caller holds exclusive state_lock
    try:
        view, written = memoryview(payload), 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError("short write while persisting room.json")
            written += n
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise
    os.close(fd)
    os.replace(tmp_path, target)  # single-writer: caller holds exclusive state_lock
    _fsync_dir(resolved_dir)


def _new_room_state(room_id: str, real_repo: Path) -> dict[str, Any]:
    now = _utc_now()
    return {
        "schema_version": ROOM_SCHEMA_VERSION, "room_id": room_id, "project_root": str(real_repo),
        "created_at": now, "updated_at": now, "next_seq": 1,
        "guests": {}, "turns": [], "pending_calls": {}, "host_decisions": [], "debates": [], "candidates": [],
    }


def sweep_interrupted_calls(state: dict[str, Any]) -> bool:
    """Convert any stale in_flight calls (from a crashed process) to unknown turns."""
    pending = state.get("pending_calls")
    if not isinstance(pending, dict):
        return False
    changed = False
    for call_id, entry in list(pending.items()):
        if not isinstance(entry, dict) or entry.get("status") != "in_flight":
            continue
        entry["status"] = "unknown"
        entry["detected_at"] = _utc_now()
        seq = int(state["next_seq"])
        state["next_seq"] = seq + 1
        state["turns"].append({
            "seq": seq, "kind": entry.get("kind", "unknown"), "round": entry.get("round", 0),
            "timestamp": _utc_now(), "call_id": call_id, "prompt_sha256": entry.get("prompt_sha256", ""),
            "speaker": entry.get("guest"), "status": "unknown", "requested_model": entry.get("requested_model"),
            "actual_model": None, "model_verified": False, "session_id": entry.get("expected_session_id"),
            "guest_dir": entry.get("guest_dir"), "answer": None, "answer_sha256": None,
            "error_kind": "interrupted_unknown",
            "error": "call was interrupted before completion; outcome is unknown until reconciled",
            "elapsed_s": 0.0, "reconciled": False, "relayed_objections": entry.get("relayed_objections", []),
        })
        changed = True
    return changed


def load_or_create_room_locked(room_dir: Path, room_id: str, real_repo: Path, *, create: bool) -> dict[str, Any]:
    """Load existing room (validating full canonical integrity & sweeping interruptions) or create one."""
    if not (room_dir / "room.json").exists():
        if not create:
            raise RoomError(f"room {room_id!r} does not exist")
        state = _new_room_state(room_id, real_repo)
        write_room_json_atomic(room_dir, state)
        return state
    state = _read_room_json(room_dir)
    validate_room_state(state, room_id=room_id, real_repo=real_repo, room_dir=room_dir)
    if sweep_interrupted_calls(state):
        write_room_json_atomic(room_dir, state)
    return state


def assert_no_pending_call(state: dict[str, Any], guest: str) -> None:
    """Refuse dispatch if guest has an unreconciled interrupted/unknown call (no auto-resend)."""
    for call_id, entry in state.get("pending_calls", {}).items():
        if isinstance(entry, dict) and entry.get("guest") == guest:
            raise PendingCallError(
                f"guest {guest!r} has unreconciled {entry.get('status')!r} call {call_id!r}; "
                "reconcile explicitly before sending another turn (automatic resend is forbidden)"
            )
    for turn in state.get("turns", []):
        if isinstance(turn, dict) and turn.get("speaker") == guest and turn.get("status") == "unknown" and turn.get("reconciled") is not True:
            raise PendingCallError(
                f"guest {guest!r} has unreconciled unknown turn {turn.get('seq')!r}; "
                "reconcile explicitly before sending another turn (automatic resend is forbidden)"
            )


def begin_guest_call(
    state: dict[str, Any], *, guest: str, kind: str, prompt: str, requested_model: str,
    guest_dir: Path, expected_session_id: str | None = None, round_num: int = 0,
    relayed_objections: list[str] | None = None,
) -> str:
    """Register an in-flight call before launching a guest subprocess."""
    assert_no_pending_call(state, guest)
    call_id = f"call-{secrets.token_hex(8)}"
    state["pending_calls"][call_id] = {
        "call_id": call_id, "guest": guest, "kind": kind, "round": round_num,
        "requested_model": validate_guest_model(guest, requested_model),
        "expected_session_id": expected_session_id,
        "guest_dir": str(Path(os.path.realpath(str(guest_dir)))),
        "prompt_sha256": _sha256_text(prompt),
        "started_at": _utc_now(), "status": "in_flight", "relayed_objections": list(relayed_objections or []),
    }
    return call_id


def _apply_guest_result_to_index(
    state: dict[str, Any], turn: dict[str, Any], result: GuestResult, norm_model: str, real_ws: str,
) -> None:
    existing = state["guests"].get(result.guest)
    if result.status == "ok":
        answer = turn.get("answer")
        if result.model_verified is not True or not isinstance(answer, str) or not answer.strip() or not result.session_id:
            turn["status"] = "error"
            turn["error_kind"] = "protocol_error"
            turn["error"] = "refused ok turn missing verified model, answer, or session_id"
        else:
            clean_sid = _require_safe_id(result.session_id, f"{result.guest} session_id")
            if existing is None or existing.get("session_id") is None:
                state["guests"][result.guest] = {
                    "guest": result.guest, "session_id": clean_sid, "guest_dir": real_ws,
                    "requested_model": norm_model, "actual_model": result.actual_model, "status": "ready",
                }
            elif existing.get("session_id") != clean_sid:
                turn["status"] = "error"
                turn["error_kind"] = "session_id_mismatch"
                turn["error"] = f"refused to overwrite confirmed session_id {existing['session_id']!r} with {clean_sid!r}"
            elif str(existing.get("requested_model", "")).strip().lower() != norm_model:
                turn["status"] = "error"
                turn["error_kind"] = "model_mismatch"
                turn["error"] = f"refused model substitution from {existing['requested_model']!r} to {norm_model!r}"
    if existing is None and result.guest not in state["guests"]:
        state["guests"][result.guest] = {
            "guest": result.guest, "session_id": None, "guest_dir": real_ws,
            "requested_model": norm_model, "actual_model": None, "status": "failed",
        }


def finish_guest_call(
    state: dict[str, Any], *, call_id: str, result: GuestResult, kind: str, prompt: str,
    guest_dir: Path, round_num: int = 0, relayed_objections: list[str] | None = None,
) -> dict[str, Any]:
    """Persist completed turn (or failure) and clear pending_calls; return a detached copy."""
    state["pending_calls"].pop(call_id, None)
    seq = int(state["next_seq"])
    state["next_seq"] = seq + 1
    answer = result.answer if isinstance(result.answer, str) else None
    norm_model = validate_guest_model(result.guest, result.requested_model)
    real_ws = str(Path(os.path.realpath(str(guest_dir))))
    turn: dict[str, Any] = {
        "seq": seq, "kind": kind, "round": round_num, "timestamp": _utc_now(), "call_id": call_id,
        "prompt_sha256": _sha256_text(prompt), "prompt": prompt, "speaker": result.guest,
        "status": result.status, "requested_model": norm_model, "actual_model": result.actual_model,
        "model_verified": result.model_verified is True, "session_id": result.session_id,
        "guest_dir": real_ws, "answer": answer,
        "answer_sha256": _sha256_text(answer) if answer is not None else None,
        "error_kind": result.error_kind, "error": result.error, "elapsed_s": result.elapsed_s,
        "reconciled": True, "relayed_objections": list(relayed_objections or []),
    }
    state["turns"].append(turn)
    _apply_guest_result_to_index(state, turn, result, norm_model, real_ws)
    return copy.deepcopy(turn)


def replay_room(room_id: str, repo_root: Path, *, state_root: Path | None = None) -> dict[str, Any]:
    """Reopen a room and return all turns in order plus separate host decisions, with 0 model calls."""
    clean_id = validate_room_id(room_id)
    real_repo, real_state = resolve_private_state_root(repo_root, state_root, create=False)
    room_dir = _room_dir_for(real_state, clean_id)
    if not (room_dir / "room.json").exists():
        raise RoomError(f"room {clean_id!r} does not exist")
    with state_lock(room_dir):
        state = load_or_create_room_locked(room_dir, clean_id, real_repo, create=False)
    return {
        "mode": "replay", "status": "ok", "room_id": state["room_id"], "project_root": state["project_root"],
        "providers_called": 0, "can_grant_permission": False,
        "guests": copy.deepcopy(state["guests"]),
        "turns": copy.deepcopy(sorted(state["turns"], key=lambda t: int(t["seq"]))),
        "host_decisions": copy.deepcopy(state["host_decisions"]),
        "pending_calls": copy.deepcopy(state["pending_calls"]),
        "debates": copy.deepcopy(state["debates"]),
        "candidates": copy.deepcopy(state.get("candidates", [])),
    }


def record_host_decision(
    room_id: str, repo_root: Path, *, decision: str, analysis: str = "",
    evidence_turn_seqs: list[int] | None = None, unresolved_disputes: list[str] | None = None,
    state_root: Path | None = None,
) -> dict[str, Any]:
    """Record host analysis and decision separately from guest turns."""
    if not isinstance(decision, str) or not decision.strip():
        raise CouncilInputError("decision must be a non-empty string")
    if not isinstance(analysis, str):
        raise CouncilInputError("analysis must be a string")
    clean_id = validate_room_id(room_id)
    real_repo, real_state = resolve_private_state_root(repo_root, state_root, create=False)
    room_dir = _room_dir_for(real_state, clean_id)
    if not (room_dir / "room.json").exists():
        raise RoomError(f"room {clean_id!r} does not exist")
    with state_lock(room_dir):
        state = load_or_create_room_locked(room_dir, clean_id, real_repo, create=False)
        valid_seqs = {int(t["seq"]) for t in state["turns"]}
        seqs = list(evidence_turn_seqs or [])
        bad_seqs = [s for s in seqs if isinstance(s, bool) or not isinstance(s, int) or s not in valid_seqs]
        if bad_seqs:
            raise CouncilInputError(f"unknown evidence_turn_seqs: {bad_seqs!r}")
        entry = {
            "seq": len(state["host_decisions"]) + 1, "timestamp": _utc_now(),
            "decision": decision.strip(), "analysis": analysis.strip(),
            "evidence_turn_seqs": seqs,
            "unresolved_disputes": [str(u).strip() for u in (unresolved_disputes or []) if str(u).strip()],
        }
        state["host_decisions"].append(entry)
        write_room_json_atomic(room_dir, state)
    return copy.deepcopy(entry)


def reconcile_pending_call(
    room_id: str, repo_root: Path, guest: str, *, resolution: str, note: str = "", state_root: Path | None = None,
) -> dict[str, Any]:
    """Explicitly reconcile an interrupted/unknown call for `guest` without automatic resend."""
    if guest not in SUPPORTED_GUESTS:
        raise CouncilInputError(f"unsupported guest: {guest!r}")
    if resolution not in _VALID_RECONCILE_RESOLUTIONS:
        raise CouncilInputError(
            f"invalid resolution {resolution!r}; allowed: {', '.join(sorted(_VALID_RECONCILE_RESOLUTIONS))}"
        )
    clean_id = validate_room_id(room_id)
    real_repo, real_state = resolve_private_state_root(repo_root, state_root, create=False)
    room_dir = _room_dir_for(real_state, clean_id)
    if not (room_dir / "room.json").exists():
        raise RoomError(f"room {clean_id!r} does not exist")
    with state_lock(room_dir):
        state = load_or_create_room_locked(room_dir, clean_id, real_repo, create=False)
        matched_entries = [
            (cid, entry) for cid, entry in state["pending_calls"].items()
            if isinstance(entry, dict) and entry.get("guest") == guest
        ]
        if not matched_entries:
            raise RoomError(f"no pending or unknown call found for guest {guest!r}")
        matched = [cid for cid, _ in matched_entries]
        for cid in matched:
            state["pending_calls"].pop(cid, None)
        for turn in state["turns"]:
            if turn.get("call_id") in matched and turn.get("status") == "unknown":
                turn["reconciled"] = True
                turn["reconcile_resolution"] = resolution
                turn["reconcile_note"] = note.strip()
        if resolution == "abandon_guest":
            if guest in state["guests"]:
                state["guests"][guest]["status"] = "abandoned"
            else:
                last_entry = matched_entries[-1][1]
                state["guests"][guest] = {
                    "guest": guest, "session_id": None, "guest_dir": last_entry["guest_dir"],
                    "requested_model": last_entry["requested_model"], "actual_model": None, "status": "abandoned",
                }
        write_room_json_atomic(room_dir, state)
    return {"room_id": clean_id, "guest": guest, "resolution": resolution, "reconciled_calls": matched}
