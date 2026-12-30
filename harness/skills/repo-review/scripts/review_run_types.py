#!/usr/bin/env python3
"""review_run_types.py — immutable records, status constants, and report builders for review_run.

Stdlib-only. Defines the per-reviewer execution record, missing-review record,
aggregate ReviewRunReport, role classification, verdict builder, and finalizer.
"""
from __future__ import annotations

import datetime
from dataclasses import asdict, dataclass, field
from typing import Any, Sequence

import review_clients as rc
import review_packet as rp
import review_packet_types as rpt
import review_selection as rs

RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_PARTIAL = "partial"
RUN_STATUS_STALE = "stale"
RUN_STATUS_CANCELLED = "cancelled"
RUN_STATUS_STOPPED_LIMIT = "stopped_limit"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_NOT_STARTED = "not_started"
RUN_STATUS_HOST_HANDOFF = "host_handoff"

ISOLATION_CURRENT_HOST = "current_host_session"
ISOLATION_FRESH_SESSION = "fresh_isolated_session"
ISOLATION_NOT_STARTED = "not_started"

_EXECUTED_CHECK_STATUSES: frozenset[str] = frozenset({"passed", "failed", "no_tests_executed", "timeout"})


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class ReviewerRunRecord:
    position: int
    destination_provider: str
    canonical_model_id: str
    display_name: str
    client: str
    isolation_mode: str
    started_at: str | None
    finished_at: str | None
    started_monotonic: float | None
    finished_monotonic: float | None
    packet_digest: str
    snapshot_digest: str
    pre_snapshot_ok: bool
    post_snapshot_ok: bool | None
    result: rc.ClientReviewResult

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["result"] = self.result.to_dict()
        return data


@dataclass(frozen=True)
class MissingReview:
    position: int
    destination_provider: str
    canonical_model_id: str
    display_name: str
    client: str
    status: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReviewRunReport:
    status: str
    execution_mode: str
    coordinator_role: str
    trust_mode: str
    selection: rs.SelectionOutcome
    packet_digest: str | None
    snapshot_digest: str | None
    confirmed_order: tuple[tuple[int, str, str], ...]
    recorded_order: tuple[tuple[int, str, str], ...]
    inventory_runs: int
    checks_runs: int
    dimensions_preserved: tuple[str, ...]
    max_concurrent_active: int
    stale: bool
    stale_reason: str | None
    stale_detected_at: str | None
    stopped_reason: str | None
    verdict_issued: bool
    verdict: dict[str, Any] | None
    records: tuple[ReviewerRunRecord, ...]
    missing_reviews: tuple[MissingReview, ...]
    all_temps_cleaned: bool
    chronological_transcript: tuple[str, ...]
    packet: dict[str, Any] | None = None
    warnings: tuple[str, ...] = ()

    @property
    def completed_records(self) -> tuple[ReviewerRunRecord, ...]:
        return tuple(r for r in self.records if r.result.status == rc.STATUS_COMPLETED)

    @property
    def completed_count(self) -> int:
        return len(self.completed_records)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "execution_mode": self.execution_mode,
            "coordinator_role": self.coordinator_role, "trust_mode": self.trust_mode,
            "selection": self.selection.to_dict(), "packet_digest": self.packet_digest,
            "snapshot_digest": self.snapshot_digest,
            "confirmed_order": [list(x) for x in self.confirmed_order],
            "recorded_order": [list(x) for x in self.recorded_order],
            "inventory_runs": self.inventory_runs, "checks_runs": self.checks_runs,
            "dimensions_preserved": list(self.dimensions_preserved),
            "max_concurrent_active": self.max_concurrent_active,
            "stale": self.stale, "stale_reason": self.stale_reason,
            "stale_detected_at": self.stale_detected_at, "stopped_reason": self.stopped_reason,
            "verdict_issued": self.verdict_issued, "verdict": self.verdict,
            "completed_count": self.completed_count,
            "records": [r.to_dict() for r in self.records],
            "missing_reviews": [m.to_dict() for m in self.missing_reviews],
            "all_temps_cleaned": self.all_temps_cleaned,
            "chronological_transcript": list(self.chronological_transcript),
            "packet": self.packet,
            "warnings": list(self.warnings),
        }


def is_current_only_selection(selection: rs.SelectionOutcome) -> bool:
    """Return True when only the host current_session reviewer is confirmed (direct or custom menu)."""
    return (
        selection.confirmed
        and selection.mode in {"current_session", "individual"}
        and len(selection.reviewers) == 1
        and selection.reviewers[0].destination_provider == "current_session"
        and selection.reviewers[0].client == "host"
    )


def is_host_recipient(recipient: rpt.RecipientBinding) -> bool:
    return recipient.destination_provider == "current_session" or recipient.client == "host"


def count_executed_checks(packet: rpt.EvidencePacket) -> int:
    """Count check commands actually executed in the packet (excludes skipped/blocked/unstarted)."""
    return sum(1 for c in packet.checks if c.status in _EXECUTED_CHECK_STATUSES)


def make_unconfirmed_stop_result(
    recipient: rpt.RecipientBinding, *, status: str, error: str, duration_seconds: float,
) -> rc.ClientReviewResult:
    """Fail-closed result when dispatch aborts: worker stop and temp cleanup are unconfirmed."""
    return rc.ClientReviewResult(
        recipient.position, recipient.destination_provider, recipient.client,
        recipient.canonical_model_id, recipient.thinking_level, None, None,
        rc.CONFIRM_UNKNOWN, rc.CONFIRM_UNKNOWN, status, False, False,
        0, max(0.0, duration_seconds), error=error, worker_stopped=False,
    )


def classify_run_roles(selection: rs.SelectionOutcome) -> tuple[str, str]:
    if not selection.confirmed or not selection.reviewers:
        return "not_started", "not_started"
    if is_current_only_selection(selection):
        return "current_only", "reviewer_and_coordinator"
    exec_mode = "multi_model" if len(selection.reviewers) > 1 else "single_external"
    has_host = any(
        r.destination_provider == "current_session" or r.client == "host"
        for r in selection.reviewers
    )
    role = "isolated_reviewer_and_coordinator" if has_host else "coordinator_only"
    return exec_mode, role


def make_unstarted_record(
    recipient: rpt.RecipientBinding | rs.FrozenReviewer, packet: rpt.EvidencePacket,
    *, status: str, reason: str, pre_snapshot_ok: bool, temp_cleaned: bool = True,
) -> tuple[ReviewerRunRecord, MissingReview]:
    res = rc.ClientReviewResult(
        recipient.position, recipient.destination_provider, recipient.client,
        recipient.canonical_model_id, recipient.thinking_level, None, None,
        rc.CONFIRM_UNKNOWN, rc.CONFIRM_UNKNOWN, status, False, temp_cleaned,
        0, 0.0, error=reason,
    )
    rec = ReviewerRunRecord(
        recipient.position, recipient.destination_provider, recipient.canonical_model_id,
        recipient.display_name, recipient.client, ISOLATION_NOT_STARTED,
        None, None, None, None, packet.packet_digest, packet.revision.snapshot_digest,
        pre_snapshot_ok, None, res,
    )
    miss = MissingReview(
        recipient.position, recipient.destination_provider, recipient.canonical_model_id,
        recipient.display_name, recipient.client, status, reason,
    )
    return rec, miss


def mark_remaining(
    remaining: Sequence[rpt.RecipientBinding | rs.FrozenReviewer],
    packet: rpt.EvidencePacket,
    *,
    status: str,
    reason: str,
    pre_snapshot_ok: bool,
    records: list[ReviewerRunRecord],
    missing: list[MissingReview],
    transcript: list[str],
) -> None:
    for rem in remaining:
        rec, miss = make_unstarted_record(
            rem, packet, status=status, reason=reason, pre_snapshot_ok=pre_snapshot_ok
        )
        records.append(rec)
        missing.append(miss)
        transcript.append(
            f"[{utc_now_iso()}] pos={rem.position} {rem.destination_provider}/{rem.canonical_model_id} "
            f"skipped status={status} reason={reason}"
        )


@dataclass
class RunState:
    records: list[ReviewerRunRecord]
    missing: list[MissingReview]
    transcript: list[str]
    active_count: int = 0
    max_concurrent: int = 0
    worker_unstopped: bool = False
    stale: bool = False
    stale_reason: str | None = None
    stale_detected_at: str | None = None
    stopped_reason: str | None = None
    used_isolated_session_ids: set[str] = field(default_factory=set)


def record_refused(
    state: RunState,
    recipient: rpt.RecipientBinding,
    packet: rpt.EvidencePacket,
    reason: str,
    *,
    temp_cleaned: bool = True,
) -> None:
    rec, miss = make_unstarted_record(
        recipient, packet, status=rc.STATUS_REFUSED, reason=reason,
        pre_snapshot_ok=True, temp_cleaned=temp_cleaned,
    )
    state.records.append(rec)
    state.missing.append(miss)
    state.transcript.append(
        f"[{utc_now_iso()}] pos={recipient.position} "
        f"{recipient.destination_provider}/{recipient.canonical_model_id} refused reason={reason}"
    )


def stop_remaining(
    state: RunState,
    remaining: Sequence[rpt.RecipientBinding | rs.FrozenReviewer],
    packet: rpt.EvidencePacket,
    *,
    stopped_reason: str,
    status: str,
    reason: str,
    pre_snapshot_ok: bool = True,
) -> None:
    state.stopped_reason = stopped_reason
    mark_remaining(
        remaining, packet, status=status, reason=reason,
        pre_snapshot_ok=pre_snapshot_ok, records=state.records,
        missing=state.missing, transcript=state.transcript,
    )


def abort_stale(
    state: RunState,
    remaining: Sequence[rpt.RecipientBinding],
    packet: rpt.EvidencePacket,
    *,
    stage: str,
    reason: str,
) -> None:
    state.stale = True
    state.stale_reason = reason
    state.stale_detected_at = stage
    state.transcript.append(f"[{utc_now_iso()}] snapshot_stale stage={stage} reason={reason}")
    stop_remaining(
        state, remaining, packet, stopped_reason="stale_snapshot",
        status=rc.STATUS_REFUSED, reason=reason, pre_snapshot_ok=False,
    )


def build_verdict(
    *,
    status: str,
    packet: rpt.EvidencePacket,
    completed: Sequence[ReviewerRunRecord],
    missing: Sequence[MissingReview],
    coordinator_role: str,
) -> dict[str, Any]:
    findings_total = 0
    covered_dims: set[str] = set()
    reviewer_summaries: list[dict[str, Any]] = []
    for rec in completed:
        payload = rec.result.review_payload or {}
        findings = payload.get("findings", [])
        f_count = len(findings) if isinstance(findings, list) else 0
        findings_total += f_count
        for dim in payload.get("dimensions_covered", []):
            if isinstance(dim, str) and dim.strip():
                covered_dims.add(dim.strip())
        reviewer_summaries.append({
            "position": rec.position,
            "destination_provider": rec.destination_provider,
            "canonical_model_id": rec.canonical_model_id,
            "isolation_mode": rec.isolation_mode,
            "findings_count": f_count,
            "summary": payload.get("summary", ""),
        })
    return {
        "status": status, "partial": bool(missing),
        "packet_digest": packet.packet_digest, "snapshot_digest": packet.revision.snapshot_digest,
        "coordinator_role": coordinator_role, "completed_reviewers": len(completed),
        "total_confirmed_reviewers": len(packet.recipients), "missing_review_count": len(missing),
        "missing_reviews": [m.to_dict() for m in missing], "findings_total": findings_total,
        "dimensions_covered": sorted(covered_dims),
        "packet_dimensions": [d.name for d in packet.dimensions], "reviewers": reviewer_summaries,
    }


def _resolve_status(
    stale: bool, has_completed: bool, stopped_reason: str | None, has_missing: bool
) -> tuple[str, bool]:
    if stale:
        return RUN_STATUS_STALE, False
    if stopped_reason == "cancelled":
        return RUN_STATUS_CANCELLED, has_completed
    if stopped_reason == "quota_exhausted":
        return RUN_STATUS_STOPPED_LIMIT, has_completed
    if not has_completed:
        return RUN_STATUS_FAILED, False
    return (RUN_STATUS_PARTIAL if has_missing else RUN_STATUS_COMPLETED), True


def finalize_report(
    *,
    selection: rs.SelectionOutcome,
    packet: rpt.EvidencePacket,
    execution_mode: str,
    coordinator_role: str,
    records: list[ReviewerRunRecord],
    missing: list[MissingReview],
    max_concurrent: int,
    stale: bool,
    stale_reason: str | None,
    stale_detected_at: str | None,
    stopped_reason: str | None,
    transcript: list[str],
    inventory_runs: int = 0,
    checks_runs: int = 0,
) -> ReviewRunReport:
    warnings: tuple[str, ...] = ()
    if not stale:
        try:
            final_integrity = rp.verify_packet_integrity(packet)
        except (KeyboardInterrupt, Exception) as exc:  # noqa: BLE001 — fail closed on snapshot check error
            final_integrity = rpt.IntegrityCheckResult(False, f"snapshot_check_error: {type(exc).__name__}: {exc}")
        if not final_integrity.ok:
            stale, stale_reason = True, final_integrity.reason
            stale_detected_at, stopped_reason = "before_verdict", "stale_snapshot"
            transcript.append(f"[{utc_now_iso()}] snapshot_stale stage=before_verdict reason={final_integrity.reason}")
        else:
            warnings = final_integrity.warnings
            transcript.extend(f"[{utc_now_iso()}] snapshot_warning {w}" for w in warnings)

    completed = [r for r in records if r.result.status == rc.STATUS_COMPLETED]
    has_missing = bool(missing) or len(completed) < len(selection.reviewers)
    status, verdict_issued = _resolve_status(stale, bool(completed), stopped_reason, has_missing)
    verdict = (
        build_verdict(status=status, packet=packet, completed=completed, missing=missing, coordinator_role=coordinator_role)
        if verdict_issued else None
    )
    confirmed_order = tuple(
        (r.position, r.destination_provider, r.canonical_model_id) for r in selection.reviewers
    )
    recorded_order = tuple(
        (r.position, r.destination_provider, r.canonical_model_id)
        for r in records
        if r.started_at is not None
    )
    return ReviewRunReport(
        status=status, execution_mode=execution_mode, coordinator_role=coordinator_role,
        trust_mode=packet.trust_mode, selection=selection, packet_digest=packet.packet_digest,
        snapshot_digest=packet.revision.snapshot_digest, confirmed_order=confirmed_order,
        recorded_order=recorded_order, inventory_runs=inventory_runs, checks_runs=checks_runs,
        dimensions_preserved=tuple(d.name for d in packet.dimensions),
        max_concurrent_active=max_concurrent, stale=stale, stale_reason=stale_reason,
        stale_detected_at=stale_detected_at, stopped_reason=stopped_reason,
        verdict_issued=verdict_issued, verdict=verdict, records=tuple(records),
        missing_reviews=tuple(missing), all_temps_cleaned=all(r.result.temp_cleaned for r in records),
        chronological_transcript=tuple(transcript), packet=packet.to_dict(), warnings=warnings,
    )


def _unexecuted_report(
    *, status: str, execution_mode: str, coordinator_role: str, trust_mode: str,
    selection: rs.SelectionOutcome, confirmed_order: tuple[tuple[int, str, str], ...],
    stopped_reason: str, missing_reviews: tuple[MissingReview, ...], transcript_line: str,
) -> ReviewRunReport:
    return ReviewRunReport(
        status=status, execution_mode=execution_mode, coordinator_role=coordinator_role,
        trust_mode=trust_mode, selection=selection, packet_digest=None, snapshot_digest=None,
        confirmed_order=confirmed_order, recorded_order=(), inventory_runs=0, checks_runs=0,
        dimensions_preserved=(), max_concurrent_active=0, stale=False, stale_reason=None,
        stale_detected_at=None, stopped_reason=stopped_reason, verdict_issued=False, verdict=None,
        records=(), missing_reviews=missing_reviews, all_temps_cleaned=True,
        chronological_transcript=(f"[{utc_now_iso()}] {transcript_line}",),
    )


def _confirmed_unexecuted(
    selection: rs.SelectionOutcome, trust_mode: str, *, status: str,
    exec_mode: str, coord_role: str, stopped_reason: str, miss_status: str, reason: str,
    transcript_line: str,
) -> ReviewRunReport:
    order = tuple((r.position, r.destination_provider, r.canonical_model_id) for r in selection.reviewers)
    missing = tuple(
        MissingReview(r.position, r.destination_provider, r.canonical_model_id,
                      r.display_name, r.client, miss_status, reason)
        for r in selection.reviewers
    )
    return _unexecuted_report(
        status=status, execution_mode=exec_mode, coordinator_role=coord_role,
        trust_mode=trust_mode, selection=selection, confirmed_order=order,
        stopped_reason=stopped_reason, missing_reviews=missing, transcript_line=transcript_line,
    )


def host_handoff_report(selection: rs.SelectionOutcome, trust_mode: str) -> ReviewRunReport:
    """Explicit CLI handoff for confirmed current-only selection, preserving thinking level."""
    level_note = (
        "preserve host settings"
        if selection.preserves_host_settings or not selection.shared_thinking_level
        else f"thinking_level={selection.shared_thinking_level}"
    )
    fresh_note = (
        f"; fresh_session_required=True ({selection.fresh_session_reason or 'host level change'})"
        if selection.fresh_session_required else ""
    )
    reason = f"current_only_host_handoff: run Steps 1-6 directly in the active host session ({level_note}{fresh_note})"
    return _confirmed_unexecuted(
        selection, trust_mode, status=RUN_STATUS_HOST_HANDOFF, exec_mode="current_only",
        coord_role="reviewer_and_coordinator", stopped_reason="host_session_handoff",
        miss_status=RUN_STATUS_HOST_HANDOFF, reason=reason,
        transcript_line=f"current_only confirmed ({level_note}{fresh_note}); handing off to active host session",
    )


def interrupted_before_packet_report(selection: rs.SelectionOutcome, trust_mode: str) -> ReviewRunReport:
    """Preserve every confirmed reviewer when interrupted after selection and before dispatch."""
    exec_mode, coord_role = classify_run_roles(selection)
    reason = "cancelled: interrupted before review execution"
    return _confirmed_unexecuted(
        selection, trust_mode, status=RUN_STATUS_CANCELLED, exec_mode=exec_mode,
        coord_role=coord_role, stopped_reason="cancelled",
        miss_status=rc.STATUS_CANCELLED, reason=reason, transcript_line=reason,
    )


def not_started_report(selection: rs.SelectionOutcome, trust_mode: str) -> ReviewRunReport:
    return _unexecuted_report(
        status=RUN_STATUS_NOT_STARTED, execution_mode="not_started",
        coordinator_role="not_started", trust_mode=trust_mode,
        selection=selection, confirmed_order=(), stopped_reason="selection_cancelled",
        missing_reviews=(), transcript_line="selection cancelled before inventory/review",
    )
