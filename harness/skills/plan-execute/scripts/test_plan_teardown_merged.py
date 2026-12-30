"""Closing a plan whose work is already on the default branch removes its worktree and local
branch, and saves the ignored files first (owner decision C1). Unmerged work and
uncommitted files stay exactly as before: see test_plan_teardown.py."""
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land_state as lst  # noqa: E402
import plan_teardown as pt  # noqa: E402
import plan_worktree as pwt  # noqa: E402
from _land_fixture import build_repo, isolate, run_cli, work  # noqa: E402
from worktree import git  # noqa: E402


@pytest.fixture
def iso(tmp_path):
    fx = build_repo(tmp_path)
    iso = isolate(fx, "plan-a")
    exclude = Path(fx["root"]) / git(["rev-parse", "--git-path", "info/exclude"], fx["root"], check=True)[1].strip()
    exclude.parent.mkdir(exist_ok=True)
    with open(exclude, "a", encoding="utf-8") as fh:
        fh.write("memory/\n")
    iso.update(root=fx["root"], sha=work(iso["tree"], "src/f.py", "F = 1\n"))
    (iso["tree"] / "memory").mkdir()
    (iso["tree"] / "memory" / "handoff.md").write_text("notes\n")
    return iso


def _merge(iso):
    git(["push", "-q", "origin", f"{iso['sha']}:refs/heads/main"], iso["root"], check=True)
    git(["fetch", "-q", "origin"], iso["root"], check=True)


def _branch_there(iso):
    return git(["rev-parse", "--verify", "--quiet", iso["branch"]], iso["root"])[0] == 0


def _archive():
    return Path(os.environ["WORKTREE_ARCHIVE"])


def test_retire_closes_a_hand_merged_plan_completely(iso):
    _merge(iso)
    rc, out = run_cli("retire-plan", iso["plan_dir"], "--reason", "merged by hand")
    assert (rc, out["status"], out["branch_local"]) == (0, "removed", "deleted"), out
    assert not iso["tree"].is_dir() and not _branch_there(iso)
    assert (Path(out["saved"]) / "files/memory/handoff.md").read_text() == "notes\n"
    assert Path(out["saved"]).is_relative_to(_archive())


def test_retire_keeps_unmerged_work_and_saves_nothing(iso):
    rc, out = run_cli("retire-plan", iso["plan_dir"], "--reason", "dropped")
    assert (rc, out["status"], out["branch_local"]) == (1, "preserved", "kept"), out
    assert iso["tree"].is_dir() and _branch_there(iso) and not _archive().exists()


def test_retire_keeps_a_merged_tree_with_uncommitted_work(iso):
    _merge(iso)
    (iso["tree"] / "stray.txt").write_text("in-flight\n")
    rc, out = run_cli("retire-plan", iso["plan_dir"])
    assert (rc, out["status"]) == (1, "preserved"), out
    assert (iso["tree"] / "stray.txt").is_file() and _branch_there(iso) and not _archive().exists()


def test_a_file_that_can_be_a_secret_keeps_the_tree(iso):
    _merge(iso)
    (iso["tree"] / "memory" / "server.pem").write_text("k\n")
    rc, out = run_cli("retire-plan", iso["plan_dir"])
    assert (rc, out["status"]) == (1, "preserved"), out
    assert iso["tree"].is_dir() and _branch_there(iso) and not _archive().exists()


def test_land_cleanup_saves_ignored_files_too(iso):
    ctx = lst.context(iso["plan_dir"])
    cleanup = pt.teardown_plan_tree(iso["plan_dir"], ctx, {"landed_sha": iso["sha"]})
    assert (cleanup["worktree"], cleanup["branch_local"]) == ("removed", "deleted"), cleanup
    assert (Path(cleanup["saved"]) / "files/memory/handoff.md").is_file()


def test_a_squash_merge_by_hand_closes_completely(iso):
    work(iso["tree"], "src/g.py", "G = 1\n")
    git(["checkout", "-q", "--detach", "origin/main"], iso["root"], check=True)
    git(["merge", "-q", "--squash", iso["branch"]], iso["root"], check=True)
    git(["commit", "-q", "--no-verify", "-m", "squashed"], iso["root"], check=True)
    git(["push", "-q", "--no-verify", "origin", "HEAD:refs/heads/main"], iso["root"], check=True)
    git(["fetch", "-q", "origin"], iso["root"], check=True)
    rc, out = run_cli("retire-plan", iso["plan_dir"], "--reason", "squashed by hand")
    assert (rc, out["status"], out["branch_local"]) == (0, "removed", "deleted"), out


def test_a_plan_started_again_after_retire_is_open(iso):
    run_cli("retire-plan", iso["plan_dir"], "--reason", "paused")
    assert pwt.load_state(iso["plan_dir"])["retired"]
    pwt.ensure_plan_worktree(iso["plan_dir"], project_root=iso["root"])
    assert "retired" not in pwt.load_state(iso["plan_dir"])
