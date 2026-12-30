"""Tests for suite_remote.py using a fake cirun executable."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import external_results as ext  # noqa: E402
import health  # noqa: E402
import suite_remote  # noqa: E402


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _make_repo(tmp_path, *, name="example-project", targets=None, config=None):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "app.py").write_text("x = 1\n")
    (repo / "test_app.py").write_text("def test_ok(): assert True\n")
    if targets is None:
        targets = {
            "version": 1,
            "targets": {
                "full": {"argv": ["uv", "run", "pytest"], "shards": 4, "timeout": 2400, "report": "pytest"},
                "test": {
                    "argv": ["bash", "-c", "make test && grep -qE '[1-9][0-9]* passed'", "_"],
                    "shards": 1, "timeout": 1800, "report": "none",
                },
                "unguarded": {"argv": ["make", "test"], "shards": 1, "timeout": 1800, "report": "none"},
            },
        }
    tpath = repo / ".claude" / "cirun-targets.json"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text(json.dumps(targets))
    if config is not None:
        cpath = repo / ".claude" / "health" / "config.json"
        cpath.parent.mkdir(parents=True, exist_ok=True)
        cpath.write_text(json.dumps(config))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    return repo


def _head(repo):
    return _git(repo, "rev-parse", "HEAD")


def _row(repo, cid):
    card = json.loads((repo / ".claude" / "health" / "scorecard.json").read_text())
    return next(c for c in card["checks"] if c["id"] == cid)


def _fake_cirun(tmp_path, payload, *, exit_code=0, raw_stdout=None, log_path=None):
    script = tmp_path / "fake_cirun.py"
    log_file = log_path or (tmp_path / "cirun_calls.jsonl")
    body = (
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"with open({str(log_file)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
    )
    if raw_stdout is not None:
        body += f"sys.stdout.write({raw_stdout!r})\n"
    else:
        body += f"print(json.dumps({payload!r}))\n"
    body += f"sys.exit({int(exit_code)})\n"
    script.write_text(body)
    script.chmod(0o755)
    return [sys.executable, str(script)], log_file


def _setup_ready(tmp_path, monkeypatch, **kw):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path, **kw)
    health.collect(repo)
    with ext.clean_head_worktree(repo, "suite", create=True):
        pass
    return repo, _head(repo)


def test_exit_0_with_passed_records_pass_runtime_and_parallel_safety(tmp_path, monkeypatch):
    repo, head = _setup_ready(
        tmp_path, monkeypatch,
        config={"suite_cirun_target": "full", "suite_has_randomly": True},
    )
    cmd, _ = _fake_cirun(tmp_path, {
        "exit": 0, "reason": "passed", "sha": head, "passed": 120,
        "duration_s": 85.4, "duration_source": "runner",
        "failed": [], "no_report": [], "excerpt": "Using --randomly-seed=4242",
    })
    out = suite_remote.record(repo, None, cirun_cmd=cmd)
    assert out["suite"]["status"] == "pass"
    assert "120 passed" in out["suite"]["detail"]
    assert out["runtime"]["status"] == "pass"
    assert out["runtime"]["seconds"] == 85.4
    assert _row(repo, "test.suite")["status"] == "pass"
    assert _row(repo, "test.runtime")["status"] == "pass"
    assert _row(repo, "test.parallel-safety")["status"] == "pending"
    rec, miss = ext.read(repo, "test.suite", head)
    assert miss == "" and rec["seed"] == "4242" and rec["randomly"] is True


def test_exit_0_passed_null_with_no_test_guard_passes_and_without_guard_is_pending(tmp_path, monkeypatch):
    repo, head = _setup_ready(
        tmp_path, monkeypatch, name="your-private-harness",
        config={"suite_cirun_target": "test", "suite_has_randomly": False},
    )
    cmd, _ = _fake_cirun(tmp_path, {
        "exit": 0, "reason": "passed", "sha": head, "passed": None,
        "duration_s": 42.0, "duration_source": "runner", "failed": [], "no_report": [], "excerpt": "",
    })
    out = suite_remote.record(repo, None, cirun_cmd=cmd)
    assert out["suite"]["status"] == "pass"
    assert "macos_host" in out["suite"]["detail"]
    assert out["parallel_safety"]["status"] == "na"
    assert _row(repo, "test.parallel-safety")["status"] == "na"

    out2 = suite_remote.record(repo, None, target="unguarded", cirun_cmd=cmd)
    assert out2["suite"]["status"] == "pending"
    assert "no test passed" in out2["suite"]["detail"]


def test_exit_0_with_passed_zero_is_pending(tmp_path, monkeypatch):
    repo, head = _setup_ready(tmp_path, monkeypatch, config={"suite_cirun_target": "full"})
    cmd, _ = _fake_cirun(tmp_path, {
        "exit": 0, "reason": "passed", "sha": head, "passed": 0,
        "duration_s": 12.0, "duration_source": "runner", "failed": [], "no_report": [], "excerpt": "",
    })
    out = suite_remote.record(repo, None, cirun_cmd=cmd)
    assert out["suite"]["status"] == "pending"
    assert "no test passed" in out["suite"]["detail"]
    assert ext.read(repo, "test.suite", head)[0] is None


def test_exit_1_with_failed_ids_caps_at_5_and_names_no_report_shard(tmp_path, monkeypatch):
    repo, head = _setup_ready(tmp_path, monkeypatch, config={"suite_cirun_target": "full"})
    failed = [f"pkg.mod::test_{i}" for i in range(7)]
    cmd, _ = _fake_cirun(tmp_path, {
        "exit": 1, "reason": "tests_failed", "sha": head, "passed": 10,
        "duration_s": 350.0, "duration_source": "runner",
        "failed": failed, "no_report": [3], "excerpt": "",
    }, exit_code=1)
    out = suite_remote.record(repo, None, cirun_cmd=cmd)
    assert out["suite"]["status"] == "fail"
    det = out["suite"]["detail"]
    assert "7 failed" in det and "pkg.mod::test_0" in det and "pkg.mod::test_4" in det
    assert "pkg.mod::test_5" not in det and "+2 more" in det
    assert "no_report" in det and "3" in det
    assert out["runtime"]["status"] == "warn"
    assert _row(repo, "test.suite")["status"] == "fail"
    assert _row(repo, "test.runtime")["status"] == "warn"


@pytest.mark.parametrize("code,reason", [
    (1, "tests_failed"),
    (2, "bad_target_file"),
    (3, "superseded"),
    (70, "internal"),
    (75, "runner_unavailable"),
    (124, "timeout"),
    (130, "interrupted"),
])
def test_non_conclusive_exits_are_pending_never_fail(tmp_path, monkeypatch, code, reason):
    repo, head = _setup_ready(tmp_path, monkeypatch, config={"suite_cirun_target": "full"})
    cmd, _ = _fake_cirun(tmp_path, {
        "exit": code, "reason": reason, "sha": head, "passed": None,
        "duration_s": 10.0, "duration_source": "client", "failed": [], "no_report": [], "excerpt": "",
    }, exit_code=code)
    out = suite_remote.record(repo, None, cirun_cmd=cmd)
    assert out["suite"]["status"] == "pending"
    assert reason in out["suite"]["detail"]
    assert out["runtime"]["status"] == "pending"
    assert ext.read(repo, "test.suite", head)[0] is None


def test_malformed_json_is_pending(tmp_path, monkeypatch):
    repo, head = _setup_ready(tmp_path, monkeypatch, config={"suite_cirun_target": "full"})
    cmd, _ = _fake_cirun(tmp_path, None, exit_code=0, raw_stdout="not json at all\n")
    out = suite_remote.record(repo, None, cirun_cmd=cmd)
    assert out["suite"]["status"] == "pending"
    assert "malformed JSON" in out["suite"]["detail"]
    assert out["runtime"]["status"] == "pending"


def test_duration_source_client_leaves_runtime_pending(tmp_path, monkeypatch):
    repo, head = _setup_ready(tmp_path, monkeypatch, config={"suite_cirun_target": "full"})
    cmd, _ = _fake_cirun(tmp_path, {
        "exit": 0, "reason": "passed", "sha": head, "passed": 5,
        "duration_s": 90.0, "duration_source": "client", "failed": [], "no_report": [], "excerpt": "",
    })
    out = suite_remote.record(repo, None, cirun_cmd=cmd)
    assert out["suite"]["status"] == "pass"
    assert out["runtime"]["status"] == "pending"
    assert "runtime not reported by the runner" in out["runtime"]["detail"]
    assert _row(repo, "test.runtime")["status"] == "pending"


def test_snapshot_tree_mismatch_is_pending(tmp_path, monkeypatch):
    repo, head = _setup_ready(tmp_path, monkeypatch, config={"suite_cirun_target": "full"})
    (repo / "app.py").write_text("x = 2\n")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-qm", "second")
    other_sha = _head(repo)
    cmd, _ = _fake_cirun(tmp_path, {
        "exit": 0, "reason": "passed", "sha": other_sha, "passed": 5,
        "duration_s": 10.0, "duration_source": "runner", "failed": [], "no_report": [], "excerpt": "",
    })
    out = suite_remote.record(repo, None, commit=head, cirun_cmd=cmd)
    assert out["suite"]["status"] == "pending"
    assert out["suite"]["detail"] == "snapshot is not HEAD"
    assert out["runtime"]["status"] == "pending"
    assert ext.read(repo, "test.suite", head)[0] is None


def test_two_calls_pass_same_fixed_key_and_cap(tmp_path, monkeypatch):
    repo, head = _setup_ready(tmp_path, monkeypatch, config={"suite_cirun_target": "full"})
    log_file = tmp_path / "calls.jsonl"
    cmd, _ = _fake_cirun(tmp_path, {
        "exit": 0, "reason": "passed", "sha": head, "passed": 5,
        "duration_s": 10.0, "duration_source": "runner", "failed": [], "no_report": [], "excerpt": "",
    }, log_path=log_file)
    o1 = suite_remote.record(repo, None, cirun_cmd=cmd)
    o2 = suite_remote.record(repo, None, cirun_cmd=cmd)
    calls = [json.loads(ln) for ln in log_file.read_text().splitlines()]
    keys = [c[c.index("--key") + 1] for c in calls]
    assert len(keys) == 2 and keys[0] == keys[1] == "repo-health-example-project-full"
    assert ["--fresh" in c for c in calls] == [True, True]
    assert o1["cap_s"] == 4800 and o2["cap_s"] == 4800


def test_moved_head_does_not_repeat_a_saved_pass_of_the_old_commit(tmp_path, monkeypatch):
    """2026-12-29: a merge after `collect` made the next run test the old, passed commit again."""
    repo, old = _setup_ready(tmp_path, monkeypatch, config={"suite_cirun_target": "full"})
    log_file = tmp_path / "calls.jsonl"
    cmd, _ = _fake_cirun(tmp_path, {
        "exit": 0, "reason": "passed", "sha": old, "passed": 5,
        "duration_s": 10.0, "duration_source": "runner", "failed": [], "no_report": [], "excerpt": "",
    }, log_path=log_file)

    def calls():
        return len(log_file.read_text().splitlines())

    suite_remote.record(repo, None, cirun_cmd=cmd)
    (repo / "app.py").write_text("x = 2\n")
    _git(repo, "commit", "-qam", "second")
    out = suite_remote.record(repo, None, cirun_cmd=cmd)
    assert calls() == 1
    assert out["status"] == "pending" and old[:8] in out["detail"] and "collect" in out["detail"]
    # A named commit still runs, and so does the new commit after a new collect.
    assert suite_remote.record(repo, None, commit=old, cirun_cmd=cmd)["suite"]["status"] == "pass"
    health.collect(repo)
    assert suite_remote.record(repo, None, cirun_cmd=cmd)["commit"] == _head(repo)
    assert calls() == 3


def test_no_target_configured_returns_na_without_running_cirun(tmp_path, monkeypatch):
    repo, _ = _setup_ready(tmp_path, monkeypatch, config={})
    log_file = tmp_path / "calls.jsonl"
    cmd, _ = _fake_cirun(tmp_path, {}, log_path=log_file)
    out = suite_remote.record(repo, None, cirun_cmd=cmd)
    assert out["status"] == "na"
    assert not log_file.exists()


def test_timeout_delivers_sigterm_before_sigkill(tmp_path):
    marker = tmp_path / "sigterm_received.txt"
    script = tmp_path / "trap_cirun.py"
    script.write_text(
        f"#!{sys.executable}\n"
        "import signal, sys, time\n"
        "def _on_term(_sig, _frame):\n"
        f"    with open({str(marker)!r}, 'w', encoding='utf-8') as f:\n"
        "        f.write('sigterm')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, _on_term)\n"
        "time.sleep(30)\n"
    )
    rc, _out, err = suite_remote._execute_cirun(
        [sys.executable, str(script)], tmp_path, cap=0.6, term_grace_s=2.0,
    )
    assert rc is None
    assert "timed out" in err
    assert marker.read_text(encoding="utf-8") == "sigterm"


def test_timeout_escalates_to_sigkill_after_grace(tmp_path):
    marker = tmp_path / "sigterm_ignored.txt"
    script = tmp_path / "stubborn_cirun.py"
    script.write_text(
        f"#!{sys.executable}\n"
        "import signal, time\n"
        "def _on_term(_sig, _frame):\n"
        f"    with open({str(marker)!r}, 'w', encoding='utf-8') as f:\n"
        "        f.write('sigterm')\n"
        "signal.signal(signal.SIGTERM, _on_term)\n"
        "time.sleep(30)\n"
    )
    rc, _out, err = suite_remote._execute_cirun(
        [sys.executable, str(script)], tmp_path, cap=0.6, term_grace_s=0.3,
    )
    assert rc is None
    assert "timed out" in err
    assert marker.read_text(encoding="utf-8") == "sigterm"


def test_exit_1_report_none_records_fail_and_overwrites_earlier_pass(tmp_path, monkeypatch):
    repo, head = _setup_ready(
        tmp_path, monkeypatch, name="your-private-harness",
        config={"suite_cirun_target": "test", "suite_has_randomly": False},
    )
    pass_cmd, _ = _fake_cirun(tmp_path, {
        "exit": 0, "reason": "passed", "sha": head, "passed": None,
        "duration_s": 30.0, "duration_source": "runner", "failed": [], "no_report": [], "excerpt": "",
    })
    out_pass = suite_remote.record(repo, None, cirun_cmd=pass_cmd)
    assert out_pass["suite"]["status"] == "pass"
    assert ext.read(repo, "test.suite", head)[0]["status"] == "pass"
    assert _row(repo, "test.suite")["status"] == "pass"

    fail_cmd, _ = _fake_cirun(tmp_path, {
        "exit": 1, "reason": "tests_failed", "sha": head, "passed": None,
        "duration_s": 25.0, "duration_source": "runner", "failed": [], "no_report": [], "excerpt": "",
    }, exit_code=1)
    out_fail = suite_remote.record(repo, None, cirun_cmd=fail_cmd)
    assert out_fail["suite"]["status"] == "fail"
    assert "report=none" in out_fail["suite"]["detail"]
    assert "test" in out_fail["suite"]["detail"]
    assert ext.read(repo, "test.suite", head)[0]["status"] == "fail"
    assert _row(repo, "test.suite")["status"] == "fail"

    # Contrast: report="pytest" with exit=1 and empty failed[] still maps to pending.
    out_pytest = suite_remote.record(repo, None, target="full", cirun_cmd=fail_cmd)
    assert out_pytest["suite"]["status"] == "pending"
    assert "no failed test ids" in out_pytest["suite"]["detail"]
