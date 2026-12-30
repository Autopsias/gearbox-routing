"""A shared checkout keeps up with the default branch while other sessions' files sit in it."""
import fcntl
import subprocess
import threading
import time
from pathlib import Path

import pytest

import land_ff_lines as lfl
import land_local as ll
import land_pr_merged as lpm

INDEX = "_plans_index.md"
LOG = "evals/routing/outcomes.ndjson"
OTHER = "_plans/other/PLAN.html"


def run(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x", *args], cwd=cwd,
                          capture_output=True, text=True, check=True).stdout.strip()


def put(root, path, text):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text)


@pytest.fixture
def checkout(tmp_path):
    """A clone one commit behind its remote: the commit adds a plan file and a line to each list."""
    origin, root = tmp_path / "origin", tmp_path / "root"
    origin.mkdir()
    run(origin, "init", "-q", "-b", "main")
    for path, text in ((INDEX, "# Plans\n- a\n"), (LOG, "{1}\n"), ("code.py", "x\n")):
        put(origin, path, text)
    run(origin, "add", "-A")
    run(origin, "commit", "-qm", "one")
    run(tmp_path, "clone", "-q", str(origin), str(root))
    for path, text in ((INDEX, "# Plans\n- a\n- theirs\n"), (LOG, "{1}\n{2}\n"), (OTHER, "page\n")):
        put(origin, path, text)
    run(origin, "add", "-A")
    run(origin, "commit", "-qm", "two")
    run(root, "fetch", "-q")
    return root


def forward(root, tmp_path, monkeypatch):
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    return lpm.safe_fast_forward({"root": str(root), "default": "main", "remote": "origin", "slug": "mine"})


def test_other_sessions_files_do_not_stop_it_and_nothing_is_lost(checkout, tmp_path, monkeypatch):
    put(checkout, OTHER, "page\n")                      # another plan's copy of what the merge brings
    put(checkout, "notes.txt", "mine\n")                # untracked, not incoming
    put(checkout, "code.py", "edited\n")                # tracked edit, not incoming
    put(checkout, INDEX, "# Plans\n- a\n- local\n")
    put(checkout, LOG, "{1}\n{3}\n")
    out = forward(checkout, tmp_path, monkeypatch)
    assert out["status"] == "fast-forwarded", out
    assert run(checkout, "rev-parse", "HEAD") == run(checkout, "rev-parse", "origin/main")
    assert (checkout / INDEX).read_text() == "# Plans\n- a\n- theirs\n- local\n"
    assert (checkout / LOG).read_text() == "{1}\n{2}\n{3}\n"
    assert (checkout / "notes.txt").read_text() == "mine\n" and (checkout / "code.py").read_text() == "edited\n"


@pytest.mark.parametrize(("path", "text"), [
    (OTHER, "my newer page\n"),                          # a plan file that differs
    (INDEX, "# Plans\n- a (edited)\n"),                  # a list with a changed line, not only new ones
])
def test_a_real_difference_still_stops_it(checkout, tmp_path, monkeypatch, path, text):
    head = run(checkout, "rev-parse", "HEAD")
    put(checkout, path, text)
    out = forward(checkout, tmp_path, monkeypatch)
    assert out["status"] == "blocked" and out["blocking"] == [path], out
    assert (checkout / path).read_text() == text and run(checkout, "rev-parse", "HEAD") == head


def test_a_staged_plan_file_that_equals_the_merge_does_not_stop_it(checkout, tmp_path, monkeypatch):
    put(checkout, OTHER, "page\n")
    put(checkout, "mine.py", "staged work\n")
    run(checkout, "add", OTHER, "mine.py")
    assert forward(checkout, tmp_path, monkeypatch)["status"] == "fast-forwarded"
    assert (checkout / OTHER).read_text() == "page\n"
    assert run(checkout, "status", "--porcelain") == "A  mine.py"        # other staged work is as it was


@pytest.mark.parametrize("now", ["my newer page\n", "page\n"])
def test_a_staged_plan_file_that_differs_still_stops_it(checkout, tmp_path, monkeypatch, now):
    head = run(checkout, "rev-parse", "HEAD")
    put(checkout, OTHER, "my newer page\n")
    run(checkout, "add", OTHER)
    put(checkout, OTHER, now)                             # second case: only the staged copy differs
    out = forward(checkout, tmp_path, monkeypatch)
    assert out["status"] == "blocked" and out["blocking"] == [OTHER], out
    assert (checkout / OTHER).read_text() == now and run(checkout, "rev-parse", "HEAD") == head
    assert run(checkout, "show", f":{OTHER}") == "my newer page"


@pytest.mark.parametrize(("mine", "status"), [("{f1}\n{f2}\n", "fast-forwarded"), ("{edited}\n{f2}\n", "blocked")])
def test_a_findings_list_that_only_grew_is_carried_over(checkout, tmp_path, monkeypatch, mine, status):
    path, origin = "_plans/other/_verify_state/land.high.claude.findings.ndjson", tmp_path / "origin"
    put(origin, path, "{f1}\n")
    run(origin, "add", "-A")
    run(origin, "commit", "-qm", "three")
    run(checkout, "fetch", "-q")
    put(checkout, path, mine)
    assert forward(checkout, tmp_path, monkeypatch)["status"] == status
    assert (checkout / path).read_text() == mine


def test_a_line_appended_while_git_runs_is_kept(checkout, tmp_path, monkeypatch):
    put(checkout, LOG, "{1}\n{3}\n")
    real = lpm.git

    def appending(args, cwd, **kw):
        res = real(args, cwd, **kw)
        if args[0] == "merge" and "--ff-only" in args:
            with open(checkout / LOG, "a") as fh:  # single-writer: the test's own fixture
                fh.write("{4}\n")
        return res

    monkeypatch.setattr(lpm, "git", appending)
    assert forward(checkout, tmp_path, monkeypatch)["status"] == "fast-forwarded"
    assert (checkout / LOG).read_text() == "{1}\n{2}\n{4}\n{3}\n"


def test_a_failed_merge_leaves_the_list_as_it_was(checkout, tmp_path, monkeypatch):
    put(checkout, INDEX, "# Plans\n- local\n- a\n")
    head = run(checkout, "rev-parse", "HEAD")
    real = lpm.git
    monkeypatch.setattr(lpm, "git", lambda args, cwd, **kw: (1, "", "no") if "--ff-only" in args
                        else real(args, cwd, **kw))
    assert forward(checkout, tmp_path, monkeypatch)["status"] == "ff-failed"
    assert (checkout / INDEX).read_text() == "# Plans\n- local\n- a\n" and run(checkout, "rev-parse", "HEAD") == head


def test_a_killed_update_gives_the_list_lines_back_beside_other_files(checkout, tmp_path, monkeypatch):
    put(tmp_path / "saved", LOG, "{1}\n{3}\n")
    put(checkout, "notes.txt", "another session\n")
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    lpm._restore_saved({"root": str(checkout), "default": "main", "slug": "mine"})
    assert (checkout / LOG).read_text() == "{1}\n{3}\n"
    assert not (tmp_path / "saved" / LOG).exists()


def row(slug, n):
    return f"- **[{slug}](_plans/{slug}/PLAN.html)** · {n} sessions\n"


@pytest.mark.parametrize(("theirs", "mine", "merged"), [
    ([row("a", 3), row("b", 3)], [row("a", 5), row("b", 3)], None),      # both rebuilt a: it stops
    ([row("a", 3), row("b", 3)], [row("a", 2), row("b", 2)], [row("a", 3), row("b", 2)]),   # one each: both stay
    ([row("a", 3)], [row("a", 2), row("c", 1)], [row("a", 3), row("c", 1)]),   # they rebuilt a, we added c
])
def test_the_index_is_merged_by_plan_row_not_by_line(theirs, mine, merged):
    import land_index_merge as lim
    base = "# Plans\n" + row("a", 2) + row("b", 3)
    got = lim.reconcile(base.encode(), ("# Plans\n" + "".join(theirs)).encode(), ("# Plans\n" + "".join(mine)).encode())
    assert got is None if merged is None else got.decode() == "# Plans\n" + "".join(merged)


def test_the_index_lock_wait_stops_at_the_window_and_a_free_lock_yields_the_text(tmp_path):
    import os

    import land_index_merge as lim
    (tmp_path / INDEX).write_text("# Plans\n")
    with lim.exclusive_lock(tmp_path / INDEX, time.time() + 5) as text:     # control: a free lock opens
        assert text == "# Plans\n"
    with pytest.raises(TimeoutError), lim.exclusive_lock(tmp_path / INDEX, time.time() - 1):   # no wait after the window
        pass
    clock = iter([0, 100])                              # free lock, but the window ends while it is taken
    with pytest.raises(TimeoutError), lim.exclusive_lock(tmp_path / INDEX, 50, lambda: next(clock)):
        pass
    fd = os.open(tmp_path, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)                                         # the plan builder holds it
    try:
        start = time.time()
        with pytest.raises(TimeoutError), lim.exclusive_lock(tmp_path / INDEX, start + 0.3):
            pass
        assert time.time() < start + 3
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


@pytest.mark.parametrize("saved", [
    "# Plans\n" + row("a", 2),                           # a rebuild replaced the row since
    "# Plans\n",                                         # our edit had deleted the last row
])
def test_a_saved_index_copy_waits_for_a_person(checkout, tmp_path, monkeypatch, saved):
    put(tmp_path / "saved", INDEX, saved)
    put(checkout, INDEX, "# Plans\n" + row("a", 3))
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx = {"root": str(checkout), "default": "main", "slug": "mine"}
    lpm._restore_saved(ctx)
    assert (checkout / INDEX).read_text() == "# Plans\n" + row("a", 3)
    assert (tmp_path / "saved" / INDEX).read_text() == saved and "row right by hand" in lpm.saved_note(ctx)
    take = [(INDEX, "reconciled", (checkout / INDEX).read_bytes(), True)]
    assert lpm._keep_copies(tmp_path / "saved", take)[1] == [INDEX]          # the next update stops on it too
    assert (tmp_path / "saved" / INDEX).read_text() == saved
    put(checkout, INDEX, saved)                          # the person made the file right: the copy goes
    lpm._restore_saved(ctx)
    assert lpm.saved_note(ctx) == ""


def test_an_index_row_conflict_is_no_timeout_and_names_the_hand_merge(checkout, tmp_path, monkeypatch):
    put(checkout, INDEX, "# Plans\n- a\n" + row("a", 3))
    real = lpm.git

    def rebuilt(args, cwd, **kw):
        res = real(args, cwd, **kw)
        if args[0] == "merge" and "--ff-only" in args:
            put(checkout, INDEX, "# Plans\n- a\n- theirs\n" + row("a", 4))   # a builder writes the same row
        return res

    monkeypatch.setattr(lpm, "git", rebuilt)
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx = {"root": str(checkout), "default": "main", "remote": "origin", "slug": "mine"}
    assert lpm.safe_fast_forward(ctx, deadline=time.time() + 60)["status"] == "fast-forwarded"
    assert (checkout / INDEX).read_text() == "# Plans\n- a\n- theirs\n" + row("a", 4)
    assert (tmp_path / "saved" / INDEX).read_text() == "# Plans\n- a\n" + row("a", 3)
    assert "row right by hand" in lpm.saved_note(ctx)


@pytest.mark.parametrize("stop", ["kill", "slow flush"])
def test_a_list_put_back_is_written_whole_and_inside_the_window(checkout, tmp_path, monkeypatch, stop):
    put(checkout, LOG, "{1}\n")
    clock = {"now": 0.0}

    def killed(_src, _dst):
        raise KeyboardInterrupt()

    if stop == "kill":
        monkeypatch.setattr(lfl.os, "replace", killed)
    else:
        monkeypatch.setattr(lfl.os, "fsync", lambda _fd: clock.update(now=200.0))
    args = (checkout, [(LOG, "grown", b"{1}\n{3}\n", True)], 0, 100.0, lambda: clock["now"], "HEAD", tmp_path / "tmp")
    if stop == "kill":
        with pytest.raises(KeyboardInterrupt):
            lpm._put_back(*args)
    else:
        assert list(lpm._put_back(*args)) == [LOG]
    assert (checkout / LOG).read_text() == "{1}\n" and not list((tmp_path / "tmp").iterdir())


def test_a_conflicting_index_edit_under_the_lock_is_kept_not_overwritten(tmp_path):
    import types

    import land_index_merge as lim
    blob = types.SimpleNamespace(returncode=0, stdout=("# Plans\n" + row("a", 2)).encode())
    mine = ("# Plans\n" + row("a", 3)).encode()
    (tmp_path / INDEX).write_text("# Plans\n" + row("a", 2) + row("b", 1))               # control: a new row merges
    lim.write_index(tmp_path / INDEX, blob, mine, 0, None)
    assert (tmp_path / INDEX).read_text() == "# Plans\n" + row("a", 3) + row("b", 1)
    (tmp_path / INDEX).write_text("# Plans\n" + row("a", 4))                              # a builder rebuilt a too
    with pytest.raises(ValueError):
        lim.write_index(tmp_path / INDEX, blob, mine, 0, None)
    assert (tmp_path / INDEX).read_text() == "# Plans\n" + row("a", 4)


def test_an_index_put_back_past_the_window_reads_and_writes_nothing(checkout, tmp_path, monkeypatch):
    put(checkout, INDEX, "# Plans\n" + row("a", 2))
    take = [(INDEX, "reconciled", ("# Plans\n" + row("a", 3)).encode(), True)]
    def never(*a, **kw):
        raise AssertionError("git started after the publish window")

    head = run(checkout, "rev-parse", "HEAD")
    monkeypatch.setattr(lfl.subprocess, "run", never)
    kept = lpm._put_back(checkout, take, 0, time.time() - 1, time.time, head, tmp_path / "tmp")
    assert list(kept) == [INDEX] and (checkout / INDEX).read_text() == "# Plans\n" + row("a", 2)


def test_an_index_write_that_stops_midway_leaves_the_old_file(tmp_path, monkeypatch):
    import types

    import land_index_merge as lim
    tmp_path = tmp_path / "own"
    tmp_path.mkdir()
    blob = types.SimpleNamespace(returncode=0, stdout=("# Plans\n" + row("a", 2)).encode())
    (tmp_path / INDEX).write_text("# Plans\n" + row("a", 2) + row("b", 1))
    monkeypatch.setattr(lim.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("stopped")))
    with pytest.raises(OSError):
        lim.write_index(tmp_path / INDEX, blob, ("# Plans\n" + row("a", 3)).encode(), 0, None)
    assert (tmp_path / INDEX).read_text() == "# Plans\n" + row("a", 2) + row("b", 1)
    assert [p.name for p in tmp_path.iterdir()] == [INDEX]                           # no temp file is left


def test_a_slow_flush_that_ends_past_the_window_leaves_the_index_and_no_temp_file(tmp_path, monkeypatch):
    import land_index_merge as lim
    tmp_path = tmp_path / "own"
    tmp_path.mkdir()
    (tmp_path / INDEX).write_text("old")
    clock, slow = [0.0], [True]
    monkeypatch.setattr(lim.os, "fsync", lambda fd: clock.__setitem__(0, 20.0 if slow[0] else 0.0))   # 20 s flush
    with pytest.raises(TimeoutError):
        lim.atomic_write(tmp_path / INDEX, b"new", 10, lambda: clock[0])
    assert (tmp_path / INDEX).read_text() == "old" and [p.name for p in tmp_path.iterdir()] == [INDEX]
    clock[0], slow[0] = 0.0, False
    lim.atomic_write(tmp_path / INDEX, b"new", 10, lambda: clock[0])               # control: inside the window
    assert (tmp_path / INDEX).read_text() == "new"


def test_a_busy_list_lock_does_not_outlast_the_window_and_loses_no_line(checkout, tmp_path, monkeypatch):
    put(checkout, LOG, "{1}\n{3}\n")
    put(checkout, LOG + ".lock", "")
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx = {"root": str(checkout), "default": "main", "remote": "origin", "slug": "mine"}
    with open(checkout / (LOG + ".lock"), "a+b") as held:  # single-writer: the test plays the other writer
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        deadline = time.time() + 3
        with pytest.raises(TimeoutError):
            lpm.safe_fast_forward(ctx, deadline=deadline)
        assert time.time() < deadline + 1                   # it gave up at the window, not when the lock freed
    assert run(checkout, "rev-parse", "HEAD") == run(checkout, "rev-parse", "origin/main")
    assert (tmp_path / "saved" / LOG).read_text() == "{1}\n{3}\n"   # our line waits in the copy
    lpm._restore_saved(ctx)
    assert (checkout / LOG).read_text() == "{1}\n{2}\n{3}\n"
    assert not (tmp_path / "saved" / LOG).exists()


def test_an_expired_update_merges_the_list_back_by_line(checkout, tmp_path, monkeypatch):
    put(checkout, INDEX, "# Plans\n- a\n- local\n")
    head = run(checkout, "rev-parse", "HEAD")
    real = lpm.git

    def late_then_expired(args, cwd, **kw):
        if args[0] == "merge" and "--ff-only" in args:
            with open(checkout / INDEX, "a") as fh:      # single-writer: the test plays another session
                fh.write("- late\n")
            raise subprocess.TimeoutExpired(["git", *args], kw.get("timeout", 1))
        return real(args, cwd, **kw)

    monkeypatch.setattr(lpm, "git", late_then_expired)
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    with pytest.raises(subprocess.TimeoutExpired):
        lpm.safe_fast_forward({"root": str(checkout), "default": "main", "remote": "origin", "slug": "mine"},
                              deadline=time.time() + 60)
    assert run(checkout, "rev-parse", "HEAD") == head
    assert (checkout / INDEX).read_text() == "# Plans\n- a\n- local\n- late\n"   # a plain overwrite drops "- late"
    assert not (tmp_path / "saved" / INDEX).exists()


def test_a_copy_kept_by_a_timed_out_try_is_merged_not_overwritten(checkout, tmp_path, monkeypatch):
    put(checkout, LOG, "{1}\n{3}\n")
    put(checkout, LOG + ".lock", "")
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx = {"root": str(checkout), "default": "main", "remote": "origin", "slug": "mine"}
    real, fail = lpm.git, {"on": True}
    monkeypatch.setattr(lpm, "git", lambda args, cwd, **kw: (1, "", "no") if "--ff-only" in args and fail["on"]
                        else real(args, cwd, **kw))
    with open(checkout / (LOG + ".lock"), "a+b") as held:  # single-writer: the test plays the other writer
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        with pytest.raises(TimeoutError):
            lpm.safe_fast_forward(ctx, deadline=time.time() + 2)
    assert (tmp_path / "saved" / LOG).read_text() == "{1}\n{3}\n"   # merge failed, lock busy: copy kept
    fail["on"] = False
    with open(checkout / LOG, "a") as fh:  # single-writer: the test plays another session
        fh.write("{5}\n")
    assert lpm.safe_fast_forward(ctx, deadline=time.time() + 30)["status"] == "fast-forwarded"
    assert (checkout / LOG).read_text() == "{1}\n{2}\n{3}\n{5}\n"
    assert not (tmp_path / "saved" / LOG).exists()


def test_a_kept_copy_of_another_file_blocks_and_stays(checkout, tmp_path, monkeypatch):
    put(checkout, OTHER, "page\n")
    put(tmp_path / "saved", OTHER, "older page\n")
    head = run(checkout, "rev-parse", "HEAD")
    out = forward(checkout, tmp_path, monkeypatch)
    assert out["status"] == "ff-failed" and OTHER in out["blocking"][0], out
    assert (tmp_path / "saved" / OTHER).read_text() == "older page\n" and run(checkout, "rev-parse", "HEAD") == head


def test_a_kept_start_of_a_grown_event_log_does_not_block_publish(tmp_path, monkeypatch):
    origin, root, log = tmp_path / "origin", tmp_path / "root", "_plans/mine/run.ndjson"
    origin.mkdir()
    run(origin, "init", "-q", "-b", "main")
    put(origin, "code.py", "x\n")
    run(origin, "add", "-A")
    run(origin, "commit", "-qm", "one")
    run(tmp_path, "clone", "-q", str(origin), str(root))
    put(origin, log, "{e1}\n")
    run(origin, "add", "-A")
    run(origin, "commit", "-qm", "two")
    run(root, "fetch", "-q")
    put(root, log, "{e1}\n{e2}\n{e3}\n")              # the log grew since the killed try
    put(tmp_path / "saved", log, "{e1}\n{e2}\n")       # the copy that try kept
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    pub = (run(root, "rev-parse", "HEAD"), run(root, "rev-parse", "origin/main"))
    out = lpm.safe_fast_forward({"root": str(root), "default": "main", "remote": None, "slug": "mine"}, publish=pub)
    assert out["status"] == "fast-forwarded", out
    assert (root / log).read_text() == "{e1}\n{e2}\n{e3}\n" and run(root, "rev-parse", "HEAD") == pub[1]
    assert not (tmp_path / "saved" / log).exists()


def test_a_failed_copy_write_keeps_the_old_copy(checkout, tmp_path, monkeypatch):
    put(checkout, LOG, "{1}\n{4}\n")
    put(tmp_path / "saved", LOG, "{1}\n{3}\n")
    head = run(checkout, "rev-parse", "HEAD")

    def broken(_fd):
        raise OSError("disk full")

    monkeypatch.setattr(lpm.os, "fsync", broken)
    with pytest.raises(OSError):
        forward(checkout, tmp_path, monkeypatch)
    assert (tmp_path / "saved" / LOG).read_text() == "{1}\n{3}\n"
    assert [p.name for p in (tmp_path / "saved" / LOG).parent.iterdir()] == ["outcomes.ndjson"]
    assert (checkout / LOG).read_text() == "{1}\n{4}\n" and run(checkout, "rev-parse", "HEAD") == head


def test_a_window_that_ends_with_no_lock_file_writes_nothing(checkout, tmp_path, monkeypatch):
    put(checkout, LOG, "{1}\n{3}\n")
    clock, real = {"now": 0.0}, lpm.git

    def merge_then_expire(args, cwd, **kw):
        res = real(args, cwd, **kw)
        if args[0] == "merge" and "--ff-only" in args:
            clock["now"] = 200.0                         # the window ends while git runs
        return res

    monkeypatch.setattr(lpm, "git", merge_then_expire)
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx = {"root": str(checkout), "default": "main", "remote": "origin", "slug": "mine"}
    with pytest.raises(TimeoutError):
        lpm.safe_fast_forward(ctx, deadline=100.0, now_fn=lambda: clock["now"])
    assert not (checkout / (LOG + ".lock")).exists()
    assert (checkout / LOG).read_text() == "{1}\n{2}\n"            # git's copy; no write after the window
    assert (tmp_path / "saved" / LOG).read_text() == "{1}\n{3}\n"   # our line waits in the copy


def test_a_lock_freed_after_the_window_is_not_taken(tmp_path, monkeypatch):
    dest = tmp_path / "list.ndjson"
    (tmp_path / "list.ndjson.lock").write_text("")
    clock = {"now": 100.0}
    held = open(tmp_path / "list.ndjson.lock", "a+b")  # single-writer: the test plays the other writer
    fcntl.flock(held.fileno(), fcntl.LOCK_EX)

    def sleep(_s):                                      # the window ends while it waits; then the lock frees
        clock["now"] = 200.0
        held.close()

    monkeypatch.setattr(lfl.time, "sleep", sleep)
    with pytest.raises(TimeoutError):
        with lfl.write_lock(dest, deadline=150.0, now_fn=lambda: clock["now"]):
            pytest.fail("entered the write section after the window")
    assert held.closed


def test_a_put_back_list_keeps_a_line_appended_while_it_merges(checkout, tmp_path, monkeypatch):
    put(checkout, LOG, "{1}\n")
    put(checkout, LOG + ".lock", "")
    put(tmp_path / "saved", LOG, "{1}\n{3}\n")
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    merging, real = threading.Event(), lpm._both_lines

    def slow(*args):                                    # the read is done; a writer tries to append now
        merging.set()
        time.sleep(0.5)
        return real(*args)

    monkeypatch.setattr(lpm, "_both_lines", slow)
    worker = threading.Thread(target=lpm._restore_saved, args=({"root": str(checkout), "default": "main", "slug": "mine"},))
    worker.start()
    assert merging.wait(5)
    with open(checkout / (LOG + ".lock"), "a+b") as lock:  # single-writer: the test plays the other writer
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        with open(checkout / LOG, "a") as fh:  # single-writer: under the writer's lock
            fh.write("{4}\n")
    worker.join(10)
    assert sorted((checkout / LOG).read_text().splitlines()) == ["{1}", "{3}", "{4}"]


# --- a land interrupted in the publish window ---------------------------------------------

RUN = "_plans/mine/run.ndjson"
PLAN_CTX = {"default": "main", "remote": None, "slug": "mine"}


def _plan_repo(tmp_path, head, incoming, more=0):
    """A clone behind its remote by one commit that writes `incoming`, then `more` code commits."""
    origin, root = tmp_path / "origin", tmp_path / "root"
    origin.mkdir()
    run(origin, "init", "-q", "-b", "main")
    for path, text in {"code.py": "x\n", **head}.items():
        put(origin, path, text)
    run(origin, "add", "-A")
    run(origin, "commit", "-qm", "one")
    run(tmp_path, "clone", "-q", str(origin), str(root))
    for i in range(1 + more):
        for path, text in (incoming if i == 0 else {f"code{i}.py": "y\n"}).items():
            put(origin, path, text)
        run(origin, "add", "-A")
        run(origin, "commit", "-qm", f"in {i}")
    run(root, "fetch", "-q")
    return root, run(root, "rev-list", "--reverse", "HEAD..origin/main").split()


def _land_publish(monkeypatch, ctx, base, merged, deadline=None):
    """The Local Lane's publish, with the queue's in-window step reduced to the local ref update."""
    monkeypatch.setattr(ll.llpub, "publish", lambda mod, _plan_dir, c, b, m, **kw:
                        mod._publish_local_ref(c, b, m, deadline=kw.get("deadline")))
    ll._publish(None, ctx, base, merged, deadline=deadline)


def test_a_ctrl_c_at_the_merge_does_not_block_later_publishes(tmp_path, monkeypatch):
    root, commits = _plan_repo(tmp_path, {}, {RUN: "{e1}\n"}, more=2)
    put(root, RUN, "{e1}\n{e2}\n")                    # e2 is only in the checkout
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx, real, base = {**PLAN_CTX, "root": str(root)}, lpm.git, run(root, "rev-parse", "HEAD")

    def ctrl_c(args, cwd, **kw):
        if args[0] == "merge":
            raise KeyboardInterrupt()
        return real(args, cwd, **kw)

    monkeypatch.setattr(lpm, "git", ctrl_c)
    with pytest.raises(KeyboardInterrupt):
        _land_publish(monkeypatch, ctx, base, commits[0])
    monkeypatch.setattr(lpm, "git", real)
    assert not (root / RUN).exists() and (tmp_path / "saved" / RUN).read_text() == "{e1}\n{e2}\n"
    for i, sha in enumerate(commits):
        with open(root / RUN, "a") as fh:  # single-writer: the test plays the plan, which keeps logging
            fh.write("{x%d}\n" % i)
        _land_publish(monkeypatch, ctx, base, sha)
        assert run(root, "rev-parse", "HEAD") == sha
        base = sha
    assert (root / RUN).read_text() == "{e1}\n{e2}\n{x0}\n{x1}\n{x2}\n"
    assert not (tmp_path / "saved" / RUN).exists()


def test_a_timed_out_merge_then_a_release_event_does_not_block_the_retry(tmp_path, monkeypatch):
    root, commits = _plan_repo(tmp_path, {RUN: "{e1}\n"}, {RUN: "{e1}\n{p1}\n"})
    put(root, RUN, "{e1}\n{p1}\n{e2}\n")
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    clock, real, base = {"now": 0.0}, lpm.git, run(root, "rev-parse", "HEAD")
    monkeypatch.setattr(ll, "_now", lambda: clock["now"])
    ctx = {**PLAN_CTX, "root": str(root)}

    def times_out(args, cwd, **kw):
        if args[0] == "merge":
            clock["now"] = 500.0                        # the window ends while git runs
            raise subprocess.TimeoutExpired(["git", *args], 1)
        return real(args, cwd, **kw)

    monkeypatch.setattr(lpm, "git", times_out)
    with pytest.raises((subprocess.TimeoutExpired, TimeoutError)):
        _land_publish(monkeypatch, ctx, base, commits[0], deadline=100.0)
    assert (root / RUN).read_text() == "{e1}\n"                  # git's copy; our lines wait in ff-saved
    assert (tmp_path / "saved" / RUN).read_text() == "{e1}\n{p1}\n{e2}\n"
    with open(root / RUN, "a") as fh:  # single-writer: the test plays the queue's release event
        fh.write("{rel}\n")
    clock["now"] = 0.0
    monkeypatch.setattr(lpm, "git", real)
    _land_publish(monkeypatch, ctx, base, commits[0], deadline=100.0)
    assert run(root, "rev-parse", "HEAD") == commits[0]
    assert (root / RUN).read_text() == "{e1}\n{p1}\n{e2}\n{rel}\n"
    assert not (tmp_path / "saved" / RUN).exists()


def test_a_temp_copy_left_by_a_kill_is_never_put_into_the_checkout(checkout, tmp_path, monkeypatch):
    put(checkout, LOG, "{1}\n{3}\n")
    seen, real = {}, lpm.os.replace

    def killed(src, _dst):
        seen["tmp"] = Path(src)
        raise KeyboardInterrupt()                       # a kill before the rename

    monkeypatch.setattr(lpm.os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        forward(checkout, tmp_path, monkeypatch)
    monkeypatch.setattr(lpm.os, "replace", real)
    tmp = seen["tmp"]
    tmp.write_text("{hal")                              # a kill also skips the cleanup: a partial file stays
    assert tmp_path / "saved" not in tmp.parents
    ctx = {"root": str(checkout), "default": "main", "slug": "mine"}
    lpm._restore_saved(ctx)
    status = run(checkout, "status", "--porcelain", "-uall").splitlines()
    assert len(status) == 1 and status[0].endswith(LOG), status           # no temp file came into the checkout
    assert (checkout / LOG).read_text() == "{1}\n{3}\n" and lpm.saved_note(ctx) == ""


def test_a_255_byte_file_name_still_publishes(tmp_path, monkeypatch):
    name = "_plans/mine/" + "n" * 252 + ".md"            # the file name is 255 bytes, the most allowed
    root, commits = _plan_repo(tmp_path, {}, {name: "page\n"})
    put(root, name, "page\n")                           # the same page: it is moved aside, then back
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    pub = (run(root, "rev-parse", "HEAD"), commits[0])
    out = lpm.safe_fast_forward({**PLAN_CTX, "root": str(root)}, publish=pub)
    assert out["status"] == "fast-forwarded", out
    assert (root / name).read_text() == "page\n" and not (tmp_path / "saved" / name).exists()


def test_a_put_back_that_runs_past_the_window_writes_nothing(checkout, tmp_path, monkeypatch):
    put(checkout, LOG, "{1}\n{3}\n")
    clock, real = {"now": 0.0}, lpm._both_lines

    def slow(*args):                                    # the read and the line merge use up the window
        clock["now"] = 200.0
        return real(*args)

    monkeypatch.setattr(lpm, "_both_lines", slow)
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx = {"root": str(checkout), "default": "main", "remote": "origin", "slug": "mine"}
    with pytest.raises(TimeoutError):
        lpm.safe_fast_forward(ctx, deadline=100.0, now_fn=lambda: clock["now"])
    assert not (checkout / (LOG + ".lock")).exists()
    assert (checkout / LOG).read_text() == "{1}\n{2}\n"            # git's copy; no write after the window
    assert (tmp_path / "saved" / LOG).read_text() == "{1}\n{3}\n"   # our line waits in the copy


# --- one lock over the whole kept-copy cycle ------------------------------------------------

def test_a_restore_racing_another_plans_reset_keeps_the_restored_line(checkout, tmp_path, monkeypatch):
    put(checkout, LOG, "{1}\n{4}\n")                    # plan b's line, carried over its update
    put(tmp_path / "saved-a", LOG, "{1}\n{3}\n")        # plan a's copy from a killed run
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / f"saved-{ctx['slug']}")
    read, real, out = threading.Event(), lpm._keep_copies, []

    def read_then_slow(*args, **kw):                    # b has read the list; a restores now
        read.set()
        time.sleep(0.5)
        return real(*args, **kw)

    monkeypatch.setattr(lpm, "_keep_copies", read_then_slow)
    ctx_b = {"root": str(checkout), "default": "main", "remote": "origin", "slug": "b"}
    b = threading.Thread(target=lambda: out.append(lpm.safe_fast_forward(ctx_b, deadline=time.time() + 30)))
    b.start()
    assert read.wait(10)
    lpm._restore_saved({**ctx_b, "slug": "a"}, deadline=time.time() + 20)
    b.join(30)
    assert out and out[0]["status"] == "fast-forwarded", out
    assert (checkout / LOG).read_text() == "{1}\n{2}\n{4}\n{3}\n"
    assert not (tmp_path / "saved-a" / LOG).exists()


def test_an_interrupt_inside_the_combined_log_write_keeps_checkout_only_events(tmp_path, monkeypatch):
    root, _ = _plan_repo(tmp_path, {RUN: "{e1}\n"}, {"code.py": "z\n"})
    put(root, RUN, "{e1}\n{rel}\n")                     # the queue's release event: only in the checkout
    put(tmp_path / "saved", RUN, "{e1}\n{e2}\n")
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx = {**PLAN_CTX, "root": str(root)}
    real_write = Path.write_bytes

    def torn(self, data):                               # a kill halfway through an in-place write
        if self.name == "run.ndjson":
            real_write(self, data[:3])
            raise KeyboardInterrupt()
        return real_write(self, data)

    def killed(_src, _dst):                             # a kill at the rename
        raise KeyboardInterrupt()

    with monkeypatch.context() as m:
        m.setattr(Path, "write_bytes", torn)
        m.setattr(lpm.os, "replace", killed)
        with pytest.raises(KeyboardInterrupt):
            lpm._restore_saved(ctx)
    assert (root / RUN).read_text() == "{e1}\n{rel}\n"
    assert (tmp_path / "saved" / RUN).read_text() == "{e1}\n{e2}\n"
    lpm._restore_saved(ctx)
    assert (root / RUN).read_text() == "{e1}\n{e2}\n{rel}\n" and not (tmp_path / "saved" / RUN).exists()


@pytest.mark.parametrize("which", ["list", "checkout"])
def test_a_held_lock_makes_the_restore_return_at_its_deadline(checkout, tmp_path, monkeypatch, which):
    put(checkout, LOG + ".lock", "")
    put(tmp_path / "saved", LOG, "{1}\n{3}\n")
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx = {"root": str(checkout), "default": "main", "slug": "mine"}
    lock = checkout / (LOG + ".lock") if which == "list" else lpm._checkout_lock_path(ctx)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a+b") as held:  # single-writer: the test plays the other writer
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        worker = threading.Thread(target=lpm._restore_saved, args=(ctx,), kwargs={"deadline": time.time() + 1},
                                  daemon=True)
        worker.start()
        worker.join(4)
        assert not worker.is_alive(), "the restore waited past its deadline"
    assert (checkout / LOG).read_text() == "{1}\n" and (tmp_path / "saved" / LOG).read_text() == "{1}\n{3}\n"


@pytest.mark.parametrize("other_plan", [False, True])
def test_a_kept_page_copy_after_a_kill_and_a_rewrite_does_not_stick_publishes(tmp_path, monkeypatch, other_plan):
    page = "_plans/mine/PLAN.html"
    root, commits = _plan_repo(tmp_path, {page: "v0\n"}, {page: "v1\n"})
    put(tmp_path / "origin", page, "v2\n")              # the re-made merge carries a newer page
    run(tmp_path / "origin", "commit", "-qam", "v2")
    run(root, "fetch", "-q")
    newer = run(root, "rev-parse", "origin/main")
    put(root, page, "v1\n")
    if other_plan:
        put(root, "_plans/other/x.md", "other plan\n")
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx, real, base = {**PLAN_CTX, "root": str(root)}, lpm.git, run(root, "rev-parse", "HEAD")
    monkeypatch.setattr(lpm, "git", lambda args, cwd, **kw: (_ for _ in ()).throw(KeyboardInterrupt())
                        if args[0] == "merge" else real(args, cwd, **kw))
    with pytest.raises(KeyboardInterrupt):
        _land_publish(monkeypatch, ctx, base, commits[0])
    monkeypatch.setattr(lpm, "git", real)
    assert (tmp_path / "saved" / page).read_text() == "v1\n"
    put(root, page, "v2\n")                             # the plan rewrote its page since the kill
    _land_publish(monkeypatch, ctx, base, newer)
    assert run(root, "rev-parse", "HEAD") == newer and (root / page).read_text() == "v2\n"
    assert not (tmp_path / "saved" / page).exists() and lpm.saved_note(ctx) == ""


def test_a_held_checkout_lock_parks_the_publish_at_its_deadline(tmp_path, monkeypatch):
    root, commits = _plan_repo(tmp_path, {}, {RUN: "{e1}\n"})
    monkeypatch.setattr(lpm, "_saved_dir", lambda ctx: tmp_path / "saved")
    ctx, base = {**PLAN_CTX, "root": str(root)}, run(root, "rev-parse", "HEAD")
    bounded = ll.llpub._publish_local_ref_bounded
    monkeypatch.setattr(ll.llpub, "publish", lambda mod, _plan_dir, c, b, m, **kw:
                        bounded(mod, c, b, m, 60, kw["deadline"], guard=0.0))
    lock = lpm._checkout_lock_path(ctx)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a+b") as held:  # single-writer: the test plays another plan's fast-forward
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        start = time.time()
        with pytest.raises(ll.Stop) as stop:
            ll._publish(None, ctx, base, commits[0], deadline=start + 2)
        assert stop.value.kind == "publish-timeout" and time.time() < start + 4, stop.value
    assert run(root, "rev-parse", "HEAD") == base
