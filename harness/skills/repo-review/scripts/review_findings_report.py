#!/usr/bin/env python3
"""review_findings_report.py — human-readable Good / Bad / Ugly report renderer.

Stdlib-only. Renders a verified ReviewHandoff into plain-language Markdown
preserving The Read, Scorecard, The Good, The Bad, The Ugly, Prioritized Action
Plan, Open Questions, Coverage Gaps, Existing Plan Links, and Run Metadata.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

import review_findings_types as rft

_ACTION_GROUP_TITLES: tuple[tuple[str, str], ...] = (
    (rft.ACTION_GROUP_FIX_NOW, "Fix now"),
    (rft.ACTION_GROUP_HIGH_LEVERAGE, "High-leverage next"),
    (rft.ACTION_GROUP_DELETE_UNHOBBLE, "Delete / unhobble"),
)


def _as_dict(handoff: rft.ReviewHandoff | Mapping[str, Any]) -> Mapping[str, Any]:
    return handoff.to_dict() if isinstance(handoff, rft.ReviewHandoff) else handoff


def _format_provenance(prov_list: Sequence[Mapping[str, Any]]) -> str:
    parts: list[str] = []
    for p in prov_list:
        req = str(p.get("requested_model", "unknown"))
        obs = p.get("observed_model")
        lvl = p.get("observed_thinking_level") or p.get("requested_thinking_level") or "default"
        model_str = f"{req} (observed: {obs})" if obs and obs != req else req
        parts.append(f"{model_str} [{lvl}]")
    return ", ".join(parts) if parts else "none"


def _render_scorecard(lines: list[str], scorecard: Sequence[Mapping[str, Any]], checks: Sequence[Mapping[str, Any]]) -> None:
    lines.append("## Scorecard")
    lines.append("")
    lines.append("| Dimension | Rating | Evidence | Key signal |")
    lines.append("|---|---|---|---|")
    for row in scorecard:
        dim = row.get("dimension", "")
        rating = row.get("rating", "Partial")
        ev = row.get("evidence_level", "E0")
        sig = row.get("signal", "")
        lines.append(f"| {dim} | {rating} | {ev} | {sig} |")
    lines.append("")
    if checks:
        executed_names = [f"`{c.get('name', c.get('command', 'check'))}` ({c.get('status', 'unknown')})" for c in checks]
        lines.append(f"**Checks executed:** {', '.join(executed_names)}")
    else:
        lines.append("**Checks executed:** None (static review only, E0)")
    lines.append("")


def _render_issue_block(lines: list[str], idx: int, issue: Mapping[str, Any]) -> None:
    singleton_tag = " · supported singleton" if issue.get("is_singleton") else f" · {issue.get('agreement_count', 1)} reviewers"
    lines.append(
        f"{idx}. **[{issue.get('id')}] {issue.get('title')}** "
        f"(`{issue.get('severity')}` · `{issue.get('priority_label')}` · `{issue.get('evidence_level')}`{singleton_tag})"
    )
    lines.append(f"   - **User impact:** {issue.get('user_impact')}")
    lines.append(f"   - **Expected vs actual:** Expected {issue.get('expected_behavior')} Actual: {issue.get('actual_behavior')}")
    lines.append(f"   - **Evidence ({issue.get('verified_by')}):** {issue.get('evidence')}")
    files = ", ".join(f"`{p}`" for p in issue.get("likely_files", ())) or "none"
    lines.append(f"   - **Likely files:** {files}")
    lines.append(f"   - **Minimal fix:** {issue.get('minimal_fix')}")
    deps = ", ".join(issue.get("dependencies", ())) or "None"
    lines.append(f"   - **Dependencies / Risk:** {deps} | {issue.get('risk')}")
    lines.append(f"   - **Acceptance test (declarative, not auto-run):** {issue.get('acceptance_test')}")
    lines.append(f"   - **Provenance:** {_format_provenance(issue.get('provenance', ()))}")
    if issue.get("dispute_resolution"):
        lines.append(f"   - **Dispute settled:** {issue['dispute_resolution']}")
    plan_links = issue.get("existing_plan_links", ())
    if plan_links:
        linked = ", ".join(f"`{pl.get('plan_path')}` ({pl.get('status')})" for pl in plan_links)
        lines.append(f"   - **Existing plan links:** {linked}")


def _render_good_bad_ugly(lines: list[str], data: Mapping[str, Any]) -> None:
    no_verdict = data.get("verdict_issued") is False
    lines.append("## The Good")
    lines.append("")
    good_items = data.get("good_items", ())
    if no_verdict:
        lines.append("- No verdict issued (review did not complete).")
    elif good_items:
        for item in good_items:
            lines.append(f"- {item}")
    else:
        lines.append("- Baseline structure and read-only checks recorded in the evidence packet.")
    lines.append("")

    issues = list(data.get("issues", ()))
    ugly = [i for i in issues if i.get("severity") == "critical"]
    bad = [i for i in issues if i.get("severity") != "critical"]
    empty_label = "Not evaluated (no verdict issued)." if no_verdict else "None observed."

    lines.append("## The Bad")
    lines.append("")
    if bad and not no_verdict:
        for idx, issue in enumerate(bad, start=1):
            _render_issue_block(lines, idx, issue)
    else:
        lines.append(empty_label)
    lines.append("")

    lines.append("## The Ugly")
    lines.append("")
    if ugly and not no_verdict:
        for idx, issue in enumerate(ugly, start=1):
            _render_issue_block(lines, idx, issue)
    else:
        lines.append(empty_label)
    lines.append("")


def _render_action_plan(lines: list[str], data: Mapping[str, Any]) -> None:
    issues = data.get("issues", ())
    lines.append("## Prioritized Action Plan")
    lines.append("")
    for group_key, heading in _ACTION_GROUP_TITLES:
        grouped = [i for i in issues if i.get("action_group") == group_key]
        lines.append(f"### {heading}")
        if group_key == rft.ACTION_GROUP_HIGH_LEVERAGE and data.get("verdict_issued") is True:
            # Reviewer proposals are untrusted and do not enter the verified handoff.
            lines.append("- **10x cost reduction** — Unverified. Check for 90% lower cost per successful result "
                         "at the same load without losing performance or quality.")
            lines.append("- **10x speed** — Unverified. Check for one tenth the elapsed time or 10x throughput "
                         "at equal quality. Compare cost per successful result with the stated cost limit.")
        elif not grouped:
            lines.append("- None.")
        for item in grouped:
            lines.append(
                f"- **[{item.get('id')}]** ({item.get('priority_label')}, `{item.get('severity')}`, "
                f"`{item.get('evidence_level')}`): {item.get('minimal_fix')} — Verify: {item.get('acceptance_test')}"
            )
        lines.append("")


def _render_open_questions_and_gaps(lines: list[str], data: Mapping[str, Any]) -> None:
    questions = data.get("open_questions", ())
    lines.append("## Open Questions & Unresolved Disputes")
    lines.append("")
    if not questions:
        lines.append("None.")
    else:
        for q in questions:
            locs = ", ".join(
                f"`{loc.get('path')}:{loc.get('start_line')}`" if loc.get("start_line") else f"`{loc.get('path')}`"
                for loc in q.get("locations", ())
            )
            lines.append(f"- **[{q.get('id')}] {q.get('title')}** ({locs})")
            for claim in q.get("conflicting_claims", ()):
                lines.append(f"  - {claim.get('reviewer_model')} (`{claim.get('stance')}`): {claim.get('summary')}")
            lines.append(f"  - **Discriminating check:** {q.get('discriminating_check')}")
    lines.append("")

    gaps = data.get("coverage_gaps", ())
    rejected = data.get("rejected_claims", ())
    lines.append("## Coverage Gaps & Rejected Claims")
    lines.append("")
    if gaps:
        for g in gaps:
            lines.append(f"- **Coverage gap ({g.get('area')}):** {g.get('reason')}")
    else:
        lines.append("- No coverage gaps reported.")
    if rejected:
        lines.append(f"- **Rejected claims ({len(rejected)}):**")
        for r in rejected:
            lines.append(f"  - `{r.get('reviewer_model')}` `{r.get('raw_finding_id')}` rejected (`{r.get('reason')}`): {r.get('detail')}")
    lines.append("")


def _render_metadata(lines: list[str], data: Mapping[str, Any]) -> None:
    rev = data.get("revision", {})
    lines.append("## Run Metadata & Provenance")
    lines.append("")
    lines.append(f"- **Revision:** commit `{rev.get('head_commit') or 'non-git'}` · branch `{rev.get('branch') or 'n/a'}` · dirty `{rev.get('dirty')}` · snapshot `{str(data.get('snapshot_digest', ''))[:12]}`")
    lines.append(f"- **Reviewed files:** {len(data.get('reviewed_files', ()))} · **Dimensions covered:** {len(data.get('reviewed_dimensions', ()))}")
    lines.append(f"- **Supported singletons:** {data.get('supported_singletons_count', 0)}")
    cost = data.get("total_known_cost_usd")
    cost_str = f"${cost:.4f}" if isinstance(cost, (int, float)) else "unknown"
    lines.append(f"- **Elapsed time:** {data.get('total_elapsed_seconds', 0.0):.2f}s · **Known cost:** {cost_str}")
    lines.append("")
    lines.append("| Pos | Provider | Requested model | Observed model | Req level | Obs level | Status | Elapsed | Cost |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for r in data.get("reviewers", ()):
        dur = f"{r['duration_seconds']:.2f}s" if isinstance(r.get("duration_seconds"), (int, float)) else "n/a"
        rcost = f"${r['cost_usd']:.4f}" if isinstance(r.get("cost_usd"), (int, float)) else "unknown"
        lines.append(
            f"| {r.get('position')} | {r.get('destination_provider')} | {r.get('requested_model')} "
            f"| {r.get('observed_model') or 'unknown'} | {r.get('requested_thinking_level') or 'default'} "
            f"| {r.get('observed_thinking_level') or 'unknown'} | {r.get('status')} | {dur} | {rcost} |"
        )
    lines.append("")
    failures = data.get("failures", ())
    if failures:
        lines.append("**Failures / missing reviews:**")
        for f in failures:
            lines.append(f"- Pos {f.get('position')} `{f.get('requested_model')}` (`{f.get('status')}`): {f.get('reason')}")
        lines.append("")


def collect_telemetry(
    records: Sequence[Mapping[str, Any]],
    missing_reviews: Sequence[Mapping[str, Any]],
) -> tuple[tuple[rft.ReviewerTelemetry, ...], tuple[dict[str, Any], ...], float, float | None]:
    reviewers: list[rft.ReviewerTelemetry] = []
    failures: list[dict[str, Any]] = []
    total_elapsed = 0.0
    known_costs: list[float] = []
    seen_failed_pos: set[int] = set()
    for rec in records:
        raw_res = rec.get("result")
        res: Mapping[str, Any] = raw_res if isinstance(raw_res, Mapping) else {}
        dur = res.get("duration_seconds")
        if isinstance(dur, (int, float)) and dur >= 0:
            total_elapsed += float(dur)
        cost = res.get("cost_usd")
        if isinstance(cost, (int, float)) and cost >= 0:
            known_costs.append(float(cost))
        status = str(res.get("status", "unknown"))
        pos = int(rec.get("position", 0))
        req_model = str(res.get("requested_model", rec.get("canonical_model_id", "unknown")))
        reviewers.append(rft.ReviewerTelemetry(
            position=pos,
            destination_provider=str(rec.get("destination_provider", "unknown")),
            client=str(rec.get("client", res.get("client", "unknown"))),
            requested_model=req_model,
            observed_model=res.get("observed_model") if isinstance(res.get("observed_model"), str) else None,
            requested_thinking_level=res.get("requested_thinking_level"),
            observed_thinking_level=res.get("observed_thinking_level"),
            model_confirmation=str(res.get("model_confirmation", "unknown")),
            thinking_level_confirmation=str(res.get("thinking_level_confirmation", "unknown")),
            status=status,
            duration_seconds=float(dur) if isinstance(dur, (int, float)) else None,
            cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
            error=str(res["error"]) if res.get("error") else None,
        ))
        if status != "completed":
            seen_failed_pos.add(pos)
            failures.append({
                "position": pos,
                "requested_model": req_model,
                "status": status,
                "reason": str(res.get("error") or status),
            })
    for miss in missing_reviews:
        pos = int(miss.get("position", 0))
        if pos not in seen_failed_pos:
            failures.append({
                "position": pos,
                "requested_model": str(miss.get("canonical_model_id", "unknown")),
                "status": str(miss.get("status", "missing")),
                "reason": str(miss.get("reason", "missing_review")),
            })
    total_cost = round(sum(known_costs), 6) if known_costs else None
    return tuple(reviewers), tuple(failures), round(total_elapsed, 4), total_cost


_NO_VERDICT_RUN_STATUSES: frozenset[str] = frozenset({"failed", "not_started", "host_handoff"})


def check_run_verdict_withheld(
    report_dict: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
) -> str | None:
    """Return a non-empty reason when the run report cannot support an evaluative verdict."""
    status = str(report_dict.get("status", "")).strip().lower()
    if report_dict.get("verdict_issued") is False:
        return f"runner_verdict_withheld:{status or 'failed'}"
    if status in _NO_VERDICT_RUN_STATUSES:
        return f"run_status_{status}"
    has_completed = any(
        isinstance(rec.get("result"), Mapping)
        and str(rec["result"].get("status", "")).strip().lower() == "completed"
        for rec in records
    )
    if not has_completed:
        return "no_completed_reviewers"
    return None


def build_no_verdict_scorecard(reason: str) -> tuple[dict[str, Any], ...]:
    """Build a non-evaluative scorecard when no reviewer completed or verdict was withheld."""
    return tuple(
        {
            "dimension_id": dim_id,
            "dimension": dim_name,
            "rating": "No verdict",
            "evidence_level": "E0",
            "signal": f"No verdict issued ({reason}).",
        }
        for dim_id, dim_name in rft.CANONICAL_DIMENSIONS
    )


def build_human_summary(
    *,
    verdict_withheld_reason: str | None,
    issues: Sequence[rft.VerifiedIssue],
    questions: Sequence[rft.OpenQuestion],
    rejected: Sequence[rft.RejectedClaim],
    singletons: int,
    executed_checks: Sequence[Mapping[str, Any]],
    coverage_gaps: Sequence[rft.CoverageGap],
    failures: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Build the top-level Read summary, withholding evaluative verdicts on failed runs."""
    if verdict_withheld_reason is not None:
        return {
            "read": (
                f"No review verdict issued ({verdict_withheld_reason}): "
                f"{len(failures)} reviewer failure(s) and {len(coverage_gaps)} coverage gap(s) recorded."
            ),
            "product_verdict": "No verdict issued — no reviewer completed successfully.",
            "engineering_verdict": (
                f"No verdict issued — review failed or incomplete "
                f"({len(executed_checks)} check(s) executed; {len(failures)} reviewer failure(s))."
            ),
            "uncertainty": "Review incomplete; findings and disputes could not be evaluated.",
        }
    return {
        "read": (
            f"Verified {len(issues)} confirmed issue(s) ({singletons} supported singleton(s)), "
            f"{len(questions)} open question(s), and rejected {len(rejected)} unsupported claim(s)."
        ),
        "product_verdict": (
            "Action required before shipping."
            if any(i.severity in ("critical", "high") for i in issues)
            else "No critical product blockers verified."
        ),
        "engineering_verdict": f"{len(executed_checks)} check(s) executed; {len(coverage_gaps)} coverage gap(s) recorded.",
        "uncertainty": (
            f"{len(questions)} unresolved dispute(s) require a discriminating check."
            if questions
            else "All reported disputes resolved against source."
        ),
    }


def _collect_packet_gaps(packet_dict: Mapping[str, Any]) -> list[rft.CoverageGap]:
    gaps: list[rft.CoverageGap] = []
    for area in packet_dict.get("areas", []):
        if isinstance(area, Mapping) and int(area.get("included_files", 0)) == 0:
            omitted = int(area.get("omitted_files", 0))
            gaps.append(rft.CoverageGap(str(area.get("area", "unknown")), f"area had 0 included files ({omitted} omitted)", "packet_area"))
    for om in packet_dict.get("omissions", []):
        if isinstance(om, Mapping):
            gaps.append(rft.CoverageGap(str(om.get("path", "unknown")), str(om.get("reason", "omitted")), "packet_omission"))
    for tr in packet_dict.get("truncations", []):
        if isinstance(tr, Mapping):
            inc, orig = tr.get("included_bytes", 0), tr.get("original_bytes", 0)
            reason = str(tr.get("reason", "truncated"))
            gaps.append(rft.CoverageGap(str(tr.get("path", "unknown")), f"truncated ({inc}/{orig} bytes): {reason}", "packet_truncation"))
    for unav in packet_dict.get("unavailable_proof", []):
        if isinstance(unav, Mapping):
            gaps.append(rft.CoverageGap(str(unav.get("item", "unavailable_proof")), str(unav.get("reason", "unavailable")), "unavailable_proof"))
    for dim in packet_dict.get("dimensions", []):
        if not isinstance(dim, Mapping):
            continue
        status = str(dim.get("coverage_status", "")).strip().lower()
        raw_gaps = [str(g) for g in dim.get("gaps", []) if isinstance(g, str) and g.strip()]
        if status in ("partial", "unverified") or raw_gaps:
            detail = f"packet coverage {status or 'incomplete'}: {', '.join(raw_gaps)}" if raw_gaps else f"packet coverage {status}"
            gaps.append(rft.CoverageGap(str(dim.get("name", dim.get("id", "unknown"))), detail, "packet_dimension"))
    return gaps


def compute_coverage_gaps(
    packet_dict: Mapping[str, Any],
    covered_dims: set[str],
    failures: Sequence[Mapping[str, Any]],
) -> tuple[rft.CoverageGap, ...]:
    gaps = _collect_packet_gaps(packet_dict)
    covered_ids = {dim_id for d in covered_dims if (dim_id := rft.canonical_dimension_id(d)) is not None}
    for dim_id, dim_name in rft.CANONICAL_DIMENSIONS:
        if dim_id not in covered_ids:
            gaps.append(rft.CoverageGap(dim_name, "dimension not covered by any completed reviewer", "missing_dimension"))
    for fail in failures:
        gaps.append(rft.CoverageGap(
            f"reviewer:{fail.get('requested_model')}",
            f"missing review ({fail.get('status')}): {fail.get('reason')}",
            "reviewer_failure",
        ))
    return tuple(gaps)


def _checked_dimension_ids(executed_checks: Sequence[Mapping[str, Any]]) -> tuple[set[str], bool]:
    dim_checked: set[str] = set()
    has_conclusive = False
    for chk in executed_checks:
        if str(chk.get("status", "")).strip().lower() not in ("passed", "failed"):
            continue
        has_conclusive = True
        raw_dims = chk.get("dimensions")
        if isinstance(raw_dims, list):
            for raw_d in raw_dims:
                if (cid := rft.canonical_dimension_id(raw_d if isinstance(raw_d, str) else None)) is not None:
                    dim_checked.add(cid)
        single = chk.get("dimension")
        if (cid := rft.canonical_dimension_id(single if isinstance(single, str) else None)) is not None:
            dim_checked.add(cid)
    return dim_checked, has_conclusive


def _packet_dimension_map(packet_dict: Mapping[str, Any] | None) -> dict[str, Mapping[str, Any]]:
    if not isinstance(packet_dict, Mapping):
        return {}
    out: dict[str, Mapping[str, Any]] = {}
    for item in packet_dict.get("dimensions", []):
        if isinstance(item, Mapping):
            cid = rft.canonical_dimension_id(item.get("id") if isinstance(item.get("id"), str) else item.get("name"))
            if cid is not None:
                out[cid] = item
    return out


def _has_global_evidence_gaps(packet_dict: Mapping[str, Any] | None, failures: Sequence[Mapping[str, Any]]) -> bool:
    if failures:
        return True
    if not isinstance(packet_dict, Mapping):
        return False
    if packet_dict.get("truncations") or packet_dict.get("omissions") or packet_dict.get("unavailable_proof"):
        return True
    return any(isinstance(a, Mapping) and int(a.get("included_files", 0)) == 0 for a in packet_dict.get("areas", []))


def _resolve_clean_rating(ev: str, pkt_dim: Mapping[str, Any] | None, has_global_gaps: bool) -> tuple[str, str]:
    dim_status = str(pkt_dim.get("coverage_status", "")).strip().lower() if pkt_dim is not None else ""
    dim_gaps = bool(pkt_dim.get("gaps")) if pkt_dim is not None else False
    if ev == "E0" or has_global_gaps or dim_status in ("partial", "unverified") or dim_gaps:
        return "Partial", "No verified issues found, but missing evidence or coverage gaps prevent a Strong rating."
    return "Strong", "No verified gaps found with verified supporting evidence."


def build_scorecard(
    issues: Sequence[rft.VerifiedIssue],
    covered_dims: set[str],
    executed_checks: Sequence[Mapping[str, Any]],
    *,
    packet_dict: Mapping[str, Any] | None = None,
    failures: Sequence[Mapping[str, Any]] = (),
) -> tuple[dict[str, Any], ...]:
    """Build per-dimension scorecard without inflating evidence or issuing Strong despite missing evidence."""
    dim_checked, has_conclusive = _checked_dimension_ids(executed_checks)
    pkt_dims = _packet_dimension_map(packet_dict)
    has_global_gaps = _has_global_evidence_gaps(packet_dict, failures)
    covered_ids = {dim_id for d in covered_dims if (dim_id := rft.canonical_dimension_id(d)) is not None}
    rows: list[dict[str, Any]] = []
    for dim_id, dim_name in rft.CANONICAL_DIMENSIONS:
        dim_issues = [i for i in issues if rft.canonical_dimension_id(i.dimension) == dim_id]
        if dim_id not in covered_ids and not dim_issues:
            rows.append({
                "dimension_id": dim_id, "dimension": dim_name,
                "rating": "Partial", "evidence_level": "E0", "signal": "Not covered by completed reviewers.",
            })
            continue
        pkt_dim = pkt_dims.get(dim_id)
        pkt_tier = str(pkt_dim.get("evidence_tier", "E0")) if pkt_dim is not None else "E0"
        base_ev = "E1" if dim_id in dim_checked else (pkt_tier if has_conclusive and pkt_tier in rft.VALID_EVIDENCE_LEVELS else "E0")
        ev = max([base_ev] + [i.evidence_level for i in dim_issues], key=lambda lvl: rft.EVIDENCE_LEVEL_ORDER.get(lvl, 0))
        if any(i.severity == "critical" for i in dim_issues):
            rating, signal = "Weak", dim_issues[0].title
        elif any(i.severity == "high" for i in dim_issues):
            rating, signal = "Partial", dim_issues[0].title
        elif dim_issues:
            rating, signal = "Good", dim_issues[0].title
        else:
            rating, signal = _resolve_clean_rating(ev, pkt_dim, has_global_gaps)
        rows.append({"dimension_id": dim_id, "dimension": dim_name, "rating": rating, "evidence_level": ev, "signal": signal})
    return tuple(rows)


def render_human_report(handoff: rft.ReviewHandoff | Mapping[str, Any]) -> str:
    """Render a ReviewHandoff into the candid Good / Bad / Ugly Markdown report."""
    data = _as_dict(handoff)
    summary = data.get("human_summary", {})
    lines: list[str] = [
        "# Repository Review Report",
        "",
        "## The Read",
        "",
        str(summary.get("read", "Verified findings synthesized from recorded reviewer replies.")),
        f"- **Product verdict:** {summary.get('product_verdict', 'See scorecard.')}",
        f"- **Engineering verdict:** {summary.get('engineering_verdict', 'See scorecard.')}",
        f"- **Uncertainty:** {summary.get('uncertainty', 'None noted.')}",
        "",
    ]
    _render_scorecard(lines, data.get("scorecard", ()), data.get("checks_executed", ()))
    _render_good_bad_ugly(lines, data)
    _render_action_plan(lines, data)
    _render_open_questions_and_gaps(lines, data)
    _render_metadata(lines, data)
    return "\n".join(lines).rstrip() + "\n"
