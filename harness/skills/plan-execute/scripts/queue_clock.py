"""QUEUE-01 — two clocks for a gate that waits for the local govrun queue (references/verify-gates.md,
"`queue_wait_max`").

A gate that declares `queue_wait_max` runs here instead of `ship_state_io.run_deploy_argv`:
only the queue clock runs until govrun (or the argv's no-govrun branch) writes the file named by
GOVRUN_ACQUIRED_FILE, and the gate's `timeout` then counts from its `acquired_at`. A stop for the
queue is no verdict (`returncode` None, so `argv_outcome` says indeterminate), never a fail. The
whole process group is ended, so killed make and pytest workers free their slot.
"""

import contextlib
import os
import re
import signal
import subprocess
import tempfile
import time
from pathlib import Path

import gate_timing as gt
import land_state as lst
import proc_group as pg
import run_state_io as rsi
import safe_json as sj
import ship_state_io as ssio
import shipping_adapter as adapter
from ship_badges import STEP_PENDING

KILL_GRACE_S = 20              # SIGTERM, this long, then SIGKILL (the govrun reaper's grace)
POLL_S = 0.05
OUTPUT_MAX = 8 * 1024 * 1024   # bytes kept from the END of each stream
MARKER_ENV = "GOVRUN_ACQUIRED_FILE"
PROBE_ENV = "GOVRUN_PROBE"     # the runner's `govrun --help` text; the registry argv reads it instead of asking again
INACTIVE = "queue-rule: inactive (old govrun)"
GOVRUN_ENV = ("GOVRUN_STATE_DIR", "CLAUDE_CODE_SESSION_ID")
#: govrun's own exits that mean "the payload never started", read only when no marker exists.
NO_START = {75: "queue-wait", 73: "marker-write"}
#: Stops that land parks by name. `phase2-deadline` is not one: the phase-2 window resets on it.
PARKS = ("queue-wait", "marker-write", "probe-failed", "ci-check-path-bound")
_CALLS_GOVRUN = re.compile(r"(?<![\w-])govrun(?:\.py)?(?![\w.-])")


def registry_problem(g):
    """Why a registry entry's `queue_wait_max` is refused, or None."""
    for what, spec in (("gate", g), ("rerun_tests", g.get("rerun_tests") or {})):
        if "queue_wait_max" not in spec:
            continue
        q = spec["queue_wait_max"]
        if not isinstance(q, int) or isinstance(q, bool) or q <= 100:
            return f"{what}: queue_wait_max must be a whole number of seconds above 100, got {q!r}"
        if not _CALLS_GOVRUN.search("\n".join(spec.get("argv") or [])):
            return f"{what}: queue_wait_max needs an argv that calls govrun (it writes the acquired marker)"
    return None


def probe_govrun(env, govrun=None):
    """(two clocks?, the `--help` text the argv must reuse or None, why govrun gave no answer or None).
    Two clocks: it lists `acquired-file`, or it is not executable (the argv then writes the marker itself).
    `govrun`: the program that the caller itself put in front of the argv; without it, the one that a registry argv calls."""
    govrun = govrun or os.path.join(env.get("HOME") or os.path.expanduser("~"), ".claude", "scripts", "govrun")
    if not os.access(govrun, os.X_OK):
        return True, None, None
    try:
        res = subprocess.run([govrun, "--help"], capture_output=True, text=True, timeout=30,
                             env=env, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return False, None, str(e)
    if res.returncode != 0:
        return False, None, f"exit {res.returncode}"
    return bool(re.search(r"features:.*acquired-file", res.stdout or "")), res.stdout or "", None


def _marker(path):
    """`acquired_at` from the marker, or None while it is absent or unreadable."""
    try:
        return float(sj.load_dict(Path(path).read_text())["acquired_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _end_group(proc):
    """SIGTERM the child's group, wait up to the grace for it to empty, then SIGKILL it. The child
    leads its own session, so its pid is the group id, also after the child itself was reaped."""
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    end = time.monotonic() + KILL_GRACE_S
    while time.monotonic() < end:
        proc.poll()
        try:
            os.killpg(proc.pid, 0)
        except OSError:
            break
        time.sleep(POLL_S)
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    pg.kill_group(proc)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=pg.REAP_S)


def _wait(proc, start, timeout, queue_wait_max, marker):
    """(why we stopped it or None, monotonic admission time or None)."""
    cut_at, cut_cause = lst.cut()
    acquired = None
    while True:
        rc = proc.poll()               # before the marker read: it is written before the payload runs
        if marker and acquired is None and (at := _marker(marker)) is not None:
            now = time.monotonic()
            acquired = min(max(now - (time.time() - at), start), now, start + queue_wait_max)
        if rc is not None:
            return None, acquired
        now = time.monotonic()
        if cut_at is not None and now >= cut_at:
            return cut_cause, acquired
        if marker and acquired is None:
            if now - start >= queue_wait_max:
                return "queue-wait", None
        elif now >= (acquired if marker else start) + timeout:
            return "timeout", acquired
        time.sleep(POLL_S)


def _tail(f):
    f.seek(0, os.SEEK_END)
    f.seek(max(0, f.tell() - OUTPUT_MAX))
    return f.read().decode("utf-8", "replace")


def _spawn(argv, cwd, env, timeout, queue_wait_max, marker):
    """Run argv in its own process group: (returncode, stdout, stderr, stop, acquired, start, end)."""
    previous = {}
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        start = time.monotonic()
        proc = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err, start_new_session=True)

        def _reap(signum, _frame):     # our own death must not orphan the new session
            pg.kill_group(proc)
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)

        for sig in pg._FATAL:
            with contextlib.suppress(ValueError, OSError):   # not the main thread
                previous[sig] = signal.signal(sig, _reap)
        try:
            stop, acquired = _wait(proc, start, timeout, queue_wait_max, marker)
            if stop:
                _end_group(proc)
            end = time.monotonic()
        except BaseException:
            pg.kill_group(proc)
            raise
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
        return proc.returncode, _tail(out), _tail(err), stop, acquired, start, end


def _result(rc, stdout, stderr, cause, **facts):
    """A `run_deploy_argv`-shaped result. A cause in PARKS or `phase2-deadline` is no verdict."""
    res = {"returncode": rc, "stdout": stdout, "stderr": stderr, "timed_out": cause == "timeout",
           "cause": cause, **facts}
    if cause:
        res.update(returncode=None, error=cause)
        if cause != "timeout":
            res["stop"] = cause
    return res


def _ask(env_allowlist, env_extra, govrun=None):
    """`probe_govrun` in the gate's environment, as (two clocks?, env for the argv, why it failed).
    Its one answer serves runner and argv: two probes could disagree."""
    two, text, failed = probe_govrun({**ssio.build_allowlisted_env([*(env_allowlist or []), *GOVRUN_ENV]),
                                      **(env_extra or {})}, govrun)
    return two, {} if text is None or govrun else {PROBE_ENV: text}, failed


def _unstarted(why, cause, timeout):
    return _result(None, f"{why}: not a test result\n", "", cause, exit_code=None, govrun_exit=None,
                   admitted=False, queued_seconds=0.0, run_seconds=0.0, run_limit=timeout)


def run(argv, *, cwd, timeout, queue_wait_max=None, env_allowlist=None, env_extra=None, govrun=None):
    """`run_deploy_argv` with a process-group kill and, with `queue_wait_max`, the two clocks.
    Without it (or on an old govrun) one clock of `timeout` seconds runs from the start."""
    bad = ssio.argv_problem(argv)
    if bad:
        return bad
    cut_at, cut_cause = lst.cut()
    if cut_at is not None and cut_at <= time.monotonic():
        return _unstarted(f"{cut_cause}: no time left, not started", cut_cause, timeout)
    env = ssio.build_allowlisted_env(env_allowlist)
    env.update({k: v for k, v in (env_extra or {}).items() if v})
    two, probe_env, failed = _ask(env_allowlist, env_extra, govrun) if queue_wait_max else (False, {}, None)
    if failed:
        return _unstarted(f"govrun --help failed ({failed}), nothing ran", "probe-failed", timeout)
    env.update(probe_env)
    note = INACTIVE + "\n" if queue_wait_max and not two else ""
    with tempfile.TemporaryDirectory(prefix="queue-clock-") as d:   # one marker path per run
        marker = os.path.join(d, "acquired.json") if two else None
        if marker:
            env[MARKER_ENV] = marker
        try:
            rc, stdout, stderr, stop, acquired, start, end = _spawn(argv, cwd, env, timeout,
                                                                    queue_wait_max, marker)
        except (OSError, subprocess.SubprocessError) as e:
            return {"returncode": None, "stdout": "", "stderr": str(e), "timed_out": False,
                    "error": "exec-error"}
    cause, govrun_exit = stop, None
    if stop is None and acquired is None and queue_wait_max and rc in NO_START:
        cause, govrun_exit = NO_START[rc], rc
    wall = end - start
    if two:
        admitted = acquired is not None
        queued, ran = (acquired - start, end - acquired) if admitted else (wall, 0.0)
    else:                      # one clock: the wait and the run cannot be told apart
        admitted = None
        queued, ran = (wall, 0.0) if govrun_exit else (None, wall)
    if cause == "queue-wait":
        stdout += f"\nno slot in {queue_wait_max if stop else round(wall)} s: not a test result\n"
    elif cause == "marker-write":
        stdout += "\ngovrun could not write the acquired marker, nothing ran: not a test result\n"
    elif cause == "timeout":
        stderr = f"timeout after {timeout}s\n" + stderr
    elif cause:
        stdout += f"\n{cause}: stopped at the deadline: not a test result\n"
    return _result(rc, stdout, note + stderr, cause, exit_code=None if stop else rc,
                   govrun_exit=govrun_exit, admitted=admitted,
                   queued_seconds=None if queued is None else round(queued, 1),
                   run_seconds=round(ran, 1), run_limit=timeout,
                   **({"queue_rule": INACTIVE} if note else {}))


def attempt(res, kind, lane, **more):
    """The `gate_run` fields of one attempt, from a `run` result."""
    keys = ("exit_code", "govrun_exit", "admitted", "queued_seconds", "run_seconds", "run_limit",
            "cause", "queue_rule")
    rec = {"attempt_kind": kind, "lane": lane, **{k: res.get(k) for k in keys}, **more}
    if "outcome" not in rec:
        o = ssio.argv_outcome(res)
        rec["outcome"] = "skipped" if o == "indeterminate" else o
    return rec


def run_gate(g, argv, *, cwd, env_allowlist, env_extra, kind="first", lane="local", govrun=None):
    """`run` for a registry gate (its own `timeout`, cut only by a named deadline), with its attempt."""
    res = run(argv, cwd=cwd, timeout=int(g.get("timeout") or 1200), queue_wait_max=g["queue_wait_max"],
              env_allowlist=env_allowlist, env_extra=env_extra, govrun=govrun)
    return {**res, "attempts": [attempt(res, kind, lane)]}


def run_ship_step(plan_dir, session_id, sd):
    """A `pre_deploy` gate step with `queue_wait_max`: `run_gate`, plus its `gate_run` event."""
    t0 = time.monotonic()
    res = run_gate(sd, sd["argv"], cwd=sd["cwd"], env_allowlist=sd.get("env_allowlist"), env_extra=None)
    gt.log_run(plan_dir, "pre-deploy", session_id, sd["name"], time.monotonic() - t0,
               ssio.argv_outcome(res, sd.get("indeterminate_exit")), res.get("stdout") or "", res)
    return res


def ship_undecided(plan_dir, session_id, state, step, res, persist):
    """A queue stop on a shipping step is no verdict: the step stays pending, the plan halts with the cause."""
    state["steps"][step] = STEP_PENDING
    persist(plan_dir, session_id, state)
    cause, excerpt = res["stop"], adapter.redact(res.get("stdout") or "")
    rsi.log_event(plan_dir, "post_session_gate_undecided", session_ids=[session_id], step=step,
                  cause=cause, resumable=True)
    rsi.set_halt(plan_dir, f"{session_id}: shipping stopped at {step} ({cause}), not a test result",
                 session_id, detail=f"{excerpt}\nNothing was shipped. Clear the halt "
                                    f"and run:\n\n  run.py ship-begin {plan_dir} --session "
                                    f"{session_id} --resume\n")
    return {"action": "failed", "session": session_id, "reason": cause, "failed_step": step,
            "stderr_excerpt": excerpt, "resumable": True}


def lease_seconds(step):
    """The longest a shipping step can run, for its lease: the queue wait comes on top of the run limit."""
    queued = step["queue_wait_max"] + KILL_GRACE_S if step.get("queue_wait_max") else 0
    return (step.get("timeout") or 0) + queued


def park_brief(results, plan_dir):
    """(cause, brief) for a land whose undecided gates stopped for a named queue or path cause, else None."""
    found = [(r["gate_id"], r["stop"]) for r in results
             if r.get("outcome") == "skipped" and r.get("stop") in PARKS]
    if not found:
        return None
    lines = "\n".join(f"  {g}: {c}" for g, c in found)
    return found[0][1], (
        "LAND PARKED — the re-gate stopped before it could decide:\n" + lines + "\n\nThis is not a "
        "test result. Nothing was pushed. Run:\n\n"
        f"  run.py land {plan_dir}\n\n")
