#!/usr/bin/env python3
"""Closed-grammar, tamper-resistant output parsers for /council."""
from __future__ import annotations

import os, re, stat, sys  # noqa: E401
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from proc_runner import (  # noqa: E402, F401
    DEFAULT_MAX_OUTPUT_BYTES, KILL_GRACE_S, MAX_TIMEOUT_S, MIN_MAX_OUTPUT_BYTES,
    ProviderProtocolError, _kill_process_group, run_isolated_process,
)
from protocol_live import (  # noqa: E402, F401
    parse_agy_wire_event, parse_strict_json_object, read_codex_session_model,
)

CLAUDE_MODEL_ALIASES: dict[str, str] = {"opus": "claude-opus-", "sonnet": "claude-sonnet-", "haiku": "claude-haiku-", "fable": "claude-fable-"}
_VERSION_SUFFIX_RE = re.compile(r"^\d+(?:[.-]\d+)*(?:-\d{8})?$")
_DATE_SUFFIX_RE = re.compile(r"^\d{8}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")

_CLAUDE_OK_STATUSES: frozenset[str] = frozenset({"success", "completed"})
_CODEX_TURN_EVENTS: frozenset[str] = frozenset({"item.started", "item.updated", "item.completed", "turn.completed"})
_CODEX_LIFECYCLE_MODEL_EVENTS: frozenset[str] = frozenset({"thread.started", "turn.started", "turn.completed"})
_CODEX_ITEM_TYPES: frozenset[str] = frozenset({"agent_message", "reasoning", "todo_list", "plan", "tool_call", "mcp_tool_call"})
_CODEX_EVENT_STATUSES: dict[str, frozenset[str]] = {
    "thread.started": frozenset({"started", "in_progress"}),
    "turn.started": frozenset({"started", "in_progress"}),
    "item.started": frozenset({"started", "in_progress"}),
    "item.updated": frozenset({"started", "in_progress"}),
    "item.completed": frozenset({"completed"}),
    "turn.completed": frozenset({"completed"}),
}
# Per-event agy contract: (allowed_statuses, allowed_roles, allowed_msg_roles, allow_model).
# Tool events are excluded because /council runs with all tools denied.
_AGY_EVENT_SPECS: dict[str, tuple[frozenset[str], frozenset[str], frozenset[str], bool]] = {
    "init": (frozenset({"OK", "SUCCESS"}), frozenset({"system"}), frozenset(), False),
    "system": (frozenset({"OK"}), frozenset({"system"}), frozenset({"system"}), False),
    "user": (frozenset(), frozenset({"user"}), frozenset({"user"}), False),
    "thinking": (frozenset({"IN_PROGRESS", "RUNNING", "COMPLETED"}), frozenset({"assistant"}), frozenset(), False),
    "step_update": (frozenset({"IN_PROGRESS", "RUNNING", "COMPLETED"}), frozenset(), frozenset(), False),
    "progress": (frozenset({"IN_PROGRESS", "RUNNING"}), frozenset(), frozenset(), False),
    "status": (frozenset({"IN_PROGRESS", "RUNNING", "OK"}), frozenset(), frozenset(), False),
    "assistant": (frozenset({"IN_PROGRESS", "RUNNING", "OK", "COMPLETED"}), frozenset({"assistant"}), frozenset({"assistant"}), True),
    "result": (frozenset({"SUCCESS"}), frozenset({"assistant"}), frozenset({"assistant"}), True),
}
_AGY_IN_PROGRESS_STATUSES: frozenset[str] = frozenset({"IN_PROGRESS", "RUNNING"})


def _require_safe_id(raw: Any, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ProviderProtocolError(f"{label} missing non-empty identifier")
    clean = raw.strip()
    if not _SAFE_ID_RE.fullmatch(clean):
        raise ProviderProtocolError(f"{label} contains disallowed identifier characters")
    return clean


def _model_matches(guest: str, requested: str, actual: str) -> bool:
    """Strict canonical or allowlisted alias/date-suffix model match (no substring matching)."""
    req, act = requested.strip().lower(), actual.strip().lower()
    if not req or not act:
        return False
    if req == act:
        return True
    if guest == "claude" and req in CLAUDE_MODEL_ALIASES:
        prefix = CLAUDE_MODEL_ALIASES[req]
        return act.startswith(prefix) and bool(_VERSION_SUFFIX_RE.fullmatch(act[len(prefix):]))
    if act.startswith(req + "-"):
        return bool(_DATE_SUFFIX_RE.fullmatch(act[len(req) + 1:]))
    return False


def _assert_model_match(guest: str, requested_model: str, actual_model: str | None) -> str:
    """Fail closed when actual model metadata is missing or does not match requested model."""
    if not isinstance(actual_model, str) or not actual_model.strip():
        raise ProviderProtocolError(f"{guest} did not report actual model metadata")
    clean_actual = actual_model.strip()
    if not _model_matches(guest, requested_model, clean_actual):
        raise ProviderProtocolError(
            f"{guest} model metadata mismatch: requested {requested_model!r}, got {clean_actual!r}"
        )
    return clean_actual


def _merge_model(guest: str, current: str | None, found: str | None) -> str | None:
    if found is None:
        return current
    clean = found.strip()
    if not clean:
        return current
    if current is not None and current.lower() != clean.lower():
        raise ProviderProtocolError(f"{guest} stream reported conflicting models: {current!r} vs {clean!r}")
    return current or clean


def _extract_claude_model(data: dict[str, Any]) -> str | None:
    models: list[str] = []
    if "modelUsage" in data and data["modelUsage"] is not None:
        model_usage = data["modelUsage"]
        if not isinstance(model_usage, dict):
            raise ProviderProtocolError("claude modelUsage must be an object")
        for key, val in model_usage.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(val, dict):
                raise ProviderProtocolError("claude modelUsage contains invalid entry")
            models.append(key.strip())
    raw_model = data.get("model")
    if raw_model is not None:
        if not isinstance(raw_model, str) or not raw_model.strip():
            raise ProviderProtocolError("claude model field is invalid")
        models.append(raw_model.strip())
    unique_lower: dict[str, str] = {}
    for m in models:
        unique_lower.setdefault(m.lower(), m)
    if len(unique_lower) > 1:
        raise ProviderProtocolError(
            f"claude reported multiple or conflicting models: {sorted(unique_lower.values())}"
        )
    return next(iter(unique_lower.values()), None)


def _check_error_indicators(ev: dict[str, Any], guest: str, *, require_is_error_false: bool = False) -> None:
    """Allowlist check on error fields: rejects missing, non-boolean, or non-false indicators."""
    if require_is_error_false:
        if ev.get("is_error") is not False:
            raise ProviderProtocolError(f"{guest} payload missing strict boolean is_error=false")
    elif "is_error" in ev and ev["is_error"] is not False:
        raise ProviderProtocolError(f"{guest} event has non-false or malformed is_error indicator")
    if "error" in ev and ev["error"] is not None:
        raise ProviderProtocolError(f"{guest} event reported non-null error field")
    if "errors" in ev and ev["errors"] not in (None, []):
        raise ProviderProtocolError(f"{guest} event reported non-empty errors field")


def _check_optional_role(obj: dict[str, Any], label: str, allowed: frozenset[str]) -> None:
    if "role" in obj and obj["role"] is not None:
        role = obj["role"]
        if not isinstance(role, str) or role not in allowed:
            raise ProviderProtocolError(f"{label} reported disallowed role: {role!r}")


def _check_claude_status(obj: dict[str, Any], label: str) -> None:
    if "status" in obj and obj["status"] is not None:
        status = obj["status"]
        if not isinstance(status, str) or status.strip().lower() not in _CLAUDE_OK_STATUSES:
            raise ProviderProtocolError(f"{label} reported disallowed status: {status!r}")


def parse_claude_output(stdout: str, requested_model: str) -> tuple[str, str, str, bool]:
    """Validate Claude JSON result, strict success indicators, session_id, reply, and model."""
    data = parse_strict_json_object(stdout, context="claude JSON output")
    if data.get("type") != "result":
        raise ProviderProtocolError("claude JSON output has wrong event type")
    if data.get("subtype") != "success":
        raise ProviderProtocolError(f"claude JSON result missing subtype='success': {data.get('subtype')!r}")
    _check_claude_status(data, "claude JSON result")
    _check_optional_role(data, "claude JSON result", frozenset({"assistant"}))
    _check_error_indicators(data, "claude", require_is_error_false=True)
    if "message" in data and data["message"] is not None:
        msg = data["message"]
        if not isinstance(msg, dict):
            raise ProviderProtocolError("claude JSON result message must be an object")
        _check_error_indicators(msg, "claude message")
        _check_optional_role(msg, "claude message", frozenset({"assistant"}))
        _check_claude_status(msg, "claude message")
    session_id = _require_safe_id(data.get("session_id"), "claude JSON result session_id")
    reply = data.get("result")
    if not isinstance(reply, str) or not reply.strip():
        raise ProviderProtocolError("claude JSON result missing non-empty reply")
    actual_model = _assert_model_match("claude", requested_model, _extract_claude_model(data))
    return reply.strip(), session_id, actual_model, True


def _parse_ndjson_objects(stdout: str, guest: str) -> list[dict[str, Any]]:
    lines = [ln for ln in stdout.split("\n") if ln.strip()]
    if not lines:
        raise ProviderProtocolError(f"{guest} emitted no JSON events")
    return [parse_strict_json_object(line, context=f"{guest} event at line {idx}") for idx, line in enumerate(lines, start=1)]


def _check_codex_id_bound(obj: dict[str, Any], key: str, expected: str | None, *, required_if_set: bool = False) -> None:
    """Verify `key` matches an already-established ID; never allows a later event to establish one."""
    if key not in obj or obj[key] is None:
        if required_if_set and expected is not None:
            raise ProviderProtocolError(f"codex event missing required established {key}")
        return
    clean = _require_safe_id(obj[key], f"codex {key}")
    if expected is None or clean != expected:
        raise ProviderProtocolError(f"codex stream reported unexpected or conflicting {key}")


def _check_codex_status(obj: dict[str, Any], label: str, allowed: frozenset[str]) -> None:
    if "status" in obj and obj["status"] is not None:
        status = obj["status"]
        if not isinstance(status, str) or status.strip().lower() not in allowed:
            raise ProviderProtocolError(f"codex {label} reported disallowed status: {status!r}")


def _merge_obj_model(guest: str, obj: dict[str, Any], current: str | None, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if key not in obj or obj[key] is None:
            continue
        val = obj[key]
        if not isinstance(val, str) or not val.strip():
            raise ProviderProtocolError(f"{guest} event has invalid {key} field")
        current = _merge_model(guest, current, val)
    return current


def _read_bounded_file(path: Path, max_bytes: int) -> str:
    limit = max(MIN_MAX_OUTPUT_BYTES, max_bytes)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ProviderProtocolError(f"codex did not write a fresh regular final output file: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ProviderProtocolError("codex final output path is not a regular file")
        if st.st_size > limit:
            raise ProviderProtocolError(f"codex final output exceeded limit of {limit} bytes")
        if hasattr(os, "set_blocking"):
            os.set_blocking(fd, True)
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        raw = fh.read(limit + 1)
    if len(raw) > limit:
        raise ProviderProtocolError(f"codex final output exceeded limit of {limit} bytes")
    try:
        return raw.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ProviderProtocolError("codex final output file is not valid UTF-8") from exc


def _check_codex_item(ev: dict[str, Any], ev_type: str, state: dict[str, Any]) -> None:
    item = ev.get("item")
    if not isinstance(item, dict):
        raise ProviderProtocolError(f"codex {ev_type} missing item object")
    _check_error_indicators(item, "codex item")
    _check_codex_id_bound(item, "thread_id", state["thread_id"])
    _check_codex_id_bound(item, "turn_id", state["turn_id"])
    itype = item.get("type")
    if not isinstance(itype, str) or itype not in _CODEX_ITEM_TYPES:
        raise ProviderProtocolError(f"codex {ev_type} reported disallowed item type: {itype!r}")
    _check_optional_role(ev, f"codex {ev_type}", frozenset({"assistant"}))
    _check_optional_role(item, f"codex {itype}", frozenset({"assistant"}))
    _check_codex_status(item, f"{ev_type} {itype}", _CODEX_EVENT_STATUSES[ev_type])
    ev_model = _merge_obj_model("codex", item, _merge_obj_model("codex", ev, None, ("model",)), ("model",))
    if ev_model is not None:
        state["stream_model"] = _merge_model("codex", state["stream_model"], ev_model)
    item_id = _require_safe_id(item["id"], "codex item id") if item.get("id") is not None else None
    if item_id is not None and ev_model is not None:
        state["item_models"][item_id] = _merge_model("codex", state["item_models"].get(item_id), ev_model)
    if ev_type == "item.completed" and itype == "agent_message":
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ProviderProtocolError("codex agent_message item missing non-empty text")
        bound_model = _merge_model("codex", state["item_models"].get(item_id) if item_id else None, ev_model)
        state["last_agent_model"] = bound_model
        state["last_agent_message"] = text.strip()


def _step_codex_init(ev: dict[str, Any], ev_type: str, state: dict[str, Any]) -> None:
    if ev_type != "thread.started":
        raise ProviderProtocolError(f"codex stream must start with thread.started, got {ev_type!r}")
    if "turn_id" in ev and ev["turn_id"] is not None:
        raise ProviderProtocolError("codex thread.started must not carry turn_id")
    _check_optional_role(ev, "codex thread.started", frozenset())
    _check_codex_status(ev, "thread.started", _CODEX_EVENT_STATUSES[ev_type])
    state["thread_id"] = _require_safe_id(ev.get("thread_id"), "codex thread.started thread_id")
    state["phase"] = "thread_started"


def _step_codex_thread_started(ev: dict[str, Any], ev_type: str, state: dict[str, Any]) -> None:
    if ev_type != "turn.started":
        raise ProviderProtocolError(f"codex stream must emit turn.started after thread.started, got {ev_type!r}")
    _check_optional_role(ev, "codex turn.started", frozenset())
    _check_codex_status(ev, "turn.started", _CODEX_EVENT_STATUSES[ev_type])
    _check_codex_id_bound(ev, "thread_id", state["thread_id"])
    if "turn_id" in ev and ev["turn_id"] is not None:
        state["turn_id"] = _require_safe_id(ev["turn_id"], "codex turn.started turn_id")
    state["phase"] = "turn_started"


def _step_codex_turn_started(ev: dict[str, Any], ev_type: str, state: dict[str, Any]) -> None:
    if ev_type not in _CODEX_TURN_EVENTS:
        raise ProviderProtocolError(f"codex stream emitted disallowed turn event: {ev_type!r}")
    _check_codex_id_bound(ev, "thread_id", state["thread_id"])
    _check_codex_id_bound(ev, "turn_id", state["turn_id"], required_if_set=ev_type in ("item.completed", "turn.completed"))
    _check_codex_status(ev, ev_type, _CODEX_EVENT_STATUSES[ev_type])
    if ev_type == "turn.completed":
        _check_optional_role(ev, "codex turn.completed", frozenset())
        if state["last_agent_message"] is None:
            raise ProviderProtocolError("codex turn.completed arrived without a completed agent_message")
        state["phase"] = "turn_completed"
        return
    _check_codex_item(ev, ev_type, state)


def _step_codex_event(ev: dict[str, Any], state: dict[str, Any]) -> None:
    """Strict 4-phase Codex FSM: init -> thread_started -> turn_started -> turn_completed."""
    ev_type = ev.get("type")
    if not isinstance(ev_type, str) or not ev_type.strip():
        raise ProviderProtocolError("codex event missing non-empty string type")
    _check_error_indicators(ev, "codex")
    handlers = {
        "init": _step_codex_init,
        "thread_started": _step_codex_thread_started,
        "turn_started": _step_codex_turn_started,
    }
    handler = handlers.get(state["phase"])
    if handler is None:
        raise ProviderProtocolError("codex stream emitted unexpected event after turn.completed")
    handler(ev, ev_type, state)
    if ev_type in _CODEX_LIFECYCLE_MODEL_EVENTS:
        state["turn_model"] = _merge_obj_model("codex", ev, state["turn_model"], ("model",))
        state["stream_model"] = _merge_model("codex", state["stream_model"], state["turn_model"])


def parse_codex_output(
    stdout: str, out_file: Path, requested_model: str, *, max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> tuple[str, str, str, bool]:
    """Validate strict Codex JSONL FSM, bound final output file to completed agent_message, and model."""
    state: dict[str, Any] = {
        "phase": "init", "thread_id": None, "turn_id": None, "turn_model": None,
        "stream_model": None, "item_models": {}, "last_agent_model": None, "last_agent_message": None,
    }
    for ev in _parse_ndjson_objects(stdout, "codex"):
        _step_codex_event(ev, state)
    if state["phase"] != "turn_completed" or not state["thread_id"] or state["last_agent_message"] is None:
        raise ProviderProtocolError("codex stream missing required thread.started -> turn.started -> turn.completed")
    reply = _read_bounded_file(out_file, max_output_bytes)
    if not reply:
        raise ProviderProtocolError("codex wrote an empty final output file")
    if reply != state["last_agent_message"]:
        raise ProviderProtocolError("codex final output file does not match completed turn message")
    authoritative_model = _merge_model("codex", state["turn_model"], state["last_agent_model"])
    if authoritative_model is None and state["stream_model"] is None:
        authoritative_model = read_codex_session_model(state["thread_id"])
    elif authoritative_model is not None:
        _merge_model("codex", state["stream_model"], authoritative_model)
    verified_model = _assert_model_match("codex", requested_model, authoritative_model)
    return reply, state["thread_id"], verified_model, True


def _extract_agy_result_text(event: dict[str, Any]) -> str:
    """Extract authoritative terminal reply from `result` or `response` only (never user/fallback text)."""
    if "role" in event and event["role"] is not None and event["role"] != "assistant":
        raise ProviderProtocolError("agy terminal result has non-assistant role")
    if "message" in event and event["message"] is not None:
        msg = event["message"]
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            raise ProviderProtocolError("agy terminal result carries non-assistant message")
    values: list[str] = []
    for key in ("result", "response"):
        if key not in event:
            continue
        val = event[key]
        if not isinstance(val, str) or not val.strip():
            raise ProviderProtocolError(f"agy terminal result field {key!r} is empty or non-string")
        values.append(val.strip())
    if not values:
        raise ProviderProtocolError("agy terminal SUCCESS event missing authoritative result/response text")
    if len(set(values)) > 1:
        raise ProviderProtocolError("agy terminal SUCCESS event reported conflicting result and response")
    return values[0]


def _update_agy_conv_id(ev: dict[str, Any], current: str | None) -> tuple[str | None, bool]:
    found_here = False
    for id_key in ("conversation_id", "conversationId", "session_id"):
        if id_key not in ev or ev[id_key] is None:
            continue
        clean = _require_safe_id(ev[id_key], f"agy {id_key}")
        if current is not None and current != clean:
            raise ProviderProtocolError("agy stream has mismatched conversation IDs")
        current, found_here = clean, True
    return current, found_here


def _validate_agy_nested_message(
    msg: dict[str, Any], ev_type: str, allowed_statuses: frozenset[str],
    allowed_msg_roles: frozenset[str], conv_id: str | None,
) -> tuple[str | None, bool, bool]:
    """Apply the same error, role, status, subtype, and conv-ID checks to nested agy messages."""
    _check_error_indicators(msg, f"agy {ev_type} message")
    if msg.get("role") not in allowed_msg_roles:
        raise ProviderProtocolError(f"agy {ev_type} event carries disallowed message role")
    if "status" in msg and msg["status"] is not None:
        status = msg["status"]
        if not isinstance(status, str) or status not in allowed_statuses:
            raise ProviderProtocolError(f"agy {ev_type} message had disallowed status: {status!r}")
    if ev_type == "result" and "subtype" in msg and msg["subtype"] is not None and msg["subtype"] != "success":
        raise ProviderProtocolError(f"agy result message had disallowed subtype: {msg['subtype']!r}")
    conv_id, msg_has_cid = _update_agy_conv_id(msg, conv_id)
    return conv_id, msg_has_cid, msg.get("status") not in _AGY_IN_PROGRESS_STATUSES


def _validate_agy_contract(ev: dict[str, Any], ev_type: str, conv_id: str | None) -> tuple[str | None, bool, bool]:
    """Validate outer event and nested message against closed per-type contract."""
    spec = _AGY_EVENT_SPECS.get(ev_type)
    if spec is None:
        raise ProviderProtocolError(f"agy stream emitted disallowed event type: {ev_type!r}")
    allowed_statuses, allowed_roles, allowed_msg_roles, allow_model = spec
    _check_optional_role(ev, f"agy {ev_type}", allowed_roles)
    if "status" in ev and ev["status"] is not None:
        status = ev["status"]
        if not isinstance(status, str) or status not in allowed_statuses:
            raise ProviderProtocolError(f"agy {ev_type} event had disallowed status: {status!r}")
    conv_id, has_cid = _update_agy_conv_id(ev, conv_id)
    msg_has_cid, msg_terminal = False, True
    if "message" in ev and ev["message"] is not None:
        msg = ev["message"]
        if allowed_msg_roles:
            if not isinstance(msg, dict):
                raise ProviderProtocolError(f"agy {ev_type} event carries disallowed message role")
            conv_id, msg_has_cid, msg_terminal = _validate_agy_nested_message(msg, ev_type, allowed_statuses, allowed_msg_roles, conv_id)
        elif isinstance(msg, dict):
            raise ProviderProtocolError(f"agy {ev_type} event must not carry a structured message")
    bound_cid = has_cid or msg_has_cid
    return conv_id, has_cid, allow_model and bound_cid and ev.get("status") not in _AGY_IN_PROGRESS_STATUSES and msg_terminal


def _validate_agy_result(ev: dict[str, Any], has_cid: bool) -> str:
    if ev.get("status") != "SUCCESS":
        raise ProviderProtocolError(f"agy result event had non-SUCCESS status: {ev.get('status')!r}")
    if "subtype" in ev and ev["subtype"] is not None and ev["subtype"] != "success":
        raise ProviderProtocolError(f"agy result event had disallowed subtype: {ev.get('subtype')!r}")
    if not has_cid:
        raise ProviderProtocolError("agy terminal SUCCESS event missing conversation ID")
    return _extract_agy_result_text(ev)


def _step_agy_event(
    ev: dict[str, Any], conv_id: str | None, actual_model: str | None, seen_model: str | None,
) -> tuple[str | None, str | None, str | None, str | None, bool]:
    if "event" in ev and "type" not in ev:
        conv_id, ev_model, wire_reply, is_res = parse_agy_wire_event(
            ev, conv_id, check_errors=_check_error_indicators, update_conv_id=_update_agy_conv_id,
            merge_obj_model=_merge_obj_model, extract_result_text=_extract_agy_result_text,
        )
        if ev_model is not None:
            seen_model = _merge_model("agy", seen_model, ev_model)
            actual_model = _merge_model("agy", actual_model, ev_model)
        return conv_id, actual_model, seen_model, wire_reply, is_res
    ev_type = ev.get("type")
    if not isinstance(ev_type, str):
        raise ProviderProtocolError(f"agy stream emitted disallowed event type: {ev_type!r}")
    conv_id, has_cid, authoritative_model = _validate_agy_contract(ev, ev_type, conv_id)
    reply_text, is_res = (_validate_agy_result(ev, has_cid), True) if ev_type == "result" else (None, False)
    ev_model = _merge_obj_model("agy", ev, None, ("model", "model_name"))
    if isinstance(ev.get("message"), dict):
        ev_model = _merge_obj_model("agy", ev["message"], ev_model, ("model", "model_name"))
    if ev_model is not None:
        seen_model = _merge_model("agy", seen_model, ev_model)
    if authoritative_model and ev_model is not None:
        actual_model = _merge_model("agy", actual_model, ev_model)
    return conv_id, actual_model, seen_model, reply_text, is_res


def parse_agy_output(stdout: str, requested_model: str) -> tuple[str, str, str, bool]:
    """Validate closed per-type agy events, single terminal SUCCESS, matching conv IDs, and model."""
    conv_id: str | None = None
    saw_success, reply_text = False, ""
    actual_model: str | None = None
    seen_model: str | None = None
    for ev in _parse_ndjson_objects(stdout, "gemini"):
        if saw_success:
            raise ProviderProtocolError("agy stream emitted unexpected event after terminal result")
        _check_error_indicators(ev, "agy")
        conv_id, actual_model, seen_model, wire_reply, is_res = _step_agy_event(ev, conv_id, actual_model, seen_model)
        if is_res:
            reply_text, saw_success = wire_reply or "", True
    if conv_id is None or not saw_success:
        raise ProviderProtocolError("agy stream missing terminal SUCCESS result with conversation ID")
    verified_model = _assert_model_match("agy", requested_model, actual_model)
    return reply_text, conv_id, verified_model, True
