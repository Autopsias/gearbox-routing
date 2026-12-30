#!/usr/bin/env python3
"""review_run.py — consecutive isolated multi-model review runner for /repo-review.

Stdlib-only. Wires model discovery (review_models), opening selection
(review_selection), version-bound evidence packet (review_packet), and isolated
reviewer clients (review_clients) into one sequential execution flow.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_cli_discovery as rcd  # noqa: E402
import review_clients as rc  # noqa: E402
import review_clients_exec as rce  # noqa: E402
import review_io as rio  # noqa: E402
import review_models as rm  # noqa: E402
import review_packet as rp  # noqa: E402
import review_packet_policy as rpp  # noqa: E402
import review_packet_types as rpt  # noqa: E402
import review_preflight as rpre  # noqa: E402
import review_routing_parser as rrparser  # noqa: E402
import review_run_engine as rre  # noqa: E402
import review_run_isolation as rri  # noqa: E402
import review_run_types as rrt  # noqa: E402
import review_selection as rs  # noqa: E402

RUN_STATUS_COMPLETED = rrt.RUN_STATUS_COMPLETED
RUN_STATUS_PARTIAL = rrt.RUN_STATUS_PARTIAL
RUN_STATUS_STALE = rrt.RUN_STATUS_STALE
RUN_STATUS_CANCELLED = rrt.RUN_STATUS_CANCELLED
RUN_STATUS_STOPPED_LIMIT = rrt.RUN_STATUS_STOPPED_LIMIT
RUN_STATUS_FAILED = rrt.RUN_STATUS_FAILED
RUN_STATUS_NOT_STARTED = rrt.RUN_STATUS_NOT_STARTED
RUN_STATUS_HOST_HANDOFF = rrt.RUN_STATUS_HOST_HANDOFF

ISOLATION_CURRENT_HOST = rrt.ISOLATION_CURRENT_HOST
ISOLATION_FRESH_SESSION = rrt.ISOLATION_FRESH_SESSION
ISOLATION_NOT_STARTED = rrt.ISOLATION_NOT_STARTED

IsolatedHostSession = rri.IsolatedHostSession
ReviewerRunRecord = rrt.ReviewerRunRecord
MissingReview = rrt.MissingReview
ReviewRunReport = rrt.ReviewRunReport
is_current_only_selection = rrt.is_current_only_selection


def _validate_selection_order_and_binding(
    selection: rs.SelectionOutcome, packet: rpt.EvidencePacket
) -> str | None:
    bind_err = rc._validate_selection_packet_binding(selection, packet)
    if bind_err is not None:
        return bind_err
    expected = tuple(range(1, len(selection.reviewers) + 1))
    actual = tuple(r.position for r in selection.reviewers)
    if actual != expected:
        return f"invalid_selection_order: expected positions {expected}, got {actual}"
    return None


def execute_frozen_review(
    selection: rs.SelectionOutcome,
    packet: rpt.EvidencePacket,
    catalog: rm.ModelCatalog | None = None,
    policy: rpp.TrustedPolicy | None = None,
    *,
    catalog_provider: Callable[[], rm.ModelCatalog] | None = None,
    policy_provider: Callable[[], rpp.TrustedPolicy | None] | None = None,
    executables: rc.ClientExecutables | None = None,
    glm_profile: rcd.GlmProfile | None = None,
    claude_config_dir: Path | str | None = None,
    codex_home: Path | str | None = None,
    host_session: rc.HostSessionConfig | None = None,
    isolated_host_session: Any = None,
    coordinator_session_id: str | None = None,
    inventory_runs: int = 0,
    checks_runs: int = 0,
    timeout_seconds: float = rce.DEFAULT_TIMEOUT_SECONDS,
    max_output_bytes: int = rce.DEFAULT_MAX_OUTPUT_BYTES,
    cancel_event: threading.Event | None = None,
    parent_env: Mapping[str, str] | None = None,
) -> ReviewRunReport:
    """Execute a frozen confirmed selection consecutively against one evidence packet."""
    execution_mode, coordinator_role = rrt.classify_run_roles(selection)
    state = rrt.RunState(records=[], missing=[], transcript=[])

    bind_err = _validate_selection_order_and_binding(selection, packet)
    if bind_err is not None:
        rrt.mark_remaining(
            selection.reviewers, packet, status=rc.STATUS_REFUSED, reason=bind_err,
            pre_snapshot_ok=False, records=state.records, missing=state.missing,
            transcript=state.transcript,
        )
        return rrt.finalize_report(
            selection=selection, packet=packet, execution_mode=execution_mode,
            coordinator_role=coordinator_role, records=state.records, missing=state.missing,
            max_concurrent=0, stale=False, stale_reason=None, stale_detected_at=None,
            stopped_reason="binding_error", transcript=state.transcript,
            inventory_runs=inventory_runs, checks_runs=checks_runs,
        )

    effective_cancel = cancel_event if cancel_event is not None else threading.Event()
    env = rre.DispatchEnv(
        selection=selection, packet=packet, catalog=catalog, policy=policy,
        catalog_provider=catalog_provider, policy_provider=policy_provider,
        current_only=is_current_only_selection(selection),
        target_root=Path(packet.target_root),
        executables=executables or rc.ClientExecutables(),
        glm_profile=glm_profile, claude_config_dir=claude_config_dir,
        codex_home=codex_home, host_session=host_session,
        isolated_host_session=isolated_host_session,
        coordinator_session_id=coordinator_session_id,
        timeout_seconds=timeout_seconds, max_output_bytes=max_output_bytes,
        cancel_event=effective_cancel, parent_env=parent_env,
    )
    for idx, recipient in enumerate(packet.recipients):
        try:
            keep_going = rre.step_recipient(env, state, idx, recipient)
        except KeyboardInterrupt:
            effective_cancel.set()
            rre.record_interrupt_stop(state, packet.recipients, idx, packet)
            break
        if not keep_going:
            break

    return rrt.finalize_report(
        selection=selection, packet=packet, execution_mode=execution_mode,
        coordinator_role=coordinator_role, records=state.records, missing=state.missing,
        max_concurrent=state.max_concurrent, stale=state.stale,
        stale_reason=state.stale_reason, stale_detected_at=state.stale_detected_at,
        stopped_reason=state.stopped_reason, transcript=state.transcript,
        inventory_runs=inventory_runs, checks_runs=checks_runs,
    )


def _make_default_catalog_provider(
    routing_path: Path | str | None, interactive: bool, target_root: Path | str
) -> Callable[[], rm.ModelCatalog]:
    def _provider() -> rm.ModelCatalog:
        path = routing_path if routing_path is not None else rrparser.find_default_routing_path()
        return rm.build_catalog(routing_path=path, unattended=not interactive, target_root=target_root)
    return _provider


def _make_default_policy_provider(
    routing_path: Path | str | None, target_root: Path | str
) -> Callable[[], rpp.TrustedPolicy | None]:
    def _provider() -> rpp.TrustedPolicy | None:
        path = routing_path if routing_path is not None else rrparser.find_default_routing_path()
        return rpp.load_trusted_policy(path, target_root=target_root) if path is not None else None
    return _provider


def _resolve_live_catalog_provider(
    catalog: rm.ModelCatalog | None,
    catalog_provider: Callable[[], rm.ModelCatalog] | None,
    *,
    routing_path: Path | str | None,
    interactive: bool,
    target_root: Path | str,
) -> Callable[[], rm.ModelCatalog]:
    if catalog_provider is not None:
        return catalog_provider
    if catalog is None or routing_path is not None:
        return _make_default_catalog_provider(routing_path, interactive, target_root)
    raise ValueError(
        "catalog_provider is required when passing an explicit catalog without routing_path "
        "(so per-call live catalog rechecks cannot be silently disabled)"
    )


def _resolve_live_policy_provider(
    policy: rpp.TrustedPolicy | None,
    policy_provider: Callable[[], rpp.TrustedPolicy | None] | None,
    *,
    routing_path: Path | str | None,
    target_root: Path | str,
    current_only: bool,
) -> Callable[[], rpp.TrustedPolicy | None] | None:
    if policy_provider is not None:
        return policy_provider
    if current_only:
        return None
    if routing_path is not None:
        return _make_default_policy_provider(routing_path, target_root)
    if policy is not None:
        if (
            policy.loaded
            and policy.routing_path is not None
            and policy.bound_target_root is not None
            and os.path.realpath(policy.bound_target_root) == os.path.realpath(str(target_root))
        ):
            return _make_default_policy_provider(policy.routing_path, target_root)
        return None  # unloaded, invalid, or wrong-target policy fails closed in verify_policy_provenance
    return _make_default_policy_provider(None, target_root)


def run_review(
    target_root: Path | str,
    *,
    catalog: rm.ModelCatalog | None = None,
    catalog_provider: Callable[[], rm.ModelCatalog] | None = None,
    selection: rs.SelectionOutcome | None = None,
    policy: rpp.TrustedPolicy | None = None,
    policy_provider: Callable[[], rpp.TrustedPolicy | None] | None = None,
    routing_path: Path | str | None = None,
    interactive: bool = True,
    responder: rs.Responder | None = None,
    host_provider: str | None = None,
    fresh_session_levels: Sequence[str] = (),
    trust_mode: str = "untrusted",
    check_commands: Sequence[dict[str, str]] | None = None,
    user_cases: Sequence[rp.UserCaseRecord] = (),
    executables: rc.ClientExecutables | None = None,
    glm_profile: rcd.GlmProfile | None = None,
    claude_config_dir: Path | str | None = None,
    codex_home: Path | str | None = None,
    host_session: rc.HostSessionConfig | None = None,
    isolated_host_session: Any = None,
    coordinator_session_id: str | None = None,
    timeout_seconds: float = rce.DEFAULT_TIMEOUT_SECONDS,
    max_output_bytes: int = rce.DEFAULT_MAX_OUTPUT_BYTES,
    cancel_event: threading.Event | None = None,
    parent_env: Mapping[str, str] | None = None,
) -> ReviewRunReport:
    """Full /repo-review entry point: selection -> single packet -> consecutive reviews."""
    live_catalog_provider = _resolve_live_catalog_provider(
        catalog, catalog_provider, routing_path=routing_path,
        interactive=interactive, target_root=target_root,
    )
    if selection is not None:
        active_catalog = catalog
        active_selection = selection
    else:
        active_catalog = catalog if catalog is not None else live_catalog_provider()
        active_selection = rs.run_selection_flow(
            active_catalog, interactive=interactive, responder=responder,
            host_provider=host_provider, fresh_session_levels=fresh_session_levels,
        )
    if not active_selection.confirmed or not active_selection.reviewers:
        return rrt.not_started_report(active_selection, trust_mode)

    try:
        packet = rp.build_evidence_packet(
            target_root, active_selection, trust_mode=trust_mode,
            check_commands=check_commands, user_cases=user_cases,
        )
    except KeyboardInterrupt:
        return rrt.interrupted_before_packet_report(active_selection, trust_mode)

    measured_inventory_runs = 1 if packet.inventory else 0
    measured_checks_runs = rrt.count_executed_checks(packet)
    live_policy_provider = _resolve_live_policy_provider(
        policy, policy_provider, routing_path=routing_path,
        target_root=target_root, current_only=is_current_only_selection(active_selection),
    )
    effective_glm_profile = (
        glm_profile if glm_profile is not None
        else (active_catalog.glm_profile if active_catalog is not None else None)
    )
    return execute_frozen_review(
        active_selection, packet, active_catalog, policy,
        catalog_provider=live_catalog_provider, policy_provider=live_policy_provider,
        executables=executables, glm_profile=effective_glm_profile,
        claude_config_dir=claude_config_dir, codex_home=codex_home,
        host_session=host_session, isolated_host_session=isolated_host_session,
        coordinator_session_id=coordinator_session_id,
        inventory_runs=measured_inventory_runs, checks_runs=measured_checks_runs,
        timeout_seconds=timeout_seconds, max_output_bytes=max_output_bytes,
        cancel_event=cancel_event, parent_env=parent_env,
    )


def _run_cli_with_sigint(
    args: argparse.Namespace,
    *,
    active_catalog: rm.ModelCatalog,
    live_catalog: Callable[[], rm.ModelCatalog],
    active_selection: rs.SelectionOutcome,
    interactive: bool,
) -> ReviewRunReport:
    """Run review from CLI, turning the first SIGINT into cancel_event and preserving results."""
    cancel_event = threading.Event()
    prev_sigint: Any = None
    installed = False
    if threading.current_thread() is threading.main_thread():
        prev_sigint = signal.getsignal(signal.SIGINT)
        if prev_sigint is not signal.SIG_IGN:
            def _handle_sigint(signum: int, frame: Any) -> None:
                if not cancel_event.is_set():
                    cancel_event.set()
                    sys.stderr.write("\nInterrupt received; stopping active review and preserving results...\n")
                    sys.stderr.flush()
                    return
                if callable(prev_sigint):
                    prev_sigint(signum, frame)
                raise KeyboardInterrupt

            signal.signal(signal.SIGINT, _handle_sigint)
            installed = True
    try:
        try:
            return run_review(
                args.repo, catalog=active_catalog, catalog_provider=live_catalog,
                selection=active_selection, routing_path=args.routing,
                host_provider=args.host_provider, trust_mode=args.trust_mode,
                glm_profile=active_catalog.glm_profile,
                interactive=interactive, cancel_event=cancel_event,
            )
        except KeyboardInterrupt:
            return rrt.interrupted_before_packet_report(active_selection, args.trust_mode)
    finally:
        if installed:
            signal.signal(signal.SIGINT, prev_sigint)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run consecutive isolated /repo-review passes.")
    parser.add_argument("repo", nargs="?", default=".", help="Target repository path")
    parser.add_argument("--routing", default=None, help="Path to trusted model-routing.yaml")
    parser.add_argument("--host-provider", default=None, help="Host provider name (ordered first)")
    parser.add_argument("--trust-mode", choices=("untrusted", "trusted"), default="untrusted")
    parser.add_argument("--unattended", action="store_true", help="Non-interactive current-only default")
    parser.add_argument("--format", choices=("json", "summary"), default="json")
    parser.add_argument(
        "--packet-out",
        default=None,
        help="Optional private path outside the target repository to save the original evidence packet JSON.",
    )
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="Print per-provider egress verdicts (and the opt-in entry for a refusal) and exit; asks nothing.",
    )
    args = parser.parse_args(argv)
    if args.preflight:
        routing = args.routing or rrparser.find_default_routing_path()
        result = rpre.run(args.repo, str(routing) if routing else None)
        print(json.dumps(result, indent=2))
        return 1 if "error" in result else 0
    if args.packet_out:
        rio.validate_private_output_path(args.packet_out, args.repo, label="packet")
    interactive = not args.unattended
    live_catalog = _make_default_catalog_provider(args.routing, interactive, args.repo)
    try:
        active_catalog = live_catalog()
        active_selection = rs.run_selection_flow(
            active_catalog, interactive=interactive, host_provider=args.host_provider,
        )
    except KeyboardInterrupt:
        cancelled = rs._cancelled_outcome(
            "current_session", ("Selection interrupted before completion. Review cancelled.",), ()
        )
        report = rrt.not_started_report(cancelled, args.trust_mode)
    else:
        if not active_selection.confirmed or not active_selection.reviewers:
            report = rrt.not_started_report(active_selection, args.trust_mode)
        elif is_current_only_selection(active_selection):
            report = rrt.host_handoff_report(active_selection, args.trust_mode)
        else:
            report = _run_cli_with_sigint(
                args, active_catalog=active_catalog, live_catalog=live_catalog,
                active_selection=active_selection, interactive=interactive,
            )
    if args.packet_out and report.packet is not None:
        rio.write_private_json(report.packet, args.packet_out, args.repo, prefix=".rr-packet-", label="packet")
    if args.format == "summary":
        print(
            f"status={report.status} mode={report.execution_mode} completed={report.completed_count}/"
            f"{len(report.confirmed_order)} stale={report.stale} verdict_issued={report.verdict_issued}"
        )
    else:
        print(json.dumps(report.to_dict(), indent=2))
    return 0 if report.status in {RUN_STATUS_COMPLETED, RUN_STATUS_PARTIAL, RUN_STATUS_HOST_HANDOFF} else 1


if __name__ == "__main__":
    raise SystemExit(main())
