"""The cost limit under faults: float noise, a failed write and damaged records (cirun contract section 12)."""
import json
import os

import pytest

import cirun_cost as C
import cirun_lib as L
from test_cirun_cost import REPO, attempt, aws, env, one  # noqa: F401 -- env is a fixture
# ruff: noqa: F811 -- pytest passes the imported fixture by its name


@pytest.mark.parametrize("kind,want", [("session", "stop"), ("land", "go")])
@pytest.mark.parametrize("charges,runs", [((299.945, 0.001), 1), ((299.95,), 1), ((300.0,), 0)])
def test_float_noise_does_not_admit_a_run_at_the_limit(env, monkeypatch, capsys, charges, runs, kind, want):
    monkeypatch.setenv("CIRUN_RUN_KIND", kind)
    monkeypatch.setitem(C.PRICES, REPO, 0.054 if len(charges) == 2 else 0.05)
    now = L.iso(L.now())
    with C.state_lock() as s:
        s["answer"] = {"asked": now, "month": now[:7], "total": sum(charges), "causes": []}
        s["starts"] = {str(i): {"repo": REPO, "at": now, "started": True} for i in range(runs)}
    assert one(capsys, 1, "exactly $300")[0] == want


def test_a_sum_below_the_limit_still_goes(env, capsys):
    aws(env, 299.999)
    C.refresh()
    assert one(capsys, 1, "a tenth of a cent below")[0] == "go"


@pytest.mark.parametrize("spent,want", [(301.0, "stop"), (100.0, "go")])
def test_a_failed_write_keeps_the_verdict(env, monkeypatch, capsys, spent, want):
    aws(env, spent)
    C.refresh()

    def full(*a):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", full)
    if want == "stop":
        with pytest.raises(L.Fail, match="AWS limit reached"):
            C.hold(attempt(1))
    else:
        C.hold(attempt(1))
    assert "disk full" in capsys.readouterr().err


def test_a_failed_warning_write_keeps_the_refusal(env, monkeypatch, capsys):
    aws(env, 301.0)
    C.refresh()
    real, writes = os.replace, []

    def second_fails(*a):
        writes.append(a)
        if len(writes) == 2:  # the write of the reservation passes, the write of the warning does not
            raise OSError("disk full")
        real(*a)

    monkeypatch.setattr(os, "replace", second_fails)
    with pytest.raises(L.Fail, match="AWS limit reached"):
        C.hold(attempt(1))
    assert len(writes) == 2 and "of the $300 limit" in capsys.readouterr().err


def _answer(**bad):
    return {"asked": "2026-06-15T12:00:00Z", "month": "2026-06", "total": 1, "causes": [], **bad}


@pytest.mark.parametrize("kind", ["session", "land"])
@pytest.mark.parametrize("state", [
    [], 7, "x", {"starts": []}, {"starts": {"x": 1}}, {"starts": {"x": {}}}, {"warned": []}, {"tried": 5},
    {"starts": {"x": {"repo": 1, "at": "no", "started": "yes"}}}, {"answer": []}, {"answer": {"total": 500}},
    {"answer": _answer(total="500")}, {"answer": _answer(total=float("nan"))}, {"answer": _answer(asked=None)},
    {"answer": _answer(causes=[["a"]])}, {"answer": _answer(causes=None)}])
def test_a_damaged_record_is_dropped_and_no_run_fails(env, monkeypatch, capsys, state, kind):
    monkeypatch.setenv("CIRUN_RUN_KIND", kind)
    (C._dir() / "state.json").write_text(json.dumps(state))
    C.settle(attempt(0))
    assert one(capsys, 1, "damaged state")[0] == "go"
    C.started(attempt(1))
    assert "AWS cost of" in C.report()
    aws(env, 10.0)
    C.refresh()


@pytest.mark.parametrize("total", [float("nan"), float("inf")])
def test_an_answer_that_is_no_number_is_no_data(env, capsys, total):
    aws(env, total)
    C.refresh()
    assert "no AWS answer" in C.report()
