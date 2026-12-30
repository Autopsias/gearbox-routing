#!/usr/bin/env python3
"""Semantic validation helpers for pinned model-eval scorecards and provenance.

Enforces closed-world schema allowlists, canonical payload digests, private-content
exclusion, strict eligibility and run validation, active model reference integrity,
and pigeonhole-bounded full-coverage pairwise uncertainty matrices.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from modeval_evcc_checks import (
    CORE36_REQUIRED_CLASSES,
    WORKFLOW24_REQUIRED_CLASSES,
    is_valid_interval95,
    validate_scorecard_classes,
)
from modeval_schema_allowlist import (
    ALLOWED_ELIGIBILITY_KEYS,
    ALLOWED_PAIR_KEYS,
    ALLOWED_RECOMMENDATIONS_KEYS,
    ALLOWED_ROW_KEYS,
    ALLOWED_SCORECARD_KEYS,
    FORBIDDEN_PRIVATE_KEYS,
    BundleValidationError,
    check_allowed_keys,
    check_no_private_keys,
    is_finite_num,
    is_int,
    is_nonempty_str,
    validate_manifest_allowlist,
    validate_manifest_provenance,
    validate_metadata_json,
    validate_pin_allowlist,
)

__all__ = [
    "BundleValidationError",
    "CORE36_REQUIRED_CLASSES",
    "FORBIDDEN_PRIVATE_KEYS",
    "SUPPORTED_SCORECARD_DESIGN_REVISIONS",
    "WORKFLOW24_REQUIRED_CLASSES",
    "active_row_arm_ids",
    "canonical_payload_sha256",
    "check_no_private_keys",
    "is_finite_num",
    "is_int",
    "validate_manifest_allowlist",
    "validate_manifest_provenance",
    "validate_metadata_json",
    "validate_pin_allowlist",
    "validate_scorecard",
]

SUPPORTED_SCORECARD_DESIGN_REVISIONS: frozenset[int] = frozenset({2})
ALLOWED_PAIR_LABELS: frozenset[str] = frozenset({
    "real", "no measured difference", "different harness", "too few shared tasks",
})
MAX_PARTIAL_BELOW_CEILING: float = 0.9


def canonical_payload_sha256(scorecard: dict[str, Any]) -> str:
    """Match scorecard_workflow.py::_canonical_sha over payload without payload_sha256."""
    body = {k: v for k, v in scorecard.items() if k != "payload_sha256"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def active_row_arm_ids(rows: list[dict[str, Any]]) -> set[str]:
    """Return canonical arm IDs (prov:bare_model@level and explicit arm_id) for active rows."""
    ids: set[str] = set()
    for row in rows:
        prov, model, level = str(row["provider"]), str(row["model"]), str(row["level"])
        ids.add(f"{prov}:{model.split('@', 1)[0]}@{level}")
        ids.add(f"{prov}:{model}@{level}")
        if is_nonempty_str(row.get("arm_id")):
            ids.add(str(row["arm_id"]))
    return ids


def _validate_eligibility(sc: dict[str, Any], rel: str, mode: str) -> None:
    if mode not in ("combined", "workflow24") and "eligibility" not in sc:
        return
    elig = sc.get("eligibility")
    if not isinstance(elig, dict):
        raise BundleValidationError("incomplete_run", f"{rel}: eligibility must be an object")
    check_allowed_keys(elig, ALLOWED_ELIGIBILITY_KEYS, f"{rel}.eligibility")
    partial_arms = elig.get("partial_arms")
    if elig.get("eligible") is not True or not isinstance(partial_arms, list) or len(partial_arms) > 0:
        raise BundleValidationError("incomplete_run", f"{rel}: eligibility requires eligible=true and partial_arms=[]")
    if "reason" in elig and not is_nonempty_str(elig["reason"]):
        raise BundleValidationError("incomplete_run", f"{rel}: eligibility.reason must be a non-empty string")
    if "named_arm" in elig and elig["named_arm"] is not None and not is_nonempty_str(elig["named_arm"]):
        raise BundleValidationError("incomplete_run", f"{rel}: eligibility.named_arm must be a string or null")


def _validate_single_row(row: Any, idx: int, rel: str, total_n: int) -> tuple[dict[str, Any], tuple[str, str], str | None]:
    if not isinstance(row, dict):
        raise BundleValidationError("incomplete_run", f"{rel}: row[{idx}] is not an object")
    check_allowed_keys(row, ALLOWED_ROW_KEYS, f"{rel}.rows[{idx}]")
    if row.get("partial") is True:
        raise BundleValidationError("incomplete_run", f"{rel}: active row {row.get('arm_id') or idx} is partial")
    if not all(is_nonempty_str(row.get(req)) for req in ("provider", "model", "level", "name", "level_shown")):
        raise BundleValidationError("incomplete_run", f"{rel}: row[{idx}] missing provider/model/level/name/level_shown")
    err = row.get("errors")
    if not isinstance(err, dict) or not all(is_int(err.get(k)) and err[k] >= 0 for k in ("infra", "materialisation_failed", "timeouts")):
        raise BundleValidationError("incomplete_run", f"{rel}: row[{idx}] missing valid error counts")
    tlp = row.get("token_list_price")
    if not isinstance(tlp, dict) or not (is_int(tlp.get("n_priced")) and tlp["n_priced"] >= 0) or not (
        is_finite_num(tlp.get("total_usd")) and tlp["total_usd"] >= 0
    ):
        raise BundleValidationError("incomplete_run", f"{rel}: row[{idx}] missing valid token_list_price")
    c36 = row.get("core36")
    if not isinstance(c36, dict) or not (is_int(c36.get("n")) and 0 < c36["n"] <= total_n):
        raise BundleValidationError("incomplete_run", f"{rel}: row[{idx}] invalid core36.n {c36!r}")
    arm_id = row.get("arm_id")
    if arm_id is not None and not is_nonempty_str(arm_id):
        raise BundleValidationError("incomplete_run", f"{rel}: row[{idx}] invalid arm_id {arm_id!r}")
    return row, (str(row["name"]), str(row["level_shown"])), arm_id


def _validate_scorecard_rows(sc: dict[str, Any], rel: str, expected_providers: list[str], total_n: int) -> list[dict[str, Any]]:
    rows = sc.get("rows")
    if not isinstance(rows, list) or len(rows) < 2:
        raise BundleValidationError("incomplete_run", f"{rel}: rows must contain at least 2 active arms")
    valid_rows: list[dict[str, Any]] = []
    seen_identities: set[tuple[str, str]] = set()
    seen_arm_ids: set[str] = set()
    for idx, raw_row in enumerate(rows):
        row, ident, arm_id = _validate_single_row(raw_row, idx, rel, total_n)
        if ident in seen_identities:
            raise BundleValidationError("incomplete_run", f"{rel}: duplicate active row identity {ident!r}")
        seen_identities.add(ident)
        if arm_id is not None:
            if arm_id in seen_arm_ids:
                raise BundleValidationError("incomplete_run", f"{rel}: duplicate active arm_id {arm_id!r}")
            seen_arm_ids.add(arm_id)
        valid_rows.append(row)
    missing_providers = sorted(set(expected_providers) - {str(r["provider"]) for r in valid_rows})
    if missing_providers:
        raise BundleValidationError("incomplete_run", f"{rel}: rows missing declared providers {missing_providers}")
    return valid_rows


def _validate_runs(sc: dict[str, Any], rel: str, rows: list[dict[str, Any]], mode: str) -> list[str]:
    runs = sc.get("runs")
    if (
        not isinstance(runs, list)
        or not runs
        or not all(is_nonempty_str(r) for r in runs)
        or len(set(runs)) != len(runs)
    ):
        raise BundleValidationError("incomplete_run", f"{rel}: runs must be a non-empty list of unique non-empty strings")
    sc_run_names = {Path(r).name for r in runs}
    row_run_names: set[str] = set()
    for idx, row in enumerate(rows):
        rr = row.get("runs")
        if not isinstance(rr, list) or not rr or not all(is_nonempty_str(x) for x in rr):
            raise BundleValidationError("incomplete_run", f"{rel}: row[{idx}] missing valid runs list")
        row_run_names.update(Path(x).name for x in rr)
    if not row_run_names.issubset(sc_run_names):
        raise BundleValidationError("incomplete_run", f"{rel}: row runs reference unknown scorecard runs")
    if mode in ("core36", "workflow24") and sc_run_names != row_run_names:
        raise BundleValidationError("incomplete_run", f"{rel}: runs do not match active row runs")
    return list(runs)


def _check_arm_list(values: Any, active_ids: set[str], label: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(values, list) or (not allow_empty and not values) or not all(is_nonempty_str(a) for a in values):
        raise BundleValidationError("incomplete_run", f"{label} must be a list of non-empty arm IDs")
    missing = [a for a in values if a not in active_ids]
    if missing:
        raise BundleValidationError("incomplete_run", f"{label} references inactive/missing model(s): {missing}")
    return list(values)


def _validate_recommendations(sc: dict[str, Any], rel: str, mode: str, active_ids: set[str]) -> None:
    recs = sc.get("recommendations")
    if recs is None:
        if mode in ("combined", "workflow24"):
            raise BundleValidationError("incomplete_run", f"{rel}: missing recommendations block")
        return
    if not isinstance(recs, dict):
        raise BundleValidationError("incomplete_run", f"{rel}: recommendations must be an object")
    check_allowed_keys(recs, ALLOWED_RECOMMENDATIONS_KEYS, f"{rel}.recommendations")
    pf_map = recs.get("pareto_frontier")
    if not isinstance(pf_map, dict) or not pf_map:
        raise BundleValidationError("incomplete_run", f"{rel}: recommendations.pareto_frontier must be a non-empty object")
    for view, arms in pf_map.items():
        _check_arm_list(arms, active_ids, f"{rel}: recommendations.pareto_frontier[{view!r}]")
    rp_map = recs.get("routing_pins")
    if not isinstance(rp_map, dict) or not rp_map:
        raise BundleValidationError("incomplete_run", f"{rel}: recommendations.routing_pins must be a non-empty object")
    for view, cls_map in rp_map.items():
        if not isinstance(cls_map, dict) or not cls_map:
            raise BundleValidationError("incomplete_run", f"{rel}: recommendations.routing_pins[{view!r}] empty")
        for cls_name, arm in cls_map.items():
            if not is_nonempty_str(arm) or arm not in active_ids:
                raise BundleValidationError(
                    "incomplete_run", f"{rel}: recommendations.routing_pins[{view!r}][{cls_name!r}] missing from rows: {arm!r}"
                )
    excl = recs.get("excluded_partial")
    if not isinstance(excl, list) or len(excl) > 0:
        raise BundleValidationError("incomplete_run", f"{rel}: recommendations.excluded_partial must be []")


def _validate_split_arm_coverage(
    sc: dict[str, Any], rel: str, mode: str, rows: list[dict[str, Any]], active_ids: set[str], floor_ratio: float
) -> None:
    if mode != "combined":
        total_n = int(sc["core36_N"])
        for row in rows:
            if row["core36"]["n"] < floor_ratio * total_n:
                raise BundleValidationError("incomplete_run", f"{rel}: active row {row['name']} below coverage floor")
        return
    both = set(_check_arm_list(sc.get("both_splits_arms"), active_ids, f"{rel}: both_splits_arms"))
    c36_only = set(_check_arm_list(sc.get("core36_only_arms"), active_ids, f"{rel}: core36_only_arms", allow_empty=True))
    wf_only = set(_check_arm_list(sc.get("workflow24_only_arms"), active_ids, f"{rel}: workflow24_only_arms", allow_empty=True))
    if (both & c36_only) or (both & wf_only) or (c36_only & wf_only):
        raise BundleValidationError("incomplete_run", f"{rel}: split arm lists overlap")
    row_ids = {str(r["arm_id"]) for r in rows if is_nonempty_str(r.get("arm_id"))}
    if len(row_ids) != len(rows) or (both | c36_only | wf_only) != row_ids:
        raise BundleValidationError("incomplete_run", f"{rel}: split arm partition disagrees with active rows")
    vn = sc.get("view_N") or {}
    for row in rows:
        aid = str(row["arm_id"])
        split_n = int(vn["combined"]) if aid in both else (int(vn["core36"]) if aid in c36_only else int(vn["workflow24"]))
        if row["core36"]["n"] < floor_ratio * split_n:
            raise BundleValidationError("incomplete_run", f"{rel}: active row {aid!r} n={row['core36']['n']} below split floor")


def _validate_referenced_models(
    sc: dict[str, Any], rel: str, mode: str, rows: list[dict[str, Any]], floor_ratio: float
) -> set[str]:
    active_ids = active_row_arm_ids(rows)
    active_names = {str(r["name"]) for r in rows}
    baseline = sc.get("baseline")
    if not is_nonempty_str(baseline) or baseline not in active_names:
        raise BundleValidationError("incomplete_run", f"{rel}: baseline {baseline!r} missing from active rows")
    _check_arm_list(sc.get("pareto_frontier"), active_ids, f"{rel}: pareto_frontier")
    _validate_recommendations(sc, rel, mode, active_ids)
    _validate_split_arm_coverage(sc, rel, mode, rows, active_ids, floor_ratio)
    return active_ids


def _validate_pair_uncertainty(
    pr: dict[str, Any], idx: int, rel: str, label: str, shared: int, coverage_floor: float
) -> bool:
    requires_ci = shared >= coverage_floor
    if requires_ci and label == "too few shared tasks":
        raise BundleValidationError(
            "incomplete_run", f"{rel}: pair[{idx}] full-coverage pair (shared_tasks={shared}) cannot be labeled 'too few shared tasks'"
        )
    if not requires_ci and label != "too few shared tasks":
        raise BundleValidationError("incomplete_run", f"{rel}: pair[{idx}] low-overlap pair must be labeled 'too few shared tasks'")
    if requires_ci:
        if not is_valid_interval95(pr.get("interval_95")) or not (is_finite_num(pr.get("mde_pp")) and pr["mde_pp"] > 0):
            raise BundleValidationError("incomplete_run", f"{rel}: pair[{idx}] missing interval_95 or positive mde_pp")
        return True
    if shared > 0 and not (is_finite_num(pr.get("mde_pp")) and pr["mde_pp"] > 0):
        raise BundleValidationError("incomplete_run", f"{rel}: pair[{idx}] missing positive mde_pp for shared_tasks={shared}")
    if pr.get("interval_95") is not None and not is_valid_interval95(pr.get("interval_95")):
        raise BundleValidationError("incomplete_run", f"{rel}: pair[{idx}] invalid interval_95")
    return False


def _validate_single_pair(
    pr: Any,
    idx: int,
    rel: str,
    *,
    expected_pairs: set[frozenset[tuple[str, str]]],
    seen_pairs: set[frozenset[tuple[str, str]]],
    row_n_by_key: dict[tuple[str, str], int],
    total_n: int,
    coverage_floor: float,
) -> bool:
    if not isinstance(pr, dict):
        raise BundleValidationError("incomplete_run", f"{rel}: pair[{idx}] is not an object")
    check_allowed_keys(pr, ALLOWED_PAIR_KEYS, f"{rel}.pairs[{idx}]")
    if not all(is_nonempty_str(pr.get(k)) for k in ("a", "a_level", "b", "b_level", "label")):
        raise BundleValidationError("incomplete_run", f"{rel}: pair[{idx}] missing a/a_level/b/b_level/label")
    label = str(pr["label"])
    if label not in ALLOWED_PAIR_LABELS:
        raise BundleValidationError("incomplete_run", f"{rel}: pair[{idx}] unsupported label {label!r}")
    end_a, end_b = (str(pr["a"]), str(pr["a_level"])), (str(pr["b"]), str(pr["b_level"]))
    if end_a == end_b:
        raise BundleValidationError("incomplete_run", f"{rel}: pair[{idx}] is a self-comparison {end_a!r}")
    pair_key = frozenset((end_a, end_b))
    if pair_key not in expected_pairs or pair_key in seen_pairs:
        raise BundleValidationError("incomplete_run", f"{rel}: pair[{idx}] unknown or duplicate comparison {end_a!r} vs {end_b!r}")
    seen_pairs.add(pair_key)
    shared = pr.get("shared_tasks")
    na, nb = row_n_by_key[end_a], row_n_by_key[end_b]
    min_shared, max_shared = max(0, na + nb - total_n), min(na, nb)
    if not is_int(shared) or shared < min_shared or shared > max_shared:
        raise BundleValidationError(
            "incomplete_run", f"{rel}: pair[{idx}] shared_tasks={shared!r} outside [{min_shared}, {max_shared}]"
        )
    return _validate_pair_uncertainty(pr, idx, rel, label, shared, coverage_floor)


def _validate_scorecard_pairs(
    sc: dict[str, Any], rel: str, rows: list[dict[str, Any]], total_n: int, floor_ratio: float
) -> None:
    if not is_finite_num(sc.get("min_detectable_diff")) or sc["min_detectable_diff"] <= 0:
        raise BundleValidationError("incomplete_run", f"{rel}: missing positive min_detectable_diff")
    row_keys = [(str(r["name"]), str(r["level_shown"])) for r in rows]
    row_n_by_key = {(str(r["name"]), str(r["level_shown"])): int(r["core36"]["n"]) for r in rows}
    expected_pairs = {
        frozenset((row_keys[i], row_keys[j]))
        for i in range(len(row_keys))
        for j in range(i + 1, len(row_keys))
    }
    pairs = sc.get("pairs")
    if not isinstance(pairs, list) or len(pairs) != len(expected_pairs) or not pairs:
        raise BundleValidationError(
            "incomplete_run",
            f"{rel}: pairs count {len(pairs) if isinstance(pairs, list) else None!r} != expected {len(expected_pairs)}",
        )
    seen_pairs: set[frozenset[tuple[str, str]]] = set()
    complete_ci_pairs = 0
    coverage_floor = floor_ratio * total_n
    for idx, pr in enumerate(pairs):
        if _validate_single_pair(
            pr, idx, rel, expected_pairs=expected_pairs, seen_pairs=seen_pairs,
            row_n_by_key=row_n_by_key, total_n=total_n, coverage_floor=coverage_floor,
        ):
            complete_ci_pairs += 1
    if seen_pairs != expected_pairs or complete_ci_pairs == 0:
        raise BundleValidationError("incomplete_run", f"{rel}: incomplete pairwise uncertainty matrix")


def _extract_total_n_and_floor(sc: dict[str, Any], rel: str, mode: str) -> tuple[int, float]:
    pb = sc.get("partial_below")
    if not is_finite_num(pb) or pb <= 0.0 or pb > 0.95:
        raise BundleValidationError("incomplete_run", f"{rel}: invalid partial_below {pb!r}")
    floor_ratio = min(float(pb), MAX_PARTIAL_BELOW_CEILING)
    total_n = sc.get("core36_N")
    if not is_int(total_n) or total_n <= 0:
        raise BundleValidationError("incomplete_run", f"{rel}: missing positive core36_N")
    if mode in ("combined", "workflow24"):
        vn = sc.get("view_N")
        expected_key = "combined" if mode == "combined" else "workflow24"
        if not isinstance(vn, dict) or not is_int(vn.get(expected_key)) or vn[expected_key] != total_n:
            raise BundleValidationError("incomplete_run", f"{rel}: view_N.{expected_key} disagrees with core36_N")
    return total_n, floor_ratio


def _validate_manifest_hashes(sc: dict[str, Any], rel: str, mode: str, manifest: dict[str, Any]) -> None:
    prov = manifest.get("provenance") or {}
    if mode in ("combined", "core36") and sc.get("core36_manifest_sha256") != prov.get("core36_manifest_sha256"):
        raise BundleValidationError("hash_mismatch", f"{rel}: core36_manifest_sha256 disagrees with bundle manifest")
    if mode in ("combined", "workflow24"):
        if sc.get("workflow24_manifest_sha256") != prov.get("workflow24_manifest_sha256"):
            raise BundleValidationError("hash_mismatch", f"{rel}: workflow24_manifest_sha256 disagrees with manifest")
        if sc.get("workflow24_instrument_sha256") != prov.get("workflow24_instrument_sha256"):
            raise BundleValidationError("hash_mismatch", f"{rel}: workflow24_instrument_sha256 disagrees with manifest")


def validate_scorecard(
    sc: dict[str, Any], rel: str, manifest: dict[str, Any], expected_providers: list[str]
) -> dict[str, Any]:
    """Verify scorecard allowlist, version, payload_sha256, hashes, completeness, and privacy."""
    check_allowed_keys(sc, ALLOWED_SCORECARD_KEYS, rel)
    check_no_private_keys(sc, rel)
    drev = sc.get("design_revision")
    if not is_int(drev) or drev not in SUPPORTED_SCORECARD_DESIGN_REVISIONS:
        raise BundleValidationError("unsupported_version", f"{rel}: unsupported design_revision {drev!r}")
    mode = sc.get("mode")
    if mode not in ("combined", "workflow24", "core36"):
        raise BundleValidationError("unsupported_version", f"{rel}: unsupported scorecard mode {mode!r}")
    if mode in ("combined", "workflow24") or "payload_sha256" in sc:
        expected_payload = sc.get("payload_sha256")
        actual_payload = canonical_payload_sha256(sc)
        if expected_payload != actual_payload:
            raise BundleValidationError("payload_hash_mismatch", f"{rel}: payload_sha256 {expected_payload!r} != computed {actual_payload}")
    _validate_manifest_hashes(sc, rel, mode, manifest)
    _validate_eligibility(sc, rel, mode)
    total_n, floor_ratio = _extract_total_n_and_floor(sc, rel, mode)
    rows = _validate_scorecard_rows(sc, rel, expected_providers, total_n)
    runs = _validate_runs(sc, rel, rows, mode)
    _validate_referenced_models(sc, rel, mode, rows, floor_ratio)
    _validate_scorecard_pairs(sc, rel, rows, total_n, floor_ratio)
    validate_scorecard_classes(sc, rel, mode, expected_providers, rows)
    return {
        "mode": mode, "design_revision": drev, "arms": len(rows), "runs": len(runs),
        "providers": sorted({str(r["provider"]) for r in rows}),
        "core36_N": sc.get("core36_N"), "view_N": sc.get("view_N"),
        "min_detectable_diff": sc.get("min_detectable_diff"),
        "eligible": (sc.get("eligibility") or {}).get("eligible", True),
    }
