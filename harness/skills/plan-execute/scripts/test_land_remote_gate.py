"""WIRE-01 — a gate with `remote: <target>` runs on AWS through cirun, falls back on exit 75 only.

    pytest skills/plan-execute/scripts/test_land_remote_gate.py -q

A fake `cirun` and `govrun` sit first on PATH and answer from a config file (the gate env is an
allowlist, so env vars do not reach them). Exit-code mapping runs through `remote_gate.execute`;
the land path runs through real `run.py land` (land_gate.step_gate); session verify runs through
`verify.verify_run_argv`.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import gate_expect as gx  # noqa: E402
import land_gate as lgt  # noqa: E402
import land_state as lst  # noqa: E402
import remote_gate as rg  # noqa: E402
import shipping as shp  # noqa: E402
import ship_state_io as ssio  # noqa: E402
import verify as vfy  # noqa: E402
from _land_fixture import build_repo, isolate, main_side, run_cli, work  # noqa: E402
from test_verify import _begin_doing, _verify_sess, make_plan, write_closeout  # noqa: E402


FAKE_CIRUN = f"""#!{sys.executable}
import json, os, sys
d = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(d, "cfg.json")))
if sys.argv[1:2] == ["status"]:                    # the cost answer the gate asks for before it uses AWS
    open(os.path.join(d, "status.log"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
    sys.exit(0)
open(os.path.join(d, "kind.log"), "a").write(json.dumps(os.environ.get("CIRUN_RUN_KIND")) + "\\n")
open(os.path.join(d, "cirun.log"), "a").write(json.dumps(sys.argv[1:]) + "\\n")
open(os.path.join(d, "cirun.env"), "w").write(json.dumps(sorted(os.environ)))
n = sum(1 for _ in open(os.path.join(d, "cirun.log")))
step = cfg["cirun"][min(n, len(cfg["cirun"])) - 1]
print(json.dumps({{"exit": step[0], "reason": step[1], "url": "https://gh/run/7", "duration_s": 3.5,
                  "failed": step[2] if len(step) > 2 else [], "excerpt": step[3] if len(step) > 3 else ""}}))
sys.exit(step[0])
"""
FAKE_GOVRUN = f"""#!{sys.executable}
import json, os, subprocess, sys
d = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(d, "cfg.json")))
a = sys.argv[1:]
if a == ["--help"]:
    open(os.path.join(d, "govrun-help.env"), "w").write(json.dumps(sorted(os.environ)))
    print("usage: govrun [--class ci|interactive]" + (" [--max-run S]" if cfg.get("max_run", True) else ""))
    sys.exit(0)
open(os.path.join(d, "govrun.log"), "a").write(json.dumps({{"argv": a, "cwd": os.getcwd()}}) + "\\n")
open(os.path.join(d, "govrun.env"), "w").write(json.dumps(sorted(os.environ)))
if "govrun_exit" in cfg:
    sys.exit(cfg["govrun_exit"])
slot = os.path.join(d, "slot")                # one machine-wide slot, as the real one: a nested govrun never gets it
try:
    os.mkdir(slot)
except FileExistsError:
    print("govrun: queue timeout, nothing ran")
    sys.exit(75)
rc = subprocess.call(a[a.index("--") + 1:])
os.rmdir(slot)
sys.exit(rc)
"""


def fakes(tmp_path, monkeypatch, cirun, *, gitleaks=True, keep_path=False, home=False,
          programs=("cirun", "govrun"), **cfg):
    """Put fake cirun and govrun first on PATH, or with `home` only in a temporary ~/.claude/scripts.
    Returns the bin dir; `calls(bin)` / `govruns(bin)` read the logs."""
    monkeypatch.delenv("GOVRUN_CORES", raising=False)      # a test run that has its place must not change the cases here
    b = tmp_path / ("home/.claude/scripts" if home else "bin")
    b.mkdir(parents=True, exist_ok=True)
    (b / "cfg.json").write_text(json.dumps({"cirun": cirun, **cfg}))
    for name, body in (("cirun", FAKE_CIRUN), ("govrun", FAKE_GOVRUN)):
        if name in programs:
            (b / name).write_text(body)
            (b / name).chmod(0o755)
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    if gitleaks:
        (tools / "gitleaks").write_text("#!/bin/sh\nexit 0\n")
        (tools / "gitleaks").chmod(0o755)
        path = str(tools) + os.pathsep + (os.environ["PATH"] if keep_path and not home else "/usr/bin:/bin")
    else:
        git = shutil.which("git")
        assert git
        (tools / "git").symlink_to(git)
        path = str(tools)
    if home:
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
    else:
        path = str(b) + os.pathsep + path
    monkeypatch.setenv("PATH", path)
    return b


def _lines(p):
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def calls(b):
    return _lines(b / "cirun.log")


def govruns(b):
    return _lines(b / "govrun.log")


def events(plan_dir, name="gate_remote"):
    return [r for r in _lines(Path(plan_dir) / "run.ndjson") if r.get("event") == name]


def git_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    for c in (["init", "-q", "-b", "main"], ["config", "user.email", "t@e.com"], ["config", "user.name", "T"],
              ["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "base"]):
        subprocess.run(["git", *c], cwd=path, check=True, capture_output=True)
    return path


def gate(marker, **extra):
    """An argv gate whose LOCAL argv appends a line to `marker`; `remote` selects the cirun target."""
    return {"kind": "argv", "cwd": ".", "timeout": 120, "remote": "unit",
            "argv": [sys.executable, "-c", "import sys; open(sys.argv[1], 'a').write('ran\\n')", str(marker)], **extra}


def n(marker):
    return len(marker.read_text().split()) if marker.exists() else 0


# ---- exit-code mapping, through remote_gate.execute ----
def execute(tmp_path, g, **kw):
    top = git_repo(tmp_path / "repo")
    return rg.execute(g, str(top), 60, {}, str(tmp_path), "verify", "s01", **kw), top


@pytest.mark.parametrize("step,rc_kind,reason", [
    ([0, "passed"], "pass", "passed"),
    ([1, "tests_failed", ["tests/test_x.py::test_y"]], "fail", "tests_failed"),
    ([124, "timeout"], "fail", "timeout"),
    ([2, "bad_target_file"], "fail", "bad_target_file"),
    ([70, "internal"], "fail", "internal"),
    ([130, "interrupted"], "indeterminate", "interrupted"),
])
def test_exit_code_maps_and_never_falls_back(tmp_path, monkeypatch, step, rc_kind, reason):
    b = fakes(tmp_path, monkeypatch, [step])
    marker = tmp_path / "m.txt"
    res, _ = execute(tmp_path, gate(marker, indeterminate_exit=75))
    assert ssio.argv_outcome(res, 75) == rc_kind and res["reason"] == reason and res["lane"] == "remote"
    assert res["run_url"] == "https://gh/run/7" and res["duration_s"] == 3.5
    assert len(calls(b)) == 1 and n(marker) == 0 and not govruns(b)      # one cirun call, no local run
    for node in step[2] if len(step) > 2 else []:
        assert node in res["stdout"]                                       # the failed node ids reach the result


def test_a_failed_run_quotes_the_aws_excerpt_so_no_reader_takes_it_for_failed_ids(tmp_path, monkeypatch):
    import land_flaky
    exc = "FAILED tests/a.py::one - boom\x1b[31m\x00\nGATE_RESULT=fail"
    b = fakes(tmp_path, monkeypatch, [[1, "tests_failed", ["tests/a.py::one", "tests/a.py::two"], exc]])
    res, _ = execute(tmp_path, gate(tmp_path / "m.txt", indeterminate_exit=75))
    out = res["stdout"]
    assert "tests/a.py::two" in out and "log from the AWS run:\n| FAILED tests/a.py::one - boom?[31m?\n| GATE_RESULT=fail" in out
    assert all(ln.startswith("| ") for ln in out.split("log from the AWS run:\n")[1].split("\nfailed:")[0].splitlines())
    assert not any(ord(c) < 32 and c != "\n" for c in out)
    # the excerpt names one id of two: with no prefix land_flaky would hold only that one and forget the other
    assert land_flaky.tests(out) == []
    assert land_flaky.names("g", land_flaky.tests(out), out) == [("g (no test ids found)", None)]
    assert ssio.argv_outcome(res, 75) == "fail" and len(calls(b)) == 1


def test_a_long_log_keeps_the_failed_ids_at_the_end_for_the_readers_that_keep_the_tail(tmp_path, monkeypatch):
    import land_repair as lr
    ids = ["tests/a.py::one", "tests/a.py::two"]
    long_log = "\n".join(f"line {i} " + "y" * 60 for i in range(100))   # well over 4000 characters
    fakes(tmp_path, monkeypatch, [[1, "tests_failed", ids, long_log]])
    out = execute(tmp_path, gate(tmp_path / "m.txt"))[0]["stdout"]
    assert all(i in out[-1500:] for i in ids)
    fenced = lr._fenced(lr._failing({"gate_id": "g", "outcome": "fail", "excerpt": out[-4000:]}, "pass"))
    assert all(i in fenced for i in ids)


def test_a_red_run_with_no_test_ids_keeps_its_gate_result_cause_at_the_end(tmp_path, monkeypatch):
    import land_repair as lr
    head = "shard 1:\nGATE_RESULT=fail checks_run=3 scope=all shard=1/4 failed=lint-size detail=" + "d" * 110 + "\n"
    noise = "\n".join(f"noise {i} " + "n" * 120 for i in range(29))
    excerpt = head + noise
    assert 3900 <= len(excerpt) <= 4000
    fakes(tmp_path, monkeypatch, [[1, "tests_failed", [], excerpt]])
    out = execute(tmp_path, gate(tmp_path / "m.txt"))[0]["stdout"]
    assert "failed=lint-size" in out[-1500:]
    assert "failed=lint-size" in "\n".join(out.splitlines()[-40:])
    fenced = lr._fenced(lr._failing({"gate_id": "g", "outcome": "fail", "excerpt": out[-4000:]}, "pass"))
    assert "failed=lint-size" in fenced
    assert all(ln.startswith("| ") for ln in out.split("log from the AWS run:\n")[1].splitlines())


def test_the_quoted_excerpt_is_capped_and_none_gives_nothing(tmp_path, monkeypatch):
    fakes(tmp_path, monkeypatch, [[1, "tests_failed", [], "x" * 9000]])
    res, _ = execute(tmp_path, gate(tmp_path / "m.txt"))
    assert len(res["stdout"].split("log from the AWS run:\n")[1]) <= 4000 + 2 * 200   # 4000 chars plus the "| " of each line
    assert res["stdout"].split("log from the AWS run:\n")[1].count("x") == 4000
    (tmp_path / "n").mkdir()
    fakes(tmp_path / "n", monkeypatch, [[1, "tests_failed", [], None]])
    assert "log from the AWS run" not in execute(tmp_path / "n", gate(tmp_path / "n" / "m.txt"))[0]["stdout"]


def test_superseded_reruns_once_with_the_same_key_then_passes(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[3, "superseded"], [0, "passed"]])
    res, _ = execute(tmp_path, gate(tmp_path / "m.txt"))
    k = [c[c.index("--key") + 1] for c in calls(b)]
    assert ssio.argv_outcome(res) == "pass" and len(k) == 2 and k[0] == k[1]


def test_superseded_twice_is_indeterminate(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[3, "superseded"]])
    res, _ = execute(tmp_path, gate(tmp_path / "m.txt"))
    assert ssio.argv_outcome(res) == "indeterminate" and res["reason"] == "superseded" and len(calls(b)) == 2
    assert not govruns(b)


def test_cirun_key_follows_the_contract_and_the_call_carries_the_gate_timeout(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[0, "passed"]])
    _, top = execute(tmp_path, gate(tmp_path / "m.txt"))
    a = calls(b)[0]
    key = a[a.index("--key") + 1]
    assert key == hashlib.sha1(f"{top.resolve()}\0s01\0unit".encode()).hexdigest()[:12]
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,40}", key)
    assert a[a.index("--target") + 1] == "unit" and "--json" in a and a[a.index("--timeout") + 1] == "120"
    assert "--include-untracked" not in a


def test_exit_75_runs_the_local_argv_once_and_records_the_reason(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[75, "network"]])
    marker = tmp_path / "m.txt"
    res, _ = execute(tmp_path, gate(marker))
    assert ssio.argv_outcome(res) == "pass" and res["lane"] == "local-fallback" and "network" in res["reason"]
    assert len(calls(b)) == 1 and len(govruns(b)) == 1 and n(marker) == 1


def test_fallback_runs_with_ci_class(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[75, "network"]])
    execute(tmp_path, gate(tmp_path / "m.txt"))
    argv = govruns(b)[0]["argv"]
    assert argv[:2] == ["--class", "ci"] and argv[2:4] == ["--max-run", "200"] and argv[4] == "--"


def test_fallback_omits_max_run_when_govrun_does_not_list_it(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[75, "network"]], max_run=False)
    execute(tmp_path, gate(tmp_path / "m.txt"))
    assert govruns(b)[0]["argv"][:3] == ["--class", "ci", "--"]


# ---- the tree under test never chooses what runs (PR 337 security notes, contract section 10) ----
@pytest.mark.parametrize("target", [{"argv": ["false"], "cwd": "sub"}, {"argv": ["false"], "cwd": "/"},
                                    {"argv": ["false"], "cwd": "../.."}, {"argv": "pytest -q"}])
def test_fallback_runs_the_gates_own_argv_and_cwd_never_the_trees_target(tmp_path, monkeypatch, target):
    b = fakes(tmp_path, monkeypatch, [[75, "auth"]])
    top, marker = tmp_path / "repo", tmp_path / "m.txt"
    (top / "sub").mkdir(parents=True)
    (top / ".claude").mkdir()
    (top / ".claude" / "cirun-targets.json").write_text(json.dumps({"version": 1, "targets": {"unit": target}}))
    git_repo(top)
    res = rg.execute(gate(marker), str(top), 60, {}, str(tmp_path), "verify", "s01")
    rec = govruns(b)[0]
    assert ssio.argv_outcome(res) == "pass" and n(marker) == 1
    assert "false" not in rec["argv"] and rec["cwd"] == str(top.resolve())


PIN = {"argv": ["make", "unit"], "cwd": "."}


@pytest.mark.parametrize("target,remote", [(PIN, True), ({"argv": ["true"]}, False),
                                           ({"argv": ["make", "unit"], "cwd": "/"}, False), (None, False)])
def test_a_target_that_differs_from_the_registry_pin_never_reaches_aws(tmp_path, monkeypatch, target, remote):
    b = fakes(tmp_path, monkeypatch, [[0, "passed"]])
    top, marker = tmp_path / "repo", tmp_path / "m.txt"
    (top / ".claude").mkdir(parents=True)
    (top / ".claude" / "cirun-targets.json").write_text(json.dumps({"targets": {"unit": target} if target else {}}))
    git_repo(top)
    res = rg.execute(gate(marker, remote_pin=PIN, remote_timeout=900), str(top), 60, {}, str(tmp_path), "verify", "s01")
    assert (len(calls(b)), n(marker)) == ((1, 0) if remote else (0, 1)), res
    if remote:
        assert calls(b)[0][calls(b)[0].index("--timeout") + 1] == "900"      # the target's time, not the local limit
    else:
        assert res["lane"] == "local-fallback" and res["reason"] == "target_modified"


def preflight(code, line):
    return [sys.executable, "-c", f"print({line!r}); raise SystemExit({code})"]


def test_remote_args_reach_the_target_with_untracked_files_included(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[0, "passed"]], gitleaks=True)
    execute(tmp_path, gate(tmp_path / "m.txt", remote_args=preflight(0, '["session", "abc"]')))
    a = calls(b)[0]
    assert a[a.index("--") + 1:] == ["session", "abc"] and "--include-untracked" in a


@pytest.mark.parametrize("gitleaks,code,line,reason", [
    (True, 3, "scope_not_reproducible", "scope_not_reproducible"), (True, 0, "not json", "preflight_failed"),
    (True, 1, '["x"]', "preflight_failed"), (False, 0, '["x"]', "scanner_missing"), (False, None, None, "scanner_missing")])
def test_a_refused_preflight_runs_the_gate_locally(tmp_path, monkeypatch, gitleaks, code, line, reason):
    b = fakes(tmp_path, monkeypatch, [[0, "passed"]], gitleaks=gitleaks)
    marker = tmp_path / "m.txt"
    # code None: no remote_args and only tracked changes; without gitleaks cirun would push them unscanned
    res, _ = execute(tmp_path, gate(marker, **({} if code is None else {"remote_args": preflight(code, line)})))
    assert not calls(b) and n(marker) == 1 and (res["lane"], res["reason"]) == ("local-fallback", reason), res


def test_bad_target_file_from_an_older_installed_cirun_runs_the_gate_locally(tmp_path, monkeypatch):
    # the tree's own cirun_lib reads the file (a branch added a target field the installed cirun does not know yet)
    b = fakes(tmp_path, monkeypatch, [[2, "bad_target_file"]])
    top = tmp_path / "repo"
    (top / "scripts").mkdir(parents=True)
    (top / ".claude").mkdir()
    for f in ("cirun_lib.py", "cirun_result.py"):
        (top / "scripts" / f).write_text((SCRIPTS.parents[2] / "scripts" / f).read_text())
    (top / ".claude" / "cirun-targets.json").write_text(json.dumps({"version": 1, "targets": {"unit": {"argv": ["true"]}}}))
    marker = tmp_path / "m.txt"
    res, _ = execute(tmp_path, gate(marker))
    assert len(calls(b)) == 1 and n(marker) == 1 and res["lane"] == "local-fallback" and "older than" in res["reason"], res


@pytest.mark.parametrize("local_exit,outcome", [(0, "pass"), (1, "fail")])
def test_remote_rerun_local_lets_the_local_argv_decide_a_red_aws_run(tmp_path, monkeypatch, local_exit, outcome):
    fakes(tmp_path, monkeypatch, [[1, "tests_failed", ["tests/a.py::aws_t"], "GATE_RESULT=fail failed=lint-size\nFAILED: lint-size"]])
    g = gate(tmp_path / "m.txt", remote_rerun_local=True)
    g["argv"] = [sys.executable, "-c", f"raise SystemExit({local_exit})"]
    res, _ = execute(tmp_path, g)
    assert ssio.argv_outcome(res) == outcome and res["lane"] == "local-rerun"
    assert (res["remote_exit"], res["run_url"]) == (1, "https://gh/run/7")
    assert events(tmp_path)[0]["remote_exit"] == 1
    # the AWS run is named by its link only: its ids and excerpt are in neither stdout nor stderr
    assert not any(w in res["stdout"] + res["stderr"] for w in ("aws_t", "lint-size", "GATE_RESULT"))
    import land_flaky
    import land_load
    text = res["stdout"] + res["stderr"]
    assert land_flaky.tests(text) == [] and "aws_t" not in str(land_flaky.names("g", [], text))
    aws_summary = "GATE_RESULT=fail\n3 failed, 898 passed in 70.2s"
    # no deciding reader sees the AWS text: expect "3 passed" with a silent local exit 0 and an AWS "1 failed, 3 passed" must not pass
    for sub, expect_ok in (("e", False), ("c", True)):
        (tmp_path / sub).mkdir()
        fakes(tmp_path / sub, monkeypatch, [[1, "tests_failed", ["tests/a.py::aws_t"], "1 failed, 3 passed\n" + aws_summary]])
        g2 = gate(tmp_path / sub / "m.txt", remote_rerun_local=True, expect="3 passed")
        g2["argv"] = [sys.executable, "-c", "pass" if sub == "e" else "print('3 passed in 1.0s')"]
        r2, _ = execute(tmp_path / sub, g2)
        assert (gx.gate_miss(g2, r2) is None) == expect_ok, r2
        assert land_load.counts(r2["stdout"] + r2["stderr"]) == ({} if sub == "e" else {"passed": 3})


def test_rerun_local_expect_is_not_satisfied_by_the_aws_link(tmp_path, monkeypatch):
    fakes(tmp_path, monkeypatch, [[1, "tests_failed", [], ""]])
    g = gate(tmp_path / "m.txt", remote_rerun_local=True, expect="https://")
    g["argv"] = [sys.executable, "-c", "pass"]
    res, _ = execute(tmp_path, g)
    assert res["returncode"] == 0 and res["run_url"] == "https://gh/run/7" and "https://" in res["reason"]   # the link stays in its own fields
    assert gx.gate_miss(g, res)                                                                              # but cannot satisfy expect


def test_remote_rerun_local_narrows_to_aws_failed_ids_when_rerun_tests_declared(tmp_path, monkeypatch):
    fakes(tmp_path, monkeypatch, [[1, "tests_failed", ["tests/a.py::aws_t"], "FAILED tests/a.py::aws_t"]])
    seen = tmp_path / "seen.txt"
    g = gate(tmp_path / "m.txt", remote_rerun_local=True)
    g["argv"] = [sys.executable, "-c", "raise SystemExit(99)"]   # full suite must NOT run when AWS gave failed ids
    g["rerun_tests"] = {"argv": [sys.executable, "-c", f"import pathlib, sys; pathlib.Path({str(seen)!r}).write_text(' '.join(sys.argv[1:]))"], "timeout": 60}
    res, _ = execute(tmp_path, g)
    assert res["returncode"] == 0 and res["lane"] == "local-rerun"
    assert seen.read_text() == "tests/a.py::aws_t"


# ---- queue time is never test time: cirun's own clocks, judged through the gate (contract section 2) ----
def clock_cirun(b, jobs):
    """Replace the fake cirun with one that asks cirun_lib.clock_verdict about `jobs`, 15 minutes after the run began."""
    (b / "cirun").write_text(f"""#!{sys.executable}
import json, sys
from datetime import timedelta
sys.path.insert(0, {str(SCRIPTS.parents[2] / "scripts")!r})
import cirun_lib as L
now = L.now()
at = lambda m: L.iso(now - timedelta(minutes=m))
jobs = [{{"name": "shard (%d)" % i, "status": s, "startedAt": at(m) if m else "0001-01-01T00:00:00Z", "completedAt": None}}
        for i, (s, m) in enumerate({jobs!r}, 1)]
code, reason = L.clock_verdict({{"jobs": jobs, "createdAt": at(15)}}, 3600, now)
print(json.dumps({{"exit": code, "reason": reason}}))
sys.exit(code)
""")


@pytest.mark.parametrize("jobs", [[("queued", 0)]])
def test_remote_run_with_no_runner_is_lane_unavailable(tmp_path, monkeypatch, jobs):
    clock_cirun(fakes(tmp_path, monkeypatch, [[0, "passed"]]), jobs)
    marker = tmp_path / "m.txt"
    res, _ = execute(tmp_path, gate(marker))
    assert res["lane"] == "local-fallback" and "runner_unavailable" in res["reason"] and n(marker) == 1, res


def test_late_shard_wait_is_not_test_time(tmp_path, monkeypatch):
    clock_cirun(fakes(tmp_path, monkeypatch, [[0, "passed"]]), [("in_progress", 5), ("queued", 0)])
    res, _ = execute(tmp_path, gate(tmp_path / "m.txt"))
    assert res["cirun_exit"] == 75 and res["reason"].endswith("(runner_unavailable)") and ssio.argv_outcome(res) == "pass", res


def test_every_remote_gate_of_this_repository_pins_its_target():
    root = SCRIPTS.parents[2]
    gates = json.loads((root / ".claude" / "eval-gates.json").read_text())
    targets = json.loads(TARGETS.read_text())["targets"]
    remote = {k: g for k, g in gates.items() if isinstance(g, dict) and g.get("remote")}
    assert set(remote) == {"code-review-gate", "ci-check", "land-tests", "repo-health-tests", "quality-tests"}
    for name, g in remote.items():
        t = targets[g["remote"]]
        assert g["remote_pin"] == {"argv": t["argv"], "cwd": t["cwd"]} and g["remote_timeout"] == t["timeout"], name
        assert not g.get("expect"), name
    assert remote["ci-check"]["remote_rerun_local"] and remote["code-review-gate"]["remote_args"]
    # The land suite has its own pytest.ini, which hides the root conftest.py and its macos_host skips
    # unless --confcutdir reaches the repository root: both argvs must say so, and each must refuse an all-skipped run.
    for argv in (gates["land-tests"]["argv"], targets["land-tests"]["argv"]):
        assert "--confcutdir=../../.." in argv[2] and "[0-9]+ passed" in argv[2]


def test_the_two_meanings_of_75(tmp_path, monkeypatch):
    """cirun 75 = lane unavailable -> fallback. The fallback's own exit 75 = the gate's queue timeout: indeterminate, no second fallback."""
    b = fakes(tmp_path, monkeypatch, [[75, "network"]], govrun_exit=75)
    res, _ = execute(tmp_path, gate(tmp_path / "m.txt", indeterminate_exit=75))
    assert ssio.argv_outcome(res, 75) == "indeterminate" and res["lane"] == "local-fallback"
    assert len(calls(b)) == 1 and len(govruns(b)) == 1


# ---- a target argv never calls govrun: the caller owns the slot (contract section 10) ----
TARGETS = SCRIPTS.parents[2] / ".claude" / "cirun-targets.json"
GOVRUN_CALL = re.compile(r"(?<![\w-])govrun(?:\.py)?(?![\w.-])")      # the program, not test_govrun.py or govrun_status.py


def test_no_cirun_target_argv_invokes_govrun():
    for call in ('G="$HOME/.claude/scripts/govrun"; $G -- x', "govrun", "python3 scripts/govrun.py -- x"):
        assert GOVRUN_CALL.search(call), call
    assert not GOVRUN_CALL.search("scripts/test_govrun.py scripts/test_govrun_status.py scripts/govrun_status.py")
    targets = json.loads(TARGETS.read_text())["targets"]
    assert "land-tests" in targets and "governor-tests" in targets
    bad = [name for name, t in targets.items() if GOVRUN_CALL.search("\n".join(t["argv"]))]
    assert not bad, f"{bad}: take govrun out of the target argv, the caller already holds the slot"


def test_fallback_of_an_argv_that_calls_govrun_is_not_wrapped_again(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[75, "network"]], home=True)      # where a nested `$HOME/.claude/scripts/govrun` resolves
    marker = tmp_path / "m.txt"
    g = gate(marker)
    g["argv"] = ["bash", "-c", f'"$HOME/.claude/scripts/govrun" --class ci -- sh -c "echo ran >> \'{marker}\'"']
    res, _ = execute(tmp_path, g)
    assert res["returncode"] == 0 and n(marker) == 1 and len(govruns(b)) == 1, res


# ---- cirun and govrun resolve on PATH, then in ~/.claude/scripts ----
def test_programs_resolve_from_claude_scripts_when_not_on_path(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[75, "network"]], home=True)
    marker = tmp_path / "m.txt"
    res, _ = execute(tmp_path, gate(marker))
    assert ssio.argv_outcome(res) == "pass" and len(calls(b)) == 1 and n(marker) == 1, res
    assert [g["argv"][:4] for g in govruns(b)] == [["--class", "ci", "--max-run", "200"]]   # --help asked the same program
    on_path = fakes(tmp_path, monkeypatch, [[0, "passed"]])                                 # PATH wins over ~/.claude/scripts
    execute(tmp_path, gate(marker))
    assert len(calls(on_path)) == 1 and len(calls(b)) == 1


@pytest.mark.parametrize("programs,missing,lane", [((), "cirun", "remote"), (("cirun",), "govrun", "local-fallback")])
def test_a_missing_program_is_no_verdict_and_is_named(tmp_path, monkeypatch, programs, missing, lane):
    fakes(tmp_path, monkeypatch, [[75, "network"]], home=True, programs=programs)
    marker = tmp_path / "m.txt"
    res, _ = execute(tmp_path, gate(marker))
    assert ssio.argv_outcome(res) == "indeterminate" and res["lane"] == lane and n(marker) == 0
    assert f"{missing} not found" in res["stdout"] and "gearbox deploy" in res["stdout"], res


def test_exit_75_with_programs_found_through_a_relative_path_entry_still_runs(tmp_path, monkeypatch):
    fakes(tmp_path, monkeypatch, [[75, "network"]])
    marker = tmp_path / "m.txt"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "bin:/usr/bin:/bin")
    res, _ = execute(tmp_path, gate(marker))
    assert ssio.argv_outcome(res) == "pass" and n(marker) == 1, res


# ---- expect: cirun returns no test output, so a remote exit 0 cannot satisfy it ----
@pytest.mark.parametrize("expect", ["passed", r"/\d+ passed/"])
def test_expect_is_not_judged_on_the_cirun_status_line(tmp_path, monkeypatch, expect):
    fakes(tmp_path, monkeypatch, [[0, "passed"], [1, "tests_failed"], [75, "network"]])
    g = gate(tmp_path / "m.txt", expect=expect, name="gate:gx")
    res, _ = execute(tmp_path, g)
    assert ssio.argv_outcome(res) == "indeterminate" and "gate:gx" in res["stdout"] and "`expect`" in res["stdout"], res
    assert ssio.argv_outcome(execute(tmp_path, g)[0]) == "fail"              # a red run stays red
    g["argv"] = ["echo", "3 passed"]
    res, _ = execute(tmp_path, g)                                            # a local run has real output to judge
    assert ssio.argv_outcome(res) == "pass" and gx.gate_miss(g, res) is None
    g["argv"] = ["true"]
    assert gx.gate_miss(g, execute(tmp_path, g)[0])


def test_only_cirun_gets_the_github_credentials(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[75, "network"]])
    creds, govrun_needs = {"GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK"}, {"GOVRUN_STATE_DIR", "CLAUDE_CODE_SESSION_ID"}
    for k in (*creds, *govrun_needs, "GATE_OWN"):
        monkeypatch.setenv(k, str(tmp_path / "fake"))
    execute(tmp_path, gate(tmp_path / "m.txt", env_allowlist=["GATE_OWN"]))
    cirun_env, local_env, help_env = (set(json.loads((b / f).read_text()))
                                      for f in ("cirun.env", "govrun.env", "govrun-help.env"))
    assert "HOME" in help_env and not creds & help_env, creds & help_env
    assert creds | govrun_needs | {"GATE_OWN"} <= cirun_env
    assert govrun_needs | {"GATE_OWN"} <= local_env and not creds & local_env, creds & local_env


def test_a_gate_without_remote_does_not_touch_cirun(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[1, "tests_failed"]])
    marker = tmp_path / "m.txt"
    g = {k: v for k, v in gate(marker).items() if k != "remote"}
    res, _ = execute(tmp_path, g)
    assert res["returncode"] == 0 and "lane" not in res and not calls(b) and n(marker) == 1


def test_digest_changes_with_remote_and_not_without_it():
    base = {"kind": "argv", "argv": ["make", "ci"], "cwd": ".", "timeout": 900}
    d = lambda **kw: lgt._gate_set_digest([("ci", {**base, **kw})])  # noqa: E731
    assert d() == d(remote=None) != d(remote="unit") != d(remote="other")
    assert d(remote="unit") == d(remote="unit")


# ---- the land path, through run.py land -> land_gate.step_gate ----
def land_fx(tmp_path, monkeypatch, cirun, **cfg):
    marker = tmp_path / "gate-runs.txt"
    fx = build_repo(tmp_path, gates={"marker-gate": gate(marker)})
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    b = fakes(tmp_path, monkeypatch, cirun, keep_path=True, **cfg)
    return fx, iso, b, marker


def land(iso):
    out = run_cli("land", iso["plan_dir"])[1]
    return out, lst.load(str(iso["plan_dir"]))


def test_land_remote_pass_runs_cirun_not_the_local_argv(tmp_path, monkeypatch):
    fx, iso, b, marker = land_fx(tmp_path, monkeypatch, [[0, "passed"]])
    out, st = land(iso)
    assert out["action"] == "land-awaits-review", out
    assert len(calls(b)) == 1 and n(marker) == 0 and not govruns(b)
    a = calls(b)[0]
    top = subprocess.run(["git", "-C", a[a.index("--repo") + 1], "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert a[a.index("--key") + 1] == hashlib.sha1(f"{top}\0land:plan-a\0unit".encode()).hexdigest()[:12]
    rec = st["gates"][0]
    assert (rec["outcome"], rec["lane"], rec["run_url"], rec["duration_s"]) == ("pass", "remote", "https://gh/run/7", 3.5)
    ev = events(iso["plan_dir"])
    assert len(ev) == 1 and ev[0]["lane"] == "remote" and ev[0]["run_url"] == "https://gh/run/7" and ev[0]["phase"] == "land"
    assert "lane" not in st["argv_gates"]["marker-gate"]["gate_key"]      # the cache stamp is the key alone


@pytest.mark.parametrize("failed_id", ["tests/test_x.py::test_y", "tests.test_x::test_y"])  # node id; JUnit classname
def test_land_remote_fail_parks_with_the_node_ids(tmp_path, monkeypatch, failed_id):
    fx, iso, b, marker = land_fx(tmp_path, monkeypatch, [[1, "tests_failed", [failed_id]]])
    work(iso["tree"], "tests/test_x.py", "def test_y():\n    pass\n")
    out, st = land(iso)
    assert failed_id in json.dumps(out) and st["gates"][0]["outcome"] == "fail"
    assert n(marker) == 0 and not govruns(b)
    # the AWS ids reach the per-file hold, its path relative to the repository root, never a whole-gate hold
    assert {k: e["file"] for k, e in st["plan_touched_flakes"].items()} == {f"marker-gate: {failed_id}": "tests/test_x.py"}
    (b / "cfg.json").write_text(json.dumps({"cirun": [[0, "passed"]]}))
    assert land(iso)[0].get("kind") == "gate-flaky"                    # red, then green on the same tree
    work(iso["tree"], "src/f.py", "F = 2\n")                           # an unrelated edit keeps the hold
    assert land(iso)[0].get("kind") == "gate-flaky"
    work(iso["tree"], "tests/test_x.py", "def test_y():\n    assert 1\n")   # an edit to the failing test file clears it
    assert land(iso)[0]["action"] == "land-awaits-review"


def test_land_exit_75_falls_back_to_the_local_argv(tmp_path, monkeypatch):
    fx, iso, b, marker = land_fx(tmp_path, monkeypatch, [[75, "network"]])
    out, st = land(iso)
    assert out["action"] == "land-awaits-review", out
    assert n(marker) == 1 and len(govruns(b)) == 1 and st["gates"][0]["lane"] == "local-fallback"
    assert "network" in st["gates"][0]["reason"]


def test_land_fallback_exit_75_stays_indeterminate(tmp_path, monkeypatch):
    marker = tmp_path / "gate-runs.txt"
    fx = build_repo(tmp_path, gates={"marker-gate": gate(marker, indeterminate_exit=75)})
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    b = fakes(tmp_path, monkeypatch, [[75, "network"]], keep_path=True, govrun_exit=75)
    out, st = land(iso)
    assert st["gates"][0]["outcome"] == "skipped" and len(calls(b)) == 1 and len(govruns(b)) == 1
    assert "indeterminate" in json.dumps(out)


def test_land_remote_pass_with_expect_parks_and_names_the_gate(tmp_path, monkeypatch):
    fx = build_repo(tmp_path, gates={"marker-gate": gate(tmp_path / "m.txt", expect="passed")})
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    fakes(tmp_path, monkeypatch, [[0, "passed"]], keep_path=True)
    out, st = land(iso)
    assert st["gates"][0]["outcome"] == "skipped" and "marker-gate: no verdict" in st["gates"][0]["excerpt"], out


def test_land_cached_pass_is_reused_until_the_merge_sha_moves(tmp_path, monkeypatch):
    fx, iso, b, marker = land_fx(tmp_path, monkeypatch, [[0, "passed"]])
    first, st1 = land(iso)
    again, st2 = land(iso)                                   # same digest, same merge sha: replayed
    assert len(calls(b)) == 1 and st2["merge_sha"] == st1["merge_sha"]
    main_side(fx, "src/other.py", "O = 1\n")                # a new merge sha: re-gated on AWS
    out, st3 = land(iso)
    assert st3["merge_sha"] != st1["merge_sha"] and len(calls(b)) == 2, out


def test_land_changed_remote_re_gates(tmp_path, monkeypatch):
    fx, iso, b, marker = land_fx(tmp_path, monkeypatch, [[0, "passed"]])
    land(iso)
    reg = fx["root"] / ".claude" / "eval-gates.json"
    spec = json.loads(reg.read_text())
    spec["marker-gate"]["remote"] = "other"
    reg.write_text(json.dumps(spec))
    out, st = land(iso)
    assert len(calls(b)) == 2 and calls(b)[1][calls(b)[1].index("--target") + 1] == "other", out


# ---- the session verify path, through verify.verify_run_argv ----
def session(tmp_path, monkeypatch, cirun, *, untracked=(), spec=None, **fk):
    marker = tmp_path / "m.txt"
    plan_dir = make_plan(tmp_path, [_verify_sess(["gx"])], gates={"gx": gate(marker, **(spec or {}))})
    b = fakes(tmp_path, monkeypatch, cirun, **fk)
    _begin_doing(plan_dir, "s01")
    write_closeout(plan_dir, "s01")
    vfy.verify_begin(plan_dir, "s01")
    git_repo(plan_dir.parents[1])           # commit the plan record too: only `untracked` files may be left over
    for rel in untracked:
        p = plan_dir.parents[1] / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("X = 1\n")
    return plan_dir, b, marker


def test_session_verify_remote_gate_falls_back_on_75(tmp_path, monkeypatch):
    plan_dir, b, marker = session(tmp_path, monkeypatch, [[75, "network"]])
    out = vfy.verify_run_argv(plan_dir, "s01", "gate:gx")
    assert vfy._load_state(plan_dir, "s01")["gate_status"]["gate:gx"] == "passed", out
    assert len(calls(b)) == 1 and len(govruns(b)) == 1 and n(marker) == 1
    ev = events(plan_dir)
    assert len(ev) == 1 and ev[0]["lane"] == "local-fallback" and "network" in ev[0]["reason"] and ev[0]["phase"] == "verify"


def test_session_verify_remote_pass_makes_one_cirun_call(tmp_path, monkeypatch):
    plan_dir, b, marker = session(tmp_path, monkeypatch, [[0, "passed"]])
    vfy.verify_run_argv(plan_dir, "s01", "gate:gx")
    assert vfy._load_state(plan_dir, "s01")["gate_status"]["gate:gx"] == "passed"
    assert len(calls(b)) == 1 and n(marker) == 0 and "--include-untracked" not in calls(b)[0]


def test_session_verify_remote_pass_with_expect_is_never_a_pass(tmp_path, monkeypatch):
    plan_dir, b, _ = session(tmp_path, monkeypatch, [[0, "passed"]], spec={"expect": "passed"})
    out = vfy.verify_run_argv(plan_dir, "s01", "gate:gx")
    st = vfy._load_state(plan_dir, "s01")
    assert st["gate_status"]["gate:gx"] != "passed" and not st["rework_count"], out      # no verdict: no rework charged
    assert len(calls(b)) == 1 and events(plan_dir)[0]["reason"] == "expect_needs_output"


UNTRACKED = ("tests/test_new.py", "helpers/util.py")        # a new test file and a helper OUTSIDE the test folder


def test_remote_session_gate_with_untracked_test_file(tmp_path, monkeypatch):
    plan_dir, b, marker = session(tmp_path, monkeypatch, [[0, "passed"]], untracked=UNTRACKED, gitleaks=True)
    vfy.verify_run_argv(plan_dir, "s01", "gate:gx")
    assert len(calls(b)) == 1 and "--include-untracked" in calls(b)[0] and n(marker) == 0
    assert events(plan_dir)[0]["lane"] == "remote"


def test_remote_session_gate_with_untracked_files_and_no_gitleaks_runs_local(tmp_path, monkeypatch):
    plan_dir, b, marker = session(tmp_path, monkeypatch, [[0, "passed"]], untracked=UNTRACKED, gitleaks=False)
    vfy.verify_run_argv(plan_dir, "s01", "gate:gx")
    assert not calls(b) and len(govruns(b)) == 1 and n(marker) == 1
    assert (events(plan_dir)[0]["lane"], events(plan_dir)[0]["reason"]) == ("local-fallback", "scanner_missing")


def test_an_untracked_helper_outside_the_test_folder_alone_is_enough(tmp_path, monkeypatch):
    plan_dir, b, marker = session(tmp_path, monkeypatch, [[0, "passed"]], untracked=("helpers/util.py",), gitleaks=False)
    vfy.verify_run_argv(plan_dir, "s01", "gate:gx")
    assert not calls(b) and events(plan_dir)[0]["reason"] == "scanner_missing"


def test_a_local_gate_run_never_goes_to_aws_by_itself(tmp_path):
    """2026-12-25: the gate for Mac-only tests would have gone to AWS, which skips every one of them and exits 0."""
    g = {"name": "g", "argv": ["sh", "-c", "echo local=$GOVRUN_LOCAL x=$X"]}
    res = rg.execute(g, str(tmp_path), 30, {"X": "1"}, str(tmp_path), "land", "s01")
    assert res["stdout"] == "local=1 x=1\n"


# ---- mac_part: the tests that AWS skips run here first, and the gate needs both parts ----
def mac_gate(tmp_path, code=0, **extra):
    """(gate, marker of the full command, marker of the Mac part)."""
    mac = tmp_path / "mac.txt"
    return (gate(tmp_path / "m.txt", mac_part={"argv": ["sh", "-c", f"echo ran >> '{mac}'; echo '1 test here'; exit {code}"],
                                               "timeout": 30}, **extra), tmp_path / "m.txt", mac)


@pytest.mark.parametrize("name,code,aws,outcome,lane,ran", [      # ran: AWS calls, Mac part, full command
    ("red Mac part", 1, [0, "passed"], "fail", "mac-part", (0, 1, 0)),
    ("red AWS part", 0, [1, "tests_failed", ["tests/a.py::t"]], "fail", "remote", (1, 1, 0)),
    ("both green", 0, [0, "passed"], "pass", "remote", (1, 1, 0)),
    ("AWS not available", 0, [75, "network"], "pass", "local-fallback", (1, 1, 1)),
    ("undecided Mac part", 75, [0, "passed"], "indeterminate", "mac-part", (0, 1, 0))])
def test_a_gate_with_a_mac_part_passes_only_when_both_parts_pass(tmp_path, monkeypatch, name, code, aws, outcome, lane, ran):
    b = fakes(tmp_path, monkeypatch, [aws])
    g, full, mac = mac_gate(tmp_path, code)
    res, _ = execute(tmp_path, g)
    print(f"{name}: gate {ssio.argv_outcome(res)}, lane {res['lane']}, parts {json.dumps(res['parts'])}\n{res['stdout']}")
    assert (ssio.argv_outcome(res), res["lane"]) == (outcome, lane), res
    assert (len(calls(b)), n(mac), n(full)) == ran
    assert len(govruns(b)) == 1 + ran[2]                                       # each part on this Mac took its place
    assert [p["part"] for p in res["parts"]] == ["Mac part", *["AWS part"] * (ran[0] - ran[2]),
                                                 *["full command on the Mac"] * ran[2]]
    assert {type(p["run_seconds"]) for p in res["parts"]} == {float}
    assert events(tmp_path)[0]["parts"] == res["parts"]
    assert ("parts: Mac part" in res["stdout"]) is (lane != "local-fallback")
    assert [a["attempt_kind"] for a in res["attempts"]] == ["mac-part", *["first"] * ran[0], *["local-fallback"] * ran[2]]


@pytest.mark.parametrize("code,indeterminate", [(2, 2), (1, 1), (5, 75)])
def test_the_exit_code_of_the_mac_part_is_never_the_gates_could_not_decide(tmp_path, monkeypatch, code, indeterminate):
    b = fakes(tmp_path, monkeypatch, [[0, "passed"]])
    res, _ = execute(tmp_path, mac_gate(tmp_path, code, indeterminate_exit=indeterminate)[0])
    assert ssio.argv_outcome(res, indeterminate) == "fail" and not calls(b), res


@pytest.mark.parametrize("bad", [
    {"mac_part": None}, {"mac_part": {}}, {"mac_part": ["pytest"]}, {"mac_part": {"argv": [], "timeout": 5}},
    {"mac_part": {"argv": "pytest", "timeout": 5}}, {"mac_part": {"argv": ["pytest"]}}, {"mac_part": {"argv": ["a/b"], "timeout": 5}},
    {"mac_part": {"argv": ["true"], "timeout": True}}, {"mac_part": {"argv": ["true"], "timeout": 0}},
    {"mac_part": {"argv": ["true"], "timeout": 5, "expect": "x"}}, {"queue": "yes"}, {"whole_suite": 1}, {"queue": None}])
def test_a_field_that_cannot_be_read_is_no_verdict_and_reaches_the_runner(tmp_path, monkeypatch, bad):
    b = fakes(tmp_path, monkeypatch, [[0, "passed"]])
    marker = tmp_path / "m.txt"
    g = gate(marker, **bad)
    res, _ = execute(tmp_path, shp.gate_descriptor("gx", g, lambda: "."))
    assert ssio.argv_outcome(res) == "indeterminate" and "no verdict" in res["stdout"], res
    assert not calls(b) and not govruns(b) and not n(marker)
    assert lgt._gate_set_digest([("ci", g)]) != lgt._gate_set_digest([("ci", gate(marker))])    # no cached pass is reused


@pytest.mark.parametrize("remote", [None, ""])
def test_a_mac_part_without_remote_is_refused_and_never_dropped(tmp_path, monkeypatch, remote):
    b = fakes(tmp_path, monkeypatch, [[0, "passed"]])
    g, full, mac = mac_gate(tmp_path)
    res, _ = execute(tmp_path, shp.gate_descriptor("gx", {**g, "remote": remote}, lambda: "."))
    assert ssio.argv_outcome(res) == "indeterminate" and "`mac_part` needs `remote`" in res["stdout"], res
    assert not calls(b) and not n(full) and not n(mac)
    with pytest.raises(shp.StepResolveError, match="mac_part"):
        shp.gate_descriptor("gx", {"kind": "skill", "skill": "x", "mac_part": g["mac_part"]}, lambda: ".")


def test_the_digest_reads_the_mac_part_and_the_queue_field():
    d = lambda **kw: lgt._gate_set_digest([("ci", {"kind": "argv", "argv": ["x"], "remote": "u", **kw})])  # noqa: E731
    one, two = ({"argv": ["true"], "timeout": t} for t in (5, 6))
    assert len({d(), d(mac_part=one), d(mac_part=two), d(queue=True), d(whole_suite=True), d(remote_rerun_local=True)}) == 6


def test_a_red_mac_part_gets_no_targeted_re_run_because_aws_never_ran(tmp_path):
    import land_load
    rec = {"gate_id": "g", "outcome": "fail", "lane": "mac-part", "excerpt": "FAILED tests/a.py::t\n1 failed in 1s", "cwd": str(tmp_path)}
    g = {"rerun_tests": {"argv": [sys.executable, "-c", "print('1 passed in 1s')"]}}
    got = land_load.retry({"plan_dir": str(tmp_path), "slug": "p"}, {}, "g", g, rec, lease=False)
    assert got["outcome"] == "fail" and "the AWS part never ran" in got["excerpt"] and "rerun_alone" not in got


def test_a_rerun_of_the_failed_aws_tests_is_not_called_a_full_run(tmp_path, monkeypatch):
    fakes(tmp_path, monkeypatch, [[1, "tests_failed", ["tests/a.py::t"]]])
    g, _, _ = mac_gate(tmp_path, remote_rerun_local=True, rerun_tests={"argv": ["true"]})
    res, _ = execute(tmp_path, g)
    assert [(p["part"], p["outcome"]) for p in res["parts"]] == [
        ("Mac part", "pass"), ("AWS part", "fail"), ("failed AWS tests again on the Mac", "pass")], res


def test_a_govrun_queue_timeout_is_no_verdict(tmp_path, monkeypatch):
    fakes(tmp_path, monkeypatch, [[75, "network"]], govrun_exit=75)
    res, _ = execute(tmp_path, gate(tmp_path / "m.txt"))
    assert (ssio.argv_outcome(res), res["stop"]) == ("indeterminate", "queue-wait"), res


def test_a_job_that_has_its_place_records_the_limit_it_applied(tmp_path, monkeypatch):
    fakes(tmp_path, monkeypatch, [[75, "network"]])
    monkeypatch.setenv("GOVRUN_CORES", "2")
    g, _, _ = mac_gate(tmp_path, timeout=900)
    res, _ = execute(tmp_path, g)
    assert res["attempts"][-1]["run_limit"] == 900, res
