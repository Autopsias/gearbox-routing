"""govrun overflow to AWS (govrun_overflow.py).

Real govrun processes against a throwaway state dir and git repository, a fake
cirun (GOVRUN_CIRUN) and a real slot holder. No AWS run.
"""
import json
import os
import subprocess
import sys
import time

import pytest
from conftest import GOVRUN, LOCAL_ENV, govrun, govrun_module
from govrun_overflow import is_long, plan, why_here, without_workers
from govrun_queue import ticket_name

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


def test_a_long_real_wait_overflows_when_past_waits_were_short(state, repo, cirun, busy, fake_pytest):
    # 2026-12-22: one stuck job held the slot for 2 h; the median wait was 0.4 s, so nothing ever overflowed
    _records(state, 0.4)
    busy(20)
    cp = go(state, repo, cirun, ["pytest"], env={**fake_pytest, "GOVRUN_OVERFLOW_S": "2"}, wait="15")
    assert cp.returncode == 0 and "overflow to AWS" in cp.stderr, cp.stderr
    assert len(cirun.calls()) == 1


@pytest.mark.parametrize("flags,expected", [(["--remote-ok"], 360), (["--remote-ok", "--max-wait", "5"], 5),
                                            (["--remote-ok", "--class", "ci"], 0), ([], 120)])
def test_default_wait_outlasts_the_overflow_limit(state, repo, monkeypatch, flags, expected):
    for v in (*LOCAL_ENV, "GOVRUN_OVERFLOW_S"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("GOVRUN_STATE_DIR", str(state))
    monkeypatch.chdir(repo)
    mod, seen = govrun_module(), []

    def admit(job, slots, klass, max_wait, *rest):
        seen.append(max_wait)
        raise SystemExit(0)
    monkeypatch.setattr(mod, "_admit", admit)
    with pytest.raises(SystemExit):
        mod.main([*flags, "--", "pytest"])
    assert seen == [expected]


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


def _share(repo, tmp_path, trusted):
    """The remote's default branch holds these settings; the working copy keeps its own."""
    remote, file = tmp_path / "remote.git", repo / ".claude" / "cirun-targets.json"
    mine = file.read_text()
    file.write_text(json.dumps({**TARGETS, **trusted}))
    who = ["-c", "user.name=t", "-c", "user.email=t@t"]
    for cmd in (["init", "-q", "--bare", str(remote)], ["remote", "add", "origin", str(remote)], [*who, "commit", "-q", "--allow-empty", "-am", "settings"],
                ["push", "-q", "origin", "HEAD:main"], ["fetch", "-q", "origin"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True, capture_output=True)
    if file.read_text() != mine:
        file.write_text(mine)
        subprocess.run(["git", "-C", str(repo), *who, "commit", "-qam", "back"], check=True, capture_output=True)


ONLY = {"only": ["sub", "code/a.py", "!*.md"]}


@pytest.mark.parametrize("new,goes", [
    ("notes/plan.txt", True), ("sub/README.md", True), ("subway/x.txt", True),       # AWS never gets these
    ("subway/test_new.py", False), ("notes/check_x.py", False), ("conftest.py", False),     # nor these, but pytest here finds a test in them
    ("sub/new.py", False), ("sub/deep/é x.py", False), ("code/a.py", False), (".claude/cirun-targets.json.bak", True)])
def test_with_an_only_list_a_new_file_counts_only_when_the_list_sends_it_or_it_can_hold_a_test(state, repo, cirun, busy, fake_pytest, tmp_path, new, goes):
    _share(repo, tmp_path, ONLY)
    (repo / new).parent.mkdir(parents=True, exist_ok=True)
    (repo / new).write_text("x")
    _records(state, 400)
    busy(20)
    cp = go(state, repo, cirun, ["pytest"], env=fake_pytest)
    print(f"new file {new}: {'AWS' if cirun.calls() else 'stays on the Mac'}")
    assert (cp.returncode, len(cirun.calls())) == ((0, 1) if goes else (75, 0)), cp.stderr


@pytest.mark.parametrize("trusted,mine", [({}, ONLY), ({"only": "sub"}, {}), ({"only": []}, {})])
def test_only_the_trusted_settings_let_a_run_go_with_a_new_file(state, repo, cirun, busy, fake_pytest, tmp_path, trusted, mine):
    """A list in the branch alone, or a trusted list that cannot be read, changes nothing: the run stays."""
    _share(repo, tmp_path, trusted)
    (repo / ".claude" / "cirun-targets.json").write_text(json.dumps({**TARGETS, **mine}))
    (repo / "notes.txt").write_text("x")
    _stays_local(state, repo, cirun, busy, fake_pytest)


def test_a_queue_timeout_names_the_aws_option_only_when_it_would_help(state, repo, cirun, busy, fake_pytest):
    """2026-12-22: 17 runs gave up after the short wait; none was told that --remote-ok exists."""
    busy(20)
    hint = "put --remote-ok after govrun"
    cp = go(state, repo, cirun, ["pytest"], flags=(), env=fake_pytest)
    assert cp.returncode == 75 and hint in cp.stderr
    for argv, flags in ((["echo", "x"], ()), (["pytest"], ("--remote-ok",)), (["pytest", "/abs/t.py"], ())):
        cp = go(state, repo, cirun, argv, flags=flags, env=fake_pytest)
        assert cp.returncode == 75 and hint not in cp.stderr, argv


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
    import time
    _records(state, 400)
    cirun.sleeps(12)
    busy(3)
    env = dict(os.environ, GOVRUN_STATE_DIR=str(state), **cirun.env, **fake_pytest)
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    for v in (*LOCAL_ENV, "GOVRUN_CORES"):  # inherited from make test, they keep the run local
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


@pytest.fixture
def long_repo(repo):
    """The repository lists the whole suite and `sub` as long, and one interpreter by its path."""
    data = {**TARGETS, "long_runs": [".", "sub"], "programs": ["~/v/bin/python", "run/pytest-m"]}
    (repo / ".claude" / "cirun-targets.json").write_text(json.dumps(data))
    (repo / "sub" / "test_a.py").write_text("")
    for cmd in (["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "long"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True, capture_output=True)
    return repo


@pytest.mark.parametrize("argv,sent", [
    (["pytest"], []), (["pytest", "-q", "sub/"], ["-q", "sub/"]), (["pytest", "-m", "not slow and not mac", "-n", "4"], ["-m", "not slow and not mac", "-n", "4"]),
    (["~/v/bin/python", "-B", "-m", "pytest", "-q"], ["-q"]),
    (["run/pytest-m", "sub"], ["sub"])])
def test_a_long_run_goes_at_once_with_a_free_slot_and_no_flag(state, long_repo, cirun, fake_pytest, argv, sent):
    argv = [os.path.expanduser(a) for a in argv]
    cp = go(state, long_repo, cirun, argv, flags=(), env=fake_pytest)
    assert cp.returncode == 0 and "overflow to AWS" in cp.stderr, cp.stderr
    (call,) = cirun.calls()
    assert call[call.index("--") + 1:] == sent


@pytest.mark.parametrize("argv,flags,env", [
    (["pytest", "sub/test_a.py"], (), {}), (["pytest", "-k", "x"], (), {}), (["pytest", "--co", "sub"], (), {}),
    (["pytest", "--collectonly"], (), {}), (["pytest", "-m", "macos_host"], (), {}), (["pytest", "-m", "not a or b"], (), {}), (["pytest", "-mslow"], (), {}),
    (["pytest", "sub/test_nope.py"], (), {}), (["pytest"], ("--class", "ci"), {}), (["pytest"], (), {"GOVRUN_LOCAL": "1"}),
    (["pytest"], (), {"GITHUB_ACTIONS": "true"}), (["pytest"], (), {"PYTHONPATH": "src"})])
def test_a_short_run_a_gate_and_a_refused_run_stay(state, long_repo, cirun, fake_pytest, argv, flags, env):
    cp = go(state, long_repo, cirun, argv, flags=flags, env={**fake_pytest, **env})
    assert "acquired 1 cores" in cp.stderr, cp.stderr
    assert cirun.calls() == []


@pytest.mark.parametrize("argv,path", [
    (["uv", "run", "--frozen", "--all-extras", "pytest", "sub"], None), (["uv", "run", "python", "-m", "pytest", "sub"], None),
    (["timeout", "600", "pytest", "sub"], None), (["gtimeout", "10m", "uv", "run", "pytest", "sub"], None),
    (["pytest", "sub"], "src"), (["pytest", "sub"], "{repo}/src")])
def test_a_long_run_goes_with_a_starter_or_a_path_that_changes_nothing(long_repo, monkeypatch, argv, path):
    (long_repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["src"]\n')
    _in(long_repo, monkeypatch, path)
    job = plan(argv, "interactive", False, {})
    assert job.long_run and job.args == ["sub"] and why_here(argv, "interactive") == ""


@pytest.mark.parametrize("argv,path,says", [
    (["pytest", "sub"], "other", "PYTHONPATH is set"), (["pytest", "sub"], "src:other", "PYTHONPATH is set"),
    (["/x/bin/python", "-m", "pytest", "sub"], None, "how it starts (python)"), (["uv", "run", "--with", "x", "pytest", "sub"], None, "how it starts (uv)"),
    (["pytest", "sub", "--junitxml=/tmp/x.xml"], None, "a full path"), (["pytest", "sub", *["--deselect=x"] * 400], None, "too long"),
    (["/x/bin/python", "-m", "pytest", "sub/test_a.py"], None, ""), (["sh", "-c", "true"], None, ""), (["xargs", "pytest"], None, "")])
def test_a_long_run_that_stays_names_the_reason_and_a_short_one_says_nothing(long_repo, monkeypatch, argv, path, says):
    (long_repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = "src"\n')
    _in(long_repo, monkeypatch, path)
    assert getattr(plan(argv, "interactive", False, {}), "long_run", False) is False
    why = why_here(argv, "interactive")
    assert says in why and bool(why) is bool(says)
    assert why_here(argv, "ci") == ""
    monkeypatch.setenv("GOVRUN_LOCAL", "1")
    assert why_here(argv, "interactive") == ""


def _in(folder, monkeypatch, path=None):
    """Stand in this folder with none of the settings that keep a run here, except this PYTHONPATH."""
    monkeypatch.chdir(folder)
    for name in (*LOCAL_ENV, "GITHUB_ACTIONS", "GOVRUN_LOCAL"):
        monkeypatch.delenv(name, raising=False)
    if path:
        monkeypatch.setenv("PYTHONPATH", path.format(repo=folder))


def test_the_caller_reads_why_a_long_run_stays(state, long_repo, cirun, fake_pytest):
    cp = go(state, long_repo, cirun, ["pytest"], flags=(), env={**fake_pytest, "PYTHONWARNINGS": "error"})
    assert cp.stderr.count("a long run, but it stays on this Mac: PYTHONWARNINGS is set") == 1 and cirun.calls() == []


@pytest.mark.parametrize("args,kept", [
    ("-q -n 4 sub", "-q sub"), ("-n auto", ""), ("sub -n6 --dist loadfile", "sub --dist loadfile"), ("--numprocesses=4 -x", "-x"),
    ("-n 0 sub", "-n 0 sub"), ("-m not_n", "-m not_n"), ("-n 4 -n 6 sub", "sub")])
def test_the_target_sets_its_own_worker_count(args, kept):
    assert without_workers(args.split()) == kept.split()


@pytest.mark.parametrize("listed,folder,count,goes", [
    (["."], "sub", 5, True), (["."], "sub", 4, False), (["sub"], "sub", 5, True), (["sub"], "other", 5, False), (None, "sub", 5, False)])
def test_many_named_files_under_a_listed_folder_are_a_long_run(tmp_path, monkeypatch, listed, folder, count, goes):
    monkeypatch.chdir(tmp_path)
    (tmp_path / folder).mkdir()
    files = [f"{folder}/test_{n}.py" for n in range(count)]
    for f in files:
        (tmp_path / f).write_text("")
    assert is_long(["-q", *files], listed) is goes
    assert is_long([*files, "-k", "x"], listed) is False  # a selection is short
    assert is_long([f + "::test_a" for f in files], listed) is False


def test_a_call_that_is_too_long_for_aws_stays(long_repo, monkeypatch):
    _in(long_repo, monkeypatch)
    assert plan(["pytest", "sub"], "interactive", False, {}).long_run
    assert plan(["pytest", "sub", *["--deselect=x"] * 400], "interactive", False, {}) is None


def test_if_long_runs_every_other_command_at_once(state, long_repo, cirun, busy, fake_pytest):
    busy(20)  # the slot is taken: a queued command would time out
    cp = go(state, long_repo, cirun, ["sh", "-c", "echo now $GOVRUN_LOCAL"], flags=("--if-long",))
    assert (cp.returncode, cp.stdout) == (0, "now 1\n"), cp.stderr
    assert go(state, long_repo, cirun, ["pytest", "sub"], flags=("--if-long",), env=fake_pytest).returncode == 0
    assert len(cirun.calls()) == 1


def test_a_long_run_queues_here_when_aws_is_unavailable_or_a_file_is_new(state, long_repo, cirun, fake_pytest):
    cirun.exits(75)
    cp = go(state, long_repo, cirun, ["pytest"], flags=(), env=fake_pytest)
    assert "acquired 1 cores" in cp.stderr and len(cirun.calls()) == 1, cp.stderr
    cirun.exits(1)
    assert go(state, long_repo, cirun, ["pytest"], flags=(), env=fake_pytest).returncode == 1  # a red AWS run is the answer
    (long_repo / "new.py").write_text("")
    cp = go(state, long_repo, cirun, ["pytest"], flags=(), env=fake_pytest)
    assert "git add the new files" in cp.stderr and "acquired 1 cores" in cp.stderr and len(cirun.calls()) == 2


@pytest.mark.parametrize("dirty", [False, True])
def test_the_owner_sends_a_waiting_job_to_aws_with_a_click(state, repo, cirun, busy, fake_pytest, dirty):
    """Without --remote-ok a job never goes by itself; a click on Run Board (order.json) sends it, or the record says why not."""
    busy(20)
    if dirty:
        (repo / "new.txt").write_text("x")
    environ = {k: v for k, v in {**os.environ, **cirun.env, **fake_pytest, "GOVRUN_STATE_DIR": str(state)}.items() if k not in (*LOCAL_ENV, "GOVRUN_SLOTS", "GITHUB_ACTIONS", "GOVRUN_LOCAL", "GOVRUN_CORES")}
    waiter = subprocess.Popen([sys.executable, str(GOVRUN), "--max-wait", "6", "--", "pytest", "-q"], cwd=repo, env=environ, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    record, job, end = state / "jobs" / f"{waiter.pid}.json", {}, time.monotonic() + 10
    while not job.get("waits_for") and time.monotonic() < end:
        time.sleep(0.05)
        job = json.loads(record.read_text()) if record.exists() else {}
    assert job["aws"] is True and cirun.calls() == []
    (state / "order.json").write_text(json.dumps({"aws": [ticket_name(job["started_ns"], job["pid"])]}))
    if dirty:
        while "aws_refused" not in job and time.monotonic() < end:
            time.sleep(0.05)
            job = json.loads(record.read_text())
        assert "not in Git" in job["aws_refused"] and job["aws"] is False
    _, err = waiter.communicate(timeout=20)
    assert (waiter.returncode, len(cirun.calls())) == ((75, 0) if dirty else (0, 1)), err
