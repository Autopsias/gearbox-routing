"""A session does not run a gate another gate of its list covers (`land_covered_by`, verify_cover).

The covered gate is recorded `covered`, never `passed`, and only after the covering gate passed on the same code.
The state files here belong to a fixture plan under pytest's tmp_path.
Run: pytest skills/plan-execute/scripts/test_verify_cover.py -q
"""
import json
import subprocess

import pytest

import verify as vfy
from test_verify import _begin_doing, _status, _verify_sess, make_plan, write_closeout
from verify_paths import _save_state, verify_state_path


def _gates(y="true", y_extra=None, at_land=True):
    return {"part": {"kind": "argv", "argv": ["sh", "-c", "echo ran >> ../part.ran"], "land_covered_by": "whole"},
            "whole": {"kind": "argv", "argv": ["sh", "-c", y], "at_land": at_land, **(y_extra or {})}}


def _plan(tmp_path, gates, listed=("part", "whole")):
    plan_dir = make_plan(tmp_path, [_verify_sess(list(listed), max_rework=2)], gates=gates)
    root = plan_dir.parents[1]
    (root / ".gitignore").write_text("_plans/\n")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    write_closeout(plan_dir, "s01")
    _begin_doing(plan_dir, "s01")
    return plan_dir


def _run(plan_dir):
    """Follow the directives the way the orchestrator does; -> the last answer."""
    out = vfy.verify_begin(plan_dir, "s01")
    while out.get("action") == "run-argv":
        out = vfy.verify_run_argv(plan_dir, "s01", out["gate"])
    return out


def _state(plan_dir):
    return json.loads(verify_state_path(plan_dir, "s01").read_text())


def _part_ran(plan_dir):
    return (plan_dir.parents[2] / "part.ran").exists()


def test_the_covered_gate_is_not_run_and_is_not_recorded_as_passed(tmp_path):
    plan_dir = _plan(tmp_path, _gates())
    assert _run(plan_dir)["action"] == "passed"
    assert not _part_ran(plan_dir)
    st = _state(plan_dir)
    assert st["gate_status"] == {"gate:whole": "passed", "gate:part": "covered"}
    assert st["covered"]["gate:part"]["by"] == "gate:whole" and "same code" in st["covered"]["gate:part"]["reason"]
    assert vfy.verify_finalize(plan_dir, "s01")["final_status"] == "DONE"
    assert _status(plan_dir, "s01") == "DONE"


@pytest.mark.parametrize("gates,listed", [
    (_gates(at_land=False), ("part", "whole")),   # only an at_land gate covers, as at land
    (_gates(), ("part",)),                        # the covering gate is not in the list
])
def test_without_a_cover_the_gate_runs(tmp_path, gates, listed):
    plan_dir = _plan(tmp_path, gates, listed)
    assert _run(plan_dir)["action"] == "passed"
    assert _part_ran(plan_dir)
    assert _state(plan_dir)["gate_status"]["gate:part"] == "passed"


@pytest.mark.parametrize("gates,action", [
    (_gates("exit 1"), "rework"),
    (_gates("exit 75", {"indeterminate_exit": 75}), "indeterminate"),
])
def test_a_covering_gate_that_does_not_pass_covers_nothing(tmp_path, gates, action):
    plan_dir = _plan(tmp_path, gates)
    assert _run(plan_dir)["action"] == action
    st = _state(plan_dir)
    assert st["gate_status"]["gate:part"] == "pending" and not st.get("covered")
    assert vfy.verify_finalize(plan_dir, "s01")["action"] != "done"


def test_code_that_changed_under_the_covering_gate_runs_the_covered_one(tmp_path):
    plan_dir = _plan(tmp_path, _gates("echo x > made-by-the-run.txt"))
    assert _run(plan_dir)["action"] == "passed"
    assert _part_ran(plan_dir)


def test_a_cover_that_falls_away_blocks_finalize(tmp_path):
    plan_dir = _plan(tmp_path, _gates())
    assert _run(plan_dir)["action"] == "passed"
    st = _state(plan_dir)
    st["gate_status"]["gate:whole"] = "failed"
    _save_state(plan_dir, "s01", st)
    assert vfy.verify_finalize(plan_dir, "s01")["action"] == "error"
    assert _status(plan_dir, "s01") == "DOING"


def test_the_query_shows_the_cover_and_writes_nothing(tmp_path):
    plan_dir = _plan(tmp_path, _gates())
    vfy.verify_begin(plan_dir, "s01")
    st = _state(plan_dir)
    st["gate_status"]["gate:whole"] = "passed"
    st["gate_revision"] = {"gate:whole": vfy.vc._revision(plan_dir, "s01")}
    _save_state(plan_dir, "s01", st)
    before = _state(plan_dir)
    assert vfy.verify_begin(plan_dir, "s01", dry_run=True, resume=True)["action"] == "passed"
    assert _state(plan_dir) == before
