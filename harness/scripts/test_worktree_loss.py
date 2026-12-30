"""One test for each way the unattended clean-up could lose work (review of 2026-12-26)."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402
import worktree_archive as wa  # noqa: E402
import worktree_facts as wf  # noqa: E402
import worktree_report as wr  # noqa: E402
from test_worktree_cleanup import branches, commit, git_days_ago, on_branch, out_of, saved, weekly  # noqa: E402
from test_worktree_report import _head, add_wt, age, git, private_state  # noqa: E402,F401


@pytest.fixture
def repo(tmp_path):
    remote, repo = tmp_path / "remote.git", tmp_path / "root" / "repo"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(repo))
    commit(".gitignore", "logs/\nbuild/\n*.log\nmemory/\nclone/\n_plans/\n")(repo)
    commit("a.py", "def a():\n    if x:\n        b()\n    c()\n")(repo)
    git(repo, "push", "-q", "origin", "HEAD")
    return repo


def push(repo):
    git(repo, "push", "-q", "origin", "HEAD")


def put(path, text="only copy\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def is_merged(repo, ref):
    return wf.merged(str(repo), wf.default_ref(str(repo)), ref)


def park(repo, tmp_path, *names):
    return wr.main(["--repo", str(repo), "--out-dir", str(tmp_path / "logs"), "--park", *names])


def test_logs_and_build_folders_are_saved(repo, tmp_path):
    path = add_wt(repo, "wt", lambda p: (put(p / "evidence/logs/result.md"), put(p / "build/out.txt"), put(p / "run.log")))
    weekly(tmp_path)
    (folder,) = saved(tmp_path)
    assert not os.path.isdir(path)
    for rel in ("evidence/logs/result.md", "build/out.txt", "run.log"):
        assert (folder / "files" / rel).read_text() == "only copy\n"


def test_new_source_in_a_folder_named_log_is_uncommitted_work(repo, tmp_path):
    path = add_wt(repo, "wt", lambda p: put(p / "src/log/new.py"), days=5)
    weekly(tmp_path)
    assert (Path(path) / "src/log/new.py").is_file()


def test_a_repository_inside_is_copied_whole(repo, tmp_path):
    def clone(p):
        git(p, "clone", "-q", str(repo), str(p / "clone"))
        git(p / "clone", "checkout", "-q", "-b", "venv")
        commit("inner.txt")(p / "clone")

    path = add_wt(repo, "wt", clone)
    sha = _head(Path(path) / "clone")
    weekly(tmp_path)
    (folder,) = saved(tmp_path)
    assert not os.path.isdir(path) and out_of(folder / "files/clone", "rev-parse", "venv") == sha
    assert "inner.txt" in out_of(folder / "files/clone", "log", "-g", "--format=%gs", "venv")


def test_work_inside_a_merge_commit_is_not_merged(repo):
    git(repo, "checkout", "-q", "-b", "feature")
    commit("f.txt")(repo)
    git(repo, "checkout", "-q", "-")
    commit("other.txt")(repo)
    main = out_of(repo, "branch", "--show-current")
    git(repo, "checkout", "-q", "feature")
    git(repo, "merge", "-q", "--no-commit", main)
    put(repo / "work.py")
    git(repo, "add", "work.py")
    git(repo, "commit", "-q", "-m", "merge with extra work")
    git(repo, "checkout", "-q", main)
    git(repo, "cherry-pick", "feature^1")
    push(repo)
    assert not is_merged(repo, "feature")


def test_an_indentation_fix_after_the_squash_is_not_merged(repo):
    git(repo, "checkout", "-q", "-b", "fix")
    commit("a.py", "def a():\n    if x:\n        b()\n        c()\n")(repo)
    git(repo, "checkout", "-q", "-")
    commit("a.py", "def a():\n    if x:\n        b()\n      c()\n")(repo)
    push(repo)
    assert not is_merged(repo, "fix")


def test_reverted_work_beside_an_empty_commit_is_not_merged(repo):
    git(repo, "checkout", "-q", "-b", "tried")
    commit("idea.txt")(repo)
    git(repo, "revert", "--no-edit", "HEAD")
    git(repo, "checkout", "-q", "-")
    git(repo, "commit", "-q", "--allow-empty", "-m", "empty")
    push(repo)
    assert not is_merged(repo, "tried")


def test_a_merged_pull_request_counts_when_its_files_changed_later(repo, monkeypatch):
    git(repo, "checkout", "-q", "-b", "pr")
    commit("a.py", "pr\n")(repo)
    git(repo, "checkout", "-q", "-")
    git(repo, "merge", "-q", "--squash", "pr")
    git(repo, "commit", "-q", "-m", "pr (#1)")
    commit("a.py", "later\n")(repo)
    push(repo)
    assert not is_merged(repo, "pr"), "known negative: without GitHub's answer the check is strict"
    monkeypatch.setattr(wf, "pr_heads", lambda *_: {out_of(repo, "rev-parse", "pr")})
    assert is_merged(repo, "pr")


def test_github_is_asked_once_and_no_answer_means_no_heads(repo, tmp_path, monkeypatch):
    tool, calls = tmp_path / "bin" / "gh", tmp_path / "calls"
    put(tool, f'#!/bin/sh\necho "$@" >> {calls}\necho aaa\necho bbb\n')
    tool.chmod(0o755)
    real, asked = subprocess.run, str(repo)

    def run(cmd, **kw):  # the function puts Homebrew first in PATH, so name the fake by its path
        return real([str(tool), *cmd[1:]] if cmd[0] == "gh" else cmd, **kw)

    monkeypatch.setattr(wf.subprocess, "run", run)
    assert wf.pr_heads(asked, "origin/main") == set(), "no GitHub remote: not asked"
    assert not calls.exists()
    git(repo, "remote", "add", "hub", "https://github.com/x/y.git")
    wf.PR_HEADS.clear()
    assert wf.pr_heads(asked, "origin/main") == {"aaa", "bbb"} == wf.pr_heads(asked, "origin/main")
    assert calls.read_text().count("--state merged --base main") == 1
    wf.PR_HEADS.clear()
    put(tool, "#!/bin/sh\necho aaa\nexit 1\n")
    assert wf.pr_heads(asked, "origin/main") == set()
    wf.PR_HEADS.clear()


def test_park_never_deletes_the_default_branch(tmp_path):
    repo = tmp_path / "root" / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "master")
    git_days_ago(30, lambda: commit("a.txt")(repo))
    git(repo, "checkout", "-q", "-b", "side")
    path = repo.parent / "wt"
    git(repo, "worktree", "add", "-q", str(path), "master")
    put(path / "a.txt", "old edit\n")
    age(path)
    assert park(repo, tmp_path) == 0
    assert path.is_dir() and "master" in branches(repo)


def test_park_keeps_a_branch_of_an_open_plan(repo, tmp_path):
    (repo / "_plans" / "big").mkdir(parents=True)
    path = on_branch(repo, "plan/big__g__s01", commit("s.txt"))
    git(repo, "worktree", "remove", "--force", path)
    assert park(repo, tmp_path) == 0
    assert "plan/big__g__s01" in branches(repo) and saved(tmp_path) == []


def test_edits_that_git_hides_keep_the_worktree(repo, tmp_path):
    def hide(p):
        git(p, "update-index", "--skip-worktree", "a.py")
        put(p / "a.py")

    hidden = add_wt(repo, "wt-hidden", hide)
    new, note = (add_wt(repo, n, lambda p, f=f: put(p / f)) for n, f in (("wt-new", "new.py"), ("wt-note", "memory/h.md")))
    git(repo, "config", "status.showUntrackedFiles", "no")
    text = weekly(tmp_path)
    assert (Path(hidden) / "a.py").read_text() == "only copy\n" and "hide changes" in text
    for path, name, rel in ((new, "wt-new", "new.py"), (note, "wt-note", "memory/h.md")):
        assert not os.path.isdir(path) and (saved(tmp_path, name)[0] / "files" / rel).is_file()


def test_a_moved_worktree_can_still_be_repaired(repo, tmp_path):
    path = add_wt(repo, "wt", commit("work.txt"))
    sha, moved = _head(path), tmp_path / "moved"
    os.rename(path, moved)
    weekly(tmp_path)
    git(repo, "worktree", "repair", str(moved))
    assert _head(moved) == sha


@pytest.mark.parametrize("late", ["late.py", "memory/late.md"])
def test_a_file_that_comes_during_the_copy_keeps_the_worktree(repo, tmp_path, monkeypatch, late):
    path = add_wt(repo, "wt", lambda p: put(p / "memory/h.md"))
    real = wa._fill
    monkeypatch.setattr(wa, "_fill", lambda dest, rp, wt, *a: (real(dest, rp, wt, *a), put(Path(wt) / late)))
    text = weekly(tmp_path)
    assert (Path(path) / late).is_file() and saved(tmp_path) == [] and "changed during the copy" in text


@pytest.mark.parametrize("late", ["late.py", "memory/h.md"])
@pytest.mark.parametrize("extra", [None, commit("work.txt")], ids=["merged", "unmerged"])
def test_a_file_that_comes_after_the_copy_keeps_the_worktree(repo, tmp_path, monkeypatch, extra, late):
    path = add_wt(repo, "wt", lambda p: (extra and extra(p), put(p / "memory/h.md")))
    real = wa.save
    monkeypatch.setattr(wa, "save", lambda *a, **k: (real(*a, **k), put(Path(path) / late, "newer\n"))[0])
    text = weekly(tmp_path)
    assert (Path(path) / late).read_text() == "newer\n" and "changed after the check" in text


def test_old_work_that_somebody_edits_after_the_scan_stays(repo, tmp_path, monkeypatch):
    path, scan = on_branch(repo, "idea", commit("idea.txt")), wr.scan
    monkeypatch.setattr(wr, "scan", lambda *a, **k: (scan(*a, **k), put(Path(path) / "now.py"))[0])
    text = weekly(tmp_path)
    assert (Path(path) / "now.py").is_file() and f"kept    {path}: a file changed 0 days ago" in text


def test_park_saves_staged_content_and_ignores_diff_settings(repo, tmp_path):
    def stage(p):
        put(p / "a.py", "staged\n")
        put(p / "new.py", "staged new\n")
        git(p, "add", ".")
        put(p / "a.py", "edited\n")
        os.remove(p / "new.py")

    git(repo, "config", "diff.external", "/usr/bin/true")
    git(repo, "config", "diff.noprefix", "true")
    on_branch(repo, "idea", stage)
    assert park(repo, tmp_path) == 0
    (folder,) = saved(tmp_path)
    git(repo, "apply", str(folder / "uncommitted.patch"))
    assert (repo / "a.py").read_text() == "edited\n"
    git(repo, "checkout", "-q", "--", "a.py")
    git(repo, "apply", str(folder / "staged.patch"))
    assert (repo / "a.py").read_text() == "staged\n" and (repo / "new.py").read_text() == "staged new\n"


def test_a_file_is_never_compared_with_itself(repo, tmp_path):
    path = add_wt(repo, "wt", lambda p: put(p / "memory/h.md"))
    with pytest.raises(SystemExit):
        wr.main(["--repo", path, "--out-dir", str(tmp_path / "logs"), "--apply"])
    os.symlink(Path(path) / "memory", repo / "memory")
    weekly(tmp_path)
    (folder,) = saved(tmp_path)
    assert not os.path.isdir(path) and (folder / "files/memory/h.md").read_text() == "only copy\n"


def test_a_worktree_with_submodules_stays(repo, tmp_path):
    commit(".gitmodules", "")(repo)
    push(repo)
    path = add_wt(repo, "wt")
    assert "it has submodules" in weekly(tmp_path) and os.path.isdir(path)


def test_an_inner_repository_without_gitmodules_stays(repo, tmp_path):
    """2026-12-29: `git worktree remove --force` would delete it, and the saved copy does not hold it."""
    git(repo, "update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",inner")
    git(repo, "commit", "-qm", "inner")
    push(repo)
    path, empty = add_wt(repo, "wt"), add_wt(repo, "empty")
    os.makedirs(Path(path) / "inner", exist_ok=True)
    git(Path(path) / "inner", "init", "-q")
    plain = add_wt(repo, "plain", lambda p: put(p / "inner/work.txt"))
    for held in (path, plain):
        with pytest.raises(wa.CannotSave, match="submodules"):
            wa.save(str(repo), held, unmerged=True)
    assert wa.changes(empty) == [], "an empty folder holds nothing to lose"


def inner_repository(rel):
    def make(p):
        put(p / rel / "x.txt")
        git(p / rel, "init", "-q")
        commit("inner.txt")(p / rel)
        os.remove(p / rel / "inner.txt")
        os.remove(p / rel / "x.txt")
    return make


def stopped_rebase(p):
    put(p / "a.py", "only copy\n")
    subprocess.run(["git", "-C", str(p), "rebase", "-q", "-i", "--autostash", "HEAD~1"], check=True, capture_output=True,
                   env={**os.environ, "GIT_SEQUENCE_EDITOR": "echo break >>"})
    assert out_of(p, "status", "--porcelain") == ""


def stripped_text(p):
    put(p / "n.nb", "code\nOUTPUT 42\n")


# Found: git status shows none of these, so the copy did not hold them.
@pytest.mark.parametrize("merged", [True, False])
@pytest.mark.parametrize("hide, why", [
    (inner_repository("src"), "the repository in src/"), (inner_repository(".cache/clone"), "the repository in .cache/clone/"),
    (stopped_rebase, "is not finished"), (stripped_text, "a Git filter hides a change")])
def test_work_that_git_status_does_not_show_keeps_the_worktree(repo, tmp_path, hide, why, merged):
    git(repo, "config", "filter.strip.clean", "grep -v OUTPUT")
    (repo / "src").mkdir()
    for rel, text in ((".gitattributes", "*.nb filter=strip\n"), ("n.nb", "code\n"), ("src/t.py", "t\n")):
        commit(rel, text)(repo)
    push(repo)
    path = add_wt(repo, "wt", lambda p: (merged or commit("work.txt")(p), hide(p)))
    age(path, 30)
    text = weekly(tmp_path)
    assert os.path.isdir(path) and why in text and saved(tmp_path) == []


def test_a_filter_that_hides_nothing_keeps_no_worktree(repo, tmp_path):
    git(repo, "config", "filter.strip.clean", "grep -v OUTPUT")
    commit(".gitattributes", "*.nb filter=strip\n")(repo)
    commit("n.nb", "code\n")(repo)
    push(repo)
    path = add_wt(repo, "wt")
    weekly(tmp_path)
    assert not os.path.isdir(path)


def test_a_branch_that_another_worktree_uses_stays(repo, tmp_path):
    old, second = on_branch(repo, "idea", commit("idea.txt")), repo.parent / "second"
    git(repo, "worktree", "add", "-q", "--force", str(second), "idea")
    git_days_ago(30, lambda: git(repo, "branch", "feat"))
    busy = repo.parent / "busy"
    git(repo, "worktree", "add", "-q", str(busy), "feat")
    git_days_ago(30, lambda: commit("one.txt")(busy), lambda: commit("two.txt")(busy))
    stopped_rebase(busy)
    text = weekly(tmp_path)
    assert not os.path.isdir(old) and f"parked  {old}" in text and "its branch stays" in text
    assert {"idea", "feat"} <= set(branches(repo)) and len(saved(tmp_path)) == 1
    git(busy, "rebase", "--continue")


def test_a_tag_with_the_name_of_the_branch_does_not_replace_it_in_the_copy(repo, tmp_path):
    git(repo, "tag", "idea")
    path = on_branch(repo, "idea", commit("idea.txt"))
    sha = _head(path)
    weekly(tmp_path)
    (folder,) = saved(tmp_path)
    assert not os.path.isdir(path) and sha in out_of(repo, "bundle", "list-heads", str(folder / "branch.bundle"))


def test_a_process_is_found_when_the_letter_case_differs(repo):
    path = add_wt(repo, "wt")
    assert not wf.open_files(path)
    proc = subprocess.Popen(["sleep", "60"], cwd=path)
    try:
        assert wf.open_files(path.swapcase())
    finally:
        proc.kill()
        proc.wait()


def test_merged_work_that_cannot_be_saved_is_in_the_owner_question(repo, tmp_path):
    path = add_wt(repo, "wt", lambda p: put(p / "memory/server.pem"))
    text = weekly(tmp_path)
    assert path in text.split("OLD UNMERGED WORK")[1] and os.path.isdir(path)
    assert json.loads((tmp_path / "ledger.json").read_text())


@pytest.mark.parametrize("detached", [False, True])
def test_a_session_folder_of_an_open_plan_stays_without_a_lock(repo, tmp_path, detached):
    record = repo / "_plans/big-plan/run_state.json"
    put(record, "{}")
    path = add_wt(repo, "big-plan__wave__s02", lambda p: put(p / "memory/note.md"))
    git(path, "checkout", "-q", *(["--detach"] if detached else ["-b", "plan/big-plan__wave__s02"]))
    age(path, 30)
    weekly(tmp_path)
    assert os.path.isdir(path)
    record.write_text(json.dumps({"retired": {"at": "2026-12-26T00:00:00Z"}}))
    weekly(tmp_path)
    assert not os.path.isdir(path)


def test_a_folder_that_a_tool_keeps_in_its_cache_gets_the_long_limit(repo, tmp_path):
    path = add_wt(repo, ".cache/repo-health/wt-suite", days=5)
    weekly(tmp_path)
    assert os.path.isdir(path)
    age(path, 15)
    weekly(tmp_path)
    assert not os.path.isdir(path)


def test_a_cache_with_a_longer_name_is_still_a_cache():
    assert wa.rebuildable("apps/api/.mypy_cache_strict/3.11/cache.db") and not wa.rebuildable("apps/mypy_notes.md")


def test_a_worktree_or_branch_that_goes_away_during_the_run_stops_nothing(repo, tmp_path, monkeypatch):
    gone, path = add_wt(repo, "gone"), add_wt(repo, "wt")
    git_days_ago(30, lambda: git(repo, "branch", "a-refused"), lambda: git(repo, "branch", "b-merged"))
    scan, run = wr.scan, wr.git

    def scan_then_remove(*args, **kwargs):
        out = scan(*args, **kwargs)
        git(repo, "worktree", "remove", gone)
        return out

    def refuse(args, cwd, **kwargs):
        if args[:3] == ["branch", "-D", "a-refused"]:
            raise RuntimeError("branch not found")
        return run(args, cwd, **kwargs)

    monkeypatch.setattr(wr, "scan", scan_then_remove)
    monkeypatch.setattr(wr, "git", refuse)
    report = weekly(tmp_path)
    assert "FAILED" not in report and f"removed {path}" in report and not os.path.isdir(path)
    assert "kept    a-refused: branch not found" in report and "b-merged" not in branches(repo)


def test_a_branch_that_is_gone_is_not_idle(repo):
    assert wf.idle_days(str(repo), "gone", 0) == 0


def test_the_merge_of_a_branch_is_tried_once_per_run(repo, monkeypatch):
    git(repo, "branch", "work")
    path = add_wt(repo, "wt", commit("new.txt"))
    calls, run = [], wf.git
    monkeypatch.setattr(wf, "git", lambda args, cwd, **k: calls.append(args[0]) or run(args, cwd, **k))
    assert not is_merged(path, "HEAD") and not is_merged(path, "HEAD")
    assert calls.count("merge-tree") == 1


@pytest.mark.parametrize("days, text, held, goes", [
    (2, "", False, True), (0.5, "", False, False), (2, "", True, False), (2, "x", False, False)])
def test_a_git_lock_goes_only_when_it_is_old_empty_and_unused(repo, tmp_path, days, text, held, goes):
    lock = repo.resolve() / ".git/objects/maintenance.lock"
    lock.write_text(text)
    os.utime(lock, (time.time() - days * 86400,) * 2)
    with open(lock if held else os.devnull):
        report = weekly(tmp_path)
    assert lock.exists() is not goes and (f"cleared {lock}" in report) is goes
