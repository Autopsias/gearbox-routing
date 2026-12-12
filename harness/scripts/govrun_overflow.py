"""govrun overflow: send a long-waiting pytest job to AWS through cirun.

WHEN. A job that cannot get the slot asks `Overflow` on every poll. The wait is
estimated as (jobs ahead + 1) x the median of the last 20 recorded waits of its
class; above GOVRUN_OVERFLOW_S (default 300) the job runs as
`cirun --target pytest -- <args>` instead. Exit codes pass through. cirun's own
75 (lane unavailable) puts the job back in the queue at its original position:
the ticket is never dropped. govrun's 75 stays "queue timeout, nothing ran".

WHICH RECORDS. govrun records no held time (it is gone once the payload starts),
so the median is over `queued_seconds` of the admitted records in waits.ndjson.
With no record the estimate is 0 and nothing overflows.

ONLY WHEN SAFE. Plain pytest, `python -m pytest` or `uv run [--all-extras] pytest`; the repository's
.claude/cirun-targets.json has a `pytest` target; `--remote-ok` on the call AND
`"overflow": true` in that file; the caller stands in the target's cwd (AWS
starts there); no argument is an absolute path; no untracked, non-ignored files
(the default snapshot leaves them out); a public repository has a clean tree.
"""
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

sys.path.append(str(Path(__file__).resolve().parent.parent / "skills" / "plan-execute" / "scripts"))  # append: never shadow this folder
import safe_json as sj  # noqa: E402

from govrun_config import state_dir
from govrun_python_m import PYTHON_RE
from govrun_queue import step_aside, step_back

DEFAULT_LIMIT_S = 300
WINDOW = 20
EXIT_LANE_UNAVAILABLE = 75  # cirun: nothing ran remotely, queue locally


LOCAL_ENV = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTHONPATH", "PYTHONWARNINGS",
             "PYTHONDEVMODE", "PYTHONOPTIMIZE", "PYTHONHASHSEED")


def pytest_args(cmd):
    """pytest's own arguments when cmd is plain pytest or python -m pytest, else None. Interpreter options before -m
    (python -W error -m pytest) stay local: AWS runs the target with pytest's arguments only and would drop them.
    So does a chosen program path (.venv/bin/python -m pytest, /usr/bin/pytest): AWS runs its own interpreter."""
    program = cmd[0] if cmd and "/" not in cmd[0] else ""
    for runner in (["uv", "run", "pytest"], ["uv", "run", "--all-extras", "pytest"]):  # any other uv option stays local
        if cmd[:len(runner)] == runner:
            return list(cmd[len(runner):])
    if program in ("pytest", "py.test"):
        return list(cmd[1:])
    return list(cmd[3:]) if PYTHON_RE.match(program) and cmd[1:3] == ["-m", "pytest"] else None


def median_wait(klass):
    """Median queued seconds of the last WINDOW admitted records of this class; 0 with none."""
    try:
        lines = (state_dir() / "waits.ndjson").read_text().split("\n")
    except OSError:
        return 0.0
    waits = []
    for line in reversed(lines):
        try:
            rec = sj.load_dict(line)
            if rec["class"] == klass and rec["outcome"] == "admitted":
                waits.append(float(rec["queued_seconds"]))
        except (ValueError, KeyError, TypeError):
            continue
        if len(waits) == WINDOW:
            break
    return median(waits) if waits else 0.0


def _git(top, *args):
    cp = subprocess.run(["git", "-C", top, *args], capture_output=True, text=True)
    return cp.stdout.strip() if cp.returncode == 0 else None  # None: git failed, caller stays local


def _limit():
    try:
        return float(os.environ.get("GOVRUN_OVERFLOW_S", DEFAULT_LIMIT_S))
    except ValueError:
        return float(DEFAULT_LIMIT_S)


class Overflow:
    """Callable the queue polls: Overflow(ahead) -> exit code to leave with, or None to keep waiting."""

    def __init__(self, top, klass, key, args, public):
        self.top, self.klass, self.key, self.args, self.public = top, klass, key, args, public
        self.done = False
        self.remote_s = 0.0  # time spent inside cirun: not queue wait

    def __call__(self, ahead, ticket=None):
        if self.done or (ahead + 1) * median_wait(self.klass) <= _limit():
            return None
        self.done = True  # one attempt, one decision per job
        status = _git(self.top, "status", "--porcelain", "--untracked-files=all")
        if status is None or any(row.startswith("??") for row in status.splitlines()) or (self.public and status):
            return None
        away = step_aside(ticket) if ticket else None  # jobs behind may take a free slot meanwhile
        t0 = time.monotonic()
        try:
            code, url = self._run()
        finally:
            self.remote_s = time.monotonic() - t0
            if away:
                step_back(away, ticket)
        if code is None or code == EXIT_LANE_UNAVAILABLE:
            return None
        sys.stderr.write(f"govrun: overflow to AWS ({url})\n")
        return code

    def _run(self):
        cirun = os.environ.get("GOVRUN_CIRUN") or str(Path(__file__).with_name("cirun"))
        argv = [cirun, "--repo", self.top, "--target", "pytest", "--key", self.key, "--", *self.args]
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, text=True)  # argv array, no shell
        except OSError:
            return None, ""
        last = ""
        for line in proc.stdout or ():  # Popen(stdout=PIPE) sets it; `or ()` is for the type checker
            sys.stdout.write(line)
            last = line
        sys.stdout.flush()
        words = last.split()
        return proc.wait(), (words[-1] if words else "-")


def plan(cmd, klass, remote_ok, job):
    """An Overflow for this job, or None when it must always run locally."""
    # before any git call; AWS gets the argv only, never the caller's pytest or Python settings
    if not remote_ok or any(os.environ.get(v) for v in LOCAL_ENV):
        return None
    args = pytest_args(cmd)
    if args is None or any(a.startswith("/") or "=/" in a for a in args):
        return None
    top = _git(".", "rev-parse", "--show-toplevel")
    if not top:
        return None
    top = os.path.realpath(top)
    try:
        data = sj.load_dict((Path(top) / ".claude" / "cirun-targets.json").read_text())
        target = data["targets"]["pytest"]
        cwd = target.get("cwd", ".") if isinstance(target, dict) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if not (remote_ok and data.get("overflow") is True) or not isinstance(cwd, str):
        return None
    if os.path.realpath(os.getcwd()) != os.path.realpath(os.path.join(top, cwd)):
        return None
    ident = job.get("session_id") or str(os.getpid())
    argv_hash = hashlib.sha1("\0".join(cmd).encode()).hexdigest()
    key = hashlib.sha1(f"{top}\0{ident}\0{argv_hash}".encode()).hexdigest()[:12]
    return Overflow(top, klass, key, args, data.get("public") is True)
