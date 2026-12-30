#!/usr/bin/env python3
"""eval_runner.py — offline evaluation runner on the real /repo-review skill path.

Stdlib-only. Executes review_packet -> review_run -> review_findings ->
prepare_plan_inputs against temporary non-sensitive repositories from cases.json
using local replay stubs, and returns sanitized trial observations.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

_EVALS_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _EVALS_DIR.parent / "scripts"
for _p in (str(_EVALS_DIR), str(_SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import eval_fixtures as ef  # noqa: E402
import review_clients as rc  # noqa: E402
import review_clients_envelope as rce_env  # noqa: E402
import review_findings as rf  # noqa: E402
import review_findings_types as rft  # noqa: E402
import review_findings_validate as rfv  # noqa: E402
import review_models as rm  # noqa: E402
import review_packet as rp  # noqa: E402
import review_packet_types as rpt  # noqa: E402
import review_run as rr  # noqa: E402
import review_selection as rs  # noqa: E402

ARMS: tuple[str, ...] = ("single_a", "repeat_a", "single_b", "pair_ab", "pair_ba")


def load_cases_file(cases_path: Path | str) -> dict[str, Any]:
    """Load and validate cases.json strictly."""
    path = Path(cases_path)
    raw = rce_env.loads_strict_json(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("cases file must be a JSON object")
    if raw.get("schema_version") != "repo-review-eval-cases/v1":
        raise ValueError(f"unsupported cases schema_version: {raw.get('schema_version')!r}")
    cases = raw.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("cases file must contain a non-empty cases list")
    for case in cases:
        if not isinstance(case, Mapping):
            raise ValueError("each case entry must be an object")
        ef.validate_safe_identifier(str(case.get("id", "")), label="case_id")
    return raw


def _arm_plan(arm: str) -> tuple[tuple[str, str], ...]:
    """Return ordered (model_key, replay_key) sequence for an experimental arm."""
    if arm == "single_a":
        return (("model_a", "model_a_run1"),)
    if arm == "repeat_a":
        return (("model_a", "model_a_run1"), ("model_a", "model_a_run2"))
    if arm == "single_b":
        return (("model_b", "model_b"),)
    if arm == "pair_ab":
        return (("model_a", "model_a_run1"), ("model_b", "model_b"))
    if arm == "pair_ba":
        return (("model_b", "model_b"), ("model_a", "model_a_run1"))
    raise ValueError(f"unknown arm: {arm}")


def _build_selection(
    catalog: rm.ModelCatalog,
    arm_steps: Sequence[tuple[str, str]],
    models_cfg: Mapping[str, Any],
    shared_level: str,
) -> rs.SelectionOutcome:
    frozen: list[rs.FrozenReviewer] = []
    for pos, (model_key, _replay_key) in enumerate(arm_steps, start=1):
        mcfg = models_cfg[model_key]
        prov = str(mcfg["destination_provider"])
        mid = str(mcfg["canonical_model_id"])
        entry = next(e for e in catalog.providers[prov] if e.canonical_model_id == mid)
        frozen.append(
            rs.FrozenReviewer(
                position=pos,
                destination_provider=entry.destination_provider,
                canonical_model_id=entry.canonical_model_id,
                display_name=entry.display_name,
                client=entry.client,
                account_boundary=entry.account_boundary,
                thinking_level=shared_level,
                preserves_host_settings=True,
                is_fixed_level=entry.is_fixed_level,
                is_policy_recommended=entry.is_policy_recommended,
                access_verified=entry.access_verified,
            )
        )
    return rs.SelectionOutcome(
        status="confirmed",
        mode="individual",
        interactive=False,
        reviewers=tuple(frozen),
        shared_thinking_level=shared_level,
        preserves_host_settings=True,
        fresh_session_required=False,
        fresh_session_reason=None,
        usage_implications=(),
        missing_capabilities=(),
        warnings=(),
        transcript=(),
    )


def _make_eval_source_verifier(case: Mapping[str, Any]) -> rf.SourceVerifier:
    contested_by_loc: dict[tuple[str, int], dict[str, Any]] = {}
    for entry in case.get("contested_claims", []):
        contested_by_loc[(str(entry["path"]), int(entry["line"]))] = dict(entry)

    snippets_by_loc: dict[tuple[str, int], str] = {}
    for group_key in ("expected_plan_changes", "already_covered_defects"):
        for item in case.get(group_key, []):
            if item.get("snippet"):
                snippets_by_loc[(str(item["path"]), int(item["line"]))] = str(item["snippet"])

    def _verify(
        finding: Mapping[str, Any],
        _target_root: Path,
        file_cache: Mapping[str, tuple[str, ...]],
    ) -> rfv.SourceVerdict:
        binding = finding.get("_binding")
        bound_locs = binding.get("locations") if isinstance(binding, Mapping) else ()
        first_path = ""
        first_line = 0
        for item in bound_locs or ():
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                first_path = str(item[0])
                ln = item[1]
                first_line = int(ln) if isinstance(ln, int) else 0
                break
        if (first_path, first_line) in contested_by_loc:
            c = contested_by_loc[(first_path, first_line)]
            return rfv.SourceVerdict(
                status="unresolved",
                evidence_level="E0",
                detail="Contradictory reviewer claims require a discriminating check.",
                verified_by="eval_source_verifier",
                discriminating_check=str(c["discriminating_check"]),
            )
        lines = file_cache.get(first_path, ())
        if first_line < 1 or first_line > len(lines):
            return rfv.SourceVerdict(
                status="rejected",
                evidence_level="E0",
                detail=f"Cited line {first_path}:{first_line} is absent from snapshot.",
                verified_by="eval_source_verifier",
            )
        expected_snip = snippets_by_loc.get((first_path, first_line))
        if expected_snip is not None and expected_snip not in lines[first_line - 1]:
            return rfv.SourceVerdict(
                status="rejected",
                evidence_level="E0",
                detail=f"Expected snippet {expected_snip!r} missing at {first_path}:{first_line}.",
                verified_by="eval_source_verifier",
            )
        return rfv.SourceVerdict(
            status="confirmed",
            evidence_level="E2",
            detail=f"Confirmed against live fixture source at {first_path}:{first_line}.",
            verified_by="eval_source_verifier",
        )

    return _verify


def _compute_evidence_digest(packet: rp.EvidencePacket) -> str:
    """Compute recipient-independent evidence digest so paired arms verify identical inputs."""
    body = {
        "schema_version": packet.schema_version,
        "trust_mode": packet.trust_mode,
        "revision": packet.revision.to_dict(),
        "checks": [c.to_dict() for c in packet.checks],
        "user_cases": [u.to_dict() for u in packet.user_cases],
        "areas": [a.to_dict() for a in packet.areas],
        "dimensions": [d.to_dict() for d in packet.dimensions],
        "files": [f.to_dict() for f in packet.files],
        "partitions": [p.to_dict() for p in packet.partitions],
        "truncations": [t.to_dict() for t in packet.truncations],
        "omissions": [o.to_dict() for o in packet.omissions],
        "unavailable_proof": [dict(u) for u in packet.unavailable_proof],
        "max_files": packet.max_files,
    }
    return rpt.sha256_bytes(rpt.canonical_json_bytes(body))


def _build_capped_observation(
    case: Mapping[str, Any],
    arm: str,
    shared_level: str,
    cap_reason: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    return {
        "case_id": str(case["id"]),
        "scenario": str(case["scenario"]),
        "arm": arm,
        "execution_mode": "offline_replay",
        "replay_stub_used": True,
        "shared_thinking_level": shared_level,
        "trial_limits": {"timeout_seconds": float(timeout_seconds), "max_files": None},
        "status": "capped",
        "capped": True,
        "cap_reason": cap_reason,
        "packet_digest": None,
        "evidence_digest": None,
        "snapshot_digest": None,
        "nested_projects_detected": [],
        "elapsed_seconds": 0.0,
        "known_cost_usd": 0.0,
        "unknown_cost_reviewers": 0,
        "reviewer_results": [],
        "raw_findings_count": 0,
        "verified_issues": [],
        "plan_items": [],
        "excluded_items": [],
        "open_questions": [],
        "rejected_claims_count": 0,
        "reviewed_dimensions": [],
        "duplicates_collapsed": 0,
        "errors_count": 0,
        "skipped_reviewers_count": 0,
        "excluded_provider_bytes_sent": 0,
    }


def _summarize_trial_observation(
    case: Mapping[str, Any],
    arm: str,
    shared_level: str,
    timeout_seconds: float,
    packet: rp.EvidencePacket,
    run_report: rr.ReviewRunReport,
    handoff: rft.ReviewHandoff,
    plan_inputs: rft.PlanInputsResult,
) -> dict[str, Any]:
    raw_findings = 0
    errors_count = 0
    skipped_count = 0
    capped = run_report.status == rr.RUN_STATUS_STOPPED_LIMIT
    cap_reason = run_report.stopped_reason if capped else None
    unknown_cost_reviewers = 0
    known_cost = 0.0
    excluded_bytes = 0
    reviewer_rows: list[dict[str, Any]] = []

    for rec in run_report.records:
        res = rec.result
        if res.status == rc.STATUS_COMPLETED and isinstance(res.review_payload, Mapping):
            raw_findings += len(res.review_payload.get("findings", []))
            if res.cost_usd is None:
                unknown_cost_reviewers += 1
            else:
                known_cost += float(res.cost_usd)
        elif res.status == rc.STATUS_REFUSED:
            skipped_count += 1
            if not case.get("allow_openai", True) and rec.destination_provider == "openai":
                excluded_bytes += int(res.bytes_sent)
        elif res.status == rc.STATUS_QUOTA_REFUSED:
            capped = True
            cap_reason = res.error or "quota_refused"
        else:
            errors_count += 1

        reviewer_rows.append({
            "position": rec.position,
            "provider": rec.destination_provider,
            "model": rec.canonical_model_id,
            "observed_model": res.observed_model,
            "requested_thinking_level": res.requested_thinking_level,
            "observed_thinking_level": res.observed_thinking_level,
            "status": res.status,
            "model_confirmation": res.model_confirmation,
            "thinking_level_confirmation": res.thinking_level_confirmation,
            "duration_seconds": res.duration_seconds,
            "cost_usd": res.cost_usd,
            "bytes_sent": res.bytes_sent,
            "process_started": res.process_started,
            "error": res.error,
        })

    duplicates_collapsed = sum(max(0, issue.agreement_count - 1) for issue in handoff.issues)
    return {
        "case_id": str(case["id"]),
        "scenario": str(case["scenario"]),
        "arm": arm,
        "execution_mode": "offline_replay",
        "replay_stub_used": True,
        "shared_thinking_level": shared_level,
        "trial_limits": {"timeout_seconds": float(timeout_seconds), "max_files": int(packet.max_files)},
        "status": run_report.status,
        "capped": capped,
        "cap_reason": cap_reason,
        "packet_digest": packet.packet_digest,
        "evidence_digest": _compute_evidence_digest(packet),
        "snapshot_digest": packet.revision.snapshot_digest,
        "nested_projects_detected": list(packet.revision.nested_projects),
        "elapsed_seconds": round(float(handoff.total_elapsed_seconds), 6),
        "known_cost_usd": round(known_cost, 6),
        "unknown_cost_reviewers": unknown_cost_reviewers,
        "reviewer_results": reviewer_rows,
        "raw_findings_count": raw_findings,
        "verified_issues": [i.to_dict() for i in handoff.issues],
        "plan_items": [p.to_dict() for p in plan_inputs.plan_items],
        "excluded_items": [e.to_dict() for e in plan_inputs.excluded_items],
        "open_questions": [q.to_dict() for q in handoff.open_questions],
        "rejected_claims_count": len(handoff.rejected_claims),
        "reviewed_dimensions": list(handoff.reviewed_dimensions),
        "duplicates_collapsed": duplicates_collapsed,
        "errors_count": errors_count,
        "skipped_reviewers_count": skipped_count,
        "excluded_provider_bytes_sent": excluded_bytes,
    }


def _run_single_arm(
    case: Mapping[str, Any],
    repo: Path,
    work_dir: Path,
    arm: str,
    catalog: rm.ModelCatalog,
    models_cfg: Mapping[str, Any],
    shared_level: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    arm_steps = _arm_plan(arm)
    selection = _build_selection(catalog, arm_steps, models_cfg, shared_level)
    packet = rp.build_evidence_packet(repo, selection, trust_mode="untrusted")

    safe_id = ef.validate_safe_identifier(str(case.get("id", "")), label="case_id")
    safe_arm = ef.validate_safe_identifier(arm, label="arm")
    allow_openai = bool(case.get("allow_openai", True))
    live_catalog = catalog if allow_openai else ef.build_eval_catalog(include_openai=False)
    policy = ef.build_trusted_policy(
        ef.contained_subdir(work_dir, f"policy-{safe_id}-{safe_arm}", label="policy_dir"),
        repo,
        allow_openai=allow_openai,
    )
    replay = case["offline_replay"]
    claude_q: list[dict[str, Any]] = []
    codex_q: list[dict[str, Any]] = []
    for model_key, replay_key in arm_steps:
        mcfg = models_cfg[model_key]
        client = str(mcfg["client"])
        mid = str(mcfg["canonical_model_id"])
        if client == "claude":
            claude_q.append(ef.claude_stub_spec(replay[replay_key], mid, shared_level))
        elif client == "codex":
            codex_q.append(ef.codex_stub_spec(replay[replay_key], mid, shared_level))

    stub_dir = ef.contained_subdir(work_dir, f"stubs-{safe_id}-{safe_arm}", label="stub_dir")
    claude_exe, _ = ef.make_queue_stub(stub_dir, "claude", claude_q)
    codex_exe, _ = ef.make_queue_stub(stub_dir, "codex", codex_q)
    executables = rc.ClientExecutables(
        claude=str(claude_exe),
        codex=str(codex_exe),
        allow_explicit_paths=True,
    )

    run_report = rr.execute_frozen_review(
        selection,
        packet,
        live_catalog,
        policy,
        catalog_provider=lambda: live_catalog,
        policy_provider=lambda: policy,
        executables=executables,
        timeout_seconds=timeout_seconds,
    )
    verifier = _make_eval_source_verifier(case)
    handoff = rf.synthesize_findings(repo, packet, run_report, source_verifier=verifier)
    plan_inputs = rf.prepare_plan_inputs(handoff, repo)
    return _summarize_trial_observation(
        case, arm, shared_level, timeout_seconds, packet, run_report, handoff, plan_inputs
    )


def run_offline_comparison(
    cases_data: Mapping[str, Any],
    *,
    arms: Sequence[str] = ARMS,
    max_cost_usd: float | None = None,
    max_trials: int | None = None,
    timeout_seconds: float = 30.0,
    existing_repos: Mapping[str, Path] | None = None,
) -> dict[str, Any]:
    """Run offline comparison across all cases and arms on the real /repo-review path."""
    shared_level = str(cases_data.get("shared_thinking_level", "high"))
    models_cfg = cases_data["models"]
    catalog = ef.build_eval_catalog()
    trials: list[dict[str, Any]] = []
    trials_executed = 0
    cumulative_known_cost = 0.0

    with tempfile.TemporaryDirectory(prefix="rr-eval-") as tmp:
        work_dir = Path(tmp)
        for case in cases_data["cases"]:
            cid = str(case["id"])
            repo = existing_repos[cid] if (existing_repos and cid in existing_repos) else ef.materialize_case_repo(work_dir, case)
            for arm in arms:
                if max_trials is not None and trials_executed >= max_trials:
                    trials.append(
                        _build_capped_observation(case, arm, shared_level, "max_trials_reached", timeout_seconds)
                    )
                    continue
                if max_cost_usd is not None and cumulative_known_cost >= max_cost_usd:
                    trials.append(
                        _build_capped_observation(case, arm, shared_level, "max_cost_usd_reached", timeout_seconds)
                    )
                    continue
                obs = _run_single_arm(
                    case, repo, work_dir, arm, catalog, models_cfg, shared_level, timeout_seconds
                )
                trials_executed += 1
                cumulative_known_cost += float(obs["known_cost_usd"])
                trials.append(obs)

    return {
        "schema_version": "repo-review-eval-observations/v1",
        "source_kind": "offline_replay",
        "execution_mode": "offline_replay",
        "replay_stub_used": True,
        "shared_thinking_level": shared_level,
        "limits": {
            "max_cost_usd": max_cost_usd,
            "max_trials": max_trials,
            "timeout_seconds": timeout_seconds,
        },
        "models": dict(models_cfg),
        "trials": trials,
    }
