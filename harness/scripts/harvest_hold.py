#!/usr/bin/env python3
"""Run `gearbox harvest`/`deploy`'s push only while no land holds the repo.

A push moves main and voids the owner's approval of a land candidate (2026-11-30: commit f6441063
reached main during a land and cost one more 50-minute gate run). So this waits, inside ONE monotonic
--timeout, while merge_when_green.land_hold (pointer in ~/.gearbox-state/land-holds) shows a live hold, then takes
the repo's hold mutex (the flock a land takes in land_reservation._held before it starts a lease or a
reservation: `<owner>__<repo>.hold.lock.mutex` in the hold folder, created here if missing), re-reads the
hold under it, and pushes with it held. A land that starts between the read and the push waits for the push
(worst case: --push-timeout seconds, default 120; plan-isolation-contract §17.5.1).

Exit: the push's own code | 75 deferred (nothing pushed): a live hold, the deadline passed, or the mutex
could not be opened or locked. The reason and the hold owner are printed. Only an unreadable hold file or an
origin that names no GitHub repo fails open, and each prints one line saying so.
Usage: harvest_hold.py [--git-dir DIR] [--repo owner/repo] [--timeout S] [--poll S] [--push-timeout S] -- git -C DIR push
"""
import argparse
import contextlib
import fcntl
import importlib.util
import os
import re
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("merge_when_green", os.path.join(HERE, "merge_when_green.py"))
assert _spec is not None and _spec.loader is not None
mwg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mwg)

DEFER = 75
_now, _sleep = time.monotonic, time.sleep   # one deadline on a clock a wall-clock jump cannot move


def _mutex_path(repo):
    d = os.environ.get("LAND_HOLD_DIR") or os.path.expanduser("~/.gearbox-state/land-holds")
    name = "__".join(re.sub(r"[^A-Za-z0-9._-]", "_", s) for s in repo.split("/", 1))
    return os.path.join(d, f"{name}.hold.lock.mutex")


def _lock(stack, repo, deadline, poll=1):
    """Take the repo's hold mutex. None when held, else the reason it could not be taken (then defer)."""
    path = _mutex_path(repo)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        f = stack.enter_context(open(path, "a"))
    except OSError as e:
        return f"cannot open {path} ({e})"
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return None
        except BlockingIOError:
            if _now() >= deadline:
                return f"the land lock of {repo} stayed busy"
            _sleep(poll)
        except OSError as e:
            return f"cannot lock {path} ({e})"


def _hold(repo):
    """The live hold or None. A hold file that cannot be read fails open, and says so."""
    mwg.land_hold.error = None
    hold = mwg.land_hold(repo)
    err = getattr(mwg.land_hold, "error", None)
    if err is not None and not isinstance(err, FileNotFoundError):
        print(f"harvest: hold of {repo} unreadable ({err!r}); treating it as no hold", flush=True)
    return hold


def _defer(why):
    print(f"harvest: DEFERRED, {why}; nothing pushed. The commit is local; run `gearbox deploy` to push it.", flush=True)
    return DEFER


def guarded_push(repo, push, timeout, poll=10):
    """Run push() once no land hold is live and the repo's hold mutex is ours. Returns push()'s code, or DEFER."""
    deadline = _now() + timeout
    while True:
        hold = _hold(repo)
        if hold is None:
            with contextlib.ExitStack() as stack:
                if why := _lock(stack, repo, deadline):
                    return _defer(why)
                if _now() > deadline:   # a late wakeup: the mutex came after the time ran out
                    return _defer("the wait ended before the lock was taken")
                if (hold := _hold(repo)) is None:
                    return push()
        if _now() >= deadline:
            return _defer(f"land hold of {hold['plan']} ({hold['reason']}) still live, ends {hold['expires_at']}")
        left = int(deadline - _now())
        print(f"harvest: waiting for the land hold of {hold['plan']} ({hold['reason']}), ends "
              f"{hold['expires_at']}; {left}s of wait left", flush=True)
        _sleep(max(1, min(poll, deadline - _now())))


def _parse_origin_repo(url):
    """Normalize a GitHub/SSH remote URL to ``owner/repo``, or None for local filesystem paths."""
    url = url.strip()
    if "://" in url:
        m = re.match(r"^(?:https?|ssh|git)://[^/]+/([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    elif ":" in url and not url.startswith(("/", ".")):
        m = re.match(r"^(?:[^/@:]+@)?[^/@:]+:/?([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    else:
        m = re.search(r"(?:^|/)github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    return f"{m.group(1)}/{m.group(2)}" if m else None


def _repo_of(git_dir):
    r = subprocess.run(["git", "-C", git_dir, "remote", "get-url", "origin"], capture_output=True, text=True)
    return _parse_origin_repo(r.stdout) if not r.returncode else None


def _kill_group(pid, sig):
    try:
        os.killpg(pid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _run_cmd(cmd, timeout):
    proc = subprocess.Popen(cmd, start_new_session=True)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        _kill_group(proc.pid, signal.SIGKILL)
        proc.wait()
        end = time.monotonic() + 2.0
        while _kill_group(proc.pid, 0) and time.monotonic() < end:
            time.sleep(0.05)
        print(f"harvest: push timed out after {timeout}s", flush=True)
        return 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--git-dir", default=".")
    ap.add_argument("--repo")
    ap.add_argument("--timeout", type=int, default=500)    # under the 540 s a dispatched agent or Bash call survives
    ap.add_argument("--poll", type=int, default=30)
    ap.add_argument("--push-timeout", type=int, default=120)
    ap.add_argument("cmd", nargs="+")
    a = ap.parse_args(argv)

    def run():
        return _run_cmd(a.cmd, a.push_timeout)

    repo = a.repo or _repo_of(a.git_dir)
    if repo is None:
        print(f"harvest: origin of {a.git_dir} is not a github.com owner/repo; the land-hold guard is off for this push", flush=True)
        return run()
    return guarded_push(repo, run, a.timeout, a.poll)


if __name__ == "__main__":
    sys.exit(main())
