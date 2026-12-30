"""cirun helpers: input grammar, run ledger, snapshot, target file, workflow-trigger check, result parsing.

Contract: docs/reference_cirun_contract.md. Python stdlib only; YAML comes from PyYAML when importable, else from ruby
(macOS ships it). Section numbers in comments are the contract's.
"""
import fcntl
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cirun_result import clean_text, ids_incomplete, junit_failed, shard_log  # noqa: F401 - re-exported: cirun and the tests read them from here

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
ATTEMPT_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$")
WORKFLOW_RE = re.compile(r"^[A-Za-z0-9_.-]+\.ya?ml$")
TARGET_FILE = ".claude/cirun-targets.json"
TERMINAL = {"passed", "failed", "superseded", "timeout", "unavailable", "error", "interrupted", "swept"}
RANK = {"pushing": 0, "pushed": 1, "dispatched": 2, "running": 3}
EXIT_STATUS = {0: "passed", 1: "failed", 2: "error", 3: "superseded", 70: "error", 75: "unavailable",
               124: "timeout", 130: "interrupted"}


def no_password(text):
    """`text` with the user and password of each address hidden: a remote can carry a token."""
    return re.sub(r"(://)[^/\s'\"]*@", r"\1***@", text)


RUNNER = re.compile(r"^(    runs-on: )(.*)$", re.M)  # the machine of each job in the workflow; "runs-on=..." is a RunsOn machine on AWS


def on_aws(workflow):
    """False only when every job of this workflow text names another machine. A text without a label counts as AWS, so the cost limit holds."""
    labels = [label for _, label in RUNNER.findall(workflow)]
    return not labels or any(x.startswith("runs-on=") for x in labels)


class Fail(Exception):
    """A defined outcome: exit code plus reason (contract section 2)."""

    def __init__(self, code, reason, msg=""):
        msg = no_password(msg)
        super().__init__(msg or reason)
        self.code, self.reason, self.msg = code, reason, msg


def now():
    return datetime.now(timezone.utc)


def sleep(s):  # module-level so tests can swap the clock
    import time
    time.sleep(s)


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def attempt_time(attempt):
    return datetime.strptime(attempt.split("-")[0], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def clean_env(extra=None):
    # A pre-push hook that calls cirun carries GIT_DIR/GIT_INDEX_FILE; they would point git at the wrong index.
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE")}
    env.update(extra or {})
    return env


def run(cmd, cwd=None, env=None, merge=False, timeout=600):
    return subprocess.run(cmd, cwd=cwd, env=env or clean_env(), text=True, timeout=timeout, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT if merge else subprocess.PIPE)


SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def ignore_signals():
    for s in SIGNALS:
        signal.signal(s, signal.SIG_IGN)


@contextmanager
def shielded():
    """Ignore SIGINT, SIGTERM and SIGHUP inside the block (main thread only; elsewhere signals cannot arrive)."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    old = [(s, signal.signal(s, signal.SIG_IGN)) for s in SIGNALS]
    try:
        yield
    finally:
        for s, h in old:
            signal.signal(s, h)


def git(top, *args, env=None):
    cp = run(["git", *args], cwd=top, env=env)
    if cp.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed ({cp.returncode}): {cp.stderr.strip()}")
    return cp.stdout.strip()


# ---- destination (section 6; AF1 item 2) ----
_SLUG = [re.compile(p) for p in (
    r"^https://(?:[^/@]+@)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$",
    r"^(?:ssh://)?git@github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")]


def parse_slug(url):
    for rx in _SLUG:
        m = rx.match(url.strip())
        if m:
            return f"{m.group(1)}/{m.group(2)}"
    return None


def remote(top):
    """The git remote that cirun uses: `git config cirun.remote`, else origin (cirun_remote.py says why)."""
    return run(["git", "config", "--get", "cirun.remote"], cwd=top).stdout.strip() or "origin"


# ---- ledger (section 8; AF1 item 3: identity = slug + lower-cased key) ----
def state_dir():
    return Path(os.environ.get("GOVRUN_STATE_DIR") or Path.home() / ".machine-governor")


def proc_start(pid):
    """The process start time as ps prints it, or None. A recycled pid has another start time."""
    try:
        cp = run(["ps", "-o", "lstart=", "-p", str(int(pid))])
    except (TypeError, ValueError, OSError):
        return None
    return cp.stdout.strip() or None if cp.returncode == 0 else None


def pid_alive(pid, start=None):
    """With a recorded start time, a pid that now belongs to another process counts as dead."""
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return start is None or proc_start(pid) == start


def terminate(rec):
    """SIGTERM the process a ledger record names, but only if it is still that process (same pid and start time)."""
    if rec.get("pid") and rec.get("pid_start") and rec["pid"] != os.getpid() and pid_alive(rec["pid"], rec["pid_start"]):
        try:
            os.kill(int(rec["pid"]), signal.SIGTERM)
        except OSError:
            pass


class Ledger:
    def __init__(self, slug, key):
        self.slug, self.key = slug, key.lower()
        self.dir = state_dir() / "cirun" / slug.lower().replace("/", "__") / self.key

    @contextmanager
    def lock(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / ".lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def path(self, attempt):
        return self.dir / f"{attempt}.json"

    def read(self, attempt):
        try:
            return json.loads(self.path(attempt).read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return None

    def _write(self, attempt, rec):
        tmp = self.path(attempt).with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, indent=1))
        os.replace(tmp, self.path(attempt))

    def update(self, attempt, **kw):
        """Read-modify-write under the key lock; status only moves forward. Never clobbers superseded_by."""
        with self.lock():
            rec = self.read(attempt) or {}
            cur, new = rec.get("status"), kw.get("status")
            if new is not None and cur is not None and (cur in TERMINAL or (new not in TERMINAL and RANK[new] < RANK[cur])):
                kw.pop("status")
            rec.update(kw)
            self._write(attempt, rec)
            return rec

    def attempts(self):
        return sorted(p.stem for p in self.dir.glob("*.json") if ATTEMPT_RE.match(p.stem)) if self.dir.is_dir() else []

    def new_attempt(self, base):
        """Section 6 step 1: take an id under the lock whose second is later than every id already here."""
        for _ in range(10):
            with self.lock():
                ts = now().strftime("%Y%m%dT%H%M%SZ")
                if ts > max((a.split("-")[0] for a in self.attempts()), default=""):
                    a = f"{ts}-{secrets.token_hex(3)}"
                    self._write(a, {**base, "attempt": a, "status": "pushing"})
                    return a
            sleep(1)
        raise Fail(70, "internal", "attempt ids: clock is behind an existing attempt")

    def supersede_older(self, attempt, sha):
        """Step 6: mark every live, non-terminal OLDER attempt. Returns [(attempt, record)]. Never marks a newer one."""
        hit = []
        with self.lock():
            for a in self.attempts():
                rec = self.read(a)
                if a < attempt and rec and rec.get("status") not in TERMINAL and pid_alive(rec.get("pid"), rec.get("pid_start")):
                    rec["superseded_by"] = {"key": self.key, "attempt": attempt, "sha": sha}
                    self._write(a, rec)
                    hit.append((a, rec))
        return hit

    def newer_pushed(self, attempt):
        """A newer attempt that really pushed (so a cancel can be its doing). One that never pushed does not count."""
        for a in self.attempts():
            rec = self.read(a) or {}
            if a > attempt and (rec.get("status") in ("pushed", "dispatched", "running")
                                or (rec.get("status") in TERMINAL and rec.get("cleanup") in ("done", "pending"))):
                return True
        return False


# ---- snapshot (section 6 step 2) ----
def snapshot(top, key, attempt, include_untracked):
    """Commit the working tree without touching HEAD, the real index or the tree: private index copy + commit-tree."""
    idx = git(top, "rev-parse", "--path-format=absolute", "--git-path", "index")
    fd, tmp = tempfile.mkstemp(prefix="cirun-index-")
    os.close(fd)
    try:
        if os.path.exists(idx):
            shutil.copy2(idx, tmp)  # with its mtime: git re-reads a same-size file changed in the second of the index write only if the index is that old
        else:
            os.unlink(tmp)  # unborn index: let git start empty
        env = clean_env({"GIT_INDEX_FILE": tmp, "GIT_AUTHOR_NAME": "cirun", "GIT_AUTHOR_EMAIL": "cirun@localhost",
                         "GIT_COMMITTER_NAME": "cirun", "GIT_COMMITTER_EMAIL": "cirun@localhost"})
        git(top, "add", "-A" if include_untracked else "-u", env=env)
        tree = git(top, "write-tree", env=env)
        return git(top, "-c", "commit.gpgsign=false", "commit-tree", tree, "-p", "HEAD", "-m", f"cirun {key} {attempt}", env=env)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---- target file (section 3) ----
def _int_in(v, lo, hi):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _bad(msg):
    return Fail(2, "bad_target_file", msg)


def _check_target(k, t):
    if not isinstance(t, dict):
        raise _bad(f"target {k}: not an object")
    argv = t.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise _bad(f"target {k}: argv must be a non-empty list of strings")
    cwd = t.get("cwd", ".")
    if not isinstance(cwd, str) or cwd.startswith("/") or ".." in Path(cwd).parts:
        raise _bad(f"target {k}: cwd must be relative with no .. segment")
    if not _int_in(t.get("shards", 1), 1, 8) or not _int_in(t.get("timeout", 1800), 60, 7200):
        raise _bad(f"target {k}: shards must be 1-8 and timeout 60-7200")
    if t.get("report", "none") not in ("pytest", "none"):
        raise _bad(f"target {k}: report must be pytest or none")
    if t.get("sharded_by", "pytest") not in ("pytest", "script") or (t.get("sharded_by") == "script" and t.get("report", "none") != "none"):
        raise _bad(f"target {k}: sharded_by must be script (with report none) or pytest")
    if t.get("shards", 1) > 1 and t.get("report", "none") != "pytest" and t.get("sharded_by") != "script":
        raise _bad(f"target {k}: shards > 1 needs report pytest, or sharded_by script")


def _check_header(text):
    try:
        obj = json.loads(text)
    except (TypeError, ValueError) as e:
        raise _bad(f"{TARGET_FILE} is not valid JSON: {e}")
    if not isinstance(obj, dict) or obj.get("version") != 1 or isinstance(obj.get("version"), bool):
        raise _bad("version must be 1")
    wf = obj.get("workflow", "cirun.yml")
    if not isinstance(wf, str) or not WORKFLOW_RE.match(wf):
        raise _bad("workflow must match ^[A-Za-z0-9_.-]+\\.ya?ml$")
    if not isinstance(obj.get("public", False), bool):
        raise _bad("public must be a JSON boolean")
    targets = obj.get("targets")
    if not isinstance(targets, dict) or not targets or any(not NAME_RE.match(str(k)) for k in targets):
        raise _bad("targets must be a non-empty object with valid names")
    return obj, wf, targets


def check_targets(text, name):
    """Parse and validate the target file text; returns (workflow, public, target dict with defaults)."""
    obj, wf, targets = _check_header(text)
    for k, t in targets.items():
        _check_target(k, t)
    if name not in targets:
        raise _bad(f"no target {name!r} in {TARGET_FILE}; it has: {', '.join(targets)}")
    t = targets[name]
    return wf, obj.get("public", False), {"argv": t["argv"], "cwd": t.get("cwd", "."), "shards": t.get("shards", 1),
                                           "timeout": t.get("timeout", 1800), "report": t.get("report", "none")}


# ---- push-trigger check (section 4; AF1 item 4) ----
def load_yaml(text):
    try:
        import yaml
        return yaml.safe_load(text)
    except ImportError:
        pass
    cp = subprocess.run(["ruby", "-ryaml", "-rjson", "-rdate", "-e",
                         "puts JSON.generate(YAML.safe_load(STDIN.read, permitted_classes: [Date, Time], aliases: true))"],
                        input=text, capture_output=True, text=True)
    if cp.returncode:
        raise ValueError(cp.stderr.strip() or "ruby YAML failed")
    return json.loads(cp.stdout)


def gh_glob(pattern, name):
    """GitHub filter glob: * = no slash, ** = anything, ? and + apply to the preceding char, [..] classes."""
    rx, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**", i):
            rx, i = rx + ".*", i + 2
            continue
        if c == "*":
            rx += "[^/]*"
        elif c in "?+":
            rx += c
        elif c == "[" and "]" in pattern[i + 1:]:
            j = pattern.index("]", i + 1)
            rx, i = rx + pattern[i:j + 1], j + 1
            continue
        else:
            rx += re.escape(c)
        i += 1
    try:
        return re.fullmatch(rx, name) is not None
    except re.error:
        return True  # unparseable filter: assume it matches (fail closed)


def _glob_list(patterns, name):
    ok = False
    for p in [patterns] if isinstance(patterns, str) else list(patterns or []):
        if str(p).startswith("!"):
            ok = ok and not gh_glob(str(p)[1:], name)
        elif gh_glob(str(p), name):
            ok = True
    return ok


def workflow_fires_on_push(text, branch):
    """True when pushing branch would start this workflow: a create/delete trigger, or a push trigger whose filters match."""
    doc = load_yaml(text)
    if not isinstance(doc, dict):
        raise ValueError("workflow is not a mapping")
    on = doc["on"] if "on" in doc else doc.get(True)  # YAML 1.1 reads the bare key on: as boolean true
    if isinstance(on, str):
        ev = {on: None}
    elif isinstance(on, list):
        ev = {str(e): None for e in on}
    elif isinstance(on, dict):
        ev = {str(k): v for k, v in on.items()}
    else:
        ev = {}
    if "create" in ev or "delete" in ev:
        return True
    if "push" not in ev:
        return False
    f = ev["push"]
    if f is None:
        return True
    if not isinstance(f, dict):
        return True
    has_b, has_bi = "branches" in f, "branches-ignore" in f
    if ("tags" in f or "tags-ignore" in f) and not (has_b or has_bi):
        return False
    if has_b:
        return _glob_list(f["branches"], branch)
    if has_bi:
        return not _glob_list(f["branches-ignore"], branch)
    return True  # paths filters count as matching


QUEUE_S = 600  # section 2: queue clock per job


def clock_verdict(view, timeout, now):
    """Section 2 clocks, per job. Returns (exit, reason) or None."""
    jobs = view.get("jobs") or []
    # createdAt is not reset by a rerun, so a rerun attempt is timed from startedAt
    created = view.get("startedAt") if (view.get("attempt") or 1) > 1 and view.get("startedAt") else view.get("createdAt")
    started = lambda j: j.get("status") in ("in_progress", "completed")  # noqa: E731
    at = lambda j, k: parse_iso(j[k]) if j.get(k) and not j[k].startswith("0001") else None  # noqa: E731
    shards = [j for j in jobs if not j["name"].startswith("summarize")]
    summ = [j for j in jobs if j["name"].startswith("summarize")]
    for j in shards:
        if j.get("status") == "in_progress" and at(j, "startedAt") and (now - at(j, "startedAt")).total_seconds() > timeout + 300:
            return 124, "timeout"
    if created and now - parse_iso(created) > timedelta(seconds=QUEUE_S) and (not shards or not all(started(j) for j in shards)):
        return 75, "runner_unavailable"
    ends = [t for j in shards if (t := at(j, "completedAt"))]
    if shards and len(ends) == len(shards) and summ:
        s = summ[0]
        if not started(s) and now - max(ends) > timedelta(seconds=QUEUE_S):
            return 75, "runner_unavailable"
        if s.get("status") == "in_progress" and at(s, "startedAt") and now - at(s, "startedAt") > timedelta(seconds=QUEUE_S):
            return 75, "no_result"
    return None


def late_shard(view, timeout):
    """Name of a completed shard job that ran past its deadline (test time + 300 s setup), else None."""
    for j in view.get("jobs") or []:
        s, e = j.get("startedAt") or "0001", j.get("completedAt") or "0001"
        if not j["name"].startswith("summarize") and j.get("status") == "completed" and not (s.startswith("0001") or e.startswith("0001")) \
                and (parse_iso(e) - parse_iso(s)).total_seconds() > timeout + 300:
            return j["name"]


# ---- result artifact (section 5) ----
def check_result(d, shards, report, sha, attempt, run_attempt=None):
    """Section 5 checks in order. Returns (exit, failed, no_report, shard list, duration) for a valid result, else raises Fail."""
    d = Path(d)
    try:
        s = json.loads((d / "summary.json").read_text())
        assert isinstance(s, dict)
    except (OSError, ValueError, AssertionError):
        raise Fail(75, "no_result", "summary.json missing or not valid")
    if s.get("error") == "bad_input":
        raise Fail(2, "bad_input", "the workflow rejected an input")
    if s.get("sha") != sha or s.get("attempt") != attempt:
        raise Fail(75, "sha_mismatch", "summary sha or attempt is not ours")
    if run_attempt is not None and s.get("run_attempt") != run_attempt:  # an earlier attempt's summary, or a rerun not yet written
        raise Fail(75, "no_result", "summary is not from the latest run attempt")
    got = {x.get("i"): x for x in s.get("shards") or [] if isinstance(x, dict)}
    ints = all(isinstance(x.get("exit"), int) and not isinstance(x.get("exit"), bool) for x in got.values())
    complete = len(s.get("shards") or []) == shards and set(got) == set(range(1, shards + 1))
    # a failure a shard of this attempt recorded stands when a sibling is missing: 75 would let a local fallback pass
    failed_partial = len(s.get("shards") or []) == len(got) and set(got) <= set(range(1, shards + 1)) and any(x["exit"] for x in got.values())
    if not ints or not (complete or failed_partial):
        raise Fail(75, "no_result", "shards do not match the target")
    failed, no_report = set(), []
    any_failed = any(x["exit"] for x in got.values())
    if report == "pytest":
        for i, x in got.items():
            ids = junit_failed(d / f"junit-{i}.xml")
            if ids is None and x["exit"] == 0 and not any_failed:   # a recorded failure stands; 75 would let a local fallback pass
                raise Fail(75, "no_result", f"shard {i} passed but wrote no parseable JUnit")
            if ids is None:
                no_report.append(i)
            else:
                failed.update(ids)
    if report != "pytest":  # no JUnit: the ids the shard read from its own log
        failed.update(shard_log(got.values())[0])
        no_report = [i for i, x in got.items() if x["exit"] and ids_incomplete(x)]
    no_report += [i for i in range(1, shards + 1) if i not in got]  # a lost shard beside a red one: its tests ran nowhere
    code = 0 if all(x["exit"] == 0 for x in got.values()) else 1
    return code, sorted(failed), sorted(no_report), [got[i] for i in sorted(got)], s.get("duration_s")


def gh_fail(cp):
    text = (cp.stderr or "") + (cp.stdout or "")
    msg = " | ".join(text.split("\n")).strip(" |")[-300:] or "gh failed"  # not the last line alone: gh ends with advice, the cause is above it
    return Fail(75, "auth" if re.search(r"gh auth login|HTTP 40[13]|bad credentials|not logged", text, re.I) else "network", msg)


def remote_attempts(top, key="*"):
    cp = run(["git", "ls-remote", remote(top), f"refs/heads/cirun/{key}/*"], cwd=top)
    out = []
    for line in cp.stdout.splitlines() if cp.returncode == 0 else []:
        sha, _, name = line.partition("\t")
        m = re.fullmatch(r"refs/heads/(cirun/([A-Za-z0-9_-]+)/(\S+))", name)
        if m and ATTEMPT_RE.match(m.group(3)):
            out.append((sha, m.group(1), m.group(2), m.group(3)))
    return out
