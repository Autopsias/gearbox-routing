#!/usr/bin/env python3
"""eval_scoring.py — strict-contract scoring for /repo-review comparisons.

Stdlib-only. Enforces all-conditions-required contracts:
- Defect credit requires both a bound file+line match and claim substance.
- Trial eligibility requires complete arm protocol (exact reviewer count, zero failures/skips/caps).
- Paired gains require matching evidence, confirmed shared thinking level, limits, and 1:1 multiplicity.
- Real-trial evidence requires live provenance on every executed trial and completed reviewer.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

_EVALS_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _EVALS_DIR.parent / "scripts"
for _p in (str(_EVALS_DIR), str(_SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import eval_matching as em  # noqa: E402
import eval_runner as er  # noqa: E402
import eval_sensitivity as esens  # noqa: E402
import review_packet_scan as rps  # noqa: E402

PairKey = tuple[str, str, str, str, str, str]


def _score_single_trial(
    trial: Mapping[str, Any],
    case: Mapping[str, Any],
    observations: Mapping[str, Any],
) -> dict[str, Any]:
    expected = list(case.get("expected_plan_changes", []))
    rstats = em.derive_reviewer_stats(trial)
    arm = str(trial["arm"])
    trial_status = str(trial.get("status", "")).strip().lower()
    is_capped = bool(trial.get("capped", False)) or trial_status in ("capped", "stopped_limit") or rstats["quota_refused"] > 0
    unaccounted_fail = (
        1
        if (trial_status == "failed" and rstats["failed"] == 0 and rstats["refused"] == 0 and rstats["quota_refused"] == 0)
        else 0
    )
    errors = max(int(trial.get("errors_count", 0)), rstats["failed"], unaccounted_fail)
    skipped = max(int(trial.get("skipped_reviewers_count", 0)), rstats["refused"])
    valid = em.arm_protocol_ok(arm, trial_status, rstats, errors, skipped, is_capped)

    matched_ids: set[str] = set()
    false_alarms = 0
    if valid:
        issue_locs = em.build_issue_locations(trial)
        for item in trial.get("plan_items", []):
            if not isinstance(item, Mapping):
                continue
            did = em.match_plan_item_to_expected(item, expected, issue_locs)
            if did is not None:
                matched_ids.add(did)
            else:
                false_alarms += 1

    exp_dims = {str(d).strip() for d in case.get("expected_dimensions", []) if isinstance(d, str) and d.strip()}
    rev_dims = {str(d).strip() for d in trial.get("reviewed_dimensions", []) if isinstance(d, str) and d.strip()}
    declared_level = str(observations.get("shared_thinking_level") or "").strip().lower()
    trial_level, level_confirmed = em.trial_thinking_level_state(trial, declared_level)
    snap_digest = str(trial.get("snapshot_digest") or "").strip()
    ev_digest = str(trial.get("evidence_digest") or "").strip()
    limits_key = em.canonical_trial_limits(trial, observations)
    replicate_id = str(trial.get("replicate_id") or trial.get("run_id") or "").strip()
    pair_key: PairKey | None = (
        (str(trial["case_id"]), snap_digest, ev_digest, trial_level, limits_key, replicate_id)
        if (valid and snap_digest and level_confirmed)
        else None
    )

    return {
        "case_id": str(trial["case_id"]),
        "scenario": str(trial.get("scenario", case.get("scenario", ""))),
        "arm": arm,
        "status": trial_status,
        "valid_for_scoring": valid,
        "pair_key": pair_key,
        "replicate_id": replicate_id,
        "trial_thinking_level": trial_level,
        "trial_level_confirmed": level_confirmed,
        "expected_count": len(expected) if valid else 0,
        "matched_defect_ids": sorted(matched_ids),
        "verified_plan_changes": len(matched_ids),
        "missed_defects": (len(expected) - len(matched_ids)) if valid else 0,
        "false_alarms": false_alarms,
        "duplicates": int(trial.get("duplicates_collapsed", 0)) if valid else 0,
        "already_covered_excluded": len(trial.get("excluded_items", [])) if valid else 0,
        "open_questions": len(trial.get("open_questions", [])) if valid else 0,
        "expected_dims": len(exp_dims) if valid else 0,
        "covered_dims": len(exp_dims & rev_dims) if valid else 0,
        "elapsed_seconds": float(trial.get("elapsed_seconds", 0.0)),
        "known_cost_usd": rstats["known_cost_usd"],
        "known_cost_reviewers": rstats["known"],
        "unknown_cost_reviewers": rstats["unknown"],
        "errors": errors,
        "skipped": skipped,
        "capped": is_capped,
        "rejected_claims": int(trial.get("rejected_claims_count", 0)),
    }


def _invalidate_scored_trial(st: dict[str, Any]) -> None:
    st["valid_for_scoring"] = False
    st["pair_key"] = None
    st["expected_count"] = 0
    st["matched_defect_ids"] = []
    st["verified_plan_changes"] = 0
    st["missed_defects"] = 0
    st["false_alarms"] = 0
    st["duplicates"] = 0
    st["already_covered_excluded"] = 0
    st["open_questions"] = 0
    st["expected_dims"] = 0
    st["covered_dims"] = 0


def _index_pairable_trials(
    by_arm: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, dict[PairKey, list[Mapping[str, Any]]]]:
    indexed: dict[str, dict[PairKey, list[Mapping[str, Any]]]] = {}
    for arm, rows in by_arm.items():
        buckets: dict[PairKey, list[Mapping[str, Any]]] = {}
        for row in rows:
            pk = row.get("pair_key")
            if row["valid_for_scoring"] and isinstance(pk, tuple):
                buckets.setdefault(pk, []).append(row)
        indexed[arm] = buckets
    return indexed


def _defect_label(row: Mapping[str, Any], defect_id: str) -> str:
    rep = str(row.get("replicate_id", "")).strip()
    cid = str(row["case_id"])
    return f"{cid}@{rep}:{defect_id}" if rep else f"{cid}:{defect_id}"


def _paired_arm_slice(
    arm_index: Mapping[str, Mapping[PairKey, Sequence[Mapping[str, Any]]]],
    hi: str,
    lo: str,
) -> dict[str, Any]:
    hi_map = arm_index.get(hi, {})
    lo_map = arm_index.get(lo, {})
    matched_pairs: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    ambiguous = 0
    for key in sorted(set(hi_map) & set(lo_map)):
        hi_rows = hi_map[key]
        lo_rows = lo_map[key]
        if len(hi_rows) != 1 or len(lo_rows) != 1:
            ambiguous += 1
            continue
        matched_pairs.append((hi_rows[0], lo_rows[0]))

    if not matched_pairs:
        return {
            "matched_pairs": 0, "ambiguous": ambiguous,
            "added_count": None, "added_ids": [], "hi_only_ids": [], "lo_only_ids": [],
            "hi_total": None, "lo_total": None, "same_all": None,
            "fa": None, "time": None, "cost": None,
        }

    added_count = hi_total = lo_total = fa_delta = unk = 0
    time_delta = cost_delta = 0.0
    added_ids: list[str] = []
    lo_only_ids: list[str] = []
    same_all = True
    for hi_row, lo_row in matched_pairs:
        h_set = set(hi_row["matched_defect_ids"])
        l_set = set(lo_row["matched_defect_ids"])
        diff_hl = sorted(h_set - l_set)
        diff_lh = sorted(l_set - h_set)
        added_count += len(diff_hl)
        hi_total += len(h_set)
        lo_total += len(l_set)
        added_ids.extend(_defect_label(hi_row, did) for did in diff_hl)
        lo_only_ids.extend(_defect_label(lo_row, did) for did in diff_lh)
        if h_set != l_set:
            same_all = False
        fa_delta += int(hi_row["false_alarms"]) - int(lo_row["false_alarms"])
        time_delta += float(hi_row["elapsed_seconds"]) - float(lo_row["elapsed_seconds"])
        cost_delta += float(hi_row["known_cost_usd"]) - float(lo_row["known_cost_usd"])
        unk += int(hi_row["unknown_cost_reviewers"]) + int(lo_row["unknown_cost_reviewers"])

    return {
        "matched_pairs": len(matched_pairs),
        "ambiguous": ambiguous,
        "added_count": added_count,
        "added_ids": sorted(added_ids),
        "hi_only_ids": sorted(added_ids),
        "lo_only_ids": sorted(lo_only_ids),
        "hi_total": hi_total,
        "lo_total": lo_total,
        "same_all": same_all,
        "fa": fa_delta,
        "time": round(time_delta, 6),
        "cost": None if unk > 0 else round(cost_delta, 6),
    }


def _aggregate_arm(
    arm: str,
    scored_trials: Sequence[Mapping[str, Any]],
    arm_index: Mapping[str, Mapping[PairKey, Sequence[Mapping[str, Any]]]],
) -> dict[str, Any]:
    expected_total = sum(int(t["expected_count"]) for t in scored_trials)
    verified_total = sum(int(t["verified_plan_changes"]) for t in scored_trials)
    missed_total = sum(int(t["missed_defects"]) for t in scored_trials)
    false_alarms = sum(int(t["false_alarms"]) for t in scored_trials)
    denom = verified_total + false_alarms
    precision: float | None = round(verified_total / denom, 4) if denom > 0 else None

    found_ids = sorted({
        f"{t['case_id']}:{did}"
        for t in scored_trials
        if t["valid_for_scoring"]
        for did in t["matched_defect_ids"]
    })
    vs_single = _paired_arm_slice(arm_index, arm, "single_a")
    vs_repeat = _paired_arm_slice(arm_index, arm, "repeat_a")

    exp_dims = sum(int(t["expected_dims"]) for t in scored_trials)
    cov_dims = sum(int(t["covered_dims"]) for t in scored_trials)
    known_rev = sum(int(t["known_cost_reviewers"]) for t in scored_trials)
    unknown_rev = sum(int(t["unknown_cost_reviewers"]) for t in scored_trials)
    valid_count = sum(1 for t in scored_trials if t["valid_for_scoring"])

    return {
        "arm": arm,
        "trials": len(scored_trials),
        "valid_trials": valid_count,
        "incomplete_trials": len(scored_trials) - valid_count,
        "expected_plan_changes": expected_total,
        "verified_plan_changes": verified_total,
        "verified_additional_fixes": vs_single["added_count"],
        "additional_over_repeat": vs_repeat["added_count"],
        "false_alarms": false_alarms,
        "precision": precision,
        "missed_defects": missed_total,
        "duplicates": sum(int(t["duplicates"]) for t in scored_trials),
        "already_covered_excluded": sum(int(t["already_covered_excluded"]) for t in scored_trials),
        "open_questions": sum(int(t["open_questions"]) for t in scored_trials),
        "coverage": round(cov_dims / exp_dims, 4) if exp_dims > 0 else None,
        "coverage_numerator": cov_dims,
        "coverage_denominator": exp_dims,
        "defect_ids_found": found_ids,
        "elapsed_seconds": round(sum(float(t["elapsed_seconds"]) for t in scored_trials), 6),
        "known_cost_usd": round(sum(float(t["known_cost_usd"]) for t in scored_trials), 6),
        "known_cost_reviewers": known_rev,
        "unknown_cost_reviewers": unknown_rev,
        "cost_completeness": em.cost_completeness(known_rev, unknown_rev),
        "errors": sum(int(t["errors"]) for t in scored_trials),
        "skipped_trials": sum(int(t["skipped"]) for t in scored_trials),
        "capped_trials": sum(1 for t in scored_trials if t["capped"]),
    }


def _scan_reviewer_plumbing(
    trial: Mapping[str, Any],
    declared_level: str,
) -> tuple[int, int, bool, bool, bool]:
    completed = confirmed = 0
    excluded_seen = False
    excluded_ok = True
    is_excluded_case = trial.get("scenario") == "excluded_provider"
    trial_level = str(trial.get("shared_thinking_level") or declared_level).strip().lower()
    trial_level_matches_declared = bool(declared_level) and trial_level == declared_level
    for r in trial.get("reviewer_results", []):
        if not isinstance(r, Mapping):
            continue
        status = str(r.get("status", "")).strip().lower()
        if status == "completed":
            completed += 1
            if trial_level_matches_declared and em.reviewer_level_matches(r, declared_level):
                confirmed += 1
        if is_excluded_case and str(r.get("provider", "")).strip().lower() == "openai":
            excluded_seen = True
            if status != "refused" or int(r.get("bytes_sent", 0)) != 0 or bool(r.get("process_started", False)):
                excluded_ok = False
    return completed, confirmed, excluded_seen, excluded_ok, trial_level_matches_declared


def _digest_consistency(
    trials: Sequence[Mapping[str, Any]],
    scored_trials: Sequence[Mapping[str, Any]],
) -> bool | None:
    snaps_by_case: dict[str, set[str]] = {}
    ev_by_case: dict[str, set[str]] = {}
    uncapped = missing = 0
    for t, st in zip(trials, scored_trials):
        if st["capped"]:
            continue
        uncapped += 1
        cid = str(t["case_id"])
        digest = str(t.get("snapshot_digest") or "").strip()
        if digest:
            snaps_by_case.setdefault(cid, set()).add(digest)
        else:
            missing += 1
        ev = str(t.get("evidence_digest") or "").strip()
        if ev or cid in ev_by_case:
            ev_by_case.setdefault(cid, set()).add(ev)
    if uncapped == 0:
        return None
    if missing > 0 or not snaps_by_case:
        return False
    ev_ok = all(len(s) == 1 and "" not in s for s in ev_by_case.values()) if ev_by_case else True
    return all(len(s) == 1 for s in snaps_by_case.values()) and ev_ok


def _compute_plumbing_metrics(
    observations: Mapping[str, Any],
    trials: Sequence[Mapping[str, Any]],
    scored_trials: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    declared_level = str(observations.get("shared_thinking_level") or "").strip().lower()
    confirmed_levels = completed_reviewers = 0
    excluded_refused_ok = all_trial_levels_match = True
    excluded_seen = nested_detected = False

    for t, st in zip(trials, scored_trials):
        if t.get("scenario") == "hidden_nested_project" and t.get("nested_projects_detected"):
            nested_detected = True
        comp, conf, ex_seen, ex_ok, lvl_match = _scan_reviewer_plumbing(t, declared_level)
        completed_reviewers += comp
        confirmed_levels += conf
        if not st["capped"] and not lvl_match:
            all_trial_levels_match = False
        if ex_seen:
            excluded_seen = True
            excluded_refused_ok = excluded_refused_ok and ex_ok

    shared_level_consistent: bool | None = (
        None
        if completed_reviewers == 0
        else bool(declared_level and all_trial_levels_match and confirmed_levels == completed_reviewers)
    )
    known_rev = sum(int(s["known_cost_reviewers"]) for s in scored_trials)
    unknown_rev = sum(int(s["unknown_cost_reviewers"]) for s in scored_trials)
    return {
        "trials_total": len(trials),
        "trials_completed": sum(1 for s in scored_trials if s["status"] == "completed"),
        "trials_partial": sum(1 for s in scored_trials if s["status"] == "partial"),
        "errors": sum(int(s["errors"]) for s in scored_trials),
        "skipped_trials": sum(int(s["skipped"]) for s in scored_trials),
        "capped_trials": sum(1 for s in scored_trials if s["capped"]),
        "clean_control_false_alarms": sum(int(s["false_alarms"]) for s in scored_trials if s["scenario"] == "clean_code"),
        "snapshot_digest_consistent": _digest_consistency(trials, scored_trials),
        "shared_level_consistent": shared_level_consistent,
        "shared_level_confirmed_rate": round(confirmed_levels / completed_reviewers, 4) if completed_reviewers > 0 else None,
        "excluded_provider_refused_cleanly": (excluded_seen and excluded_refused_ok) if excluded_seen else None,
        "nested_project_detected": nested_detected,
        "rejected_unsupported_claims": sum(int(s["rejected_claims"]) for s in scored_trials),
        "total_elapsed_seconds": round(sum(float(s["elapsed_seconds"]) for s in scored_trials), 6),
        "total_known_cost_usd": round(sum(float(s["known_cost_usd"]) for s in scored_trials), 6),
        "known_cost_reviewers": known_rev,
        "unknown_cost_reviewers": unknown_rev,
        "cost_completeness": em.cost_completeness(known_rev, unknown_rev),
    }


def _compute_paired_deltas(
    arm_index: Mapping[str, Mapping[PairKey, Sequence[Mapping[str, Any]]]],
) -> dict[str, Any]:
    ra_sa = _paired_arm_slice(arm_index, "repeat_a", "single_a")
    ab_ra = _paired_arm_slice(arm_index, "pair_ab", "repeat_a")
    ab_ba = _paired_arm_slice(arm_index, "pair_ab", "pair_ba")
    sb_sa = _paired_arm_slice(arm_index, "single_b", "single_a")
    return {
        "second_attempt_gain": {
            "comparison": "repeat_a vs single_a",
            "matched_cases": ra_sa["matched_pairs"],
            "ambiguous_multiplicity_conditions": ra_sa["ambiguous"],
            "added_defect_ids": ra_sa["added_ids"],
            "added_count": ra_sa["added_count"],
            "extra_false_alarms": ra_sa["fa"],
            "extra_elapsed_seconds": ra_sa["time"],
            "extra_known_cost_usd": ra_sa["cost"],
        },
        "second_model_gain_over_repeat": {
            "comparison": "pair_ab vs repeat_a",
            "matched_cases": ab_ra["matched_pairs"],
            "ambiguous_multiplicity_conditions": ab_ra["ambiguous"],
            "added_defect_ids": ab_ra["added_ids"],
            "added_count": ab_ra["added_count"],
            "extra_false_alarms": ab_ra["fa"],
            "extra_elapsed_seconds": ab_ra["time"],
            "extra_known_cost_usd": ab_ra["cost"],
        },
        "order_symmetry": {
            "comparison": "pair_ab vs pair_ba",
            "matched_cases": ab_ba["matched_pairs"],
            "ambiguous_multiplicity_conditions": ab_ba["ambiguous"],
            "same_verified_plan_changes": ab_ba["same_all"],
            "ab_only_ids": ab_ba["hi_only_ids"],
            "ba_only_ids": ab_ba["lo_only_ids"],
        },
        "reviewer_strength": {
            "comparison": "single_b vs single_a",
            "matched_cases": sb_sa["matched_pairs"],
            "ambiguous_multiplicity_conditions": sb_sa["ambiguous"],
            "single_a_count": sb_sa["lo_total"],
            "single_b_count": sb_sa["hi_total"],
            "a_only_ids": sb_sa["lo_only_ids"],
            "b_only_ids": sb_sa["hi_only_ids"],
        },
    }


def score_observations(cases_data: Mapping[str, Any], observations: Mapping[str, Any]) -> dict[str, Any]:
    """Score saved or freshly executed observations into user benefit and plumbing reports."""
    cases_by_id = {str(c["id"]): c for c in cases_data.get("cases", [])}
    trials = [t for t in observations.get("trials", []) if isinstance(t, Mapping)]
    scored_trials: list[dict[str, Any]] = []
    by_arm: dict[str, list[dict[str, Any]]] = {}

    for t in trials:
        cid = str(t.get("case_id", ""))
        if cid not in cases_by_id:
            raise ValueError(f"unknown case_id in observations: {cid!r}")
        st = _score_single_trial(t, cases_by_id[cid], observations)
        scored_trials.append(st)
        by_arm.setdefault(st["arm"], []).append(st)

    source_kind = str(observations.get("source_kind", "unknown"))
    has_real, real_note = esens.verify_real_observations(observations, trials, scored_trials)
    if source_kind == "real_trial" and not has_real:
        for st in scored_trials:
            _invalidate_scored_trial(st)

    arm_index = _index_pairable_trials(by_arm)
    ordered_arms = [a for a in er.ARMS if a in by_arm] + sorted(a for a in by_arm if a not in er.ARMS)
    arms_map = {arm: _aggregate_arm(arm, by_arm[arm], arm_index) for arm in ordered_arms}
    public_breakdown = [{k: v for k, v in st.items() if k != "pair_key"} for st in scored_trials]

    return {
        "schema_version": "repo-review-eval-report/v1",
        "source_kind": source_kind,
        "has_real_observations": has_real,
        "real_observations_note": real_note,
        "shared_thinking_level": observations.get("shared_thinking_level"),
        "limits": dict(observations.get("limits", {})),
        "user_benefit": {
            "arms": arms_map,
            "paired_deltas": _compute_paired_deltas(arm_index),
        },
        "plumbing_correctness": _compute_plumbing_metrics(observations, trials, scored_trials),
        "case_breakdown": public_breakdown,
    }


def validate_observations_payload(raw: Any) -> dict[str, Any]:
    """Fail-closed validation for saved sanitized observations passed to --report."""
    if not isinstance(raw, dict):
        raise ValueError("observations file must be a JSON object")
    if raw.get("schema_version") != "repo-review-eval-observations/v1":
        raise ValueError(f"unsupported observations schema_version: {raw.get('schema_version')!r}")
    if not isinstance(raw.get("trials"), list):
        raise ValueError("observations.trials must be a list")
    is_clean, reason = rps.scan_outbound_bytes(json.dumps(raw, sort_keys=True).encode("utf-8"))
    if not is_clean:
        raise ValueError(f"unsanitized_observations_detected: {reason}")
    return raw


def run_sensitivity_checks(
    cases_data: Mapping[str, Any],
    baseline_obs: Mapping[str, Any],
    baseline_report: Mapping[str, Any],
    *,
    existing_repos: Mapping[str, Path] | None = None,
) -> dict[str, Any]:
    """Inject one known missing issue and one spurious issue while honoring configured limits."""
    return esens.run_sensitivity_checks(
        cases_data,
        baseline_obs,
        baseline_report,
        scorer=score_observations,
        existing_repos=existing_repos,
    )
