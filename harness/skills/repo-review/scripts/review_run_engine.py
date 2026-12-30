#!/usr/bin/env python3
"""review_run_engine.py — per-recipient dispatch, live rechecks, and stop engine for review_run.

Stdlib-only. Keeps pre-launch validation, single-reviewer dispatch, fail-closed
exception and interrupt handling, and post-response stop checks cleanly
separated from the review_run.py public entry point and CLI.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import review_cli_discovery as rcd
import review_clients as rc
import review_clients_types as rct
import review_models as rm
import review_packet as rp
import review_packet_policy as rpp
import review_packet_types as rpt
import review_run_isolation as rri
import review_run_types as rrt
import review_selection as rs


@dataclass(frozen=True)
class DispatchEnv:
    selection: rs.SelectionOutcome
    packet: rpt.EvidencePacket
    catalog: rm.ModelCatalog | None
    policy: rpp.TrustedPolicy | None
    catalog_provider: Callable[[], rm.ModelCatalog] | None
    policy_provider: Callable[[], rpp.TrustedPolicy | None] | None
    current_only: bool
    target_root: Path
    executables: rc.ClientExecutables
    glm_profile: rcd.GlmProfile | None
    claude_config_dir: Path | str | None
    codex_home: Path | str | None
    host_session: rc.HostSessionConfig | None
    isolated_host_session: Any
    coordinator_session_id: str | None
    timeout_seconds: float
    max_output_bytes: int
    cancel_event: threading.Event | None
    parent_env: Mapping[str, str] | None


@dataclass(frozen=True)
class PreparedDispatch:
    outbound_bytes: bytes
    entry: rm.ModelEntry
    perm_cleaned: bool
    host_cfg: rc.HostSessionConfig | None
    isolated_host: rri.ResolvedIsolatedHost | None


def prepare_recipient_dispatch(
    packet: rpt.EvidencePacket,
    recipient: rpt.RecipientBinding,
    live_catalog: rm.ModelCatalog,
    live_policy: rpp.TrustedPolicy | None,
    *,
    current_only: bool,
) -> tuple[bytes | None, rm.ModelEntry | None, str | None, bool, bool]:
    """Recheck destination permissions and exact live catalog entry before one call."""
    if current_only and live_policy is None:
        outbound_bytes: bytes | None = rp.serialize_packet_for_reviewer(packet, recipient)
        perm_err: str | None = None
        perm_cleaned = True
    elif live_policy is None:
        return None, None, "unknown_policy: trusted policy required for external review", True, False
    else:
        # _recheck_recipient_permissions calls verify_policy_provenance (O_NOFOLLOW + SHA-256).
        outbound_bytes, perm_err, perm_cleaned = rc._recheck_recipient_permissions(
            packet, recipient, live_policy
        )
    if perm_err is not None or outbound_bytes is None:
        reason = perm_err or "permission_denied"
        return None, None, reason, perm_cleaned, reason.startswith("changed_evidence:")

    entry, lookup_err = rct.lookup_exact_catalog_entry(live_catalog, recipient)
    if entry is None:
        reason = lookup_err or f"unlisted_model: {recipient.destination_provider}/{recipient.canonical_model_id}"
        return None, None, reason, perm_cleaned, False

    elig_err = rct.validate_level_eligibility(entry, recipient.thinking_level, recipient)
    if elig_err is not None:
        return None, None, elig_err, perm_cleaned, False

    return outbound_bytes, entry, None, perm_cleaned, False


def _resolve_host_dispatch(
    env: DispatchEnv,
    state: rrt.RunState,
    recipient: rpt.RecipientBinding,
    entry: rm.ModelEntry,
) -> tuple[rc.HostSessionConfig | None, rri.ResolvedIsolatedHost | None, str | None]:
    """Validate host session contract (process-isolated IsolatedHostSession for mixed runs)."""
    if not rrt.is_host_recipient(recipient):
        return None, None, None
    if env.current_only:
        return env.host_session, None, None
    resolved, err = rri.validate_isolated_host_session(
        env.isolated_host_session,
        target_root=env.target_root,
        model_id=entry.canonical_model_id,
        coordinator_session_id=env.coordinator_session_id,
        used_session_ids=state.used_isolated_session_ids,
    )
    return None, resolved, err


def _invoke_single_reviewer(
    env: DispatchEnv,
    recipient: rpt.RecipientBinding,
    prepared: PreparedDispatch,
) -> tuple[rc.ClientReviewResult, str, bool]:
    """Dispatch exactly one pre-validated reviewer."""
    if rrt.is_host_recipient(recipient):
        if env.current_only:
            res = rc._run_host_session(
                env.selection, prepared.entry, recipient, prepared.outbound_bytes, prepared.host_cfg,
                timeout_seconds=env.timeout_seconds, cancel_event=env.cancel_event,
            )
            return res, rrt.ISOLATION_CURRENT_HOST, not res.worker_stopped
        assert prepared.isolated_host is not None
        res = rri.run_isolated_host_subprocess(
            resolved=prepared.isolated_host, entry=prepared.entry, recipient=recipient,
            outbound_bytes=prepared.outbound_bytes, target_root=env.target_root,
            timeout_seconds=env.timeout_seconds, max_output_bytes=env.max_output_bytes,
            cancel_event=env.cancel_event,
        )
        return res, rrt.ISOLATION_FRESH_SESSION, not res.worker_stopped

    res = rc._run_external_client(
        entry=prepared.entry, recipient=recipient, outbound_bytes=prepared.outbound_bytes,
        target_root=env.target_root, executables=env.executables, glm_profile=env.glm_profile,
        claude_config_dir=env.claude_config_dir, codex_home=env.codex_home,
        timeout_seconds=env.timeout_seconds, max_output_bytes=env.max_output_bytes,
        cancel_event=env.cancel_event, parent_env=env.parent_env,
    )
    return res, rrt.ISOLATION_FRESH_SESSION, not res.worker_stopped


def _is_cancelled(env: DispatchEnv) -> bool:
    return env.cancel_event is not None and env.cancel_event.is_set()


def _load_live_inputs(
    env: DispatchEnv,
) -> tuple[rm.ModelCatalog | None, rpp.TrustedPolicy | None, str | None]:
    try:
        live_catalog = env.catalog_provider() if env.catalog_provider is not None else env.catalog
        live_policy = env.policy_provider() if env.policy_provider is not None else env.policy
    except Exception as exc:  # noqa: BLE001 — record live provider error without dropping earlier results
        return None, None, f"provider_error: {type(exc).__name__}: {exc}"
    if not isinstance(live_catalog, rm.ModelCatalog):
        return None, None, "provider_error: live catalog missing or invalid"
    if live_policy is not None and not isinstance(live_policy, rpp.TrustedPolicy):
        return None, None, "provider_error: live policy invalid"
    return live_catalog, live_policy, None


def _safe_verify_snapshot(
    packet: rpt.EvidencePacket, cancel_event: threading.Event | None = None
) -> rpt.IntegrityCheckResult:
    try:
        return rp.verify_packet_integrity(packet)
    except KeyboardInterrupt as exc:
        if cancel_event is not None:
            cancel_event.set()
        return rpt.IntegrityCheckResult(False, f"snapshot_check_error: {type(exc).__name__}: interrupted")
    except Exception as exc:  # noqa: BLE001 — fail closed when snapshot validation fails
        return rpt.IntegrityCheckResult(False, f"snapshot_check_error: {type(exc).__name__}: {exc}")


def _stop_on_cancel(env: DispatchEnv, state: rrt.RunState, idx: int) -> None:
    rrt.stop_remaining(
        state, env.packet.recipients[idx:], env.packet,
        stopped_reason="cancelled", status=rc.STATUS_CANCELLED, reason="cancelled",
    )


def _check_pre_snapshot(env: DispatchEnv, state: rrt.RunState, idx: int, recipient: rpt.RecipientBinding) -> bool:
    try:
        pre_integrity = rp.verify_packet_integrity(env.packet)
    except Exception as exc:  # noqa: BLE001 — fail closed when pre-call snapshot validation raises
        pre_integrity = rpt.IntegrityCheckResult(False, f"snapshot_check_error: {type(exc).__name__}: {exc}")
    if pre_integrity.ok:
        return True
    rrt.abort_stale(
        state, env.packet.recipients[idx:], env.packet,
        stage=f"before_call:{recipient.position}", reason=pre_integrity.reason,
    )
    return False


def _cancel_prepared_recipient(
    env: DispatchEnv, state: rrt.RunState, idx: int, recipient: rpt.RecipientBinding, perm_cleaned: bool
) -> None:
    rec, miss = rrt.make_unstarted_record(
        recipient, env.packet, status=rc.STATUS_CANCELLED, reason="cancelled",
        pre_snapshot_ok=True, temp_cleaned=perm_cleaned,
    )
    state.records.append(rec)
    state.missing.append(miss)
    state.transcript.append(
        f"[{rrt.utc_now_iso()}] pos={recipient.position} "
        f"{recipient.destination_provider}/{recipient.canonical_model_id} skipped status=cancelled reason=cancelled"
    )
    _stop_on_cancel(env, state, idx + 1)


def _prepare_and_validate(
    env: DispatchEnv,
    state: rrt.RunState,
    idx: int,
    recipient: rpt.RecipientBinding,
    live_catalog: rm.ModelCatalog,
    live_policy: rpp.TrustedPolicy | None,
) -> tuple[str, PreparedDispatch | None]:
    packet = env.packet
    try:
        outbound_bytes, entry, prep_err, perm_cleaned, is_stale_err = prepare_recipient_dispatch(
            packet, recipient, live_catalog, live_policy, current_only=env.current_only
        )
    except Exception as exc:  # noqa: BLE001 — keep earlier results on unexpected precheck exception
        rrt.record_refused(state, recipient, packet, f"precheck_error: {type(exc).__name__}: {exc}")
        return "skip", None
    if prep_err is not None or outbound_bytes is None or entry is None:
        reason = prep_err or "permission_denied"
        if is_stale_err:
            rrt.abort_stale(
                state, packet.recipients[idx:], packet,
                stage=f"before_call:{recipient.position}", reason=reason,
            )
            return "stop", None
        rrt.record_refused(state, recipient, packet, reason, temp_cleaned=perm_cleaned)
        return "skip", None

    host_cfg, isolated_host, iso_err = _resolve_host_dispatch(env, state, recipient, entry)
    if iso_err is not None:
        rrt.record_refused(state, recipient, packet, iso_err, temp_cleaned=perm_cleaned)
        return "skip", None

    if _is_cancelled(env):
        _cancel_prepared_recipient(env, state, idx, recipient, perm_cleaned)
        return "stop", None

    return "run", PreparedDispatch(outbound_bytes, entry, perm_cleaned, host_cfg, isolated_host)


def precheck_recipient(
    env: DispatchEnv,
    state: rrt.RunState,
    idx: int,
    recipient: rpt.RecipientBinding,
) -> tuple[str, PreparedDispatch | None]:
    """Run cancel, snapshot, worker-stop, destination, catalog, and isolation checks pre-launch."""
    if _is_cancelled(env):
        _stop_on_cancel(env, state, idx)
        return "stop", None
    if not _check_pre_snapshot(env, state, idx, recipient):
        return "stop", None
    if state.worker_unstopped:
        rrt.stop_remaining(
            state, env.packet.recipients[idx:], env.packet,
            stopped_reason="worker_stop_unconfirmed", status=rc.STATUS_REFUSED,
            reason="worker_stop_unconfirmed: prior reviewer worker did not confirm stop",
        )
        return "stop", None
    live_catalog, live_policy, load_err = _load_live_inputs(env)
    if load_err is not None or live_catalog is None:
        rrt.record_refused(state, recipient, env.packet, load_err or "provider_error: catalog missing")
        return "skip", None
    return _prepare_and_validate(env, state, idx, recipient, live_catalog, live_policy)


def record_interrupt_stop(
    state: rrt.RunState,
    recipients: Sequence[rpt.RecipientBinding],
    idx: int,
    packet: rpt.EvidencePacket,
) -> None:
    """Idempotently record every unrecorded recipient as cancelled after KeyboardInterrupt."""
    recorded_positions = {r.position for r in state.records}
    missing_positions = {m.position for m in state.missing}
    for cur in recipients[idx:]:
        if cur.position in recorded_positions and cur.position not in missing_positions:
            rec = next(r for r in state.records if r.position == cur.position)
            if rec.result.status != rc.STATUS_COMPLETED:
                state.missing.append(
                    rrt.MissingReview(
                        cur.position, cur.destination_provider, cur.canonical_model_id,
                        cur.display_name, cur.client, rec.result.status,
                        rec.result.error or rec.result.status,
                    )
                )
    remaining = [r for r in recipients[idx:] if r.position not in recorded_positions]
    rrt.stop_remaining(
        state, remaining, packet, stopped_reason="cancelled",
        status=rc.STATUS_CANCELLED, reason="cancelled: interrupted", pre_snapshot_ok=False,
    )


def postcheck_recipient(
    env: DispatchEnv,
    state: rrt.RunState,
    idx: int,
    recipient: rpt.RecipientBinding,
    res: rc.ClientReviewResult,
    post_integrity: rpt.IntegrityCheckResult,
) -> bool:
    """Evaluate post-response snapshot and stop conditions. Return True to continue."""
    packet = env.packet
    if res.status != rc.STATUS_COMPLETED:
        state.missing.append(
            rrt.MissingReview(
                recipient.position, recipient.destination_provider, recipient.canonical_model_id,
                recipient.display_name, recipient.client, res.status, res.error or res.status,
            )
        )
    if not res.worker_stopped:
        state.worker_unstopped = True

    if not post_integrity.ok:
        rrt.abort_stale(
            state, packet.recipients[idx + 1 :], packet,
            stage=f"after_response:{recipient.position}", reason=post_integrity.reason,
        )
        return False

    if res.status == rc.STATUS_CANCELLED or _is_cancelled(env):
        _stop_on_cancel(env, state, idx + 1)
        return False

    if res.status == rc.STATUS_QUOTA_REFUSED:
        rrt.stop_remaining(
            state, packet.recipients[idx + 1 :], packet,
            stopped_reason="quota_exhausted", status=rc.STATUS_REFUSED,
            reason="stopped_limit: quota exhausted by earlier reviewer",
        )
        return False

    if state.worker_unstopped:
        is_dispatch_exc = bool(res.error and "dispatch_exception:" in res.error)
        stop_code = "worker_stop_unconfirmed" if is_dispatch_exc else "host_worker_still_running"
        stop_msg = (
            "worker_stop_unconfirmed: prior reviewer raised during dispatch; worker stop unconfirmed"
            if is_dispatch_exc
            else "host_worker_still_running: prior reviewer worker did not stop"
        )
        rrt.stop_remaining(
            state, packet.recipients[idx + 1 :], packet,
            stopped_reason=stop_code, status=rc.STATUS_REFUSED, reason=stop_msg,
        )
        return False

    return True


def _default_isolation_mode(env: DispatchEnv, recipient: rpt.RecipientBinding) -> str:
    if env.current_only and rrt.is_host_recipient(recipient):
        return rrt.ISOLATION_CURRENT_HOST
    return rrt.ISOLATION_FRESH_SESSION


def step_recipient(
    env: DispatchEnv,
    state: rrt.RunState,
    idx: int,
    recipient: rpt.RecipientBinding,
) -> bool:
    """Process one recipient. Return False to stop the queue, True to continue."""
    action, prepared = precheck_recipient(env, state, idx, recipient)
    if action != "run":
        return action == "skip"
    assert prepared is not None

    if prepared.isolated_host is not None:
        state.used_isolated_session_ids.add(prepared.isolated_host.session_id.lower())

    packet = env.packet
    started_at = rrt.utc_now_iso()
    started_mono = time.monotonic()
    state.active_count += 1
    state.max_concurrent = max(state.max_concurrent, state.active_count)
    state.transcript.append(
        f"[{started_at}] START pos={recipient.position} "
        f"{recipient.destination_provider}/{recipient.canonical_model_id} "
        f"active={state.active_count} packet={packet.packet_digest[:12]}"
    )
    try:
        res, iso_mode, unstopped = _invoke_single_reviewer(env, recipient, prepared)
        if unstopped:
            state.worker_unstopped = True
    except KeyboardInterrupt:
        if env.cancel_event is not None:
            env.cancel_event.set()
        state.worker_unstopped = True
        iso_mode = _default_isolation_mode(env, recipient)
        res = rrt.make_unconfirmed_stop_result(
            recipient, status=rc.STATUS_CANCELLED,
            error="interrupted: KeyboardInterrupt (worker_stop_unconfirmed)",
            duration_seconds=time.monotonic() - started_mono,
        )
    except Exception as exc:  # noqa: BLE001 — fail closed on dispatch exception and preserve earlier results
        state.worker_unstopped = True
        iso_mode = _default_isolation_mode(env, recipient)
        res = rrt.make_unconfirmed_stop_result(
            recipient, status=rc.STATUS_FAILED,
            error=f"dispatch_exception: {type(exc).__name__}: {exc} (worker_stop_unconfirmed)",
            duration_seconds=time.monotonic() - started_mono,
        )
    finally:
        state.active_count -= 1
        finished_mono = time.monotonic()
        finished_at = rrt.utc_now_iso()

    if not prepared.perm_cleaned and res.temp_cleaned:
        res = replace(res, temp_cleaned=False)

    post_integrity = _safe_verify_snapshot(packet, env.cancel_event)
    state.records.append(
        rrt.ReviewerRunRecord(
            recipient.position, recipient.destination_provider, recipient.canonical_model_id,
            recipient.display_name, recipient.client, iso_mode,
            started_at, finished_at, started_mono, finished_mono,
            packet.packet_digest, packet.revision.snapshot_digest,
            True, post_integrity.ok, res,
        )
    )
    state.transcript.append(
        f"[{finished_at}] END pos={recipient.position} "
        f"{recipient.destination_provider}/{recipient.canonical_model_id} "
        f"status={res.status} post_snapshot_ok={post_integrity.ok} active={state.active_count}"
    )
    return postcheck_recipient(env, state, idx, recipient, res, post_integrity)
