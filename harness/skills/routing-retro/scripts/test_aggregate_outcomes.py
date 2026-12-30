"""aggregate_outcomes — cohorts, denominators and the proposal thresholds (ADA-01).

Covers: cohort construction (a 6-attempt single session is ONE cohort and can
never satisfy N>=6 alone), verified-only denominators (unverified/blocked/wontfix
excluded from every rate), N-1 silence / exact-N fire on upgrade, attestation,
explicit-tag canary cells kept separate from class-default cells, two-stage
canary gating, downgrade-open, malformed-line tolerance and the malformed-ratio
abort, dedup, and the snapshot/concurrent-append guarantee.

The signal half — apex revisit, cost-per-success, time-to-signal, the --since /
--last filters and did-it-help — is in test_aggregate_signals.py.
Shared builders: retro_test_helpers.py.

Run: pytest skills/routing-retro/scripts/test_aggregate_outcomes.py -q
"""
import json

import pytest

import aggregate_outcomes as ao
import retro_common
from retro_test_helpers import EPOCH, _canary, _cohort, _rec, _run, _write

# --------------------------------------------------------------------------
# Cohort construction
# --------------------------------------------------------------------------
def test_six_attempt_single_session_is_one_cohort_never_satisfies_n(tmp_path, ssot_path):
    recs = _cohort("s01", result="passed", attempts=6)
    out = _run(tmp_path, ssot_path, recs)
    assert out["ok"]
    assert out["cohorts"]["complete"] == 1
    cell = out["cells"][0]
    assert cell["facts"]["n"] == 1          # ONE cohort, not six attempt records
    assert cell["proposal"] is None
    assert cell["status"] == "below_min_n"


def test_incomplete_cohort_missing_attempt1_excluded(tmp_path, ssot_path):
    recs = [_rec(session="s01", attempt=2, result="passed")]
    out = _run(tmp_path, ssot_path, recs)
    assert out["cohorts"]["incomplete"] == 1
    assert out["cohorts"]["complete"] == 0
    assert out["cells"] == []


def test_incomplete_cohort_gap_in_sequence_excluded(tmp_path, ssot_path):
    recs = [
        _rec(session="s01", attempt=1, result="rework", verified=False, resolution="r1"),
        _rec(session="s01", attempt=3, result="passed", resolution="r3"),
    ]
    out = _run(tmp_path, ssot_path, recs)
    assert out["cohorts"]["incomplete"] == 1
    assert out["cohorts"]["complete"] == 0


def test_open_cohort_still_in_rework_excluded_everywhere(tmp_path, ssot_path):
    recs = [
        _rec(session="s01", attempt=1, result="rework", verified=False, resolution="r1"),
        _rec(session="s01", attempt=2, result="rework", verified=False, resolution="r2"),
    ]
    out = _run(tmp_path, ssot_path, recs)
    assert out["cohorts"]["open"] == 1
    assert out["cohorts"]["complete"] == 0
    assert out["cells"] == []


# --------------------------------------------------------------------------
# Verified-only denominators
# --------------------------------------------------------------------------
def test_blocked_done_unverified_wontfix_excluded_from_every_rate(tmp_path, ssot_path):
    recs = []
    for i in range(6):
        recs += _cohort(f"pass{i}", result="passed")
    for i in range(3):
        recs += _cohort(f"blk{i}", result="blocked", verified=False)
    recs += _cohort("s-unv", result="done_unverified", verified=False)
    recs += _cohort("s-wf", result="wontfix", verified=False)
    out = _run(tmp_path, ssot_path, recs)
    assert out["cohorts"]["complete"] == 11
    cell = out["cells"][0]
    assert cell["facts"]["n"] == 6                     # only the passed cohorts
    assert cell["facts"]["first_attempt_pass_rate"] == 1.0
    assert cell["excluded"] == {"blocked": 3, "done_unverified": 1, "wontfix": 1}


# --------------------------------------------------------------------------
# UPGRADE — N-1 silence / exact-N fire
# --------------------------------------------------------------------------
def _failing_cohorts(n, session_prefix="fail"):
    return [r for i in range(n) for r in _cohort(f"{session_prefix}{i}", result="exhausted", verified=False)]


def test_upgrade_silent_at_n_minus_one(tmp_path, ssot_path):
    out = _run(tmp_path, ssot_path, _failing_cohorts(5))
    cell = out["cells"][0]
    assert cell["facts"]["n"] == 5
    assert cell["proposal"] is None
    assert out["proposals"] == []


def test_upgrade_fires_at_exact_n(tmp_path, ssot_path):
    out = _run(tmp_path, ssot_path, _failing_cohorts(6))
    cell = out["cells"][0]
    assert cell["proposal"] is not None
    assert cell["proposal"]["kind"] == "upgrade"
    assert cell["proposal"]["n"] == 6
    assert cell["proposal"]["first_attempt_pass_rate"] == 0.0
    assert out["proposals"][0]["proposal_id"] == cell["proposal"]["proposal_id"]
    assert "/routing-update" in out["markdown"]
    assert cell["proposal"]["proposal_id"] in out["markdown"]


def test_healthy_cell_emits_no_proposal(tmp_path, ssot_path):
    # N=8, pass rate 0.75 (between the upgrade floor 0.60 and downgrade-open 0.90),
    # low escalation — squarely healthy.
    recs = []
    for i in range(6):
        recs += _cohort(f"ok{i}", result="passed")
    for i in range(2):
        recs += _cohort(f"bad{i}", result="exhausted", verified=False)
    out = _run(tmp_path, ssot_path, recs)
    cell = out["cells"][0]
    assert cell["facts"]["n"] == 8
    assert cell["facts"]["first_attempt_pass_rate"] == 0.75
    assert cell["proposal"] is None
    assert cell["status"] == "healthy"
    assert out["proposals"] == []


# --------------------------------------------------------------------------
# Attestation
# --------------------------------------------------------------------------
def test_requested_source_counts_as_evidence(tmp_path, ssot_path):
    # OPERATOR DECISION 2026-08-15: a "requested" record counts. An observed
    # downgrade is already recorded as degraded_from and attributed to what RAN;
    # only SILENT inheritance is unrecorded, and that is rare. Before this, a cell
    # of entirely-requested records reported "attribution-limited" and could never
    # propose anything — which left the whole learning half inert.
    recs = []
    for i in range(3):
        recs += _cohort(f"att{i}", result="passed", model_ran_source="attested")
    for i in range(5):
        recs += _cohort(f"req{i}", result="passed", model_ran_source="requested")
    out = _run(tmp_path, ssot_path, recs)
    cell = out["cells"][0]
    assert cell["facts"]["n"] == 8
    assert cell["attested_pool_n"] == 8               # all 8 are admissible evidence
    assert cell["attested_share"] == 0.375            # but only 3/8 are PROVEN — still reported
    assert cell["status"] != "attribution-limited"
    assert cell["proposal"] is not None               # N=8 >= 6, pass 1.0 -> downgrade opens


def test_unknown_source_is_still_refused_as_evidence(tmp_path, ssot_path):
    # The line that did NOT move. A record that cannot even name the model that was
    # ASKED for is not evidence of anything; counting it would be exactly the
    # "check that cannot fail" defect this plan spent itself finding.
    recs = [r for i in range(8) for r in _cohort(
        f"unk{i}", result="passed", model_ran_source="unknown")]
    out = _run(tmp_path, ssot_path, recs)
    cell = out["cells"][0]
    assert cell["facts"]["n"] == 8                    # visible as facts
    assert cell["attested_pool_n"] == 0               # but never as proposal evidence
    assert cell["proposal"] is None
    assert cell["status"] == "below_min_n"


def test_proposal_computed_only_over_admissible_subset(tmp_path, ssot_path):
    # 5 admissible cohorts all FAILING + 3 unknown-source cohorts all PASSING.
    # The passing three must not mask the failure rate, because they are not
    # admissible evidence.
    recs = []
    for i in range(5):
        recs += _cohort(f"att{i}", result="exhausted", verified=False, model_ran_source="attested")
    for i in range(3):
        recs += _cohort(f"unk{i}", result="passed", model_ran_source="unknown")
    out = _run(tmp_path, ssot_path, recs)
    cell = out["cells"][0]
    assert cell["attested_pool_n"] == 5
    assert cell["proposal"] is None                   # N=5 < MIN_N_UPGRADE(6)
    assert cell["status"] == "below_min_n"


def test_pinned_override_and_prior_epoch_never_enter_proposal_pool(tmp_path, ssot_path):
    recs = []
    recs += [r for i in range(4) for r in
             _cohort(f"pin{i}", result="passed", routing_provenance="pinned_override")]
    recs += [r for i in range(4) for r in
             _cohort(f"old{i}", result="passed", ssot_version_ran=EPOCH - 1)]
    out = _run(tmp_path, ssot_path, recs)
    cell = out["cells"][0]
    assert cell["facts"]["n"] == 8            # counted as facts
    assert cell["proposal_pool_n"] == 0        # but NOT proposal-eligible
    assert cell["status"] == "below_min_n"
    assert cell["proposal"] is None


# --------------------------------------------------------------------------
# Explicit-tag canary cells — separate from class-default cells
# --------------------------------------------------------------------------
def test_canary_cohorts_excluded_from_main_cells_and_keyed_by_proposal_id(tmp_path, ssot_path):
    recs = []
    recs += _cohort("main1", result="passed")
    recs += [r for r in _cohort(
        "canary1", result="passed", model_authored="sonnet", reasoning_authored="high",
        routing_provenance="experimental",
        routing_experiment={"kind": "canary", "proposal_id": "pidABC"},
    )]
    out = _run(tmp_path, ssot_path, recs)
    assert len(out["cells"]) == 1                    # canary never merges into class-default cells
    assert out["cells"][0]["model_authored"] == "opus"
    assert len(out["canaries"]) == 1
    assert out["canaries"][0]["proposal_id"] == "pidABC"


# --------------------------------------------------------------------------
# Two-stage canary gating
# --------------------------------------------------------------------------
def test_canary_smoke_in_progress_below_three(tmp_path, ssot_path):
    recs = _canary("c1") + _canary("c2")
    out = _run(tmp_path, ssot_path, recs)
    cn = out["canaries"][0]
    assert cn["stage"] == "smoke-in-progress"
    assert cn["adoption_ready"] is False


def test_canary_smoke_failure_aborts(tmp_path, ssot_path):
    recs = (_canary("c1", result="passed", ts="2026-08-01T00:00:00+00:00")
            + _canary("c2", result="exhausted", verified=False, ts="2026-08-02T00:00:00+00:00")
            + _canary("c3", result="passed", ts="2026-08-03T00:00:00+00:00"))
    out = _run(tmp_path, ssot_path, recs)
    cn = out["canaries"][0]
    assert cn["smoke_failed"] is True
    assert cn["stage"] == "smoke-failed"
    assert cn["adoption_ready"] is False
    assert "SMOKE-FAILED" in cn["stage"].upper().replace("_", "-")


def test_canary_below_ten_never_adopts_even_with_perfect_smoke(tmp_path, ssot_path):
    recs = []
    for i in range(5):
        recs += _canary(f"c{i}", result="passed", ts=f"2026-08-{i+1:02d}T00:00:00+00:00")
    out = _run(tmp_path, ssot_path, recs)
    cn = out["canaries"][0]
    assert cn["stats"]["n"] == 5
    assert cn["stage"] == "smoke-passed-awaiting-adoption-evidence"
    assert cn["adoption_ready"] is False
    assert out["proposals"] == []


def test_canary_reaches_adoption_evidence_at_n10(tmp_path, ssot_path):
    recs = []
    for i in range(10):
        recs += _canary(f"c{i}", result="passed", ts=f"2026-08-{i+1:02d}T00:00:00+00:00")
    out = _run(tmp_path, ssot_path, recs)
    cn = out["canaries"][0]
    assert cn["stats"]["n"] == 10
    assert cn["stats"]["first_attempt_pass_rate"] == 1.0
    assert cn["stats"]["attempts_per_success"] == 1.0
    assert cn["stage"] == "adoption-ready"
    assert cn["adoption_ready"] is True
    assert out["proposals"] and out["proposals"][0]["proposal_id"] == "pidX"


def test_canary_n10_but_weak_attempts_per_success_not_adoption_ready(tmp_path, ssot_path):
    recs = []
    # 9 clean passes + 1 cohort that needed 3 attempts to pass -> attempts_per_success
    # = (9*1 + 3) / 10 = 1.2 > 1.1
    for i in range(9):
        recs += _canary(f"c{i}", result="passed", ts=f"2026-08-{i+1:02d}T00:00:00+00:00")
    recs += _canary("c9", result="passed", attempts=3, ts="2026-08-10T00:00:00+00:00")
    out = _run(tmp_path, ssot_path, recs)
    cn = out["canaries"][0]
    assert cn["stats"]["n"] == 10
    assert cn["stats"]["attempts_per_success"] > 1.1
    assert cn["stage"] == "adoption-evidence-insufficient"
    assert cn["adoption_ready"] is False


# --------------------------------------------------------------------------
# DOWNGRADE-OPEN (deliberate threshold — see module docstring)
# --------------------------------------------------------------------------
def test_downgrade_open_proposal_fires_and_names_smoke(tmp_path, ssot_path):
    recs = [r for i in range(6) for r in _cohort(f"ok{i}", result="passed")]
    out = _run(tmp_path, ssot_path, recs)
    cell = out["cells"][0]
    assert cell["proposal"]["kind"] == "downgrade"
    assert cell["proposal"]["stage"] == "open"
    assert "SMOKE" in cell["proposal"]["recommendation"]
    assert "routing_experiment" in cell["proposal"]["recommendation"]


def test_downgrade_open_points_to_existing_canary_when_already_running(tmp_path, ssot_path):
    recs = [r for i in range(6) for r in _cohort(f"ok{i}", result="passed")]
    out1 = _run(tmp_path, ssot_path, recs)
    pid = out1["cells"][0]["proposal"]["proposal_id"]
    recs += _canary("c0", result="passed", proposal_id=pid,
                     model_authored="opus", reasoning_authored="high")
    out2 = _run(tmp_path, ssot_path, recs)
    cell = out2["cells"][0]
    assert cell["proposal"]["stage"] == "smoke-in-progress"


# --------------------------------------------------------------------------
# Malformed-line handling
# --------------------------------------------------------------------------
def test_malformed_line_tolerance_below_bound(tmp_path, ssot_path):
    ledger = tmp_path / "outcomes.ndjson"
    recs = [r for i in range(60) for r in _cohort(f"s{i}", result="passed")]
    lines = [json.dumps(r) for r in recs]
    lines.insert(5, "{not valid json")   # 1 malformed / 61 lines = 1.6% < 2%, count < 3
    ledger.write_text("\n".join(lines) + "\n")
    out = ao.run(ledger, ssot_path)
    assert out["ok"] is True
    assert out["ledger"]["malformed"] == 1


def test_malformed_ratio_abort(tmp_path, ssot_path):
    ledger = tmp_path / "outcomes.ndjson"
    recs = [r for i in range(5) for r in _cohort(f"s{i}", result="passed")]
    lines = [json.dumps(r) for r in recs]
    lines += ["{bad1", "{bad2"]   # 2 malformed / 7 lines = 28.6% > 2%
    ledger.write_text("\n".join(lines) + "\n")
    out = ao.run(ledger, ssot_path)
    assert out["ok"] is False
    assert out["proposals"] == []
    assert out["cells"] == []


def test_malformed_line_count_abort_even_with_low_ratio(tmp_path, ssot_path):
    ledger = tmp_path / "outcomes.ndjson"
    recs = [r for i in range(200) for r in _cohort(f"s{i}", result="passed")]
    lines = [json.dumps(r) for r in recs]
    lines += ["{bad1", "{bad2", "{bad3"]   # 3 malformed / 203 lines = 1.5% but count>=3
    ledger.write_text("\n".join(lines) + "\n")
    out = ao.run(ledger, ssot_path)
    assert out["ok"] is False


def test_malformed_abort_leaves_prior_stamp_untouched(tmp_path, ssot_path):
    ledger = tmp_path / "outcomes.ndjson"
    _write(ledger, _cohort("s01", result="passed"))
    out1 = ao.run(ledger, ssot_path)
    assert out1["ok"] is True
    stamp_before = retro_common.stamp_path(ledger).read_text()

    with open(ledger, "a", encoding="utf-8") as f:
        f.write("{bad1\n{bad2\n{bad3\n")
    out2 = ao.run(ledger, ssot_path)
    assert out2["ok"] is False
    stamp_after = retro_common.stamp_path(ledger).read_text()
    assert stamp_before == stamp_after


def test_stamp_advances_only_after_main_prints(tmp_path, ssot_path, monkeypatch, capsys):
    ledger = tmp_path / "outcomes.ndjson"
    _write(ledger, _cohort("s01", result="passed"))
    argv = ["aggregate_outcomes.py", str(ledger), "--ssot", str(ssot_path)]

    class Broken:
        def write(self, s):
            raise BrokenPipeError
        flush = write

    monkeypatch.setattr("sys.argv", argv)
    monkeypatch.setattr("sys.stdout", Broken())
    try:
        ao.main()
    except BrokenPipeError:
        pass
    else:
        raise AssertionError("print failure was swallowed")
    assert not retro_common.stamp_path(ledger).exists()
    monkeypatch.undo()
    monkeypatch.setattr("sys.argv", argv)
    try:
        ao.main()
    except SystemExit:
        pass
    assert retro_common.stamp_path(ledger).exists()


def test_failed_cost_aggregation_never_writes_the_stamp(tmp_path, ssot_path, monkeypatch):
    ledger = tmp_path / "outcomes.ndjson"
    _write(ledger, _cohort("s01", result="passed"))

    def boom(records):
        raise RuntimeError("cost aggregation failed")

    monkeypatch.setattr(ao, "cost_cells", boom)
    try:
        ao.run(ledger, ssot_path)
    except RuntimeError:
        pass
    else:
        raise AssertionError("cost_cells failure was swallowed")
    assert not retro_common.stamp_path(ledger).exists()


# --------------------------------------------------------------------------
# Dedup / conflicting duplicates
# --------------------------------------------------------------------------
def test_identical_duplicate_record_id_silently_deduped(tmp_path, ssot_path):
    r = _cohort("s01", result="passed")[0]
    out = _run(tmp_path, ssot_path, [r, dict(r)])
    assert out["ok"] is True
    assert out["ledger"]["records_parsed"] == 1


def test_conflicting_duplicate_record_id_fails(tmp_path, ssot_path):
    r1 = _cohort("s01", result="passed")[0]
    r2 = dict(r1)
    r2["result"] = "blocked"          # same record_id, different payload
    out = _run(tmp_path, ssot_path, [r1, r2])
    assert out["ok"] is False
    assert out["conflict"]["record_id"] == r1["record_id"]


# --------------------------------------------------------------------------
# Snapshot / concurrent-append discipline
# --------------------------------------------------------------------------
def test_concurrent_append_excluded_from_snapshot_boundary(tmp_path):
    ledger = tmp_path / "outcomes.ndjson"
    _write(ledger, _cohort("s01", result="passed"))
    boundary = ao.snapshot_boundary(ledger)

    # A writer appends MORE data after the boundary was captured.
    with open(ledger, "a", encoding="utf-8") as f:
        for r in _cohort("s02", result="passed"):
            f.write(json.dumps(r) + "\n")

    text = ao.read_prefix(ledger, boundary)
    records, malformed, total, _sole_trailing = ao.parse_lines(text)
    assert total == 1                 # only the pre-boundary record is visible
    assert malformed == 0


def test_stamp_records_boundary_not_live_file_size(tmp_path, ssot_path):
    ledger = tmp_path / "outcomes.ndjson"
    _write(ledger, _cohort("s01", result="passed"))
    out = ao.run(ledger, ssot_path)
    stamp = json.loads(retro_common.stamp_path(ledger).read_text())
    assert stamp["offset"] == out["ledger"]["snapshot_bytes"]
    assert stamp["offset"] == ledger.stat().st_size


# --------------------------------------------------------------------------
# C-03: per-backend superseded_cell + adoptions suppression + quoted prices
# --------------------------------------------------------------------------
def test_superseded_cell_preserves_codex_backend_default_proposal(tmp_path):
    ssot = tmp_path / "model-routing.yaml"
    ssot.write_text("""version: 99
active_provider: anthropic

prices:
  sonnet: { in: 2.00, out: 10.00 }
  "gpt-6.2-sol": { in: 2.00, out: 10.00 }
  gpt-6-sol: { in: 2.00, out: 10.00 }

task_classes:
  agentic_build: { tier: workhorse, effort: standard }

providers:
  anthropic:
    models:
      workhorse: sonnet
    effort:
      control: effort
      map:
        workhorse: { light: low, standard: medium, thorough: high }
  openai:
    models:
      workhorse: gpt-6.2-sol
    effort:
      control: model_reasoning_effort
      map:
        workhorse: { light: medium, standard: xhigh, thorough: max }
""", encoding="utf-8")

    # Quoted and hyphenated keys parse; absent gpt-5.6-luna stays unpriced (None).
    prices = ao.prices_from_ssot(ssot)
    assert prices["gpt-6.2-sol"] == (2.0, 10.0)
    assert prices["gpt-6-sol"] == (2.0, 10.0)
    assert "gpt-5.6-luna" not in prices

    recs = []
    for i in range(6):
        # Old Claude default (sonnet@low) -> superseded (cfb8c7dbca83)
        recs += _cohort(f"old{i}", result="exhausted", verified=False,
                        model_authored="sonnet", reasoning_authored="low", backend="claude")
        # Current Claude default (sonnet@medium) -> active (000927696502)
        recs += _cohort(f"cur{i}", result="exhausted", verified=False,
                        model_authored="sonnet", reasoning_authored="medium", backend="claude")
        # Current Codex default (gpt-6.2-sol@xhigh) -> active (91ec998aa7e9)
        recs += _cohort(f"cdx{i}", result="exhausted", verified=False,
                        model_authored="gpt-6.2-sol", reasoning_authored="xhigh", backend="codex")
        # Unpriced Codex model (gpt-5.6-luna) -> price_per_mtok stays None
    recs += _cohort("luna0", result="passed", model_authored="gpt-5.6-luna",
                    reasoning_authored="max", backend="codex")

    (tmp_path / "adoptions.ndjson").write_text(json.dumps({
        "proposal_id": "cfb8c7dbca83", "ssot_version": 45, "date": "2026-11-26",
        "class": "agentic_build", "old_rung": "sonnet@low", "new_rung": "sonnet@medium",
        "action": "adopt",
    }) + "\n", encoding="utf-8")

    out = _run(tmp_path, ssot, recs)
    by_cell = {(c["model_authored"], c["reasoning_authored"], c["backend"]): c for c in out["cells"]}
    assert by_cell[("sonnet", "low", "claude")]["status"] == "superseded"
    assert by_cell[("sonnet", "low", "claude")]["proposal"] is None
    assert by_cell[("sonnet", "medium", "claude")]["proposal"]["proposal_id"] == "000927696502"
    assert by_cell[("gpt-6.2-sol", "xhigh", "codex")]["proposal"]["proposal_id"] == "91ec998aa7e9"
    assert by_cell[("gpt-6.2-sol", "xhigh", "codex")]["price_per_mtok"] == {"in": 2.0, "out": 10.0}
    assert by_cell[("gpt-5.6-luna", "max", "codex")]["price_per_mtok"] is None
    prop_ids = {p["proposal_id"] for p in out["proposals"]}
    assert prop_ids == {"000927696502", "91ec998aa7e9"}

    # Even if an SSOT still lists the old default, adoptions.ndjson suppresses an adopted pid.
    ssot_old = tmp_path / "ssot-old.yaml"
    ssot_old.write_text(ssot.read_text(encoding="utf-8").replace(
        "standard: medium", "standard: low", 1
    ), encoding="utf-8")
    out_old = _run(tmp_path, ssot_old, [
        r for i in range(6) for r in _cohort(
            f"ad{i}", result="exhausted", verified=False,
            model_authored="sonnet", reasoning_authored="low", backend="claude"
        )
    ])
    assert out_old["cells"][0]["status"] == "adopted"
    assert out_old["cells"][0]["proposal"] is None


def test_evcc_canary_requires_comparable_priced_coverage(tmp_path, ssot_path):
    """Multi-class 36-task fixture (12 standard_build + 14 agentic_build + 10 deep_reasoning = 36,
    where no single class has >=32 tasks) gates [CANARY-CANDIDATE] on core36_all
    shared_priced_n >= 32, token_list_price, unresolved_rungs == [], EVCC <= 0.85x,
    pass_rate >= incumbent - 0.03, and non-catastrophic class_subset (> -0.15 when n >= 5)."""
    def _entry(ladder_id, provider, rungs, *, unresolved=None, vs=None):
        return {
            "ladder_id": ladder_id, "provider": provider, "rungs": rungs,
            "unresolved_rungs": [] if unresolved is None else unresolved,
            "vs_incumbent": vs,
        }

    def _vs(task_class, cs_n, *, pop="core36_all", basis="token_list_price", shared_n=34,
            inc_evcc=10.0, ch_evcc=8.0, inc_pr=0.80, ch_pr=0.78,
            cs_inc=0.80, cs_ch=0.78, ci95=None, mde_pp=16.33):
        return {
            "population": pop, "incumbent_id": "incumbent_default", "cost_basis": basis,
            "shared_priced_n": shared_n, "incumbent_evcc_usd": inc_evcc,
            "challenger_evcc_usd": ch_evcc, "incumbent_pass_rate": inc_pr,
            "challenger_pass_rate": ch_pr,
            "pass_rate_delta_ci95": [-0.14, 0.10] if ci95 is None else ci95,
            "mde_pp": mde_pp,
            "class_subset": {
                "task_class": task_class, "shared_priced_n": cs_n,
                "incumbent_pass_rate": cs_inc, "challenger_pass_rate": cs_ch,
            },
        }

    scorecard = {
        "tasks_by_class": {"standard_build": 12, "agentic_build": 14, "deep_reasoning": 10},
        "evcc_by_class": {
            "standard_build": {"entries": [
                _entry("std_low_n", "anthropic", ["haiku@low", "sonnet@low"],
                       vs=_vs("standard_build", 12, shared_n=28)),
                _entry("std_unpriced", "openai", ["gpt-6-luna@low"],
                       vs=_vs("standard_build", 12, basis="unpriced")),
                _entry("std_unresolved", "anthropic", ["sonnet@low"],
                       unresolved=["sonnet@low"], vs=_vs("standard_build", 12)),
            ]},
            "agentic_build": {"entries": [
                _entry("ag_winner", "anthropic", ["sonnet@low", "sonnet@medium"],
                       vs=_vs("agentic_build", 14, shared_n=34, inc_evcc=10.0, ch_evcc=8.2,
                              inc_pr=0.80, ch_pr=0.77, cs_inc=0.79, cs_ch=0.71)),
                _entry("ag_wrong_pop", "anthropic", ["sonnet@low"],
                       vs=_vs("agentic_build", 14, pop="agentic_only")),
            ]},
            "deep_reasoning": {"entries": [
                _entry("dr_catastrophic_slice", "openai", ["gpt-6.2-sol@high"],
                       vs=_vs("deep_reasoning", 10, shared_n=34, inc_evcc=10.0, ch_evcc=7.5,
                              inc_pr=0.80, ch_pr=0.79, cs_inc=0.80, cs_ch=0.60)),
            ]},
        },
    }
    sc_path = tmp_path / "scorecard.json"
    sc_path.write_text(json.dumps(scorecard), encoding="utf-8")
    out = _run(tmp_path, ssot_path, _cohort("s01", result="passed"), scorecard_path=sc_path)
    cands = out["evcc_canary_candidates"]
    assert [c["ladder_id"] for c in cands] == ["ag_winner"]
    c = cands[0]
    assert c["tag"] == "[CANARY-CANDIDATE]"
    assert c["provider"] == "anthropic"
    assert c["rungs"] == ["sonnet@low", "sonnet@medium"]
    assert c["mde_pp"] == 16.33
    assert c["pass_rate_delta_ci95"] == [-0.14, 0.10]
    md = out["markdown"]
    assert "[CANARY-CANDIDATE]" in md
    assert "ag_winner" in md
    assert "16.33 pp" in md
    assert "-0.03" in md
    assert "[-0.1400, +0.1000]" in md
    assert "directional canary screen (not statistical equivalence)" in md
    for rejected_id in ("std_low_n", "std_unpriced", "std_unresolved", "ag_wrong_pop", "dr_catastrophic_slice"):
        assert rejected_id not in md


def test_prices_from_ssot_inline_comment_and_reversed_key_order(tmp_path, monkeypatch):
    ssot = tmp_path / "model-routing.yaml"
    ssot.write_text("""\
version: 47
prices: # USD per MTok
  "gpt-6.2-sol":
    in: 2.00 # block mapping + inline comment
    out: 10.00
  'gpt-6.2-rev': # reversed block mapping
    out: 8.0
    cached_in: 0.25
    in: 1.5
  gpt-6-sol: {out: 12.5, cached_in: 0.5, in: 2.5} # reversed flow mapping
  'sonnet': { in: 3.0, out: 15.0 }
task_classes:
  agentic_build: { tier: workhorse, effort: standard }
""", encoding="utf-8")
    expected = {
        "gpt-6.2-sol": (2.0, 10.0),
        "gpt-6.2-rev": (1.5, 8.0),
        "gpt-6-sol": (2.5, 12.5),
        "sonnet": (3.0, 15.0),
    }
    assert ao.prices_from_ssot(ssot) == expected
    # No-PyYAML fallback must parse both block-form and flow-form rates identically.
    monkeypatch.setattr(ao, "yaml", None)
    assert ao.prices_from_ssot(ssot) == expected


def test_id_only_adoption_record_suppresses_cell_proposal(tmp_path, ssot_path):
    """ID-only adoption suppresses proposal; reverted/rolled_back/rejected does not
    (even when action=='adopt' and status=='reverted'), and is excluded from did_it_help."""
    recs = [r for i in range(6) for r in _cohort(f"bad{i}", result="exhausted", verified=False)]
    base_out = _run(tmp_path, ssot_path, recs)
    pid = base_out["cells"][0]["proposal"]["proposal_id"]

    (tmp_path / "adoptions.ndjson").write_text(json.dumps({"proposal_id": pid}) + "\n", encoding="utf-8")
    out_adopted = _run(tmp_path, ssot_path, recs)
    assert out_adopted["cells"][0]["status"] == "adopted"
    assert out_adopted["cells"][0]["proposal"] is None

    (tmp_path / "adoptions.ndjson").write_text(
        json.dumps({
            "proposal_id": pid, "action": "adopt", "status": "reverted",
            "class": "agentic_build", "ssot_version": 40,
        }) + "\n",
        encoding="utf-8",
    )
    out_reverted = _run(tmp_path, ssot_path, recs)
    assert out_reverted["cells"][0]["status"] == "upgrade"
    assert out_reverted["cells"][0]["proposal"]["proposal_id"] == pid
    assert not any(d["proposal_id"] == pid for d in out_reverted["did_it_help"])


def test_evcc_canary_rejects_non_finite_and_small_class_regression(tmp_path, ssot_path):
    """Non-finite values, zero-evidence class_subset (n==0), small-class regressions,
    and malformed scorecard entries must not abort or emit false [CANARY-CANDIDATE]."""
    def _mk(lid, **vi_overrides):
        vi = {
            "population": "core36_all", "incumbent_id": "inc", "cost_basis": "token_list_price",
            "shared_priced_n": 32, "incumbent_evcc_usd": 10.0, "challenger_evcc_usd": 7.0,
            "incumbent_pass_rate": 0.80, "challenger_pass_rate": 0.80,
            "pass_rate_delta_ci95": [-0.10, 0.10], "mde_pp": 16.0,
            "class_subset": {
                "task_class": "agentic_build", "shared_priced_n": 4,
                "incumbent_pass_rate": 1.0, "challenger_pass_rate": 1.0,
            },
        }
        vi.update(vi_overrides)
        return {"ladder_id": lid, "provider": "anthropic", "rungs": ["sonnet@low"],
                "unresolved_rungs": [], "vs_incumbent": vi}

    scorecard = {
        "evcc_by_class": {
            "bad_block": "not-a-dict",
            "bad_entries": {"entries": "not-a-list"},
            "agentic_build": {"entries": [
                None,
                "malformed-entry",
                {"ladder_id": "bad_rungs", "provider": "anthropic", "rungs": 123,
                 "unresolved_rungs": [], "vs_incumbent": _mk("x")["vs_incumbent"]},
                _mk("inf_n", shared_priced_n=float("inf")),
                _mk("nan_pr", challenger_pass_rate=float("nan")),
                _mk("inf_evcc", incumbent_evcc_usd=float("inf")),
                _mk("bool_n", shared_priced_n=True),
                _mk("zero_class_n", class_subset={
                    "task_class": "agentic_build", "shared_priced_n": 0,
                    "incumbent_pass_rate": 1.0, "challenger_pass_rate": 0.75,
                }),
                _mk("small_class_regressed", class_subset={
                    "task_class": "agentic_build", "shared_priced_n": 4,
                    "incumbent_pass_rate": 1.0, "challenger_pass_rate": 0.75,
                }),
                _mk("small_class_missing_pr", class_subset={
                    "task_class": "agentic_build", "shared_priced_n": 4,
                    "incumbent_pass_rate": None, "challenger_pass_rate": 0.75,
                }),
                _mk("wrong_subset_class", class_subset={
                    "task_class": "standard_build", "shared_priced_n": 4,
                    "incumbent_pass_rate": 1.0, "challenger_pass_rate": 1.0,
                }),
                _mk("missing_subset_class", class_subset={
                    "shared_priced_n": 4,
                    "incumbent_pass_rate": 1.0, "challenger_pass_rate": 1.0,
                }),
                {**_mk("empty_rungs"), "rungs": []},
                {**_mk("blank_rung"), "rungs": ["  "]},
                {**_mk(""), "ladder_id": ""},
                {k: v for k, v in _mk("missing_lid").items() if k != "ladder_id"},
                _mk("small_class_ok", class_subset={
                    "task_class": "agentic_build", "shared_priced_n": 4,
                    "incumbent_pass_rate": 1.0, "challenger_pass_rate": 0.90,
                }),
            ]},
        },
    }
    sc_path = tmp_path / "scorecard.json"
    sc_path.write_text(json.dumps(scorecard).replace("Infinity", "1e999"), encoding="utf-8")
    out = _run(tmp_path, ssot_path, _cohort("s01", result="passed"), scorecard_path=sc_path)
    assert [c["ladder_id"] for c in out["evcc_canary_candidates"]] == ["small_class_ok"]


def test_reject_without_a_pin_file_uses_the_ledger_only(tmp_path, ssot_path, monkeypatch):
    """A public install has no pin. A named scorecard or a damaged pin is still refused."""
    pin = tmp_path / "no-pin.json"
    monkeypatch.setattr(ao, "default_pin_path", lambda: pin)
    ledger = tmp_path / "outcomes.ndjson"
    _write(ledger, [r for i in range(6) for r in _cohort(f"ok{i}", result="passed")])
    pid = ao.run(ledger, ssot_path)["cells"][0]["proposal"]["proposal_id"]
    scorecard = tmp_path / "scorecard.json"
    scorecard.write_text("{}")
    with pytest.raises(ValueError, match="missing_pin"):
        ao.reject(ledger, ssot_path, pid, "no", scorecard_path=scorecard)
    pin.write_text("{")
    with pytest.raises(ValueError, match="bundle rejected"):
        ao.reject(ledger, ssot_path, pid, "no")
    pin.unlink()
    assert ao.reject(ledger, ssot_path, pid, "no")["proposal_id"] == pid
