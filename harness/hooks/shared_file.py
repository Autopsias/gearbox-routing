#!/usr/bin/env python3
"""shared_file — append to a capped file that many processes share, without losing lines or breaking the cap.

Standard library only. Hooks import it lazily inside their own try, so a missing helper drops one line and
never changes a decision. The lock is flock on a SIDECAR "<path>.lock", never on the capped file itself:
the trim swaps the file with os.replace, so a lock on the old inode would protect nothing.
A line dropped because the lock was slow or failed is counted in "<path>.drops" (NDJSON, reason field).
"""
import fcntl
import json
import os
import signal
import stat
import tempfile
import time

DROPS_MAX = 64 * 1024


class _Timeout(Exception):
    pass


def _alarm(signum, frame):
    raise _Timeout()


def _lock(path, wait_s):
    """Take LOCK_EX on <path>.lock within wait_s. Returns the fd; raises _Timeout or OSError."""
    fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            old = signal.signal(signal.SIGALRM, _alarm)
        except ValueError:  # not the main thread: one non-blocking try (polling starves writers)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise _Timeout()
            return fd
        prev = signal.setitimer(signal.ITIMER_REAL, wait_s)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)
            if prev[0] > 0:  # give the caller's own timer back (it paused for up to wait_s)
                signal.setitimer(signal.ITIMER_REAL, prev[0], prev[1])
        return fd
    except BaseException:
        os.close(fd)
        raise


def _count_drop(path, nbytes, reason):
    try:
        drops = path + ".drops"
        fd = os.open(drops, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode) and os.fstat(fd).st_size < DROPS_MAX:
                row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "pid": os.getpid(), "bytes": nbytes, "reason": reason}
                os.write(fd, (json.dumps(row) + "\n").encode())
        finally:
            os.close(fd)
    except BaseException:  # noqa: BLE001 — counting must never raise
        pass


def _open_regular(path, flags):
    # O_NONBLOCK + O_NOFOLLOW + S_ISREG: a FIFO or a symlink must fail fast, never hang the hook
    fd = os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("not a regular file")
    return fd


def _rotate_append(path, data, cap):
    """Past cap, move the file to <path>.1, then append; a torn last line is ended first."""
    try:
        if os.stat(path).st_size > cap:
            os.replace(path, path + ".1")
    except FileNotFoundError:
        pass
    fd = _open_regular(path, os.O_RDWR | os.O_APPEND | os.O_CREAT)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data
        if os.write(fd, data) != len(data):
            raise OSError("write cut short: " + path)
        return "written"
    finally:
        os.close(fd)


def _write_locked(path, data, cap, rule):
    if rule == "rotate":
        return _rotate_append(path, data, cap)
    fd = _open_regular(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    try:
        size = os.fstat(fd).st_size
        if rule == "refuse":
            if size + len(data) > cap:
                return "refused"
            os.write(fd, data)
            return "written"
        os.write(fd, data)
        size += len(data)
        if size > cap:
            keep = cap // 2  # never read more than this, whatever the file's real size
            fr = _open_regular(path, os.O_RDONLY)
            try:
                tail = os.pread(fr, keep, max(size - keep, 0))
            finally:
                os.close(fr)
            tail = tail[tail.find(b"\n") + 1:]  # drop the partial first line
            if not tail.endswith(data):  # old content had no line breaks: keep the new data
                tail = data
            tmp, name = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".trim-")
            try:
                os.write(tmp, tail)
                os.fchmod(tmp, stat.S_IMODE(os.fstat(fd).st_mode))
                os.close(tmp)
                tmp = None
                os.replace(name, path)
            except BaseException:
                if tmp is not None:
                    os.close(tmp)
                try:
                    os.unlink(name)
                except OSError:
                    pass
                raise
        return "written"
    finally:
        os.close(fd)


def append_capped(path, data, cap, rule="refuse", wait_s=0.5, on_timeout="drop"):
    """Append bytes to path under a sidecar lock. rule: "refuse" (write nothing if it would pass cap),
    "drop_oldest_half", or "rotate" (a file already past cap moves to <path>.1 first). Returns "written", "refused" or "dropped". on_timeout="raise" for scripts."""
    path = str(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    try:
        lock_fd = _lock(path, wait_s)
    except _Timeout:
        if on_timeout == "raise":
            raise TimeoutError("lock wait over " + str(wait_s) + " s: " + path)
        _count_drop(path, len(data), "lock-timeout")
        return "dropped"
    except OSError:
        if on_timeout == "raise":
            raise
        _count_drop(path, len(data), "unlocked")  # no flock here: write as before, and count it
        return _write_locked(path, data, cap, rule)
    try:
        return _write_locked(path, data, cap, rule)
    finally:
        os.close(lock_fd)
