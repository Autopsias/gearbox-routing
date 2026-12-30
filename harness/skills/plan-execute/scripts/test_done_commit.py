"""A DONE session's declared files are committed on the plan branch, so `land` can merge them.

Run: pytest skills/plan-execute/scripts/test_done_commit.py -q
Real `run.py`, real git repo and plan worktree (`_land_fixture`).
"""
import json
from pathlib import Path

import pytest

from _land_fixture import build_repo, run_cli
from test_land_repair import _close
import plan_scope as ps
import auto_hygiene as ah
import done_commit as dc
import plan_ship as pship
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


def test_an_owner_session_is_left_for_the_owner(tmp_path):
    fx = build_repo(tmp_path, built=True, v8=True)          # s01's item touches src/f.py
    plan_dir = fx["plans"]["plan-a"]
    manifest = json.loads((plan_dir / "manifest.json").read_text())
    manifest["sessions"][0]["post_session"] = {"git": "owner"}
    (plan_dir / "manifest.json").write_text(json.dumps(manifest))
    assert run_cli("begin", plan_dir, "--sessions", "s01")[0] == 0
    tree = Path(ps.plan_worktree(plan_dir))
    (tree / "src" / "f.py").write_text("F = 1\n")
    _close(plan_dir, "s01", "plan-a-i1")
    report = run_cli("verify-finalize", plan_dir, "--session", "s01")[1]["plan_commit"]
    assert (report["commits"], report["left_for_owner"]) == ([], ["src/f.py"]), report
    assert run_cli("ship-begin", plan_dir, "--session", "s01")[1]["action"] == "noop"

    # A later session's own commit step sweeps the tree: the owner's file stays out.
    (tree / "other.txt").write_text("x\n")
    assert pship.commit(tree, "later", plan_dir)["files"] == ["other.txt"]
    assert "src/f.py" in git(["status", "--porcelain"], tree)[1]


def test_auto_land_hygiene_does_not_commit_owner_files(tmp_path):
    fx = build_repo(tmp_path, built=True, v8=True)          # s01's item touches src/f.py
    plan_dir, root = fx["plans"]["plan-a"], fx["root"]
    manifest = json.loads((plan_dir / "manifest.json").read_text())
    manifest["sessions"][0]["post_session"] = {"git": "owner"}
    (plan_dir / "manifest.json").write_text(json.dumps(manifest))
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "f.py").write_text("F = 1\n")
    head = git(["rev-parse", "HEAD"], root)[1]
    res = ah.clean_worktree_for_auto_land(root, plan_dir, ["src/f.py"], root / ".git", session_id="s01")
    assert (res["status"], res["refused"]) == ("refused", ["src/f.py"]), res
    assert git(["rev-parse", "HEAD"], root)[1] == head and (root / "src" / "f.py").exists()


def test_a_tracked_file_in_an_ignored_folder_is_committed(tmp_path):
    git(["init", "-q"], tmp_path, check=True)
    for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("core.hooksPath", "/dev/null")):
        git(["config", k, v], tmp_path, check=True)
    (tmp_path / "models").mkdir()
    (tmp_path / "models/a.txt").write_text("one\n")
    (tmp_path / ".gitignore").write_text("models/\n")
    git(["add", "-f", "."], tmp_path, check=True)
    git(["commit", "-qm", "base"], tmp_path, check=True)
    (tmp_path / "models/a.txt").write_text("two\n")
    (tmp_path / "new.txt").write_text("new\n")
    sha, why = dc._commit(tmp_path, ["models/a.txt", "new.txt"], {"models/a.txt": "M", "new.txt": "?"}, "work")
    assert sha, why
    assert git(["show", "--format=", "--name-only", "HEAD"], tmp_path)[1].split() == ["models/a.txt", "new.txt"]
