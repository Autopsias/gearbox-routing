#!/usr/bin/env python3
"""eval_sensitivity.py — real-trial provenance verification and sensitivity self-checks.

Stdlib-only helper for eval_scoring.py. Enforces all-trials / all-reviewers live
provenance for real_trial payloads and runs missing-issue / spurious-issue
sensitivity injections under configured trial, cost, and timeout limits.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

_EVALS_DIR = Path(__file__).resolve().parent
if str(_EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(_EVALS_DIR))

import eval_runner as er  # noqa: E402

_REPLAY_MODES: frozenset[str] = frozenset({"offline_replay", "replay", "stub", "simulated", "mock", "synthetic"})


def _reviewer_has_live_provenance(reviewer: Mapping[str, Any]) -> bool:
    if reviewer.get("replay_stub_used") is True:
        return False
    bytes_sent = reviewer.get("bytes_sent")
    if not isinstance(bytes_sent, int) or isinstance(bytes_sent, bool) or bytes_sent <= 0:
        return False
    if reviewer.get("process_started") is not True:
        return False
    if not str(reviewer.get("observed_model") or "").strip():
        return False
    return str(reviewer.get("model_confirmation", "")).strip().lower() == "confirmed"


def _trial_has_replay_marker(trial: Mapping[str, Any]) -> bool:
    if trial.get("replay_stub_used") is True:
        return True
    mode = str(trial.get("execution_mode", "")).strip().lower()
    if mode in _REPLAY_MODES:
        return True
    for r in trial.get("reviewer_results", []):
        if isinstance(r, Mapping) and r.get("replay_stub_used") is True:
            return True
    return False


def trial_has_live_provenance(trial: Mapping[str, Any], *, default_exec_mode: str = "") -> bool:
    """Return True only when a trial and every completed reviewer carry live provenance."""
    if _trial_has_replay_marker(trial):
        return False
    mode = str(trial.get("execution_mode") or default_exec_mode).strip().lower()
    if mode != "live":
        return False
    if not str(trial.get("snapshot_digest") or "").strip() or not str(trial.get("packet_digest") or "").strip():
        return False
    completed = [
        r
        for r in trial.get("reviewer_results", [])
        if isinstance(r, Mapping) and str(r.get("status", "")).strip().lower() == "completed"
    ]
    if not completed:
        return False
    return all(_reviewer_has_live_provenance(r) for r in completed)


def _provenance_header_valid(observations: Mapping[str, Any]) -> tuple[bool, str]:
    top_mode = str(observations.get("execution_mode", "")).strip().lower()
    if top_mode != "live" or observations.get("replay_stub_used") is not False:
        return (False, "Unverified real_trial payload: top-level live execution_mode/replay_stub_used check failed; not counted as real-trial evidence.")
    prov = observations.get("real_trial_provenance")
    if not isinstance(prov, Mapping):
        return (False, "Unverified real_trial payload: missing real_trial_provenance metadata; not counted as real-trial evidence.")
    fixture_src = str(prov.get("fixture_source", "")).strip().lower()
    prov_ok = (
        prov.get("consent_confirmed") is True
        and prov.get("replay_stub_used") is False
        and bool(str(prov.get("recorded_at", "")).strip())
        and bool(fixture_src)
        and fixture_src not in _REPLAY_MODES
    )
    if not prov_ok:
        return (False, "Unverified real_trial payload: incomplete or non-live real_trial_provenance; not counted as real-trial evidence.")
    return (True, "")


def verify_real_observations(
    observations: Mapping[str, Any],
    trials: Sequence[Mapping[str, Any]],
    scored_trials: Sequence[Mapping[str, Any]],
) -> tuple[bool, str]:
    """Fail-closed verification requiring ALL executed trials and completed reviewers to carry live provenance."""
    source_kind = str(observations.get("source_kind", "unknown"))
    if source_kind != "real_trial" or not trials:
        return (
            False,
            "No real trial observations recorded yet; offline replay proves harness plumbing only, not live model quality.",
        )
    header_ok, header_err = _provenance_header_valid(observations)
    if not header_ok:
        return (False, header_err)

    valid_live_count = 0
    for trial, scored in zip(trials, scored_trials):
        if _trial_has_replay_marker(trial):
            return (False, "Unverified real_trial payload: replay markers present in one or more trials; not counted as real-trial evidence.")
        has_completed_rev = any(
            isinstance(r, Mapping) and str(r.get("status", "")).strip().lower() == "completed"
            for r in trial.get("reviewer_results", [])
        )
        if scored["valid_for_scoring"] or (not scored["capped"] and has_completed_rev):
            if not trial_has_live_provenance(trial, default_exec_mode="live"):
                return (False, "Unverified real_trial payload: one or more trials lack complete live reviewer provenance; not counted as real-trial evidence.")
        if scored["valid_for_scoring"]:
            valid_live_count += 1

    if valid_live_count == 0:
        return (False, "Unverified real_trial payload: zero completed live-provenance trials; not counted as real-trial evidence.")
    return (True, "Verified real trial observations included.")


def _replace_trials(base_obs: Mapping[str, Any], replacements: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    updated = copy.deepcopy(dict(base_obs))
    rep_map = {(t.get("case_id"), t.get("arm")): dict(t) for t in replacements}
    updated["trials"] = [
        rep_map.get((t.get("case_id"), t.get("arm")), t)
        for t in updated.get("trials", [])
    ]
    return updated


def _sensitivity_arms(baseline_obs: Mapping[str, Any], case_id: str, has_shared_repo: bool) -> tuple[str, ...]:
    if has_shared_repo:
        return ("pair_ab",)
    seen: list[str] = []
    for t in baseline_obs.get("trials", []):
        if isinstance(t, Mapping) and t.get("case_id") == case_id:
            arm = str(t.get("arm", ""))
            if arm and arm not in seen:
                seen.append(arm)
    return tuple(seen) if seen else ("pair_ab",)


def _consume_budget(
    trials: Sequence[Mapping[str, Any]],
    rem_trials: int | None,
    rem_cost: float | None,
) -> tuple[int | None, float | None]:
    for t in trials:
        if t.get("capped"):
            continue
        if rem_trials is not None:
            rem_trials = max(0, rem_trials - 1)
        if rem_cost is not None:
            rem_cost = max(0.0, rem_cost - float(t.get("known_cost_usd", 0.0)))
    return rem_trials, rem_cost


def run_sensitivity_checks(
    cases_data: Mapping[str, Any],
    baseline_obs: Mapping[str, Any],
    baseline_report: Mapping[str, Any],
    *,
    scorer: Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]],
    existing_repos: Mapping[str, Path] | None = None,
) -> dict[str, Any]:
    """Inject one known missing issue and one spurious issue while honoring configured limits."""
    limits = baseline_obs.get("limits", {}) if isinstance(baseline_obs.get("limits"), Mapping) else {}
    timeout_s = float(limits.get("timeout_seconds", 30.0))
    spent_trials = sum(1 for t in baseline_obs.get("trials", []) if isinstance(t, Mapping) and not t.get("capped"))
    spent_cost = float(baseline_report["plumbing_correctness"]["total_known_cost_usd"])
    rem_trials = max(0, int(limits["max_trials"]) - spent_trials) if limits.get("max_trials") is not None else None
    rem_cost = max(0.0, float(limits["max_cost_usd"]) - spent_cost) if limits.get("max_cost_usd") is not None else None
    base_ab = baseline_report["user_benefit"]["arms"].get("pair_ab")

    missing_cases = copy.deepcopy(dict(cases_data))
    target_missing = next(c for c in missing_cases["cases"] if c["id"] == "hidden-nested-project")
    target_missing["offline_replay"]["model_b"]["payload"]["findings"] = [
        f for f in target_missing["offline_replay"]["model_b"]["payload"]["findings"] if f.get("id") != "F-NESTED-A"
    ]
    miss_arms = _sensitivity_arms(baseline_obs, "hidden-nested-project", bool(existing_repos and "hidden-nested-project" in existing_repos))
    miss_obs = er.run_offline_comparison(
        {**missing_cases, "cases": [target_missing]},
        arms=miss_arms,
        max_cost_usd=rem_cost,
        max_trials=rem_trials,
        timeout_seconds=timeout_s,
        existing_repos=existing_repos,
    )
    rem_trials, rem_cost = _consume_budget(miss_obs["trials"], rem_trials, rem_cost)
    miss_pair_trial = next(t for t in miss_obs["trials"] if t["arm"] == "pair_ab")
    miss_ab = scorer(cases_data, _replace_trials(baseline_obs, miss_obs["trials"]))["user_benefit"]["arms"].get("pair_ab")
    missing_passed = bool(
        base_ab and miss_ab and not miss_pair_trial.get("capped")
        and miss_ab["verified_plan_changes"] == base_ab["verified_plan_changes"] - 1
        and miss_ab["missed_defects"] == base_ab["missed_defects"] + 1
        and base_ab["verified_additional_fixes"] is not None
        and miss_ab["verified_additional_fixes"] == base_ab["verified_additional_fixes"] - 1
    )

    spurious_cases = copy.deepcopy(dict(cases_data))
    target_clean = next(c for c in spurious_cases["cases"] if c["id"] == "clean-control")
    spurious_finding = copy.deepcopy(target_clean["sensitivity_spurious_finding"])
    target_clean["offline_replay"]["model_b"]["payload"]["findings"].append(spurious_finding)
    spur_arms = _sensitivity_arms(baseline_obs, "clean-control", bool(existing_repos and "clean-control" in existing_repos))
    spur_obs = er.run_offline_comparison(
        {**spurious_cases, "cases": [target_clean]},
        arms=spur_arms,
        max_cost_usd=rem_cost,
        max_trials=rem_trials,
        timeout_seconds=timeout_s,
        existing_repos=existing_repos,
    )
    spur_pair_trial = next(t for t in spur_obs["trials"] if t["arm"] == "pair_ab")
    spurious_report = scorer(cases_data, _replace_trials(baseline_obs, spur_obs["trials"]))
    spur_ab = spurious_report["user_benefit"]["arms"].get("pair_ab")
    spur_plumb = spurious_report["plumbing_correctness"]
    spurious_passed = bool(
        base_ab and spur_ab and not spur_pair_trial.get("capped")
        and spur_ab["false_alarms"] == base_ab["false_alarms"] + 1
        and spur_plumb["clean_control_false_alarms"]
        == baseline_report["plumbing_correctness"]["clean_control_false_alarms"] + 1
        and base_ab["precision"] is not None
        and spur_ab["precision"] is not None
        and spur_ab["precision"] < base_ab["precision"]
    )

    return {
        "passed": bool(missing_passed and spurious_passed),
        "injected_missing_issue": {
            "passed": missing_passed,
            "capped": bool(miss_pair_trial.get("capped")),
            "target_case": "hidden-nested-project",
            "removed_finding_id": "F-NESTED-A",
            "baseline_verified_plan_changes": base_ab["verified_plan_changes"] if base_ab else None,
            "mutated_verified_plan_changes": miss_ab["verified_plan_changes"] if miss_ab else None,
            "baseline_missed_defects": base_ab["missed_defects"] if base_ab else None,
            "mutated_missed_defects": miss_ab["missed_defects"] if miss_ab else None,
            "baseline_additional_fixes": base_ab["verified_additional_fixes"] if base_ab else None,
            "mutated_additional_fixes": miss_ab["verified_additional_fixes"] if miss_ab else None,
        },
        "injected_spurious_issue": {
            "passed": spurious_passed,
            "capped": bool(spur_pair_trial.get("capped")),
            "target_case": "clean-control",
            "injected_finding_id": spurious_finding["id"],
            "baseline_false_alarms": base_ab["false_alarms"] if base_ab else None,
            "mutated_false_alarms": spur_ab["false_alarms"] if spur_ab else None,
            "baseline_clean_control_false_alarms": baseline_report["plumbing_correctness"]["clean_control_false_alarms"],
            "mutated_clean_control_false_alarms": spur_plumb["clean_control_false_alarms"],
            "baseline_precision": base_ab["precision"] if base_ab else None,
            "mutated_precision": spur_ab["precision"] if spur_ab else None,
        },
    }
