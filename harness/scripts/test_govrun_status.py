"""`govrun --status`, and the wait record and acquired marker that feed it.

Split out of test_govrun.py when that file passed the 800-line
test ratchet. The wait-record and marker tests at the end live here for the same
reason: test_govrun.py has no room for them.

WHY THIS REPORT MATTERS MORE THAN IT LOOKS. The PreToolUse hook FAILS OPEN by
design — a crashing guard must not brick every Bash call on the machine — so
this command is the only place a disarmed governor becomes visible. That makes
a traceback and a clean bill the same non-answer, and it makes every "it looks
fine" line here a liability unless the unhappy version of it is reachable too.
So each verdict below has its negative beside it: AGREE against DIVERGED and
UNKNOWN, `wired=yes` against every malformed settings shape, ARMED against a
deploy that cannot enforce.

The hook's own end of that contract is tested beside the hook, which is not
part of this export.

The fixtures and helpers are in conftest.py, shared with test_govrun.py.
"""
import json
import os
import subprocess
import sys
import time

import pytest

from conftest import (
    BUDGET,
    EXIT_QUEUE_TIMEOUT,
    GOVRUN,
    govrun,
    lock_is_free,
    wait_for_exec,
)

EXIT_MARKER_FAILED = 73


# --- --status ---------------------------------------------------------------

ONE_SLOT = {"GOVRUN_SLOTS": json.dumps([{"name": "shared", "workers": BUDGET, "classes": ["ci", "interactive"]}])}


def _hook_env(tmp_path, literal=None, wired=False):
    settings = tmp_path / "settings.json"
    hook = tmp_path / "governor-hook.py"
    if literal is not None:
        hook.write_text(f"#!/usr/bin/env python3\nSLOT_WORKERS = {literal}\n")
        hook.chmod(0o755)
    wiring = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": f"{hook}"}]}]}} if wired else {}
    settings.write_text(json.dumps(wiring))
    return {"GOVRUN_SETTINGS": str(settings), "GOVRUN_HOOK": str(hook)}


def test_status_shows_free_slots_a_held_slot_and_the_hook_wiring(
        state, tmp_path, jobs):
    env = _hook_env(tmp_path, literal=BUDGET, wired=True)
    idle = govrun(state, "--status", env=env)
    assert idle.returncode == 0
    assert f"slot shared workers={BUDGET} classes=ci,interactive FREE" in idle.stdout
    assert "hook: wired=yes" in idle.stdout
    assert "exists=yes executable=yes" in idle.stdout

    jobs(state, ["sleep", "5"])
    pid = wait_for_exec(state, "shared", "sleep")
    busy = govrun(state, "--status", env=env)
    assert f"slot shared workers={BUDGET} classes=ci,interactive HELD" in busy.stdout
    assert f"pid={pid} alive" in busy.stdout
    assert "cmd=sleep 5" in busy.stdout


@pytest.mark.parametrize("literal,verdict", [(BUDGET, "AGREE"), (8, "DIVERGED"),
                                             (None, "UNKNOWN")])
def test_status_compares_the_effective_budget_with_the_hooks_literal(
        state, tmp_path, literal, verdict):
    """The hook inlines the budget as a literal to stay under ~200 ms, so an
    override here can silently desynchronise enforcement from reality. The probe script's
    wiring probe asserts AGREE — which is only meaningful if DIVERGED is
    reachable, so both are exercised."""
    env = _hook_env(tmp_path, literal=literal, wired=literal is not None)
    result = govrun(state, "--status", env=env)
    assert f"| {verdict}" in result.stdout, result.stdout


@pytest.mark.parametrize("settings_body,expect", [
    ({"hooks": [1, 2, 3]}, "malformed"),
    ({"hooks": "PreToolUse"}, "malformed"),
    ({"hooks": {"PreToolUse": {"matcher": "Bash"}}}, "malformed"),
    ([1, 2, 3], "malformed"),
    ("just a string", "malformed"),
    ({}, "no"),
])
def test_status_never_crashes_on_a_malformed_settings_file(
        state, tmp_path, settings_body, expect):
    """settings.json is rewritten by ANOTHER program (the Claude Code binary),
    so bad shapes are reachable without anyone hand-editing it. `--status` is
    the only liveness check for a hook that FAILS OPEN — a traceback and a
    clean bill are the same non-answer, so it must report the problem."""
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(settings_body))
    result = govrun(state, "--status", env={"GOVRUN_SETTINGS": str(settings)})
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr
    assert f"hook: wired={expect}" in result.stdout, result.stdout


def test_status_reports_a_settings_file_that_is_not_valid_json(state, tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text("{not json")
    result = govrun(state, "--status", env={"GOVRUN_SETTINGS": str(settings)})
    assert result.returncode == 0, result.stderr
    assert "hook: wired=unreadable" in result.stdout


def test_status_says_if_antigravity_asks_the_hook(state, tmp_path):
    env = {**_hook_env(tmp_path, literal=BUDGET, wired=True), "HOME": str(tmp_path)}
    assert "Antigravity" not in govrun(state, "--status", env=env).stdout
    hooks = tmp_path / ".gemini" / "config" / "hooks.json"
    hooks.parent.mkdir(parents=True)
    for text, shown in (("{}", "wired=no (gearbox deploy adds it)"), ('{"g": "python3 governor-hook.py"}', "wired=yes")):
        hooks.write_text(text)
        assert f"hook in Antigravity: {shown}\n" in govrun(state, "--status", env=env).stdout


def test_status_tails_the_hook_error_log(state, tmp_path):
    (state / "hook-errors.log").write_text("\n".join(f"line{i}" for i in range(6)))
    result = govrun(state, "--status", env=_hook_env(tmp_path))
    assert "hook-errors.log (last 3" in result.stdout
    assert "line5" in result.stdout and "line3" in result.stdout
    assert "line2" not in result.stdout




def test_status_runs_the_hook_and_reports_what_it_actually_decides(
        state, tmp_path):
    """End to end through the CLI, against a hook that carries the budget
    LITERAL and nothing else. The literal check reads it happily and says
    AGREE; running it proves it enforces nothing. Both lines print, and they
    disagree — which is the point, because previously only the first
    one existed and a hook that could not even load still reported AGREE.

    The ARMED half against the real hook is tested beside the hook.
    """
    env = _hook_env(tmp_path, literal=BUDGET, wired=True)
    result = govrun(state, "--status", env=env)
    assert result.returncode == 0, result.stderr
    assert "| AGREE" in result.stdout, result.stdout
    assert "enforcement: DISARMED" in result.stdout, result.stdout
    assert "was NOT refused" in result.stdout, result.stdout


def test_status_reads_nested_ledger_without_network(state, tmp_path):
    """Two active attempts under a non-default state dir, plus exit-75 counts.
    A `gh` stub that leaves a marker proves --status made no network call."""
    from datetime import datetime, timedelta, timezone
    marker = tmp_path / "gh-called"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    gh.chmod(0o755)
    now = datetime.now(timezone.utc)
    iso = lambda d: (now + d).isoformat()  # noqa: E731
    ledger = state / "cirun" / "o__r"
    for key, attempt, status, extra in [
            ("k1", "1", "dispatched", {"url": "https://example.test/runs/11"}),
            ("k2", "7", "running", {"url": "https://example.test/runs/22"}),
            ("k3", "1", "unavailable", {"reason": "public_dirty"}),
            ("k4", "1", "unavailable", {"reason": "network"}),
            ("k5", "1", "passed", {})]:
        d = ledger / key
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{attempt}.json").write_text(json.dumps({
            "key": key, "attempt": attempt, "repo": "o__r", "branch": "main",
            "status": status, "pid": 1, "pid_start": "never",
            "created": iso(timedelta(minutes=-5)), "deadline": iso(timedelta(minutes=15)),
            **extra}))
    out = govrun(state, "--status", env={"PATH": f"{bindir}:{os.environ['PATH']}"})
    assert out.returncode == 0, out.stderr
    assert "remote runs: 2 active" in out.stdout
    assert "https://example.test/runs/11" in out.stdout
    assert "https://example.test/runs/22" in out.stdout
    assert "session alive=no" in out.stdout
    assert "cirun exit-75 in the last 24 h: 2 (network=1 public_dirty=1)" in out.stdout
    assert not marker.exists()


# --- wait record, acquired marker, run deadline -----------------------------

@pytest.fixture
def fake_holder(state):
    """A real child holding a lockf lock on one of govrun's lock files until
    the returned function is called."""
    started = []

    def hold(name):
        code = ("import fcntl,os,sys;"
                "fd=os.open(sys.argv[1],os.O_RDWR|os.O_CREAT,0o644);"
                "fcntl.lockf(fd,fcntl.LOCK_EX);print('held',flush=True);sys.stdin.read()")
        proc = subprocess.Popen([sys.executable, "-c", code, str(state / f"{name}.lock")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        started.append(proc)
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "held"
        return lambda: proc.communicate(timeout=10)

    yield hold
    for proc in started:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


@pytest.fixture
def start(state):
    """Launch govrun with any options; every job is dead afterwards."""
    started = []

    def launch(*argv, env=None):
        environ = dict(os.environ, GOVRUN_STATE_DIR=str(state))
        environ.pop("GOVRUN_SLOTS", None)
        environ.pop("CLAUDE_CODE_SESSION_ID", None)
        environ.update(env or {})
        proc = subprocess.Popen([sys.executable, str(GOVRUN), *argv], env=environ,
                                stderr=subprocess.DEVNULL)
        started.append(proc)
        return proc

    yield launch
    for proc in started:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def waits(state):
    return [json.loads(x) for x in (state / "waits.ndjson").read_text().splitlines()]


def until(check, what, timeout=20.0):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, f"never saw: {what}"
        time.sleep(0.02)


def queued_in(state, queue):
    until(lambda: list((state / f"queue-{queue}").glob("*.ticket")), f"a {queue} ticket")


def test_an_immediate_slot_is_recorded_with_no_wait_and_a_big_record_rotates(state):
    old = "x" * (5 * 1024 * 1024 + 1)
    (state / "waits.ndjson").write_text(old)
    result = govrun(state, "--class", "ci", "--", "true")
    assert result.returncode == 0, result.stderr
    assert (state / "waits.ndjson.1").read_text() == old
    [line] = waits(state)
    assert line["outcome"] == "admitted" and line["slot"] == "shared"
    assert line["class"] == "ci" and line["queued_seconds"] < 1
    assert {"started_ns", "argv_hash", "repo", "branch", "session_id", "deadline"} <= set(line)


def test_a_real_wait_is_recorded(state, jobs, fake_holder):
    release = fake_holder("shared")
    job = jobs(state, ["true"], max_wait=0, env=ONE_SLOT)
    queued_in(state, "slot")
    time.sleep(1)
    release()
    assert job.wait(timeout=30) == 0
    [line] = waits(state)
    assert line["outcome"] == "admitted" and line["queued_seconds"] >= 0.9


def test_a_queue_timeout_exits_75_and_is_recorded(state, fake_holder):
    fake_holder("shared")
    result = govrun(state, "--max-wait", "1", "--", "true", env=ONE_SLOT)
    assert result.returncode == EXIT_QUEUE_TIMEOUT, result.stderr
    [line] = waits(state)
    assert line["outcome"] == "queue_timeout" and line["slot"] is None
    assert line["queued_seconds"] >= 1 and line["deadline"] is None


def test_the_command_sees_the_marker_when_it_starts(state, tmp_path):
    marker = tmp_path / "acquired.json"
    before = time.time()
    result = govrun(state, "--", "sh", "-c",
                    'cat "$1"; echo; echo "${GOVRUN_ACQUIRED_FILE-unset}"', "sh",
                    str(marker), env={"GOVRUN_ACQUIRED_FILE": str(marker)})
    assert result.returncode == 0, result.stderr
    seen, var = result.stdout.splitlines()
    assert set(json.loads(seen)) == {"acquired_at", "queued_seconds"}
    assert before <= json.loads(seen)["acquired_at"] <= time.time()
    assert var == "unset"


@pytest.mark.parametrize("args", [["--cores", "2"], []], ids=["cores-job", "slot-job"])
def test_the_marker_is_written_only_after_the_cores_wait(state, tmp_path, start,
                                                        fake_holder, args):
    marker = tmp_path / "acquired.json"
    release = fake_holder("core-0")
    job = start(*args, "--max-wait", "0", "--", "true",
                env={"GOVRUN_ACQUIRED_FILE": str(marker), "GOVRUN_FREE_GB": "100", "GOVRUN_CPU_BUSY": "0",
                     "GOVRUN_CORE_BUDGET": "2" if args else str(BUDGET)})
    queued_in(state, "cores")
    time.sleep(1)
    assert not marker.exists()
    if not args:
        assert not lock_is_free(state / "shared.lock")  # slot held, still no marker
    released = time.time()
    release()
    assert job.wait(timeout=30) == 0
    seen = json.loads(marker.read_text())
    assert seen["acquired_at"] >= released and seen["queued_seconds"] >= 0.9


def test_a_nested_govrun_leaves_the_first_marker_unchanged(state, tmp_path):
    marker, first = tmp_path / "acquired.json", tmp_path / "first.json"
    result = govrun(state, "--cores", "1", "--", "sh", "-c",
                    'cp "$1" "$2"; exec "$3" "$4" --cores 1 -- true', "sh",
                    str(marker), str(first), sys.executable, str(GOVRUN),
                    env={"GOVRUN_ACQUIRED_FILE": str(marker)})
    assert result.returncode == 0, result.stderr
    assert len(waits(state)) == 2  # the nested govrun really ran
    assert marker.read_text() == first.read_text()


@pytest.mark.parametrize("path", ["no-dir/m.json", ""], ids=["no-dir", "empty"])
@pytest.mark.parametrize("log_works", [True, False])
def test_an_unwritable_marker_exits_73_before_exec_and_frees_the_slot(
        state, tmp_path, monkeypatch, log_works, path):
    monkeypatch.chdir(tmp_path)  # an empty path puts the temporary file in the cwd
    if not log_works:
        (state / "hook-errors.log").mkdir()
    ran = tmp_path / "ran"
    result = govrun(state, "--", "touch", str(ran),
                    env={"GOVRUN_ACQUIRED_FILE": path and str(tmp_path / path)})
    assert result.returncode == EXIT_MARKER_FAILED, result.stderr
    assert not ran.exists()
    assert lock_is_free(state / "shared.lock")
    if log_works:
        assert "GOVRUN_ACQUIRED_FILE" in (state / "hook-errors.log").read_text()


@pytest.mark.parametrize("log_works", [True, False])
def test_an_unwritable_wait_record_still_runs_the_job(state, log_works):
    (state / "waits.ndjson").mkdir()
    if not log_works:
        (state / "hook-errors.log").mkdir()
    result = govrun(state, "--", "echo", "RAN")
    assert result.returncode == 0, result.stderr
    assert "RAN" in result.stdout
    if log_works:
        assert "wait record" in (state / "hook-errors.log").read_text()


@pytest.mark.parametrize("lock,queue", [("shared", "slot"), ("core-0", "cores")],
                         ids=["queued-for-slot", "waiting-for-cores"])
def test_a_job_waiting_longer_than_max_run_is_not_reaped(state, tmp_path, start,
                                                        fake_holder, lock, queue):
    """The run deadline starts at full admission. The last half is the known
    positive: the same reaper does end the same job once it has RUN too long."""
    marker = tmp_path / "acquired.json"
    release = fake_holder(lock)
    grace = {"GOVRUN_KILL_GRACE": "3"}
    job = start("--max-run", "3", "--max-wait", "0", "--", "sleep", "60",
                env={"CLAUDE_CODE_SESSION_ID": "wait-test", "GOVRUN_FREE_GB": "100", "GOVRUN_CPU_BUSY": "0", **ONE_SLOT,
                     "GOVRUN_ACQUIRED_FILE": str(marker),
                     "GOVRUN_CORE_BUDGET": str(BUDGET)})
    queued_in(state, queue)
    record = state / "jobs" / f"{job.pid}.json"
    time.sleep(3.5)  # longer than --max-run, counted from inside the queue
    assert govrun(state, "--reap", env=grace).returncode == 0
    assert job.poll() is None, "reaped while it was still waiting"
    assert json.loads(record.read_text())["deadline"] is None
    release()
    until(marker.exists, "the marker")
    acquired = json.loads(marker.read_text())["acquired_at"]
    assert json.loads(record.read_text())["deadline"] == pytest.approx(acquired + 3)
    time.sleep(max(0.0, acquired + 3.2 - time.time()))
    assert "rule overdue" in govrun(state, "--reap", env=grace).stdout
    assert job.wait(timeout=10) != 0


def test_twenty_jobs_at_once_give_twenty_valid_lines(state, start):
    started = [start("--cores", "1", "--max-wait", "0", "--", "true",
                     env={"GOVRUN_CORE_BUDGET": "20"}) for _ in range(20)]
    assert [p.wait(timeout=60) for p in started] == [0] * 20
    lines = waits(state)
    assert len({x["pid"] for x in lines}) == len(lines) == 20


def test_a_torn_line_does_not_swallow_the_next_record(state):
    record = state / "waits.ndjson"
    record.write_text('{"pid": 1, "queued_sec')
    for _ in range(2):
        assert govrun(state, "--", "true").returncode == 0
    torn, *whole = record.read_text().splitlines()
    assert torn == '{"pid": 1, "queued_sec'
    assert [json.loads(x)["outcome"] for x in whole] == ["admitted"] * 2


def test_status_summarises_waits_and_survives_a_damaged_record(state, tmp_path):
    env = _hook_env(tmp_path)

    def line():
        out = govrun(state, "--status", env=env)
        assert out.returncode == 0 and "Traceback" not in out.stderr, out.stderr
        return next(x for x in out.stdout.splitlines() if x.startswith("waits "))

    assert line() == "waits (last 24 h): no wait record"
    record = state / "waits.ndjson"
    record.write_bytes(b'\xff\x00{torn\n[1]\n{"queued_seconds": "x"}\n' + b"[" * 100000)
    assert line() == "waits (last 24 h): no wait record"
    now = time.time_ns()
    rows = [{"started_ns": now - 100 * 10**9, "queued_seconds": s, "outcome": "admitted"}
            for s in range(1, 10)]
    rows.append(dict(rows[0], queued_seconds=50, outcome="queue_timeout"))
    rows.append(dict(rows[0], started_ns=now - 90000 * 10**9, queued_seconds=999))
    record.write_text("{torn\n" + "".join(json.dumps(r) + "\n" for r in rows))
    assert line() == ("waits (last 24 h): jobs=10 queued median=5.5s p90=9.0s "
                      "max=50.0s queue_timeouts=1")
