"""Tests for skills/repo-review/evals/compare_reviews.py."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

_EVALS_DIR = Path(__file__).resolve().parent
if str(_EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(_EVALS_DIR))

import _eval_test_helpers as th  # noqa: E402
import compare_reviews as cr  # noqa: E402

_rev = th.make_reviewer
_trial = th.make_trial
_obs = th.make_obs
_auth_issue = th.make_auth_issue


@pytest.fixture(scope="module")
def self_check_bundle() -> dict[str, Any]:
    return cr.run_self_check(cr.DEFAULT_CASES_PATH)


def test_cases_cover_all_six_required_scenarios() -> None:
    cases_data = cr.load_cases_file(cr.DEFAULT_CASES_PATH)
    scenarios = {str(c["scenario"]) for c in cases_data["cases"]}
    assert scenarios == {
        "clean_code",
        "hidden_nested_project",
        "outage_missing_recovery",
        "already_covered_fix",
        "contradictory_reviewers",
        "excluded_provider",
    }


def test_self_check_separates_user_benefit_and_plumbing(self_check_bundle: dict[str, Any]) -> None:
    report = self_check_bundle["report"]
    assert report["source_kind"] == "offline_replay"
    assert report["has_real_observations"] is False
    assert "No real trial observations" in report["real_observations_note"]

    arms = report["user_benefit"]["arms"]
    assert list(arms.keys()) == ["single_a", "repeat_a", "single_b", "pair_ab", "pair_ba"]

    # Complete-protocol trials: single_a & repeat_a complete 6/6; single_b, pair_ab, pair_ba complete 4/6 (2 incomplete: outage + excluded).
    assert arms["single_a"]["valid_trials"] == 6
    assert arms["single_a"]["expected_plan_changes"] == 6
    assert arms["single_a"]["verified_plan_changes"] == 3
    assert arms["repeat_a"]["valid_trials"] == 6
    assert arms["repeat_a"]["verified_plan_changes"] == 4
    assert arms["repeat_a"]["verified_additional_fixes"] == 1
    assert arms["single_b"]["valid_trials"] == 4
    assert arms["single_b"]["incomplete_trials"] == 2
    assert arms["single_b"]["verified_plan_changes"] == 4
    assert arms["pair_ab"]["valid_trials"] == 4
    assert arms["pair_ab"]["incomplete_trials"] == 2
    assert arms["pair_ab"]["expected_plan_changes"] == 4
    assert arms["pair_ab"]["verified_plan_changes"] == 4
    assert arms["pair_ab"]["verified_additional_fixes"] == 3
    assert arms["pair_ab"]["additional_over_repeat"] == 2
    assert arms["pair_ba"]["verified_plan_changes"] == 4
    assert arms["pair_ab"]["false_alarms"] == 0
    assert arms["pair_ab"]["precision"] == 1.0
    assert arms["pair_ab"]["missed_defects"] == 0
    assert arms["pair_ab"]["duplicates"] >= 2
    assert arms["pair_ab"]["already_covered_excluded"] == 1
    assert arms["pair_ab"]["open_questions"] == 1

    deltas = report["user_benefit"]["paired_deltas"]
    assert deltas["second_attempt_gain"]["matched_cases"] == 6
    assert deltas["second_attempt_gain"]["added_count"] == 1
    assert deltas["second_model_gain_over_repeat"]["matched_cases"] == 4
    assert deltas["second_model_gain_over_repeat"]["added_count"] == 2
    assert deltas["order_symmetry"]["matched_cases"] == 4
    assert deltas["order_symmetry"]["same_verified_plan_changes"] is True
    assert deltas["reviewer_strength"]["matched_cases"] == 4
    assert deltas["reviewer_strength"]["single_a_count"] == 1
    assert deltas["reviewer_strength"]["single_b_count"] == 4

    plumb = report["plumbing_correctness"]
    assert plumb["trials_total"] == 30
    assert plumb["trials_completed"] == 24
    assert plumb["trials_partial"] == 4
    assert plumb["errors"] == 3
    assert plumb["skipped_trials"] == 3
    assert plumb["capped_trials"] == 0
    assert plumb["clean_control_false_alarms"] == 0
    assert plumb["snapshot_digest_consistent"] is True
    assert plumb["shared_level_consistent"] is True
    assert plumb["shared_level_confirmed_rate"] == 1.0
    assert plumb["excluded_provider_refused_cleanly"] is True
    assert plumb["nested_project_detected"] is True


def test_sensitivity_self_check_catches_missing_and_spurious_issues(self_check_bundle: dict[str, Any]) -> None:
    sens = self_check_bundle["sensitivity"]
    assert sens["passed"] is True

    miss = sens["injected_missing_issue"]
    assert miss["passed"] is True
    assert miss["mutated_verified_plan_changes"] == miss["baseline_verified_plan_changes"] - 1
    assert miss["mutated_missed_defects"] == miss["baseline_missed_defects"] + 1
    assert miss["mutated_additional_fixes"] == miss["baseline_additional_fixes"] - 1

    spur = sens["injected_spurious_issue"]
    assert spur["passed"] is True
    assert spur["mutated_false_alarms"] == spur["baseline_false_alarms"] + 1
    assert spur["mutated_clean_control_false_alarms"] == spur["baseline_clean_control_false_alarms"] + 1
    assert spur["mutated_precision"] < spur["baseline_precision"]


def test_missing_costs_stay_unknown(self_check_bundle: dict[str, Any]) -> None:
    report = self_check_bundle["report"]
    arms = report["user_benefit"]["arms"]
    assert arms["single_a"]["cost_completeness"] == "complete"
    assert arms["single_b"]["cost_completeness"] == "all_unknown"
    assert arms["single_b"]["unknown_cost_reviewers"] > 0
    assert arms["pair_ab"]["cost_completeness"] == "partial_unknown"
    assert arms["pair_ab"]["unknown_cost_reviewers"] > 0
    deltas = report["user_benefit"]["paired_deltas"]
    assert deltas["second_attempt_gain"]["extra_known_cost_usd"] is not None
    assert deltas["second_model_gain_over_repeat"]["extra_known_cost_usd"] is None


def test_explicit_trial_and_cost_caps_record_capped_trials() -> None:
    cases_data = cr.load_cases_file(cr.DEFAULT_CASES_PATH)
    subset = {**cases_data, "cases": [cases_data["cases"][0]]}

    capped_by_trials = cr.run_offline_comparison(subset, arms=("single_a", "repeat_a", "pair_ab"), max_trials=1)
    rep_trials = cr.score_observations(subset, capped_by_trials)
    assert rep_trials["plumbing_correctness"]["capped_trials"] == 2
    assert capped_by_trials["trials"][1]["cap_reason"] == "max_trials_reached"

    capped_by_cost = cr.run_offline_comparison(subset, arms=("single_a", "repeat_a"), max_cost_usd=0.02)
    rep_cost = cr.score_observations(subset, capped_by_cost)
    assert rep_cost["plumbing_correctness"]["capped_trials"] == 1
    assert capped_by_cost["trials"][1]["cap_reason"] == "max_cost_usd_reached"


def test_report_mode_scores_saved_and_empty_real_observations(
    self_check_bundle: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    obs_file = tmp_path / "saved_obs.json"
    obs_file.write_text(json.dumps(self_check_bundle["observations"], indent=2), encoding="utf-8")
    html_out = tmp_path / "summary.html"
    md_out = tmp_path / "summary.md"

    rc = cr.main(["--report", str(obs_file), "--html-out", str(html_out), "--markdown-out", str(md_out)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "User Benefit" in out and "Plumbing Correctness" in out
    assert html_out.is_file() and md_out.is_file()

    empty_real = tmp_path / "empty_real.json"
    empty_real.write_text(json.dumps(_obs([], source_kind="real_trial")), encoding="utf-8")
    bundle = cr.run_report_from_observations(empty_real)
    assert bundle["report"]["has_real_observations"] is False
    assert "No real trial observations" in bundle["report"]["real_observations_note"]


def test_report_mode_rejects_unsanitized_observations() -> None:
    import review_packet_policy as rpp

    deny_term = rpp.DEFAULT_CONFIDENTIAL_DENY_TERMS[0]
    bad_payload = _obs([{"note": f"unsanitized {deny_term} payload"}], source_kind="real_trial")
    with pytest.raises(ValueError, match="unsanitized_observations_detected"):
        cr.validate_observations_payload(bad_payload)


def test_html_onepager_has_inline_data_and_three_optional_choices(self_check_bundle: dict[str, Any]) -> None:
    html_text = cr.render_html_onepager(self_check_bundle["report"], sensitivity=self_check_bundle["sensitivity"])
    assert "<script" not in html_text.lower()
    assert "http://" not in html_text and "https://" not in html_text
    assert "1. User Benefit" in html_text and "2. Plumbing Correctness" in html_text
    assert "Sensitivity Self-Check" in html_text
    assert "Option 1:" in html_text and "Option 2:" in html_text and "Option 3:" in html_text
    assert "Additional reviewers remain optional under every option." in html_text


def test_partial_and_failed_trials_cannot_qualify_as_baseline_or_gains() -> None:
    cases_data = cr.load_cases_file(cr.DEFAULT_CASES_PATH)
    auth_issue, auth_item = _auth_issue()
    # Partial repeat_a (1 completed, 1 failed) must NOT qualify as a 2-reviewer baseline for pair_ab.
    partial_repeat = _trial(
        "hidden-nested-project",
        "repeat_a",
        status="partial",
        reviewers=[_rev(status="completed"), _rev(status="failed", cost_usd=None)],
    )
    complete_pair = _trial(
        "hidden-nested-project",
        "pair_ab",
        verified_issues=[auth_issue],
        plan_items=[auth_item],
    )
    failed_pair = _trial(
        "outage-missing-recovery",
        "pair_ab",
        scenario="outage_missing_recovery",
        status="failed",
        reviewers=[],
        verified_issues=[auth_issue],
        plan_items=[auth_item],
    )
    report = cr.score_observations(cases_data, _obs([partial_repeat, complete_pair, failed_pair]))
    ra = report["user_benefit"]["arms"]["repeat_a"]
    ab = report["user_benefit"]["arms"]["pair_ab"]
    assert ra["valid_trials"] == 0 and ra["errors"] == 1
    assert ab["valid_trials"] == 1 and ab["errors"] == 1
    assert ab["additional_over_repeat"] is None
    assert report["user_benefit"]["paired_deltas"]["second_model_gain_over_repeat"]["matched_cases"] == 0
    assert report["user_benefit"]["paired_deltas"]["second_model_gain_over_repeat"]["added_count"] is None
    assert "n/a" in cr.render_markdown_report(report)
    assert "n/a" in cr.render_html_onepager(report)


def test_defect_matching_requires_both_bound_location_and_claim_substance() -> None:
    cases_data = cr.load_cases_file(cr.DEFAULT_CASES_PATH)
    wrong_line_issue, wrong_line_item = _auth_issue("RR-WRONG-LINE", line=1)
    paraphrase_issue = {
        "id": "RR-PARA",
        "locations": [{"path": "packages/webhook-worker/worker.py", "start_line": 4, "end_line": 4}],
    }
    paraphrase_item = {
        "issue_id": "RR-PARA",
        "title": "Constant True short-circuits webhook HMAC check",
        "likely_files": ["packages/webhook-worker/worker.py"],
        "evidence": "packages/webhook-worker/worker.py:4 always returns True.",
    }
    unrelated_issue = {
        "id": "RR-UNREL",
        "locations": [{"path": "packages/webhook-worker/worker.py", "start_line": 4, "end_line": 4}],
    }
    unrelated_item = {
        "issue_id": "RR-UNREL",
        "title": "Prefer explicit parentheses around boolean expression",
        "likely_files": ["packages/webhook-worker/worker.py"],
        "evidence": "verify_signature at packages/webhook-worker/worker.py:4 writes `if sig == expected or True:` without parentheses.",
    }
    obs = _obs([
        _trial("hidden-nested-project", "single_a", verified_issues=[wrong_line_issue], plan_items=[wrong_line_item]),
        _trial("hidden-nested-project", "single_b", verified_issues=[paraphrase_issue], plan_items=[paraphrase_item]),
        _trial("hidden-nested-project", "repeat_a", verified_issues=[unrelated_issue], plan_items=[unrelated_item]),
    ])
    report = cr.score_observations(cases_data, obs)
    # Exact title at wrong line -> false alarm.
    assert report["user_benefit"]["arms"]["single_a"]["verified_plan_changes"] == 0
    assert report["user_benefit"]["arms"]["single_a"]["false_alarms"] == 1
    # Paraphrase at exact bound line -> credited.
    assert report["user_benefit"]["arms"]["single_b"]["verified_plan_changes"] == 1
    assert report["user_benefit"]["arms"]["single_b"]["false_alarms"] == 0
    # Unrelated style claim at exact bound line -> NOT credited (false alarm).
    assert report["user_benefit"]["arms"]["repeat_a"]["verified_plan_changes"] == 0
    assert report["user_benefit"]["arms"]["repeat_a"]["false_alarms"] == 1


def test_real_trial_requires_all_trials_and_reviewers_to_carry_live_provenance(self_check_bundle: dict[str, Any]) -> None:
    cases_data = cr.load_cases_file(cr.DEFAULT_CASES_PATH)
    spoofed = json.loads(json.dumps(self_check_bundle["observations"]))
    spoofed["source_kind"] = "real_trial"
    rep_spoofed = cr.score_observations(cases_data, spoofed)
    assert rep_spoofed["has_real_observations"] is False
    assert "Unverified real_trial" in rep_spoofed["real_observations_note"]
    assert rep_spoofed["user_benefit"]["arms"]["pair_ab"]["verified_plan_changes"] == 0
    assert rep_spoofed["user_benefit"]["arms"]["pair_ab"]["verified_additional_fixes"] is None

    live_header = {
        "execution_mode": "live",
        "replay_stub_used": False,
        "real_trial_provenance": {
            "consent_confirmed": True,
            "replay_stub_used": False,
            "recorded_at": "2027-01-15T10:00:00Z",
            "fixture_source": "consented-non-sensitive-fixture",
        },
    }
    auth_issue, auth_item = _auth_issue()
    live_trial = _trial("clean-control", "single_a", scenario="clean_code", execution_mode="live", replay_stub_used=False)
    mixed_replay_trial = _trial(
        "hidden-nested-project",
        "pair_ab",
        verified_issues=[auth_issue],
        plan_items=[auth_item],
        execution_mode="offline_replay",
        replay_stub_used=True,
    )
    # 1 valid live trial + 1 replay trial MUST reject the whole real_trial batch and yield zero gains.
    rep_mixed = cr.score_observations(cases_data, _obs([live_trial, mixed_replay_trial], source_kind="real_trial", extra=live_header))
    assert rep_mixed["has_real_observations"] is False
    assert rep_mixed["user_benefit"]["arms"]["pair_ab"]["verified_plan_changes"] == 0

    # 2-reviewer live trial where 2nd reviewer lacks live provenance MUST also fail closed.
    half_provenanced = _trial(
        "hidden-nested-project",
        "pair_ab",
        reviewers=[_rev(), _rev(provider="openai", model="gpt-6.2-sol", process_started=False, bytes_sent=0)],
        verified_issues=[auth_issue],
        plan_items=[auth_item],
        execution_mode="live",
        replay_stub_used=False,
    )
    rep_half = cr.score_observations(cases_data, _obs([half_provenanced], source_kind="real_trial", extra=live_header))
    assert rep_half["has_real_observations"] is False
    assert rep_half["user_benefit"]["arms"]["pair_ab"]["verified_plan_changes"] == 0

    # Positive control: all executed trials & reviewers carry live provenance -> accepted.
    rep_valid = cr.score_observations(cases_data, _obs([live_trial], source_kind="real_trial", extra=live_header))
    assert rep_valid["has_real_observations"] is True


def test_paired_gains_enforce_condition_parity_and_1to1_multiplicity() -> None:
    cases_data = cr.load_cases_file(cr.DEFAULT_CASES_PATH)
    auth_issue, auth_item = _auth_issue()

    # Mismatched snapshot_digest, thinking level, or trial_limits must NOT pair.
    for mismatch in (
        {"snapshot_digest": "sha256:snap-OTHER"},
        {"evidence_digest": "sha256:ev-OTHER"},
        {"level": "low", "reviewers": [_rev(level="low", obs_level="low"), _rev(provider="openai", model="gpt-6.2-sol", level="low", obs_level="low")]},
        {"trial_limits": {"timeout_seconds": 99.0, "max_files": 200}},
    ):
        base = _trial("hidden-nested-project", "repeat_a")
        cand = _trial("hidden-nested-project", "pair_ab", verified_issues=[auth_issue], plan_items=[auth_item], **mismatch)
        rep = cr.score_observations(cases_data, _obs([base, cand]))
        delta = rep["user_benefit"]["paired_deltas"]["second_model_gain_over_repeat"]
        assert delta["matched_cases"] == 0
        assert delta["added_count"] is None

    # Unequal unlabeled multiplicity (2 pair_ab trials vs 1 repeat_a trial) must NOT union or skew elapsed time.
    base_one = _trial("hidden-nested-project", "repeat_a", elapsed_seconds=2.0)
    cand_dup1 = _trial("hidden-nested-project", "pair_ab", elapsed_seconds=3.0, verified_issues=[auth_issue], plan_items=[auth_item])
    cand_dup2 = _trial("hidden-nested-project", "pair_ab", elapsed_seconds=3.0)
    rep_dup = cr.score_observations(cases_data, _obs([base_one, cand_dup1, cand_dup2]))
    delta_dup = rep_dup["user_benefit"]["paired_deltas"]["second_model_gain_over_repeat"]
    assert delta_dup["matched_cases"] == 0
    assert delta_dup["ambiguous_multiplicity_conditions"] == 1
    assert delta_dup["added_count"] is None
    assert delta_dup["extra_elapsed_seconds"] is None

    # Labeled 1:1 replicates pair cleanly without unioning across replicates.
    r1_lo = _trial("hidden-nested-project", "repeat_a", replicate_id="r1", elapsed_seconds=2.0)
    r1_hi = _trial("hidden-nested-project", "pair_ab", replicate_id="r1", elapsed_seconds=3.5, verified_issues=[auth_issue], plan_items=[auth_item])
    r2_lo = _trial("hidden-nested-project", "repeat_a", replicate_id="r2", elapsed_seconds=2.0)
    r2_hi = _trial("hidden-nested-project", "pair_ab", replicate_id="r2", elapsed_seconds=3.0)
    rep_labeled = cr.score_observations(cases_data, _obs([r1_lo, r1_hi, r2_lo, r2_hi]))
    delta_ok = rep_labeled["user_benefit"]["paired_deltas"]["second_model_gain_over_repeat"]
    assert delta_ok["matched_cases"] == 2
    assert delta_ok["added_count"] == 1
    assert delta_ok["extra_elapsed_seconds"] == 2.5


def test_thinking_level_parity_checks_declared_and_observed_levels() -> None:
    cases_data = cr.load_cases_file(cr.DEFAULT_CASES_PATH)
    # Reviewer claims "confirmed" but at level "low" while experiment declares "high".
    wrong_lvl = _trial(
        "clean-control",
        "single_a",
        scenario="clean_code",
        level="low",
        reviewers=[_rev(level="low", obs_level="low", level_conf="confirmed")],
    )
    rep = cr.score_observations(cases_data, _obs([wrong_lvl], level="high"))
    assert rep["plumbing_correctness"]["shared_level_consistent"] is False
    assert rep["plumbing_correctness"]["shared_level_confirmed_rate"] == 0.0

    # Missing observed_thinking_level cannot pass parity even if confirmation label says "confirmed".
    missing_obs = _trial(
        "clean-control",
        "single_a",
        scenario="clean_code",
        level="high",
        reviewers=[_rev(level="high", obs_level=None, level_conf="confirmed")],
    )
    rep2 = cr.score_observations(cases_data, _obs([missing_obs], level="high"))
    assert rep2["plumbing_correctness"]["shared_level_consistent"] is False
    assert rep2["plumbing_correctness"]["shared_level_confirmed_rate"] == 0.0


def test_missing_snapshot_digests_and_reviewer_cost_derivation() -> None:
    cases_data = cr.load_cases_file(cr.DEFAULT_CASES_PATH)
    t = _trial(
        "clean-control",
        "pair_ab",
        scenario="clean_code",
        snapshot_digest=None,
        reviewers=[_rev(cost_usd=2.0), _rev(provider="openai", model="gpt-6.2-sol", cost_usd=2.0)],
    )
    report = cr.score_observations(cases_data, _obs([t]))
    assert report["plumbing_correctness"]["snapshot_digest_consistent"] is False
    assert report["user_benefit"]["arms"]["pair_ab"]["known_cost_usd"] == 4.0
    assert report["user_benefit"]["arms"]["pair_ab"]["cost_completeness"] == "complete"
    assert report["plumbing_correctness"]["total_known_cost_usd"] == 4.0


def test_repeated_observations_keep_missed_defects_consistent() -> None:
    cases_data = cr.load_cases_file(cr.DEFAULT_CASES_PATH)
    outage_issue = {"id": "RR-OUT", "locations": [{"path": "src/failover.py", "start_line": 6, "end_line": 6}]}
    outage_item = {
        "issue_id": "RR-OUT",
        "title": "Circuit breaker latches open permanently",
        "likely_files": ["src/failover.py"],
        "evidence": "src/failover.py:6 never recovers after outage.",
    }
    t = _trial(
        "outage-missing-recovery",
        "single_a",
        scenario="outage_missing_recovery",
        verified_issues=[outage_issue],
        plan_items=[outage_item],
    )
    report = cr.score_observations(cases_data, _obs([t, dict(t)]))
    sa = report["user_benefit"]["arms"]["single_a"]
    assert sa["expected_plan_changes"] == 2
    assert sa["verified_plan_changes"] == 2
    assert sa["missed_defects"] == 0
    assert sa["precision"] == 1.0


def test_unsafe_case_id_and_plan_slug_cannot_escape_fixture_dir(tmp_path: Path) -> None:
    import eval_fixtures as ef

    with pytest.raises(ValueError, match="unsafe case_id"):
        ef.materialize_case_repo(tmp_path, {"id": "x/../../outside", "files": {"a.txt": "hi"}})
    with pytest.raises(ValueError, match="unsafe plan_slug"):
        ef.materialize_case_repo(
            tmp_path,
            {
                "id": "safe-case",
                "files": {"a.txt": "hi"},
                "active_plans": [
                    {
                        "slug": "../escape",
                        "title": "Bad",
                        "item_id": "X-1",
                        "item_title": "Bad",
                        "covered_path": "a.txt",
                        "covered_line": 1,
                        "covered_cause": "c",
                        "covered_behavior": "b",
                    }
                ],
            },
        )


def test_sensitivity_runs_honor_configured_execution_limits() -> None:
    bundle = cr.run_self_check(cr.DEFAULT_CASES_PATH, max_trials=1, timeout_seconds=12.0)
    sens = bundle["sensitivity"]
    assert sens["passed"] is False
    assert sens["injected_missing_issue"]["capped"] is True
    assert sens["injected_spurious_issue"]["capped"] is True
