"""The sweep that removes uv environments of merged plans (uv_merged.py).

    scripts/pytest-m skills/plan-execute/scripts/test_uv_merged.py -q
"""
import fcntl
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import land_pr_merged as lpm  # noqa: E402
import land_state as lst  # noqa: E402
import uv_envs as uve  # noqa: E402
import uv_merged as uvm  # noqa: E402
from _land_fixture import build_repo  # noqa: E402
from test_plan_teardown import LATER, _envs, _hold, isolate  # noqa: E402


@pytest.fixture
def plan(tmp_path, monkeypatch):
    """A plan parked after its pull request merged, with one session's uv folders."""
    monkeypatch.setattr(uve, "temp_roots", lambda: ())
    monkeypatch.setattr(lpm, "gh_object", lambda args, cwd: {"state": "MERGED"})
    fx = build_repo(tmp_path)
    plan_dir = isolate(fx, "plan-a")["plan_dir"]
    lst.save(plan_dir, lst.context(plan_dir), {
        "state": "parked", "park": {"kind": "pr-merged-unexpected"}, "pr_url": "https://github.com/o/r/pull/1"})
    base = _envs(plan_dir)
    assert uve.uv_root()[1] == tmp_path / "uv-venvs"   # never the real ~/.gearbox-state
    return plan_dir, base


def _sweep(**kw):
    row, = uvm.prune_merged(**{"apply": True, "now": LATER, **kw})["plans"]
    return row["result"]


def test_a_merged_idle_plan_loses_its_folders_and_may_make_them_again(plan):
    plan_dir, base = plan
    assert _sweep(apply=False) == "would remove" and base.is_dir()
    assert _sweep() == "removed" and not base.exists()
    uve.ensure_worker_uv_roots(plan_dir, "s01")   # no tombstone: setup is still allowed
    assert base.is_dir()


@pytest.mark.parametrize("state", ["OPEN", "CLOSED", None, "gh-fails"])
def test_a_plan_github_does_not_call_merged_is_kept(plan, monkeypatch, state):
    def answer(args, cwd):
        if state == "gh-fails":
            raise lpm.GhFailed("no network")
        return {"state": state}
    monkeypatch.setattr(lpm, "gh_object", answer)
    assert _sweep().startswith("kept: ") and plan[1].is_dir()


@pytest.mark.parametrize("found,gone", [("[]", False), ('[{"url": "u"}]', True), ('[{"url": "u"}, {"url": "v"}]', False)])
def test_a_plan_with_no_recorded_pull_request_is_found_by_its_branch(plan, monkeypatch, found, gone):
    """2026-12-24: a merged plan with no pull request in its land record held 28 GB."""
    plan_dir, base = plan
    lst.save(plan_dir, lst.context(plan_dir), {"state": "parked"})
    asked = []
    monkeypatch.setattr(lpm, "gh", lambda args, cwd: asked.append(args) or found)
    result = _sweep()
    assert (result == "removed") is gone and base.is_dir() is not gone
    assert f"plan/{Path(plan_dir).name}" in asked[0] and "merged" in asked[0]


def test_an_unmerged_plan_loses_only_the_worker_folders_of_finished_sessions(plan, monkeypatch):
    """2026-12-24: 4 plans that nobody ran again held 36 GB of worker folders."""
    plan_dir, base = plan
    lst.save(plan_dir, lst.context(plan_dir), {"state": "parked"})
    doing = _envs(plan_dir, "s02")
    (Path(plan_dir) / "PLAN.html").touch()
    monkeypatch.setattr(lpm, "gh", lambda args, cwd: "[]")
    monkeypatch.setattr(uvm.ab, "read_all_statuses", lambda html: {"s01": "DONE", "s02": "DOING"})
    assert "no pull request" in _sweep(apply=False) and (base / "worker").is_dir()
    assert "no pull request" in _sweep()
    assert not (base / "worker").exists() and not (base / "worker-cache").exists()
    assert (base / "gate").is_dir() and (doing / "worker").is_dir()


def test_a_recent_change_keeps_the_folders(plan):
    assert "changed in the last 2 days" in _sweep(now=time.time()) and plan[1].is_dir()


def test_an_open_file_keeps_the_folders(plan, monkeypatch):
    monkeypatch.setattr(uvm.uvp, "_idle", lambda path: False)
    assert "open file" in _sweep() and plan[1].is_dir()


def test_a_held_plan_lock_keeps_the_folders(plan):
    fd = _hold(uve.uv_root()[1], f"{uve.plan_hash(plan[0])}.lock", fcntl.LOCK_SH)
    try:
        assert _sweep().startswith("kept: ") and plan[1].is_dir()
    finally:
        os.close(fd)
