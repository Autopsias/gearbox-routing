#!/usr/bin/env python3
"""review_packet_coverage.py — fail-closed user cases and seven-dimension coverage grading.

Stdlib-only. Always derives baseline normal and failure user cases from actual check
outcomes and trust_mode. Caller-supplied explicit user cases are validated against trust
posture and executed behavioral checks (never replacing derived failures, omitting kinds,
or inflating coverage from unexecuted, skipped, collection-only, or static checks).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any, Mapping, Sequence

import review_packet_cmd as rpcmd

SEVEN_DIMENSIONS: tuple[tuple[str, str], ...] = (
    ("purpose_and_effectiveness", "Purpose and effectiveness"),
    ("architecture", "Architecture"),
    ("code_quality", "Code quality"),
    ("efficiency", "Efficiency"),
    ("robustness", "Robustness"),
    ("engineering_practices", "Engineering practices"),
    ("evolution_and_improvement", "Evolution and improvement"),
)

INCOMPLETE_CHECK_STATUSES: frozenset[str] = frozenset({
    "timeout",
    "error",
    "blocked_unsafe",
    "no_tests_executed",
})
_VALID_CASE_KINDS: frozenset[str] = frozenset({"normal", "failure"})
_VALID_CASE_STATUSES: frozenset[str] = frozenset({"verified", "failed", "static_only", "unverified"})


@dataclass(frozen=True)
class CheckResult:
    command: str
    source: str
    status: str  # "passed" | "failed" | "skipped_untrusted" | "blocked_unsafe" | "timeout" | "error" | "no_tests_executed"
    exit_code: int | None
    summary: str
    executed_tests: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class UserCaseRecord:
    name: str
    kind: str  # "normal" | "failure"
    expected: str
    observed: str
    status: str  # "verified" | "failed" | "static_only" | "unverified"
    evidence_ref: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DimensionCoverage:
    id: str
    name: str
    evidence_tier: str  # "E0" | "E1" | "E2"
    coverage_status: str  # "covered" | "partial" | "unverified"
    evidence_sources: tuple[str, ...]
    gaps: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_verified_behavioral_pass(check: CheckResult) -> bool:
    """Return True only when an allowlisted behavioral runner passed with >= 1 executed test."""
    return (
        rpcmd.is_behavioral_command(check.command)
        and check.status == "passed"
        and check.executed_tests is not None
        and check.executed_tests > 0
    )


def is_behavioral_incomplete(check: CheckResult) -> bool:
    """Return True when a behavioral runner did not complete or recorded no executed tests."""
    if not rpcmd.is_behavioral_command(check.command):
        return False
    if check.status in INCOMPLETE_CHECK_STATUSES:
        return True
    return check.status == "passed" and not (check.executed_tests is not None and check.executed_tests > 0)


def _derive_user_cases(checks: Sequence[CheckResult], *, trust_mode: str) -> tuple[UserCaseRecord, UserCaseRecord]:
    if trust_mode != "trusted":
        return (
            UserCaseRecord(
                name="primary_user_flow",
                kind="normal",
                expected="Primary repository workflow succeeds.",
                observed="Not executed (untrusted repository kept static at E0).",
                status="static_only",
                evidence_ref="inventory:static",
            ),
            UserCaseRecord(
                name="failure_and_guard_path",
                kind="failure",
                expected="Invalid or failing inputs produce clear refusal or recovery.",
                observed="Not executed (untrusted repository kept static at E0).",
                status="static_only",
                evidence_ref="inventory:static",
            ),
        )

    behav_passed = [c for c in checks if is_verified_behavioral_pass(c)]
    behav_failed = [c for c in checks if rpcmd.is_behavioral_command(c.command) and c.status == "failed"]
    behav_incomplete = [c for c in checks if is_behavioral_incomplete(c)]

    if behav_passed and not behav_failed and not behav_incomplete:
        c = behav_passed[0]
        normal_case = UserCaseRecord(
            name="primary_verification_check",
            kind="normal",
            expected=f"All permitted behavioral checks pass cleanly (exit 0); first '{c.command}'.",
            observed=f"All {len(behav_passed)} passed (exit 0); {c.summary}",
            status="verified",
            evidence_ref=f"check:{c.command}",
        )
    elif behav_failed:
        first_fail = behav_failed[0]
        normal_case = UserCaseRecord(
            name="primary_verification_check",
            kind="normal",
            expected="All permitted behavioral verification checks pass cleanly.",
            observed=(
                f"{len(behav_passed)} passed, {len(behav_failed)} failed; "
                f"first failure: {first_fail.summary}"
            ),
            status="failed",
            evidence_ref=f"check:{first_fail.command}",
        )
    elif behav_incomplete:
        first_inc = behav_incomplete[0]
        normal_case = UserCaseRecord(
            name="primary_verification_check",
            kind="normal",
            expected="All permitted behavioral verification checks complete and pass cleanly.",
            observed=(
                f"{len(behav_passed)} passed, {len(behav_incomplete)} incomplete ({first_inc.status}); "
                f"{first_inc.summary}"
            ),
            status="unverified",
            evidence_ref=f"check:{first_inc.command}",
        )
    else:
        normal_case = UserCaseRecord(
            name="primary_verification_check",
            kind="normal",
            expected="At least one permitted behavioral verification check passes.",
            observed="No passing behavioral verification check observed.",
            status="unverified",
            evidence_ref="checks:none",
        )

    if behav_failed:
        c = behav_failed[0]
        failure_case = UserCaseRecord(
            name="observed_failure_check",
            kind="failure",
            expected="Behavioral verification passes or handles failure paths cleanly.",
            observed=f"Failed (exit {c.exit_code}); {c.summary}",
            status="failed",
            evidence_ref=f"check:{c.command}",
        )
    else:
        failure_case = UserCaseRecord(
            name="failure_and_guard_path",
            kind="failure",
            expected="Failure path verified via negative test or guard check.",
            observed="No verified failure-handling check recorded; static review required.",
            status="unverified",
            evidence_ref="inventory:static",
        )
    return normal_case, failure_case


def _validate_explicit_case(
    case: UserCaseRecord,
    checks_by_ref: Mapping[str, list[CheckResult]],
    *,
    trust_mode: str,
    has_behav_fail: bool,
    has_behav_inc: bool,
) -> UserCaseRecord:
    if case.kind not in _VALID_CASE_KINDS:
        raise ValueError(f"invalid user_case kind: {case.kind!r}")
    if case.status not in _VALID_CASE_STATUSES:
        raise ValueError(f"invalid user_case status: {case.status!r}")
    if trust_mode != "trusted":
        if case.status in {"static_only", "unverified"}:
            return replace(case, evidence_ref="inventory:static")
        return replace(
            case,
            status="static_only",
            observed=f"{case.observed} (downgraded: untrusted repository stays static at E0)",
            evidence_ref="inventory:static",
        )
    if case.status != "verified":
        return case
    matched = checks_by_ref.get(case.evidence_ref, [])
    has_verified_match = any(is_verified_behavioral_pass(c) for c in matched)
    if has_verified_match and not has_behav_fail and not has_behav_inc:
        return case
    if has_behav_fail or any(c.status == "failed" for c in matched):
        return replace(
            case,
            status="failed",
            observed=f"{case.observed} (downgraded: behavioral verification check failed)",
        )
    return replace(
        case,
        status="unverified",
        observed=f"{case.observed} (downgraded: no matching verified behavioral check)",
    )


def build_user_cases(
    checks: Sequence[CheckResult],
    *,
    trust_mode: str,
    explicit_cases: Sequence[UserCaseRecord] = (),
) -> tuple[UserCaseRecord, ...]:
    """Derive baseline user cases and append only trust- and check-validated explicit cases."""
    derived_normal, derived_failure = _derive_user_cases(checks, trust_mode=trust_mode)
    if not explicit_cases:
        return derived_normal, derived_failure

    checks_by_ref: dict[str, list[CheckResult]] = {}
    for chk in checks:
        checks_by_ref.setdefault(f"check:{chk.command}", []).append(chk)
    has_behav_fail = any(rpcmd.is_behavioral_command(c.command) and c.status == "failed" for c in checks)
    has_behav_inc = any(is_behavioral_incomplete(c) for c in checks)

    validated: list[UserCaseRecord] = []
    seen_derived = {derived_normal, derived_failure}
    for case in explicit_cases:
        if case in seen_derived:
            continue
        checked = _validate_explicit_case(
            case, checks_by_ref, trust_mode=trust_mode,
            has_behav_fail=has_behav_fail, has_behav_inc=has_behav_inc,
        )
        if checked not in seen_derived and checked not in validated:
            validated.append(checked)

    is_placeholder_failure = (
        trust_mode == "trusted"
        and derived_failure.name == "failure_and_guard_path"
        and derived_failure.status == "unverified"
    )
    has_verified_explicit_failure = any(c.kind == "failure" and c.status == "verified" for c in validated)
    keep_derived_failure = not (is_placeholder_failure and has_verified_explicit_failure)
    out = [derived_normal]
    if keep_derived_failure:
        out.append(derived_failure)
    out.extend(validated)
    return tuple(out)


def _behavioral_dimension_tier_and_gaps(
    dim_id: str,
    behav_executed: Sequence[CheckResult],
    has_incomplete_behav: bool,
    trust_mode: str,
    user_case_flags: tuple[bool, bool, bool, bool, bool],
) -> tuple[str, list[str], list[str]]:
    unverified_normal, failed_normal, unverified_failure, failed_failure, verified_failure = user_case_flags
    has_passing = any(is_verified_behavioral_pass(c) for c in behav_executed)
    has_failing = any(c.status == "failed" for c in behav_executed)
    extra_sources: list[str] = []
    extra_gaps: list[str] = []
    if trust_mode != "trusted" or not behav_executed:
        tier = "E0"
        extra_gaps.append("no_behavioral_check_executed")
    else:
        extra_sources.append("host_behavioral_checks")
        all_ok = has_passing and not has_failing and not has_incomplete_behav
        tier = "E2" if (all_ok and verified_failure and not unverified_failure and not failed_failure and not failed_normal) else "E1"
        if not has_passing:
            extra_gaps.append("no_passing_behavioral_check")
        if has_failing:
            extra_gaps.append("failing_behavioral_check_present")
    if has_incomplete_behav:
        extra_gaps.append("incomplete_behavioral_check_present")
    if dim_id == "purpose_and_effectiveness":
        if unverified_normal:
            extra_gaps.append("unverified_normal_user_case")
        if failed_normal:
            extra_gaps.append("failed_normal_user_case")
    else:
        if unverified_failure:
            extra_gaps.append("unverified_failure_user_case")
        if failed_failure:
            extra_gaps.append("failed_failure_user_case")
    return tier, extra_sources, extra_gaps


def _score_single_dimension(
    dim_id: str,
    dim_name: str,
    *,
    executed: Sequence[CheckResult],
    behav_executed: Sequence[CheckResult],
    has_incomplete_behav: bool,
    trust_mode: str,
    shared_gaps: Sequence[str],
    user_case_flags: tuple[bool, bool, bool, bool, bool],
) -> DimensionCoverage:
    sources = ["repo_inventory", "bound_source_files"]
    dim_gaps = list(shared_gaps)
    if dim_id in {"purpose_and_effectiveness", "robustness"}:
        tier, extra_src, extra_gaps = _behavioral_dimension_tier_and_gaps(
            dim_id, behav_executed, has_incomplete_behav, trust_mode, user_case_flags
        )
        sources.extend(extra_src)
        dim_gaps.extend(extra_gaps)
    elif dim_id in {"code_quality", "engineering_practices"}:
        if trust_mode != "trusted" or not executed:
            tier = "E0"
            dim_gaps.append("static_only_no_executed_checks")
        else:
            sources.append("host_check_results")
            tier = "E1"
            if any(c.status == "failed" for c in executed):
                dim_gaps.append("failing_verification_check_present")
    else:
        tier = "E0"
        dim_gaps.append("static_evidence_only")

    if tier == "E0":
        status = "unverified" if dim_id in {"purpose_and_effectiveness", "robustness", "efficiency"} else "partial"
    else:
        status = "partial" if dim_gaps else "covered"
    return DimensionCoverage(dim_id, dim_name, tier, status, tuple(sources), tuple(dim_gaps))


def build_unavailable_proof(
    git_error: str | None,
    walk_err: str | None,
    scan_truncated: bool,
    max_files: int,
    truncation_count: int,
    check_unavail: Sequence[dict[str, str]],
) -> list[dict[str, str]]:
    """Assemble explicit unavailable_proof entries from inspection, walk, truncation, and check gaps."""
    out: list[dict[str, str]] = []
    if git_error:
        out.append({"item": "git_inspection", "reason": git_error})
    if walk_err:
        out.append({"item": "repo_file_walk", "reason": walk_err})
    if scan_truncated:
        out.append({"item": "repo_file_walk", "reason": f"walk truncated at max_files={max_files}"})
    if truncation_count:
        out.append({"item": "truncated_files", "reason": f"{truncation_count} file(s) truncated by byte budget"})
    out.extend(check_unavail)
    return out


def build_dimension_coverage(
    checks: Sequence[CheckResult],
    *,
    trust_mode: str,
    user_cases: Sequence[UserCaseRecord] = (),
    has_truncations: bool,
    has_omissions: bool,
    unavailable_proof: Sequence[dict[str, str]],
) -> tuple[DimensionCoverage, ...]:
    """Grade all seven dimensions strictly from verified check outcomes and validated user cases."""
    effective_cases = build_user_cases(checks, trust_mode=trust_mode, explicit_cases=user_cases)
    executed = [
        c for c in checks
        if c.status == "failed" or (c.status == "passed" and not is_behavioral_incomplete(c))
    ]
    behav_executed = [
        c for c in checks
        if is_verified_behavioral_pass(c) or (rpcmd.is_behavioral_command(c.command) and c.status == "failed")
    ]
    has_incomplete_behav = any(is_behavioral_incomplete(c) for c in checks)
    has_normal = any(u.kind == "normal" for u in effective_cases)
    has_failure = any(u.kind == "failure" for u in effective_cases)
    user_case_flags = (
        (not has_normal) or any(u.kind == "normal" and u.status in {"unverified", "static_only"} for u in effective_cases),
        any(u.kind == "normal" and u.status == "failed" for u in effective_cases),
        (not has_failure) or any(u.kind == "failure" and u.status in {"unverified", "static_only"} for u in effective_cases),
        any(u.kind == "failure" and u.status == "failed" for u in effective_cases),
        any(u.kind == "failure" and u.status == "verified" for u in effective_cases),
    )
    shared_gaps: list[str] = []
    if has_truncations:
        shared_gaps.append("source_truncation_present")
    if has_omissions:
        shared_gaps.append("excluded_or_omitted_files_present")
    if unavailable_proof:
        shared_gaps.append(f"{len(unavailable_proof)}_unavailable_proof_items")

    return tuple(
        _score_single_dimension(
            dim_id,
            dim_name,
            executed=executed,
            behav_executed=behav_executed,
            has_incomplete_behav=has_incomplete_behav,
            trust_mode=trust_mode,
            shared_gaps=shared_gaps,
            user_case_flags=user_case_flags,
        )
        for dim_id, dim_name in SEVEN_DIMENSIONS
    )
