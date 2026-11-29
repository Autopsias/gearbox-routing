"""A DONE session's declared files are committed on the plan branch, so `land` can merge them.

Run: pytest skills/plan-execute/scripts/test_done_commit.py -q
Real `run.py`, real git repo and plan worktree (`_land_fixture`).
"""
from pathlib import Path

import pytest

from _land_fixture import build_repo, run_cli
from test_land_repair import _close
import plan_scope as ps
from worktree import git


@pytest.mark.parametrize("hook_refuses", [False, True])
def test_done_session_work_is_committed_or_the_refusal_reported(tmp_path, hook_refuses):
    fx = build_repo(tmp_path, built=True, v8=True)          # s01's item touches src/f.py
    plan_dir = fx["plans"]["plan-a"]
    assert run_cli("begin", plan_dir, "--sessions", "s01")[0] == 0
    tree = Path(ps.plan_worktree(plan_dir))
    (tree / "src" / "f.py").write_text("F = 1\n")
    (tree / "stray.txt").write_text("not declared by any item\n")
    if hook_refuses:
        hook = fx["root"] / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho HOOK-SAYS-NO\nexit 1\n")
        hook.chmod(0o755)

    _close(plan_dir, "s01", "plan-a-i1")                    # asserts final_status DONE

    committed = git(["log", "--format=", "--name-only", "origin/main..HEAD"], tree)[1].split()
    staged = git(["diff", "--cached", "--name-only"], tree)[1]
    assert (committed, staged) == ([] if hook_refuses else ["src/f.py"], "")
    # A second finalize prints what the first one did with the leftovers.
    report = run_cli("verify-finalize", plan_dir, "--session", "s01")[1]["plan_commit"]
    if hook_refuses:
        assert report["status"] == "failed" and "HOOK-SAYS-NO" in report["reason"]
        assert (tree / "src" / "f.py").read_text() == "F = 1\n"
        assert run_cli("plan", plan_dir)[1]["action"] == "land"     # run state intact
        return
    assert report["status"] == "skipped" and report["left_uncommitted"] == ["stray.txt"]
    (tree / "stray.txt").unlink()
    assert run_cli("land", plan_dir)[1].get("kind") != "plan-worktree-dirty"
