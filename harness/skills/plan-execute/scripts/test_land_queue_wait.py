"""QUEUE-01 — a gate with `queue_wait_max` gets its run limit from full admission, not from process start.

    pytest skills/plan-execute/scripts/test_land_queue_wait.py -q

The govrun under test is the checkout's own, copied into a temporary HOME with its own state folder.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import gate_timing as gt  # noqa: E402
import land_gate as lgt  # noqa: E402
import land_state as lst  # noqa: E402
import queue_clock as qc  # noqa: E402
import remote_gate as rg  # noqa: E402
import ship_state_io as ssio  # noqa: E402
import shipping  # noqa: E402
from _land_fixture import build_repo, isolate, work  # noqa: E402
from land_test_support import _inproc_session  # noqa: E402,F401
from test_land_remote_gate import events, fakes  # noqa: E402
from test_land_repair import _gate, _land, _state  # noqa: E402

REPO = SCRIPTS.parents[2]
ENV = ["GOVRUN_STATE_DIR", "CLAUDE_CODE_SESSION_ID"]


def install_govrun(tmp_path, monkeypatch, src=None):
    """A temporary HOME whose ~/.claude/scripts holds a govrun build (default: this checkout's)."""
    scripts = tmp_path / "home" / ".claude" / "scripts"
    scripts.mkdir(parents=True)
    for f in (src or REPO / "scripts").glob("govrun*"):
        shutil.copy(f, scripts / f.name)
    # govrun_overflow imports safe_json from the deployed sibling folder ~/.claude/skills/plan-execute/scripts
    (tmp_path / "home" / ".claude" / "skills" / "plan-execute" / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPTS / "safe_json.py", tmp_path / "home" / ".claude" / "skills" / "plan-execute" / "scripts")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GOVRUN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("GOVRUN_SLOTS", raising=False)
    (tmp_path / "state").mkdir()  # one slot, so one holder makes the next job wait, however much memory is free
    (tmp_path / "state" / "config.json").write_text('{"slots": [{"name": "shared", "workers": 4, "classes": ["ci", "interactive"]}]}')
    return scripts / "govrun"


class Holder:
    """A real govrun job that keeps the one slot until `release()`."""

    def __init__(self, govrun, tmp_path):
        self.go, held = tmp_path / "release", tmp_path / "held"
        self.p = subprocess.Popen(
            [str(govrun), "--class", "ci", "--", "sh", "-c",
             # at most 3000 passes (5 min or more): a killed pytest run must not leave the loop behind
             f"touch '{held}'; n=0; while [ ! -f '{self.go}' ] && [ $n -lt 3000 ]; do sleep 0.1; n=$((n+1)); done"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 60
        while not held.exists():
            assert time.monotonic() < end, "the holder never got the slot"
            time.sleep(0.05)

    def release(self):
        self.go.touch()
        self.p.wait(timeout=30)


def queued_gate(payload, **extra):
    """An argv gate that queues on the temporary govrun, with the marker rule's argv."""
    return {"kind": "argv", "cwd": ".", "timeout": 4, "queue_wait_max": 160, "env_allowlist": ENV,
            "argv": ["bash", "-c", '"$HOME/.claude/scripts/govrun" --class ci --max-wait 60 -- sh -c "$1"',
                     "gate", payload], **extra}


def execute(tmp_path, g):
    return rg.execute(g, str(tmp_path), g["timeout"], {}, str(tmp_path), "verify", "s01")


def test_wait_for_the_slot_does_not_eat_the_run_limit(tmp_path, monkeypatch):
    """The reproduction: the wait is longer than the gate's limit, and the command then needs its run time."""
    holder = Holder(install_govrun(tmp_path, monkeypatch), tmp_path)
    g = queued_gate("sleep 0.5; echo ran")
    release = threading.Timer(g["timeout"] + 1, holder.release)
    release.start()
    try:
        res = execute(tmp_path, g)
    finally:
        release.join()
    assert ssio.argv_outcome(res) == "pass" and "ran" in res["stdout"], res


# ---- the matrix: marker {at once, late inside the bound, never, after the bound} x {passes, fails, hangs} ----
QMAX, LIMIT, LATE, NEEDS = 8, 5, 2, 4          # LATE + NEEDS > LIMIT: one clock would cut the late cells
WHEN = {"at-once": 0, "late": LATE, "never": None, "after": QMAX + 20}
PAYLOAD = """
import json, os, sys, time
when, what = sys.argv[1], sys.argv[2]
if when != "None":
    time.sleep(float(when))
    m = os.environ["GOVRUN_ACQUIRED_FILE"]
    open(m + ".tmp", "w").write(json.dumps({"acquired_at": time.time()}))
    os.replace(m + ".tmp", m)
if what == "hangs":
    time.sleep(120)
time.sleep(0 if when == "None" else %d)
sys.exit(1 if what == "fails" else 0)
""" % NEEDS
CELLS = [(m, c, "queue-wait" if m == "after" or (m, c) == ("never", "hangs") else
          "timeout" if c == "hangs" else None, "pass" if c == "passes" else "fail")
         for m in WHEN for c in ("passes", "fails", "hangs")]


@pytest.fixture
def direct(tmp_path, monkeypatch):
    """A HOME with no govrun (the two clocks apply) and a short kill grace."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(qc, "KILL_GRACE_S", 1)


@pytest.mark.parametrize("marker,command,cause,verdict", CELLS, ids=[f"{m}-{c}" for m, c, *_ in CELLS])
def test_matrix(tmp_path, direct, marker, command, cause, verdict):
    res = qc.run([sys.executable, "-c", PAYLOAD, str(WHEN[marker]), command], cwd=tmp_path,
                 timeout=LIMIT, queue_wait_max=QMAX)
    assert res["cause"] == cause, res
    # I3: a stop is undecided, never a fail; I5: an exit before any marker is judged by its code.
    assert ssio.argv_outcome(res) == ("indeterminate" if cause else verdict), res
    assert res["timed_out"] == (cause == "timeout")
    if cause == "queue-wait":
        assert f"no slot in {QMAX} s: not a test result" in res["stdout"] and not res["admitted"]
    if cause == "timeout":                                    # I1: the run limit counts from admission
        assert res["admitted"] and res["run_seconds"] >= LIMIT - 0.2, res
    # I2: never past queue_wait_max + timeout + grace (20 s slack for a loaded machine)
    assert (res["queued_seconds"] or 0) + res["run_seconds"] <= QMAX + LIMIT + qc.KILL_GRACE_S + 20, res


def test_phase2_cut_is_indeterminate_with_its_cause(tmp_path, direct, monkeypatch):
    monkeypatch.setitem(lst._PHASE2_DEADLINE, "at", time.monotonic() + 2)
    res = qc.run([sys.executable, "-c", PAYLOAD, "0", "hangs"], cwd=tmp_path, timeout=60, queue_wait_max=160)
    assert res["cause"] == "phase2-deadline" and ssio.argv_outcome(res) == "indeterminate", res


# ---- the real govrun ----
def test_govrun_queue_timeout_with_no_marker_is_skipped(tmp_path, monkeypatch):
    holder = Holder(install_govrun(tmp_path, monkeypatch), tmp_path)
    g = queued_gate("echo ran")
    g["argv"][2] = g["argv"][2].replace("--max-wait 60", "--max-wait 2")
    try:
        res = execute(tmp_path, g)
    finally:
        holder.release()
    assert (res["cause"], res["govrun_exit"], ssio.argv_outcome(res, 3)) == ("queue-wait", 75, "indeterminate"), res
    assert "ran" not in res["stdout"]


def test_admission_signal_error_is_not_queue_timeout(tmp_path, monkeypatch):
    install_govrun(tmp_path, monkeypatch)
    g = queued_gate("echo PAYLOAD")
    g["argv"][2] = "GOVRUN_ACQUIRED_FILE=/nonexistent/dir/m " + g["argv"][2]
    res = execute(tmp_path, g)
    assert (res["cause"], res["govrun_exit"], ssio.argv_outcome(res)) == ("marker-write", 73, "indeterminate"), res
    assert "PAYLOAD" not in res["stdout"]


def test_a_hung_payload_is_gone_after_the_kill_and_frees_the_slot(tmp_path, monkeypatch):
    govrun = install_govrun(tmp_path, monkeypatch)
    monkeypatch.setattr(qc, "KILL_GRACE_S", 2)
    pid = tmp_path / "child.pid"
    res = execute(tmp_path, queued_gate(f"sleep 300 & echo $! > '{pid}'; wait"))
    assert res["cause"] == "timeout" and res["admitted"], res
    with pytest.raises(ProcessLookupError):
        for _ in range(100):
            os.kill(int(pid.read_text()), 0)
            time.sleep(0.1)
    assert subprocess.run([str(govrun), "--class", "ci", "--max-wait", "30", "--", "true"],
                          check=False, timeout=60).returncode == 0


# ---- the registry's own argv ----
REGISTRY = json.loads((REPO / ".claude" / "eval-gates.json").read_text())
#: gate: (spec, the --max-wait before this change)
RULED = {"ci-check": (REGISTRY["ci-check"], 1500), "land-tests": (REGISTRY["land-tests"], 1500),
         "finish-tests": (REGISTRY["finish-tests"], 1500),
         "rerun_tests": (REGISTRY["ci-check"]["rerun_tests"], 600)}


@pytest.mark.parametrize("name", RULED)
def test_registry_argv_values(name):
    spec, before = RULED[name]
    text = spec["argv"][2]
    new, old = re.findall(r'R="\$G --class ci --max-wait (\d+)(?: --max-run (\d+))? --"', text)
    assert "features:.*max-run" in text and "GOVRUN_ACQUIRED_FILE" in text
    assert int(new[0]) == spec["queue_wait_max"] - 100
    assert int(new[1]) == spec["timeout"] + qc.KILL_GRACE_S + 60
    assert int(old[0]) == min(before, spec["timeout"] - 100) and old[1] == ""
    assert qc.registry_problem(spec if name != "rerun_tests" else REGISTRY["ci-check"]) is None


def test_registry_refuses_the_field_without_govrun():
    assert "govrun" in qc.registry_problem({"argv": ["make", "ci"], "queue_wait_max": 3600})
    with pytest.raises(shipping.StepResolveError):
        shipping.gate_descriptor("g", {"kind": "argv", "argv": ["true"], "queue_wait_max": 3600}, lambda: ".")


def test_digest_is_unchanged_without_the_field():
    base = {"kind": "argv", "argv": ["make"], "cwd": ".", "timeout": 9}
    d = lambda **kw: lgt._gate_set_digest([("g", {**base, **kw})])  # noqa: E731
    assert d() == d(queue_wait_max=None) != d(queue_wait_max=200) != d(queue_wait_max=300)


def _registry_run(tmp_path, monkeypatch, src=None):
    """ci-check's real argv against a held slot, its long govrun waits cut to 2 s."""
    holder = Holder(install_govrun(tmp_path, monkeypatch, src), tmp_path)
    text = re.sub(r"--max-wait \d+", "--max-wait 2", REGISTRY["ci-check"]["argv"][2])
    try:
        t0 = time.monotonic()
        active = qc.probe_govrun(dict(os.environ))[0]
        probe_s = time.monotonic() - t0
        res = qc.run(["bash", "-c", text], cwd=tmp_path, timeout=60, queue_wait_max=160, env_allowlist=ENV)
    finally:
        holder.release()
    assert probe_s < 30, probe_s
    assert (res["cause"], res["govrun_exit"], ssio.argv_outcome(res)) == ("queue-wait", 75, "indeterminate"), res
    return active, res


def test_new_govrun_gets_the_two_clocks(tmp_path, monkeypatch):
    active, res = _registry_run(tmp_path, monkeypatch)
    assert active and "queue_rule" not in res and res["admitted"] is False, res


def test_old_govrun_keeps_single_clock(tmp_path, monkeypatch):
    """The build installed before this change, copied as one folder (fixtures/old_govrun.tar.gz)."""
    old = tmp_path / "old"
    with tarfile.open(SCRIPTS.parent / "fixtures" / "old_govrun.tar.gz") as tar:
        tar.extractall(old, filter="data")
    active, res = _registry_run(tmp_path, monkeypatch, old)
    assert not active and res["queue_rule"] == qc.INACTIVE and qc.INACTIVE in res["stderr"], res
    assert res["admitted"] is None and res["run_limit"] == 60


@pytest.mark.parametrize("max_run,ends", [(True, "pass"), (False, "fail")])
def test_reaper_deadline_never_cuts_run_limit(tmp_path, monkeypatch, max_run, ends):
    """The real reaper, its class default cut to 1 s: with the argv's --max-run a payload past that
    default but inside the gate's limit passes; without it (the control) the reaper ends it."""
    govrun = install_govrun(tmp_path, monkeypatch)
    reaper = govrun.parent / "govrun_reaper.py"
    body = reaper.read_text()
    assert '"ci": 2700' in body
    reaper.write_text(body.replace('"ci": 2700', '"ci": 1'))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "queue-wait-test")
    started = tmp_path / "started"
    g = queued_gate(f"touch '{started}'; sleep 6; echo ran", timeout=30)
    if max_run:
        g["argv"][2] = g["argv"][2].replace("--max-wait 60", f"--max-wait 60 --max-run {30 + qc.KILL_GRACE_S + 60}")

    reaped = []

    def reap():
        end = time.monotonic() + 60
        while not started.exists() and time.monotonic() < end:
            time.sleep(0.05)
        time.sleep(2)
        reaped.append(subprocess.run([str(govrun), "--reap"], check=False, timeout=60,
                                     env={**os.environ, "GOVRUN_KILL_GRACE": "1"}, capture_output=True))

    t = threading.Thread(target=reap)
    t.start()
    res = execute(tmp_path, g)
    t.join()
    assert [r.returncode for r in reaped] == [0], reaped   # in the test thread: a reaper that failed proves nothing
    assert ssio.argv_outcome(res) == ends, res


# ---- the pre-deploy (ship-run) path ----
def ship(tmp_path, monkeypatch, g):
    sd = shipping.gate_descriptor("g", g, lambda: str(tmp_path))
    state = {"steps": {sd["name"]: "pending"}, "declared_steps": [sd["name"]], "failures": {}}
    monkeypatch.setattr(shipping, "_reload", lambda p, s: ({}, [sd], state))
    monkeypatch.setattr(shipping, "_refuse_if_lease_lost", lambda *a: None)
    monkeypatch.setattr(shipping, "_persist_state", lambda *a: None)
    monkeypatch.setattr(shipping, "ship_finalize", lambda *a, **k: {"action": "done"})
    return (lambda: shipping.ship_run_argv(str(tmp_path), "s01", sd["name"])), state, sd


def test_pre_deploy_queue_stop_is_undecided_and_a_late_admission_gets_the_run_limit(tmp_path, monkeypatch):
    holder = Holder(install_govrun(tmp_path, monkeypatch), tmp_path)
    g = queued_gate("sleep 0.5; echo ran")
    g["argv"][2] = g["argv"][2].replace("--max-wait 60", "--max-wait 2")
    run, state, sd = ship(tmp_path, monkeypatch, g)
    assert shipping._lease_budget([sd])[sd["resource"]] >= 160 + 4 + qc.KILL_GRACE_S
    release = None
    try:
        out = run()
        assert (out["action"], out["reason"]) == ("failed", "queue-wait"), out
        assert state["steps"][sd["name"]] == "pending" and not state["failures"], state
        assert "ship-begin" in (tmp_path / "HALT_NOTICE.txt").read_text()
        sd["argv"][2] = sd["argv"][2].replace("--max-wait 2", "--max-wait 60")
        release = threading.Timer(sd["timeout"] + 1, holder.release)     # the wait is longer than the run limit
        release.start()
        assert run() == {"action": "done"}, state
    finally:
        if release:
            release.join()
        else:
            holder.release()
    ev = events(tmp_path, "gate_run")
    assert [(e["phase"], e["outcome"]) for e in ev] == [("pre-deploy", "skipped"), ("pre-deploy", "pass")], ev


# ---- the probe ----
@pytest.mark.parametrize("how", ["timeout", "exit", "oserror"])
def test_a_failed_probe_runs_nothing_and_is_never_a_timeout(tmp_path, monkeypatch, how):
    install_govrun(tmp_path, monkeypatch)
    real = subprocess.run

    def flaky(argv, *a, **k):
        if argv[-1] != "--help":
            return real(argv, *a, **k)
        if how == "exit":
            return subprocess.CompletedProcess(argv, 1, "features: acquired-file max-run", "")
        raise subprocess.TimeoutExpired(argv, 30) if how == "timeout" else OSError("fork")

    monkeypatch.setattr(qc.subprocess, "run", flaky)
    res = execute(tmp_path, queued_gate(f"touch '{tmp_path / 'ran'}'"))
    assert (res["cause"], res["timed_out"], ssio.argv_outcome(res)) == ("probe-failed", False, "indeterminate"), res
    assert not (tmp_path / "ran").exists() and "queue_rule" not in res and "probe-failed" in qc.PARKS


@pytest.mark.parametrize("name", RULED)
@pytest.mark.parametrize("new", [True, False], ids=["new", "old"])
def test_the_registry_argv_takes_the_runners_probe_answer(tmp_path, monkeypatch, name, new):
    """The installed govrun answers the argv's own --help the other way round (a failed or changed
    probe): the argv must still follow the answer the runner read, and not pass it to the payload."""
    scripts = tmp_path / ".claude" / "scripts"
    scripts.mkdir(parents=True)
    other = "" if new else "features: acquired-file max-run"
    (scripts / "govrun").write_text(f'#!/bin/sh\n[ "$1" = --help ] && {{ echo "{other}"; exit 0; }}\n'
                                    'printf "%s|%s\\n" "$*" "${GOVRUN_PROBE-unset}" > "$HOME/seen"\necho "1 passed"\n')
    (scripts / "govrun").chmod(0o755)
    (tmp_path / "skills" / "plan-execute" / "scripts").mkdir(parents=True)
    (tmp_path / "skills" / "plan-execute" / "scripts" / "test_finish_x.py").touch()
    (tmp_path / "skills" / "plan-execute" / "scripts" / "test_land_x.py").touch()
    monkeypatch.setenv("HOME", str(tmp_path))
    answer = "features: acquired-file max-run waits" if new else "usage: govrun"
    subprocess.run(RULED[name][0]["argv"], cwd=tmp_path, check=True, timeout=60, capture_output=True,
                   env={**os.environ, "GOVRUN_PROBE": answer})
    args, left = (tmp_path / "seen").read_text().strip().rsplit("|", 1)
    assert ("--max-run" in args) == new and left == "unset", args


# ---- through run.py land ----
MARK = ('printf \'{"acquired_at": %s}\' "`date +%s`" > "$GOVRUN_ACQUIRED_FILE"; ')   # the direct branch


def queued_land_gate(script, **extra):
    return {"kind": "argv", "cwd": ".", "timeout": 60, "queue_wait_max": 160,
            "argv": ["bash", "-c", "# govrun\n" + script], **extra}


def parked_land(tmp_path, monkeypatch, g, cirun=None):
    monkeypatch.setenv("HOME", str(tmp_path))
    fx = build_repo(tmp_path, gates={"marker-gate": g})
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    if cirun:
        fakes(tmp_path, monkeypatch, cirun, keep_path=True)
    return iso, _land(iso)[1]


def test_queue_wait_at_land_parks_with_named_cause(tmp_path, monkeypatch):
    iso, out = parked_land(tmp_path, monkeypatch, queued_land_gate("exit 75"))
    assert (out.get("kind"), out.get("cause")) == ("gate-indeterminate", "queue-wait"), json.dumps(out)[:6000]
    assert "queue-wait" in out["brief"] and "run.py land" in out["brief"], out["brief"]
    ev = events(iso["plan_dir"], "gate_run")
    assert [(e["attempt_kind"], e["outcome"], e["govrun_exit"]) for e in ev] == [("first", "skipped", 75)], ev
    leases = [e["event"] for e in map(json.loads, (Path(iso["plan_dir"]) / "run.ndjson").read_text().splitlines())
              if e["event"].startswith("lease_")]
    assert leases and leases.count("lease_acquired") == leases.count("lease_released"), leases


def test_combined_path_parks_at_path_bound_outside_phase2(tmp_path, monkeypatch):
    g = queued_land_gate(MARK + "sleep 120", remote="unit", path_bound=8)
    iso, out = parked_land(tmp_path, monkeypatch, g, cirun=[[75, "network"]])
    assert (out["kind"], out["cause"]) == ("gate-indeterminate", "ci-check-path-bound"), out
    assert "run.py land" in out["brief"] and _state(iso)["gates"][0]["outcome"] == "skipped", out
    ev = events(iso["plan_dir"], "gate_run")
    assert [(e["attempt_kind"], e["lane"], e["cirun_exit"] if e["lane"] == "remote" else None) for e in ev] == [
        ("first", "remote", 75), ("local-fallback", "local-fallback", None)], ev
    assert ev[-1]["cause"] == "ci-check-path-bound" and ev[-1]["outcome"] == "skipped", ev


def test_targeted_rerun_gets_full_run_budget_after_admission(tmp_path, monkeypatch):
    ledger = tmp_path / ".gearbox-state" / "land" / "load-flaky.ndjson"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({"test": "tests/t.py::test_a[load 1]"}) + "\n")
    # 4 s of queue, then 3 s of run, on a 5 s limit: one clock would cut it
    rerun = {"timeout": 5, "queue_wait_max": 160, "argv": [
        "bash", "-c", "# govrun\nsleep 4; " + MARK + 'sleep 3; echo "1 passed in 3.0s"', "rerun"]}
    loaded = ('if [ -f BROKEN ]; then echo "FAILED tests/t.py::test_a[load 1] - slow"; '
              'echo "1 failed, 3 passed in 1.0s"; exit 1; fi')
    monkeypatch.setenv("HOME", str(tmp_path))
    fx = build_repo(tmp_path, gates={"ci-gate": _gate(tmp_path, loaded, rerun_tests=rerun)}, built=True)
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "BROKEN", "x\n")
    out = _land(iso)[1]
    assert out["action"] == "land-awaits-review", out
    alone = _state(iso)["gates"][0]["rerun_alone"]
    assert alone["queued_seconds"] >= 2 and alone["run_seconds"] >= 2, alone
    ev = [e for e in events(iso["plan_dir"], "gate_run") if e.get("attempt_kind") == "targeted-rerun"]
    assert len(ev) == 1 and ev[0]["outcome"] == "pass" and ev[0]["run_seconds"] == alone["run_seconds"], ev


# ---- the criterion-7 queries in verify-gates.md ----
def test_acceptance_queries(tmp_path):
    doc = (SCRIPTS.parent / "references" / "verify-gates.md").read_text()
    q: dict = {}
    exec(doc.split("<!-- criterion-7-queries -->\n```python\n")[1].split("\n```")[0], q)

    def log(kind, lane, outcome, **res):
        r = {"queued_seconds": 1, "run_seconds": 10, "run_limit": 3000, **res}
        gt.log_run(tmp_path, "land", None, "ci-check", 11, outcome, "", {"attempts": [
            qc.attempt({**r, "returncode": None}, kind, lane, outcome=outcome,
                       **{k: res[k] for k in ("cirun_exit",) if k in res})]})

    log("local-fallback", "local-fallback", "pass")
    log("targeted-rerun", "local", "pass")
    log("first", "local", "skipped", cause="queue-wait", govrun_exit=75, run_seconds=0)     # an intentional park
    log("first", "remote", "skipped", cirun_exit=75)
    read = lambda: [json.loads(x) for x in (tmp_path / "run.ndjson").read_text().splitlines()]  # noqa: E731
    got = q["criterion7"](read())
    paths = got["paths"]
    assert paths["ci-check local fallback"]["runs"] == 1 and paths["ci-check targeted re-run"]["runs"] == 1
    assert paths["ci-check remote"]["runs"] == 1 and not paths["ci-check remote"]["checked"]
    assert sum(p["queue_fails"] for p in paths.values()) == 0 == got["early_time_limits"]
    assert paths["ci-check local fallback"]["parks"] == {}
    log("local-fallback", "local-fallback", "fail", cause=None, govrun_exit=75, run_seconds=0)   # the defect
    log("first", "local", "skipped", cause="timeout", run_seconds=100)
    got = q["criterion7"](read())
    assert got["paths"]["ci-check local fallback"]["queue_fails"] == 1 and got["early_time_limits"] == 1
    lease = [{"event": e, "plan": "p", "resource": "r", "ts": f"2026-12-01T00:{m}:00Z"}
             for e, m in (("lease_acquired", "00"), ("lease_released", "07"))]
    assert q["longest_land_hold"](lease) == 420
