"""A merged plan leaves the main checkout clean (AM-01): no stray lock files, no plan record
or index row left uncommitted, and nothing of another plan's touched. Real git against a local
bare origin; only `gh` is faked (test_land_pr_repair.GitHub)."""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import finish_record  # noqa: E402
import land_pr  # noqa: E402
import land_pr_repair as lpr  # noqa: E402
import plan_record  # noqa: E402
import test_land_pr_repair as tr  # noqa: E402
from worktree import git  # noqa: E402

REPO = SCRIPTS.parents[2]
ROWS = "- **[Other](_plans/other/PLAN.html)** · 2 sessions · created 1\n"
PLAN_ROW = "- **[Plan A](_plans/plan-a/PLAN.html)** · 1 sessions · 1 items · created 2026-12-09\n"
LOCAL_FILES = ("run_state.json.lock", "_auto_clock.json.lock", "_auto_clock.json", ".land-run.lock")


def commit_main(root, files, msg):
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    git(["rm", "-q", "--cached", "--ignore-unmatch", "_plans/plan-a/run.ndjson"], root, check=True)  # ignored in real repos
    git(["add", "-A"], root, check=True)
    git(["add", "-f", "--ignore-errors", *files], root, check=True)          # tracked although ignored, as on main
    git(["commit", "-q", "-m", msg], root, check=True)
    git(["push", "-q", "origin", "main"], root, check=True)


def status(root):
    """`git status` with the repository's real .gitignore rules applied."""
    git(["config", "core.excludesFile", str(REPO / ".gitignore")], root, check=True)
    return git(["status", "--porcelain", "-uall"], root, check=True)[1].splitlines()


def merged_checkout(tmp_path, monkeypatch):
    """The main checkout after a plan merged, holding what a real run leaves in it."""
    fx, iso, edge = tr.make(tmp_path, monkeypatch)
    root, plan_dir = Path(fx["root"]), iso["plan_dir"]
    commit_main(root, {"_plans_index.md": "# Plans\n\n" + ROWS, "_plans/other/PLAN.html": "page\n",
                       "_plans/plan-a/LAND_NOTICE.txt": "old notice\n",
                       ".gitignore": (REPO / ".gitignore").read_text()}, "other plan + tracked notice")
    (root / "_plans_index.md").write_text("# Plans\n\n" + ROWS.replace("2 sessions", "3 sessions") + PLAN_ROW)  # rebuild + --register-in
    (root / "_plans/other/notes.md").write_text("another plan's note\n")               # untracked, not ours
    for name in LOCAL_FILES:
        (plan_dir / name).write_text("{}\n")
    (plan_dir / "kept.md").write_text("x\n")
    assert land_pr.land_pr(plan_dir, auto=False)["action"] == "pr-ready"
    side = tmp_path / "person"
    git(["clone", "-q", str(fx["origin"]), str(side)], tmp_path, check=True)
    git(["-c", "user.name=p", "-c", "user.email=p@x", "merge", "-q", "--no-ff", "-m", "merge pr",
         f"origin/{iso['branch']}"], side, check=True)
    git(["push", "-q", "origin", "main"], side, check=True)
    edge.merged = git(["rev-parse", "HEAD"], side, check=True)[1]
    out = lpr.reconcile_merged_pr(plan_dir)
    assert out["action"] == "landed" and out["checkout"]["status"] == "fast-forwarded", out
    return root, plan_dir


def test_a_merged_plan_leaves_nothing_of_its_own_in_git_status(tmp_path, monkeypatch):
    root, plan_dir = merged_checkout(tmp_path, monkeypatch)
    lines = status(root)
    print("\n".join(lines))
    assert [ln for ln in lines if "_plans/plan-a" in ln] == []        # incl. the tracked LAND_NOTICE.txt
    assert (plan_dir / "LAND_NOTICE.txt").read_text() == "old notice\n"  # a tracked file is never removed
    assert "?? _plans/other/notes.md" in lines                         # another plan's file is left as it was
    diff = git(["diff", "HEAD", "--", "_plans_index.md"], root, check=True)[1]
    changed = [ln for ln in diff.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
    assert len(changed) == 2 and "3 sessions" in changed[1], changed
    assert "[Plan A]" in git(["show", "HEAD:_plans_index.md"], root, check=True)[1], "our row is in the merged commit; the other plan's edit stays"


def test_every_runtime_local_path_is_git_ignored(tmp_path):
    names = [*plan_record.RUNTIME_LOCAL, "_auto_clock.json"]
    paths = [f"_plans/some-plan/{n}x" if n.endswith("/") else f"_plans/some-plan/{n}" for n in names]
    git(["init", "-q", str(tmp_path)], tmp_path, check=True)
    res = subprocess.run(["git", "-c", f"core.excludesFile={REPO / '.gitignore'}", "check-ignore", "--no-index",
                          *paths], cwd=tmp_path, capture_output=True, text=True)
    assert res.returncode in (0, 1), res.stderr  # 1 = nothing ignored; the compare below reports that
    assert sorted(res.stdout.split()) == sorted(paths)


@pytest.mark.parametrize("rules", ["gearbox", "plan-builder"])
def test_every_lock_a_run_leaves_is_git_ignored(tmp_path, rules):
    text = ((REPO / ".gitignore").read_text() if rules == "gearbox"
            else "\n".join(finish_record._build_plan().GITIGNORE_LINES))
    (tmp_path / ".gitignore").write_text(text + "\n")
    git(["init", "-q", str(tmp_path)], tmp_path, check=True)
    locks = [f"_plans/some-plan/{n}" for n in (
        "._plan_defaults.json.lock", "_decisions.lock", "_verify_state/s01.accepted.json.lock")]
    kept = ["_plans/some-plan/_plan_defaults.json", "_plans/some-plan/_verify_state/s01.accepted.json"]
    out = git(["check-ignore", "--no-index", *locks, *kept], tmp_path)[1]
    assert sorted(out.split()) == sorted(locks)
