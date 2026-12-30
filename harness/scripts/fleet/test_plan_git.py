"""plan_git: a planted repo where the answer is known in each direction."""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import plan_git  # noqa: E402

SLUG = "harbor-canary-2026-08-11"


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


def test_counts_unmerged_then_merged_then_branch_gone(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "commit", "-q", "--allow-empty", "-m", "base")
    git(root, "checkout", "-q", "-b", "plan/" + SLUG)
    for n in (1, 2):
        git(root, "commit", "-q", "--allow-empty", "-m", "feat(%s): s0%d session work" % (SLUG, n))
    git(root, "checkout", "-q", "main")
    plan_dir = root / "_plans" / SLUG
    plan_dir.mkdir(parents=True)
    (plan_dir / "_plan_worktree.json").write_text(json.dumps(
        {"repo_root": str(root), "branch": "plan/" + SLUG, "default_branch": "main"}))
    assert plan_git.landed_facts(plan_dir) == {               # KNOWN POSITIVE: work is missing
        "commits_not_on_default": 2, "commits_naming_plan_on_default": 0}
    git(root, "merge", "-q", "--no-ff", "plan/" + SLUG, "-m", "Merge plan")
    assert plan_git.landed_facts(plan_dir) == {
        "commits_not_on_default": 0, "commits_naming_plan_on_default": 2}
    git(root, "branch", "-q", "-D", "plan/" + SLUG)
    assert plan_git.landed_facts(plan_dir) == {               # None is "cannot tell", never 0
        "commits_not_on_default": None, "commits_naming_plan_on_default": 2}


def test_unreadable_state_answers_none(tmp_path):
    (tmp_path / "_plan_worktree.json").write_text("not json")
    assert plan_git.landed_facts(tmp_path) == {
        "commits_not_on_default": None, "commits_naming_plan_on_default": None}
