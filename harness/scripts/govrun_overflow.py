"""govrun overflow: send a long-waiting pytest job to AWS through cirun.

WHEN. A job that cannot get the slot asks `Overflow` on every poll. The wait is the
larger of its real wait so far and an estimate, (jobs ahead + 1) x the median of the
last 20 recorded waits of its class; above GOVRUN_OVERFLOW_S (default 300) the job runs as
`cirun --target pytest -- <args>` instead. Exit codes pass through. cirun's own
75 (lane unavailable) puts the job back in the queue at its original position:
the ticket is never dropped. govrun's 75 stays "queue timeout, nothing ran".

A LONG RUN GOES AT ONCE. When the target file lists `"long_runs"` (folders, "." for a run with no path) and the call names
one of them, the job goes to AWS before it queues, also without `--remote-ok`: the list is the repository's own yes. Why: in
14 days of December 2026 only 95 hand-started runs took over 5 minutes, but they used 21 of 43 hours, and most never waited
in the queue. Five or more named test files under those folders are a long run too (owner, 2026-12-27: they used 110 of 518
test minutes on the Mac in 1.8 hours, and no folder rule saw them). hooks/governor-hook.py asks plan() and refuses such a
run when it starts without govrun. A run that selects tests (-k, --lf, -m macos_host, ...) stays; -m "not a and not b" is still the whole suite. Class `ci` stays too: a gate that falls back to
the Mac must not go back to AWS. GOVRUN_LOCAL=1 keeps one run here. `"programs"` lists the
interpreters and pytest starters, relative to the target's cwd, whose tests AWS may run.

WHICH RECORDS. govrun records no held time (it is gone once the payload starts),
so the median is over `queued_seconds` of the admitted records in waits.ndjson.
With no record the estimate is 0. The estimate alone missed a stuck holder: on
2026-12-22 one job held the slot for 2 h while the median wait was 0.4 s.

ONLY WHEN SAFE. Plain pytest or `python -m pytest`, also behind `uv run` with the options in UV_SAME or behind
`timeout N` (the AWS run has its own time limit); no setting of LOCAL_ENV, except a PYTHONPATH that repeats the
`pythonpath` of the pytest settings; the repository's
.claude/cirun-targets.json has a `pytest` target; `--remote-ok` on the call AND
`"overflow": true` in that file; the caller stands in the target's cwd (AWS
starts there); no argument is an absolute path; no untracked, non-ignored files
(the default snapshot leaves them out), except files that are no Python and that the
`only` list of the default branch would not send; a public repository has a clean tree. why_here() names the rule
that kept a long run on this Mac.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

sys.path.append(str(Path(__file__).resolve().parent.parent / "skills" / "plan-execute" / "scripts"))  # append: never shadow this folder
import safe_json as sj  # noqa: E402

from govrun_config import state_dir
from govrun_pytest_budget import peel_wrappers
from govrun_python_m import PYTHON_RE, python_m_pytest_args
from govrun_queue import order, step_aside, step_back
from govrun_reaper import note_job

DEFAULT_LIMIT_S = 300
WINDOW = 20
MANY_FILES = 5
ARGS_LIMIT = 4096  # bytes, as JSON: cirun and its workflow refuse more
EXIT_LANE_UNAVAILABLE = 75  # cirun: nothing ran remotely, queue locally


PYTEST_RE = re.compile(r"py\.?test")
LOCAL_ENV = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTHONPATH", "PYTHONWARNINGS",
             "PYTHONDEVMODE", "PYTHONOPTIMIZE", "PYTHONHASHSEED")
UV_SAME = ("--all-extras", "--frozen", "--locked", "--no-sync", "--offline")  # they add nothing that the AWS target lacks


#: These pick some of the tests, need this Mac's cache or a person, or print info without running tests: never a long run.
_SELECTS = (
    "-k", "--lf", "--last-failed", "--ff", "--failed-first", "--sw", "--stepwise",
    "--co", "--collect-only", "--collectonly", "--pdb",
    "-h", "--help", "-V", "--version", "--markers", "--fixtures", "--fixtures-per-test",
)


def is_long(args, listed):
    """True when the arguments name a folder that `long_runs` lists, no path at all while it lists ".", or many files under the list."""
    if not isinstance(listed, list) or any(a.startswith("-k") or a.split("=")[0] in _SELECTS for a in args):
        return False
    marks = [a[2:].lstrip("=") or b for a, b in zip(args, [*args[1:], ""]) if a.startswith("-m")]
    if not all(re.fullmatch(r"not \w+( and not \w+)*", m.strip()) for m in marks):  # -m macos_host picks tests that AWS skips
        return False
    words = [a for a in args if not a.startswith("-")]
    named = {os.path.normpath(a) for a in words if os.path.exists(a.split("::")[0])}
    if any(("/" in a or ".py" in a) and not os.path.exists(a.split("::")[0]) for a in words):  # a mistyped path is no whole run
        return False
    folders = {os.path.normpath(p) for p in listed if isinstance(p, str)}
    files = [a for a in named if a.endswith(".py")]
    many = len(files) >= MANY_FILES and all(any(d == "." or f.startswith(d + "/") for d in folders) for f in files)
    return many or bool((named or {"."}) & folders)


def without_workers(args):
    """args without `-n 4`, `-n4`, `-n auto`: the caller's number is this Mac's budget. `-n 0` (one after another) stays."""
    kept, skip = [], False
    for arg, following in zip(args, [*args[1:], ""]):
        if skip:
            skip = False
        elif arg in ("-n", "--numprocesses") and following != "0":
            skip = True
        elif not re.fullmatch(r"(-n|--numprocesses)=?([1-9]\d*|auto|logical)", arg):
            kept.append(arg)
    return kept


def pytest_args(cmd, programs=()):
    """pytest's own arguments when cmd is plain pytest or python -m pytest, else None. Interpreter options before -m
    (python -W error -m pytest) stay local: AWS runs the target with pytest's arguments only and would drop them.
    -B is no such option: it only stops the .pyc files. A chosen program path (.venv/bin/python -m pytest,
    /usr/bin/pytest) stays local too, because AWS runs its own interpreter, unless `programs` names it."""
    full = lambda p: os.path.abspath(os.path.expanduser(p))  # noqa: E731
    if len(cmd) > 2 and cmd[0] in ("timeout", "gtimeout") and re.fullmatch(r"\d+[smh]?", cmd[1]):
        cmd = cmd[2:]
    if cmd[:2] == ["uv", "run"]:  # any other uv option stays local
        cmd = cmd[2:]
        while cmd and cmd[0] in UV_SAME:
            cmd = cmd[1:]
    if cmd and "/" in cmd[0] and full(cmd[0]) in {full(p) for p in programs if isinstance(p, str)}:
        cmd = ["python" if os.path.basename(cmd[0]).startswith("python") else "pytest", *cmd[1:]]
    if cmd[1:2] == ["-B"]:
        cmd = [cmd[0], *cmd[2:]]
    program = cmd[0] if cmd and "/" not in cmd[0] else ""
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


def _a_new_file_counts(top):
    """False only when the trusted settings list what may leave (`only`) and no new file is on that list or can
    hold a test (.py): AWS never gets the other files, so a run there misses no test. An error counts as yes: the run stays here."""
    try:
        import cirun_only                # here: few jobs get this far
        return cirun_only.new_files_that_count(top) != []
    except Exception:  # noqa: BLE001 - boundary: settings that cannot be read never send a run away
        return True


def _limit():
    try:
        return float(os.environ.get("GOVRUN_OVERFLOW_S", DEFAULT_LIMIT_S))
    except ValueError:
        return float(DEFAULT_LIMIT_S)


class Overflow:
    """Callable the queue polls: Overflow(ahead) -> exit code to leave with, or None to keep waiting."""

    def __init__(self, top, klass, key, args, public, long_run=False, allowed=True, job=None):
        self.top, self.klass, self.key, self.args, self.public, self.long_run = top, klass, key, args, public, long_run
        self.allowed = allowed    # False: only a click of the owner on Run Board sends this job
        self.job = job            # its record says on Run Board that AWS runs it, or why AWS did not take it
        self.done = False
        self.t0 = time.monotonic()
        self.remote_s = 0.0  # time spent inside cirun: not queue wait

    def __call__(self, ahead, ticket=None):
        waited = time.monotonic() - self.t0
        asked = ticket is not None and ticket.stem in order()["aws"]
        if self.done or not (self.allowed or asked):
            return None
        if not (self.long_run or asked) and max(waited, (ahead + 1) * median_wait(self.klass)) <= _limit():
            return None
        self.done = True  # one attempt, one decision per job
        say = lambda **facts: note_job(self.job, **facts) if self.job else None  # noqa: E731
        status = _git(self.top, "status", "--porcelain", "--untracked-files=all")
        if status is None or (self.public and status) or (
                any(row.startswith("??") for row in status.splitlines()) and _a_new_file_counts(self.top)):
            if self.long_run:
                sys.stderr.write("govrun: a long run, but it stays on this Mac: git add the new files to send it to AWS\n")
            say(aws=False, aws_refused="its folder has changes that are not in Git")
            return None
        say(waits_for="aws")
        away = step_aside(ticket) if ticket else None  # jobs behind may take a free slot meanwhile
        t0 = time.monotonic()
        try:
            code, url = self._run()
        finally:
            self.remote_s = time.monotonic() - t0
            if away:
                step_back(away, ticket)
        if code is None or code == EXIT_LANE_UNAVAILABLE:
            say(aws=False, aws_refused="AWS could not start it")
            return None
        sys.stderr.write(f"govrun: overflow to AWS ({url})\n")
        if self.long_run:
            sys.stderr.write("govrun: AWS skips tests that need this Mac; GOVRUN_LOCAL=1 runs all of them here\n")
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


def _may_go_at_once(klass):
    return klass == "interactive" and not (os.environ.get("GOVRUN_LOCAL") or os.environ.get("GITHUB_ACTIONS"))


def _same_path():
    """True when PYTHONPATH only repeats folders that the pytest settings of this checkout add by themselves: AWS has them too."""
    import tomllib
    try:
        listed = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"]["pythonpath"]
        known = {os.path.realpath(p) for p in (listed.split() if isinstance(listed, str) else listed)}
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return all(os.path.realpath(p) in known for p in os.environ["PYTHONPATH"].split(os.pathsep) if p)


def _own_setting():
    """The caller's pytest or Python setting that AWS would drop, or None. Ask it in the target's cwd."""
    return next((v for v in LOCAL_ENV if os.environ.get(v) and not (v == "PYTHONPATH" and _same_path())), None)


def _settings():
    """(checkout, its cirun-targets.json, its pytest target), or None when AWS takes no tests of this repository or
    the caller stands outside the target's cwd."""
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
    if data.get("overflow") is not True or not isinstance(cwd, str):
        return None
    if os.path.realpath(os.getcwd()) != os.path.realpath(os.path.join(top, cwd)):
        return None
    return top, data, target


def _args(cmd, data):
    programs = data.get("programs")
    return pytest_args(cmd, programs if isinstance(programs, list) else ())


def _bad_args(args):
    """Why AWS cannot take these arguments, or ""."""
    if any(a.startswith("/") or "=/" in a for a in args):
        return "an argument is a full path; name it from this folder"
    return "its arguments are too long" if len(json.dumps(args).encode()) > ARGS_LIMIT else ""


def why_here(cmd, klass):
    """Why a long run that plan() refused stays on this Mac, or "": no long run, the caller's own choice (GOVRUN_LOCAL,
    class ci), or a repository without AWS tests. Without this line nobody saw the 13 runs that a `timeout` or a
    `uv run python` in front kept here in 3 days of December 2026."""
    if not PYTEST_RE.search(" ".join(cmd)) or not _may_go_at_once(klass) or not (found := _settings()):
        return ""
    args, words = _args(cmd, found[1]), peel_wrappers(cmd)[0]
    known = args is not None
    if not known:
        args = words[1:] if words and os.path.basename(words[0]) in ("pytest", "py.test") else (
            python_m_pytest_args(words) if words and PYTHON_RE.match(os.path.basename(words[0])) else None)
    if args is None or not is_long(args, found[1].get("long_runs")):
        return ""
    if not known:
        return f"AWS cannot copy how it starts ({os.path.basename(cmd[0])}); start it as `pytest` or `uv run pytest`, or list its program in .claude/cirun-targets.json"
    if var := _own_setting():
        return f"{var} is set, and AWS would run without it"
    return _bad_args(args)


def plan(cmd, klass, remote_ok, job):
    """An Overflow for this job, or None when it must always run locally."""
    # before any git call; AWS gets the argv only, never the caller's pytest or Python settings
    may_go_at_once = _may_go_at_once(klass)
    if not PYTEST_RE.search(" ".join(cmd)) or not (remote_ok or may_go_at_once) or not (found := _settings()) or _own_setting():
        return None
    top, data, target = found
    args = _args(cmd, data)
    if args is None or _bad_args(args):
        return None
    long_run = may_go_at_once and is_long(args, data.get("long_runs"))
    if "-n" in (target.get("argv") or ()):  # the target sets the worker count for its own machine
        args = without_workers(args)
    ident = job.get("session_id") or str(os.getpid())
    argv_hash = hashlib.sha1("\0".join(cmd).encode()).hexdigest()
    key = hashlib.sha1(f"{top}\0{ident}\0{argv_hash}".encode()).hexdigest()[:12]
    return Overflow(top, klass, key, args, data.get("public") is True, long_run, remote_ok or long_run, job)
