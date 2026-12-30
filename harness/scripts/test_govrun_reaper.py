"""The govrun reaper: which local jobs it ends, and which it must never touch.

The matrix is {superseded, overdue, orphaned, healthy, old-format} x {ci,
interactive}, run against REAL child processes (sleep) that each lead their own
process group, through the real `govrun --reap`. Healthy and old-format jobs
must survive; the other three must be ended. The rows after it pin the
safety rules: another session, a person-started job, a reused pid, dry-run.
"""
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import govrun_reaper  # noqa: E402
from conftest import govrun, holder  # noqa: E402
from govrun_reaper import proc_start  # noqa: E402


@pytest.fixture
def kids():
    started = []

    def spawn(argv=("sleep", "60"), **kw):
        p = subprocess.Popen(list(argv), start_new_session=True, **kw)  # leads its own group
        started.append(p)
        return p

    yield spawn
    for p in started:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def record(state, proc, klass, **over):
    """A new-format job record for a live child. Defaults describe a healthy job."""
    rec = {"pid": proc.pid, "pgid": proc.pid, "pid_start": proc_start(proc.pid),
           "class": klass, "program": "sleep", "argv_hash": "h1", "repo": "/r",
           "branch": "main", "session_id": "sess-A", "claude_pid": os.getpid(),
           "claude_start": proc_start(os.getpid()), "started_ns": time.time_ns(),
           "max_run": 1200, "deadline": time.time() + 600, "state": "running"}
    rec.update(over)
    d = state / "jobs"
    d.mkdir(exist_ok=True)
    (d / f"{proc.pid}.json").write_text(json.dumps(rec))
    return rec


def alive(proc):
    return proc_start(proc.pid) is not None


def wait_gone(proc, limit=15):
    """True once `proc` is gone. Waits on the condition with a deadline: a fixed sleep fails on a busy machine."""
    end = time.monotonic() + limit
    while alive(proc) and time.monotonic() < end:
        time.sleep(0.05)
    return not alive(proc)


def reap(state, *args, env=None):
    return govrun(state, "--reap", *args, env=dict({"GOVRUN_KILL_GRACE": "3"}, **(env or {})))


def dead_pid_and_start():
    p = subprocess.Popen(["sleep", "30"])
    start = proc_start(p.pid)
    assert start
    p.kill()
    p.wait()
    return p.pid, start


@pytest.mark.parametrize("klass", ["ci", "interactive"])
@pytest.mark.parametrize("kind,survives", [
    ("superseded", False), ("overdue", False), ("orphaned", False),
    ("healthy", True), ("old-format", True)])
def test_reaper_invariant_matrix(state, kids, klass, kind, survives):
    victim = kids()
    if kind == "superseded":
        newer = kids()
        record(state, victim, klass, started_ns=1)
        record(state, newer, klass, started_ns=2)
    elif kind == "overdue":
        record(state, victim, klass, deadline=time.time() - 5)
    elif kind == "orphaned":
        gone, gone_start = dead_pid_and_start()
        record(state, victim, klass, claude_pid=gone, claude_start=gone_start)
    elif kind == "healthy":
        record(state, victim, klass)
    else:  # the holder.json shape: no start time, no deadline, no session
        (state / "jobs").mkdir()
        (state / "jobs" / f"{victim.pid}.json").write_text(json.dumps(
            {"pid": victim.pid, "class": klass, "command": "sleep 60",
             "started_at": "2026-01-01T00:00:00+00:00"}))
    out = reap(state)
    assert out.returncode == 0, out.stderr
    if not survives:
        wait_gone(victim)
    assert alive(victim) is survives, out.stdout
    if kind == "superseded":
        assert alive(newer)
    log = state / "reaper.log"
    if survives:
        assert not log.exists()
    else:
        entry = json.loads(log.read_text().splitlines()[-1])
        assert entry["rule"] == kind and entry["pid"] == victim.pid


def test_same_argv_from_another_session_survives(state, kids):
    a, b = kids(), kids()
    record(state, a, "ci", session_id="sess-A", started_ns=1)
    record(state, b, "ci", session_id="sess-B", started_ns=2)
    reap(state)
    assert alive(a) and alive(b)


def test_a_job_without_a_session_is_never_superseded(state, kids):
    a, b = kids(), kids()
    record(state, a, "ci", session_id=None, started_ns=1)
    record(state, b, "ci", session_id=None, started_ns=2)
    reap(state)
    assert alive(a) and alive(b)


def test_a_person_started_job_survives_every_rule(state, kids):
    p = kids()
    gone, gone_start = dead_pid_and_start()
    record(state, p, "ci", session_id=None, claude_pid=None, claude_start=None,
           deadline=time.time() - 5)
    out = reap(state)
    assert alive(p)
    assert f"report only: pid {p.pid} matches overdue" in out.stdout
    assert not (state / "reaper.log").exists()
    assert gone  # fixture helper used elsewhere; keeps the pair honest


def test_a_reused_pid_is_not_signalled(state, kids):
    p = kids()
    record(state, p, "ci", pid_start="Mon Jan  1 00:00:00 2001", deadline=time.time() - 5)
    reap(state)
    assert alive(p)


def test_dry_run_names_the_rule_and_ends_nothing(state, kids):
    p = kids()
    record(state, p, "interactive", deadline=time.time() - 5)
    out = reap(state, "--dry-run")
    assert f"would end pid {p.pid}" in out.stdout and "rule overdue" in out.stdout
    assert alive(p)
    assert not (state / "reaper.log").exists()
    assert (state / "jobs" / f"{p.pid}.json").exists()


def test_a_job_that_ignores_sigterm_gets_sigkill(state, kids):
    p = kids(("sh", "-c", "trap '' TERM; echo ready; sleep 60 & wait"), stdout=subprocess.PIPE, text=True)
    assert p.stdout and p.stdout.readline().strip() == "ready"  # printed after the trap is set
    record(state, p, "ci", deadline=time.time() - 5)
    out = govrun(state, "--reap", env={"GOVRUN_KILL_GRACE": "1"})
    assert out.returncode == 0
    assert wait_gone(p)
    assert json.loads((state / "reaper.log").read_text().splitlines()[-1])["sigkill"] is True


def test_a_job_that_shares_its_group_is_signalled_alone(state, kids):
    # pgid != pid: the reaper must not take a shared group (the shell) down.
    # Its child (here one that ignores SIGTERM) must end too; a neighbour in the group must not.
    p = subprocess.Popen(["sh", "-c", "sh -c \"trap '' TERM; echo \\$\\$; exec sleep 60\" & wait"],
                         stdout=subprocess.PIPE, text=True)
    assert p.stdout
    child = int(p.stdout.readline())  # printed after the trap is set
    neighbour = subprocess.Popen(["sleep", "60"])
    try:
        record(state, p, "ci", pgid=os.getpgrp(), deadline=time.time() - 5)
        reap(state, env={"GOVRUN_KILL_GRACE": "1"})
        assert wait_gone(p) and p.wait(timeout=15) is not None
        end = time.monotonic() + 15
        while proc_start(child) and time.monotonic() < end:
            time.sleep(0.05)
        assert proc_start(child) is None
        assert alive(neighbour)
    finally:
        neighbour.kill()
        neighbour.wait()
        p.kill()
        p.wait()
        if proc_start(child):
            os.kill(child, signal.SIGKILL)


def test_govrun_writes_its_record_with_session_deadline_and_hash(state, jobs):
    jobs(state, ["sleep", "5"], klass="ci", env={"CLAUDE_CODE_SESSION_ID": "sess-Z"})
    pid = holder(state, "shared")["pid"]
    deadline = time.monotonic() + 10
    path = state / "jobs" / f"{pid}.json"
    rec = {}
    while time.monotonic() < deadline and not rec.get("deadline"):
        try:
            rec = json.loads(path.read_text())
        except (OSError, ValueError):
            pass
        time.sleep(0.05)
    assert rec["session_id"] == "sess-Z" and rec["class"] == "ci"
    assert rec["max_run"] == 2700 and rec["deadline"] > time.time()
    assert rec["argv_hash"] and rec["pid_start"] == proc_start(pid)


def test_max_run_overrides_the_class_default(state):
    out = govrun(state, "--max-run", "77", "--", "true")
    assert out.returncode == 0 and "may run 77 s" in out.stderr
    # exec'd away already; the record stays until the next reap and holds the override
    rec = json.loads(next((state / "jobs").glob("*.json")).read_text())
    assert rec["max_run"] == 77 and rec["class"] == "interactive"


def test_dead_cirun_attempt_past_deadline_calls_the_sweep_and_never_cancels(state, tmp_path):
    marker = tmp_path / "swept"
    stub = tmp_path / "cirun_stub.py"
    stub.write_text(f"import sys, pathlib\npathlib.Path({str(marker)!r}).write_text(' '.join(sys.argv[1:]))\n")
    gone, gone_start = dead_pid_and_start()
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    led = state / "cirun" / "o__r" / "k1"
    led.mkdir(parents=True)
    base = {"key": "k1", "repo": "o__r", "pid": gone, "pid_start": gone_start,
            "toplevel": "/nonexistent", "deadline": past, "created": past}
    (led / "1.json").write_text(json.dumps(dict(base, attempt="1", status="dispatched")))
    out = reap(state, "--dry-run", env={"GOVRUN_CIRUN": str(stub)})
    assert not marker.exists(), "dry-run must not sweep"
    out = reap(state, env={"GOVRUN_CIRUN": str(stub)})
    assert out.returncode == 0
    assert "--sweep" in marker.read_text()
    assert json.loads((state / "reaper.log").read_text().splitlines()[-1])["action"] == "cirun-sweep"


def test_a_live_cirun_attempt_is_not_swept(state, tmp_path):
    marker = tmp_path / "swept"
    stub = tmp_path / "cirun_stub.py"
    stub.write_text(f"import pathlib\npathlib.Path({str(marker)!r}).write_text('x')\n")
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    led = state / "cirun" / "o__r" / "k1"
    led.mkdir(parents=True)
    (led / "1.json").write_text(json.dumps({
        "key": "k1", "attempt": "1", "repo": "o__r", "pid": os.getpid(),
        "pid_start": proc_start(os.getpid()), "toplevel": "/x", "deadline": past,
        "created": past, "status": "running"}))
    reap(state, env={"GOVRUN_CIRUN": str(stub)})
    assert not marker.exists()


# --- a failed read must never end a process or drop a live job's record --------

@pytest.mark.parametrize("program, found", [("claude", (71, "start")), ("agy", (71, "start")), ("vim", (None, None))])
def test_a_job_under_claude_or_antigravity_belongs_to_an_agent(monkeypatch, program, found):
    """Without this, a stuck job of Antigravity counts as the job of a person, and the reaper only reports it."""
    monkeypatch.setattr(govrun_reaper, "_ps", lambda *a: f"{os.getpid()} 70 python3\n70 71 /bin/zsh\n71 1 /x/bin/{program}\n")
    monkeypatch.setattr(govrun_reaper, "proc_start", lambda pid: "start")
    assert govrun_reaper.ancestor_claude() == found


@pytest.fixture
def ps_fails_for(tmp_path):
    """Fake ps (the system edge): the real ps, except it exits 2 with no output for
    the listed pids, as it does on a timeout or a failure. Returns an env for reap()."""
    bindir = tmp_path / "psbin"
    bindir.mkdir()
    shim = bindir / "ps"
    shim.write_text('#!/bin/sh\nfor a in "$@"; do\n  case ",$FAKE_PS_FAIL," in *",$a,"*) exit 2;; esac\ndone\nexec /bin/ps "$@"\n')
    shim.chmod(0o755)

    def env(*pids):
        return {"PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_PS_FAIL": ",".join(map(str, pids))}
    return env


def test_an_unreadable_ps_for_a_live_claude_pid_does_not_end_the_job(state, kids, ps_fails_for):
    p = kids()
    record(state, p, "ci")  # claude_pid = this live test process
    reap(state, env=ps_fails_for(os.getpid()))
    assert alive(p)
    assert not (state / "reaper.log").exists()


def test_a_missing_claude_start_does_not_end_the_job(state, kids):
    p = kids()
    record(state, p, "ci", claude_start=None)  # claude_pid is live
    reap(state)
    assert alive(p)
    assert not (state / "reaper.log").exists()


def test_a_dead_claude_pid_ends_the_job_even_without_a_recorded_start(state, kids):
    p = kids()
    gone, _ = dead_pid_and_start()
    record(state, p, "ci", claude_pid=gone, claude_start=None)
    reap(state)
    assert wait_gone(p)


def test_an_unreadable_ps_for_the_job_keeps_its_record_and_its_process(state, kids, ps_fails_for):
    p = kids()
    record(state, p, "ci", deadline=time.time() - 5)  # overdue, but we cannot read its pid
    reap(state, env=ps_fails_for(p.pid))
    assert alive(p)
    assert (state / "jobs" / f"{p.pid}.json").exists()


def test_a_record_without_a_start_time_is_kept_and_not_ended(state, kids):
    p = kids()
    record(state, p, "ci", pid_start=None, deadline=time.time() - 5)
    reap(state)
    assert alive(p)
    assert (state / "jobs" / f"{p.pid}.json").exists()


def test_an_unreadable_ps_for_a_cirun_pid_is_not_a_dead_cirun(state, tmp_path, ps_fails_for):
    marker = tmp_path / "swept"
    stub = tmp_path / "cirun_stub.py"
    stub.write_text(f"import pathlib\npathlib.Path({str(marker)!r}).write_text('x')\n")
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    led = state / "cirun" / "o__r" / "k1"
    led.mkdir(parents=True)
    (led / "1.json").write_text(json.dumps({
        "key": "k1", "attempt": "1", "repo": "o__r", "pid": os.getpid(),
        "pid_start": proc_start(os.getpid()), "toplevel": "/x", "deadline": past,
        "created": past, "status": "running"}))
    reap(state, env=dict(ps_fails_for(os.getpid()), GOVRUN_CIRUN=str(stub)))
    assert not marker.exists()
