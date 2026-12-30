#!/usr/bin/env python3
"""land_ff_lines.py — the shared line lists a fast-forward carries over, and its time bound.

`land_pr_merged` re-exports every name here. A line list (`LINE_LISTS`) is a file every plan run
appends to; when both sides only added lines, the fast-forward keeps both sets of lines. The
publish window (`deadline`, an epoch second) bounds every wait, the lock wait included.
Also the kept-copy helpers: `checkout_lock`, the one lock every plan takes over a shared
checkout's restore and fast-forward, and the whole-or-nothing copy write.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import shlex
import subprocess
import time
import uuid
from collections import Counter
from pathlib import Path

import land_index_merge as lim

# The shared line lists every plan run appends to.
LINE_LISTS = ("_plans_index.md", "evals/routing/outcomes.ndjson")
LOCK_POLL_S = 0.05


def _remaining(deadline, cap, now_fn=time.time):
    """Seconds left in the window, at most `cap`; TimeoutError once it has run out."""
    if deadline is None:
        return cap
    rem = float(deadline) - float(now_fn())
    if rem <= 0:
        raise TimeoutError("publish window expired during local fast-forward")
    return min(float(cap), rem)


def _both_lines(theirs, mine):
    """`theirs`, then each line `mine` holds more often than it does. Nothing is lost or doubled."""
    def lines(data):
        return [ln if ln.endswith(b"\n") else ln + b"\n" for ln in data.splitlines(keepends=True)]
    out, mine = lines(theirs), lines(mine)
    extra = Counter(mine) - Counter(out)
    for line in mine:
        if extra[line]:
            extra[line] -= 1
            out.append(line)
    return b"".join(out)


def _only_added(old, new):
    rest = iter(new.splitlines())
    return all(line in rest for line in old.splitlines())


def _take_by(fh, deadline, now_fn, what="a line-list lock"):
    """Take the lock without waiting past `deadline` (TimeoutError). The window is checked before
    each try and again once the lock is held, so no write starts after the window ran out."""
    def left():
        rem = float(deadline) - float(now_fn())
        if rem <= 0:
            raise TimeoutError(f"publish window expired waiting for {what}")
        return rem
    while True:
        left()
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            time.sleep(min(LOCK_POLL_S, left()))
            continue
        try:
            left()
        except TimeoutError:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            raise
        return


@contextlib.contextmanager
def write_lock(dest, deadline=None, now_fn=time.time):
    """The lock a writer of `dest` takes (`outcomes.py`), when that writer made one."""
    lock = Path(f"{dest}.lock")
    if not lock.is_file() or lock.is_symlink():
        if deadline is not None and float(deadline) - float(now_fn()) <= 0:
            raise TimeoutError("publish window expired before a line-list write")
        yield
        return
    with open(lock,  # path-contained: sibling of a checked path; a link is refused above
              "a+b") as fh:  # single-writer: opens the lock itself and writes no byte
        if deadline is None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        else:
            _take_by(fh, deadline, now_fn)
        yield                                     # closing the file releases the lock


@contextlib.contextmanager
def checkout_lock(path, deadline=None, now_fn=time.time):
    """The one lock over a shared checkout's kept-copy cycle: the restore of kept copies, and a
    fast-forward's read, reset, merge and put back. Every plan of the repository takes the same
    file, so no plan resets a file while another puts a line back into it. Bounded by `deadline`
    like `write_lock` (TimeoutError); with no deadline it waits."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise OSError(f"{path} is a link: the checkout lock is never taken through one")
    with open(path,  # path-contained: the repository's own plan-state dir; a link is refused above
              "a+b") as fh:  # single-writer: opens the lock itself and writes no byte
        if deadline is None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        else:
            _take_by(fh, deadline, now_fn, "the shared checkout lock")
        yield                                     # closing the file releases the lock


def in_repo(owner, data, deadline=None, now_fn=time.time):
    """Does git already hold `data` as an object reachable from a retained ref? A kept copy of a
    plan page is an earlier merge's copy of it, so a ref reaches it; an unreachable or missing
    object may be the only copy, and is kept."""
    def run(*argv, **kw):
        return subprocess.run(["git", *argv], cwd=str(owner), capture_output=True, check=False,
                              timeout=_remaining(deadline, 60, now_fn), **kw)
    try:
        oid = run("hash-object", "--stdin", input=data)
        sha = oid.stdout.decode().strip()
        if oid.returncode != 0 or not sha:
            return False
        reach = run("log", "--all", f"--find-object={sha}", "-n", "1", "--format=%H")
        return reach.returncode == 0 and bool(reach.stdout.decode().strip())
    except (subprocess.TimeoutExpired, TimeoutError):
        return False                              # not proven: the copy stays


def _keep_copies(saved, take, owner=None, deadline=None, now_fn=time.time):
    """Copy each file in `take` to `saved`: `(take, stuck)`. A copy an earlier try kept is never
    lost: the outcomes log gets the kept lines first; a copy that is the start of the file now (a
    grown event log) is superseded by it, and so is a kept plan page (not the event log) when the
    file now is the new target and git holds the kept bytes (an earlier merge's copy). Any other
    file whose kept copy differs is `stuck`, and then nothing is written. A plans index that differs
    is always `stuck`: a row more in the file now may be a row the copy deleted."""
    carried, stuck = [], []
    for path, verdict, mine, tracked in take:
        old = saved / path
        if old.is_file():
            kept = old.read_bytes()
            if path == lim.INDEX:
                stuck += [path] if kept != mine else []
            elif path in LINE_LISTS:
                mine = _both_lines(kept, mine)
            elif not mine.startswith(kept) and not _superseded(owner, path, verdict, kept, deadline, now_fn):
                stuck.append(path)
        carried.append((path, verdict, mine, tracked))
    for path, _, mine, _ in [] if stuck else carried:
        _write_copy(saved / path, mine, _tmp_dir(saved))
    return carried, stuck


def _superseded(owner, path, verdict, kept, deadline, now_fn):
    """A kept plan page an earlier merge wrote, where the checkout already holds the new target."""
    return (owner is not None and verdict == "same" and not path.endswith("run.ndjson")
            and in_repo(owner, kept, deadline, now_fn))


def _stuck_action(saved, owner, stuck):
    """The exact steps for kept copies that hold bytes found nowhere else."""
    old = saved.with_name(f"{saved.name}-old")
    moves = " && ".join(f"{shlex.join(['mkdir', '-p', str((old / p).parent)])} && "
                        f"{shlex.join(['mv', str(saved / p), str(old / p)])}" for p in stuck)
    return (f"copies of {stuck} from an earlier run wait in {saved} and hold bytes git does not. Compare each "
            f"with the file in {owner} and copy what you need into it, then move the copies out and land "
            f"again:\n  {moves}")


def _blobs(owner, path, shas, deadline, now_fn):
    """`git cat-file blob` of `path` at each sha, inside the publish window when there is one."""
    try:
        return [subprocess.run(["git", "cat-file", "blob", f"{sha}:{path}"], cwd=str(owner), capture_output=True,
                               timeout=_remaining(deadline, 120, now_fn), check=False) for sha in shas]
    except subprocess.TimeoutExpired as exc:
        if deadline is not None:
            raise TimeoutError("publish window expired reading a file to carry over") from exc
        raise


def _tmp_dir(saved):
    return saved.with_name(f"{saved.name}-tmp")


def _write_copy(dest, data, tmp_dir, deadline=None, now_fn=time.time):
    """Write `dest` whole or not at all: a temp file, fsynced, then renamed onto it. A failed
    write leaves the copy an earlier try kept as it was. The temp file sits in `tmp_dir`, beside
    `ff-saved` and never in it, so a kill before the rename leaves nothing `_restore_saved` would
    put back. Its short name never holds the file's own: a 255-byte name still fits. With
    `deadline`, the window is read after the slow flush, just before the rename (TimeoutError)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"{os.getpid()}-{uuid.uuid4().hex[:12]}.tmp"
    try:
        with open(tmp,  # path-contained: a fresh name in our own state dir
                  "xb") as fh:  # single-writer: an exclusive new file; the caller holds the run or checkout lock
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _remaining(deadline, 1, now_fn)
        os.replace(tmp,  # path-contained: our own state dir; dest is ff-saved or resolve_inside the checkout
                   dest)  # single-writer: the caller holds the run lock, or the checkout and list locks
    finally:
        tmp.unlink(missing_ok=True)
