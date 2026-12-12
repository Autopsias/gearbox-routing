#!/usr/bin/env python3
"""Subagent auto-compaction deferral, disjoint state storage, and fail-open rules."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sys
import time
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

from compact_store import kill_switch, ledger, live_root, now_ms, read_json, root, safe_id, write_json
from context_tokens import context_tokens_detail
from window_trust import MIN_HEADROOM, WINDOW_TRUST_MIN_FRACTION, _int_or_none, live_headroom

SUBAGENT_CEILING_FRACTION = 0.75
SUPPORTED_DIRECT_WINDOWS = (200_000, 1_000_000)
STALE_STATE_SECONDS = 7 * 24 * 3600

_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SUBAGENT_PATH_RE = re.compile(r"(?:^|[\\/])subagents[\\/]agent-[^\\/]+\.jsonl$")
_DIRECT_ANTHROPIC_URLS = ("https://api.anthropic.com", "https://api.anthropic.com/")
_GATEWAY_ENV_VARS = ("ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
_FALSY_ENV_VALUES = ("", "0", "false", "no", "off")


def _nonneg_int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def is_subagent_payload(payload):
    if not isinstance(payload, dict):
        return False
    if "agent_id" in payload:
        return True
    tp = payload.get("transcript_path")
    return isinstance(tp, str) and bool(_SUBAGENT_PATH_RE.search(os.path.normpath(tp)))


def valid_agent_id(agent_id):
    return isinstance(agent_id, str) and bool(_AGENT_ID_RE.match(agent_id)) and ".." not in agent_id


def subagent_transcript_path(transcript_path, agent_id):
    if not isinstance(transcript_path, str) or not transcript_path or not valid_agent_id(agent_id):
        return None
    expected_tail = os.path.join("subagents", "agent-%s.jsonl" % agent_id)
    normalized = os.path.normpath(transcript_path)
    if normalized.endswith(os.sep + expected_tail) or normalized == expected_tail:
        return transcript_path
    return os.path.join(os.path.splitext(transcript_path)[0], expected_tail)


def subagent_state_key(session_id, agent_id):
    raw = json.dumps([str(session_id or "unknown"), str(agent_id)]).encode("utf-8")
    return "%s_%s" % (safe_id(agent_id)[:24], hashlib.sha256(raw).hexdigest()[:32])


def subagents_root():
    return os.path.join(root(), "subagents")


def subagent_lock_path():
    return os.path.join(subagents_root(), "state.lock")


def subagent_policy_path(session_id, agent_id):
    return os.path.join(subagents_root(), "policy", subagent_state_key(session_id, agent_id) + ".json")


def subagent_pending_path(session_id, agent_id):
    return os.path.join(subagents_root(), "pending", subagent_state_key(session_id, agent_id) + ".json")


@contextlib.contextmanager
def state_lock(_target=None):
    """Serialize all subagent state ops on ONE stable lock file (never unlinked)."""
    if fcntl is None:
        yield
        return
    yielded = False
    try:
        path = subagent_lock_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yielded = True
            yield
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)
    except OSError:
        if yielded:
            raise
        yield


def _prune_stale_unlocked(max_age_seconds=STALE_STATE_SECONDS):
    cutoff = time.time() - max_age_seconds
    for bucket in ("policy", "pending"):
        directory = os.path.join(subagents_root(), bucket)
        with contextlib.suppress(OSError):
            for name in os.listdir(directory):
                if name.endswith(".json"):
                    path = os.path.join(directory, name)
                    with contextlib.suppress(OSError):
                        if os.path.getmtime(path) < cutoff:
                            os.unlink(path)


def prune_stale_subagent_state(max_age_seconds=STALE_STATE_SECONDS):
    with state_lock(subagents_root()):
        _prune_stale_unlocked(max_age_seconds=max_age_seconds)


def update_subagent_policy(session_id, agent_id, mutate):
    path = subagent_policy_path(session_id, agent_id)
    with state_lock(path):
        current = read_json(path)
        updated = mutate(current)
        if updated is None:
            return current
        write_json(path, updated)
        return updated


def record_subagent_effective_window(session_id, agent_id, ctx):
    path = subagent_policy_path(session_id, agent_id)
    with state_lock(path):
        _prune_stale_unlocked()
        policy = read_json(path) or {"type": "subagent", "agent_id": str(agent_id), "ceiling_fraction": SUBAGENT_CEILING_FRACTION, "updated_ms": now_ms()}
        if _nonneg_int(policy.get("effective_window")) is None and _nonneg_int(ctx) is not None:
            policy.update(effective_window=ctx, updated_ms=now_ms())
            write_json(path, policy)
    return policy, _nonneg_int((policy or {}).get("effective_window"))


def write_subagent_pending(session_id, agent_id, data):
    path = subagent_pending_path(session_id, agent_id)
    with state_lock(path):
        write_json(path, data)


def take_subagent_pending(session_id, agent_id):
    path = subagent_pending_path(session_id, agent_id)
    with state_lock(path):
        data = read_json(path)
        with contextlib.suppress(OSError):
            os.unlink(path)
    return data


def clear_subagent_pending(session_id, agent_id):
    path = subagent_pending_path(session_id, agent_id)
    with state_lock(path):
        try:
            os.unlink(path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
    return True


def clear_subagent_policy(session_id, agent_id):
    path = subagent_policy_path(session_id, agent_id)
    with state_lock(path), contextlib.suppress(OSError):
        os.unlink(path)


def subagent_kill_switch():
    if os.environ.get("GEARBOX_COMPACT_SUBAGENT") == "off":
        return "env"
    return "file" if os.path.exists(os.path.join(live_root(), "SUBAGENT_DISABLED")) else ""


def gateway_env_active():
    base_url = (os.environ.get("ANTHROPIC_BASE_URL") or "").strip()
    if base_url and base_url not in _DIRECT_ANTHROPIC_URLS:
        return True
    return any((os.environ.get(v) or "").strip().lower() not in _FALSY_ENV_VALUES for v in _GATEWAY_ENV_VARS)


def subagent_corroborated(observed_input_ctx, model_window):
    obs, win = _int_or_none(observed_input_ctx), _int_or_none(model_window)
    return False if obs is None or win is None else obs > WINDOW_TRUST_MIN_FRACTION * win


def subagent_ceiling(effective, model_window):
    eff, win = _int_or_none(effective), _int_or_none(model_window)
    if eff is None or win is None:
        return None, None
    window_headroom = win - eff
    return int(min(eff + SUBAGENT_CEILING_FRACTION * window_headroom, win - MIN_HEADROOM)), window_headroom


def subagent_verdict(trigger, ctx_estimated, observed_input_ctx, model_window, ceiling, window_origin="override", gateway_active=False):
    if trigger != "auto":
        return "allow", "trigger:%s" % trigger
    if gateway_active:
        return "allow", "gateway_window_unverified"
    ctx_i, obs_i, win_i = _nonneg_int(ctx_estimated), _nonneg_int(observed_input_ctx), _nonneg_int(model_window)
    headroom = live_headroom(ctx_i, win_i)
    if headroom is None or obs_i is None or ctx_i < obs_i:
        return "allow", "unreadable_context"
    if win_i not in SUPPORTED_DIRECT_WINDOWS:
        return "allow", "unsupported_model_window"
    if headroom < MIN_HEADROOM:
        return "allow", "no_headroom"
    if not subagent_corroborated(obs_i, win_i):
        return "allow", "window_uncorroborated"
    if _int_or_none(ceiling) is None or ctx_i >= ceiling:
        return "allow", "at_ceiling"
    return "block", "subagent_deferred"


def handle_pre_compact(payload):
    session, agent_id, agent_type = payload.get("session_id"), payload.get("agent_id"), payload.get("agent_type")
    trigger = str(payload.get("trigger") or "unknown")
    if kill_switch() or subagent_kill_switch():
        return 0
    sub_path = subagent_transcript_path(payload.get("transcript_path"), agent_id)
    ctx_est, obs_in, model_window, origin, ctx_source = context_tokens_detail(sub_path) if sub_path else (None, None, None, None, "measurement_unavailable:invalid_subagent_path")
    is_valid = valid_agent_id(agent_id)
    _, effective = record_subagent_effective_window(session, agent_id, ctx_est) if is_valid else (None, None)
    ceiling, window_headroom = subagent_ceiling(effective, model_window)
    decision, reason = subagent_verdict(trigger, ctx_est, obs_in, model_window, ceiling, window_origin=origin, gateway_active=gateway_env_active())
    if is_valid and decision == "block" and not clear_subagent_pending(session, agent_id):
        decision, reason = "allow", "pending_clear_failed"
    if is_valid and decision != "block":
        with contextlib.suppress(OSError):
            write_subagent_pending(session, agent_id, {"ctx": ctx_est})
    headroom = live_headroom(ctx_est, model_window)
    reason = ("unreadable_context:" + str(ctx_source)) if reason == "unreadable_context" else reason
    ledger(
        "pre-compact", session, reason, type="subagent", agent_id=agent_id, agent_type=agent_type, trigger=trigger,
        ctx=ctx_est, observed_input_ctx=obs_in, model_window=model_window, window_origin=origin,
        effective_window=effective, ceiling=ceiling, headroom=headroom, window_headroom=window_headroom, decision=decision, ctx_source=ctx_source,
    )
    if decision == "block":
        sys.stdout.write(json.dumps({"decision": "block", "reason": "subagent %s, ctx %s/%s" % (agent_id, ctx_est, ceiling)}, separators=(",", ":")))
    return 0
