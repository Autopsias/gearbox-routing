#!/usr/bin/env python3
"""Live-CLI wire-format helpers for /council (agy 1.6.1 and codex-cli 0.179.0)."""
from __future__ import annotations

import datetime
import json
import os
import sys
from pathlib import Path
from typing import Any

from proc_runner import ProviderProtocolError

_AGY_WIRE_EVENTS: frozenset[str] = frozenset({"init", "step_update", "result"})
_AGY_STEP_TYPES: frozenset[str] = frozenset({
    "user_input", "agent_response", "system_message", "thinking", "reasoning", "thought", "tool",
})
_AGY_STEP_STATES: frozenset[str] = frozenset({
    "PENDING", "ACTIVE", "RUNNING", "IN_PROGRESS", "DONE", "COMPLETED", "ERROR", "CANCELLED", "DENIED",
})
_CODEX_MODEL_RECORD_TYPES: frozenset[str] = frozenset({"turn_context", "token_usage_record"})
_MAX_ROLLOUT_BYTES = 4 * 1024 * 1024


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"disallowed JSON constant: {token!r}")


def parse_strict_json_object(raw: str, *, context: str) -> dict[str, Any]:
    """Parse one JSON object strictly, rejecting duplicate keys, NaN/Infinity, and non-objects."""
    if not isinstance(raw, str) or not raw.strip():
        raise ProviderProtocolError(f"{context} is empty")
    try:
        data = json.loads(
            raw.strip(),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except (ValueError, RecursionError) as exc:
        raise ProviderProtocolError(f"{context} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ProviderProtocolError(f"{context} is not a JSON object")
    return data


def _find_codex_rollout(thread_id: str) -> Path | None:
    if not thread_id or any(ch in thread_id for ch in ("/", "\\", "*", "?", "[", "]")):
        return None
    codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()
    sessions_root = codex_home / "sessions"
    if not sessions_root.is_dir():
        return None
    today = datetime.datetime.now(datetime.timezone.utc).date()
    local_today = datetime.date.today()
    candidate_days = {
        today,
        today - datetime.timedelta(days=1),
        local_today,
        local_today - datetime.timedelta(days=1),
    }
    matches: list[Path] = []
    for day in sorted(candidate_days, reverse=True):
        day_dir = sessions_root / f"{day.year:04d}" / f"{day.month:02d}" / f"{day.day:02d}"
        if day_dir.is_dir():
            matches.extend(day_dir.glob(f"rollout-*-{thread_id}.jsonl"))
    if not matches:
        matches.extend(sessions_root.glob(f"*/*/*/rollout-*-{thread_id}.jsonl"))
    return max(matches, key=lambda p: p.stat().st_mtime) if matches else None


def read_codex_session_model(thread_id: str) -> str | None:
    """Read verified model metadata from codex's rollout JSONL for `thread_id`."""
    rollout_path = _find_codex_rollout(thread_id)
    if rollout_path is None:
        return None
    try:
        raw = rollout_path.read_bytes()[:_MAX_ROLLOUT_BYTES].decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    found_models: dict[str, str] = {}
    for line in raw.split("\n"):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            if not isinstance(rec, dict):
                raise ValueError("row is not an object")
        except ValueError:
            print("protocol_live: skipped an unreadable row", file=sys.stderr)
            continue
        if rec.get("type") not in _CODEX_MODEL_RECORD_TYPES:
            continue
        payload = rec.get("payload")
        if not isinstance(payload, dict):
            continue
        model = payload.get("model")
        if isinstance(model, str) and model.strip():
            found_models.setdefault(model.strip().lower(), model.strip())
    if len(found_models) > 1:
        raise ProviderProtocolError(
            f"codex session rollout reported conflicting models: {sorted(found_models.values())}"
        )
    return next(iter(found_models.values()), None)


def parse_agy_wire_event(
    ev: dict[str, Any],
    conv_id: str | None,
    *,
    check_errors: Any,
    update_conv_id: Any,
    merge_obj_model: Any,
    extract_result_text: Any,
) -> tuple[str | None, str | None, str | None, bool]:
    """Validate one agy 1.6.1 `{"event": ...}` envelope and return (conv_id, model, reply, is_result)."""
    ev_name = ev.get("event")
    if not isinstance(ev_name, str) or ev_name not in _AGY_WIRE_EVENTS:
        raise ProviderProtocolError(f"agy stream emitted disallowed event type: {ev_name!r}")
    payload = ev.get(ev_name)
    if not isinstance(payload, dict):
        raise ProviderProtocolError(f"agy {ev_name} event missing nested {ev_name!r} object")
    check_errors(payload, f"agy {ev_name}")
    conv_id, outer_cid = update_conv_id(ev, conv_id)
    conv_id, inner_cid = update_conv_id(payload, conv_id)
    has_cid = outer_cid or inner_cid
    ev_model = merge_obj_model("agy", ev, None, ("model", "model_name"))
    ev_model = merge_obj_model("agy", payload, ev_model, ("model", "model_name"))

    if ev_name == "init":
        if not has_cid:
            raise ProviderProtocolError("agy init event missing conversation ID")
        return conv_id, ev_model, None, False

    if ev_name == "step_update":
        step_type = payload.get("step_type")
        if not isinstance(step_type, str) or step_type not in _AGY_STEP_TYPES:
            raise ProviderProtocolError(f"agy step_update reported disallowed step_type: {step_type!r}")
        state = payload.get("state")
        if state is not None and (not isinstance(state, str) or state not in _AGY_STEP_STATES):
            raise ProviderProtocolError(f"agy step_update reported disallowed state: {state!r}")
        return conv_id, None if step_type in ("tool", "user_input") else ev_model, None, False

    if payload.get("status") != "SUCCESS":
        raise ProviderProtocolError(f"agy result event had non-SUCCESS status: {payload.get('status')!r}")
    if not has_cid:
        raise ProviderProtocolError("agy terminal SUCCESS event missing conversation ID")
    return conv_id, ev_model, extract_result_text(payload), True
