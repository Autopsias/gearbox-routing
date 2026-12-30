"""The default branch as origin has it now, and git calls that cannot hang a plan."""
import contextlib
import os
import signal
import subprocess
import tempfile
import time

FETCH_SECONDS = 10
GRACE_SECONDS = 2     # after each signal to a git that is out of time


def run_git(tree, args, timeout):
    """(returncode, stdout). returncode None: git did not answer in time, so the fact is unknown."""
    if timeout <= 0:
        return None, ""
    # A file, not a pipe: a helper git started (ssh) would keep a pipe open past the time limit.
    with tempfile.TemporaryFile() as out:
        try:
            proc = subprocess.Popen(["git", "-C", str(tree), *args], stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.DEVNULL, start_new_session=True,
                                    env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"})
        except OSError:
            return None, ""
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            # TERM first: git then removes its lock files, which would stop the plan's next commit or fetch.
            for sig in (signal.SIGTERM, signal.SIGKILL):
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, sig)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=GRACE_SECONDS)
            return None, ""
        out.seek(0)
        return rc, out.read().decode("utf-8", "replace")


def main_tip(tree, branch, timeout=FETCH_SECONDS + 5):
    """(sha, fetched, date) of ``origin/<branch>`` after one fetch. When the fetch fails the known
    ref answers, and ``date`` (its newest commit) says how old it is. sha None: no such ref, or
    no answer within ``timeout``, which covers both git calls."""
    deadline = time.monotonic() + timeout
    # A hung fetch leaves a third of the budget for reading the known ref.
    rc, _ = run_git(tree, ["fetch", "--quiet", "--no-tags", "origin", branch], min(timeout * 2 / 3, FETCH_SECONDS))
    fetched = rc == 0
    rc, out = run_git(tree, ["log", "-1", "--format=%H %cI", f"refs/remotes/origin/{branch}", "--"],
                      min(5, deadline - time.monotonic()))
    if rc != 0 or not out.strip():
        return None, fetched, None
    sha, date = out.split()[:2]
    return sha, fetched, date
