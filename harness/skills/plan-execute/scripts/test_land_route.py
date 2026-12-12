"""The two-lane switch (land_route.py, contract §19, s05): off by default, on by flag or
environment, sticky once a land started two-lane. Real git; only `gh`, the merge helper and the
remote's URL are faked (test_land_pr.Edge)."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import _land_fixture as fix  # noqa: E402
import finish  # noqa: E402
import land  # noqa: E402
import land_route as lrt  # noqa: E402
import run  # noqa: E402
import test_land_local as tl  # noqa: E402
import test_land_pr as tp  # noqa: E402


def args(**kw):
    return SimpleNamespace(**{"auto": False, "two_lane": False, "legacy_land": False, "cost_report": None, **kw})


@pytest.fixture(autouse=True)
def _switch_off(monkeypatch):
    monkeypatch.delenv(lrt.ENV, raising=False)


def _legacy_spy(monkeypatch):
    calls = []
    monkeypatch.setattr(land, "land", lambda p, **kw: calls.append(kw) or {"action": "land-awaits-review"})
    return calls


@pytest.mark.parametrize("how", ["flag", "env"])
def test_legacy_opt_out_runs_the_old_land_and_stamps_no_lane(tmp_path, monkeypatch, how):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    calls = _legacy_spy(monkeypatch)
    if how == "env":
        monkeypatch.setenv(lrt.ENV, "0")
    for cmd in ("land", "land-resume"):
        out = land.CLI[cmd](str(iso["plan_dir"]), args(auto=True, legacy_land=how == "flag", cost_report="why"))
        assert out["action"] == "land-awaits-review", out
    assert calls == [{"cost_report": "why"}] * 2
    assert not iso["state"].exists() and not edge.gh_calls, "the router never ran"


@pytest.mark.parametrize("how", ["default", "flag", "env"])
def test_the_switch_lands_through_the_pr_lane(tmp_path, monkeypatch, how):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    calls = _legacy_spy(monkeypatch)
    if how == "env":
        monkeypatch.setenv(lrt.ENV, "1")
    out = land.CLI["land"](str(iso["plan_dir"]), args(auto=True, two_lane=how == "flag"))
    assert out["action"] == "landed" and out["pr_url"] == tp.PR_URL, out
    assert tp.state(iso["state"])["lane"] == "pr" and not calls


def test_no_pr_workflow_lands_through_the_local_lane(tmp_path, monkeypatch):
    fx, iso = tl.make(tmp_path)
    monkeypatch.setenv(lrt.ENV, "1")
    out = land.CLI["land"](str(iso["plan_dir"]), args(auto=True))
    assert out["action"] == "landed" and fix.origin_main(fx) == out["merge_sha"], out
    assert tp.state(iso["state"])["lane"] == "local"


def test_a_workflow_only_main_has_switches_from_the_local_to_the_pr_lane(tmp_path, monkeypatch):
    """The plan branch alone picks the Local Lane; with main merged in, the PR Lane applies."""
    fx, iso, edge = tp.make(tmp_path, monkeypatch, workflow=None)
    fix.main_side(fx, ".github/workflows/verify.yml", tp.WORKFLOW)
    out = land.CLI["land"](str(iso["plan_dir"]), args(auto=True, two_lane=True))
    assert out["action"] == "landed" and out["pr_url"] == tp.PR_URL, out
    assert tp.state(iso["state"])["lane"] == "pr"


def test_a_land_started_on_the_old_path_stays_there_with_the_switch_on(tmp_path, monkeypatch, capsys):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    iso["state"].parent.mkdir(parents=True, exist_ok=True)
    iso["state"].write_text('{"state": "awaiting_review"}\n')
    calls = _legacy_spy(monkeypatch)
    out = land.CLI["land-resume"](str(iso["plan_dir"]), args(auto=True, two_lane=True))
    assert out["action"] == "land-awaits-review" and calls == [{"cost_report": None}]
    assert "lane" not in tp.state(iso["state"]) and not edge.gh_calls
    err = capsys.readouterr().err
    assert "ignoring --two-lane" in err and "awaiting_review" in err


def test_pr_ready_exits_0_stops_the_plan_loop_and_resumes_two_lane_without_the_switch(
        tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    plan_dir = str(iso["plan_dir"])
    run._land_cli("land", plan_dir, args(two_lane=True))          # no SystemExit: pr-ready is exit 0
    assert tp.state(iso["state"])["state"] == "pr-ready"
    nxt = land.land_action(plan_dir, {"action": "complete"})
    assert (nxt["action"], nxt["pr_url"]) == ("pr-ready", tp.PR_URL), nxt
    assert "land-resume" in nxt["hint"] and "finish" in nxt["hint"]
    calls = _legacy_spy(monkeypatch)
    out = land.CLI["land-resume"](plan_dir, args(auto=True))       # the switch is off now
    assert out["action"] == "landed" and not calls, out
    assert land.land_action(plan_dir, {"action": "complete"})["action"] == "complete"


def test_finish_reconciles_a_pull_request_a_person_merged(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    land.CLI["land"](str(iso["plan_dir"]), args(two_lane=True))
    early = finish.finish(iso["plan_dir"])
    assert (early["action"], early["park_reason"]) == ("finish-parked", "not-landed"), early
    assert tp.PR_URL in early["brief"]
    edge.merged = "c" * 40                                         # a person merged it on GitHub
    out = finish.finish(iso["plan_dir"])
    assert (out["action"], out["landed_sha"], out["lane"]) == ("finished", "c" * 40, "pr"), out
    assert tp.state(iso["state"])["state"] == "landed"
    again = finish.finish(iso["plan_dir"])
    assert (again["action"], again["landed_sha"]) == ("finished", "c" * 40), again
    done = [e for e in tp.events(iso["plan_dir"], "plan_land_complete") if e["outcome"] == "landed"]
    assert len(done) == 1, "the landed row is written once"


def test_a_lane_park_is_land_parked_and_saves_no_state(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    edge.state = "disabled_manually"                               # GitHub: the workflow is switched off
    out = land.CLI["land"](str(iso["plan_dir"]), args(auto=True, two_lane=True))
    assert (out["action"], out["kind"]) == ("land-parked", "workflow-disabled"), out
    assert not iso["state"].exists() and not tp.pushed(fx, iso)
    assert tp.events(iso["plan_dir"], "plan_land_complete")[-1]["lane"] == "park"


@pytest.mark.parametrize("verb", ["land-verify", "land-record"])
@pytest.mark.parametrize("lane", ["pr", None])
def test_an_answer_continues_through_the_router_with_the_saved_auto(tmp_path, monkeypatch, verb, lane):
    """`land-verify` / `land-record` on a two-lane land go through the router seam with the
    saved `--auto`; with no `lane` in land.json the old `land(answered=True)` runs as before."""
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    iso["state"].parent.mkdir(parents=True, exist_ok=True)
    saved = {"state": "parked", "gate_key": "k", "auto": True, **({"lane": lane} if lane else {})}
    iso["state"].write_text(json.dumps(saved))
    monkeypatch.setattr(land, "land_verify", lambda p, *a, **kw: {"action": "land-verified"})
    monkeypatch.setattr(land, "land_record", lambda p, *a, **kw: {"action": "land-recorded"})
    routed = []
    monkeypatch.setattr(lrt, "route", lambda p, auto=False, legacy=None: routed.append(auto) or {"action": "landed"})
    calls = _legacy_spy(monkeypatch)
    answer = args(decision="verified-on-box", note="n", gate="g", status="passed", findings_count=None)
    out = land.CLI[verb](str(iso["plan_dir"]), answer)
    assert out["recorded"]["action"] in ("land-verified", "land-recorded"), out
    if lane:
        assert (out["action"], routed, calls) == ("landed", [True], []), out
    else:
        assert (out["action"], routed, calls) == ("land-awaits-review", [], [{"answered": True}]), out
