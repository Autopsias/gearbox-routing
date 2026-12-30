"""A plan record holds files, never links: a followed link publishes the text of a file outside the plan."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plan_ship as pship  # noqa: E402
import test_plan_ship as tps  # noqa: E402
from worktree import WorktreeError, git  # noqa: E402

iso = tps.iso     # the fixture: a repo with the plan already isolated


@pytest.mark.parametrize("target", ["outside.txt", "PLAN.html", "outside-folder"])
def test_a_link_in_the_plan_record_is_refused_and_nothing_is_copied(iso, tmp_path, target):
    """`copytree` followed links: the text of a file outside the plan went into the pushed commit."""
    plan_dir, tree = iso["plan_dir"], iso["tree"]
    (tmp_path / "outside.txt").write_text("private text\n")
    (tmp_path / "outside-folder").mkdir()
    ev = plan_dir / "_evidence" / "s01"
    ev.mkdir(parents=True)
    (ev / "log.txt").symlink_to(plan_dir / target if target == "PLAN.html" else tmp_path / target)
    before = git(["rev-parse", "HEAD"], tree, check=True)[1]
    with pytest.raises(WorktreeError, match=r"holds 1 link.*_evidence/s01/log\.txt"):
        pship.record_plan(tree, plan_dir)
    assert git(["rev-parse", "HEAD"], tree, check=True)[1] == before
    assert git(["status", "--porcelain"], tree, check=True)[1] == ""
    (ev / "log.txt").unlink()
    (ev / "log.txt").write_text("a copy\n")
    assert pship.record_plan(tree, plan_dir)["status"] == "recorded"


def test_an_ignored_or_runtime_link_is_dropped_and_its_target_stays(iso, tmp_path):
    plan_dir, tree = iso["plan_dir"], iso["tree"]
    outside = tmp_path / "outside.txt"
    outside.write_text("private text\n")
    tps._touch(tree, ".gitignore", "*.cache\n")
    git(["add", ".gitignore"], tree, check=True)
    git(["commit", "-qm", "ignore"], tree, check=True)
    (plan_dir / "note.txt").write_text("kept\n")
    (plan_dir / "a.cache").symlink_to(plan_dir / "note.txt")
    (plan_dir / "b.cache").symlink_to(outside)
    (plan_dir / "_worktrees" / "s01").mkdir(parents=True)
    (plan_dir / "_worktrees" / "s01" / "venv").symlink_to(tmp_path)
    res = pship.record_plan(tree, plan_dir)
    assert res["status"] == "recorded"
    assert [Path(p).name for p in res["dropped_ignored"]] == ["a.cache", "b.cache"]
    recorded = tree / plan_dir.relative_to(iso["root"])
    assert (recorded / "note.txt").read_text() == "kept\n" and outside.read_text() == "private text\n"
    assert not [p for p in recorded.rglob("*") if p.is_symlink()] and not (recorded / "_worktrees").exists()
