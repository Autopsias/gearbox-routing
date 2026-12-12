"""Persisted runtime state for `/plan-execute --auto`: active clock, action budget, mode, and audit trail.

Re-exported through `auto_policy.py` (same facade pattern as `escalation.py` / `escalation_state.py`).
"""

from __future__ import annotations

from collections.abc import Callable, Generator
import contextlib
from datetime import datetime, timezone
import fcntl
import json
import math
from pathlib import Path
import re
import time
from typing import Any

import run_state_io as rsi
import safe_json as sj

UTC = timezone.utc

CHARGED_AUTO_ACTIONS = frozenset({
    "retry", "rework", "repair", "triage", "hygiene_commit", "hygiene_quarantine",
})
ZERO_COST_AUTO_ACTIONS = frozenset({
    "closeout_case_normalization", "or03_ack", "gate_auto_continue",
})

_CLOCK_FILE = "_auto_clock.json"
_DECISIONS_DIR = "_decisions"
_SEQ_RE = re.compile(r"\.auto-(\d+)\.md$")


class CorruptStateError(RuntimeError):
    """Raised when a persisted auto-policy state file exists but is unreadable or invalid."""


@contextlib.contextmanager
def state_lock(target: str | Path, lock_name: str | None = None) -> Generator[None, None, None]:
    """Exclusive `fcntl.flock(LOCK_EX)` sidecar lock guarding shared-state read-modify-write."""
    base = Path(target)
    lock_path = (base / f"{lock_name}.lock") if lock_name else Path(f"{base}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _is_finite_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _validate_auto_actions(block: Any, path: Path) -> None:
    if not isinstance(block, dict):
        raise CorruptStateError(f"corrupt auto_actions in run_state.json: {path}")
    if "plan" in block and not _is_nonneg_int(block["plan"]):
        raise CorruptStateError(f"corrupt auto_actions.plan in run_state.json: {path}")
    if "sessions" in block:
        sessions = block["sessions"]
        if not isinstance(sessions, dict) or not all(_is_nonneg_int(v) for v in sessions.values()):
            raise CorruptStateError(f"corrupt auto_actions.sessions in run_state.json: {path}")


def _validate_intervals(intervals: Any, sid: str, path: Path) -> None:
    if not isinstance(intervals, list):
        raise CorruptStateError(f"corrupt clock intervals for {sid!r}: {path}")
    for pair in intervals:
        if not isinstance(pair, list) or len(pair) != 2:
            raise CorruptStateError(f"corrupt clock interval entry for {sid!r}: {path}")
        start, end = pair
        if not _is_finite_num(start):
            raise CorruptStateError(f"corrupt clock interval start for {sid!r}: {path}")
        if end is not None and (not _is_finite_num(end) or end < start):
            raise CorruptStateError(f"corrupt clock interval end for {sid!r}: {path}")


def _load_clock(plan_dir: str | Path) -> dict[str, Any]:
    path = Path(plan_dir) / _CLOCK_FILE
    if not path.exists() and not path.is_symlink():
        return {"schema_version": 1, "paused": False, "sessions": {}}
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CorruptStateError(f"unreadable clock state {path}: {exc}") from exc
    data = sj.load_dict(raw)
    if data is None or not isinstance(data.get("sessions"), dict):
        raise CorruptStateError(f"corrupt clock state: {path}")
    for sid, entry in data["sessions"].items():
        if not isinstance(entry, dict):
            raise CorruptStateError(f"corrupt clock session entry {sid!r}: {path}")
        _validate_intervals(entry.get("intervals", []), sid, path)
    return data


def _load_run_state_strict(plan_dir: str | Path) -> dict[str, Any]:
    path = Path(plan_dir) / "run_state.json"
    if not path.exists() and not path.is_symlink():
        return rsi._default_state()
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CorruptStateError(f"unreadable run_state.json {path}: {exc}") from exc
    state = sj.load_dict(raw)
    if state is None:
        raise CorruptStateError(f"corrupt run_state.json: {path}")
    if "auto_mode" in state and not isinstance(state["auto_mode"], bool):
        raise CorruptStateError(f"corrupt auto_mode in run_state.json: {path}")
    if "auto_actions" in state:
        _validate_auto_actions(state["auto_actions"], path)
    return state


def _update_clock(plan_dir: str | Path, mutate: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    clock_path = sj.resolve_inside(plan_dir, _CLOCK_FILE)
    with state_lock(clock_path):
        data = _load_clock(plan_dir)
        mutate(data)
        rsi._atomic_write(clock_path, json.dumps(data, indent=2))
        return data


def clock_start(plan_dir: str | Path, session_id: str, now: float | None = None) -> dict[str, Any]:
    """Start (or keep running) the active clock interval for `session_id`."""
    t = float(time.time() if now is None else now)

    def _mutate(data: dict[str, Any]) -> None:
        data["paused"] = False
        intervals = data["sessions"].setdefault(session_id, {"intervals": []}).setdefault("intervals", [])
        if not intervals or intervals[-1][1] is not None:
            intervals.append([t, None])

    return _update_clock(plan_dir, _mutate)


def clock_pause(
    plan_dir: str | Path, session_id: str | None = None, now: float | None = None,
) -> dict[str, Any]:
    """Pause one session's clock, or all sessions across checkpoint/halt/`--resume`."""
    t = float(time.time() if now is None else now)

    def _mutate(data: dict[str, Any]) -> None:
        for sid in ([session_id] if session_id is not None else list(data["sessions"].keys())):
            intervals = data["sessions"].get(sid, {}).get("intervals", [])
            if intervals and intervals[-1][1] is None:
                intervals[-1][1] = max(float(intervals[-1][0]), t)
        if session_id is None:
            data["paused"] = True

    return _update_clock(plan_dir, _mutate)


def clock_resume(
    plan_dir: str | Path, session_id: str | None = None, now: float | None = None,
) -> dict[str, Any]:
    """Clear plan-wide pause and optionally resume `session_id`'s active interval."""
    t = float(time.time() if now is None else now)

    def _mutate(data: dict[str, Any]) -> None:
        data["paused"] = False
        if session_id is not None:
            intervals = data["sessions"].setdefault(session_id, {"intervals": []}).setdefault("intervals", [])
            if not intervals or intervals[-1][1] is not None:
                intervals.append([t, None])

    return _update_clock(plan_dir, _mutate)


def mark_session_clock_notice(plan_dir: str | Path, session_id: str, threshold_s: float) -> bool:
    """Record that `session_id` crossed `threshold_s`; True only the first time per threshold."""
    fresh = [False]

    def _mutate(data: dict[str, Any]) -> None:
        seen = data["sessions"].setdefault(session_id, {"intervals": []}).setdefault("clock_notices", [])
        if threshold_s not in seen:
            seen.append(threshold_s)
            fresh[0] = True

    _update_clock(plan_dir, _mutate)
    return fresh[0]


def _union_duration(intervals: list[tuple[float, float]]) -> float:
    valid = sorted((s, e) for s, e in intervals if e >= s)
    if not valid:
        return 0.0
    total, cur_s, cur_e = 0.0, valid[0][0], valid[0][1]
    for s, e in valid[1:]:
        if s <= cur_e:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    return total + (cur_e - cur_s)


def clock_elapsed(
    plan_dir: str | Path, session_id: str | None = None, now: float | None = None,
) -> dict[str, Any]:
    """Return active elapsed seconds for `session_id` and the plan-wide interval union."""
    t, data = float(time.time() if now is None else now), _load_clock(plan_dir)
    all_iv, sess_iv = [], []
    for sid, entry in data["sessions"].items():
        for start, end in entry.get("intervals", []):
            iv = (float(start), float(end) if end is not None else t)
            all_iv.append(iv)
            if sid == session_id:
                sess_iv.append(iv)
    return {
        "session_active_elapsed_s": _union_duration(sess_iv),
        "plan_active_elapsed_s": _union_duration(all_iv),
        "paused": bool(data.get("paused", False)),
    }


def is_charged_action(action_kind: str) -> bool:
    """True for budget-charged actions, False for zero-cost actions; raises on unknown."""
    kind = str(action_kind or "").strip().lower()
    if kind in ZERO_COST_AUTO_ACTIONS:
        return False
    if kind in CHARGED_AUTO_ACTIONS:
        return True
    raise ValueError(f"unknown auto action kind: {action_kind!r}")


def get_auto_action_counts(plan_dir: str | Path, session_id: str | None = None) -> dict[str, int]:
    """Read current shared session and plan autonomous action counts."""
    state = _load_run_state_strict(plan_dir)
    block = sj.get_dict(state, "auto_actions") or {}
    sessions = sj.get_dict(block, "sessions") or {}
    return {
        "session_auto_actions": int(sessions.get(session_id, 0)) if session_id else 0,
        "plan_auto_actions": int(block.get("plan", 0)),
    }


def charge_auto_action(plan_dir: str | Path, session_id: str, action_kind: str) -> dict[str, Any]:
    """Charge shared session/plan action budget if `action_kind` is a charged action."""
    charged = is_charged_action(action_kind)
    with state_lock(plan_dir, "run_state.json"):
        state = _load_run_state_strict(plan_dir)
        block = state.setdefault("auto_actions", {"plan": 0, "sessions": {}})
        sessions = block.setdefault("sessions", {})
        if charged:
            sessions[session_id] = int(sessions.get(session_id, 0)) + 1
            block["plan"] = int(block.get("plan", 0)) + 1
            rsi.save_state(plan_dir, state)
        return {
            "charged": charged,
            "action_kind": str(action_kind).strip().lower(),
            "session_auto_actions": int(sessions.get(session_id, 0)),
            "plan_auto_actions": int(block.get("plan", 0)),
        }


def set_auto_mode(plan_dir: str | Path, enabled: bool) -> bool:
    """Persist `auto_mode` flag in `run_state.json`."""
    with state_lock(plan_dir, "run_state.json"):
        state = _load_run_state_strict(plan_dir)
        state["auto_mode"] = bool(enabled)
        rsi.save_state(plan_dir, state)
    return bool(enabled)


def get_auto_mode(plan_dir: str | Path, args: Any = None) -> bool:
    """Resolve effective `auto_mode`: explicit CLI `--auto`/`--no-auto` overrides persisted state."""
    if args is not None:
        has_no = ("no_auto" in args) if isinstance(args, dict) else hasattr(args, "no_auto")
        get = args.get if isinstance(args, dict) else lambda k, d=None: getattr(args, k, d)
        if has_no:
            if get("no_auto", False):
                return False
            if get("auto", False):
                return True
        elif get("auto", None) is not None:
            return bool(get("auto"))
    return bool(_load_run_state_strict(plan_dir).get("auto_mode", False))


def _coerce_rail_check(rail_check: Any) -> dict[str, Any]:
    if hasattr(rail_check, "to_dict") and callable(rail_check.to_dict):
        data = rail_check.to_dict()
        if isinstance(data, dict) and "allowed_auto" in data:
            return data
    if isinstance(rail_check, dict) and "allowed_auto" in rail_check:
        return {
            "allowed_auto": bool(rail_check["allowed_auto"]),
            "rail": rail_check.get("rail"),
            "reason": str(rail_check.get("reason", "")),
        }
    raise ValueError("rail_check is required and must be a SafetyDecision or dict with allowed_auto")


def _next_decision_seq(decisions_dir: Path, session_id: str) -> int:
    prefix = f"{session_id}.auto-"
    matches = [_SEQ_RE.search(c.name) for c in decisions_dir.iterdir() if c.name.startswith(prefix)]
    return max((int(m.group(1)) for m in matches if m), default=0) + 1


def record_auto_decision(
    plan_dir: str | Path,
    session_id: str,
    kind: str,
    chosen_option: str,
    options: list[str] | tuple[str, ...],
    rail_check: Any,
    rationale: str,
) -> Path:
    """Atomically write `_decisions/<sid>.auto-<n>.md` and log `auto_decision` to `run.ndjson`."""
    rail_dict = _coerce_rail_check(rail_check)
    decisions_dir = Path(plan_dir) / _DECISIONS_DIR
    decisions_dir.mkdir(parents=True, exist_ok=True)
    sj.resolve_inside(decisions_dir, f"{session_id}.auto-1.md")
    opt_list = [str(o) for o in options]
    opts_md = "\n".join(f"- {o}" for o in opt_list) or "- (none)"
    rail_yaml = "null" if rail_dict["rail"] is None else json.dumps(str(rail_dict["rail"]))
    with state_lock(decisions_dir):
        seq = _next_decision_seq(decisions_dir, session_id)
        filename = f"{session_id}.auto-{seq}.md"

        def _decision_target(base_dir: Path) -> Path:
            return sj.resolve_inside(base_dir, filename)

        target = _decision_target(decisions_dir)
        body = (
            f"---\nsession_id: {json.dumps(str(session_id))}\nsequence: {seq}\n"
            f"kind: {json.dumps(str(kind))}\nchosen_option: {json.dumps(str(chosen_option))}\n"
            f"allowed_auto: {'true' if rail_dict['allowed_auto'] else 'false'}\nrail: {rail_yaml}\n"
            f"recorded_at: {json.dumps(datetime.now(UTC).isoformat())}\n---\n\n"
            f"# Auto Decision: {session_id} (#{seq} — {kind})\n\n"
            f"**Chosen option:** {chosen_option}\n\n**Options considered:**\n{opts_md}\n\n"
            f"**Rail check:** allowed_auto={rail_dict['allowed_auto']}, rail={rail_dict['rail']} — {rail_dict['reason']}\n\n"
            f"**Rationale:**\n{rationale}\n"
        )
        rsi._atomic_write(target, body)
        try:
            rsi.log_event(
                plan_dir, "auto_decision", session_ids=[session_id], sequence=seq, kind=str(kind),
                chosen_option=str(chosen_option), options=opt_list, rail_check=rail_dict,
                rationale=str(rationale), decision_file=f"{_DECISIONS_DIR}/{filename}",
            )
        except Exception:
            with contextlib.suppress(OSError):
                target.unlink()
            raise
    return target
