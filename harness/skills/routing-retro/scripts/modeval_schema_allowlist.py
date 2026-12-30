#!/usr/bin/env python3
"""Closed-world key allowlists and privacy checks for modeval bundles.

Replaces allow-by-default / denylist validation on pin, manifest, provenance,
scorecard, and metadata JSON objects with explicit structural key allowlists,
keeping deep private-key scanning as defense-in-depth for nested scorecard data.
"""
from __future__ import annotations

import math
import re
from typing import Any, TypeGuard

FORBIDDEN_PRIVATE_KEYS: frozenset[str] = frozenset({
    "prompt", "prompts", "raw_prompt", "raw_prompts", "answer", "answers",
    "raw_answer", "raw_answers", "trial_diff", "transcript", "transcripts",
    "reference_patch", "test_patch", "message", "messages", "conversation",
    "conversations", "chat", "chats", "dialogue",
})
_FORBIDDEN_PRIVATE_SUBSTRINGS: tuple[str, ...] = (
    "prompt", "answer", "transcript", "patch", "completion", "response",
    "message", "conversation", "dialogue",
)
_FORBIDDEN_PRIVATE_TOKENS: frozenset[str] = frozenset({
    "raw", "diff", "chat", "chats", "turn", "turns", "content", "stdout", "stderr",
})
_ALLOWED_SCALAR_META_KEYS: dict[str, str] = {
    "private_prompts_and_answers_excluded": "bool",
    "answers_graded_by_jury": "int",
    "diff": "opt_num",
    "min_detectable_diff": "num",
}
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

ALLOWED_PIN_KEYS: frozenset[str] = frozenset({
    "pin_schema_version", "supported_bundle_schema_versions", "bundle_path",
    "bundle_id", "source_repo", "source_commit", "manifest_sha256",
    "max_age_days", "previous_pin",
})
ALLOWED_PREVIOUS_PIN_KEYS: frozenset[str] = ALLOWED_PIN_KEYS - {"previous_pin"}

ALLOWED_MANIFEST_KEYS: frozenset[str] = frozenset({
    "schema_version", "compatible_consumer_versions", "source_repo",
    "source_commit", "replay_commit", "gearbox_source_revision", "bundle_id",
    "published_at", "freshness", "primary_scorecard", "scorecards", "baseline",
    "provenance", "files", "previous_bundle",
})
ALLOWED_FRESHNESS_KEYS: frozenset[str] = frozenset({
    "max_age_days", "clock_skew_seconds", "stale_action",
})
ALLOWED_FILE_ENTRY_KEYS: frozenset[str] = frozenset({"sha256", "bytes", "role"})
ALLOWED_PREVIOUS_BUNDLE_KEYS: frozenset[str] = frozenset({
    "bundle_id", "archive_path", "manifest_sha256",
})
ALLOWED_SCORECARD_MAP_KEYS: frozenset[str] = frozenset({"combined60", "workflow24", "core36"})

ALLOWED_PROVENANCE_KEYS: frozenset[str] = frozenset({
    "producer_repo", "producer_commit", "core36_manifest_sha256",
    "workflow24_manifest_sha256", "workflow24_instrument_sha256", "providers",
    "eligible_task_counts", "required_classes", "exclusions", "uncertainty",
    "costs", "failure_counts", "private_prompts_and_answers_excluded",
})
ALLOWED_ELIGIBLE_COUNT_KEYS: frozenset[str] = frozenset({
    "core36", "workflow24", "combined", "public_18", "own_nonclient_18",
})
ALLOWED_REQUIRED_CLASS_KEYS: frozenset[str] = frozenset({"core36", "workflow24", "combined"})
ALLOWED_EXCLUSIONS_KEYS: frozenset[str] = frozenset({"deferred_arms", "excluded_classes"})
ALLOWED_UNCERTAINTY_KEYS: frozenset[str] = frozenset({
    "interval_method", "combined_mde_pp", "workflow24_mde_pp", "core36_mde_pp",
})
ALLOWED_COST_SUMMARY_KEYS: frozenset[str] = frozenset({
    "basis", "note", "arm_mean_usd_min", "arm_mean_usd_max", "sum_arm_total_usd",
})
ALLOWED_FAILURE_SUMMARY_KEYS: frozenset[str] = frozenset({
    "infra", "materialisation_failed", "timeouts", "partial_arms",
})
ALLOWED_FAILURE_CONTAINER_KEYS: frozenset[str] = frozenset({
    "combined60", "workflow24", "core36",
    "workflow24_jury_attempts", "workflow24_spec_invalid_l0_fails", "workflow24_at_cap",
})

ALLOWED_SCORECARD_KEYS: frozenset[str] = frozenset({
    "baseline", "both_splits_arms", "classes", "core36_N", "core36_manifest_sha256",
    "core36_only_arms", "default_view", "deferred_arms", "design_revision",
    "eligibility", "evcc_by_class", "evcc_views", "excluded_classes",
    "headline_level", "level_pairs", "min_detectable_diff", "mode",
    "own_nonclient_pairs", "own_pairs", "own_work_by_type", "pairs", "pairs_views",
    "pareto_frontier", "partial_below", "payload_sha256", "public_pairs",
    "qualified_public_N", "recommendations", "rows", "run_walls", "runs", "schema",
    "task_catalog", "view_N", "views", "workflow24_instrument_sha256",
    "workflow24_manifest_sha256", "workflow24_only_arms",
})
ALLOWED_ELIGIBILITY_KEYS: frozenset[str] = frozenset({
    "eligible", "partial_arms", "named_arm", "reason",
})
ALLOWED_RECOMMENDATIONS_KEYS: frozenset[str] = frozenset({
    "pareto_frontier", "routing_pins", "excluded_partial",
})
ALLOWED_ROW_KEYS: frozenset[str] = frozenset({
    "arm_id", "attested", "best_level", "by_class", "core36", "core36_outcomes",
    "core36_scores", "cost_per_task", "effort_honoured", "errors", "gateway_errors",
    "harness", "headline", "jury", "latency", "level", "level_shown",
    "median_minutes", "median_output_tokens", "model", "name", "near_misses",
    "new_test_credit", "own_nonclient_18", "own_nonclient_outcomes", "own_work",
    "partial", "partial_reasons", "provider", "public", "public_18",
    "public_outcomes", "revisions", "route", "runs", "served", "served_from_run",
    "splits_run", "timeout_bound_s", "timeouts", "token_list_price", "tokens",
    "untested_level", "views",
})
ALLOWED_PAIR_KEYS: frozenset[str] = frozenset({
    "a", "a_harness", "a_level", "b", "b_harness", "b_level", "both_pass",
    "diff", "interval_95", "label", "mde_pp", "only_a", "only_b", "shared_tasks",
})
ALLOWED_EVCC_BLOCK_KEYS: frozenset[str] = frozenset({
    "entries", "incumbent_id", "label", "population_n",
})
ALLOWED_EVCC_ENTRY_KEYS: frozenset[str] = frozenset({
    "cost_basis", "evcc_cli_usd", "evcc_usd", "ladder_id", "n_graded", "pass_rate",
    "priced_task_share", "provider", "rungs", "unresolved_rungs", "vs_incumbent",
    "winner_eligible",
})
ALLOWED_VS_INCUMBENT_KEYS: frozenset[str] = frozenset({
    "challenger_evcc_usd", "challenger_pass_rate", "class_subset", "cost_basis",
    "directional", "incumbent_evcc_usd", "incumbent_id", "incumbent_pass_rate",
    "mde_pp", "mean_score_delta", "mean_score_delta_ci95", "pass_rate_delta_ci95",
    "population", "shared_priced_n",
})
ALLOWED_CLASS_SUBSET_KEYS: frozenset[str] = frozenset({
    "task_class", "shared_priced_n", "incumbent_pass_rate", "challenger_pass_rate",
    "pass_rate_delta_ci95", "mean_score_delta", "mean_score_delta_ci95", "mde_pp",
})
ALLOWED_JURY_SUMMARY_KEYS: frozenset[str] = frozenset({
    "scope", "instrument_sha256", "manifest_sha256", "answers_graded_by_jury",
    "judge_attempts", "health_per_arm", "per_defect_agreement_hardening",
    "score_gap_planning_strategic", "note",
})


class BundleValidationError(ValueError):
    """Fail-closed validation error carrying a machine-readable refusal code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def is_int(value: Any) -> TypeGuard[int]:
    """True when value is an int and not a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def is_finite_num(value: Any) -> TypeGuard[int | float]:
    """True when value is a finite int or float and not a bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_nonempty_str(value: Any) -> TypeGuard[str]:
    """True when value is a string with non-whitespace characters."""
    return isinstance(value, str) and bool(value.strip())


def check_allowed_keys(
    obj: dict[str, Any], allowed: frozenset[str], label: str, *, code: str = "private_content_leak"
) -> None:
    """Reject any key outside an explicit closed-world allowlist."""
    unknown = sorted(str(k) for k in obj if k not in allowed)
    if unknown:
        raise BundleValidationError(
            code,
            f"disallowed key(s) {unknown!r} in {label} (not in strict allowlist)",
        )


def _allowed_meta_value_ok(kind: str, val: Any) -> bool:
    if kind == "bool":
        return isinstance(val, bool)
    if kind == "int":
        return is_int(val)
    if kind == "num":
        return is_finite_num(val)
    return val is None or is_finite_num(val)


def _is_forbidden_private_field(key: str, val: Any) -> bool:
    low = key.lower()
    if low in _ALLOWED_SCALAR_META_KEYS:
        return not _allowed_meta_value_ok(_ALLOWED_SCALAR_META_KEYS[low], val)
    if low in FORBIDDEN_PRIVATE_KEYS or any(sub in low for sub in _FORBIDDEN_PRIVATE_SUBSTRINGS):
        return True
    tokens = {t for t in _TOKEN_SPLIT_RE.split(_CAMEL_RE.sub("_", key).lower()) if t}
    return bool(tokens & _FORBIDDEN_PRIVATE_TOKENS)


def check_no_private_keys(obj: Any, label: str) -> None:
    """Defense-in-depth scan rejecting private content keys in nested scorecard/metadata structures."""
    stack: list[Any] = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for key, val in cur.items():
                if isinstance(key, str) and _is_forbidden_private_field(key, val):
                    raise BundleValidationError(
                        "private_content_leak",
                        f"forbidden private key {key!r} found in {label}",
                    )
                stack.append(val)
        elif isinstance(cur, list):
            stack.extend(cur)


def validate_pin_allowlist(pin: dict[str, Any]) -> None:
    """Enforce closed-world key allowlist on the independent bundle pin and previous_pin."""
    check_allowed_keys(pin, ALLOWED_PIN_KEYS, "independent bundle pin")
    prev = pin.get("previous_pin")
    if prev is not None:
        if not isinstance(prev, dict):
            raise BundleValidationError("invalid_manifest", "pin previous_pin must be an object or null")
        check_allowed_keys(prev, ALLOWED_PREVIOUS_PIN_KEYS, "independent bundle pin.previous_pin")
    check_no_private_keys(pin, "independent bundle pin")


def validate_manifest_allowlist(manifest: dict[str, Any]) -> None:
    """Enforce closed-world key allowlists on bundle-manifest.json top-level and nested objects."""
    check_allowed_keys(manifest, ALLOWED_MANIFEST_KEYS, "bundle-manifest.json")
    fresh = manifest.get("freshness")
    if fresh is not None:
        if not isinstance(fresh, dict):
            raise BundleValidationError("invalid_manifest", "manifest freshness must be an object")
        check_allowed_keys(fresh, ALLOWED_FRESHNESS_KEYS, "bundle-manifest.json.freshness")
    scorecards = manifest.get("scorecards")
    if scorecards is not None:
        if not isinstance(scorecards, dict) or not all(is_nonempty_str(v) for v in scorecards.values()):
            raise BundleValidationError("invalid_manifest", "manifest scorecards must map suite names to file names")
        check_allowed_keys(scorecards, ALLOWED_SCORECARD_MAP_KEYS, "bundle-manifest.json.scorecards")
    files = manifest.get("files")
    if isinstance(files, dict):
        for rel, meta in files.items():
            if isinstance(meta, dict):
                check_allowed_keys(meta, ALLOWED_FILE_ENTRY_KEYS, f"bundle-manifest.json.files[{rel!r}]")
    prev = manifest.get("previous_bundle")
    if prev is not None:
        if not isinstance(prev, dict):
            raise BundleValidationError("invalid_manifest", "manifest previous_bundle must be an object or null")
        check_allowed_keys(prev, ALLOWED_PREVIOUS_BUNDLE_KEYS, "bundle-manifest.json.previous_bundle")
        if not all(is_nonempty_str(prev.get(k)) for k in ALLOWED_PREVIOUS_BUNDLE_KEYS):
            raise BundleValidationError("invalid_manifest", "manifest previous_bundle missing required string fields")


def _validate_cost_summary(obj: Any, label: str) -> None:
    if not isinstance(obj, dict) or not obj:
        raise BundleValidationError("invalid_manifest", f"{label} must be a non-empty object")
    check_allowed_keys(obj, ALLOWED_COST_SUMMARY_KEYS, label)
    if not is_nonempty_str(obj.get("basis")) or not is_nonempty_str(obj.get("note")):
        raise BundleValidationError("invalid_manifest", f"{label} missing basis or note")
    for num_key in ("arm_mean_usd_min", "arm_mean_usd_max", "sum_arm_total_usd"):
        if not (is_finite_num(obj.get(num_key)) and obj[num_key] >= 0):
            raise BundleValidationError("invalid_manifest", f"{label}.{num_key} must be a non-negative number")


def _validate_failure_summary(obj: Any, label: str) -> None:
    if not isinstance(obj, dict) or not obj:
        raise BundleValidationError("invalid_manifest", f"{label} must be a non-empty object")
    check_allowed_keys(obj, ALLOWED_FAILURE_SUMMARY_KEYS, label)
    for int_key in ALLOWED_FAILURE_SUMMARY_KEYS:
        if not (is_int(obj.get(int_key)) and obj[int_key] >= 0):
            raise BundleValidationError("invalid_manifest", f"{label}.{int_key} must be a non-negative int")


def _validate_jury_attempts(val: Any) -> None:
    if not isinstance(val, dict) or not val or not all(
        is_nonempty_str(k) and is_int(v) and v >= 0 for k, v in val.items()
    ):
        raise BundleValidationError("invalid_manifest", "provenance.failure_counts.workflow24_jury_attempts invalid")


def _validate_provenance_costs(prov: dict[str, Any]) -> None:
    costs = prov.get("costs")
    if not isinstance(costs, dict) or not costs:
        raise BundleValidationError("invalid_manifest", "provenance.costs must be a non-empty object")
    if "basis" in costs:
        _validate_cost_summary(costs, "provenance.costs")
        return
    check_allowed_keys(costs, ALLOWED_SCORECARD_MAP_KEYS, "provenance.costs")
    for suite, sub in costs.items():
        _validate_cost_summary(sub, f"provenance.costs.{suite}")


def _validate_provenance_failures(prov: dict[str, Any]) -> None:
    fc = prov.get("failure_counts")
    if not isinstance(fc, dict) or not fc:
        raise BundleValidationError("invalid_manifest", "provenance.failure_counts must be a non-empty object")
    if "infra" in fc:
        _validate_failure_summary(fc, "provenance.failure_counts")
        return
    check_allowed_keys(fc, ALLOWED_FAILURE_CONTAINER_KEYS, "provenance.failure_counts")
    for key, val in fc.items():
        if key in ALLOWED_SCORECARD_MAP_KEYS:
            _validate_failure_summary(val, f"provenance.failure_counts.{key}")
        elif key == "workflow24_jury_attempts":
            _validate_jury_attempts(val)
        elif not (is_int(val) and val >= 0):
            raise BundleValidationError("invalid_manifest", f"provenance.failure_counts.{key} must be a non-negative int")


def _validate_provenance_scalars(prov: dict[str, Any]) -> None:
    if prov.get("private_prompts_and_answers_excluded") is not True:
        raise BundleValidationError("invalid_manifest", "provenance.private_prompts_and_answers_excluded must be true")
    if not is_nonempty_str(prov.get("producer_repo")):
        raise BundleValidationError("invalid_manifest", "provenance.producer_repo must be a non-empty string")
    commit = prov.get("producer_commit")
    if not isinstance(commit, str) or not _FULL_SHA_RE.match(commit):
        raise BundleValidationError("invalid_manifest", f"provenance.producer_commit invalid: {commit!r}")
    for sha_key in ("core36_manifest_sha256", "workflow24_manifest_sha256", "workflow24_instrument_sha256"):
        val = prov.get(sha_key)
        if val is not None and (not isinstance(val, str) or not _SHA256_RE.match(val)):
            raise BundleValidationError("invalid_manifest", f"provenance.{sha_key} must be a 64-hex SHA-256 or null")


def _validate_provenance_counts_and_classes(prov: dict[str, Any]) -> None:
    eligible = prov.get("eligible_task_counts")
    if not isinstance(eligible, dict) or not eligible or not all(is_int(v) and v > 0 for v in eligible.values()):
        raise BundleValidationError("invalid_manifest", "provenance.eligible_task_counts must map to positive ints")
    check_allowed_keys(eligible, ALLOWED_ELIGIBLE_COUNT_KEYS, "provenance.eligible_task_counts")
    req_cls = prov.get("required_classes")
    if req_cls is None:
        return
    if not isinstance(req_cls, dict) or not req_cls:
        raise BundleValidationError("invalid_manifest", "provenance.required_classes must be a non-empty object")
    check_allowed_keys(req_cls, ALLOWED_REQUIRED_CLASS_KEYS, "provenance.required_classes")
    for suite, cls_list in req_cls.items():
        if not isinstance(cls_list, list) or not cls_list or not all(is_nonempty_str(c) for c in cls_list):
            raise BundleValidationError("invalid_manifest", f"provenance.required_classes.{suite} invalid")


def _validate_provenance_exclusions_and_uncertainty(prov: dict[str, Any]) -> None:
    excl = prov.get("exclusions")
    if not isinstance(excl, dict):
        raise BundleValidationError("invalid_manifest", "provenance.exclusions must be an object")
    check_allowed_keys(excl, ALLOWED_EXCLUSIONS_KEYS, "provenance.exclusions")
    for ex_key in ALLOWED_EXCLUSIONS_KEYS:
        ex_val = excl.get(ex_key)
        if not isinstance(ex_val, list) or not all(is_nonempty_str(x) for x in ex_val):
            raise BundleValidationError("invalid_manifest", f"provenance.exclusions.{ex_key} must be a string list")
    unc = prov.get("uncertainty")
    if not isinstance(unc, dict):
        raise BundleValidationError("incomplete_run", "provenance.uncertainty must be an object")
    check_allowed_keys(unc, ALLOWED_UNCERTAINTY_KEYS, "provenance.uncertainty")
    mde_vals = [v for k, v in unc.items() if k.endswith("_mde_pp")]
    if not is_nonempty_str(unc.get("interval_method")) or not mde_vals or not all(is_finite_num(v) and v > 0 for v in mde_vals):
        raise BundleValidationError("incomplete_run", "provenance.uncertainty missing interval_method or positive *_mde_pp")


def validate_manifest_provenance(manifest: dict[str, Any]) -> list[str]:
    """Verify manifest provenance against a strict closed-world key allowlist and return providers."""
    prov = manifest.get("provenance")
    if not isinstance(prov, dict):
        raise BundleValidationError("invalid_manifest", "manifest.provenance must be an object")
    check_allowed_keys(prov, ALLOWED_PROVENANCE_KEYS, "bundle-manifest.json.provenance")
    _validate_provenance_scalars(prov)
    raw_providers = prov.get("providers")
    if (
        not isinstance(raw_providers, list)
        or not raw_providers
        or not all(is_nonempty_str(p) for p in raw_providers)
        or len(set(raw_providers)) != len(raw_providers)
    ):
        raise BundleValidationError("invalid_manifest", "provenance.providers must be a non-empty unique string list")
    _validate_provenance_counts_and_classes(prov)
    _validate_provenance_exclusions_and_uncertainty(prov)
    _validate_provenance_costs(prov)
    _validate_provenance_failures(prov)
    return list(raw_providers)


def validate_metadata_json(meta_obj: Any, rel: str) -> set[str]:
    """Validate a bundle metadata JSON file with allowlists and return any declared health_per_arm IDs."""
    check_no_private_keys(meta_obj, rel)
    if not isinstance(meta_obj, dict):
        return set()
    if rel == "workflow24-jury-summary.json" or "health_per_arm" in meta_obj:
        check_allowed_keys(meta_obj, ALLOWED_JURY_SUMMARY_KEYS, rel)
        hpa = meta_obj.get("health_per_arm")
        if not isinstance(hpa, dict) or not hpa or not all(is_nonempty_str(k) and isinstance(v, dict) for k, v in hpa.items()):
            raise BundleValidationError("incomplete_run", f"{rel}: health_per_arm must be a non-empty arm map")
        return {str(k) for k in hpa}
    return set()
