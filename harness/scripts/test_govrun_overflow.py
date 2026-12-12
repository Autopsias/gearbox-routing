"""govrun overflow to AWS (govrun_overflow.py).

Real govrun processes against a throwaway state dir and git repository, a fake
cirun (GOVRUN_CIRUN) and a real slot holder. No AWS run.
"""
import json
import subprocess
import sys

import pytest
from conftest import GOVRUN, LOCAL_ENV, govrun

TARGETS = {"version": 1, "overflow": True, "targets": {"pytest": {"argv": ["pytest"], "cwd": "."}}}


@pytest.fixture
def repo(tmp_path):
    top = tmp_path / "repo"
    (top / ".claude").mkdir(parents=True)
    (top / "sub").mkdir()
    (top / "sub" / "keep.txt").write_text("x")
    (top / ".claude" / "cirun-targets.json").write_text(json.dumps(TARGETS))
    for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(top), *cmd], check=True, capture_output=True)
    return top


@pytest.fixture
def cirun(tmp_path):
    """A fake cirun: logs its argv as JSON, prints cirun's last line, exits CODE_FILE's number."""
    log, code, nap = tmp_path / "cirun.log", tmp_path / "cirun.code", tmp_path / "cirun.sleep"
    code.write_text("0")
    nap.write_text("0")
    script = tmp_path / "fake-cirun"
    script.write_text(
        "#!/bin/sh\n"
        f"python3 -c 'import json,sys; open(\"{log}\",\"a\").write(json.dumps(sys.argv[1:])+chr(10))' \"$@\"\n"
        f"sleep $(cat {nap})\n"
        f"c=$(cat {code})\n"
        "echo \"cirun: $c done https://example.test/run/1\"\n"
        "exit $c\n")
    script.chmod(0o755)

    class Fake:
        env = {"GOVRUN_CIRUN": str(script)}

        def calls(self):
            return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

        def exits(self, n):
            code.write_text(str(n))

        def sleeps(self, seconds):
            nap.write_text(str(seconds))
    return Fake()


def _records(state, queued, klass="interactive", n=20):
    rows = [{"class": klass, "outcome": "admitted", "queued_seconds": queued} for _ in range(n)]
    (state / "waits.ndjson").write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def busy(state, jobs):
    """A fake slot holder: a real govrun job holding the slot for 3 s."""
    def hold(seconds=3):
        proc = jobs(state, ["sh", "-c", f"echo started; sleep {seconds}"])
        assert proc.stdout.readline().strip() == "started"
        return proc
    return hold


def go(state, repo, cirun, argv, flags=("--remote-ok",), env=None, cwd=None, wait="1.5"):
    return govrun(state, "--max-wait", wait, *flags, "--", *argv,
                  env={**cirun.env, **(env or {})}, cwd=cwd or repo)


@pytest.mark.parametrize("runner", [["pytest"], ["uv", "run", "pytest"], ["uv", "run", "--all-extras", "pytest"]])
def test_overflow_above_the_limit(state, repo, cirun, busy, fake_pytest, runner):
    _records(state, 400)
    busy(20)
    cp = go(state, repo, cirun, [*runner, "-q", "tests/x.py"], env=fake_pytest)
    assert cp.returncode == 0, cp.stderr
    assert "govrun: overflow to AWS (https://example.test/run/1)" in cp.stderr
    assert cp.stderr.count("overflow to AWS") == 1
    (call,) = cirun.calls()
    key = call[call.index("--key") + 1]
    assert call[:call.index("--")][-4:-2] == ["--target", "pytest"] and len(key) == 12
    assert call[call.index("--") + 1:] == ["-q", "tests/x.py"]


def test_no_overflow_below_the_limit(state, repo, cirun, busy, fake_pytest):
    _records(state, 400)
    busy(20)
    cp = go(state, repo, cirun, ["pytest"], env={**fake_pytest, "GOVRUN_OVERFLOW_S": "1000"})
    assert cp.returncode == 75 and "queue timeout" in cp.stderr
    assert cirun.calls() == []


def test_no_records_means_no_overflow(state, repo, cirun, busy, fake_pytest):
    busy(20)
    assert go(state, repo, cirun, ["pytest"], env=fake_pytest).returncode == 75
    assert cirun.calls() == []


def test_cirun_75_returns_to_the_queue_and_runs_locally(state, repo, cirun, busy, fake_pytest):
    _records(state, 400)
    cirun.exits(75)
    cirun.sleeps(4)  # the remote attempt outlasts --max-wait: its time is not queue wait
    busy(2)
    cp = go(state, repo, cirun, ["pytest"], env=fake_pytest, wait="3")
    assert cp.returncode == 0 and "overflow to AWS" not in cp.stderr, cp.stderr
    assert len(cirun.calls()) == 1  # one attempt, then the original queue place


@pytest.mark.parametrize("code", [1, 2, 3, 70, 124, 130])
def test_other_cirun_codes_pass_through(state, repo, cirun, busy, fake_pytest, code):
    _records(state, 400)
    cirun.exits(code)
    busy(20)
    cp = go(state, repo, cirun, ["pytest"], env=fake_pytest)
    assert cp.returncode == code and "overflow to AWS" in cp.stderr


def _stays_local(state, repo, cirun, busy, fake_pytest, argv=("pytest",), flags=("--remote-ok",), cwd=None):
    _records(state, 400)
    busy(20)
    cp = go(state, repo, cirun, list(argv), flags=flags, env=fake_pytest, cwd=cwd)
    assert cp.returncode == 75 and "queue timeout" in cp.stderr, cp.stderr  # govrun's own 75: nothing ran
    assert cirun.calls() == []


def test_non_pytest_command_never_overflows(state, repo, cirun, busy, fake_pytest):
    _stays_local(state, repo, cirun, busy, fake_pytest, argv=["sh", "-c", "true"])


@pytest.mark.parametrize("argv", [["python3", "-W", "error", "-m", "pytest"],
                                  ["/usr/bin/python3", "-m", "pytest"], [".venv/bin/python", "-m", "pytest"],
                                  [".venv/bin/pytest"], ["uv", "run", "--with", "x", "pytest"]])
def test_python_options_before_m_pytest_stay_local(state, repo, cirun, busy, fake_pytest, argv):
    # AWS gets pytest's arguments only: -W error or a chosen interpreter would be dropped and a run that fails here
    # could pass there
    _stays_local(state, repo, cirun, busy, fake_pytest, argv=argv)


@pytest.mark.parametrize("var,value", [("PYTEST_ADDOPTS", "-W error"), ("PYTHONWARNINGS", "error::UserWarning"),
                                       ("PYTHONPATH", "src"), ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")])
def test_pytest_or_python_settings_stay_local(state, repo, cirun, busy, fake_pytest, var, value):
    # AWS gets the argv only: the caller's settings would be dropped and a run that fails here could pass there
    _records(state, 400)
    busy(20)
    cp = go(state, repo, cirun, ["pytest"], env={**fake_pytest, var: value})
    assert cp.returncode == 75 and "queue timeout" in cp.stderr, cp.stderr
    assert cirun.calls() == []


def test_absolute_path_argument_stays_local(state, repo, cirun, busy, fake_pytest):
    _stays_local(state, repo, cirun, busy, fake_pytest, argv=["pytest", "/tmp/x_test.py"])


def test_subdirectory_cwd_never_overflows(state, repo, cirun, busy, fake_pytest):
    _stays_local(state, repo, cirun, busy, fake_pytest, cwd=repo / "sub")


def test_repo_root_stays_local_when_pytest_target_uses_subdirectory(state, repo, cirun, busy, fake_pytest):
    data = dict(TARGETS, targets={"pytest": {"argv": ["pytest"], "cwd": "sub"}})
    (repo / ".claude" / "cirun-targets.json").write_text(json.dumps(data))
    _stays_local(state, repo, cirun, busy, fake_pytest)


def test_public_dirty_tree_never_overflows(state, repo, cirun, busy, fake_pytest):
    data = dict(TARGETS, public=True)
    (repo / ".claude" / "cirun-targets.json").write_text(json.dumps(data))
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "pub"], check=True, capture_output=True)
    (repo / "sub" / "keep.txt").write_text("dirty")
    _stays_local(state, repo, cirun, busy, fake_pytest)


def test_untracked_file_never_overflows(state, repo, cirun, busy, fake_pytest):
    (repo / "new_file.py").write_text("x = 1")
    _stays_local(state, repo, cirun, busy, fake_pytest)


def test_off_by_default(state, repo, cirun, busy, fake_pytest):
    (repo / ".claude" / "cirun-targets.json").write_text(json.dumps({k: v for k, v in TARGETS.items() if k != "overflow"}))
    _stays_local(state, repo, cirun, busy, fake_pytest, flags=())  # neither flag nor file key


def test_file_key_without_the_flag_stays_local(state, repo, cirun, busy, fake_pytest):
    _stays_local(state, repo, cirun, busy, fake_pytest, flags=())  # file key only, no --remote-ok


def test_flag_without_the_file_key_stays_local(state, repo, cirun, busy, fake_pytest):
    (repo / ".claude" / "cirun-targets.json").write_text(json.dumps({k: v for k, v in TARGETS.items() if k != "overflow"}))
    _stays_local(state, repo, cirun, busy, fake_pytest)  # --remote-ok by default


def test_no_targets_file_never_overflows(state, repo, cirun, busy, fake_pytest):
    (repo / ".claude" / "cirun-targets.json").unlink()
    _stays_local(state, repo, cirun, busy, fake_pytest)


def test_git_status_failure_stays_local(state, repo, cirun, busy, fake_pytest, tmp_path):
    """A failed `git status` is not a clean tree: the job stays local."""
    shim = tmp_path / "gitbin"
    shim.mkdir()
    real = subprocess.run(["which", "git"], capture_output=True, text=True).stdout.strip()
    (shim / "git").write_text(f'#!/bin/sh\ncase "$*" in *status*) exit 128;; esac\nexec {real} "$@"\n')
    (shim / "git").chmod(0o755)
    env = {"PATH": f"{shim}:{fake_pytest['PATH']}"}
    _records(state, 400)
    busy(20)
    cp = go(state, repo, cirun, ["pytest"], env=env)
    assert cp.returncode == 75 and "queue timeout" in cp.stderr, cp.stderr
    assert cirun.calls() == []


def test_remote_run_does_not_block_the_queue_behind(state, repo, cirun, busy, fake_pytest):
    """While cirun runs, a job queued behind takes the slot the holder freed."""
    import os
    import time
    _records(state, 400)
    cirun.sleeps(12)
    busy(3)
    env = dict(os.environ, GOVRUN_STATE_DIR=str(state), **cirun.env, **fake_pytest)
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    for v in LOCAL_ENV:  # inherited from make test, they keep the run local
        env.pop(v, None)
    first = subprocess.Popen([sys.executable, str(GOVRUN), "--max-wait", "60", "--remote-ok", "--", "pytest"],
                             env=env, cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 30
        while not cirun.calls() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert cirun.calls(), "the first job never reached cirun"
        second = govrun(state, "--max-wait", "30", "--", "sh", "-c", "true")
        assert second.returncode == 0, second.stderr
        assert first.poll() is None, "the second job only got the slot after the remote run ended"
    finally:
        first.kill()
        first.communicate()
