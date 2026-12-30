"""A rework limit raised for one stopped session stays with that session.

The raise approved for s04 went plan-wide, so s07, s08 and s09 each ran a fifth round."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path

import article_block as ab
import auto_land_guards as alg
import auto_policy as ap
import auto_rework as arw
import pytest
import run_state_io as rsi
from test_auto_rework import _make_findings, _next_pass, _review_plan, _run_skill_fail
from test_verify import make_plan
import verify as vfy

RAISE = {"auto": True, "auto_max_rework": 5}


@pytest.fixture
def plan(tmp_path: Path) -> Path:
    return make_plan(tmp_path, [
        {"id": s, "title": s, "items": [f"it-{s}"], "model": "Sonnet", "prompt": "do it"}
        for s in ("s04", "s07")], gates={})


def _limits(plan: Path) -> tuple[int, int]:
    return (arw.build_breaker_config(plan, session_id="s04").max_rework,
            arw.build_breaker_config(plan, session_id="s07").max_rework)


@pytest.mark.parametrize("clear_first", [True, False])
def test_a_raise_for_a_stopped_session_does_not_reach_another(plan: Path, clear_first: bool) -> None:
    rsi.set_halt(plan, "max_rework cap reached (4/4)", "s04")
    if clear_first:                                     # the real order: clear-halt, then the raise
        rsi.clear_halt(plan)
    arw.sync_auto_overrides(plan, Namespace(**RAISE))   # `plan --auto --auto-max-rework 5`
    assert _limits(plan) == (5, 2)


def test_the_session_the_command_names_wins_over_the_stopped_one(plan: Path) -> None:
    rsi.set_halt(plan, "cap", "s04")                    # several sessions stopped; the halt names one
    arw.sync_auto_overrides(plan, Namespace(**RAISE, sessions=["s07"]))
    assert _limits(plan) == (2, 5)


def test_a_limit_is_plan_wide_when_no_session_is_stopped(plan: Path) -> None:
    arw.sync_auto_overrides(plan, Namespace(**RAISE, session="s04"))
    assert _limits(plan) == (5, 5)


def test_a_finished_session_no_longer_takes_the_limit(plan: Path) -> None:
    rsi.set_halt(plan, "cap", "s04")
    rsi.clear_halt(plan)
    ab.apply_mutation(plan / "PLAN.html", "s04", status="DONE", note="done")
    arw.sync_auto_overrides(plan, Namespace(**RAISE))
    assert _limits(plan) == (5, 5)


def test_a_land_step_keeps_its_own_limit_until_somebody_sets_one(plan: Path) -> None:
    assert alg.breaker_config(plan, max_rework=3).max_rework == 3
    arw.sync_auto_overrides(plan, Namespace(auto=True, auto_max_rework=2))
    assert alg.breaker_config(plan, max_rework=3).max_rework == 2


def test_dispatch_distinguishes_cli_session_plan_and_default_limits(plan):
    assert arw.build_breaker_config(plan).max_rework_source == "default"
    arw.sync_auto_overrides(plan, Namespace(auto=True, auto_max_rework=2))
    rsi.set_halt(plan, "cap", "s04")
    arw.sync_auto_overrides(plan, Namespace(**RAISE))
    assert arw.build_breaker_config(plan, session_id="s04").max_rework_source == "session"
    assert arw.build_breaker_config(plan, session_id="s07").max_rework_source == "plan"
    override = arw.build_breaker_config(plan, Namespace(auto_max_rework=0), session_id="s04")
    assert (override.max_rework, override.max_rework_source) == (0, "cli")


def test_split_count_only_tightens_the_default_plan_budgets(tmp_path):
    p = make_plan(tmp_path, [
        {"id": f"s{i:02}", "title": f"Part {i}", "items": [f"it-{i}"], "model": "Sonnet", "prompt": "do it"}
        for i in range(1, 11)], gates={})
    state = rsi.load_state(p)
    original = arw.build_breaker_config(p)
    assert (original.max_plan_auto_actions, original.plan_wall_min) == (40, 900)
    for saved, expected in ((8, 8), (20, 10), (None, 0), (False, 0), ("9", 0), (9.5, 0), (-1, 0), (0, 0)):
        state["auto_overrides"] = {"budget_session_count": saved}
        rsi.save_state(p, state)
        cfg = arw.build_breaker_config(p)
        assert cfg.max_plan_auto_actions == ap.plan_action_budget(expected)
        assert cfg.plan_wall_min == ap.plan_wall_budget_min(expected)
    arw.sync_auto_overrides(p, {"auto_plan_budget_min": 600})
    state = rsi.load_state(p)
    state["auto_overrides"]["budget_session_count"] = 8
    rsi.save_state(p, state)
    for cfg in (arw.build_breaker_config(p), alg.breaker_config(p, max_rework=1)):
        assert cfg.max_plan_auto_actions == 32
        assert cfg.plan_wall_min == 600


@pytest.mark.parametrize("limit,expected", [(0, []), (1, [1]), (2, [2]), (4, [3]), (5, [3])])
def test_last_available_repair_includes_diagnosis_before_the_cap(tmp_path, limit, expected):
    p = _review_plan(tmp_path)
    args = Namespace(auto=True, auto_max_rework=limit)
    arw.on_begin(p, ["s01"], args=args)
    vfy.verify_begin(p, "s01")
    consolidated = []
    for i in range(limit):
        result = _run_skill_fail(p, tmp_path, str(i), _make_findings(7 - i))
        assert result["action"] == "rework" and result["attempt"] == i + 1
        if result.get("consolidation"):
            consolidated.append(i + 1)
        _next_pass(p)
    assert consolidated == expected
    stopped = _run_skill_fail(p, tmp_path, "limit", _make_findings(1))
    assert stopped["action"] == "halted" and "max_rework cap reached" in stopped["reason"]
    assert ap.get_auto_action_counts(p, "s01")["session_auto_actions"] == limit
