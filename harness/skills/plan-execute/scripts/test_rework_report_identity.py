"""rework_report: a plan is repository plus name, so same-named plans of two repositories never join."""
import time

import rework_report as rr
from test_main_conflict import _plan
from test_rework_report import _merged_plan, _plant

LATE = "2999-01-01T00:00:00+00:00"


def _two(tmp_path, warn_a=True):
    """Repository a has a merged plan-a; repository b has its own plan-a and no merge."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a, _ = _merged_plan(tmp_path / "a", warn=warn_a)
    _, b, _ = _plan(tmp_path / "b")
    return a, b


def _report(*plans):
    return rr.report(time.time() - 86400, time.time() + 60, [p.parent for p in plans])


def test_merge_takes_the_run_log_of_its_own_repository_only(tmp_path):
    a, b = _two(tmp_path, warn_a=False)
    (a / "run.ndjson").unlink()
    _plant(b, "dispatch_started", at=LATE)
    m = _report(a, b)["merges"]
    assert m["later"] == rr.NOT_MEASURED and m["nolog"]["merges"] == 1, m


def test_merge_is_not_named_by_the_warning_of_another_repository(tmp_path):
    a, b = _two(tmp_path, warn_a=False)
    _plant(b, "main_conflict", at="2000-01-01T00:00:00+00:00", result="conflict", files=["shared.txt"], total=1)
    m = _report(a, b)["merges"]["end"]
    assert m["conflicted"] == 1 and m["named"] == rr.NOT_MEASURED and m["named_unknown"] == 1, m


def _noted(plan):
    _plant(plan, "test_failures", at=None, session_ids=["s01"], gate="redx", tests=[["x::t", "x.py"]])
    _plant(plan, "rework_note", session_ids=["s01"], gate="redx",
           tests=[{"id": "x::t", "noted": True, "main_commit": "abc"}])


def test_note_takes_no_merge_time_from_another_repository(tmp_path):
    (tmp_path / "b").mkdir()
    (tmp_path / "a").mkdir()
    _, b, _ = _plan(tmp_path / "b")
    time.sleep(1.1)                          # the reflog has whole seconds: the branch exists before the failure
    _plant(b, "dispatch_started", session_ids=["s01"])
    _noted(b)
    a, _ = _merged_plan(tmp_path / "a")      # merged after b's note, in another repository
    _plant(b, "gate_run", at=LATE, session_ids=["s01"], gate="gate:redx", outcome="pass")
    n = _report(a, b)["notes"]
    assert n["passed_without_merge"] == 1, n


def test_note_takes_no_next_attempt_from_another_repository(tmp_path):
    a, b = _two(tmp_path)
    _noted(a)
    _plant(a, "plan_landed")                 # closed: a has no next attempt, whatever b has
    _plant(b, "gate_run", at=LATE, session_ids=["s01"], gate="gate:redx", outcome="pass")
    n = _report(a, b)["notes"]
    assert (n["no_next_attempt"], n["passed_without_merge"]) == (1, rr.NOT_MEASURED), n


def test_unknown_repository_matches_no_other_folder():
    assert rr._plan_id(None, "p", "/x/p") != rr._plan_id(None, "p", "/y/p")


def test_note_with_no_reason_recorded_is_not_a_zero(tmp_path):
    _, b, _ = _plan(tmp_path)
    _plant(b, "test_failures", session_ids=["s01"], gate="redx", tests=[["x::t", "x.py"]])
    _plant(b, "rework_note", session_ids=["s01"], gate="redx", tests=[{"id": "x::t", "noted": True}])
    data = _report(b)
    assert data["notes"]["main"] == data["notes"]["both"] == rr.NOT_MEASURED, data
    assert data["skipped"]["notes with no reason recorded"] == 1
