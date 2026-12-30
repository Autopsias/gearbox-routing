"""live_split.py: the arm is random but fixed, only control-cell sessions join, and it can stop."""
import json

import live_split as ls
import outcomes
import pytest
from test_route_at_dispatch_e2e import Fixture, _spec, _uv_root_outside_temp  # noqa: F401 (autouse here too)

SPLIT = json.loads(ls.CONFIG.read_text())["splits"][0]
DAY = SPLIT["starts"]
DEFAULT = {"task_class": "agentic_build", "model": "sonnet", "reasoning": "medium"}
SESSION = {"id": "s01", "verify": {"gates": ["g"]}}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.delenv("PLAN_BUILDER_BUILD_CANARY", raising=False)
    # The public copy ships the split switched off; these tests are about a running one.
    read = ls._splits
    monkeypatch.setattr(ls, "_splits", lambda config: [{**s, "active": True} for s in read(config)])
    ls._stopped.cache_clear()


def _assign(tmp_path, session=SESSION, default=DEFAULT, provider="anthropic", plan="p", today=DAY):
    return ls.assign(session, default, provider, "proj", plan, tmp_path / "none.ndjson", today)


def _row(n, arm, *results, split=SPLIT["id"], plan=None):
    return [{"ts": f"2026-12-24T00:00:{i:02d}", "project": "proj", "plan": plan or f"p{n % 9}",
             "session": f"s{n}", "result": r, "rework_count": i, "usage": {"cost_usd": 0.5}, **({"duration_s": 600 * (i + 1)} if n < 30 else {}),
             "live_split": {"id": split, "arm": arm}} for i, r in enumerate(results)]


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def test_the_arm_is_stable_and_about_half_of_the_sessions_get_each(tmp_path, on):
    got = [_assign(tmp_path, plan=f"plan-{i}") for i in range(400)]
    assert got == [_assign(tmp_path, plan=f"plan-{i}") for i in range(400)]
    low = sum(g["live_split"]["arm"] == "low" for g in got)
    assert 160 < low < 240
    assert all(g["reasoning"] == g["live_split"]["arm"] and g["model"] == "sonnet" for g in got)


@pytest.mark.parametrize("change", [
    {"session": {**SESSION, "peer_triggers": ["security_sensitive"]}},
    {"session": {"id": "s01"}},
    {"session": {**SESSION, "escalation": False}},
    {"session": {**SESSION, "routing_experiment": {"kind": "canary", "proposal_id": "x"}}},
    {"default": {**DEFAULT, "reasoning": "high"}},
    {"default": {**DEFAULT, "task_class": "linchpin"}},
    {"provider": "zai"},
    {"today": SPLIT["ends"]},
    {"today": "2026-12-22"},
])
def test_a_session_that_would_not_run_the_control_cell_stays_out(tmp_path, on, change):
    assert _assign(tmp_path) is not None
    assert _assign(tmp_path, **change) is None


def test_the_shared_trial_switch_turns_it_off(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAN_BUILDER_BUILD_CANARY", "off")
    assert _assign(tmp_path) is None


def test_it_stops_when_one_arm_ends_blocked_clearly_more_often(tmp_path, on, capsys):
    rows = [r for n in range(80) for r in _row(n, "low" if n % 2 else "medium", "rework",
                                               "blocked" if n % 2 and n < 30 else "passed")]
    path = _write(tmp_path / "l.ndjson", rows)
    assert ls.unsafe_arm(ls.cohorts(path, SPLIT["id"])) == "low"
    assert ls.assign(SESSION, DEFAULT, "anthropic", "proj", "p", path, DAY) is None
    assert "stopped itself" in capsys.readouterr().err
    few = _write(tmp_path / "few.ndjson", rows[:100])  # 25 sessions an arm: too few to judge
    assert ls.unsafe_arm(ls.cohorts(few, SPLIT["id"])) is None


def test_an_unreadable_config_or_log_never_blocks_begin(tmp_path, on, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    assert ls.assign(SESSION, DEFAULT, "anthropic", "a", "p", tmp_path / "x", DAY, bad) is None
    assert ls.assign(SESSION, DEFAULT, "anthropic", "a", "p", tmp_path, DAY) is None  # a folder
    assert capsys.readouterr().err.count("class default") == 2


def test_the_report_keeps_every_try_under_its_first_arm(tmp_path):
    rows = [r for n in range(40) for r in (_row(n, "low", "passed") if n % 2 else
                                           _row(n, "medium", "rework", "passed"))]
    ordinary = {**_row(98, "low", "passed")[0], "live_split": None}
    path = _write(tmp_path / "l.ndjson", rows + _row(99, "low", "blocked", split="another") + [ordinary])
    out = ls.summary(ls.cohorts(path, SPLIT["id"]))
    assert (out["low"]["sessions"], out["medium"]["sessions"]) == (20, 20)
    assert (out["low"]["passed_first_time"], out["medium"]["passed_first_time"]) == (1.0, 0.0)
    assert (out["low"]["mean_cost_usd"], out["medium"]["mean_cost_usd"]) == (0.5, 1.0)
    assert out["difference"]["passed_first_time"] == 1.0 and out["difference"]["plans"] == 9
    assert [(round(out[a]["first_answer_min"], 6), out[a]["timed"]) for a in ("low", "medium")] == [(10, 15), (10, 15)]  # the first try only


@pytest.mark.skipif(not SPLIT["active"], reason="begin reads the shipped config, and its split is off")
def test_begin_freezes_the_arm_and_the_ledger_records_it(tmp_path):
    spec = _spec()
    for s in spec["sessions"]:
        s.pop("peer_triggers", None)
        s.update(task_class="agentic_build", prompt="work")
        s.setdefault("verify", {"gates": ["mark"]})
    spec["sessions"][1]["verify"] = {"require_evidence": True}  # no gate: stays out
    fx = Fixture(tmp_path, spec)
    out, err = fx.begin("s01", "s02", "s03", env={"PLAN_BUILDER_BUILD_CANARY": ""})
    frozen, ran = fx.state()["resolved_cell"], {m["id"]: m for m in out["batch"]}
    for sid in ("s01", "s03"):
        arm = frozen[sid]["live_split"]
        assert arm == {"id": SPLIT["id"], "arm": ls.pick_arm(SPLIT, "proj", "e2e", sid)}
        assert ran[sid]["reasoning"] == arm["arm"] and ran[sid]["effort_mechanism"] == "tier_agent"
        assert f"(live split {SPLIT['id']}, arm {arm['arm']}, routing v" in err
    assert "live_split" not in frozen["s02"] and ran["s02"]["reasoning"] == "medium"
    events = [("dispatch_started", "00:00", "s01"), ("receipt_recorded", "05:00", "s01"), ("dispatch_started", "10:00", "s01"),
              ("receipt_recorded", "10:30", "s03"), ("receipt_recorded", "12:00", "s01"), ("receipt_recorded", "20:00", "s01")]
    with open(fx.plan_dir / "run.ndjson", "a") as f:
        f.writelines(json.dumps({"ts": f"2027-01-01T00:{t}+00:00", "event": e, "session_ids": [s]}) + "\n" for e, t, s in events)
    rec = {sid: outcomes.compose(fx.plan_dir, sid, resolution="unit", result="passed", verified=True)
           for sid in ran}
    assert rec["s01"]["duration_s"] == 120 and "duration_s" not in rec["s02"]  # the last dispatch and its first receipt
    assert rec["s01"]["live_split"] == frozen["s01"]["live_split"] and rec["s02"]["live_split"] is None
