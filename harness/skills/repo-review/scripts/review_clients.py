#!/usr/bin/env python3
"""review_clients.py — unified, isolated reviewer client runner for /repo-review.

Stdlib-only. Triggers only from a confirmed SelectionOutcome and a verified
EvidencePacket, rechecks integrity and destination permissions before every
send, dispatches consecutively to Codex, Claude/GLM, Antigravity, or the active
host session with strict read-only isolation, validates structured responses,
and distinguishes requested settings from provider-confirmed settings.
"""
from __future__ import annotations

import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_cli_discovery as rcd  # noqa: E402
import review_clients_agy as rca  # noqa: E402
import review_clients_claude as rccl  # noqa: E402
import review_clients_codex as rcco  # noqa: E402
import review_clients_failure as rcf_  # noqa: E402
import review_clients_exec as rce  # noqa: E402
import review_clients_types as rct  # noqa: E402
import review_models as rm  # noqa: E402
import review_packet as rp  # noqa: E402
import review_packet_fs as rpf  # noqa: E402
import review_packet_policy as rpp  # noqa: E402
import review_packet_types as rpt  # noqa: E402
import review_selection as rs  # noqa: E402

STATUS_COMPLETED = rct.STATUS_COMPLETED
STATUS_REFUSED = rct.STATUS_REFUSED
STATUS_MISMATCH = rct.STATUS_MISMATCH
STATUS_MALFORMED = rct.STATUS_MALFORMED
STATUS_TIMEOUT = rct.STATUS_TIMEOUT
STATUS_QUOTA_REFUSED = rct.STATUS_QUOTA_REFUSED
STATUS_CANCELLED = rct.STATUS_CANCELLED
STATUS_FAILED = rct.STATUS_FAILED

CONFIRM_CONFIRMED = rct.CONFIRM_CONFIRMED
CONFIRM_MISMATCH = rct.CONFIRM_MISMATCH
CONFIRM_UNKNOWN = rct.CONFIRM_UNKNOWN

REVIEW_RESPONSE_SCHEMA = rct.REVIEW_RESPONSE_SCHEMA
STATIC_REVIEW_PROMPT = rct.STATIC_REVIEW_PROMPT

ClientExecutables = rct.ClientExecutables
HostSessionConfig = rct.HostSessionConfig
ClientInvocation = rct.ClientInvocation
ParsedClientOutput = rct.ParsedClientOutput
ClientReviewResult = rct.ClientReviewResult
ClientRunReport = rct.ClientRunReport


def _refused_result(
    recipient: rpt.RecipientBinding, reason: str, *, temp_cleaned: bool = True
) -> ClientReviewResult:
    return ClientReviewResult(
        recipient.position, recipient.destination_provider, recipient.client,
        recipient.canonical_model_id, recipient.thinking_level, None, None,
        CONFIRM_UNKNOWN, CONFIRM_UNKNOWN, STATUS_REFUSED, False, temp_cleaned, 0, error=reason,
    )


def _validate_selection_packet_binding(
    selection: rs.SelectionOutcome,
    packet: rpt.EvidencePacket,
) -> str | None:
    if not selection.confirmed or not selection.reviewers:
        return "unconfirmed_selection: approved SelectionOutcome with reviewers required"
    if packet.selection_mode != selection.mode:
        return f"selection_packet_mismatch: packet mode={packet.selection_mode} != selection mode={selection.mode}"
    if packet.shared_thinking_level != selection.shared_thinking_level:
        return f"selection_packet_mismatch: packet level={packet.shared_thinking_level} != selection level={selection.shared_thinking_level}"
    if len(packet.recipients) != len(selection.reviewers):
        return "selection_packet_mismatch: recipient count differs from approved selection"
    for rec, rev in zip(packet.recipients, selection.reviewers):
        rec_tuple = (
            rec.position, rec.destination_provider, rec.canonical_model_id,
            rec.client, rec.account_boundary, rec.thinking_level, rec.preserves_host_settings,
        )
        rev_tuple = (
            rev.position, rev.destination_provider, rev.canonical_model_id,
            rev.client, rev.account_boundary, rev.thinking_level, rev.preserves_host_settings,
        )
        if rec_tuple != rev_tuple:
            return (
                f"unselected_recipient: packet recipient {rec.destination_provider}/"
                f"{rec.canonical_model_id} does not match approved selection"
            )
    return None


def _recheck_recipient_permissions(
    packet: rpt.EvidencePacket,
    recipient: rpt.RecipientBinding,
    policy: rpp.TrustedPolicy,
) -> tuple[bytes | None, str | None, bool]:
    """Recheck provenance, integrity, outbound scan, sensitivity, and destination auth."""
    dest = (recipient.destination_provider or "").strip().lower()
    if dest not in rpp.ALL_KNOWN_DESTINATIONS:
        return None, f"unknown_policy: unknown destination '{dest}'", True
    prov_ok, prov_err = rp.verify_policy_provenance(policy, packet.target_root)
    if not prov_ok:
        return None, prov_err or "unknown_policy", True
    integrity1 = rp.verify_packet_integrity(packet)
    if not integrity1.ok:
        return None, integrity1.reason, True

    outbound_bytes = rp.serialize_packet_for_reviewer(packet, recipient)
    ws = rpf.PrivateWorkspace(packet.target_root, prefix="rr-chk-")
    out_ok = True
    out_err: str | None = None
    eff_sens = None
    with ws as priv_tmp:
        out_ok, out_err = rp.scan_outbound_bytes(
            outbound_bytes, policy=policy, destination=dest, target_root=Path(packet.target_root), temp_parent=priv_tmp
        )
        if out_ok:
            eff_sens = rp.scan_repo_sensitivity(
                Path(packet.target_root), policy, temp_parent=priv_tmp,
                expected_root_id=packet.revision.root_dev_ino,
            )
    cleaned = ws.path is not None and not ws.path.exists()
    if not out_ok:
        return None, out_err or "denied_content", cleaned
    assert eff_sens is not None
    if eff_sens.real_root != packet.target_root:
        return None, "changed_evidence: sensitivity scan root mismatch", cleaned
    integrity2 = rp.verify_packet_integrity(packet)
    if not integrity2.ok:
        return None, integrity2.reason, cleaned
    auth = rp.authorize_destination(recipient.destination_provider, policy, eff_sens)
    if not auth.allowed:
        return None, auth.reason, cleaned
    return outbound_bytes, None, cleaned


_finalize_confirmed_result = rct.finalize_confirmed_result


def _check_host_preconditions(
    selection: rs.SelectionOutcome,
    entry: rm.ModelEntry,
    recipient: rpt.RecipientBinding,
    host_session: HostSessionConfig | None,
) -> str | None:
    if selection.fresh_session_required:
        return "fresh_session_required: active session cannot honor changed thinking level; only a new eligible session can run it"
    elig_err = rct.validate_level_eligibility(entry, recipient.thinking_level, recipient)
    if elig_err is not None:
        return elig_err
    if host_session is not None and host_session.active_model_id is not None:
        if rct.confirm_model(entry.canonical_model_id, host_session.active_model_id, entry.aliases) != CONFIRM_CONFIRMED:
            return f"host_model_mismatch: active session model '{host_session.active_model_id}' does not match approved '{entry.canonical_model_id}'"
    if not recipient.preserves_host_settings:
        active_lvl = host_session.active_thinking_level if host_session else None
        can_change = host_session.can_change_level if host_session else False
        if recipient.thinking_level is not None and recipient.thinking_level != active_lvl and not can_change:
            return "fresh_session_required: active session cannot change its thinking level; start a new eligible session"
    if host_session is None or host_session.handler is None:
        return "host_handler_not_configured"
    return None


def _run_host_session(
    selection: rs.SelectionOutcome,
    entry: rm.ModelEntry,
    recipient: rpt.RecipientBinding,
    outbound_bytes: bytes,
    host_session: HostSessionConfig | None,
    *,
    timeout_seconds: float = rce.DEFAULT_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
) -> ClientReviewResult:
    pre_err = _check_host_preconditions(selection, entry, recipient, host_session)
    if pre_err is not None:
        return _refused_result(recipient, pre_err)
    assert host_session is not None and host_session.handler is not None
    call = rce.run_bounded_callable(
        host_session.handler, (recipient, outbound_bytes),
        timeout_seconds=timeout_seconds, cancel_event=cancel_event, on_cancel=host_session.on_cancel,
    )
    raw, dur = call.value, call.duration_seconds
    if call.cancelled or call.timed_out or call.error is not None:
        st = STATUS_CANCELLED if call.cancelled else STATUS_TIMEOUT if call.timed_out else STATUS_FAILED
        return ClientReviewResult(
            recipient.position, recipient.destination_provider, recipient.client,
            recipient.canonical_model_id, recipient.thinking_level, None, None,
            CONFIRM_UNKNOWN, CONFIRM_UNKNOWN, st, call.started, True,
            len(outbound_bytes), dur, error=call.error, worker_stopped=call.worker_stopped,
        )
    if not isinstance(raw, Mapping):
        return ClientReviewResult(
            recipient.position, recipient.destination_provider, recipient.client,
            recipient.canonical_model_id, recipient.thinking_level, None, None,
            CONFIRM_UNKNOWN, CONFIRM_UNKNOWN, STATUS_MALFORMED, True, True,
            len(outbound_bytes), dur, error="malformed_response: host handler must return a dict",
        )
    obs_model, model_conflict = rct.resolve_observed_field((raw.get("model"), raw.get("served_model")))
    obs_level, level_conflict = rct.resolve_observed_field(
        (raw.get("thinking_level"), raw.get("effort"), raw.get("reasoning_effort"))
    )
    cost = rct.parse_optional_cost_usd(raw.get("cost_usd"))
    explicit_err = rct.check_terminal_response(
        raw, allowed_types=rct.TERMINAL_RESULT_TYPES, allowed_subtypes=rct.TERMINAL_SUCCESS_SUBTYPES, require_status=True,
    )
    if explicit_err is not None:
        st = STATUS_QUOTA_REFUSED if rct.is_quota_error_text(explicit_err) else STATUS_FAILED
        return ClientReviewResult(
            recipient.position, recipient.destination_provider, recipient.client,
            recipient.canonical_model_id, recipient.thinking_level, obs_model, obs_level,
            CONFIRM_MISMATCH if model_conflict else rct.confirm_model(entry.canonical_model_id, obs_model, entry.aliases),
            CONFIRM_MISMATCH if level_conflict else rct.confirm_thinking_level(recipient.thinking_level, obs_level),
            st, True, True, len(outbound_bytes), dur, cost, error=explicit_err,
        )
    valid_payload, val_err = rct.validate_review_payload(raw.get("structured_output", raw.get("result")))
    if val_err is not None:
        return ClientReviewResult(
            recipient.position, recipient.destination_provider, recipient.client,
            recipient.canonical_model_id, recipient.thinking_level, obs_model, obs_level,
            CONFIRM_MISMATCH if model_conflict else CONFIRM_UNKNOWN,
            CONFIRM_MISMATCH if level_conflict else CONFIRM_UNKNOWN,
            STATUS_MALFORMED, True, True, len(outbound_bytes), dur, cost, error=val_err,
        )
    parsed = ParsedClientOutput(
        valid_payload, obs_model, obs_level, cost, None,
        model_conflict=model_conflict, level_conflict=level_conflict,
    )
    accepted = tuple(dict.fromkeys((entry.canonical_model_id, *entry.aliases)))
    return _finalize_confirmed_result(
        recipient, requested_model=entry.canonical_model_id, requested_level=recipient.thinking_level,
        accepted_model_ids=accepted, parsed=parsed, process_started=True,
        temp_cleaned=True, bytes_sent=len(outbound_bytes), duration_seconds=dur,
    )


def _build_external_invocation(
    *,
    entry: rm.ModelEntry,
    recipient: rpt.RecipientBinding,
    outbound_bytes: bytes,
    target_root: Path,
    ws: rce.IsolatedClientWorkspace,
    executables: ClientExecutables,
    glm_profile: rcd.GlmProfile | None,
    claude_config_dir: Path | str | None,
    codex_home: Path | str | None,
    timeout_seconds: float,
    parent_env: Mapping[str, str] | None,
) -> tuple[ClientInvocation | None, str | None]:
    assert ws.input_ro_dir is not None
    assert ws.schema_path is not None
    assert ws.out_dir is not None
    if recipient.client == "codex":
        return rcco.build_codex_invocation(
            entry=entry, recipient=recipient, thinking_level=recipient.thinking_level,
            packet_bytes=outbound_bytes, target_root=target_root,
            input_ro_dir=ws.input_ro_dir, schema_path=ws.schema_path, out_dir=ws.out_dir,
            executables=executables, codex_home=codex_home, parent_env=parent_env,
        )
    if recipient.client in {"claude", "claude-glm"}:
        return rccl.build_claude_invocation(
            entry=entry, recipient=recipient, thinking_level=recipient.thinking_level,
            packet_bytes=outbound_bytes, target_root=target_root,
            input_ro_dir=ws.input_ro_dir, schema=REVIEW_RESPONSE_SCHEMA,
            executables=executables, glm_profile=glm_profile,
            claude_config_dir=claude_config_dir, parent_env=parent_env,
        )
    if recipient.client == "agy":
        return rca.build_agy_invocation(
            entry=entry, recipient=recipient, thinking_level=recipient.thinking_level,
            packet_bytes=outbound_bytes, target_root=target_root,
            input_ro_dir=ws.input_ro_dir, schema_path=ws.schema_path,
            executables=executables, timeout_seconds=timeout_seconds,
        )
    return None, f"unsupported_client: {recipient.client}"


def _parse_external_output(
    client: str,
    outcome: rce.SubprocessOutcome,
    inv: ClientInvocation,
    max_output_bytes: int,
) -> ParsedClientOutput:
    if client == "codex":
        return rcco.parse_codex_output(outcome, inv.last_message_path, max_output_bytes=max_output_bytes)
    if client in {"claude", "claude-glm"}:
        return rccl.parse_claude_output(outcome)
    if client == "agy":
        return rca.parse_agy_output(outcome)
    return ParsedClientOutput(None, None, None, None, f"unsupported_client: {client}")


def _result_from_subprocess(
    recipient: rpt.RecipientBinding,
    inv: ClientInvocation,
    outcome: rce.SubprocessOutcome,
    parsed: ParsedClientOutput | None,
    *,
    cleaned: bool,
    bytes_sent: int,
    timeout_seconds: float,
) -> ClientReviewResult:
    if outcome.cancelled:
        started = outcome.returncode is not None or outcome.duration_seconds > 0
        return ClientReviewResult(
            recipient.position, recipient.destination_provider, recipient.client,
            inv.requested_model, inv.requested_thinking_level, None, None,
            CONFIRM_UNKNOWN, CONFIRM_UNKNOWN, STATUS_CANCELLED, started, cleaned,
            bytes_sent, outcome.duration_seconds, error="cancelled", recorded_argv=inv.argv,
        )
    if outcome.timed_out:
        return ClientReviewResult(
            recipient.position, recipient.destination_provider, recipient.client,
            inv.requested_model, inv.requested_thinking_level, None, None,
            CONFIRM_UNKNOWN, CONFIRM_UNKNOWN, STATUS_TIMEOUT, True, cleaned,
            bytes_sent, outcome.duration_seconds,
            error=f"timeout: exceeded {timeout_seconds}s", recorded_argv=inv.argv,
        )
    if outcome.spawn_error:
        return ClientReviewResult(
            recipient.position, recipient.destination_provider, recipient.client,
            inv.requested_model, inv.requested_thinking_level, None, None,
            CONFIRM_UNKNOWN, CONFIRM_UNKNOWN, STATUS_FAILED, False, cleaned,
            0, outcome.duration_seconds, error=outcome.spawn_error, recorded_argv=inv.argv,
        )
    assert parsed is not None
    if parsed.is_quota_error or parsed.is_malformed or parsed.error is not None:
        status = (
            STATUS_QUOTA_REFUSED if parsed.is_quota_error
            else STATUS_MALFORMED if parsed.is_malformed
            else STATUS_FAILED
        )
        return ClientReviewResult(
            recipient.position, recipient.destination_provider, recipient.client,
            inv.requested_model, inv.requested_thinking_level,
            parsed.observed_model, parsed.observed_thinking_level,
            CONFIRM_MISMATCH if parsed.model_conflict else rct.confirm_model(
                inv.requested_model, parsed.observed_model, inv.accepted_model_ids
            ),
            CONFIRM_MISMATCH if parsed.level_conflict else rct.confirm_thinking_level(
                inv.requested_thinking_level, parsed.observed_thinking_level
            ),
            status, True, cleaned, bytes_sent, outcome.duration_seconds, parsed.cost_usd,
            error=parsed.error, recorded_argv=inv.argv,
            failure_detail=rcf_.failure_detail(outcome, parsed.error),
        )
    return _finalize_confirmed_result(
        recipient, requested_model=inv.requested_model, requested_level=inv.requested_thinking_level,
        accepted_model_ids=inv.accepted_model_ids, parsed=parsed, process_started=True,
        temp_cleaned=cleaned, bytes_sent=bytes_sent, duration_seconds=outcome.duration_seconds,
        recorded_argv=inv.argv,
    )


def _run_external_client(
    *,
    entry: rm.ModelEntry,
    recipient: rpt.RecipientBinding,
    outbound_bytes: bytes,
    target_root: Path,
    executables: ClientExecutables,
    glm_profile: rcd.GlmProfile | None,
    claude_config_dir: Path | str | None,
    codex_home: Path | str | None,
    timeout_seconds: float,
    max_output_bytes: int,
    cancel_event: threading.Event | None,
    parent_env: Mapping[str, str] | None,
) -> ClientReviewResult:
    ws = rce.IsolatedClientWorkspace(target_root, prefix="rr-cli-")
    try:
        ws.prepare(outbound_bytes, REVIEW_RESPONSE_SCHEMA)
        inv, build_err = _build_external_invocation(
            entry=entry, recipient=recipient, outbound_bytes=outbound_bytes,
            target_root=target_root, ws=ws, executables=executables,
            glm_profile=glm_profile, claude_config_dir=claude_config_dir,
            codex_home=codex_home, timeout_seconds=timeout_seconds, parent_env=parent_env,
        )
        if inv is None:
            cleaned = ws.cleanup()
            return _refused_result(recipient, build_err or "invocation_refused", temp_cleaned=cleaned)

        outcome = rce.run_bounded_subprocess(
            inv.argv, cwd=inv.cwd, env=inv.env, stdin_bytes=inv.stdin_bytes,
            timeout_seconds=timeout_seconds, max_output_bytes=max_output_bytes,
            cancel_event=cancel_event,
        )
        parsed = (
            None
            if (outcome.cancelled or outcome.timed_out or outcome.spawn_error)
            else _parse_external_output(recipient.client, outcome, inv, max_output_bytes)
        )
    finally:
        cleaned = ws.cleanup()
    return _result_from_subprocess(
        recipient, inv, outcome, parsed,
        cleaned=cleaned, bytes_sent=len(outbound_bytes), timeout_seconds=timeout_seconds,
    )


def run_review_clients(
    selection: rs.SelectionOutcome,
    packet: rpt.EvidencePacket,
    catalog: rm.ModelCatalog,
    policy: rpp.TrustedPolicy,
    *,
    executables: ClientExecutables | None = None,
    glm_profile: rcd.GlmProfile | None = None,
    claude_config_dir: Path | str | None = None,
    codex_home: Path | str | None = None,
    host_session: HostSessionConfig | None = None,
    isolated_host_session: Any = None,
    coordinator_session_id: str | None = None,
    timeout_seconds: float = rce.DEFAULT_TIMEOUT_SECONDS,
    max_output_bytes: int = rce.DEFAULT_MAX_OUTPUT_BYTES,
    cancel_event: threading.Event | None = None,
    parent_env: Mapping[str, str] | None = None,
) -> ClientRunReport:
    """Run all approved reviewers consecutively with full pre-send verification."""
    exe = executables or ClientExecutables()
    bind_err = _validate_selection_packet_binding(selection, packet)
    if bind_err is not None:
        refused = tuple(_refused_result(r, bind_err) for r in packet.recipients)
        return ClientRunReport(packet.packet_digest, packet.revision.snapshot_digest, refused, True)

    results: list[ClientReviewResult] = []
    target_root = Path(packet.target_root)
    host_busy = False
    quota_exhausted = False
    has_external = any(r.destination_provider != "current_session" and r.client != "host" for r in selection.reviewers)
    requires_host_isolation = has_external or (len(selection.reviewers) > 1 and selection.mode != "current_session")
    used_iso_ids: set[str] = set()
    for recipient in packet.recipients:
        if cancel_event is not None and cancel_event.is_set():
            results.append(ClientReviewResult(
                recipient.position, recipient.destination_provider, recipient.client,
                recipient.canonical_model_id, recipient.thinking_level, None, None,
                CONFIRM_UNKNOWN, CONFIRM_UNKNOWN, STATUS_CANCELLED, False, True, 0, 0.0, error="cancelled",
            ))
            continue

        if quota_exhausted:
            results.append(_refused_result(recipient, "stopped_limit: quota exhausted by earlier reviewer"))
            continue

        outbound_bytes, perm_err, perm_cleaned = _recheck_recipient_permissions(packet, recipient, policy)
        if perm_err is not None or outbound_bytes is None:
            results.append(_refused_result(recipient, perm_err or "permission_denied", temp_cleaned=perm_cleaned))
            continue

        entry, lookup_err = rct.lookup_exact_catalog_entry(catalog, recipient)
        if entry is None:
            reason = lookup_err or f"unlisted_model: {recipient.destination_provider}/{recipient.canonical_model_id}"
            results.append(_refused_result(recipient, reason, temp_cleaned=perm_cleaned))
            continue

        if recipient.destination_provider == "current_session" or recipient.client == "host":
            if requires_host_isolation:
                import review_run_isolation as rri
                res = rri.dispatch_isolated_host(
                    isolated_host_session, entry=entry, recipient=recipient, outbound_bytes=outbound_bytes,
                    target_root=target_root, coordinator_session_id=coordinator_session_id,
                    used_session_ids=used_iso_ids, timeout_seconds=timeout_seconds,
                    max_output_bytes=max_output_bytes, cancel_event=cancel_event, perm_cleaned=perm_cleaned,
                )
            elif host_busy:
                results.append(_refused_result(recipient, "host_worker_still_running: prior host handler did not stop", temp_cleaned=perm_cleaned))
                continue
            else:
                res = _run_host_session(
                    selection, entry, recipient, outbound_bytes, host_session,
                    timeout_seconds=timeout_seconds, cancel_event=cancel_event,
                )
                host_busy = not res.worker_stopped
        else:
            res = _run_external_client(
                entry=entry, recipient=recipient, outbound_bytes=outbound_bytes,
                target_root=target_root, executables=exe, glm_profile=glm_profile,
                claude_config_dir=claude_config_dir, codex_home=codex_home,
                timeout_seconds=timeout_seconds, max_output_bytes=max_output_bytes,
                cancel_event=cancel_event, parent_env=parent_env,
            )
        if not perm_cleaned and res.temp_cleaned:
            res = replace(res, temp_cleaned=False)
        results.append(res)
        quota_exhausted = res.status == STATUS_QUOTA_REFUSED

    return ClientRunReport(
        packet.packet_digest, packet.revision.snapshot_digest, tuple(results), all(r.temp_cleaned for r in results),
    )
