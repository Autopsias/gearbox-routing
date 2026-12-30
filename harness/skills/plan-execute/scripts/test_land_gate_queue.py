"""GATE-01 - a local gate that runs tests waits for its place in the test queue, and never fails because it waited.

    pytest skills/plan-execute/scripts/test_land_gate_queue.py -q

The fakes are those of test_land_remote_gate.py. The last tests use the real govrun of this checkout.
"""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import gate_command as gc  # noqa: E402
import remote_gate as rg  # noqa: E402
import ship_state_io as ssio  # noqa: E402
from test_land_remote_gate import execute, fakes, gate, git_repo, govruns, n  # noqa: E402


# ---- the queue: a local gate that runs tests waits for its place ----
@pytest.mark.parametrize("argv,yes", [
    (["pytest", "-q"], True), (["uv", "run", "pytest", "tests"], True), (["python3", "-m", "pytest"], True),
    (["bash", "scripts/pytest-m", "evals", "-q"], True), (["env", "A=1", "/usr/bin/bash", "-lc", "cd x && pytest"], True),
    (["bash", "-c", "f=$(ls a); [ -n \"$f\" ] || { echo 'no pytest'; exit 1; }; scripts/pytest-m -q $f"], True),
    (["bash", "-c", 'out="$(pytest -q 2>&1)"; echo "$out"'], True), (["sh", "-c", "echo start\npytest -q"], True),
    (["sh", "-c", "if A=1 pytest -q; then echo ok; fi"], True), (["sh", "-c", "command -v pytest && pytest -q"], True),
    (["sh", "-c", "echo it's; pytest"], True), (["python3", "-c", "import pytest; pytest.main()"], True),
    (["bash", "-c", "echo 'x: RETIRED, run pytest in modeval' >&2; exit 1"], False), (["echo", "pytest"], False),
    (["bash", "-c", "if grep -q pytest pyproject.toml; then echo yes; fi"], False), (["sh", "-c", "command -v pytest"], False),
    (["sh", "-c", "# pytest runs later\ntrue"], False), (["ls", ".pytest_cache", "pytest.ini", "tests/pytest/x", "test_pytest"], False),
    (["bash", "-c", 'echo "$(pytest -q)"'], True), (["bash", "-c", "echo `pytest -q`"], True), (["bash", "-c", "printf '%s' \"$(cd x && pytest)\""], True),
    (["bash", "-c", "echo '#'; pytest"], True), (["bash", "-c", "true # note\npytest -q"], True), (["bash", "-c", "echo a#b; pytest"], True),
    (["bash", "-c", "true # pytest"], False), (["bash", "-c", "true # see; pytest"], False), (["git", "log", "--grep=pytest"], False),
    (["git", "bisect", "run", "pytest"], True),
    (["bash", "scripts/session-quality-gate.sh"], False), (["true"], False)])
def test_which_commands_run_tests(argv, yes):
    assert gc.runs_tests(argv) is yes


@pytest.mark.parametrize("argv,yes", [
    (["/x/.claude/scripts/govrun", "--class", "ci", "--", "pytest"], True), (["govrun", "pytest", "-q"], True),
    (["python3", "scripts/govrun.py", "--class", "ci", "--", "pytest"], True), (["env", "A=1", "govrun", "--", "pytest"], True),
    (["sh", "-c", 'ruff check && "$HOME/.claude/scripts/govrun" --class ci -- pytest'], True),
    (["bash", "-c", "exec ~/.claude/scripts/govrun --class ci -- pytest"], True),
    (["bash", "-c", 'G="$HOME/.claude/scripts/govrun"; $G --class ci -- pytest'], True),
    (["bash", "-c", 'out="$(~/.claude/scripts/govrun -- pytest)"'], True),
    (["pytest", "-k", "govrun"], False), (["pytest", "-k", "govrun", "-q"], False), (["bash", "-c", "pytest -q # govrun"], False),
    (["bash", "-c", "pytest -q # then; govrun -- x"], False), (["bash", "-c", "echo 'uses govrun --class ci'; pytest"], False),
    (["bash", "run.sh", "govrun"], False), (["pytest", "scripts/test_govrun.py"], False)])
def test_which_commands_call_govrun_themselves(argv, yes):
    assert gc.calls_govrun(argv) is yes


@pytest.mark.parametrize("tail", [["-k", "govrun"], ["-q", "#", "govrun"]])
def test_a_test_gate_that_only_names_govrun_still_takes_a_place(tmp_path, monkeypatch, tail):
    monkeypatch.delenv("GOVRUN_CORES", raising=False)
    b = fakes(tmp_path, monkeypatch, [])
    (b / "pytest").write_text("#!/bin/sh\nexit 0\n")
    (b / "pytest").chmod(0o755)
    execute(tmp_path, {"name": "g", "argv": ["sh", "-c", " ".join(["pytest", *tail])], "timeout": 60})
    assert [c["argv"][:2] for c in govruns(b)] == [["--class", "ci"]]


def test_the_retired_gate_of_this_repository_does_not_wait_and_its_test_gates_do():
    gates = json.loads((SCRIPTS.parents[2] / ".claude" / "eval-gates.json").read_text())
    waits = {k for k, g in gates.items() if isinstance(g, dict) and g.get("argv") and gc.runs_tests(g["argv"])}
    assert {"governor-tests", "fleet-tests", "quality-tests", "video-engine-tests", "repo-health-tests"} <= waits
    assert not waits & {"historical-eval-tests", "routing-guard", "llm-review-high", "style-scorer-selftest"}


@pytest.mark.parametrize("extra,waits", [
    ({"queue": True}, True), ({"whole_suite": True}, True), ({"argv": ["sh", "-c", "true || pytest"]}, True),
    ({}, False), ({"queue": False}, False), ({"argv": ["sh", "-c", "true # govrun -- pytest"]}, False)])
def test_a_local_gate_that_runs_tests_takes_a_place(tmp_path, monkeypatch, extra, waits):
    monkeypatch.delenv("GOVRUN_CORES", raising=False)
    b = fakes(tmp_path, monkeypatch, [])
    g = {**gate(tmp_path / "m.txt"), "remote": None, **extra}
    assert execute(tmp_path, g)[0]["returncode"] == 0
    assert [c["argv"][:2] for c in govruns(b)] == ([["--class", "ci"]] if waits else [])
    monkeypatch.setenv("GOVRUN_CORES", "4")                   # inside a job that has its place: never a second one
    assert execute(tmp_path, g)[0]["returncode"] == 0 and len(govruns(b)) == int(waits)


def test_a_test_gate_runs_at_once_on_a_machine_without_govrun(tmp_path, monkeypatch):
    monkeypatch.delenv("GOVRUN_CORES", raising=False)
    fakes(tmp_path, monkeypatch, [], home=True, programs=())
    marker = tmp_path / "m.txt"
    assert execute(tmp_path, {**gate(marker), "remote": None, "queue": True})[0]["returncode"] == 0 and n(marker) == 1


def real_govrun(tmp_path, monkeypatch, body):
    """The real govrun of this checkout with its own state folder, and a `pytest` on PATH that runs BODY."""
    monkeypatch.delenv("GOVRUN_CORES", raising=False)
    b = fakes(tmp_path, monkeypatch, [])
    (b / "govrun").write_text(f"#!/bin/sh\nexport GOVRUN_FREE_GB=64 GOVRUN_CPU_BUSY=0\nunset GOVRUN_SLOTS\n"
                              f"exec '{sys.executable}' '{SCRIPTS.parents[2] / 'scripts' / 'govrun.py'}' \"$@\"\n")
    (b / "pytest").write_text(f"#!{sys.executable}\nimport sys, time\n{body}")
    (b / "pytest").chmod(0o755)
    monkeypatch.setenv("GOVRUN_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir()


def test_four_test_gates_hold_at_most_two_places_and_none_fails_because_it_waited(tmp_path, monkeypatch):
    log = tmp_path / "runs.txt"
    real_govrun(tmp_path, monkeypatch, f"t = time.time(); time.sleep(4); open({str(log)!r}, 'a').write(f'{{t}} {{time.time()}}\\n')\n")
    top, t0 = git_repo(tmp_path / "repo"), time.time()
    run = lambda i: rg.execute({"name": f"g{i}", "argv": ["pytest", "-n", "4", f"t{i}"], "timeout": 7}, str(top), 7, {},  # noqa: E731
                               str(tmp_path), "verify", "s01")
    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(run, range(4)))
    spans = [tuple(map(float, ln.split())) for ln in log.read_text().splitlines()]
    most = max(sum(a <= start < z for a, z in spans) for start, _ in spans)
    for i, r in enumerate(got):
        print(f"gate {i}: exit {r['returncode']}, queue {r['queued_seconds']} s, run {r['run_seconds']} s, limit 7 s")
    print(f"most places held at one time: {most}; all four took {time.time() - t0:.1f} s")
    assert [r["returncode"] for r in got] == [0] * 4 and len(spans) == 4 and most <= 2, got
    assert max(r["queued_seconds"] + r["run_seconds"] for r in got) > 7      # one clock would have ended this one


@pytest.mark.parametrize("remote", [None, "unit"])
def test_the_wait_of_a_gate_that_calls_govrun_itself_is_not_run_time(tmp_path, monkeypatch, remote):
    """Three such gates and two places: the third one waits longer than its limit allows for the run alone."""
    real_govrun(tmp_path, monkeypatch, "time.sleep(4)\n")
    (tmp_path / "bin" / "cfg.json").write_text(json.dumps({"cirun": [[75, "network"]]}))
    top = git_repo(tmp_path / "repo")
    # each names its own file: govrun ends an older run of the same command
    run = lambda i: rg.execute({"name": "g", "argv": ["sh", "-c", f"govrun --class ci -- pytest -n 4 t{i}"], "timeout": 7,  # noqa: E731
                                "remote": remote}, str(top), 7, {}, str(tmp_path), "verify", f"s{i}")
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(run, range(3)))
    assert [r["returncode"] for r in got] == [0] * 3, got
    assert max(r["queued_seconds"] + r["run_seconds"] for r in got) > 7 > max(r["run_seconds"] for r in got)


def test_the_run_limit_still_ends_a_test_gate_that_has_its_place(tmp_path, monkeypatch):
    real_govrun(tmp_path, monkeypatch, "time.sleep(60)\n")
    res = rg.execute({"name": "g", "argv": ["pytest"], "timeout": 2}, str(git_repo(tmp_path / "repo")), 2, {}, str(tmp_path), "verify", "s01")
    assert res["timed_out"] and ssio.argv_outcome(res) == "indeterminate" and res["run_seconds"] < 30, res


def test_a_command_that_govrun_refuses_is_no_verdict(tmp_path, monkeypatch):
    real_govrun(tmp_path, monkeypatch, "")
    res = rg.execute({"name": "g", "argv": ["pytest", "-n", "64"], "timeout": 20}, str(git_repo(tmp_path / "repo")), 20, {}, str(tmp_path),
                     "verify", "s01")
    assert ssio.argv_outcome(res) == "indeterminate" and "asks for 64 workers" in res["error"], res
