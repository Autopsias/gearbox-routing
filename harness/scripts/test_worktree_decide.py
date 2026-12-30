"""worktree_report --repo: the facts for what no rule can settle (unmerged work, ended plans, releases)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402
import worktree_facts as wf  # noqa: E402
import worktree_report as wr  # noqa: E402
from test_worktree_cleanup import branches, commit, git_days_ago, on_branch, out_of, weekly  # noqa: E402
from test_worktree_loss import is_merged, push, put, repo  # noqa: E402,F401
from test_worktree_report import git, private_state  # noqa: E402,F401


@pytest.fixture
def report(repo, tmp_path, capsys):  # noqa: F811
    def run(*flags):
        assert wr.main(["--repo", str(repo), "--out-dir", str(tmp_path / "logs"), *flags]) == 0
        return capsys.readouterr().out
    return run


def branch(repo, name, *steps):  # noqa: F811
    git(repo, "checkout", "-q", "-b", name)
    for step in steps:
        step(repo)
    git(repo, "checkout", "-q", "-")


def row(text, name):
    (line,) = [ln for ln in text.splitlines() if ln.startswith("  ") and f"{name}: last commit" in ln]
    return line


def test_a_branch_says_how_much_of_it_is_still_new(repo, report):  # noqa: F811
    branch(repo, "old", commit("notes.md", "one\ntwo\n\nthree\n"), commit("own.md", "mine\n"))
    commit("notes.md", "zero\none\ntwo\n")(repo)  # the default branch took two of the lines, and moved on
    push(repo)
    line = row(report(), "old")
    assert "2 commits, adds 4 lines, 2 of them new" in line and "conflicts with origin/" in line
    assert "tag" not in line and "a remote branch holds it" not in line


def test_the_users_diff_settings_do_not_change_the_count(repo, report):  # noqa: F811
    branch(repo, "old", commit("ação.md", "one\n++ b/a.py\ntwo\n"))
    commit("ação.md", "one\n")(repo)
    push(repo)
    for key, value in (("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("color.ui", "always")):
        git(repo, "config", key, value)
    assert "adds 3 lines, 2 of them new" in row(report(), "old")


def test_a_tag_a_remote_branch_and_a_binary_file_are_named(repo, report):  # noqa: F811
    def picture(p):
        (p / "p.png").write_bytes(b"\0\1\2")
        git(p, "add", "p.png")
        git(p, "commit", "-q", "-m", "p")

    branch(repo, "release/1", picture, lambda p: git(p, "tag", "v1.0.0"))
    branch(repo, "shared", commit("s.md"), lambda p: git(p, "push", "-q", "origin", "shared"))
    text = report()
    assert "changes 1 binary files, tag v1.0.0 holds it" in row(text, "release/1")
    assert "a remote branch holds it" in row(text, "shared") and "conflicts" not in row(text, "shared")


def test_a_work_folder_is_listed_and_merged_work_is_not(repo, report):  # noqa: F811
    path = on_branch(repo, "wt", commit("w.md"))
    git(repo, "branch", "done")
    text = report()
    assert "adds 1 lines, 1 of them new" in row(text, path) and "UNMERGED WORK (1)" in text


def test_an_open_plan_with_merged_work_shows_its_last_event(repo, report):  # noqa: F811
    git(repo, "branch", "plan/p1")
    git(repo, "branch", "plan/p2")
    put(repo / "_plans/p1/run.ndjson", json.dumps({"ts": "2026-12-01T10:00:00", "event": "begin"}) + "\n"
        + json.dumps({"ts": "2026-12-15T18:32:02", "event": "plan_finish"}) + "\n")
    put(repo / "_plans/p2/LAND_NOTICE.txt", "LANDED\n")
    plans = report().split("OPEN PLANS WITH MERGED WORK")[1].split("NOT RELEASED")[0]
    assert "p1: last event 2026-12-15 plan_finish" in plans and "p2" not in plans


def test_unreleased_and_unpushed_work_is_counted(repo, report):  # noqa: F811
    assert "no release tag" in report()
    git(repo, "tag", "v1.2.0")
    commit("b.md")(repo)
    push(repo)
    git(repo, "tag", "archive/old")  # not a release
    commit("c.md")(repo)
    put(repo / "loose.md")
    put(repo / ".claude/skills/publish-release/SKILL.md")
    text = report()
    assert "1 commits on origin/" in text and "since release tag v1.2.0" in text
    assert "1 commits on local" in text and "2 uncommitted files in the main checkout" in text
    assert "release skill of this repo: publish-release" in text
    git(repo, "stash", "-u", "-q")
    assert "1 stashes" in report()


def test_the_section_deletes_nothing_and_stays_out_of_apply(repo, report):  # noqa: F811
    branch(repo, "old", commit("o.md"))
    before = branches(repo)
    assert "UNMERGED WORK (1)" in report() and branches(repo) == before
    assert "UNMERGED WORK" not in report("--apply") and "old" in branches(repo)


def test_no_answer_from_github_is_said_and_nothing_is_asked(repo, tmp_path, report, monkeypatch):  # noqa: F811
    for d in (0, 1):
        put(tmp_path / f"bin{d}/gh", f"#!/bin/sh\nexit {d}\n")
        (tmp_path / f"bin{d}/gh").chmod(0o755)
    git_days_ago(30, lambda: branch(repo, "old", commit("o.md")))
    # gh is asked only when a remote is on GitHub; the script puts Homebrew first in PATH
    git(repo, "remote", "add", "hub", "https://github.com/x/y.git")
    asked = []
    monkeypatch.setattr(wr, "ask_owner", lambda old, _: asked.append(old) or "asked")
    real = wf.subprocess.run
    for d in (1, 0):
        monkeypatch.setattr(wf.subprocess, "run", lambda cmd, *a, _d=d, **k: real(
            [str(tmp_path / f"bin{_d}/gh"), *cmd[1:]] if cmd[0] == "gh" else cmd, *a, **k))
        wf.PR_HEADS.clear()
        wf.NO_ANSWER.clear()
        text = weekly(tmp_path)
        assert ("GitHub gave no answer" in text) is bool(d) and ("old" in branches(repo)) is bool(d)
    assert not asked, "the old branch was saved and removed, so there is no question"
    assert "GitHub gave no answer" not in report()


def test_a_session_branch_inside_a_merged_pull_request_is_merged(repo, monkeypatch):  # noqa: F811
    branch(repo, "session", commit("s.md", "first\n"))
    branch(repo, "later", lambda p: git(p, "merge", "-q", "session"), commit("later.md"))
    branch(repo, "pr", lambda p: git(p, "merge", "-q", "session"), commit("s.md", "second\n"))
    commit("s.md", "second, then changed\n")(repo)  # the squash, and later work on the same line
    push(repo)
    assert not is_merged(repo, "session"), "without the pull request nothing proves it"
    wf.ADDS_NOTHING.clear()
    heads = {out_of(repo, "rev-parse", "pr"), "0" * 40}  # the second one was never fetched
    monkeypatch.setattr(wf, "pr_heads", lambda *_: heads)
    assert is_merged(repo, "session") and is_merged(repo, "pr")
    assert not is_merged(repo, "later"), "it has a commit that the pull request does not have"


def test_an_edit_in_a_merged_folder_is_listed_next_to_the_reason_that_hides_it(repo, report):  # noqa: F811
    """2026-12-26: two edits stayed out of the report, because "another worktree is inside it" replaced them."""
    path = on_branch(repo, "outer")
    put(repo / ".git/info/exclude", "in/\n")
    git(repo, "worktree", "add", "-q", "-b", "inner", str(Path(path) / "in/inner"))
    put(Path(path) / "decision.md", "the owner said yes\n")
    text = report()
    (line,) = [ln for ln in text.splitlines() if ln.startswith("KEEP") and ln.endswith(f"| {path}")]
    assert "uncommitted changes" in line and "another worktree is inside it" in line
    assert f"  {path}: merged, but not committed: decision.md" in text


def test_a_plan_whose_finish_is_recorded_is_closed(repo):  # noqa: F811
    end = {"event": "plan_finish", "mode": "apply", "action": "finished", "landed_sha": "a1"}
    for name, events, state in (("ended", [end], "closed"), ("again", [end, {"event": "dispatch_started"}], "open"),
                                ("trial", [{**end, "mode": "report"}], "open"), ("no-sha", [{**end, "landed_sha": None}], "open")):
        put(repo / "_plans" / name / "run.ndjson", "".join(json.dumps(e) + "\n" for e in events))
        assert wf.plan_state(str(repo), name) == state, name


def test_a_plan_that_ran_in_another_worktree_is_closed_by_the_record_there(repo):  # noqa: F811
    """2026-12-29: 5 finished plans stayed open, because main holds only the tracked files of a merged plan."""
    side = Path(on_branch(repo, "side"))
    end = {"event": "plan_finish", "mode": "apply", "action": "finished", "landed_sha": "a1"}
    for root in (repo, side):
        put(root / "_plans/p/_plan_worktree.json", "{}")
    assert wf.plan_state(str(repo), "p") == "open", "no run record anywhere"
    put(side / "_plans/p/run.ndjson", json.dumps({"event": "dispatch_started"}) + "\n")
    assert wf.plan_state(str(repo), "p") == "open"
    put(side / "_plans/p/run.ndjson", json.dumps(end) + "\n")
    assert wf.plan_state(str(repo), "p") == "closed"
    put(repo / "_plans/p/run.ndjson", json.dumps({"event": "dispatch_started"}) + "\n")
    assert wf.plan_state(str(repo), "p") == "open", "main's own run record wins"
