"""Tests for skills/repo-health/scripts/overnight.py."""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import external_results  # noqa: E402
import health  # noqa: E402
import overnight  # noqa: E402
import sast_scan  # noqa: E402
import secrets_scan  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return p.stdout.strip()


LOW = ["taskpolicy", "-b"] if sys.platform == "darwin" else ["nice", "-n", "19"]     # how a step runs at low priority here


def _inner(argv):
    """The step command after the govrun wrapper, without the optional words for low priority."""
    inner = argv[argv.index("--") + 1:]
    return inner[len(LOW):] if inner[:len(LOW)] == LOW else inner


def _make_repo(tmp_path: Path, name: str = "demo", *, with_pkg: bool = False) -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("# Demo\n\n```sh\necho hi\n```\n" + ("line\n" * 20), encoding="utf-8")
    if with_pkg:
        pkg = repo / "src" / "brain"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
        tests = repo / "tests"
        tests.mkdir()
        (tests / "test_ok.py").write_text(
            "import brain\n\ndef test_value():\n    assert brain.VALUE == 1\n",
            encoding="utf-8",
        )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    return repo


def _write_exec(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_step_list_from_config_and_default_never_overwrites(tmp_path):
    cfg_path = tmp_path / "overnight.json"
    default_cfg = overnight.load_or_init_config(cfg_path, create_if_missing=True)
    assert cfg_path.is_file()
    assert len(default_cfg["repos"]) == 3

    custom = {
        "job_deadline_s": 7200,
        "collect_cap_s": 120,
        "sast_cap_s": 3600,
        "secrets_cap_s": 1800,
        "repos": [
            {"name": "alpha", "path": str(tmp_path / "alpha")},
            {
                "name": "beta",
                "path": str(tmp_path / "beta"),
                "suite": {"python": ".venv/bin/python", "pythonpath": "src", "import_check": "brain", "workers": 4, "cap_s": 5400},
            },
        ],
    }
    cfg_path.write_text(json.dumps(custom), encoding="utf-8")
    loaded = overnight.load_or_init_config(cfg_path, create_if_missing=True)
    assert loaded == custom  # never overwritten

    steps = overnight.build_base_steps(loaded)
    pairs = [(s["name"], s["kind"], s["cap_s"]) for s in steps]
    assert pairs == [
        ("alpha", "collect", 120),
        ("beta", "collect", 120),
        ("beta", "suite", 5400),
        ("alpha", "sast", 3600),
        ("beta", "sast", 3600),
        ("alpha", "secrets", 1800),
        ("beta", "secrets", 1800),
    ]


def test_collect_runs_before_scan_secrets(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, "r1")
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: "no marker")
    cfg = {"repos": [{"name": "r1", "path": str(repo)}]}
    seen = []

    def fake_runner(argv, env, timeout_s):
        del env, timeout_s
        inner = _inner(argv)
        seen.append(inner[2])  # health.py subcommand
        return 0, json.dumps({"status": "pass", "detail": "ok"}), ""

    overnight.run_job(cfg, state_dir=tmp_path / "state", govrun="/fake/govrun", runner=fake_runner)
    assert seen.index("collect") < seen.index("scan-secrets")
    assert seen == ["collect", "scan-sast", "scan-secrets"]


def test_suite_runs_in_worktree_and_failed_import_check_records_pending(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path, "pab", with_pkg=True)
    head = external_results.resolve_commit(repo, "HEAD", allow_head=True)
    health.collect(repo)

    # Dirty the main checkout so only the clean worktree has committed VALUE = 1.
    (repo / "src" / "brain" / "__init__.py").write_text("VALUE = 999\n", encoding="utf-8")

    # 1) Failed import check: fake python reports a file in the main checkout, not the worktree.
    bad_py = _write_exec(
        tmp_path / "bad_python.sh",
        f"#!/bin/sh\necho '{repo / 'src' / 'brain' / '__init__.py'}'\n",
    )
    bad_out = overnight.run_suite_step(
        repo, cap_s=120, python_rel=str(bad_py), pythonpath_rel="src", import_pkg="brain", workers=1,
    )
    assert bad_out["status"] == "pending"
    assert bad_out["detail"] == "tests would import the checkout, not HEAD"
    card = health.load_card(repo)
    suite_row = next(c for c in card["checks"] if c["id"] == "test.suite")
    assert suite_row["status"] == "pending"
    assert "checkout, not HEAD" in suite_row["detail"]

    # 2) Passing case: fake python checks import path under worktree, reports no pytest_randomly, runs fake pytest.
    good_py = _write_exec(
        tmp_path / "good_python.sh",
        "#!/bin/sh\n"
        "if [ \"$1\" = \"-c\" ]; then\n"
        "  case \"$2\" in\n"
        "    *pytest_randomly*) exit 1 ;;\n"
        "    *) exec " + sys.executable + " \"$@\" ;;\n"
        "  esac\n"
        "fi\n"
        "echo \"1 passed in 0.12s\"\n"
        "exit 0\n",
    )
    ok_out = overnight.run_suite_step(
        repo, cap_s=120, python_rel=str(good_py), pythonpath_rel="src", import_pkg="brain", workers=2,
    )
    assert ok_out["status"] == "pass"
    assert ok_out["randomly"] is False
    assert ok_out["parallel_safety"] == "na"
    rec, miss = external_results.read(repo, "test.suite", head)
    assert miss == "" and rec is not None and rec["status"] == "pass" and rec["source"] == "overnight"


def test_current_steps_are_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path, "cur", with_pkg=True)
    head = external_results.resolve_commit(repo, "HEAD", allow_head=True)
    health.collect(repo)
    external_results.write(repo, "test.suite", "pass", "ok", head, "overnight", 10.0, randomly=False)
    external_results.worktree_path(repo, "sast").mkdir(parents=True)
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: None)
    monkeypatch.setattr(sast_scan, "read_marker", lambda _r: {"sha": head})
    monkeypatch.setattr(secrets_scan, "last_marker", lambda _r: head)

    cfg = {
        "repos": [{
            "name": "cur", "path": str(repo),
            "suite": {"python": sys.executable, "pythonpath": "src", "import_check": "brain", "workers": 1, "cap_s": 60},
        }],
    }
    called = []
    hb = overnight.run_job(
        cfg, state_dir=tmp_path / "state", govrun="/fake/govrun",
        runner=lambda argv, env, t: (called.append(argv), (0, "", ""))[1],
    )
    assert called == []
    assert [s["status"] for s in hb["steps"]] == ["skipped", "skipped", "skipped", "skipped"]
    assert hb["unfinished"] == []
    assert hb["bootstrap_complete"] is True


def test_deadline_leaves_later_steps_for_next_time(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, "dl")
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: "no marker")
    cfg = {"job_deadline_s": 100, "collect_cap_s": 80, "sast_cap_s": 500, "secrets_cap_s": 500,
           "repos": [{"name": "dl", "path": str(repo)}]}

    now = [1000.0]

    def fake_clock():
        return now[0]

    seen_caps = []

    def fake_runner(argv, env, timeout_s):
        del env, timeout_s
        mr = argv[argv.index("--max-run") + 1]
        seen_caps.append(int(mr))
        now[0] += 120.0  # pass the 100s job deadline during first step
        return 0, "wrote scorecard", ""

    state_dir = tmp_path / "state"
    hb = overnight.run_job(cfg, state_dir=state_dir, govrun="/fake/govrun", runner=fake_runner, clock=fake_clock)
    assert seen_caps == [80]
    by_kind = {s["kind"]: s["status"] for s in hb["steps"]}
    assert by_kind == {"collect": "ok", "sast": "deferred", "secrets": "deferred"}
    assert hb["unfinished"] == [
        {"repo": str(repo.resolve()), "kind": "sast"},
        {"repo": str(repo.resolve()), "kind": "secrets"},
    ]


def test_failed_step_does_not_stop_next_step(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, "fp")
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: "no marker")
    cfg = {"repos": [{"name": "fp", "path": str(repo)}]}
    ran = []

    def fake_runner(argv, env, timeout_s):
        del env, timeout_s
        sub = _inner(argv)[2]
        ran.append(sub)
        if sub == "scan-sast":
            return 1, "", "semgrep crashed"
        return 0, json.dumps({"status": "pass", "detail": "clean"}), ""

    hb = overnight.run_job(cfg, state_dir=tmp_path / "state", govrun="/fake/govrun", runner=fake_runner)
    assert ran == ["collect", "scan-sast", "scan-secrets"]
    statuses = {s["kind"]: s["status"] for s in hb["steps"]}
    assert statuses == {"collect": "ok", "sast": "failed", "secrets": "ok"}
    assert hb["unfinished"] == [{"repo": str(repo.resolve()), "kind": "sast"}]


def test_failed_step_books_one_keyed_followup_and_main_calls_it(tmp_path, monkeypatch):
    fu = tmp_path / "followup.py"
    fu.write_text("", encoding="utf-8")
    payload = {"steps": [
        {"repo": "/r/a", "name": "a", "kind": "sast", "status": "failed", "detail": "timed out: full sast scan passed its 10800s cap"},
        {"repo": "/r/a", "name": "a", "kind": "secrets", "status": "ok", "detail": "clean"},
        {"repo": "/r/b", "name": "b", "kind": "suite", "status": "skipped", "detail": "current"},
    ]}
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "booked", "")

    assert overnight.book_failed_steps(payload, followup=fu, runner=fake_run) == 1
    assert len(calls) == 1 and calls[0][2] == "add"
    assert calls[0][calls[0].index("--key") + 1] == "overnight-failed-a-sast"
    assert calls[0][calls[0].index("--repo") + 1] == "/r/a"
    assert "timed out: full sast scan passed its 10800s cap" in calls[0][calls[0].index("--check") + 1]
    # No follow-up tool (a machine without the harness) and a tool that cannot start: no call, no error.
    assert overnight.book_failed_steps(payload, followup=tmp_path / "missing.py", runner=fake_run) == 0 and len(calls) == 1

    def broken_run(argv, **kw):
        raise OSError("cannot start")

    assert overnight.book_failed_steps(payload, followup=fu, runner=broken_run) == 0
    # main() hands the run record to the booking.
    seen = []
    monkeypatch.setattr(overnight, "run_job", lambda cfg, state_dir: payload)
    monkeypatch.setattr(overnight, "book_failed_steps", lambda p: seen.append(p) or 0)
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({"repos": []}), encoding="utf-8")
    assert overnight.main(["--config", str(cfg_path), "--state-dir", str(tmp_path / "state")]) == 0
    assert seen == [payload]


def test_overnight_never_takes_repo_lock_itself(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, "nolock")
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: "no marker")

    def forbid_lock(*args, **kwargs):
        raise AssertionError("overnight.py must never acquire repo_lock itself")

    monkeypatch.setattr(external_results, "repo_lock", forbid_lock)
    cfg = {"repos": [{"name": "nolock", "path": str(repo)}]}
    hb = overnight.run_job(
        cfg, state_dir=tmp_path / "state", govrun="/fake/govrun",
        runner=lambda argv, env, t: (0, json.dumps({"status": "pass", "detail": "ok"}), ""),
    )
    assert len(hb["steps"]) == 3


def test_heartbeat_written_before_first_step_and_at_end_with_logs(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, "hb")
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: "no marker")
    state_dir = tmp_path / "state"
    hb_file = state_dir / "last-run.json"
    snapshots_during_run = []

    def fake_runner(argv, env, timeout_s):
        del argv, env, timeout_s
        assert hb_file.is_file()
        snapshots_during_run.append(json.loads(hb_file.read_text(encoding="utf-8")))
        return 0, json.dumps({"status": "pass", "detail": "ok"}), ""

    cfg = {"repos": [{"name": "hb", "path": str(repo)}]}
    final_hb = overnight.run_job(cfg, state_dir=state_dir, govrun="/fake/govrun", runner=fake_runner)
    # Before first step, all 3 steps were already persisted as unfinished.
    assert len(snapshots_during_run[0]["unfinished"]) == 3
    assert len(snapshots_during_run[1]["unfinished"]) == 2
    assert final_hb["finished_at"] is not None
    assert final_hb["bootstrap_complete"] is False
    assert external_results.overnight_heartbeat_miss(heartbeat_path=hb_file) == ""
    logs = list(state_dir.glob("*.log"))
    assert len(logs) == 1
    log_text = logs[0].read_text(encoding="utf-8")
    assert log_text.count("STARTED ") == 3
    assert log_text.count("FINISHED ") == 3


def test_unfinished_step_from_last_run_runs_first_even_after_head_moved(tmp_path, monkeypatch):
    repo_a = _make_repo(tmp_path, "a")
    repo_b = _make_repo(tmp_path, "b")
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: "no marker")
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "last-run.json").write_text(
        json.dumps({"unfinished": [{"repo": str(repo_b), "kind": "sast"}]}),
        encoding="utf-8",
    )
    # Advance HEAD in repo_b after last run.
    (repo_b / "extra.txt").write_text("new commit\n", encoding="utf-8")
    _git(repo_b, "add", "extra.txt")
    _git(repo_b, "commit", "-m", "move head")

    cfg = {"repos": [{"name": "a", "path": str(repo_a)}, {"name": "b", "path": str(repo_b)}]}
    order = []

    def fake_runner(argv, env, timeout_s):
        del env, timeout_s
        cmd_sub = _inner(argv)[2]
        repo_arg = argv[argv.index("--repo") + 1]
        order.append((Path(repo_arg).name, cmd_sub))
        return 0, json.dumps({"status": "pass", "detail": "ok"}), ""

    overnight.run_job(cfg, state_dir=state_dir, govrun="/fake/govrun", runner=fake_runner)
    assert order[0] == ("b", "scan-sast")


def test_collect_does_not_replace_card_dated_today_even_after_head_moved(tmp_path):
    repo = _make_repo(tmp_path, "today")
    health.collect(repo)
    first_card = health.load_card(repo)
    first_commit = first_card["commit"]

    (repo / "new.txt").write_text("move\n", encoding="utf-8")
    _git(repo, "add", "new.txt")
    _git(repo, "commit", "-m", "second")

    # Both step_skip_reason and health.collect --only-if-older-than-days 5 refuse to replace today's card.
    assert overnight.step_skip_reason({"repo": str(repo), "kind": "collect"}) != ""
    res = health.collect(repo, only_if_older_than_days=5)
    assert res is False
    assert health.load_card(repo)["commit"] == first_commit


def test_lock_taken_by_overnight_step_records_job_deadline(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path, "lockdl")
    observed_meta = {}

    # Fake semgrep that inspects the sast lock meta.json while holding the lock.
    meta_path = external_results.lock_path(repo, "sast").with_suffix(".meta.json")
    probe_file = tmp_path / "observed_meta.json"
    fake_sg = _write_exec(
        tmp_path / "fake_semgrep.py",
        f"#!{sys.executable}\n"
        "import json, shutil, sys\n"
        "if '--version' in sys.argv:\n"
        "    print('1.99.0')\n"
        "    sys.exit(0)\n"
        f"shutil.copyfile({str(meta_path)!r}, {str(probe_file)!r})\n"
        "print(json.dumps({'results': [], 'errors': []}))\n",
    )
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(fake_sg))
    monkeypatch.setattr(secrets_scan, "last_marker", lambda _r: external_results.resolve_commit(repo, "HEAD", allow_head=True))
    health.collect(repo)  # recent card -> collect skipped

    # Job deadline is 120s from now, smaller than sast_cap_s=10800.
    start_wall = time.time()
    cfg = {"job_deadline_s": 120, "sast_cap_s": 10800, "repos": [{"name": "lockdl", "path": str(repo)}]}

    def direct_runner(argv, env, timeout_s):
        # Strip the govrun (+ taskpolicy) wrapper and run the inner health.py command directly.
        inner = _inner(argv)
        p = subprocess.run(inner, capture_output=True, text=True, env=env, timeout=timeout_s)
        return p.returncode, p.stdout, p.stderr

    overnight.run_job(cfg, state_dir=tmp_path / "state", govrun="/fake/govrun", runner=direct_runner)
    observed_meta = json.loads(probe_file.read_text(encoding="utf-8"))
    assert isinstance(observed_meta.get("deadline"), float)
    # Lock deadline should match the ~120s job deadline, never the 10800s sast cap.
    assert start_wall + 90 <= observed_meta["deadline"] <= start_wall + 150


def test_suite_command_adds_randomly_only_when_plugin_imports(tmp_path):
    cmd_no = overnight.build_suite_command("/abs/python", workers=4, has_randomly=False)
    cmd_yes = overnight.build_suite_command("/abs/python", workers=4, has_randomly=True)
    assert "-p" in cmd_no and "randomly" not in cmd_no
    assert cmd_yes[-2:] == ["-p", "randomly"]

    yes_py = _write_exec(tmp_path / "py_yes.sh", "#!/bin/sh\nexit 0\n")
    no_py = _write_exec(tmp_path / "py_no.sh", "#!/bin/sh\nexit 1\n")
    assert overnight._has_pytest_randomly(str(yes_py), tmp_path, dict(os.environ)) is True
    assert overnight._has_pytest_randomly(str(no_py), tmp_path, dict(os.environ)) is False


def test_dry_run_lists_steps_with_caps_without_mutating(tmp_path, monkeypatch):
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: "no marker")
    cfg_path = tmp_path / "missing-config.json"
    state_dir = tmp_path / "state"
    rc = overnight.main(["--config", str(cfg_path), "--state-dir", str(state_dir), "--dry-run"])
    assert rc == 0
    assert not cfg_path.exists()
    assert not state_dir.exists()
    text = overnight.format_dry_run(
        overnight.default_config(), config_path=cfg_path, state_dir=state_dir, govrun="/fake/govrun",
    )
    assert "example-project" in text
    assert "cap=7200s" in text
    assert "cap=10800s" in text
    assert " ".join(LOW) in text


def test_sast_step_runs_at_normal_priority_and_other_steps_stay_low():
    for kind in ("sast", "secrets", "collect", "suite-wt"):
        argv, _env = overnight.build_step_command({"kind": kind, "repo": "/r", "name": "r"}, 60, govrun="/fake/govrun")
        # semgrep under taskpolicy -b passed its 3 h cap; the other steps stay low priority.
        assert (LOW[0] in argv) is (kind != "sast"), kind
        assert _inner(argv)[1].endswith(".py"), argv


def test_queued_step_keeps_run_budget_and_timeout_kills_detached_grandchild(tmp_path, monkeypatch):
    # 1) Budget math: queue wait never eats into cap+grace and wait+run stays within remaining_s.
    assert overnight._step_budgets(300, 21600) == (300, 300, 660)
    assert overnight._step_budgets(300, 460) == (300, 100, 460)
    assert overnight._step_budgets(300, 200) == (200, 0, 260)

    # 2) Queued step: waits in queue, still gets full run budget, and finishes cleanly.
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path, "queued")
    external_results.worktree_path(repo, "sast").mkdir(parents=True)
    monkeypatch.setattr(overnight, "RUNNER_GRACE_S", 1)
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: None)
    monkeypatch.setattr(secrets_scan, "last_marker", lambda _r: external_results.resolve_commit(repo, "HEAD", allow_head=True))
    fake_govrun = _write_exec(
        tmp_path / "queued_govrun.py",
        f"#!{sys.executable}\n"
        "import json, sys, time\n"
        "mw = int(sys.argv[sys.argv.index('--max-wait') + 1])\n"
        "mr = int(sys.argv[sys.argv.index('--max-run') + 1])\n"
        "assert mw == 2 and mr == 2, (mw, mr)\n"
        "time.sleep(1.6)\n"  # queue wait
        "time.sleep(1.6)\n"  # run (> cap + grace = 3.0s, but < max_wait + cap + grace = 5.0s)
        "print(json.dumps({'status': 'pass', 'detail': 'done after queue'}))\n",
    )
    cfg = {"job_deadline_s": 20, "collect_cap_s": 2, "repos": [{"name": "queued", "path": str(repo)}]}
    hb = overnight.run_job(cfg, state_dir=tmp_path / "state", govrun=str(fake_govrun))
    collect_row = next(s for s in hb["steps"] if s["kind"] == "collect")
    assert collect_row["status"] == "ok"
    assert "done after queue" in collect_row["detail"]

    # 3) Timeout kills entire descendant tree including a start_new_session=True grandchild ignoring SIGTERM.
    pid_file = tmp_path / "grandchild.pid"
    gc_script = _write_exec(
        tmp_path / "grandchild.py",
        f"#!{sys.executable}\n"
        "import os, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "with open(sys.argv[1], 'w', encoding='utf-8') as fh:\n"
        "    fh.write(str(os.getpid()))\n"
        "time.sleep(60)\n",
    )
    hung_govrun = _write_exec(
        tmp_path / "hung_govrun.py",
        f"#!{sys.executable}\n"
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, {str(gc_script)!r}, {str(pid_file)!r}], start_new_session=True)\n"
        "time.sleep(60)\n",
    )
    grandchild_pid = None
    try:
        rc, _, stderr = overnight._default_runner([str(hung_govrun)], dict(os.environ), timeout_s=1)
        assert rc == 124
        assert "timed out" in stderr
        assert pid_file.is_file()
        grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 1.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        assert not alive, f"detached grandchild {grandchild_pid} survived timeout"
    finally:
        if grandchild_pid is not None:
            try:
                os.kill(grandchild_pid, 9)
            except ProcessLookupError:
                pass


def test_corrupt_repo_exception_isolated_and_heartbeat_written(tmp_path, monkeypatch):
    repo_bad = _make_repo(tmp_path, "bad")
    repo_good = _make_repo(tmp_path, "good")
    health_dir = repo_bad / ".claude" / "health"
    health_dir.mkdir(parents=True)
    (health_dir / "history.jsonl").write_bytes(b"\xff\xfe\x80corrupt-non-utf8\n")

    orig_skip = overnight.step_skip_reason

    def flaky_skip(step):
        if Path(step["repo"]) == repo_bad.resolve() and step["kind"] == "collect":
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return orig_skip(step)

    monkeypatch.setattr(overnight, "step_skip_reason", flaky_skip)
    monkeypatch.setattr(sast_scan, "full_scan_due", lambda _r: "no marker")
    monkeypatch.setattr(
        sast_scan, "read_marker",
        lambda r: (_ for _ in ()).throw(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")) if r == repo_bad.resolve() else None,
    )

    ran = []

    def fake_runner(argv, env, timeout_s):
        del env, timeout_s
        repo_arg = Path(argv[argv.index("--repo") + 1]).name
        sub = _inner(argv)[2]
        ran.append((repo_arg, sub))
        if repo_arg == "bad" and sub == "scan-sast":
            raise RuntimeError("runner exploded")
        return 0, json.dumps({"status": "pass", "detail": "ok"}), ""

    state_dir = tmp_path / "state"
    cfg = {"repos": [{"name": "bad", "path": str(repo_bad)}, {"name": "good", "path": str(repo_good)}]}
    hb = overnight.run_job(cfg, state_dir=state_dir, govrun="/fake/govrun", runner=fake_runner)

    # Repo 2's steps all ran despite exceptions in repo 1's step_skip_reason, runner, and is_bootstrap_complete.
    assert [sub for r, sub in ran if r == "good"] == ["collect", "scan-sast", "scan-secrets"]
    bad_collect = next(s for s in hb["steps"] if s["name"] == "bad" and s["kind"] == "collect")
    assert bad_collect["status"] == "failed" and "UnicodeDecodeError" in bad_collect["detail"]
    bad_sast = next(s for s in hb["steps"] if s["name"] == "bad" and s["kind"] == "sast")
    assert bad_sast["status"] == "failed" and "RuntimeError" in bad_sast["detail"]
    assert all(s["status"] == "ok" for s in hb["steps"] if s["name"] == "good")
    assert hb["finished_at"] is not None
    assert hb["bootstrap_complete"] is False
    persisted = json.loads((state_dir / "last-run.json").read_text(encoding="utf-8"))
    assert persisted["finished_at"] == hb["finished_at"]


def test_remote_suite_repo_recreates_missing_suite_and_sast_worktrees(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path, "remote-only")
    hdir = repo / ".claude" / "health"
    hdir.mkdir(parents=True, exist_ok=True)
    (hdir / "config.json").write_text(json.dumps({"suite_cirun_target": "test"}), encoding="utf-8")
    _git(repo, "add", ".claude/health/config.json")
    _git(repo, "commit", "-m", "add remote suite config")
    head = external_results.resolve_commit(repo, "HEAD", allow_head=True)

    fake_sg = _write_exec(
        tmp_path / "fake_sg.py",
        f"#!{sys.executable}\nimport json, sys\n"
        "if '--version' in sys.argv: print('1.99.0'); sys.exit(0)\n"
        "print(json.dumps({'results': [], 'errors': []}))\n",
    )
    fake_gl = _write_exec(tmp_path / "fake_gl.py", f"#!{sys.executable}\nimport sys\nsys.exit(0)\n")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(fake_sg))
    monkeypatch.setenv("REPO_HEALTH_GITLEAKS", str(fake_gl))

    cfg = {"repos": [{"name": "remote-only", "path": str(repo)}]}
    steps = overnight.build_base_steps(cfg)
    assert [s["kind"] for s in steps] == ["collect", "suite-wt", "sast", "secrets"]
    assert [s["cores"] for s in steps if s["kind"] == "sast"] == [2]  # = semgrep --jobs of a full scan (sast_scan.py)

    def direct_runner(argv, env, timeout_s):
        inner = _inner(argv)
        p = subprocess.run(inner, capture_output=True, text=True, env=env, timeout=timeout_s)
        return p.returncode, p.stdout, p.stderr

    hb = overnight.run_job(cfg, state_dir=tmp_path / "state", govrun="/fake/govrun", runner=direct_runner)
    assert all(s["status"] == "ok" for s in hb["steps"]), hb["steps"]
    assert external_results.worktree_path(repo, "suite").is_dir()
    assert external_results.worktree_path(repo, "sast").is_dir()

    # Weekly suite-remote (create=False) can now enter wt-suite without WorktreeNotReadyError.
    with external_results.clean_head_worktree(repo, "suite", commit=head, create=False) as wt:
        assert wt == external_results.worktree_path(repo, "suite")

    # Second run skips suite-wt and sast while both worktrees exist.
    hb2 = overnight.run_job(cfg, state_dir=tmp_path / "state", govrun="/fake/govrun", runner=direct_runner)
    by_kind = {s["kind"]: s["status"] for s in hb2["steps"]}
    assert by_kind["suite-wt"] == "skipped" and by_kind["sast"] == "skipped"


def test_deleted_sast_worktree_with_valid_marker_is_not_skipped_by_overnight(tmp_path, monkeypatch):
    import shutil

    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path, "sast-wt-gone")
    fake_sg = _write_exec(
        tmp_path / "fake_sg2.py",
        f"#!{sys.executable}\nimport json, sys\n"
        "if '--version' in sys.argv: print('1.99.0'); sys.exit(0)\n"
        "print(json.dumps({'results': [], 'errors': []}))\n",
    )
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(fake_sg))
    sast_scan.record(repo, full=True)
    assert sast_scan.full_scan_due(repo) is None
    wt_sast = external_results.worktree_path(repo, "sast")
    assert wt_sast.is_dir()

    # Delete wt-sast while the SAST marker remains valid.
    shutil.rmtree(wt_sast)
    assert not wt_sast.exists()
    assert sast_scan.full_scan_due(repo) is None
    assert overnight.step_skip_reason({"repo": str(repo), "kind": "sast"}) == ""

    health.collect(repo)
    monkeypatch.setattr(secrets_scan, "last_marker", lambda _r: external_results.resolve_commit(repo, "HEAD", allow_head=True))

    def direct_runner(argv, env, timeout_s):
        inner = _inner(argv)
        p = subprocess.run(inner, capture_output=True, text=True, env=env, timeout=timeout_s)
        return p.returncode, p.stdout, p.stderr

    cfg = {"repos": [{"name": "sast-wt-gone", "path": str(repo)}]}
    hb = overnight.run_job(cfg, state_dir=tmp_path / "state", govrun="/fake/govrun", runner=direct_runner)
    sast_row = next(s for s in hb["steps"] if s["kind"] == "sast")
    assert sast_row["status"] == "ok"
    assert wt_sast.is_dir()

    # Weekly ranged scan now succeeds instead of failing with 'sast worktree not ready'.
    with external_results.clean_head_worktree(repo, "sast", commit="HEAD", create=False) as wt:
        assert wt == wt_sast


def test_local_suite_passes_explicit_randomly_seed_and_records_int_when_quiet(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path, "rand-seed", with_pkg=True)
    head = external_results.resolve_commit(repo, "HEAD", allow_head=True)
    health.collect(repo)

    argv_log = tmp_path / "pytest_argv.txt"
    fake_py = _write_exec(
        tmp_path / "rand_python.sh",
        "#!/bin/sh\n"
        "if [ \"$1\" = \"-c\" ]; then\n"
        "  case \"$2\" in\n"
        "    *pytest_randomly*) exit 0 ;;\n"
        "    *) exec " + sys.executable + " \"$@\" ;;\n"
        "  esac\n"
        "fi\n"
        f"printf '%s\\n' \"$*\" > {str(argv_log)!r}\n"
        "echo \"3 passed in 0.10s\"\n"
        "exit 0\n",
    )

    out = overnight.run_suite_step(
        repo, cap_s=120, python_rel=str(fake_py), pythonpath_rel="src", import_pkg="brain", workers=2,
    )
    assert out["status"] == "pass"
    assert out["randomly"] is True
    assert isinstance(out["seed"], int) and out["seed"] > 0

    logged_args = argv_log.read_text(encoding="utf-8")
    assert f"--randomly-seed={out['seed']}" in logged_args

    rec, miss = external_results.read(repo, "test.suite", head)
    assert miss == "" and rec is not None
    assert rec["seed"] == out["seed"]
    assert isinstance(rec["seed"], int)
    # Parallel safety must NOT say 'seed not visible in the remote route'
    assert out["parallel_safety"] == "pending"
