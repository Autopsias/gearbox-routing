"""collect_vision.py against a real temporary git repo; gh (the network edge) is stubbed."""

import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import collect_vision as cv  # noqa: E402
import snapshot  # noqa: E402


def ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


@pytest.fixture
def make_repo(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOLDS", str(tmp_path / "holds.ndjson"))  # never the real ledger
    monkeypatch.setattr(snapshot, "PREVIOUS_PATH", tmp_path / "no-previous.json")

    def make(files, name="gearbox"):
        root = tmp_path / name
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
        for rel, text in files.items():
            (root / rel).write_text(text)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "x"], check=True)
        # The collector reads origin's default branch, never the working tree.
        subprocess.run(git + ["update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
        subprocess.run(git + ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"],
                       check=True)
        return {"name": name, "path": str(root)}
    return make


def strategy(approved):
    return f"# x Strategy\n\n## Vision\n\n<!-- vision: author-approved {approved} -->\n\nIt exists so that...\n"


def prs(monkeypatch, count):
    monkeypatch.setattr(cv, "merged_since", lambda path, ref, since: count)


def test_an_old_vision_is_one_act_alert_that_the_schema_takes(make_repo, monkeypatch):
    prs(monkeypatch, 0)
    repo = make_repo({"STRATEGY.md": strategy(ago(31))})
    snap = snapshot.build({"repos": [repo]}, collectors=("collect_vision",))
    assert snap["collector_failures"] == []
    [a] = [a for a in snap["alerts"] if a["source"] == "vision"]
    assert a["severity"] == "act" and a["repo"] == "gearbox"
    assert f"approved {ago(31)}" in a["text"] and "STRATEGY.md" in a["text"]
    assert a["fix_command"].endswith("'/spec-builder update the vision'")


@pytest.mark.parametrize("age,count,behind", [
    (30, 0, False),      # the day limit itself is not over it
    (31, 0, True),
    (5, cv.MAX_PRS, False),
    (5, cv.MAX_PRS + 1, True),
    (5, None, False),    # git could not answer: judged on the age alone
    (31, None, True),
])
def test_the_limits(make_repo, monkeypatch, age, count, behind):
    prs(monkeypatch, count)
    repo = make_repo({"STRATEGY.md": strategy(ago(age))})
    assert bool(cv.collect({"repos": [repo]})["alerts"]) is behind


def test_the_alert_text_does_not_change_with_the_count(make_repo, monkeypatch):
    """A count in the text would give the same alert a new identity each day."""
    repo = make_repo({"STRATEGY.md": strategy(ago(40))})
    prs(monkeypatch, 21)
    first = cv.collect({"repos": [repo]})["alerts"]
    prs(monkeypatch, 90)
    assert cv.collect({"repos": [repo]})["alerts"] == first


def test_vision_md_wins_and_frontmatter_updated_dates_it(make_repo, monkeypatch):
    prs(monkeypatch, 0)
    repo = make_repo({"VISION.md": f"---\nupdated: {ago(45)}\n---\n# Vision\n",
                      "STRATEGY.md": strategy(ago(1))})
    [a] = cv.collect({"repos": [repo]})["alerts"]
    assert "VISION.md" in a["text"] and ago(45) in a["text"]


def test_no_marker_falls_back_to_the_last_commit(make_repo, monkeypatch):
    prs(monkeypatch, 0)
    repo = make_repo({"STRATEGY.md": "# x\n\n## Vision\n\nIt exists so that...\n"})
    assert cv.approved_on(Path(repo["path"]), "origin/main", "STRATEGY.md", "") == date.today().isoformat()
    assert cv.collect({"repos": [repo]}) == {"alerts": []}


def test_no_vision_is_one_warn_alert_naming_each_project(make_repo, tmp_path, monkeypatch):
    prs(monkeypatch, 99)
    plain = make_repo({"STRATEGY.md": "# x Strategy\n\n## Goals\n"}, name="plain")
    bare = make_repo({}, name="bare")
    gone = {"name": "gone", "path": str(tmp_path / "nope")}
    [a] = cv.collect({"repos": [plain, bare, gone]})["alerts"]
    assert a["severity"] == "warn" and "No vision yet in: plain, bare." in a["text"]
    assert a["fix_command"].count("/spec-builder write the vision") == 2


def test_a_project_on_the_off_list_is_left_out(make_repo, tmp_path, monkeypatch):
    prs(monkeypatch, 0)
    off = tmp_path / "vision-off.txt"
    monkeypatch.setattr(cv, "OFF_FILE", off)
    plain = make_repo({}, name="plain")
    old = make_repo({"STRATEGY.md": strategy(ago(40))}, name="old")
    assert len(cv.collect({"repos": [plain, old]})["alerts"]) == 2  # the known positive
    off.write_text(f"{plain['path']}\n{old['path']}\n")
    assert cv.collect({"repos": [plain, old]}) == {"alerts": []}


def test_merged_pull_requests_are_counted_from_local_git(make_repo, monkeypatch):
    """No stub: squash subjects "(#N)" and merge commits count; a direct push does not."""
    monkeypatch.setattr(cv, "MAX_PRS", 3)  # the rule, not the owner's number, is under test
    repo = make_repo({"STRATEGY.md": strategy(ago(3))})
    root = repo["path"]
    git = ["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
           "--allow-empty", "-m"]
    for n in range(cv.MAX_PRS):
        subprocess.run(git + [f"feat: thing (#{n})"], check=True)
    subprocess.run(git + ["harvest: 4 live-state"], check=True)
    subprocess.run(["git", "-C", root, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
    assert cv.merged_since(Path(root), "origin/main", ago(3)) == cv.MAX_PRS
    assert cv.status(root) is None
    subprocess.run(git + ["Merge pull request #99 from x/y"], check=True)
    subprocess.run(["git", "-C", root, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
    assert cv.status(root) == ("behind", "STRATEGY.md", ago(3))


def test_a_repo_with_no_remote_reads_its_own_head(tmp_path):
    """example-notes has no origin; its vision must still be found."""
    root = tmp_path / "local"
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    (root / "VISION.md").write_text("# Vision\n")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit",
                    "-q", "-m", "x"], check=True)
    assert cv.status(root) is None


def test_collector_is_registered():
    assert "collect_vision" in snapshot.COLLECTORS
