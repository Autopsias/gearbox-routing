#!/usr/bin/env python3
"""Stateless current-task evidence validation and canonical event deduplication (LEARN-01).

Split out of `scripts/improve_focus.py` to stay under the 500-LOC quality ratchet.
Standard-library only; performs no disk I/O, no subprocesses, and no model calls.
"""
from __future__ import annotations

import collections
import importlib.util
import json
import re
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

VERIFIED_COMPLETION_KINDS = frozenset({"push", "merge", "deploy", "release", "publish", "task_complete"})
VERIFIED_SUCCESS_STATUSES = frozenset({
    "completed", "complete", "succeeded", "success", "ok", "done",
    "passed", "merged", "pushed", "deployed", "published", "released", "recovered",
})
_DRY_RUN_STATUSES = frozenset({"dry_run", "dry-run", "dryrun", "simulated", "preview"})
_FAILED_STATUSES = frozenset({"failed", "error", "aborted", "cancelled", "canceled", "timeout", "timed_out"})
_COMMAND_KEYS = ("command", "cmd", "recovery_command", "verify_command")
_REWORK_EVIDENCE_KEYS = ("action", "kind", "reason", "step", "file", "command", "summary", "message", "text")
_EVENT_ID_KEY_ORDER = ("event_id", "id", "uid", "dedup_id", "occurrence_id", "tool_use_id", "tool_call_id", "call_id")
_EVENT_ID_KEYS = frozenset(_EVENT_ID_KEY_ORDER)
_TS_KEYS = frozenset({"ts", "timestamp", "at", "time", "occurred_at", "created_at"})
MAX_EVENTS, MAX_TEXT_LEN, MAX_COMMAND_SCAN = 200, 1000, 65536
REPEATED_FAILURE_THRESHOLD, REPEATED_REWORK_THRESHOLD = 2, 2

_HOOK_PATH = Path(__file__).resolve().parent.parent / "hooks" / "improve-nudge.py"
_FALLBACK_CORR = re.compile(
    r"(?i)(^\s*no\b[,.!]|\bwrong\b|i don'?t understand|what do you mean|not what i"
    r"|why did you|i told you|you said|that'?s not|didn'?t work"
    r"|still (broken|failing|wrong)|doesn'?t work|you missed|you forgot|don'?t do that|stop doing)"
)
_PATH_RE = re.compile(r"(?:~|\.)?(?:/[\w.@+-]+){2,}/?")
_NUM_HEX_RE = re.compile(r"\b[0-9a-f]{8,}\b|\d+")
_ISO_DT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$")
_HOOK_CACHE: list[Any] = []


def load_hook_module() -> Any:
    """Load hooks/improve-nudge.py once to share frozen pushback and fail-closed command analyzer."""
    if _HOOK_CACHE:
        return _HOOK_CACHE[0]
    mod: Any = None
    try:
        spec = importlib.util.spec_from_file_location("improve_nudge_shared", _HOOK_PATH)
        if spec is not None and spec.loader is not None:
            loaded = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(loaded)
            if callable(getattr(loaded, "_is_pushback", None)) and hasattr(loaded, "CORR") and callable(getattr(loaded, "analyze_command", None)):
                mod = loaded
    except Exception:  # noqa: BLE001 — fallback if hook file is unavailable
        pass
    _HOOK_CACHE.append(mod)
    return mod


def is_pushback(text: str) -> bool:
    if not isinstance(text, str) or not text:
        return False
    mod = load_hook_module()
    if mod is not None:
        return bool(mod._is_pushback(text))
    return len(text) <= 600 and not text.startswith("<") and bool(_FALLBACK_CORR.search(text.replace("’", "'")))


def normalize_failure(text: str, width: int = 160) -> str:
    """Normalize a failure message so path/id/number noise collapses to one key."""
    if not isinstance(text, str):
        return ""
    cleaned = text.strip()[:MAX_TEXT_LEN]
    if not cleaned:
        return ""
    cleaned = _NUM_HEX_RE.sub("N", _PATH_RE.sub("<path>", cleaned))
    return re.sub(r"\s+", " ", cleaned)[:width]


def is_dry_run_command(command: str) -> bool:
    if not isinstance(command, str) or not command.strip():
        return False
    mod = load_hook_module()
    return bool(mod.analyze_command(command, max_len=MAX_COMMAND_SCAN).dry_run) if mod is not None else False


def is_help_command(command: str) -> bool:
    if not isinstance(command, str) or not command.strip():
        return False
    mod = load_hook_module()
    return bool(mod.analyze_command(command, max_len=MAX_COMMAND_SCAN).help_cmd) if mod is not None else False


def _is_truthy_flag(val: Any) -> bool:
    return val is True or (isinstance(val, str) and val.strip().lower() in {"1", "true", "yes"})


def coerce_command_str(command: Any) -> tuple[str | None, bool]:
    """Normalize string or argv-list command -> `(cmd_str_or_none, invalid_shape)`."""
    if command is None:
        return None, False
    if isinstance(command, str):
        return (command if command.strip() else None), False
    if isinstance(command, list):
        if not command:
            return None, False
        if all(isinstance(x, str) for x in command):
            return shlex.join(command), False
        return None, True
    return None, True


def command_rejection_reason(command: Any, *, strict: bool = True) -> str | None:
    cmd_str, invalid = coerce_command_str(command)
    if invalid:
        return "unverified_intent" if strict else None
    if cmd_str is None:
        return None
    if len(cmd_str) > MAX_COMMAND_SCAN or (mod := load_hook_module()) is None:
        return "unverified_intent" if strict else None
    analysis = mod.analyze_command(cmd_str, max_len=MAX_COMMAND_SCAN)
    if analysis.dry_run:
        return "dry_run"
    if analysis.help_cmd:
        return "help_command"
    if strict and analysis.opaque:
        return "unverified_intent"
    return None


def record_non_genuine_reason(record: Mapping[str, Any] | None, *, check_command: bool = True) -> str | None:
    if not isinstance(record, Mapping):
        return None
    if _is_truthy_flag(record.get("synthetic")):
        return "synthetic"
    st = str(record.get("status")).strip().lower() if record.get("status") is not None else ""
    if _is_truthy_flag(record.get("dry_run")) or st in _DRY_RUN_STATUSES:
        return "dry_run"
    if _is_truthy_flag(record.get("is_help")) or st == "help":
        return "help_command"
    if not check_command:
        return None
    for key in _COMMAND_KEYS:
        if key in record and (reason := command_rejection_reason(record.get(key), strict=True)):
            return reason
    cmds = record.get("commands")
    if isinstance(cmds, list):
        for item in cmds[:MAX_EVENTS]:
            if reason := command_rejection_reason(item, strict=True):
                return reason
    return None


def status_reason(status: Any) -> str | None:
    if status is None:
        return None
    st = str(status).strip().lower()
    if st in _DRY_RUN_STATUSES:
        return "dry_run"
    if st in _FAILED_STATUSES:
        return "failed_command"
    return None if st in VERIFIED_SUCCESS_STATUSES else "unverified_intent"


def verify_completion_evidence(completion: Any, command: Any = "", *, task: Mapping[str, Any] | None = None) -> tuple[bool, str]:
    """Verify actual completion evidence at the consuming host. Command text is intent only."""
    if not isinstance(completion, dict):
        if reason := (record_non_genuine_reason(task) or command_rejection_reason(command, strict=True)):
            return False, reason
        cmd_str, _ = coerce_command_str(command)
        return False, "unverified_intent" if cmd_str else "no_evidence"
    if reason := (record_non_genuine_reason(completion) or record_non_genuine_reason(task) or command_rejection_reason(command, strict=True)):
        return False, reason
    if st_reason := status_reason(completion.get("status")):
        return False, st_reason
    exit_code = completion.get("exit_code")
    if exit_code is not None and (type(exit_code) is not int or exit_code != 0):
        return False, "failed_command"
    has_kind, kind = ("kind" in completion and completion.get("kind") is not None), completion.get("kind")
    if has_kind and (not isinstance(kind, str) or kind not in VERIFIED_COMPLETION_KINDS):
        return False, "unverified_intent"
    if completion.get("verified") is not True or (exit_code != 0 and not has_kind):
        return False, "unverified_intent"
    return True, "verified"


def _event_identity(item: Mapping[str, Any]) -> str | None:
    for key in _EVENT_ID_KEY_ORDER:
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if type(val) is int:
            return str(val)
    return None


def _canonicalize_val(val: Any, *, as_ts: bool = False) -> Any:
    if val is None or type(val) is bool or type(val) is int:
        return val
    if isinstance(val, float):
        return "NaN" if val != val else (int(val) if val.is_integer() else round(val, 6))
    if isinstance(val, str):
        s = val.strip()
        if _ISO_DT_RE.match(s):
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                if dt.tzinfo:
                    if as_ts:
                        ep = dt.timestamp()
                        return int(ep) if ep.is_integer() else round(ep, 6)
                    return dt.astimezone(timezone.utc).isoformat()
                return dt.isoformat()
            except ValueError:
                pass
        return s
    if isinstance(val, (list, tuple)):
        return [_canonicalize_val(x) for x in val]
    if isinstance(val, Mapping):
        return {str(k): cv for k, v in sorted(val.items(), key=lambda kv: str(kv[0])) if (cv := _canonicalize_val(v)) not in (None, "")}
    return str(val)


def _canonical_event_body(item: Any, *, primary_aliases: tuple[str, ...] = ()) -> str:
    if isinstance(item, str):
        key = primary_aliases[0] if primary_aliases else "_text"
        return json.dumps({key: _canonicalize_val(item)}, sort_keys=True, separators=(",", ":"))
    d: dict[str, Any] = {}
    primary = primary_aliases[0] if primary_aliases else ""
    has_primary = bool(primary) and _canonicalize_val(item.get(primary)) not in (None, "")
    for k, v in item.items():
        if k in _EVENT_ID_KEYS:
            continue
        is_ts = k in _TS_KEYS
        cv = _canonicalize_val(v, as_ts=is_ts)
        if cv is None or cv == "":
            continue
        if is_ts:
            if "_ts" not in d:
                d["_ts"] = cv
            elif d["_ts"] != cv:
                d[str(k)] = cv
        elif primary_aliases and k in primary_aliases:
            if k == primary or not has_primary:
                d[primary] = cv
            elif d.get(primary) != cv:
                d[str(k)] = cv
        else:
            d[str(k)] = cv
    return json.dumps(d, sort_keys=True, separators=(",", ":"))


class EventDedup:
    """Deduplicate event occurrences by explicit ID and canonical content body."""

    def __init__(self) -> None:
        self.seen_ids: set[str] = set()
        self.seen_all_bodies: set[str] = set()
        self.seen_unided_bodies: set[str] = set()

    def accept(self, item: Any, *, primary_aliases: tuple[str, ...] = ()) -> bool:
        ev_id = _event_identity(item) if isinstance(item, Mapping) else None
        body = _canonical_event_body(item, primary_aliases=primary_aliases)
        if ev_id is not None:
            if ev_id in self.seen_ids or body in self.seen_unided_bodies:
                return False
            self.seen_ids.add(ev_id)
            self.seen_all_bodies.add(body)
            return True
        if body in self.seen_all_bodies:
            return False
        self.seen_unided_bodies.add(body)
        self.seen_all_bodies.add(body)
        return True


def find_explicit_correction(evidence: Mapping[str, Any]) -> dict[str, Any] | None:
    if record_non_genuine_reason(evidence, check_command=False) is not None:
        return None
    raw = evidence.get("corrections")
    if not isinstance(raw, list):
        return None
    for item in raw[:MAX_EVENTS]:
        text = item if isinstance(item, str) else (item.get("text") if isinstance(item, dict) and record_non_genuine_reason(item) is None else None)
        if isinstance(text, str) and is_pushback(text):
            return {"matched_text": text[:160]}
    return None


def find_successful_recovery(evidence: Mapping[str, Any]) -> dict[str, Any] | None:
    if record_non_genuine_reason(evidence) is not None:
        return None
    raw = evidence.get("recoveries")
    if not isinstance(raw, list):
        return None
    for item in raw[:MAX_EVENTS]:
        if not isinstance(item, dict) or record_non_genuine_reason(item) is not None or status_reason(item.get("status")) is not None:
            continue
        ec = item.get("exit_code")
        if ec is not None and (type(ec) is not int or ec != 0):
            continue
        if item.get("verified") is True and item.get("recovered") is True:
            return {"failure_key": normalize_failure(str(item.get("failure") or "")) or "recovered"}
    return None


def find_repeated_failure(evidence: Mapping[str, Any]) -> dict[str, Any] | None:
    if record_non_genuine_reason(evidence) is not None:
        return None
    raw = evidence.get("failures")
    if not isinstance(raw, list):
        return None
    counts: collections.Counter[str] = collections.Counter()
    dedup = EventDedup()
    for item in raw[:MAX_EVENTS]:
        if isinstance(item, str):
            if command_rejection_reason(item, strict=False) is not None:
                continue
            key = normalize_failure(item)
        elif isinstance(item, dict) and record_non_genuine_reason(item) is None:
            key = normalize_failure(str(item.get("message") or item.get("text") or ""))
        else:
            continue
        if key and dedup.accept(item, primary_aliases=("message", "text")):
            counts[key] += 1
    if counts and (top := counts.most_common(1)[0])[1] >= REPEATED_FAILURE_THRESHOLD:
        return {"failure_key": top[0], "count": top[1]}
    return None


def is_valid_rework_event(event: Any) -> bool:
    if isinstance(event, str):
        return bool(event.strip()) and command_rejection_reason(event, strict=False) is None
    if not isinstance(event, dict) or record_non_genuine_reason(event) is not None:
        return False
    status = event.get("status")
    if status is not None and str(status).strip().lower() in {"dry_run", "dry-run", "pending", "skipped", "ignored"}:
        return False
    return any(isinstance(event.get(k), str) and bool(event[k].strip()) for k in _REWORK_EVIDENCE_KEYS)


def find_repeated_rework(evidence: Mapping[str, Any]) -> dict[str, Any] | None:
    if record_non_genuine_reason(evidence) is not None:
        return None
    if "rework_events" in evidence and evidence.get("rework_events") is not None:
        events = evidence.get("rework_events")
        if not isinstance(events, list):
            return None
        dedup, count = EventDedup(), 0
        for event in events[:MAX_EVENTS]:
            if is_valid_rework_event(event) and dedup.accept(event, primary_aliases=("action", "summary", "message", "text")):
                count += 1
        return {"rework_count": count} if count >= REPEATED_REWORK_THRESHOLD else None
    rc = evidence.get("rework_count")
    return {"rework_count": rc} if type(rc) is int and rc >= REPEATED_REWORK_THRESHOLD else None
