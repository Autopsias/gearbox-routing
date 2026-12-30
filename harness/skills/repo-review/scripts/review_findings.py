#!/usr/bin/env python3
"""review_findings.py — verify, deduplicate, report, and consume /repo-review findings.

Stdlib-only. Turns recorded multi-model review replies into a verified human
Good / Bad / Ugly report, an optional private machine-readable JSON handoff,
and revalidated planning inputs with zero automatic command execution or plan
writes.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

import review_findings_checks as rfchk
import review_findings_consumer as rfc
import review_findings_plans as rfp
import review_findings_report as rfr
import review_findings_types as rft
import review_findings_validate as rfv
import review_findings_verifiers as rfver

SourceVerdict = rfv.SourceVerdict
SourceVerifier = rfv.SourceVerifier
write_handoff_private = rfp.write_handoff_private
render_human_report = rfr.render_human_report
discover_active_plans = rfp.discover_active_plans
prepare_plan_inputs = rfc.prepare_plan_inputs


def _to_mapping(obj: Any) -> dict[str, Any]:
    if hasattr(obj, "to_dict"):
        data = obj.to_dict()
        return data if isinstance(data, dict) else {}
    return dict(obj) if isinstance(obj, Mapping) else {}


def _extract_str(raw: Mapping[str, Any], key: str, fallback: str) -> str:
    val = raw.get(key)
    return val.strip() if isinstance(val, str) and val.strip() else fallback


def _extract_str_tuple(raw: Mapping[str, Any], key: str) -> tuple[str, ...]:
    val = raw.get(key)
    if not isinstance(val, list):
        return ()
    return tuple(item.strip() for item in val if isinstance(item, str) and item.strip())


def _safe_pos(val: Any) -> int:
    return val if isinstance(val, int) and not isinstance(val, bool) else 0


def _build_validated_claim(
    raw: Mapping[str, Any],
    rec: Mapping[str, Any],
    res: Mapping[str, Any],
    locations: tuple[rft.CitedLocation, ...],
    cited_checks: tuple[str, ...],
    verdict: rfv.SourceVerdict,
    from_verifier: bool = False,
) -> rfv.ValidatedClaim:
    title = _extract_str(raw, "title", "Untitled finding")
    recommendation = _extract_str(raw, "recommendation", "")
    _cause, _behavior, cause_key, behavior_key, stance = rft.extract_claim_identity(raw)
    return rfv.ValidatedClaim(
        reviewer_position=_safe_pos(rec.get("position", 0)),
        destination_provider=str(rec.get("destination_provider", "unknown")),
        requested_model=str(res.get("requested_model", rec.get("canonical_model_id", "unknown"))),
        observed_model=res.get("observed_model") if isinstance(res.get("observed_model"), str) else None,
        requested_thinking_level=res.get("requested_thinking_level"),
        observed_thinking_level=res.get("observed_thinking_level"),
        model_confirmation=str(res.get("model_confirmation", "unknown")),
        thinking_level_confirmation=str(res.get("thinking_level_confirmation", "unknown")),
        raw_finding_id=_extract_str(raw, "id", "unknown"),
        severity=_extract_str(raw, "severity", "medium").lower(),
        dimension=rft.canonical_dimension_name(_extract_str(raw, "dimension", "Code quality")),
        title=title,
        evidence=_extract_str(raw, "evidence", ""),
        recommendation=recommendation,
        user_impact=_extract_str(raw, "user_impact", f"Impacts reliability in {locations[0].path}."),
        expected_behavior=_extract_str(raw, "expected_behavior", "Behavior matches documented contract and guards."),
        actual_behavior=_extract_str(raw, "actual_behavior", _behavior.strip() or title),
        minimal_fix=_extract_str(raw, "minimal_fix", recommendation),
        dependencies=_extract_str_tuple(raw, "dependencies"),
        risk=_extract_str(raw, "risk", "Low regression risk if scoped to the cited path with unit tests."),
        acceptance_test=_extract_str(raw, "acceptance_test", f"Add targeted regression test covering {locations[0].format()}."),
        cause_key=cause_key,
        behavior_key=behavior_key,
        stance=stance,
        locations=locations,
        cited_checks=cited_checks,
        claimed_snippet=raw.get("claimed_snippet") if isinstance(raw.get("claimed_snippet"), str) else None,
        evidence_level=verdict.evidence_level if verdict.evidence_level in rft.VALID_EVIDENCE_LEVELS else "E0",
        verified_by=verdict.verified_by,
        verification_detail=verdict.detail,
        discriminating_check=verdict.discriminating_check,
        from_verifier=from_verifier,
    )


def _claim_to_provenance(c: rfv.ValidatedClaim) -> rft.ReviewerProvenance:
    return rft.ReviewerProvenance(
        c.reviewer_position, c.destination_provider, c.requested_model, c.observed_model,
        c.requested_thinking_level, c.observed_thinking_level, c.model_confirmation,
        c.thinking_level_confirmation, c.raw_finding_id, c.severity, c.title,
    )


def _validate_single_finding(
    raw: Any,
    idx: int,
    rec: Mapping[str, Any],
    res: Mapping[str, Any],
    pos: int,
    model_id: str,
    target_root: Path,
    executed_checks: rfchk.CheckIndex,
    conclusive_checks: rfchk.CheckIndex,
    all_packet_checks: rfchk.CheckIndex,
    allowed_files: set[str],
    expected_hashes: Mapping[str, str],
    file_cache: dict[str, tuple[str, ...]],
    source_verifier: SourceVerifier | None,
    packet_digest: str,
    snapshot_digest: str,
) -> tuple[str, rfv.ValidatedClaim | rft.RejectedClaim]:
    raw_id = str(raw.get("id", f"idx-{idx}")) if isinstance(raw, Mapping) else f"idx-{idx}"
    ok_f, f_err = rfv.validate_finding_shape(raw)
    if not ok_f or not isinstance(raw, Mapping):
        return "rejected", rft.RejectedClaim(pos, model_id, raw_id, "invalid_finding_shape", f_err or "invalid")
    raw_id = raw["id"].strip()
    hostile = rfv.detect_hostile_instruction(raw)
    if hostile:
        return "rejected", rft.RejectedClaim(pos, model_id, raw_id, "hostile_instruction", hostile)
    locs, loc_err = rfv.validate_cited_locations(
        raw, target_root, file_cache, allowed_files=allowed_files, expected_hashes=expected_hashes,
    )
    if loc_err or not locs:
        return "rejected", rft.RejectedClaim(pos, model_id, raw_id, "invalid_or_oob_location", loc_err or "missing")
    cited_checks, chk_err = rfv.validate_cited_checks(raw, executed_checks, all_packet_checks=all_packet_checks)
    if chk_err:
        return "rejected", rft.RejectedClaim(pos, model_id, raw_id, "invented_check", chk_err)
    verify_view = rfver.build_verification_view(
        raw, pos, model_id, raw_id, locs, packet_digest=packet_digest, snapshot_digest=snapshot_digest,
    )
    verdict, from_verifier = rfv.verify_claim_against_source(
        verify_view, locs, cited_checks, target_root, file_cache, source_verifier,
        conclusive_checks=conclusive_checks,
    )
    if verdict.status == "rejected":
        return "rejected", rft.RejectedClaim(pos, model_id, raw_id, "source_disproved", verdict.detail)
    claim = _build_validated_claim(raw, rec, res, locs, cited_checks, verdict, from_verifier=from_verifier)
    return ("unresolved" if verdict.status == "unresolved" else "confirmed"), claim


def _process_reviewer_records(
    records: Sequence[Mapping[str, Any]],
    target_root: Path,
    executed_checks: rfchk.CheckIndex,
    conclusive_checks: rfchk.CheckIndex,
    all_packet_checks: rfchk.CheckIndex,
    allowed_files: set[str],
    expected_hashes: Mapping[str, str],
    file_cache: dict[str, tuple[str, ...]],
    source_verifier: SourceVerifier | None,
    packet_digest: str,
    snapshot_digest: str,
) -> tuple[list[rfv.ValidatedClaim], list[rfv.ValidatedClaim], list[rft.RejectedClaim], set[str], int]:
    confirmed_claims: list[rfv.ValidatedClaim] = []
    unresolved_claims: list[rfv.ValidatedClaim] = []
    rejected: list[rft.RejectedClaim] = []
    covered_dims: set[str] = set()
    valid_completed = 0

    for rec in records:
        raw_res = rec.get("result")
        res: Mapping[str, Any] = raw_res if isinstance(raw_res, Mapping) else {}
        if str(res.get("status", "")) != "completed":
            continue
        pos = _safe_pos(rec.get("position", 0))
        model_id = str(res.get("requested_model", rec.get("canonical_model_id", "unknown")))
        if rec.get("pre_snapshot_ok") is False or rec.get("post_snapshot_ok") is False:
            rejected.append(rft.RejectedClaim(pos, model_id, "<payload>", "stale_reviewer_snapshot", "snapshot check failed"))
            continue
        payload = res.get("review_payload")
        ok_shape, shape_err = rfv.validate_payload_shape(payload)
        if not ok_shape or not isinstance(payload, Mapping):
            rejected.append(rft.RejectedClaim(pos, model_id, "<payload>", "invalid_response_shape", shape_err or "invalid"))
            continue
        payload_hostile = rfv.detect_hostile_instruction(
            {"summary": payload.get("summary"), "dimensions_covered": payload.get("dimensions_covered")}
        )
        if payload_hostile:
            rejected.append(rft.RejectedClaim(pos, model_id, "<payload>", "hostile_instruction", payload_hostile))
            continue
        valid_completed += 1
        for dim in payload.get("dimensions_covered", []):
            covered_dims.add(dim.strip())
        for idx, raw in enumerate(payload.get("findings", [])):
            kind, item = _validate_single_finding(
                raw, idx, rec, res, pos, model_id, target_root,
                executed_checks, conclusive_checks, all_packet_checks,
                allowed_files, expected_hashes, file_cache, source_verifier, packet_digest, snapshot_digest,
            )
            if kind == "rejected" and isinstance(item, rft.RejectedClaim):
                rejected.append(item)
            elif kind == "unresolved" and isinstance(item, rfv.ValidatedClaim):
                unresolved_claims.append(item)
            elif isinstance(item, rfv.ValidatedClaim):
                confirmed_claims.append(item)
    return confirmed_claims, unresolved_claims, rejected, covered_dims, valid_completed


def _location_group_key(locations: Sequence[rft.CitedLocation]) -> tuple[rft.LocationTuple, ...]:
    return rft.canonical_location_tuples(locations)


def _dispute_outcome(
    confirmed: Sequence[rfv.ValidatedClaim],
    unresolved: Sequence[rfv.ValidatedClaim],
) -> str:
    """Return 'unresolved', 'settled_defect', 'settled_no_defect', or 'no_dispute'."""
    stances = {c.stance for c in (*confirmed, *unresolved)}
    confirmed_defects = [c for c in confirmed if c.stance == "defect"]
    confirmed_nodefects = [c for c in confirmed if c.stance == "no_defect"]
    if len(stances) <= 1:
        if stances == {"no_defect"}:
            return "settled_no_defect"
        return "no_dispute" if confirmed_defects else "unresolved"
    defect_settled = any(
        c.from_verifier and rft.EVIDENCE_LEVEL_ORDER.get(c.evidence_level, 0) >= 2
        for c in confirmed_defects
    )
    nodefect_settled = any(
        c.from_verifier and rft.EVIDENCE_LEVEL_ORDER.get(c.evidence_level, 0) >= 2
        for c in confirmed_nodefects
    )
    if defect_settled and not nodefect_settled:
        return "settled_defect"
    if nodefect_settled and not defect_settled:
        return "settled_no_defect"
    return "unresolved"


def _group_and_resolve(
    confirmed_claims: Sequence[rfv.ValidatedClaim],
    unresolved_claims: Sequence[rfv.ValidatedClaim],
    active_plans: Sequence[Mapping[str, Any]],
) -> tuple[tuple[rft.VerifiedIssue, ...], tuple[rft.OpenQuestion, ...]]:
    grouped: dict[tuple[tuple[tuple[str, int, int], ...], str, str], list[tuple[rfv.ValidatedClaim, bool]]] = defaultdict(list)
    for claim in confirmed_claims:
        grouped[(_location_group_key(claim.locations), claim.cause_key, claim.behavior_key)].append((claim, False))
    for claim in unresolved_claims:
        grouped[(_location_group_key(claim.locations), claim.cause_key, claim.behavior_key)].append((claim, True))

    issues: list[rft.VerifiedIssue] = []
    questions: list[rft.OpenQuestion] = []
    for (_, cause_key, behavior_key), entries in grouped.items():
        claims = [c for c, _ in entries]
        confirmed = [c for c, unres in entries if not unres]
        unresolved = [c for c, unres in entries if unres]
        outcome = _dispute_outcome(confirmed, unresolved)
        primary_any = sorted(claims, key=lambda c: (rft.SEVERITY_ORDER.get(c.severity, 9), c.reviewer_position))[0]
        issue_id = rft.compute_stable_issue_id(primary_any.locations, cause_key, behavior_key)
        provenance = tuple(_claim_to_provenance(c) for c in sorted(claims, key=lambda c: c.reviewer_position))

        if outcome == "unresolved":
            disc = next((c.discriminating_check for c in claims if c.discriminating_check), None)
            if not disc:
                disc = f"Run a targeted read-only verification test on {primary_any.locations[0].format()} to confirm expected vs actual behavior."
            questions.append(rft.OpenQuestion(
                id=issue_id,
                title=primary_any.title,
                dimension=primary_any.dimension,
                locations=primary_any.locations,
                conflicting_claims=tuple(
                    {
                        "reviewer_position": c.reviewer_position,
                        "reviewer_model": c.requested_model,
                        "stance": c.stance,
                        "severity": c.severity,
                        "summary": c.evidence,
                    }
                    for c in claims
                ),
                discriminating_check=disc,
                provenance=provenance,
            ))
            continue
        if outcome == "settled_no_defect":
            continue

        confirmed_defects = [c for c in confirmed if c.stance == "defect"]
        if not confirmed_defects:
            continue
        primary = sorted(confirmed_defects, key=lambda c: (rft.SEVERITY_ORDER.get(c.severity, 9), c.reviewer_position))[0]
        # Evidence level is strictly the maximum verified level — NEVER boosted by agreement count.
        best_claim = max(confirmed_defects, key=lambda c: rft.EVIDENCE_LEVEL_ORDER.get(c.evidence_level, 0))
        likely_files = tuple(sorted({loc.path for c in confirmed_defects for loc in c.locations}))
        deps = tuple(sorted({d for c in confirmed_defects for d in c.dependencies}))
        dispute_note = (
            f"Dispute between reviewers settled by {best_claim.verified_by}: {best_claim.verification_detail}"
            if outcome == "settled_defect"
            else None
        )
        plan_links = rfp.match_issue_to_plans(
            likely_files, primary.title, active_plans,
            cause_key=cause_key, behavior_key=behavior_key, issue_id=issue_id,
        )
        all_defect_claims = [c for c in claims if c.stance == "defect"]
        agreement_count = len({(c.reviewer_position, c.requested_model) for c in all_defect_claims})
        issues.append(rft.VerifiedIssue(
            id=issue_id,
            title=primary.title,
            dimension=primary.dimension,
            severity=primary.severity,
            action_group=rft.default_action_group(primary.severity, primary.dimension, primary.title),
            priority_label=rft.default_priority_label(primary.severity),
            user_impact=primary.user_impact,
            expected_behavior=primary.expected_behavior,
            actual_behavior=primary.actual_behavior,
            evidence=primary.evidence,
            evidence_level=best_claim.evidence_level,
            verified_by=best_claim.verified_by,
            minimal_fix=primary.minimal_fix,
            likely_files=likely_files,
            locations=primary.locations,
            dependencies=deps,
            risk=primary.risk,
            acceptance_test=primary.acceptance_test,
            provenance=provenance,
            agreement_count=agreement_count,
            is_singleton=(agreement_count == 1),
            cause_key=cause_key,
            behavior_key=behavior_key,
            dispute_resolution=dispute_note,
            existing_plan_links=plan_links,
            status="confirmed",
            claimed_snippet=primary.claimed_snippet,
        ))

    issues.sort(key=lambda i: (rft.SEVERITY_ORDER.get(i.severity, 9), i.id))
    questions.sort(key=lambda q: q.id)
    return tuple(issues), tuple(questions)


def synthesize_findings(
    target_root: Path | str,
    packet: Any,
    run_report: Any,
    *,
    source_verifier: SourceVerifier | None = None,
    good_items: Sequence[str] = (),
    active_plans: Sequence[Mapping[str, Any]] | None = None,
) -> rft.ReviewHandoff:
    """Validate, verify, deduplicate, and synthesize recorded reviewer replies."""
    root = Path(os.path.realpath(str(target_root)))
    report_dict = _to_mapping(run_report)
    packet_dict = _to_mapping(packet if packet is not None else report_dict.get("packet"))
    if report_dict.get("stale") is True or str(report_dict.get("status", "")).strip().lower() == "stale":
        raise ValueError(f"stale_run_report: {report_dict.get('stale_reason') or 'stale'}")
    records = [r for r in report_dict.get("records", []) if isinstance(r, Mapping)]
    packet_digest, snapshot_digest = rfv.validate_packet_and_report_digests(packet_dict, report_dict, records)
    raw_checks = [c for c in packet_dict.get("checks", []) if isinstance(c, Mapping)]
    executed_checks = [c for c in raw_checks if str(c.get("status", "")).lower() in rfchk.EXECUTED_STATUSES]
    executed_index = rfv.build_executed_check_index(raw_checks)
    conclusive_index = rfv.build_conclusive_check_index(raw_checks)
    all_packet_checks = rfv.build_all_packet_check_index(raw_checks)

    reviewed_files, revision = rfv.normalize_packet_files_and_hashes(packet_dict)
    if revision.get("stale") is True or revision.get("git_error") or revision.get("walk_error"):
        raise ValueError("stale_packet_revision")
    raw_hashes = revision.get("file_hashes")
    file_hashes: dict[str, str] = dict(raw_hashes) if isinstance(raw_hashes, Mapping) else {}
    file_cache: dict[str, tuple[str, ...]] = {}
    hash_err = rfv.verify_and_cache_file_hashes(root, file_hashes, file_cache)
    if hash_err is not None:
        raise ValueError(f"packet_file_verification_failed:{hash_err}")
    # A file added after the review changes no recorded hash; only the git state shows it.
    if revision.get("is_git") is True and (git_err := rfc.check_git_staleness(revision, root)) is not None:
        raise ValueError(f"stale_packet_revision:{git_err}")
    allowed_files = set(reviewed_files)

    missing_reviews = [m for m in report_dict.get("missing_reviews", []) if isinstance(m, Mapping)]
    reviewers, failures, total_elapsed, total_cost = rfr.collect_telemetry(records, missing_reviews)
    withheld_reason = rfr.check_run_verdict_withheld(report_dict, records)
    confirmed_claims: list[rfv.ValidatedClaim] = []
    unresolved_claims: list[rfv.ValidatedClaim] = []
    rejected: list[rft.RejectedClaim] = []
    covered_dims: set[str] = set()
    if withheld_reason is None:
        confirmed_claims, unresolved_claims, rejected, covered_dims, valid_completed = _process_reviewer_records(
            records, root, executed_index, conclusive_index, all_packet_checks,
            allowed_files, file_hashes, file_cache, source_verifier, packet_digest, snapshot_digest,
        )
        if valid_completed == 0:
            withheld_reason = "no_valid_completed_reviewers"

    if withheld_reason is not None:
        issues: tuple[rft.VerifiedIssue, ...] = ()
        questions: tuple[rft.OpenQuestion, ...] = ()
        covered_dims, final_good = set(), ()
        scorecard = rfr.build_no_verdict_scorecard(withheld_reason)
    else:
        plans = tuple(active_plans) if active_plans is not None else rfp.discover_active_plans(root)
        issues, questions = _group_and_resolve(confirmed_claims, unresolved_claims, plans)
        final_good = tuple(good_items)
        scorecard = rfr.build_scorecard(
            issues, covered_dims, executed_checks, packet_dict=packet_dict, failures=failures,
        )

    coverage_gaps = rfr.compute_coverage_gaps(packet_dict, covered_dims, failures)
    singletons = sum(1 for i in issues if i.is_singleton)
    plan_matches = tuple({"issue_id": i.id, "links": list(i.existing_plan_links)} for i in issues if i.existing_plan_links)
    human_summary = rfr.build_human_summary(
        verdict_withheld_reason=withheld_reason, issues=issues, questions=questions, rejected=rejected,
        singletons=singletons, executed_checks=executed_checks, coverage_gaps=coverage_gaps, failures=failures,
    )
    return rft.ReviewHandoff(
        schema_version=rft.SCHEMA_VERSION, generated_at=rft.utc_now_iso(), target_root=str(root),
        revision=revision, packet_digest=packet_digest, snapshot_digest=snapshot_digest,
        reviewed_files=reviewed_files, reviewed_dimensions=tuple(sorted(covered_dims)),
        checks_executed=tuple(dict(c) for c in executed_checks), failures=failures, reviewers=reviewers,
        total_elapsed_seconds=total_elapsed, total_known_cost_usd=total_cost,
        supported_singletons_count=singletons, good_items=final_good, issues=issues,
        open_questions=questions, rejected_claims=tuple(rejected), coverage_gaps=coverage_gaps,
        existing_plan_matches=plan_matches, scorecard=scorecard, human_summary=human_summary,
        verdict_issued=(withheld_reason is None), verdict_withheld_reason=withheld_reason,
    )


_load_json_file = rfver.load_json_object
_verifier_from_json = rfver.verifier_from_json


def _resolve_cli_packet(packet_path: str | None, rep_obj: Mapping[str, Any]) -> dict[str, Any]:
    if packet_path:
        return _load_json_file(packet_path)
    embedded = rep_obj.get("packet")
    if isinstance(embedded, dict):
        return embedded
    raise ValueError("missing_evidence_packet: pass --packet or use a run report containing 'packet'")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synthesize /repo-review findings and prepare plan inputs.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_syn = sub.add_parser("synthesize", help="Verify recorded review replies into report + optional private handoff.")
    p_syn.add_argument("target_repo", help="Target repository path (read-only).")
    p_syn.add_argument("--packet", default=None, help="Path to evidence packet JSON (defaults to embedded report.packet).")
    p_syn.add_argument("--run-report", required=True, help="Path to ReviewRunReport JSON.")
    p_syn.add_argument("--verifications", help="Optional JSON file of revision- and claim-bound verification verdicts.")
    p_syn.add_argument("--format", choices=("markdown", "json"), default="markdown")
    p_syn.add_argument("--handoff-out", help="Optional private path outside target_repo for JSON handoff.")
    p_plan = sub.add_parser("plan-inputs", help="Revalidate a saved handoff for planning without writing plan files.")
    p_plan.add_argument("target_repo", help="Target repository path (read-only).")
    p_plan.add_argument("--handoff", required=True, help="Path to saved ReviewHandoff JSON.")
    args = parser.parse_args(argv)
    if args.command == "synthesize":
        rep_obj = _load_json_file(args.run_report)
        pkt_obj = _resolve_cli_packet(args.packet, rep_obj)
        verifier = None
        if args.verifications:
            recs = [r for r in rep_obj.get("records", []) if isinstance(r, Mapping)]
            exp_pkt, exp_snap = rfv.validate_packet_and_report_digests(pkt_obj, rep_obj, recs)
            verifier = _verifier_from_json(args.verifications, expected_packet_digest=exp_pkt, expected_snapshot_digest=exp_snap)
        handoff = synthesize_findings(args.target_repo, pkt_obj, rep_obj, source_verifier=verifier)
        if args.handoff_out:
            write_handoff_private(handoff.to_dict(), args.handoff_out, args.target_repo)
        print(json.dumps(handoff.to_dict(), indent=2, sort_keys=True) if args.format == "json" else render_human_report(handoff), end="" if args.format != "json" else "\n")
        return 0 if handoff.verdict_issued else 1
    result = prepare_plan_inputs(_load_json_file(args.handoff), args.target_repo)
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    return 2 if result.stale else 0


if __name__ == "__main__":
    sys.exit(main())
