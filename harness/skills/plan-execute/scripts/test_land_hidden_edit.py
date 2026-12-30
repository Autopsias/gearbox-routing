"""A gate reads the file on disk and the push takes the committed one: an edit that git hides parks the land."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import land_route as lrt  # noqa: E402
import land_state as lst  # noqa: E402
import test_auto_land_wiring as wiring  # noqa: E402
import test_land_pr as tp  # noqa: E402
from worktree import git  # noqa: E402


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_a_hidden_edit_parks_the_land_and_nothing_is_merged(tmp_path, monkeypatch, flag):
    monkeypatch.delenv(lrt.ENV, raising=False)       # the PR lane: its gates run in the plan's own worktree
    _, iso, edge = tp.make(tmp_path, monkeypatch, gates={"marker-gate": tp.gate("grep -q good src/feature.py")})
    tree = iso["tree"]
    tp.fix.work(tree, "src/feature.py", "bad\n")
    git(["update-index", flag, "src/feature.py"], tree, check=True)
    (tree / "src/feature.py").write_text("good\n")
    assert lst.porcelain(tree).strip() == ""                     # git status shows nothing
    out = wiring._land_auto(iso)
    assert (out["action"], out["kind"]) == ("land-parked", "hidden-edit") and "src/feature.py" in out["brief"], out
    assert edge.merged is None


def test_hidden_names_only_flagged_files(tmp_path, tmp_path_factory):
    git(["init", "-q"], tmp_path, check=True)
    for name in ("a.txt", "b c.txt"):
        (tmp_path / name).write_text("x\n")
    git(["add", "-A"], tmp_path, check=True)
    assert lst.hidden(tmp_path) == []
    git(["update-index", "--skip-worktree", "b c.txt"], tmp_path, check=True)
    assert lst.hidden(tmp_path) == ["b c.txt"]
    assert "git ls-files failed" in lst.hidden(tmp_path_factory.mktemp("no-git"))[0]          # no answer is not "nothing hidden"
