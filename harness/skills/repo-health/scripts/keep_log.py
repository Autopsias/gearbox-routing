"""The record of the weekly job and its run lock, both in ~/.gearbox-state/keep.

log.ndjson is append-only and written under a lock. A row tells what happened; it never proves anything.
One line that cannot be read makes the whole record unreadable (LogError), never empty.
"""
import contextlib
import fcntl
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from common import loads

DIR = Path.home() / ".gearbox-state" / "keep"
LIFE = timedelta(hours=5)
KINDS = ("run_start", "part_done", "opened", "proof", "review", "merge_intent", "merge_result",
         "main_result", "revert", "stop", "stop_end", "update_asked", "run_end",
         "doc_read", "faults_searched", "docs_listed", "faults_listed")


class LogError(ValueError):
    pass


class LockError(ValueError):
    pass


def now():
    return datetime.now(timezone.utc)


@contextlib.contextmanager
def write_lock():
    DIR.mkdir(parents=True, exist_ok=True)
    with open(DIR / "write.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield


def read():
    """Every row. No file is an empty record; a file that cannot be read in full raises LogError."""
    try:
        text = (DIR / "log.ndjson").read_bytes().decode("utf-8")
        if not text:
            return []
        lines = text.split("\n")
        if lines.pop() != "":
            raise ValueError("the last line is cut")
        rows = [loads(line) for line in lines]
        if not all(isinstance(r, dict) and r.get("kind") in KINDS and isinstance(r.get("at"), str) for r in rows):
            raise ValueError("a line is not a row")
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError) as error:
        raise LogError(f"the record cannot be read: {error}") from None
    return rows


def _write(kind, fields):
    if kind not in KINDS:
        raise ValueError(f"unknown row kind {kind!r}")
    line = json.dumps({"kind": kind, "at": now().isoformat(), **fields}) + "\n"
    with open(DIR / "log.ndjson", "a+b") as log:  # single-writer: every caller of _write holds write_lock()
        end = log.seek(0, os.SEEK_END)
        if end:
            log.seek(end - 1)
            if log.read(1) != b"\n":        # a cut line: no JSON ends in ")", so it stays unreadable for ever
                line = " (cut)\n" + line
        log.write(line.encode("utf-8"))


def append(kind, **fields):
    with write_lock():
        _write(kind, fields)


def _holder():
    """The run lock as a dict, None when free. A lock file that cannot be read raises LockError."""
    try:
        held = loads((DIR / "run.lock").read_text(encoding="utf-8"))
        datetime.fromisoformat(held["end"]) > now()
        held["token"], held["started"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise LockError(f"the run lock cannot be read ({error}); a person runs start --take-over") from None
    return held


@contextlib.contextmanager
def running(token):
    """Hold for the whole of a command that acts. While it is held the run cannot end and no run can start,
    also not with --take-over, so the run keeps the lock even when its end passes. Yields the run lock."""
    DIR.mkdir(parents=True, exist_ok=True)
    with open(DIR / "busy.lock", "a") as busy:
        fcntl.flock(busy, fcntl.LOCK_SH)
        yield check(token)


@contextlib.contextmanager
def one_merge():
    """Hold from the count of the merges to the end of the merge: two at once would both see the same count."""
    with open(DIR / "merge.lock", "a") as merging:
        try:
            fcntl.flock(merging, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockError("another merge of this run is still working; wait for it") from None
        yield


@contextlib.contextmanager
def one_review(wait):
    """One reviewer at a time on this machine; LockError when the turn does not come within `wait` seconds."""
    DIR.mkdir(parents=True, exist_ok=True)
    with open(DIR / "review.lock", "a") as held:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise LockError(f"another review still works after {wait:g} s; try again later") from None
                time.sleep(min(2, wait))
        yield


@contextlib.contextmanager
def _idle():
    """For a change of the run lock: refused while a command holds it through running()."""
    with write_lock(), open(DIR / "busy.lock", "a") as busy:
        try:
            fcntl.flock(busy, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockError("a command of the last run is still working; wait for it or stop it") from None
        yield


def start(take_over=False):
    """Take the run lock and write run_start. Returns the lock: token, started, end."""
    with _idle():
        if not take_over:
            held = _holder()
            if held and datetime.fromisoformat(held["end"]) > now():
                raise LockError(f"another run holds the lock until {held['end']}")
        started = now()
        lock = {"token": secrets.token_hex(16), "started": started.isoformat(),
                "end": (started + LIFE).isoformat()}
        fresh = DIR / "run.lock.new"
        fresh.write_text(json.dumps(lock), encoding="utf-8")  # single-writer: write_lock() is held
        os.replace(fresh, DIR / "run.lock")  # single-writer: write_lock() is held
        _write("run_start", {"run": lock["token"][:8], "take_over": take_over})
    return lock


def _check(token):
    held = _holder()
    if not held or not token or held["token"] != token:
        raise LockError("this run token does not hold the lock")
    if datetime.fromisoformat(held["end"]) <= now():
        raise LockError(f"the lock of this run ended at {held['end']}")
    return held


def check(token):
    with write_lock():
        return _check(token)


def _merged(run):
    """Merges of this run, without the ones that take a merge back. None: the record cannot be read."""
    try:
        rows = read()
    except LogError:
        return None                 # the lock must still be freed
    start = max(n for n, r in enumerate(rows) if r["kind"] == "run_start" and r["run"] == run)
    back = {(r["repo"], r["by"]) for r in rows if r["kind"] == "revert" and r.get("by")}
    return len({(r["repo"], r["pr"]) for r in rows[start:]
                if r["kind"] == "merge_result" and r["result"] == "merged"} - back)


def end(token, **counts):
    """Write run_end and free the lock. Nothing else frees it: each command is its own process."""
    with _idle():
        _check(token)
        _write("run_end", {"run": token[:8], "merged": _merged(token[:8]), **counts})
        (DIR / "run.lock").unlink()
