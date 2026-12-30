"""Unit and weekly-order integration tests for weekly_proof.py."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import external_results as ext  # noqa: E402
import health  # noqa: E402
import sast_scan  # noqa: E402
import secrets_scan  # noqa: E402
import weekly_proof  # noqa: E402

SCRIPT = Path(__file__).parent / "health.py"


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _make_repo(tmp_path, name="demo"):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "app.py").write_text("x = 1\n")
    (repo / "test_app.py").write_text("def test_ok(): assert True\n")
    tpath = repo / ".claude" / "cirun-targets.json"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text(json.dumps({
        "version": 1,
        "targets": {
            "full": {"argv": ["pytest"], "shards": 1, "timeout": 1800, "report": "pytest"},
        },
    }))
    cpath = repo / ".claude" / "health" / "config.json"
    cpath.parent.mkdir(parents=True, exist_ok=True)
    cpath.write_text(json.dumps({"suite_cirun_target": "full", "suite_has_randomly": False}))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    return repo


def _card_checks(overrides=None, extra=None, drop=()):
    base = {
        "test.suite": {"id": "test.suite", "status": "pass", "detail": "ok"},
        "test.runtime": {"id": "test.runtime", "status": "pass", "detail": "12.0s"},
        "test.parallel-safety": {"id": "test.parallel-safety", "status": "na", "detail": "pytest-randomly not installed"},
        "sec.sast": {"id": "sec.sast", "status": "pass", "detail": "0 open"},
        "sec.secrets-history": {"id": "sec.secrets-history", "status": "pass", "detail": "no leaks"},
    }
    for k, v in (overrides or {}).items():
        base[k] = {**base[k], **v}
    rows = [v for k, v in base.items() if k not in drop]
    rows.extend(extra or [])
    return rows


def _write_snap(path, checks, card_date="2026-12-14"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"date": card_date, "checks": checks}, indent=1) + "\n")
    return path


def _row(repo, cid):
    card = json.loads((repo / ".claude" / "health" / "scorecard.json").read_text())
    return next(c for c in card["checks"] if c["id"] == cid)


def _fake_cirun_script(tmp_path, *, delay_s=0.0, started_flag=None):
    script = tmp_path / "fake_cirun.py"
    flag_code = f"Path({str(started_flag)!r}).write_text('started')\n" if started_flag else ""
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "repo = sys.argv[sys.argv.index('--repo') + 1]\n"
        "sha = subprocess.check_output(['git', '-C', repo, 'rev-parse', 'HEAD'], text=True).strip()\n"
        f"{flag_code}"
        f"time.sleep({float(delay_s)})\n"
        "print(json.dumps({'exit': 0, 'passed': 5, 'duration_s': 4.2, 'duration_source': 'runner', 'sha': sha}))\n"
    )
    script.chmod(0o755)
    return f"{sys.executable} {script}"


def _fake_semgrep_script(tmp_path, *, results=None):
    script = tmp_path / "fake_semgrep.py"
    payload = json.dumps({"results": results or [], "errors": []})
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if '--version' in sys.argv:\n"
        "    print('1.99.0')\n"
        "    sys.exit(0)\n"
        f"print({payload!r})\n"
        "sys.exit(0)\n"
    )
    script.chmod(0o755)
    return f"{sys.executable} {script}"


def _fake_gitleaks_script(tmp_path, *, exit_code=0):
    script = tmp_path / "fake_gitleaks.py"
    script.write_text(f"#!{sys.executable}\nimport sys\nsys.exit({int(exit_code)})\n")
    script.chmod(0o755)
    return f"{sys.executable} {script}"


def _seed_weekly_repo(tmp_path, monkeypatch, *, cirun_delay_s=0.0, started_flag=None):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("REPO_HEALTH_CIRUN", _fake_cirun_script(tmp_path, delay_s=cirun_delay_s, started_flag=started_flag))
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", _fake_semgrep_script(tmp_path))
    monkeypatch.setenv("REPO_HEALTH_GITLEAKS", _fake_gitleaks_script(tmp_path))
    repo = _make_repo(tmp_path)
    with ext.clean_head_worktree(repo, "suite", create=True):
        pass
    sast_scan.record(repo, full=True)
    return repo


# ---------- weekly_proof.py unit tests ----------

def test_snapshot_and_check_snapshot_pass_including_na(tmp_path, capsys):
    repo = _make_repo(tmp_path)
    card_path = repo / ".claude" / "health" / "scorecard.json"
    _write_snap(card_path, _card_checks(), card_date="2026-12-14")

    rc = weekly_proof.main(["snapshot", "--repo", str(repo)])
    assert rc == 0
    out = capsys.readouterr().out
    expected = ext.common_git_dir(repo) / "repo-health-history" / "2026-12-14.json"
    assert expected.is_file()
    assert str(expected) in out

    rc = weekly_proof.main(["check", "--snapshot", str(expected)])
    assert rc == 0
    assert capsys.readouterr().out.strip() == "PASS"


@pytest.mark.parametrize("case,checks,expect_fragment", [
    ("missing", _card_checks(drop=("sec.sast",)), "sec.sast: missing row"),
    (
        "duplicated",
        _card_checks(extra=[{"id": "test.suite", "status": "pass", "detail": "dup"}]),
        "test.suite: duplicated row",
    ),
    (
        "pending",
        _card_checks(overrides={"sec.secrets-history": {"status": "pending", "detail": "busy: overnight"}}),
        "sec.secrets-history: status='pending' — busy: overnight",
    ),
    (
        "unknown",
        _card_checks(overrides={"test.runtime": {"status": "bogus", "detail": "weird"}}),
        "test.runtime: status='bogus' — weird",
    ),
])
def test_check_snapshot_failures(tmp_path, capsys, case, checks, expect_fragment):
    snap = _write_snap(tmp_path / f"{case}.json", checks)
    rc = weekly_proof.main(["check", "--snapshot", str(snap)])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.startswith("FAIL")
    assert expect_fragment in out


def test_check_dates_pass_and_missing_date_fails(tmp_path, capsys):
    repo = _make_repo(tmp_path)
    hd = ext.common_git_dir(repo) / "repo-health-history"
    _write_snap(hd / "2026-12-07.json", _card_checks(), card_date="2026-12-07")
    _write_snap(hd / "2026-12-14.json", _card_checks(), card_date="2026-12-14")

    rc = weekly_proof.main(["check", "--repo", str(repo), "--dates", "2026-12-07,2026-12-14"])
    assert rc == 0
    assert capsys.readouterr().out.strip() == "PASS"

    # Even though two snapshots exist on disk, asking for a missing Monday MUST fail.
    rc = weekly_proof.main(["check", "--repo", str(repo), "--dates", "2026-12-14,2026-12-21"])
    out = capsys.readouterr().out
    assert rc == 1
    assert out.startswith("FAIL")
    assert "2026-12-21" in out


@pytest.mark.parametrize("bad_dates", [
    "2026-12-14",                  # one date
    "2026-12-14,2026-12-14",       # two equal dates
    "2026-12-15,2026-12-22",       # Tuesdays, not Mondays
    "2026-12-14,2026-12-28",       # 14 days apart, not 7
    "2026-12-14,not-a-date",       # invalid date
])
def test_check_dates_usage_errors(tmp_path, bad_dates):
    repo = _make_repo(tmp_path)
    with pytest.raises(SystemExit) as exc:
        weekly_proof.main(["check", "--repo", str(repo), "--dates", bad_dates])
    assert exc.value.code == 2


# ---------- weekly-order integration tests ----------

def test_weekly_order_sast_not_busy_while_suite_waits(tmp_path, monkeypatch, capsys):
    started = tmp_path / "cirun_started"
    repo = _seed_weekly_repo(tmp_path, monkeypatch, cirun_delay_s=0.6, started_flag=started)
    health.collect(repo)
    capsys.readouterr()

    env = dict(os.environ)
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), "suite-remote", "--repo", str(repo)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    deadline = time.monotonic() + 5.0
    while not started.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert started.exists(), "fake cirun never started"

    secrets_scan.record(repo, health._set_result)
    sast_scan.record(repo)
    sast_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "busy" not in sast_out["detail"].lower()
    assert sast_out["status"] == "pass"

    stdout, stderr = proc.communicate(timeout=15)
    assert proc.returncode == 0, stderr
    suite_out = json.loads(stdout.strip().splitlines()[-1])
    assert suite_out["suite"]["status"] == "pass"

    assert _row(repo, "test.suite")["status"] == "pass"
    assert _row(repo, "test.runtime")["status"] == "pass"
    assert _row(repo, "test.parallel-safety")["status"] == "na"
    assert _row(repo, "sec.sast")["status"] == "pass"
    assert _row(repo, "sec.secrets-history")["status"] == "pass"

    snap = weekly_proof.snapshot(repo)
    assert weekly_proof.check_snapshot_file(snap) == []


def test_head_advanced_after_collect_keeps_card_commit_results(tmp_path, monkeypatch):
    repo = _seed_weekly_repo(tmp_path, monkeypatch)
    health.collect(repo)
    card_sha = _git(repo, "rev-parse", "HEAD")

    # Advance HEAD after collect.
    (repo / "app.py").write_text("x = 2\n")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-qm", "advance head")
    new_sha = _git(repo, "rev-parse", "HEAD")
    assert new_sha != card_sha

    env = dict(os.environ)
    p_suite = subprocess.run(
        [sys.executable, str(SCRIPT), "suite-remote", "--repo", str(repo)],
        capture_output=True, text=True, env=env, check=True,
    )
    suite_out = json.loads(p_suite.stdout.strip().splitlines()[-1])
    assert suite_out["commit"] == card_sha

    sast_scan.record(repo)
    assert _row(repo, "test.suite")["status"] == "pass"
    assert _row(repo, "test.runtime")["status"] == "pass"
    assert _row(repo, "sec.sast")["status"] == "pass"
    assert ext.read(repo, "test.suite", card_sha)[0] is not None
    assert ext.read(repo, "sec.sast", card_sha)[0] is not None


def test_sast_busy_then_wait_lock_records_even_past_30_minutes(tmp_path, monkeypatch, capsys):
    repo = _seed_weekly_repo(tmp_path, monkeypatch)
    health.collect(repo)
    capsys.readouterr()

    # Fake overnight job holds the sast lock with a 6-hour recorded deadline.
    base_t = time.time()
    clock = {"now": base_t}
    real_sleep = time.sleep
    monkeypatch.setattr(ext.time, "time", lambda: clock["now"])

    holder_ready = threading.Event()
    release_holder = threading.Event()

    def hold_lock():
        with ext.repo_lock(repo, "sast", wait=False, deadline_s=21600, holder="overnight-sast"):
            holder_ready.set()
            release_holder.wait(timeout=5.0)

    t_hold = threading.Thread(target=hold_lock, daemon=True)
    t_hold.start()
    assert holder_ready.wait(timeout=3.0)

    # First weekly attempt without --wait-lock records 'busy'.
    sast_scan.record(repo, wait_lock=False)
    busy_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert busy_out["status"] == "pending"
    assert "busy" in busy_out["detail"].lower()
    assert _row(repo, "sec.sast")["status"] == "pending"

    # Start --wait-lock retry while lock is still held; advance virtual clock past 30 min (2400s),
    # still before the 6h (21600s) recorded deadline, then release the holder.
    retry_done = threading.Event()

    def run_retry():
        sast_scan.record(repo, wait_lock=True)
        retry_done.set()

    t_retry = threading.Thread(target=run_retry, daemon=True)
    t_retry.start()
    real_sleep(0.1)
    clock["now"] = base_t + 2400.0  # > 30 min (1800s), < 6h (21600s)
    real_sleep(0.1)
    assert not retry_done.is_set(), "wait_lock should still be waiting past 30 min before holder deadline"
    release_holder.set()
    t_hold.join(timeout=5.0)
    t_retry.join(timeout=5.0)
    assert retry_done.is_set()

    retry_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert retry_out["status"] == "pass", retry_out
    assert _row(repo, "sec.sast")["status"] == "pass"


def test_overnight_collect_after_weekly_does_not_replace_todays_card(tmp_path, monkeypatch):
    repo = _seed_weekly_repo(tmp_path, monkeypatch)
    health.collect(repo)
    health.set_result(repo, "cq.lint", "pass", "weekly lint result")
    before = (repo / ".claude" / "health" / "scorecard.json").read_text()

    # Overnight collect uses --only-if-older-than-days 1 and skips today's card.
    res = health.collect(repo, only_if_older_than_days=1)
    assert res is False
    after = (repo / ".claude" / "health" / "scorecard.json").read_text()
    assert after == before


def test_commit_after_collect_does_not_write_new_commit_secrets_to_card(tmp_path, monkeypatch, capsys):
    repo = _seed_weekly_repo(tmp_path, monkeypatch)
    health.collect(repo)
    card_sha = _git(repo, "rev-parse", "HEAD")

    (repo / "app.py").write_text("x = 3\n")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-qm", "later commit")
    new_sha = _git(repo, "rev-parse", "HEAD")
    capsys.readouterr()

    # Scanning the newer commit must NOT overwrite the card collected for card_sha.
    secrets_scan.record(repo, health._set_result, commit=new_sha)
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["card_updated"] is False
    assert out["reason"] == "other commit"
    assert _row(repo, "sec.secrets-history")["status"] == "pending"

    # Scanning with default (card commit) scans card_sha and updates the card cleanly.
    secrets_scan.record(repo, health._set_result)
    out2 = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out2["status"] == "pass"
    assert _row(repo, "sec.secrets-history")["status"] == "pass"
    card = json.loads((repo / ".claude" / "health" / "scorecard.json").read_text())
    assert card.get("history_scan_commit") == card_sha
