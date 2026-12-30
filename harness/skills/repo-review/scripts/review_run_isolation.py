#!/usr/bin/env python3
"""review_run_isolation.py — process-isolated host reviewer execution for review_run.

Stdlib-only. Mixed or multi-model reviews never accept in-process Python
callbacks (HostSessionConfig) because two callables in the same interpreter can
share state via closures, defaults, keyword defaults, globals, function
attributes, weakrefs, or contextvars. Instead, a host reviewer selected in a
mixed or multi-model run must execute as a fresh isolated subprocess over a
read-only workspace with fixed runner-owned arguments and an allowlisted env.
"""
from __future__ import annotations

import os
import re
import stat
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import AbstractSet, Any

import review_clients as rc
import review_clients_exec as rce
import review_clients_types as rct
import review_io as rio
import review_models as rm
import review_packet_fs as rpf
import review_packet_types as rpt

RESERVED_LIVE_SESSION_IDS: frozenset[str] = frozenset({
    "coordinator",
    "current",
    "current_session",
    "current-session",
    "default",
    "host",
    "live",
})

_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}$")
_HOST_ENV_STRIP: tuple[str, ...] = (
    "CLAUDE_CODE_EFFORT_LEVEL",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
)


@dataclass(frozen=True)
class IsolatedHostSession:
    """Process-isolated launcher for a host reviewer in mixed/multi-model runs.

    Callers supply a distinct session_id and an executable path (or safe PATH
    name). No arbitrary arguments, environment overrides, or in-process
    callbacks are accepted.
    """

    session_id: str
    executable: str
    allow_explicit_path: bool = False


@dataclass(frozen=True)
class ResolvedIsolatedHost:
    """Validated process-isolated host session ready to spawn."""

    session_id: str
    executable_path: str


def _validate_session_id(
    session_id: Any,
    coordinator_session_id: str | None,
    used_session_ids: AbstractSet[str],
) -> tuple[str | None, str | None]:
    if not isinstance(session_id, str) or not session_id.strip():
        return None, (
            "isolated_host_session_required: IsolatedHostSession requires a non-empty session_id"
        )
    norm_id = session_id.strip()
    if not _SAFE_SESSION_ID_RE.match(norm_id):
        return None, (
            "isolated_host_session_required: session_id must match "
            "^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"
        )
    low = norm_id.lower()
    if low in RESERVED_LIVE_SESSION_IDS:
        return None, (
            f"isolated_host_session_required: session_id '{norm_id}' uses a reserved live-session name"
        )
    if coordinator_session_id is not None and low == coordinator_session_id.strip().lower():
        return None, (
            "isolated_host_session_required: isolated session_id matches coordinator_session_id"
        )
    if low in used_session_ids:
        return None, (
            f"isolated_host_session_required: isolated session_id '{norm_id}' was already used in this run"
        )
    return norm_id, None


def _resolve_host_executable(
    raw_exe: Any, allow_explicit_path: Any, target_root: Path
) -> tuple[str | None, str | None]:
    if not isinstance(raw_exe, str) or not raw_exe.strip():
        return None, "isolated_host_session_required: executable must be a non-empty string"
    if not isinstance(allow_explicit_path, bool):
        return None, "isolated_host_session_required: allow_explicit_path must be a bool"
    exe_path, exe_err = rpf.resolve_safe_executable(
        raw_exe, target_root=target_root, allow_explicit_path=allow_explicit_path
    )
    if exe_path is None:
        return None, f"isolated_host_session_required: {exe_err or 'executable_not_found'}"
    try:
        st = os.stat(exe_path)
    except OSError:
        return None, "isolated_host_session_required: executable_unreadable"
    if st.st_mode & stat.S_IWOTH:
        return None, "isolated_host_session_required: executable cannot be world-writable"
    return exe_path, None


def validate_isolated_host_session(
    isolated_host_session: Any,
    *,
    target_root: Path,
    model_id: str,
    coordinator_session_id: str | None = None,
    used_session_ids: AbstractSet[str] = frozenset(),
) -> tuple[ResolvedIsolatedHost | None, str | None]:
    """Validate that a mixed/multi-model host reviewer uses a safe isolated executable."""
    if not isinstance(isolated_host_session, IsolatedHostSession):
        return None, (
            "isolated_host_session_required: mixed/multi-model review forbids in-process "
            "HostSessionConfig callbacks; supply IsolatedHostSession(session_id, executable)"
        )
    norm_id, sid_err = _validate_session_id(
        isolated_host_session.session_id, coordinator_session_id, used_session_ids
    )
    if sid_err is not None or norm_id is None:
        return None, sid_err or "isolated_host_session_required: invalid session_id"
    if not isinstance(model_id, str) or not _SAFE_TOKEN_RE.match(model_id):
        return None, f"isolated_host_session_required: unsafe host model_id '{model_id}'"
    exe_path, exe_err = _resolve_host_executable(
        isolated_host_session.executable, isolated_host_session.allow_explicit_path, target_root
    )
    if exe_path is None:
        return None, exe_err or "isolated_host_session_required: executable_not_found"
    return ResolvedIsolatedHost(session_id=norm_id, executable_path=exe_path), None


def _decode_host_envelope(stdout_text: str) -> dict[str, Any] | None:
    if not stdout_text:
        return None
    try:
        parsed = rct.loads_strict_json(stdout_text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_observed_fields(
    envelope: dict[str, Any] | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    if envelope is None:
        return None, None, None, None
    obs_model, model_conflict = rct.resolve_observed_field(
        (envelope.get("model"), envelope.get("served_model"))
    )
    obs_level, level_conflict = rct.resolve_observed_field(
        (envelope.get("thinking_level"), envelope.get("effort"), envelope.get("reasoning_effort"))
    )
    return obs_model, model_conflict, obs_level, level_conflict


def _nonzero_host_output(
    returncode: int | None,
    envelope: dict[str, Any] | None,
    stdout_text: str,
    stderr_text: str,
    observed: tuple[str | None, str | None, str | None, str | None],
) -> rct.ParsedClientOutput:
    obs_model, model_conflict, obs_level, level_conflict = observed
    err_detail = (
        rct.extract_explicit_error(envelope) or rct.normalize_optional_str(envelope.get("message"))
        if envelope is not None
        else None
    )
    combined = " ".join(x for x in (err_detail, stderr_text, stdout_text[:400]) if x)
    return rct.ParsedClientOutput(
        None, obs_model, obs_level, None,
        err_detail or stderr_text or f"isolated host exited with code {returncode}",
        is_quota_error=rct.is_quota_error_text(combined),
        model_conflict=model_conflict,
        level_conflict=level_conflict,
    )


def _parse_isolated_host_output(outcome: rce.SubprocessOutcome) -> rct.ParsedClientOutput:
    """Parse a single JSON envelope from an isolated host reviewer subprocess."""
    stderr_text = outcome.stderr_bytes.decode("utf-8", errors="replace").strip()
    if outcome.stdout_truncated:
        return rct.ParsedClientOutput(
            None, None, None, None,
            "malformed_response: isolated host stdout exceeded output cap",
            is_malformed=True,
        )
    try:
        stdout_text = outcome.stdout_bytes.decode("utf-8").strip()
    except UnicodeDecodeError:
        return rct.ParsedClientOutput(
            None, None, None, None,
            "malformed_response: isolated host stdout is invalid UTF-8",
            is_malformed=True,
        )

    envelope = _decode_host_envelope(stdout_text)
    observed = _extract_observed_fields(envelope)
    if outcome.returncode != 0:
        return _nonzero_host_output(outcome.returncode, envelope, stdout_text, stderr_text, observed)
    if envelope is None:
        return rct.ParsedClientOutput(
            None, None, None, None,
            "malformed_response: isolated host stdout is not a JSON object",
            is_malformed=True,
        )
    obs_model, model_conflict, obs_level, level_conflict = observed
    cost_usd = rct.parse_optional_cost_usd(envelope.get("cost_usd"))
    explicit_err = rct.check_terminal_response(
        envelope,
        allowed_types=rct.TERMINAL_RESULT_TYPES,
        allowed_subtypes=rct.TERMINAL_SUCCESS_SUBTYPES,
        require_status=True,
    )
    if explicit_err is not None:
        return rct.ParsedClientOutput(
            None, obs_model, obs_level, cost_usd, explicit_err,
            is_quota_error=rct.is_quota_error_text(explicit_err),
            model_conflict=model_conflict,
            level_conflict=level_conflict,
        )
    valid_payload, val_err = rct.validate_review_payload(
        envelope.get("structured_output", envelope.get("result"))
    )
    if val_err is not None:
        return rct.ParsedClientOutput(
            None, obs_model, obs_level, cost_usd, val_err,
            is_malformed=True,
            model_conflict=model_conflict,
            level_conflict=level_conflict,
        )
    return rct.ParsedClientOutput(
        valid_payload, obs_model, obs_level, cost_usd, None,
        model_conflict=model_conflict,
        level_conflict=level_conflict,
    )


def run_isolated_host_subprocess(
    *,
    resolved: ResolvedIsolatedHost,
    entry: rm.ModelEntry,
    recipient: rpt.RecipientBinding,
    outbound_bytes: bytes,
    target_root: Path,
    timeout_seconds: float,
    max_output_bytes: int,
    cancel_event: threading.Event | None,
) -> rc.ClientReviewResult:
    """Spawn a fresh isolated host reviewer subprocess in a private read-only workspace."""
    ws = rce.IsolatedClientWorkspace(target_root, prefix="rr-host-")
    try:
        ws.prepare(outbound_bytes, rc.REVIEW_RESPONSE_SCHEMA)
        assert ws.input_ro_dir is not None and ws.schema_path is not None
        level = rct.normalize_optional_str(recipient.thinking_level)
        argv: tuple[str, ...] = (
            resolved.executable_path,
            "--isolated-session-id",
            resolved.session_id,
            "--model",
            entry.canonical_model_id,
            "--schema",
            str(ws.schema_path),
        )
        if level is not None:
            argv = (*argv, "--thinking-level", level)
        child_env = rio.safe_child_env(str(ws.input_ro_dir), target_root=target_root)
        for key in _HOST_ENV_STRIP:
            child_env.pop(key, None)
        accepted = tuple(dict.fromkeys((entry.canonical_model_id, *entry.aliases)))
        inv = rct.ClientInvocation(
            argv=argv,
            cwd=str(ws.input_ro_dir),
            env=child_env,
            stdin_bytes=outbound_bytes,
            requested_model=entry.canonical_model_id,
            requested_thinking_level=level,
            accepted_model_ids=accepted,
        )
        outcome = rce.run_bounded_subprocess(
            inv.argv,
            cwd=inv.cwd,
            env=inv.env,
            stdin_bytes=inv.stdin_bytes,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
            cancel_event=cancel_event,
        )
        parsed = (
            None
            if (outcome.cancelled or outcome.timed_out or outcome.spawn_error)
            else _parse_isolated_host_output(outcome)
        )
    finally:
        cleaned = ws.cleanup()
    return rc._result_from_subprocess(
        recipient, inv, outcome, parsed,
        cleaned=cleaned, bytes_sent=len(outbound_bytes), timeout_seconds=timeout_seconds,
    )


def dispatch_isolated_host(
    isolated_host_session: Any,
    *,
    entry: rm.ModelEntry,
    recipient: rpt.RecipientBinding,
    outbound_bytes: bytes,
    target_root: Path,
    coordinator_session_id: str | None,
    used_session_ids: set[str],
    timeout_seconds: float,
    max_output_bytes: int,
    cancel_event: threading.Event | None,
    perm_cleaned: bool,
) -> rc.ClientReviewResult:
    """Validate and run an isolated host subprocess for mixed/multi-model selections."""
    resolved, err = validate_isolated_host_session(
        isolated_host_session,
        target_root=target_root,
        model_id=entry.canonical_model_id,
        coordinator_session_id=coordinator_session_id,
        used_session_ids=used_session_ids,
    )
    if err is not None or resolved is None:
        return rc._refused_result(recipient, err or "isolated_host_session_required", temp_cleaned=perm_cleaned)
    used_session_ids.add(resolved.session_id.lower())
    return run_isolated_host_subprocess(
        resolved=resolved,
        entry=entry,
        recipient=recipient,
        outbound_bytes=outbound_bytes,
        target_root=target_root,
        timeout_seconds=timeout_seconds,
        max_output_bytes=max_output_bytes,
        cancel_event=cancel_event,
    )
