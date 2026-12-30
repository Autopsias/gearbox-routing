"""worktree_report: one real temp repo, one worktree per case, verdicts checked."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402
import worktree_facts as wf  # noqa: E402
import worktree_report as wr  # noqa: E402


def fake_orca(tmp_path, monkeypatch, **answers):
    """An `orca` command that answers `<kind> list` with `answers[kind]`: folders, or a raw text."""
    for kind in ("terminal", "agent"):
        rows = answers.get(kind, [])
        text = rows if isinstance(rows, str) else json.dumps(
            {"ok": True, "result": {kind + "s": [{"worktreeId": f"repo-id::{p}"} for p in rows], "truncated": False}})
        (tmp_path / f"orca-{kind}.json").write_text(text)
    tool = tmp_path / "orca"
    tool.write_text(f'#!/bin/sh\nexec cat "{tmp_path}/orca-$1.json"\n')
    tool.chmod(0o755)
    monkeypatch.setattr(wf, "ORCA", str(tool))


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    """Never the real archive, never the real follow-up ledger, never the owner's real tabs."""
    fake_orca(tmp_path, monkeypatch)
    monkeypatch.setenv("WORKTREE_ARCHIVE", str(tmp_path / "archive"))
    monkeypatch.setenv("FOLLOWUP_LEDGER", str(tmp_path / "ledger.json"))
    monkeypatch.setattr(wr, "ASK_WEEKDAY", time.localtime().tm_wday)  # tests ask on any day


def git(cwd, *args):
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=t",
                    "-c", "user.email=t@t", "-C", str(cwd), *args],
                   check=True, capture_output=True)


def age(path, days=30):
    """Set every file and dir under `path` to `days` old."""
    t = time.time() - days * 86400
    for dirpath, dirs, files in os.walk(path):
        for name in files + dirs:
            os.utime(os.path.join(dirpath, name), (t, t), follow_symlinks=False)


def add_wt(repo, name, extra=None, base=None, days=30):
    path = (base or repo.parent) / name
    git(repo, "worktree", "add", "-q", "--detach", str(path), "HEAD")
    if extra:
        extra(path)
    age(path, days)
    return str(path.resolve())


def rebased(repo):
    """A worktree commit whose patch reached origin as a DIFFERENT commit (a rebase merge)."""
    def make(p):
        (p / "b.txt").write_text("b\n")
        git(p, "add", "b.txt")
        git(p, "commit", "-q", "-m", "feature")
        git(repo, "cherry-pick", _head(p))
        git(repo, "push", "-q", "origin", "HEAD")
    return make


def _head(p):
    return subprocess.run(["git", "-C", str(p), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()


def build(tmp_path):
    remote, repo = tmp_path / "remote.git", tmp_path / "root" / "repo"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(repo))
    (repo / ".gitignore").write_text("__pycache__/\n*.mp4\n")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "push", "-q", "origin", "HEAD")
    notice = repo / "_plans" / "plan-landed"
    notice.mkdir(parents=True)
    (notice / "LAND_NOTICE.txt").write_text("LANDED. abc is now on origin/main.\n")
    (repo / "_plans" / "plan-parked").mkdir()
    (repo / "_plans" / "plan-parked" / "LAND_NOTICE.txt").write_text("LAND PARKED - no.\n")

    def cache(p):
        (p / "__pycache__").mkdir()
        (p / "__pycache__" / "x.pyc").write_text("x")

    wts = {
        "safe": add_wt(repo, "wt-safe", cache),
        "uncommitted": add_wt(repo, "wt-dirty", lambda p: (p / "new.txt").write_text("n")),
        "unpushed": add_wt(repo, "wt-unpushed", lambda p: (
            (p / "a.txt").write_text("b\n"), git(p, "commit", "-q", "-am", "local"))),
        "landed": add_wt(repo, "wt-landed"),
        "parked": add_wt(repo, "wt-parked"),
        "mp4": add_wt(repo, "wt-mp4", lambda p: (p / "intro.mp4").write_text("v")),
        "venv": add_wt(repo, "wt-venv", lambda p: ((p / ".venv").mkdir(),
                                                  (p / ".venv" / "pyvenv.cfg").write_text("x"))),
        "merged-recent": add_wt(repo, "wt-merged-recent", days=5),
        "fresh": repo.parent / "wt-fresh",
    }
    wts["rebased"] = add_wt(repo, "wt-rebased", rebased(repo))
    git(repo, "worktree", "add", "-q", "--detach", str(wts["fresh"]), "HEAD")
    wts["fresh"] = str(wts["fresh"].resolve())
    git(repo, "worktree", "lock", "--reason", "plan-landed started_at=x", wts["landed"])
    git(repo, "worktree", "lock", "--reason", "plan-parked started_at=x", wts["parked"])
    app = repo / ".claude" / "worktrees" / "brave-curie-a1b2c3"
    app.parent.mkdir(parents=True)
    return repo, wts, add_wt(repo, app.name, base=app.parent)


def test_verdicts(tmp_path):
    repo, wts, app = build(tmp_path)
    rows = {r["path"]: r for r in wr.scan([str(tmp_path / "root")])[0]}
    assert rows[app]["verdict"] == "SAFE", "an app-made worktree is checked like any other"
    verdict = {k: rows[p]["verdict"] for k, p in wts.items()}
    # venv: an untracked rebuildable folder is not "uncommitted"; merged-recent: merged work
    # needs 2 quiet days, not 14; rebased: its patch is on origin under another hash; mp4: the
    # ignored file of merged work is saved before the removal, so it no longer blocks.
    assert verdict == {"safe": "SAFE", "landed": "SAFE", "uncommitted": "KEEP",
                       "unpushed": "KEEP", "parked": "KEEP", "mp4": "SAFE", "fresh": "KEEP",
                       "venv": "SAFE", "merged-recent": "SAFE", "rebased": "SAFE"}
    assert rows[wts["uncommitted"]]["reason"] == "uncommitted changes"
    assert rows[wts["unpushed"]]["reason"] == "commits not pushed"
    assert rows[wts["parked"]]["reason"].startswith("plan lock not landed")
    assert rows[wts["fresh"]]["reason"].startswith("a file changed")
    assert all(os.path.isdir(p) for p in wts.values()), "the report must delete nothing"


def test_main_writes_report_and_is_daily(tmp_path):
    build(tmp_path)
    out = tmp_path / "logs"
    args = ["--root", str(tmp_path / "root"), "--out-dir", str(out)]
    assert wr.main(args) == 0
    (report,) = out.glob("worktree-report-*.txt")
    text = report.read_text()
    assert "SAFE: 7 worktrees" in text and "nothing was deleted" in text
    report.unlink()
    (out / "worktree-report-2000-01-01.txt").write_text("recent")
    assert wr.main(args) == 0
    assert sorted(p.name for p in out.iterdir()) == ["worktree-report-2000-01-01.txt"], \
        "a report under a day old must stop the run"
    old = time.time() - 24 * 3600
    os.utime(out / "worktree-report-2000-01-01.txt", (old, old))
    assert wr.due(str(out), time.time()), "a report from yesterday must not stop the run"


def test_apply_removes_only_safe_rows_and_merged_branches(tmp_path, capsys):
    repo, wts, app = build(tmp_path)
    git(repo, "branch", "old-feature")  # merged, no worktree: deleted
    git(repo, "checkout", "-q", "-b", "wip")
    (repo / "c.txt").write_text("c\n")
    git(repo, "add", "c.txt")
    git(repo, "commit", "-q", "-m", "wip")  # not on origin: kept
    git(repo, "checkout", "-q", "-")
    out = tmp_path / "logs"
    assert wr.main(["--repo", str(repo), "--apply", "--out-dir", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "nothing was deleted" not in printed and "APPLY RUN" in printed
    gone = {"safe", "landed", "venv", "merged-recent", "rebased", "mp4"}
    for k, p in wts.items():
        assert os.path.isdir(p) == (k not in gone), k
    assert not os.path.isdir(app)
    branches = subprocess.run(["git", "-C", str(repo), "branch", "--format=%(refname:short)"],
                              capture_output=True, text=True).stdout.split()
    assert "old-feature" not in branches and "wip" in branches
    (rec,) = out.glob("worktree-apply-*.txt")
    assert "branch old-feature" in rec.read_text() and f"worktree {wts['landed']}" in rec.read_text()
    assert not list(out.glob("worktree-report-*.txt")), "--repo writes no weekly report"


def test_park_needs_one_named_repo(tmp_path):
    with pytest.raises(SystemExit):
        wr.main(["--park", "--root", str(tmp_path)])


def test_plist_is_low_priority_and_runs_the_report():
    import agent_janitor as aj
    path = Path(aj.LAUNCHD_SRC_DIR) / f"{aj.LAUNCHD_LABELS['worktrees']}.plist"
    assert subprocess.run(["plutil", "-lint", str(path)], capture_output=True).returncode == 0
    text = path.read_text()
    for needle in ("__HOME__/.claude/scripts/worktree_report.py", "<key>LowPriorityIO</key>",
                   "<key>Nice</key>", "<string>Background</string>", "<integer>21600</integer>"):
        assert needle in text
    assert "<string>--apply</string>" in text and "--force" not in text and "--park" not in text


def test_repo_without_origin_uses_its_local_trunk(tmp_path):
    """No origin remote: merged into local master = SAFE; a commit not in master = KEEP."""
    repo = tmp_path / "root" / "solo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "master")
    git(repo, "remote", "add", "other", "https://example.invalid/x.git")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")

    def commit(text):
        def make(p):
            (p / "f.txt").write_text(text)
            git(p, "add", "f.txt")
            git(p, "commit", "-q", "-m", text)
        return make

    merged_wt = add_wt(repo, "wt-merged", commit("merged\n"))
    git(repo, "cherry-pick", _head(Path(merged_wt)))  # merged into master by patch
    open_wt = add_wt(repo, "wt-open", commit("open\n"))
    git(repo, "update-ref", "refs/heads/done", _head(repo))  # merged branch, no worktree
    assert wr.default_ref(str(repo)) == "master"
    rows, branches = wr.scan([], repos=[str(repo)])
    by = {r["path"]: r for r in rows}
    assert by[merged_wt]["verdict"] == "SAFE"
    assert by[open_wt]["reason"] == "commits not pushed"
    assert branches[str(repo)] == ["done"], "master itself is never listed"


def test_repo_mode_lists_every_reason(tmp_path):
    """--repo mode shows all blockers; the weekly scan keeps only the first."""
    repo, _, _ = build(tmp_path)
    two = add_wt(repo, "wt-two", lambda p: ((p / "a.txt").write_text("z\n"),
                                             git(p, "commit", "-q", "-am", "local"),
                                             (p / "new.txt").write_text("n")))
    every = {r["path"]: r for r in wr.scan([], repos=[str(repo)], every=True)[0]}
    first = {r["path"]: r for r in wr.scan([], repos=[str(repo)])[0]}
    assert every[two]["reason"] == "uncommitted changes; commits not pushed"
    assert first[two]["reason"] == "uncommitted changes"


def test_scan_prints_one_progress_line_per_worktree(tmp_path, capsys):
    """2026-12-20: a 51-minute run printed nothing until its end."""
    repo, _, _ = build(tmp_path)
    rows, _ = wr.scan([], repos=[str(repo)])
    got = capsys.readouterr()
    lines = got.err.splitlines()
    assert len(lines) == len(rows) > 1 and lines[0].startswith(f"[1/{len(rows)}] ")
    assert got.out == "", "progress must not mix into the report on stdout"
