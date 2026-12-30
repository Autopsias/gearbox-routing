#!/usr/bin/env python3
"""review_clients_envelope.py — strict JSON parsing and terminal-response checks.

Stdlib-only helper module shared by all /repo-review client adapters. Enforces
bounded-depth duplicate-free JSON decoding and positive-allowlist terminal
success checks so nonterminal envelopes (e.g. `status: "in_progress"`) or
nested errors never pass as completed reviews.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping

MAX_JSON_DEPTH = 64
TERMINAL_SUCCESS_STATUSES: frozenset[str] = frozenset({"completed", "complete", "success", "succeeded", "ok"})
TERMINAL_SUCCESS_SUBTYPES: frozenset[str] = frozenset({"success", "completed"})
TERMINAL_RESULT_TYPES: frozenset[str] = frozenset({"result", "response.completed", "turn.completed"})

_ERROR_STATUSES: frozenset[str] = frozenset(
    {"error", "failed", "failure", "incomplete", "cancelled", "canceled", "rejected"}
)
_ERROR_TYPE_SUFFIXES: tuple[str, ...] = (".error", ".failed", ".incomplete", ".cancelled", ".canceled")
_NONTERMINAL_ITEM_SUFFIXES: tuple[str, ...] = (".started", ".updated", ".created", ".in_progress", ".delta")
_QUOTA_RX = re.compile(
    r"(?:insufficient_quota|quota[_ -]?exceeded|rate[_ -]?limit(?:ed)?|"
    r"too many requests|\b429\b|credit balance|billing hard limit|"
    r"usage limit reached|out of credits)",
    re.I,
)


def is_quota_error_text(text: str | None) -> bool:
    return bool(text and _QUOTA_RX.search(text))


def normalize_optional_str(value: Any) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned if cleaned else None
    return None


def _check_json_depth(text: str, max_depth: int = MAX_JSON_DEPTH) -> None:
    """Reject deeply nested JSON before json.loads can hit Python RecursionError."""
    depth = 0
    in_str = False
    escaped = False
    for ch in text:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                raise ValueError(f"JSON nesting depth exceeded {max_depth}")
        elif ch in "}]" and depth > 0:
            depth -= 1


def loads_strict_json(text: str, *, max_depth: int = MAX_JSON_DEPTH) -> Any:
    """Parse JSON strictly, rejecting duplicate keys and excessive nesting depth."""
    _check_json_depth(text, max_depth=max_depth)

    def _no_dupes(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"duplicate JSON key: {key}")
            obj[key] = value
        return obj

    try:
        return json.loads(text, object_pairs_hook=_no_dupes)
    except RecursionError as exc:
        raise ValueError("JSON nesting depth exceeded") from exc


def parse_optional_cost_usd(raw: Any) -> float | None:
    """Safely convert numeric cost to a finite non-negative float, or None."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        val = float(raw)
    except (OverflowError, ValueError):
        return None
    return val if (math.isfinite(val) and val >= 0.0) else None


def _is_absent_err(val: Any) -> bool:
    return val is None or val is False or val == "" or val == {} or val == []


def _extract_error_message(obj: Mapping[str, Any], ev_status: str) -> str:
    for key in ("error", "errors", "message", "error_message", "incomplete_details", "refusal", "result"):
        val = obj.get(key)
        if isinstance(val, list) and val:
            val = val[0]
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, Mapping):
            nested = normalize_optional_str(
                val.get("message") or val.get("error") or val.get("reason") or val.get("code")
            )
            if nested:
                return nested
    return f"provider_reported_{ev_status}" if ev_status in _ERROR_STATUSES else "provider_reported_error"


def _extract_single_error(obj: Mapping[str, Any]) -> str | None:
    has_is_err = "is_error" in obj and not (obj["is_error"] is False or obj["is_error"] is None)
    has_err = any(not _is_absent_err(obj.get(k)) for k in ("error", "errors", "incomplete_details", "refusal"))
    ev_type = (normalize_optional_str(obj.get("type")) or "").lower()
    ev_sub = (normalize_optional_str(obj.get("subtype")) or "").lower()
    ev_status = (normalize_optional_str(obj.get("status")) or "").lower()
    has_kind = (
        ev_type == "error"
        or ev_type.endswith(_ERROR_TYPE_SUFFIXES)
        or ev_sub.startswith("error")
        or ev_sub in _ERROR_STATUSES
        or ev_status in _ERROR_STATUSES
    )
    return _extract_error_message(obj, ev_status) if (has_is_err or has_err or has_kind) else None


def _iter_protocol_containers(envelope: Mapping[str, Any]) -> list[tuple[str, bool, Mapping[str, Any]]]:
    """Collect nested response/turn/item dicts and response output-list items up to depth 4."""
    found: list[tuple[str, bool, Mapping[str, Any]]] = []
    stack: list[tuple[str, bool, Mapping[str, Any], int]] = [("", False, envelope, 0)]
    while stack:
        prefix, is_item, cur, depth = stack.pop()
        if depth >= 4:
            continue
        for key in ("response", "turn", "item"):
            sub = cur.get(key)
            if isinstance(sub, Mapping):
                lbl = f"{prefix}.{key}" if prefix else key
                found.append((lbl, key == "item", sub))
                stack.append((lbl, key == "item", sub, depth + 1))
        out = cur.get("output")
        if not is_item and isinstance(out, list):
            for idx, item in enumerate(out):
                if isinstance(item, Mapping):
                    lbl = f"{prefix}.output[{idx}]" if prefix else f"output[{idx}]"
                    found.append((lbl, True, item))
    return found


def extract_explicit_error(envelope: Mapping[str, Any]) -> str | None:
    """Return an error string if envelope or nested response/turn/item/output carries an error."""
    err = _extract_single_error(envelope)
    if err is not None:
        return err
    for _lbl, _is_item, sub in _iter_protocol_containers(envelope):
        sub_err = _extract_single_error(sub)
        if sub_err is not None:
            return sub_err
    return None


def _check_allowlisted_field(
    obj: Mapping[str, Any], label: str, key: str, allowed: frozenset[str], *, required: bool
) -> str | None:
    if key not in obj:
        return f"nonterminal_response: {label} missing terminal {key}" if required else None
    raw = obj[key]
    norm = normalize_optional_str(raw)
    if norm is None or norm.lower() not in allowed:
        return f"nonterminal_response: {label}.{key}={raw!r} is not terminal success"
    return None


def _check_nested_container(
    lbl: str,
    is_item: bool,
    sub: Mapping[str, Any],
    allowed_statuses: frozenset[str],
    allowed_subtypes: frozenset[str] | None,
) -> str | None:
    for field_name in ("status", "state"):
        f_err = _check_allowlisted_field(sub, lbl, field_name, allowed_statuses, required=False)
        if f_err is not None:
            return f_err
    if not is_item and allowed_subtypes is not None:
        s_err = _check_allowlisted_field(sub, lbl, "subtype", allowed_subtypes, required=False)
        if s_err is not None:
            return s_err
    if is_item and "type" in sub:
        itype = (normalize_optional_str(sub["type"]) or "").lower()
        if itype.endswith(_NONTERMINAL_ITEM_SUFFIXES):
            return f"nonterminal_response: {lbl}.type={sub['type']!r} is not terminal"
    return None


def check_terminal_response(
    envelope: Mapping[str, Any],
    *,
    allowed_statuses: frozenset[str] = TERMINAL_SUCCESS_STATUSES,
    allowed_types: frozenset[str] | None = None,
    allowed_subtypes: frozenset[str] | None = TERMINAL_SUCCESS_SUBTYPES,
    require_status: bool = False,
    require_type: bool = False,
    require_subtype: bool = False,
) -> str | None:
    """Verify envelope carries explicit terminal success with zero error or nonterminal fields."""
    err = extract_explicit_error(envelope)
    if err is not None:
        return err
    for found in (
        _check_allowlisted_field(envelope, "envelope", "status", allowed_statuses, required=require_status),
        _check_allowlisted_field(envelope, "envelope", "state", allowed_statuses, required=False),
        None
        if allowed_types is None
        else _check_allowlisted_field(envelope, "envelope", "type", allowed_types, required=require_type),
        None
        if allowed_subtypes is None
        else _check_allowlisted_field(envelope, "envelope", "subtype", allowed_subtypes, required=require_subtype),
    ):
        if found is not None:
            return found
    for lbl, is_item, sub in _iter_protocol_containers(envelope):
        n_err = _check_nested_container(lbl, is_item, sub, allowed_statuses, allowed_subtypes)
        if n_err is not None:
            return n_err
    return None
