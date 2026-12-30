#!/usr/bin/env python3
"""review_findings_consumer.py — revalidating planning consumer for /repo-review handoffs.

Stdlib-only. Revalidates a saved ReviewHandoff against the live target
repository, rejects stale records, matches active plans across worktrees,
excludes fixed or covered items, never executes supplied commands, and performs
zero automatic plan writes.
"""
from __future__ import annotations

import os
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Sequence

import review_findings_plans as rfp
import review_findings_types as rft
import review_findings_validate as rfv
import review_packet_git as rpg


def _to_mapping(obj: Any) -> dict[str, Any]:
    if hasattr(obj, "to_dict"):
        data = obj.to_dict()
        return data if isinstance(data, dict) else {}
    return dict(obj) if isinstance(obj, Mapping) else {}


_UNVERIFIED_MARKERS = rft.UNVERIFIED_MARKERS


def _collect_issue_cited_paths(issue: Mapping[str, Any], root: Path) -> tuple[set[str], str | None]:
    paths: set[str] = set()
    raw_likely = issue.get("likely_files")
    if isinstance(raw_likely, list):
        for entry in raw_likely:
            if not isinstance(entry, str) or not entry.strip():
                return set(), "invalid_likely_file_entry"
            clean, err = rfv._validate_rel_path(entry.strip(), root)
            if err or clean is None:
                return set(), f"invalid_cited_file:{entry}"
            paths.add(clean)
    for key in ("locations", "paths"):
        raw_locs = issue.get(key)
        if not isinstance(raw_locs, list):
            continue
        for item in raw_locs:
            loc, perr = rfv._parse_single_location(item)
            if perr or loc is None:
                return set(), f"invalid_cited_location:{perr}"
            clean, berr = rfv._validate_rel_path(loc.path, root)
            if berr or clean is None:
                return set(), f"invalid_cited_file:{loc.path}"
            paths.add(clean)
    return paths, None


def _collect_required_hashed_files(handoff_dict: Mapping[str, Any], root: Path) -> tuple[set[str], str | None]:
    required: set[str] = set()
    if "reviewed_files" in handoff_dict and handoff_dict["reviewed_files"] is not None:
        reviewed_files = handoff_dict["reviewed_files"]
        if not isinstance(reviewed_files, list):
            return set(), "invalid_reviewed_files"
        for rel in reviewed_files:
            if not isinstance(rel, str) or not rel.strip():
                return set(), f"invalid_reviewed_file:{rel!r}"
            clean, err = rfv._validate_rel_path(rel.strip(), root)
            if err or clean is None:
                return set(), f"invalid_reviewed_file:{rel}"
            required.add(clean)
    for issue in handoff_dict.get("issues", []):
        if not isinstance(issue, Mapping):
            continue
        cited, err = _collect_issue_cited_paths(issue, root)
        if err:
            return set(), err
        required.update(cited)
    return required, None


def _check_file_hashes_staleness(
    revision: Mapping[str, Any],
    handoff_dict: Mapping[str, Any],
    root: Path,
    file_cache: dict[str, tuple[str, ...]],
) -> tuple[str | None, dict[str, str]]:
    rec_hashes = revision.get("file_hashes")
    if not isinstance(rec_hashes, Mapping) or not rec_hashes:
        return "missing_file_hashes", {}
    required, req_err = _collect_required_hashed_files(handoff_dict, root)
    if req_err:
        return req_err, {}
    norm_hashes: dict[str, str] = {}
    for rel_path, expected_sha in rec_hashes.items():
        if not isinstance(rel_path, str) or not rel_path.strip() or not isinstance(expected_sha, str) or not expected_sha.strip():
            return "invalid_file_hash_entry", {}
        clean, berr = rfv._validate_rel_path(rel_path.strip(), root)
        if berr or clean is None:
            return f"invalid_file_hash_path:{rel_path}", {}
        sha_clean = expected_sha.strip()
        if clean in norm_hashes and norm_hashes[clean] != sha_clean:
            return f"conflicting_file_hash_entry:{clean}", {}
        norm_hashes[clean] = sha_clean
    for rel in sorted(required):
        if rel not in norm_hashes:
            return f"missing_file_hash:{rel}", {}
    verify_err = rfv.verify_and_cache_file_hashes(root, norm_hashes, file_cache)
    return verify_err, (norm_hashes if verify_err is None else {})


def _resolve_recorded_status_digest(revision: Mapping[str, Any]) -> tuple[str | None, str | None]:
    has_g = "git_status_digest" in revision and revision["git_status_digest"] is not None
    has_s = "status_digest" in revision and revision["status_digest"] is not None
    if has_g and not isinstance(revision["git_status_digest"], str):
        return None, "invalid_status_digest"
    if has_s and not isinstance(revision["status_digest"], str):
        return None, "invalid_status_digest"
    if has_g and has_s and revision["git_status_digest"] != revision["status_digest"]:
        return None, "conflicting_status_digest"
    val = revision["git_status_digest"] if has_g else (revision["status_digest"] if has_s else None)
    if not isinstance(val, str) or not val.strip():
        return None, "missing_status_digest"
    return val, None


def _check_untracked_and_status(revision: Mapping[str, Any], live: rpg.GitSnapshot) -> str | None:
    if "untracked_files" in revision:
        rec_untracked = revision["untracked_files"]
        if not isinstance(rec_untracked, list) or not all(isinstance(u, str) for u in rec_untracked):
            return "invalid_untracked_files"
        if sorted(rec_untracked) != sorted(live.untracked_files):
            return "untracked_files_changed"
    rec_status, s_err = _resolve_recorded_status_digest(revision)
    if s_err is not None:
        return s_err
    if not live.status_digest:
        return "missing_live_status_digest"
    if rec_status != live.status_digest:
        return "working_tree_status_changed"
    return None


def check_git_staleness(revision: Mapping[str, Any], root: Path) -> str | None:
    live = rpg.git_status_snapshot(root)
    if live.git_error:
        return f"git_snapshot_error:{live.git_error}"
    if not live.is_git:
        return "repository_lost_git_metadata"
    rec_head = revision.get("head_commit")
    if not isinstance(rec_head, str) or not rec_head.strip():
        return "missing_head_commit"
    if live.head_commit != rec_head:
        return f"head_commit_changed:{rec_head}->{live.head_commit}"
    if "branch" in revision and revision["branch"] != live.branch:
        return f"branch_changed:{revision['branch']}->{live.branch}"
    if "dirty" not in revision or not isinstance(revision["dirty"], bool):
        return "missing_dirty_state"
    if revision["dirty"] != live.dirty:
        return f"dirty_state_changed:{revision['dirty']}->{live.dirty}"
    return _check_untracked_and_status(revision, live)


def _check_handoff_staleness(
    handoff_dict: Mapping[str, Any],
    root: Path,
    file_cache: dict[str, tuple[str, ...]],
) -> tuple[str | None, dict[str, str]]:
    pkt_digest = handoff_dict.get("packet_digest")
    snap_digest = handoff_dict.get("snapshot_digest")
    if not isinstance(pkt_digest, str) or not pkt_digest.strip() or not isinstance(snap_digest, str) or not snap_digest.strip():
        return "missing_handoff_digests", {}
    revision = handoff_dict.get("revision")
    if not isinstance(revision, Mapping) or not revision:
        return "missing_revision_metadata", {}
    if revision.get("stale") is True:
        return "handoff_marked_stale", {}
    if revision.get("git_error") or revision.get("walk_error"):
        return "recorded_revision_error", {}
    is_git = revision.get("is_git")
    if not isinstance(is_git, bool):
        return "missing_or_invalid_is_git", {}
    has_git = rpg.has_git_marker(root)
    if is_git:
        if not has_git:
            return "repository_lost_git_metadata", {}
        git_err = check_git_staleness(revision, root)
        if git_err is not None:
            return git_err, {}
    else:
        if has_git:
            return "repository_gained_git_metadata", {}
        for key in ("head_commit", "git_status_digest", "status_digest"):
            if revision.get(key) not in (None, ""):
                return "contradictory_git_revision_metadata", {}
    return _check_file_hashes_staleness(revision, handoff_dict, root, file_cache)


def _evaluate_issue_for_plan(
    issue: Mapping[str, Any],
    root: Path,
    file_cache: dict[str, tuple[str, ...]],
    expected_hashes: Mapping[str, str],
    plans: Sequence[Mapping[str, Any]],
    source_verifier: rfv.SourceVerifier | None,
) -> tuple[rft.PlanInputItem | None, rft.ExcludedPlanItem | None]:
    issue_id = str(issue.get("id", "unknown"))
    title = str(issue.get("title", "Untitled"))
    hostile = rfv.detect_hostile_instruction(issue)
    if hostile:
        return None, rft.ExcludedPlanItem(issue_id, title, "rejected_hostile_content", hostile)
    recorded_status = issue.get("status")
    raw_verified_by = issue.get("verified_by")
    raw_ev_level = issue.get("evidence_level")
    verified_by = raw_verified_by.strip() if isinstance(raw_verified_by, str) else ""
    if (
        not isinstance(recorded_status, str)
        or recorded_status.strip() != "confirmed"
        or not isinstance(raw_verified_by, str)
        or not verified_by
        or verified_by.lower() in _UNVERIFIED_MARKERS
        or not isinstance(raw_ev_level, str)
        or raw_ev_level.strip() not in rft.VALID_EVIDENCE_LEVELS
    ):
        return None, rft.ExcludedPlanItem(
            issue_id, title, "unverified_or_unresolved",
            f"issue is not confirmed (status={recorded_status!r}, verified_by={raw_verified_by!r})",
        )
    locs, loc_err = rfv.validate_cited_locations(issue, root, file_cache, expected_hashes=expected_hashes)
    if loc_err or not locs:
        return None, rft.ExcludedPlanItem(issue_id, title, "already_fixed", f"location_no_longer_valid:{loc_err}")
    snippet_err = rfv.check_claimed_snippet(issue, locs, file_cache)
    if snippet_err is not None:
        return None, rft.ExcludedPlanItem(issue_id, title, "already_fixed", snippet_err)
    if source_verifier is not None:
        verdict = source_verifier(issue, root, MappingProxyType(file_cache))
        if verdict is not None:
            if verdict.status == "rejected":
                return None, rft.ExcludedPlanItem(issue_id, title, "already_fixed", verdict.detail)
            if verdict.status != "confirmed":
                return None, rft.ExcludedPlanItem(
                    issue_id, title, "unverified_or_unresolved",
                    verdict.detail or f"revalidation_verdict:{verdict.status}",
                )
    likely_files = tuple(sorted({loc.path for loc in locs}))
    matches = rfp.match_issue_to_plans(
        likely_files,
        title,
        plans,
        cause_key=str(issue.get("cause_key", "")),
        behavior_key=str(issue.get("behavior_key", "")),
        issue_id=issue_id,
    )
    covering = [m for m in matches if m.get("covers_issue") is True]
    if covering:
        return None, rft.ExcludedPlanItem(
            issue_id, title, "covered_by_plan",
            f"covered by active plan {covering[0]['plan_path']} ({covering[0]['status']})",
            plan_link=covering[0],
        )
    related = tuple(m for m in matches if m.get("covers_issue") is not True)
    raw_agree = issue.get("agreement_count", 1)
    agreement_count = raw_agree if isinstance(raw_agree, int) and not isinstance(raw_agree, bool) and raw_agree >= 1 else 1
    return rft.PlanInputItem(
        issue_id=issue_id,
        title=title,
        severity=issue["severity"] if isinstance(issue.get("severity"), str) else "medium",
        action_group=issue["action_group"] if isinstance(issue.get("action_group"), str) else rft.ACTION_GROUP_HIGH_LEVERAGE,
        priority_label=issue["priority_label"] if isinstance(issue.get("priority_label"), str) else rft.PRIORITY_WORTHWHILE,
        dimension=issue["dimension"] if isinstance(issue.get("dimension"), str) else "Code quality",
        user_impact=str(issue.get("user_impact", "")),
        expected_behavior=str(issue.get("expected_behavior", "")),
        actual_behavior=str(issue.get("actual_behavior", "")),
        evidence=str(issue.get("evidence", "")),
        evidence_level=raw_ev_level.strip(),
        minimal_fix=str(issue.get("minimal_fix", "")),
        likely_files=likely_files,
        dependencies=tuple(str(d) for d in issue.get("dependencies", ()) if isinstance(d, str)),
        risk=str(issue.get("risk", "")),
        acceptance_test=str(issue.get("acceptance_test", "")),
        is_singleton=bool(issue.get("is_singleton", False)),
        agreement_count=agreement_count,
        untrusted_reviewer_content=True,
        related_plan_links=related,
    ), None


def _safe_open_questions(data: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    raw_qs = data.get("open_questions")
    if not isinstance(raw_qs, (list, tuple)):
        return ()
    return tuple(dict(q) for q in raw_qs if isinstance(q, Mapping) and not rfv.detect_hostile_instruction(q))


def prepare_plan_inputs(
    handoff: rft.ReviewHandoff | Mapping[str, Any],
    target_root: Path | str,
    *,
    source_verifier: rfv.SourceVerifier | None = None,
    active_plans: Sequence[Mapping[str, Any]] | None = None,
) -> rft.PlanInputsResult:
    """Revalidate a saved handoff for a later planning request."""
    root = Path(os.path.realpath(str(target_root)))
    data = _to_mapping(handoff)
    if data.get("schema_version") != rft.SCHEMA_VERSION or not isinstance(data.get("issues"), list):
        return rft.PlanInputsResult(
            schema_version=rft.PLAN_INPUTS_SCHEMA_VERSION,
            status=rft.PLAN_STATUS_INVALID,
            stale=True,
            stale_reason="invalid_handoff_schema",
            target_root=str(root),
            revision={},
            plan_items=(),
            excluded_items=(),
            open_questions=(),
            active_plans=(),
            commands_executed=0,
            files_written=0,
        )
    if data.get("verdict_issued") is False:
        reason = data.get("verdict_withheld_reason") or "failed"
        return rft.PlanInputsResult(
            schema_version=rft.PLAN_INPUTS_SCHEMA_VERSION,
            status=rft.PLAN_STATUS_INVALID,
            stale=True,
            stale_reason=f"verdict_not_issued:{reason}",
            target_root=str(root),
            revision=dict(data.get("revision", {})) if isinstance(data.get("revision"), Mapping) else {},
            plan_items=(),
            excluded_items=(),
            open_questions=(),
            active_plans=(),
            commands_executed=0,
            files_written=0,
        )

    revision = dict(data.get("revision", {})) if isinstance(data.get("revision"), Mapping) else {}
    file_cache: dict[str, tuple[str, ...]] = {}
    stale_reason, norm_hashes = _check_handoff_staleness(data, root, file_cache)
    if stale_reason:
        return rft.PlanInputsResult(
            schema_version=rft.PLAN_INPUTS_SCHEMA_VERSION,
            status=rft.PLAN_STATUS_STALE,
            stale=True,
            stale_reason=stale_reason,
            target_root=str(root),
            revision=revision,
            plan_items=(),
            excluded_items=(),
            open_questions=_safe_open_questions(data),
            active_plans=(),
            commands_executed=0,
            files_written=0,
        )

    plans = tuple(dict(p) for p in active_plans) if active_plans is not None else rfp.discover_active_plans(root)
    plan_items: list[rft.PlanInputItem] = []
    excluded: list[rft.ExcludedPlanItem] = []
    for issue in data["issues"]:
        if not isinstance(issue, Mapping):
            continue
        item, excl = _evaluate_issue_for_plan(issue, root, file_cache, norm_hashes, plans, source_verifier)
        if excl is not None:
            excluded.append(excl)
        elif item is not None:
            plan_items.append(item)

    status = rft.PLAN_STATUS_READY if plan_items else rft.PLAN_STATUS_NO_GAPS
    return rft.PlanInputsResult(
        schema_version=rft.PLAN_INPUTS_SCHEMA_VERSION,
        status=status,
        stale=False,
        stale_reason=None,
        target_root=str(root),
        revision=revision,
        plan_items=tuple(plan_items),
        excluded_items=tuple(excluded),
        open_questions=_safe_open_questions(data),
        active_plans=plans,
        commands_executed=0,
        files_written=0,
    )
