"""govrun's run manager: job records and the reaper.

Every govrun job writes `<state>/jobs/<pid>.json` before it queues (the pid is the
payload's too, because govrun exec's). The reaper reads those records and ends a
LOCAL job when (a) a newer job with the same session id, repo, branch and argv
hash exists (supersede), (b) its deadline passed, or (c) the agent session that
started it (the nearest ancestor `claude` pid) is gone.

Safety rules, each pinned by test_govrun_reaper.py:
- A job nobody's agent started (no session id AND no claude pid) is only
  reported, under every rule. The operator's own processes are never ended.
- A record without the full new field set (old format) is only reported.
- Before any signal the process start time is compared with the recorded one;
  a mismatch means the pid was reused, and the job is only reported.
- The reaper never opens a lock file (fcntl.lockf drops a lock when ANY fd on
  the file closes) and never touches queue tickets: it reads JSON records and
  calls ps, nothing else.
- The pid's process group is signalled only when the pid leads its own group;
  otherwise the pid and its own descendants one by one, so a job started in a
  shared shell group leaves no child behind and cannot take its neighbours down.
- Remote runs: this module never cancels a run. For a dead cirun pid with a
  passed deadline it calls cirun's own sweep (contract section 9).
"""
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from govrun_config import state_dir

DEFAULT_MAX_RUN = {"ci": 2700, "interactive": 1200}  # seconds
WAITS_ROTATE_BYTES = 5 * 1024 * 1024
KILL_GRACE_SECONDS = 20
NEW_FIELDS = ("pid_start", "class", "started_ns", "deadline", "argv_hash")
TERMINAL = {"passed", "failed", "superseded", "timeout", "unavailable", "error",
            "interrupted", "swept"}


# --- process facts ------------------------------------------------------------

def _ps(*args):
    try:
        cp = subprocess.run(["ps", *args], capture_output=True, text=True, timeout=10)
        return cp.stdout if cp.returncode == 0 else ""  # a failed ps reads as an empty table
    except (OSError, subprocess.SubprocessError):
        return ""


def probe(pid):
    """Ask ps about one pid: ("alive", start), ("gone", None) or ("unknown", None).
    Gone means ps ran, exited 1 with no row (or the row is a zombie). A timeout,
    a failed ps or a row we cannot read is unknown: a failed read never ends a job."""
    if not isinstance(pid, int) or pid <= 0:
        return "unknown", None
    try:
        res = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown", None
    out = res.stdout.strip()
    if res.returncode == 1 and not out:
        return "gone", None
    if res.returncode != 0 or not out:
        return "unknown", None
    stat, _, start = out.partition(" ")
    if stat.startswith("Z"):
        return "gone", None
    start = " ".join(start.split())
    return ("alive", start) if start else ("unknown", None)


def proc_start(pid):
    """`ps -o lstart=` of a live process, or None when it is gone, a zombie or unreadable."""
    state, start = probe(pid)
    return start if state == "alive" else None


def ancestor_claude():
    """(pid, start) of the nearest ancestor process that is an agent (claude, or agy: Antigravity), else (None, None)."""
    table = {}
    for line in _ps("-A", "-o", "pid=,ppid=,comm=").splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = (int(parts[1]), os.path.basename(parts[2]))
    pid = os.getpid()
    for _ in range(40):
        ppid = table.get(pid, (0, ""))[0]
        if ppid <= 1:
            return None, None
        if table.get(ppid, (0, ""))[1] in ("claude", "agy"):
            return ppid, proc_start(ppid)
        pid = ppid
    return None, None


def _git(*args):
    try:
        out = subprocess.run(["git", *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None if out.returncode == 0 else None


# --- job records ----------------------------------------------------------------

def _jobs_dir():
    d = state_dir() / "jobs"
    d.mkdir(exist_ok=True)
    return d


def size_key(argv_hash):
    """The same command needs another size in another repository; all worktrees of one repository share it."""
    return hashlib.sha1(f"{_git('rev-parse', '--path-format=absolute', '--git-common-dir')}\0{argv_hash}".encode()).hexdigest()[:16]


def write_job(klass, cmd, max_run=None):
    """Write this process's job record (atomic) and return it. Deadline stays null
    until full admission (see start_deadline), so queue time never counts."""
    claude_pid, claude_start = ancestor_claude()
    pid, argv_hash = os.getpid(), hashlib.sha1("\0".join(cmd).encode()).hexdigest()[:16]
    rec = {
        "pid": pid, "pgid": os.getpgrp(), "pid_start": proc_start(pid),
        "class": klass, "program": os.path.basename(cmd[0]) if cmd else "?",
        "argv_hash": argv_hash, "size_key": size_key(argv_hash),
        "repo": _git("rev-parse", "--show-toplevel"),
        "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID") or None,
        "claude_pid": claude_pid, "claude_start": claude_start,
        "started_ns": time.time_ns(),
        "max_run": max_run if max_run else DEFAULT_MAX_RUN.get(klass, 1200),
        "deadline": None, "state": "queued",
    }
    _store(rec)
    return rec


def _store(rec):
    path = _jobs_dir() / f"{rec['pid']}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec) + "\n")
    os.replace(tmp, path)


def note_job(rec, **facts):
    """Add facts to a waiting job's record (why it waits, its size), for Run Board. Writes only a change."""
    if all(rec.get(k) == v for k, v in facts.items()):
        return
    rec.update(facts)
    try:
        _store(rec)
    except OSError:
        pass  # the record is advisory


def start_deadline(rec, acquired_at):
    """Full admission (slot and all core tokens held): the run clock starts."""
    rec.update(deadline=acquired_at + rec["max_run"], state="running")
    try:
        _store(rec)
    except OSError:
        pass  # record is advisory; without a deadline the job is never overdue


def log_error(message):
    """Best-effort line in hook-errors.log, which `--status` tails. Never raises:
    a full disk can refuse this write too."""
    stamp = datetime.now().isoformat(timespec="seconds")
    try:
        with open(state_dir() / "hook-errors.log", "a", encoding="utf-8") as f:
            # non-blocking: a busy lock drops the line rather than delaying the job
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            f.write(f"{stamp} govrun: {message}\n")
    except OSError:
        pass


def record_wait(rec, slot, queued, outcome):
    """Append the job record plus slot, queued_seconds and outcome to waits.ndjson.
    Best effort: the lock wait is bounded, and a failed or dropped write never fails the job."""
    line = dict(rec, slot=slot, queued_seconds=round(queued, 1), outcome=outcome)
    try:
        sys.path.append(str(Path(__file__).resolve().parent.parent / "hooks"))
        import shared_file  # lazy: a missing helper drops this record, never the job
        done = shared_file.append_capped(state_dir() / "waits.ndjson", (json.dumps(line) + "\n").encode(),
                                         WAITS_ROTATE_BYTES, rule="rotate")
        if done != "written":
            log_error("wait record dropped: its lock stayed busy")
    except (OSError, ImportError) as exc:
        log_error(f"could not write the wait record: {exc}")


def read_jobs():
    jobs = []
    for p in sorted(_jobs_dir().glob("*.json")):
        try:
            rec = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and isinstance(rec.get("pid"), int):
            rec["_path"] = p
            jobs.append(rec)
    return jobs


# --- decisions ------------------------------------------------------------------

def _is_new_format(rec):
    return all(k in rec for k in NEW_FIELDS)


def _identity(rec):
    """"same" (alive, the recorded process), "other" (gone or the pid was reused)
    or "unknown" (ps unreadable, or no recorded start to compare). Only "other"
    may drop a record; only "same" may be signalled."""
    state, start = probe(rec["pid"])
    if state == "gone":
        return "other"
    recorded = rec.get("pid_start")
    if state == "unknown" or not recorded:
        return "unknown"
    return "same" if start == recorded else "other"


def _matches(rec):
    return _identity(rec) == "same"


def _session_gone(rec):
    """True only when ps says the claude pid does not exist, or runs with another
    start time than the recorded claude_start. Unreadable ps or no claude_start: unknown."""
    cp = rec.get("claude_pid")
    if not cp:
        return False
    state, start = probe(cp)
    if state == "gone":
        return True
    return state == "alive" and bool(rec.get("claude_start")) and start != rec["claude_start"]


def decide(jobs, now):
    """[(rec, rule_or_None, note)] for every LIVE job. rule None = leave it.
    note says why a job that matched a rule is only reported."""
    live = [j for j in jobs if _is_new_format(j) and _matches(j)]
    newest = {}
    for j in live:
        k = (j.get("session_id"), j.get("repo"), j.get("branch"), j.get("argv_hash"))
        if all(k[:3]) and (k not in newest or j["started_ns"] > newest[k]["started_ns"]):
            newest[k] = j
    out = []
    for j in live:
        k = (j.get("session_id"), j.get("repo"), j.get("branch"), j.get("argv_hash"))
        rule = None
        if all(k[:3]) and newest[k] is not j:
            rule = "superseded"
        elif isinstance(j.get("deadline"), (int, float)) and now > j["deadline"]:
            rule = "overdue"
        elif _session_gone(j):
            rule = "orphaned"
        out.append((j, rule, None))
    return out


def _signal(rec, sig):
    pid = rec["pid"]
    try:
        if rec.get("pgid") == pid:  # leads its own group: end the whole group
            os.killpg(pid, sig)
        else:  # shares a group with a shell or session: never signal the group
            os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _descendants(pid):
    """[(pid, start)] of every process under `pid`. Read BEFORE the first signal: once the
    parent dies its children move to pid 1. Empty when this reaper runs under `pid`."""
    parent = {}
    for line in _ps("-A", "-o", "pid=,ppid=").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            parent[int(parts[0])] = int(parts[1])
    found, front = set(), {pid}
    while front:
        front = {p for p, pp in parent.items() if pp in front and p not in found and p != pid}
        found |= front
    if os.getpid() in found:
        return []
    return [(p, start) for p in sorted(found) for start in [proc_start(p)] if start]


def _signal_each(kin, sig):
    for pid, start in kin:
        if proc_start(pid) == start:  # a reused pid is not ours
            _signal({"pid": pid}, sig)


def _log(entry):
    entry = dict(entry, ts=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    try:
        with open(state_dir() / "reaper.log", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)  # released when f closes
            f.write(json.dumps(entry) + "\n")
    except OSError as exc:
        sys.stderr.write(f"govrun: could not write reaper.log: {exc}\n")


def last_actions(n=5):
    try:
        lines = (state_dir() / "reaper.log").read_bytes().splitlines()[-n:]
    except OSError:
        return []
    out, skipped = [], 0
    for line in lines:
        try:
            row = json.loads(line.decode("utf-8"))  # per line: one bad byte costs one row
        except ValueError:
            row = None
        if isinstance(row, dict):
            out.append(row)
        else:
            skipped += bool(line.strip())
    if skipped:
        sys.stderr.write(f"govrun: skipped {skipped} damaged reaper.log row(s)\n")
    return out


def reap(dry_run=False, sweep=True, say=None):
    """Apply the rules. Returns the list of (pid, rule) it ended or would end."""
    now = time.time()
    jobs = read_jobs()
    ended = []
    if not dry_run:
        _drop_dead_records(jobs)
    for rec, rule, _ in decide(jobs, now):
        if rule is None:
            continue
        person = not rec.get("session_id") and not rec.get("claude_pid")
        if person:
            if say:
                say(f"report only: pid {rec['pid']} matches {rule} but no agent session started it")
            continue
        ended.append((rec, rule))
        if say:
            say(f"{'would end' if dry_run else 'ending'} pid {rec['pid']} ({rec.get('class')}, "
                f"{rec.get('program')}): rule {rule}")
    if not dry_run:
        _terminate(ended)
        if sweep:
            _sweep_cirun()
    return [(r["pid"], rule) for r, rule in ended]


def _drop_dead_records(jobs):
    """Records of dead processes are clutter, not jobs."""
    for rec in jobs:
        dead = (_identity(rec) == "other" if _is_new_format(rec)
                else probe(rec["pid"])[0] == "gone")
        if dead:
            rec["_path"].unlink(missing_ok=True)


def _terminate(ended):
    kin = [k for rec, _ in ended if rec.get("pgid") != rec["pid"] for k in _descendants(rec["pid"])]
    for rec, _ in ended:
        _signal(rec, signal.SIGTERM)
    _signal_each(kin, signal.SIGTERM)
    grace = float(os.environ.get("GOVRUN_KILL_GRACE", KILL_GRACE_SECONDS))
    end = time.monotonic() + grace
    while time.monotonic() < end and (any(_matches(r) for r, _ in ended)
                                      or any(proc_start(p) == s for p, s in kin)):
        time.sleep(0.1)
    _signal_each(kin, signal.SIGKILL)
    for rec, rule in ended:
        ident = _identity(rec)
        killed = ident == "same"
        if killed:
            _signal(rec, signal.SIGKILL)
        if ident == "unknown":  # cannot tell whether it still runs: keep the record
            _log({"action": "unverified", "rule": rule, "pid": rec["pid"]})
            continue
        rec["_path"].unlink(missing_ok=True)
        _log({"action": "ended", "rule": rule, "pid": rec["pid"],
              "class": rec.get("class"), "program": rec.get("program"),
              "session_id": rec.get("session_id"), "repo": rec.get("repo"),
              "branch": rec.get("branch"), "sigkill": killed})


def _sweep_cirun():
    """Dead cirun pid and passed deadline in the ledger: run cirun's own sweep
    (contract section 9). This module never cancels a run itself."""
    now, due = datetime.now(timezone.utc), None
    for p in (state_dir() / "cirun").glob("*/*/*.json"):
        try:
            rec = json.loads(p.read_text())
            deadline = datetime.fromisoformat(rec["deadline"].replace("Z", "+00:00"))
            state, start = probe(rec.get("pid"))
            dead = state == "gone" or (state == "alive" and bool(rec.get("pid_start"))
                                       and start != rec["pid_start"])
            if rec["status"] not in TERMINAL and now > deadline and dead:
                due = rec
                break
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            continue
    if due is None:
        return
    cirun = os.environ.get("GOVRUN_CIRUN") or str(Path(__file__).with_name("cirun.py"))
    repo = due.get("toplevel") if os.path.isdir(due.get("toplevel") or "") else "."
    try:
        res = subprocess.run([sys.executable, cirun, "--repo", repo, "--sweep"],
                             capture_output=True, text=True, timeout=300)
        _log({"action": "cirun-sweep", "exit": res.returncode,
              "attempt": f"{due.get('key')}/{due.get('attempt')}"})
    except (OSError, subprocess.SubprocessError) as exc:
        _log({"action": "cirun-sweep", "error": str(exc)})
