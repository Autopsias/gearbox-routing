"""worktree_report --apply / --park and worktree_archive: what is saved, removed, asked and kept."""
import datetime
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
from test_worktree_report import _head, add_wt, age, build, fake_orca, git, private_state  # noqa: E402,F401


def out_of(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def commit(name, text="x\n"):
    def make(p):
        (p / name).write_text(text)
        git(p, "add", name)
        git(p, "commit", "-q", "-m", name)
    return make


def git_days_ago(days, *calls):
    """Run each call while git believes it is `days` ago: the reflog gets that date."""
    os.environ["GIT_COMMITTER_DATE"] = f"{int(time.time() - days * 86400)} +0000"
    try:
        for call in calls:
            call()
    finally:
        del os.environ["GIT_COMMITTER_DATE"]


def on_branch(repo, name, extra=None, days=30):
    """A worktree with its own branch, `days` old: the files and the branch's reflog."""
    path = repo.parent / name
    git_days_ago(days, lambda: git(repo, "worktree", "add", "-q", "-b", name, str(path), "HEAD"),
                 lambda: extra and extra(path))
    age(path, days)
    return str(path.resolve())


def branches(repo):
    return out_of(repo, "branch", "--format=%(refname:short)").split()


def weekly(tmp_path):
    out = tmp_path / "logs"
    assert wr.main(["--root", str(tmp_path / "root"), "--out-dir", str(out), "--apply", "--force"]) == 0
    return next(out.glob("worktree-report-*.txt")).read_text()


def saved(tmp_path, name=""):
    return sorted((tmp_path / "archive").glob(f"*/{name}*"))


def test_weekly_apply_saves_then_removes_merged_and_old_work(tmp_path):
    _, wts, _ = build(tmp_path)
    text = weekly(tmp_path)
    gone = {"safe", "landed", "venv", "merged-recent", "rebased", "mp4", "uncommitted", "unpushed"}
    assert {k for k, p in wts.items() if not os.path.isdir(p)} == gone
    assert (saved(tmp_path, "wt-dirty")[0] / "files" / "new.txt").read_text() == "n"
    assert (saved(tmp_path, "wt-unpushed")[0] / "branch.bundle").is_file()
    (folder,) = saved(tmp_path, "wt-mp4")
    assert (folder / "files" / "intro.mp4").read_text() == "v"
    assert f"from: {wts['mp4']}" in (folder / "SAVED.txt").read_text()
    assert folder.stat().st_mode & 0o077 == 0, "the archive is private"
    assert "files saved in" in text and "nothing was deleted" not in text


def test_a_squash_merged_branch_is_merged_and_its_branch_goes(tmp_path):
    repo, _, _ = build(tmp_path)

    def two_commits(p):
        commit("one.txt")(p)
        commit("two.txt")(p)

    def one_more(p):  # known negative: extra.txt never reaches the default branch
        two_commits(p)
        commit("extra.txt")(p)

    done, half = on_branch(repo, "squashed", two_commits), on_branch(repo, "half", one_more, days=5)
    git(repo, "merge", "-q", "--squash", "squashed")
    git(repo, "commit", "-q", "-m", "both (#1)")
    git(repo, "push", "-q", "origin", "HEAD")
    base = wr.default_ref(str(repo))
    assert wr.merged(done, base) and not wr.merged(half, base)
    weekly(tmp_path)
    assert not os.path.isdir(done) and os.path.isdir(half)
    assert "squashed" not in branches(repo) and "half" in branches(repo)


def test_a_slow_git_step_counts_as_not_merged_and_hides_no_repo(tmp_path, monkeypatch):
    repo, wts, _ = build(tmp_path)
    slow_one = on_branch(repo, "slow", commit("slow.txt"), days=5)
    git(repo, "cherry-pick", "slow")  # the same patch, another commit: only the merge check can tell
    git(repo, "push", "-q", "origin", "HEAD")
    real = wa.git

    def slow(args, cwd, timeout=120):
        if args[0] == "merge-tree":
            raise subprocess.TimeoutExpired(args, timeout)
        return real(args, cwd, timeout)

    monkeypatch.setattr(wf, "git", slow)
    text = weekly(tmp_path)
    assert os.path.isdir(slow_one) and slow_one in text
    assert not os.path.isdir(wts["safe"]), "merged by hash needs no slow step"


@pytest.mark.parametrize("name, size, why", [("server.pem", 1, "can be a secret"),
                                             ("big.txt", 50, "too much to copy")])
def test_files_that_must_not_be_copied_keep_the_worktree(tmp_path, monkeypatch, name, size, why):
    repo, _, _ = build(tmp_path)
    monkeypatch.setattr(wa, "MAX_SAVE_BYTES", 20)
    path = add_wt(repo, "wt-special", lambda p: ((p / "clips.mp4").mkdir(),
                                                 (p / "clips.mp4" / name).write_text("v" * size)))
    text = weekly(tmp_path)
    assert os.path.isdir(path)
    assert any(why in ln and path in ln for ln in text.splitlines()), text


def test_a_failed_copy_keeps_the_worktree_and_leaves_no_half_archive(tmp_path, monkeypatch):
    _, wts, _ = build(tmp_path)
    monkeypatch.setattr(wa, "_same", lambda a, b: False)
    text = weekly(tmp_path)
    assert os.path.isdir(wts["mp4"]) and saved(tmp_path, "wt-mp4") == []
    assert "is not the same as the file" in text
    assert not os.path.isdir(wts["safe"]), "one bad row must not stop the others"


def test_a_file_the_main_checkout_also_has_is_not_saved(tmp_path):
    repo, wts, _ = build(tmp_path)
    (repo / "intro.mp4").write_text("v")
    weekly(tmp_path)
    assert not os.path.isdir(wts["mp4"]) and saved(tmp_path, "wt-mp4") == []


def test_a_worktree_with_another_one_inside_stays(tmp_path):
    repo, _, _ = build(tmp_path)
    outer = add_wt(repo, "wt-outer")
    inner = add_wt(repo, "inner", lambda p: (p / "new.txt").write_text("n"), base=Path(outer), days=5)
    with pytest.raises(wa.CannotSave, match="another worktree is inside"):
        wa.leftovers(str(repo), outer)
    weekly(tmp_path)
    assert os.path.isdir(inner) and os.path.isdir(outer)


def test_an_open_plan_keeps_its_worktree_and_branches_until_it_is_retired(tmp_path):
    repo, _, _ = build(tmp_path)
    record = repo / "_plans" / "big"
    record.mkdir()
    tree = on_branch(repo, "plan-tree")
    git(repo, "worktree", "lock", "--reason", "big started_at=x", tree)
    git_days_ago(30, lambda: git(repo, "branch", "plan/big__g__s01"))
    weekly(tmp_path)
    assert os.path.isdir(tree) and "plan/big__g__s01" in branches(repo)
    (record / "_plan_worktree.json").write_text(json.dumps({"retired": {"at": "2026-12-26", "reason": "merged"}}))
    weekly(tmp_path)
    assert not os.path.isdir(tree) and "plan/big__g__s01" not in branches(repo)


def test_a_worktree_that_a_process_works_in_stays(tmp_path):
    _, wts, _ = build(tmp_path)
    proc = subprocess.Popen(["sleep", "300"], cwd=wts["safe"])
    try:
        text = weekly(tmp_path)
    finally:
        proc.kill()
        proc.wait()
    assert os.path.isdir(wts["safe"]) and "a process has a file open in it" in text
    assert not os.path.isdir(wts["venv"]), "known negative: a worktree without a process goes"


def test_a_worktree_with_an_open_orca_tab_stays(tmp_path, monkeypatch):
    """2026-12-29: a tab was open here, its session worked in another folder. The removal stopped it."""
    _, wts, _ = build(tmp_path)
    fake_orca(tmp_path, monkeypatch, terminal=[wts["safe"]], agent=[wts["landed"].swapcase()])
    text = weekly(tmp_path)
    assert os.path.isdir(wts["safe"]) and os.path.isdir(wts["landed"])
    assert text.split("\nAPPLIED\n")[0].count(wf.TAB_OPEN) == 2
    assert not os.path.isdir(wts["venv"]), "known negative: a worktree without a tab goes"


def test_without_a_list_of_tabs_nothing_goes(tmp_path, monkeypatch):
    repo, wts, app = build(tmp_path)
    git_days_ago(30, lambda: git(repo, "branch", "merged-long-ago"))
    fake_orca(tmp_path, monkeypatch, agent='{"ok": false, "error": {"code": "runtime_unavailable"}}')
    text = weekly(tmp_path)
    assert all(os.path.isdir(p) for p in (*wts.values(), app)) and "merged-long-ago" in branches(repo)
    assert f"FAILED  {os.path.realpath(repo)}: {wf.NO_TABS}" in text
    fake_orca(tmp_path, monkeypatch)
    weekly(tmp_path)
    assert not os.path.isdir(wts["safe"]) and "merged-long-ago" not in branches(repo), "known negative"


def test_a_computer_that_never_had_orca_has_no_open_tab(tmp_path, monkeypatch):
    """2026-12-31: without Orca the daily clean-up removed nothing, on each run."""
    _, wts, _ = build(tmp_path)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", "")
    monkeypatch.setattr(wf, "ORCA", str(tmp_path / "no-such-orca"))
    data = home / ("Library/Application Support/orca" if sys.platform == "darwin" else ".config/orca")
    data.mkdir(parents=True)
    assert wf.in_use(str(tmp_path / "free")) == wf.NO_TABS, "its command is away, but its data says that tabs can be open"
    data.rmdir()
    weekly(tmp_path)
    assert not os.path.isdir(wts["safe"])


@pytest.mark.parametrize("answer", ["", "[]", '{"result": {}}', '{"result": {"agents": [], "truncated": true}}'])
def test_half_an_answer_is_no_list_of_tabs(tmp_path, monkeypatch, answer):
    assert wf.in_use(str(tmp_path / "free")) is None, "known negative"
    fake_orca(tmp_path, monkeypatch, agent=answer)
    assert wf.in_use(str(tmp_path / "free")) == wf.NO_TABS


def test_weekly_keeps_a_merged_branch_made_today(tmp_path):
    repo, _, _ = build(tmp_path)
    git_days_ago(30, lambda: commit("old.txt")(repo), lambda: git(repo, "push", "-q", "origin", "HEAD"))
    git(repo, "branch", "made-now")  # new branch on an old commit: the branch's own date counts
    weekly(tmp_path)
    assert "made-now" in branches(repo)


def test_the_daily_job_parks_old_work_and_asks_once_about_the_rest(tmp_path, monkeypatch):
    repo, wts, _ = build(tmp_path)
    parked = on_branch(repo, "old-idea", commit("idea.txt"))
    sha = _head(parked)
    git(repo, "worktree", "lock", "--reason", "plan-open started_at=x", wts["uncommitted"])
    old = on_branch(repo, "with-a-key", lambda p: (commit("k.txt")(p), (p / "server.pem").write_text("k")))
    young = on_branch(repo, "new-idea", commit("new.txt"), days=5)
    today = datetime.date.today().weekday()
    monkeypatch.setattr(wr, "ASK_WEEKDAY", (today + 1) % 7)
    assert "(asked on Mondays)" in weekly(tmp_path), "the daily run asks on one day of the week only"
    monkeypatch.setattr(wr, "ASK_WEEKDAY", today)
    text = weekly(tmp_path)
    weekly(tmp_path)
    tool = Path(wr.__file__).with_name("followup.py")
    listed = subprocess.run([sys.executable, str(tool), "list", "--json"], capture_output=True, text=True, check=True)
    (item,) = json.loads(listed.stdout)
    assert item["key"] == wr.ASK_KEY and "A1" in item["check"] and "A2" in item["check"]
    assert not os.path.isdir(parked) and "old-idea" not in branches(repo)
    (folder,) = [f for f in saved(tmp_path) if f.name.startswith("old-idea")]
    assert out_of(repo, "bundle", "list-heads", str(folder / "branch.bundle")).split()[0] == sha
    section = text.split("OLD UNMERGED WORK")[1]
    assert old in section and wts["uncommitted"] in section and young not in section and parked not in section
    assert os.path.isdir(old) and os.path.isdir(young) and os.path.isdir(wts["uncommitted"])


def test_park_saves_everything_and_the_restore_command_works(tmp_path, capsys):
    repo, wts, _ = build(tmp_path)

    def idea(p):
        commit("idea.txt", "good\n")(p)
        (p / "a.txt").write_text("edited\n")
        (p / "loose.txt").write_text("loose\n")
        (p / "clip.mp4").write_text("v")

    path = on_branch(repo, "old-idea", idea)
    git(repo, "worktree", "lock", "--reason", "plan-parked started_at=x", wts["uncommitted"])
    sha = _head(path)
    args = ["--repo", str(repo), "--out-dir", str(tmp_path / "logs"), "--park"]
    assert wr.main([*args, path, "no-such-name"]) == 0
    out, err = capsys.readouterr()
    assert "no-such-name: not in the list" in out
    assert "Checked: 1." in out and "[1/1]" in err, "only the named worktree is checked"
    assert "MERGED LOCAL BRANCHES" not in out, "nobody looked for them"
    assert not os.path.isdir(path) and "old-idea" not in branches(repo)
    assert os.path.isdir(wts["unpushed"]), "only the named one goes"
    (folder,) = saved(tmp_path)
    assert (folder / "files" / "loose.txt").read_text() == "loose\n"
    assert (folder / "files" / "clip.mp4").is_file()
    line = next(ln for ln in (folder / "SAVED.txt").read_text().splitlines() if "git fetch" in ln)
    subprocess.run(line.strip().replace("NEW-NAME", "back"), shell=True, cwd=repo, check=True, capture_output=True)
    assert out_of(repo, "rev-parse", "back") == sha
    git(repo, "checkout", "-q", "back")
    git(repo, "apply", str(folder / "uncommitted.patch"))
    assert (repo / "a.txt").read_text() == "edited\n"
    git(repo, "checkout", "-q", "-f", "-")
    assert wr.main(args) == 0  # no name: the whole list; an open plan stays
    assert os.path.isdir(wts["uncommitted"]) and "its plan is open" in capsys.readouterr().out
    assert not os.path.isdir(wts["unpushed"])


@pytest.mark.parametrize("fault", ["branch.bundle", "uncommitted.patch"])
def test_work_stays_when_its_copy_does_not_restore(tmp_path, monkeypatch, capsys, fault):
    repo, _, _ = build(tmp_path)

    def idea(p):
        commit("one.txt")(p)
        commit("two.txt")(p)
        (p / "a.txt").write_text("edited\n")

    path, real = on_branch(repo, "old-idea", idea), wa._prove

    def damaged(work, dest, base, ref, patches=()):
        """The copy is a good one of LESS than the work: every check of the copy itself passes."""
        if fault == "branch.bundle":
            git(work, "bundle", "create", "-q", os.path.join(dest, fault), "HEAD", "--not", "HEAD~1")
        else:
            Path(dest, fault).write_text(Path(dest, fault).read_text().replace("+edited", "+edit"))
        real(work, dest, base, ref, patches)

    monkeypatch.setattr(wa, "_prove", damaged)
    assert wr.main(["--repo", str(repo), "--out-dir", str(tmp_path / "logs"), "--park", path]) == 0
    assert f"kept    {path}: the " in capsys.readouterr().out
    assert os.path.isdir(path) and "old-idea" in branches(repo) and not saved(tmp_path)


def test_a_tab_that_opens_during_the_copy_keeps_the_folder(tmp_path, monkeypatch):
    repo, wts, _ = build(tmp_path)
    old, real, tabs = on_branch(repo, "old-idea", commit("idea.txt")), wa.save, []

    def save_then_open(work, path, *a, **k):
        made = real(work, path, *a, **k)
        tabs.extend({path} & {old, wts["mp4"]})  # its own tab only: the check before the copy passed
        fake_orca(tmp_path, monkeypatch, terminal=tabs)
        return made

    monkeypatch.setattr(wa, "save", save_then_open)
    text = weekly(tmp_path)
    assert sorted(tabs) == sorted([old, wts["mp4"]]) and "old-idea" in branches(repo)
    for p in (old, wts["mp4"]):
        assert os.path.isdir(p) and f"kept    {p}: {wf.TAB_OPEN}" in text
    assert not os.path.isdir(wts["unpushed"]), "known negative"


def test_park_takes_a_branch_without_a_worktree(tmp_path):
    repo, _, _ = build(tmp_path)
    path = on_branch(repo, "lone", commit("lone.txt"))
    sha = _head(path)
    git(repo, "worktree", "remove", "--force", path)
    assert wr.main(["--repo", str(repo), "--out-dir", str(tmp_path / "logs"), "--park", "lone"]) == 0
    assert "lone" not in branches(repo)
    (folder,) = saved(tmp_path)
    assert out_of(repo, "bundle", "list-heads", str(folder / "branch.bundle")).split()[0] == sha
