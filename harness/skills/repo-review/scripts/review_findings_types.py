#!/usr/bin/env python3
"""review_findings_types.py — immutable records, constants, and ID builders for review_findings.

Stdlib-only. Defines the verified issue schema, open-question dispute schema,
rejected-claim audit records, coverage gaps, reviewer telemetry, machine-readable
ReviewHandoff, and downstream PlanInputsResult records.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from typing import Any, Mapping, Sequence

import review_packet_coverage as rpcov

SCHEMA_VERSION = "repo-review-handoff/v1"
PLAN_INPUTS_SCHEMA_VERSION = "repo-review-plan-inputs/v1"

EVIDENCE_LEVEL_ORDER: dict[str, int] = {"E0": 0, "E1": 1, "E2": 2, "E3": 3}
VALID_EVIDENCE_LEVELS: frozenset[str] = frozenset(EVIDENCE_LEVEL_ORDER)

SEVERITY_ORDER: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
    "info": 4,
}
VALID_SEVERITIES: frozenset[str] = frozenset(SEVERITY_ORDER)

ACTION_GROUP_FIX_NOW = "fix_now"
ACTION_GROUP_HIGH_LEVERAGE = "high_leverage_next"
ACTION_GROUP_DELETE_UNHOBBLE = "delete_unhobble"
VALID_ACTION_GROUPS: frozenset[str] = frozenset({
    ACTION_GROUP_FIX_NOW,
    ACTION_GROUP_HIGH_LEVERAGE,
    ACTION_GROUP_DELETE_UNHOBBLE,
})

PRIORITY_NECESSARY = "necessary_fix"
PRIORITY_WORTHWHILE = "worthwhile_improvement"
PRIORITY_OPTIONAL = "optional_enhancement"
VALID_PRIORITY_LABELS: frozenset[str] = frozenset({
    PRIORITY_NECESSARY,
    PRIORITY_WORTHWHILE,
    PRIORITY_OPTIONAL,
})

CANONICAL_DIMENSIONS: tuple[tuple[str, str], ...] = rpcov.SEVEN_DIMENSIONS
SEVEN_DIMENSIONS: tuple[str, ...] = tuple(name for _, name in CANONICAL_DIMENSIONS)
SEVEN_DIMENSION_IDS: tuple[str, ...] = tuple(dim_id for dim_id, _ in CANONICAL_DIMENSIONS)
_DIM_LOOKUP: dict[str, tuple[str, str]] = {
    key: (dim_id, dim_name)
    for dim_id, dim_name in CANONICAL_DIMENSIONS
    for key in (dim_id.lower(), dim_name.lower())
}


def resolve_dimension(raw: str | None) -> tuple[str | None, str | None]:
    """Resolve a canonical dimension ID or display name to (dim_id, dim_name)."""
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    return _DIM_LOOKUP.get(raw.strip().lower(), (None, None))


def canonical_dimension_id(raw: str | None) -> str | None:
    """Return the canonical dimension ID for a known dimension ID or name, else None."""
    return resolve_dimension(raw)[0]


def canonical_dimension_name(raw: str) -> str:
    """Return the canonical display name when raw matches a known ID or name, else raw stripped."""
    _, dim_name = resolve_dimension(raw)
    return dim_name if dim_name is not None else raw.strip()

PLAN_STATUS_READY = "ready"
PLAN_STATUS_STALE = "stale"
PLAN_STATUS_NO_GAPS = "no_gaps"
PLAN_STATUS_INVALID = "invalid"

UNVERIFIED_MARKERS: frozenset[str] = frozenset({
    "", "none", "null", "unknown", "location_check_only", "unverified", "unresolved", "rejected",
})

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_BACKSLASH_IS_SEP: bool = os.sep == "\\" or os.altsep == "\\"


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def canonicalize_rel_path(rel_path: str) -> tuple[str | None, str | None]:
    """Normalize a repository-relative path without stripping leading dots on hidden files."""
    if not isinstance(rel_path, str):
        return None, "invalid_path_type"
    text = rel_path.strip()
    if not text:
        return None, f"empty_normalized_path:{rel_path}"
    if "\x00" in text or any(ord(ch) < 32 for ch in text):
        return None, f"control_char_in_path:{rel_path!r}"
    if text.startswith(("/", "\\", "~")) or _WIN_DRIVE_RE.match(text):
        return None, f"out_of_bounds_absolute_path:{rel_path}"
    if ".." in text.replace("\\", "/").split("/"):
        return None, f"out_of_bounds_traversal:{rel_path}"
    posix = text.replace("\\", "/") if _BACKSLASH_IS_SEP else text
    parts = [part for part in posix.split("/") if part not in ("", ".")]
    if not parts:
        return None, f"empty_normalized_path:{rel_path}"
    return "/".join(parts), None


def normalize_token_key(text: str) -> str:
    """Return an exact, lossless grouping key without altering case, Unicode form, or whitespace."""
    if not isinstance(text, str) or not text.strip():
        return ""
    return text


def first_nonempty_str(raw: Mapping[str, Any], keys: Sequence[str], fallback: str) -> str:
    """Return the first string value containing non-whitespace characters verbatim."""
    for key in keys:
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return fallback


def extract_claim_identity(raw: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
    """Derive (cause, behavior, cause_key, behavior_key, stance) with one shared rule."""
    title_raw = raw.get("title")
    title = title_raw.strip() if isinstance(title_raw, str) and title_raw.strip() else "Untitled finding"
    cause = first_nonempty_str(raw, ("cause",), title)
    behavior = first_nonempty_str(raw, ("behavior", "actual_behavior"), title)
    stance_raw = raw.get("stance")
    stance = stance_raw.strip().lower() if isinstance(stance_raw, str) and stance_raw.strip() else "defect"
    if stance not in ("defect", "no_defect"):
        stance = "defect"
    return cause, behavior, normalize_token_key(cause), normalize_token_key(behavior), stance


LocationTuple = tuple[str, int, int]


def canonical_location_tuples(locations: Sequence[CitedLocation]) -> tuple[LocationTuple, ...]:
    """Return sorted, deduplicated injective (path, start_line, end_line) tuples."""
    out: set[LocationTuple] = set()
    for loc in locations:
        if loc.start_line is None:
            out.add((loc.path, -1, -1))
        else:
            end = loc.end_line if loc.end_line is not None else loc.start_line
            out.add((loc.path, loc.start_line, end))
    return tuple(sorted(out))


def compute_stable_issue_id(
    locations: Sequence[CitedLocation],
    cause_key: str,
    behavior_key: str,
) -> str:
    """Compute a deterministic, order-independent ID from location + cause + behavior."""
    loc_tuples = list(canonical_location_tuples(locations))
    payload = json.dumps(
        {
            "locations": loc_tuples,
            "cause": normalize_token_key(cause_key),
            "behavior": normalize_token_key(behavior_key),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return f"RR-{hashlib.sha256(payload).hexdigest()[:10]}"


def default_action_group(severity: str, dimension: str, title: str) -> str:
    low = f"{dimension} {title}".lower()
    if any(w in low for w in ("stale scaffold", "redundant", "unhobble", "dead code", "over-scaffolding")):
        return ACTION_GROUP_DELETE_UNHOBBLE
    if severity in ("critical", "high"):
        return ACTION_GROUP_FIX_NOW
    return ACTION_GROUP_HIGH_LEVERAGE


def default_priority_label(severity: str) -> str:
    if severity in ("critical", "high"):
        return PRIORITY_NECESSARY
    if severity == "medium":
        return PRIORITY_WORTHWHILE
    return PRIORITY_OPTIONAL


@dataclass(frozen=True)
class CitedLocation:
    path: str
    start_line: int | None = None
    end_line: int | None = None

    def format(self) -> str:
        if self.start_line is None:
            return self.path
        if self.end_line is not None and self.end_line != self.start_line:
            return f"{self.path}:{self.start_line}-{self.end_line}"
        return f"{self.path}:{self.start_line}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReviewerProvenance:
    position: int
    destination_provider: str
    requested_model: str
    observed_model: str | None
    requested_thinking_level: str | None
    observed_thinking_level: str | None
    model_confirmation: str
    thinking_level_confirmation: str
    raw_finding_id: str
    raw_severity: str
    raw_title: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RejectedClaim:
    reviewer_position: int
    reviewer_model: str
    raw_finding_id: str
    reason: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class VerifiedIssue:
    id: str
    title: str
    dimension: str
    severity: str
    action_group: str
    priority_label: str
    user_impact: str
    expected_behavior: str
    actual_behavior: str
    evidence: str
    evidence_level: str
    verified_by: str
    minimal_fix: str
    likely_files: tuple[str, ...]
    locations: tuple[CitedLocation, ...]
    dependencies: tuple[str, ...]
    risk: str
    acceptance_test: str
    provenance: tuple[ReviewerProvenance, ...]
    agreement_count: int
    is_singleton: bool
    cause_key: str = ""
    behavior_key: str = ""
    dispute_resolution: str | None = None
    existing_plan_links: tuple[dict[str, Any], ...] = ()
    status: str = "confirmed"
    claimed_snippet: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["likely_files"] = list(self.likely_files)
        data["locations"] = [loc.to_dict() for loc in self.locations]
        data["dependencies"] = list(self.dependencies)
        data["provenance"] = [p.to_dict() for p in self.provenance]
        data["existing_plan_links"] = [dict(x) for x in self.existing_plan_links]
        return data


@dataclass(frozen=True)
class OpenQuestion:
    id: str
    title: str
    dimension: str
    locations: tuple[CitedLocation, ...]
    conflicting_claims: tuple[dict[str, Any], ...]
    discriminating_check: str
    provenance: tuple[ReviewerProvenance, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "dimension": self.dimension,
            "locations": [loc.to_dict() for loc in self.locations],
            "conflicting_claims": [dict(c) for c in self.conflicting_claims],
            "discriminating_check": self.discriminating_check,
            "provenance": [p.to_dict() for p in self.provenance],
        }


@dataclass(frozen=True)
class CoverageGap:
    area: str
    reason: str
    source: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReviewerTelemetry:
    position: int
    destination_provider: str
    client: str
    requested_model: str
    observed_model: str | None
    requested_thinking_level: str | None
    observed_thinking_level: str | None
    model_confirmation: str
    thinking_level_confirmation: str
    status: str
    duration_seconds: float | None
    cost_usd: float | None
    error: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReviewHandoff:
    schema_version: str
    generated_at: str
    target_root: str
    revision: dict[str, Any]
    packet_digest: str
    snapshot_digest: str
    reviewed_files: tuple[str, ...]
    reviewed_dimensions: tuple[str, ...]
    checks_executed: tuple[dict[str, Any], ...]
    failures: tuple[dict[str, Any], ...]
    reviewers: tuple[ReviewerTelemetry, ...]
    total_elapsed_seconds: float
    total_known_cost_usd: float | None
    supported_singletons_count: int
    good_items: tuple[str, ...]
    issues: tuple[VerifiedIssue, ...]
    open_questions: tuple[OpenQuestion, ...]
    rejected_claims: tuple[RejectedClaim, ...]
    coverage_gaps: tuple[CoverageGap, ...]
    existing_plan_matches: tuple[dict[str, Any], ...]
    scorecard: tuple[dict[str, Any], ...]
    human_summary: dict[str, Any]
    verdict_issued: bool = True
    verdict_withheld_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "generated_at": self.generated_at,
            "target_root": self.target_root,
            "revision": dict(self.revision),
            "packet_digest": self.packet_digest,
            "snapshot_digest": self.snapshot_digest,
            "reviewed_files": list(self.reviewed_files),
            "reviewed_dimensions": list(self.reviewed_dimensions),
            "checks_executed": [dict(c) for c in self.checks_executed],
            "failures": [dict(f) for f in self.failures],
            "reviewers": [r.to_dict() for r in self.reviewers],
            "total_elapsed_seconds": self.total_elapsed_seconds,
            "total_known_cost_usd": self.total_known_cost_usd,
            "supported_singletons_count": self.supported_singletons_count,
            "good_items": list(self.good_items),
            "issues": [i.to_dict() for i in self.issues],
            "open_questions": [q.to_dict() for q in self.open_questions],
            "rejected_claims": [r.to_dict() for r in self.rejected_claims],
            "coverage_gaps": [g.to_dict() for g in self.coverage_gaps],
            "existing_plan_matches": [dict(m) for m in self.existing_plan_matches],
            "scorecard": [dict(s) for s in self.scorecard],
            "human_summary": dict(self.human_summary),
            "verdict_issued": self.verdict_issued,
            "verdict_withheld_reason": self.verdict_withheld_reason,
        }


@dataclass(frozen=True)
class PlanInputItem:
    issue_id: str
    title: str
    severity: str
    action_group: str
    priority_label: str
    dimension: str
    user_impact: str
    expected_behavior: str
    actual_behavior: str
    evidence: str
    evidence_level: str
    minimal_fix: str
    likely_files: tuple[str, ...]
    dependencies: tuple[str, ...]
    risk: str
    acceptance_test: str
    is_singleton: bool
    agreement_count: int
    untrusted_reviewer_content: bool = True
    related_plan_links: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["likely_files"] = list(self.likely_files)
        data["dependencies"] = list(self.dependencies)
        data["related_plan_links"] = [dict(x) for x in self.related_plan_links]
        return data


@dataclass(frozen=True)
class ExcludedPlanItem:
    issue_id: str
    title: str
    reason: str
    detail: str
    plan_link: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if self.plan_link is not None:
            data["plan_link"] = dict(self.plan_link)
        return data


@dataclass(frozen=True)
class PlanInputsResult:
    schema_version: str
    status: str
    stale: bool
    stale_reason: str | None
    target_root: str
    revision: dict[str, Any]
    plan_items: tuple[PlanInputItem, ...]
    excluded_items: tuple[ExcludedPlanItem, ...]
    open_questions: tuple[dict[str, Any], ...]
    active_plans: tuple[dict[str, Any], ...]
    commands_executed: int = 0
    files_written: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "status": self.status,
            "stale": self.stale,
            "stale_reason": self.stale_reason,
            "target_root": self.target_root,
            "revision": dict(self.revision),
            "plan_items": [p.to_dict() for p in self.plan_items],
            "excluded_items": [e.to_dict() for e in self.excluded_items],
            "open_questions": [dict(q) for q in self.open_questions],
            "active_plans": [dict(a) for a in self.active_plans],
            "commands_executed": self.commands_executed,
            "files_written": self.files_written,
        }
