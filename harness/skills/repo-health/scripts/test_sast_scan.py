"""Unit tests for skills/repo-health/scripts/sast_scan.py (diff-aware semgrep scan)."""
import contextlib
import json
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import external_results as ext  # noqa: E402
import health  # noqa: E402
import sast_scan  # noqa: E402


def _git(repo, *args):
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0, f"git {args} failed: {r.stderr}"
    return r.stdout.strip()


def _make_repo(tmp_path, name="repo"):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "app.py").write_text("print('hi')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c1")
    return repo


def _commit(repo, filename, content, msg):
    (repo / filename).write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", msg)
    return _git(repo, "rev-parse", "HEAD")


def _head(repo):
    return _git(repo, "rev-parse", "HEAD")


def _row(repo, check_id="sec.sast"):
    card = health.load_card(repo)
    return next(c for c in card["checks"] if c["id"] == check_id)


def _fake_semgrep(tmp_path, *, version="1.182.0", results=None, errors=None, rc=0,
                  stderr="", body=None, name="fake_semgrep.py"):
    """Write an executable python script pretending to be semgrep."""
    log_path = tmp_path / f"{name}.calls.jsonl"
    script = tmp_path / name
    payload = json.dumps({"version": version, "results": results or [], "errors": errors or []})
    if body is None:
        code = f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
if "--version" in args:
    print({version!r})
    sys.exit(0)
if {stderr!r}:
    print({stderr!r}, file=sys.stderr)
print({payload!r})
sys.exit({rc})
"""
    else:
        code = f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
if "--version" in args:
    print({version!r})
    sys.exit(0)
{body}
"""
    script.write_text(code, encoding="utf-8")
    script.chmod(0o755)
    return script, log_path


def _read_calls(log_path):
    if not log_path.exists():
        return []
    return [json.loads(ln) for ln in log_path.read_text().splitlines() if ln.strip()]


def _finding(rule_id, path, severity, line_text="secret_code_line = 123", *,
             line=10, col=1, fingerprint=None):
    extra = {"severity": severity, "lines": line_text}
    if fingerprint is not None:
        extra["fingerprint"] = fingerprint
    return {
        "check_id": rule_id,
        "path": path,
        "start": {"line": line, "col": col},
        "extra": extra,
    }


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))


# ---------- 1. No marker -> weekly pending; --full -> full scan & marker ----------

def test_no_marker_weekly_pending_and_full_writes_marker(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    head = _head(repo)
    health.collect(repo)
    script, log = _fake_semgrep(tmp_path, results=[])
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(script))

    # Weekly scan without marker -> pending 'full scan due', never scans or creates worktree
    capsys.readouterr()
    health.main(["scan-sast", "--repo", str(repo)])
    out = json.loads(capsys.readouterr().out.strip())
    assert out["status"] == "pending"
    assert "full scan due: no marker" in out["detail"]
    assert "overnight job runs it" in out["detail"]
    assert sast_scan.read_marker(repo) is None
    assert not ext.worktree_path(repo, "sast").exists()
    scan_calls = [c for c in _read_calls(log) if "scan" in c]
    assert scan_calls == []

    # --full runs full scan, creates worktree, writes marker and external result
    health.main(["scan-sast", "--repo", str(repo), "--full"])
    out_full = json.loads(capsys.readouterr().out.strip())
    assert out_full["status"] == "pass"
    assert out_full["mode"] == "full"
    marker = sast_scan.read_marker(repo)
    assert marker is not None
    assert marker["sha"] == head
    assert marker["semgrep_version"] == "1.182.0"
    assert marker["config"] == "p/default"
    assert marker["last_full_scan"] == date.today().isoformat()
    assert ext.worktree_path(repo, "sast").exists()
    rec, miss = ext.read(repo, "sec.sast", head)
    assert miss == "" and rec["status"] == "pass"
    assert _row(repo)["status"] == "pass"
    scan_calls = [c for c in _read_calls(log) if "scan" in c]
    assert len(scan_calls) == 1
    assert "--baseline-commit" not in scan_calls[0]
    assert scan_calls[0][scan_calls[0].index("--exclude") + 1] == "_plans"  # plan records are not product code
    assert scan_calls[0][scan_calls[0].index("--jobs") + 1] == "2"  # full scan: the 2 cores overnight.py reserves


# ---------- 2. Ancestor marker -> ranged scan with --baseline-commit ----------

def test_ancestor_marker_runs_ranged_and_preserves_last_full_scan(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    script, log = _fake_semgrep(tmp_path, results=[])
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(script))

    d_full = date.today() - timedelta(days=5)
    sast_scan.record(repo, full=True, today=d_full)
    capsys.readouterr()

    c2 = _commit(repo, "app.py", "print('v2')\n", "c2")
    health.collect(repo)
    capsys.readouterr()

    health.main(["scan-sast", "--repo", str(repo)])
    out = json.loads(capsys.readouterr().out.strip())
    assert out["status"] == "pass"
    assert out["mode"] == "ranged"
    assert f"scanned {c1[:8]}..HEAD" in out["detail"]

    scan_calls = [c for c in _read_calls(log) if "scan" in c]
    assert "--baseline-commit" in scan_calls[-1]
    assert "--jobs" not in scan_calls[-1]  # the short ranged scan keeps the default workers
    idx = scan_calls[-1].index("--baseline-commit")
    assert scan_calls[-1][idx + 1] == c1

    marker = sast_scan.read_marker(repo)
    assert marker["sha"] == c2
    assert marker["last_full_scan"] == d_full.isoformat()
    assert _row(repo)["status"] == "pass"


# ---------- 3. full_scan_due triggers: non-ancestor, version, config, 29 days ----------

def test_full_scan_due_non_ancestor_version_config_and_age(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    script, _ = _fake_semgrep(tmp_path, version="1.182.0", results=[])
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(script))

    d0 = date(2026, 11, 1)
    sast_scan.record(repo, full=True, today=d0)
    capsys.readouterr()

    # 28 days old -> NOT due
    assert sast_scan.full_scan_due(repo, today=d0 + timedelta(days=28)) is None

    # 29 days old -> due
    due_age = sast_scan.full_scan_due(repo, today=d0 + timedelta(days=29))
    assert due_age is not None and "29 days old" in due_age
    sast_scan.record(repo, full=False, today=d0 + timedelta(days=29))
    out_age = json.loads(capsys.readouterr().out.strip())
    assert out_age["status"] == "pending" and "full scan due" in out_age["detail"]

    # Another semgrep version -> due
    script2, _ = _fake_semgrep(tmp_path, version="1.190.0", results=[], name="semgrep_v2.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(script2))
    due_ver = sast_scan.full_scan_due(repo, today=d0 + timedelta(days=1))
    assert due_ver is not None and "version changed" in due_ver

    # Restore version; another config -> due
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(script))
    monkeypatch.setenv("REPO_HEALTH_SAST_CONFIG", "p/default,p/python")
    due_cfg = sast_scan.full_scan_due(repo, today=d0 + timedelta(days=1))
    assert due_cfg is not None and "config changed" in due_cfg
    monkeypatch.delenv("REPO_HEALTH_SAST_CONFIG")

    # Non-ancestor marker (rewritten history) -> due
    c2 = _commit(repo, "b.py", "x = 1\n", "c2")
    sast_scan.record(repo, full=True, today=d0)
    capsys.readouterr()
    assert sast_scan.read_marker(repo)["sha"] == c2
    _git(repo, "reset", "--hard", c1)
    _commit(repo, "c.py", "y = 2\n", "rewritten")
    due_hist = sast_scan.full_scan_due(repo, today=d0)
    assert due_hist is not None and "not an ancestor" in due_hist


# ---------- 4. Cap -> pending, marker unchanged; stuck scan SIGTERM -> SIGKILL + prune ----------

def test_cap_leaves_marker_unchanged_and_kills_stuck_scan_before_cap(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    clean_script, _ = _fake_semgrep(tmp_path, results=[])
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(clean_script))
    sast_scan.record(repo, full=True)
    capsys.readouterr()

    c2 = _commit(repo, "app.py", "print('v2')\n", "c2")
    # Fake semgrep that ignores SIGTERM and sleeps forever, plus leaves a stale worktree entry
    sigterm_flag = tmp_path / "got_sigterm"
    body = f"""
import signal, time
def _ignore(signum, frame):
    with open({str(sigterm_flag)!r}, "w") as fh:
        fh.write("sigterm\\n")
        fh.flush()
signal.signal(signal.SIGTERM, _ignore)
time.sleep(60)
"""
    stuck_script, _ = _fake_semgrep(tmp_path, body=body, name="stuck_semgrep.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(stuck_script))
    monkeypatch.setattr(sast_scan, "semgrep_version", lambda _r, **_kw: ("1.182.0", ""))

    # Plant a prunable worktree entry to verify prune runs on timeout cleanup
    stale_wt = tmp_path / "stale-wt"
    _git(repo, "worktree", "add", "--detach", str(stale_wt), c1)
    import shutil
    shutil.rmtree(stale_wt)
    assert "prunable" in _git(repo, "worktree", "list", "--porcelain")

    cap_s = 8.0
    t0 = time.monotonic()
    sast_scan.record(repo, full=False, cap=cap_s, reserve_s=3.0, term_grace_s=0.5)
    elapsed = time.monotonic() - t0
    out = json.loads(capsys.readouterr().out.strip())

    assert out["status"] == "pending"
    assert "timed out" in out["detail"]
    assert sigterm_flag.exists(), "SIGTERM must be sent at stop point before SIGKILL"
    assert elapsed < cap_s, f"shutdown+prune took {elapsed:.2f}s >= cap {cap_s}s"
    # Marker stays at c1 (never moves to c2 on cap)
    assert sast_scan.read_marker(repo)["sha"] == c1
    # Stale worktree was pruned
    assert "prunable" not in _git(repo, "worktree", "list", "--porcelain")
    assert c2 != c1


# ---------- 5. --wait-lock of 20 minutes does NOT eat the 780 s post-lock budget ----------

def test_wait_lock_20min_does_not_reduce_post_lock_780s_budget(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    script, _ = _fake_semgrep(tmp_path, results=[])
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(script))
    sast_scan.record(repo, full=True)
    capsys.readouterr()

    _commit(repo, "app.py", "print('v2')\n", "c2")
    clock = [1000.0]

    @contextlib.contextmanager
    def slow_lock(r, route, *, wait=False, deadline_s=None, holder="scan-sast"):
        assert wait is True
        assert route == "sast"
        # Simulate waiting 20 minutes (1200 s) for the overnight job to release the lock
        clock[0] += 1200.0
        yield tmp_path / "fake.lock"

    seen = {}
    orig_exec = sast_scan._execute_semgrep

    def spy_exec(cmd, wt, r, *, stop_deadline, cap_deadline, term_grace_s):
        seen["post_lock_now"] = clock[0]
        seen["stop_budget"] = stop_deadline - clock[0]
        seen["cap_budget"] = cap_deadline - clock[0]
        seen["term_grace_s"] = term_grace_s
        return 0, json.dumps({"version": "1.182.0", "results": [], "errors": []}), "", False, ""

    monkeypatch.setattr(sast_scan, "repo_lock", slow_lock)
    monkeypatch.setattr(sast_scan.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(sast_scan, "_execute_semgrep", spy_exec)
    del orig_exec

    sast_scan.record(repo, wait_lock=True, full=False)
    out = json.loads(capsys.readouterr().out.strip())
    assert out["status"] == "pass"
    assert seen["post_lock_now"] == 2200.0
    assert seen["cap_budget"] == pytest.approx(780.0, abs=0.1)
    assert seen["stop_budget"] == pytest.approx(720.0, abs=0.1)
    assert seen["term_grace_s"] == pytest.approx(30.0, abs=0.1)


# ---------- 6. Fail followed next week by clean ranged scan is STILL fail ----------

def test_fail_persists_across_clean_ranged_scan_until_full_scan_clears_it(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    secret_line = "SUPER_SECRET_RAW_CODE_LINE_NEVER_STORE"
    high_finding = _finding("python.sec.sqli", "app.py", "ERROR", line_text=secret_line)
    s_fail, _ = _fake_semgrep(tmp_path, results=[high_finding], name="sg_fail.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_fail))

    sast_scan.record(repo, full=True)
    out1 = json.loads(capsys.readouterr().out.strip())
    assert out1["status"] == "fail"
    # Verify open-findings file has NO code text
    open_raw = (ext.common_git_dir(repo) / sast_scan.OPEN_FILE).read_text()
    assert secret_line not in open_raw
    assert len(sast_scan.read_open_findings(repo)) == 1

    # Next week: new commit, ranged scan reports 0 new findings -> STILL fail
    c2 = _commit(repo, "other.py", "x = 1\n", "c2")
    health.collect(repo)
    capsys.readouterr()
    s_clean, _ = _fake_semgrep(tmp_path, results=[], name="sg_clean.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_clean))

    health.main(["scan-sast", "--repo", str(repo)])
    out2 = json.loads(capsys.readouterr().out.strip())
    assert out2["status"] == "fail"
    assert "0 new this week" in out2["detail"]
    assert sast_scan.read_marker(repo)["sha"] == c2
    assert _row(repo)["status"] == "fail"

    # Later FULL scan reports 0 findings -> clears open record to pass
    health.main(["scan-sast", "--repo", str(repo), "--full"])
    out3 = json.loads(capsys.readouterr().out.strip())
    assert out3["status"] == "pass"
    assert sast_scan.read_open_findings(repo) == []
    assert _row(repo)["status"] == "pass"


# ---------- 7. Full scan with 2 findings writes marker; next ranged scan -> warn with 2 open ----------

def test_full_scan_two_findings_writes_marker_and_next_ranged_warns_two_open(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    f1 = _finding("python.warn.rule1", "app.py", "WARNING", "line_one()")
    f2 = _finding("python.warn.rule2", "app.py", "WARNING", "line_two()")
    s_two, _ = _fake_semgrep(tmp_path, results=[f1, f2], name="sg_two.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_two))

    sast_scan.record(repo, full=True)
    out1 = json.loads(capsys.readouterr().out.strip())
    assert out1["status"] == "warn"
    assert sast_scan.read_marker(repo)["sha"] == c1
    assert len(sast_scan.read_open_findings(repo)) == 2

    # Next week ranged scan with 0 new findings -> warn with 2 open, 0 new this week
    c2 = _commit(repo, "more.py", "y = 2\n", "c2")
    s_none, _ = _fake_semgrep(tmp_path, results=[], name="sg_none.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_none))

    sast_scan.record(repo, full=False)
    out2 = json.loads(capsys.readouterr().out.strip())
    assert out2["status"] == "warn"
    assert "2 open finding(s)" in out2["detail"]
    assert "0 new this week" in out2["detail"]
    assert sast_scan.read_marker(repo)["sha"] == c2

    # Another ranged scan adds 1 new warning -> 3 open, 1 new this week
    _commit(repo, "more2.py", "z = 3\n", "c3")
    f3 = _finding("python.warn.rule3", "more2.py", "INFO", "line_three()")
    s_one, _ = _fake_semgrep(tmp_path, results=[f3], name="sg_one.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_one))

    sast_scan.record(repo, full=False)
    out3 = json.loads(capsys.readouterr().out.strip())
    assert out3["status"] == "warn"
    assert "3 open finding(s)" in out3["detail"]
    assert "1 new this week" in out3["detail"]


# ---------- 8. Semgrep 'git worktree add' error -> pending, marker unchanged ----------

def test_semgrep_git_worktree_add_error_records_pending_never_pass(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    s_ok, _ = _fake_semgrep(tmp_path, results=[])
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_ok))
    sast_scan.record(repo, full=True)
    capsys.readouterr()

    _commit(repo, "app.py", "print('v2')\n", "c2")
    s_wt_err, _ = _fake_semgrep(
        tmp_path, results=[], rc=0,
        stderr="fatal: git worktree add failed: already checked out",
        name="sg_wterr.py",
    )
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_wt_err))

    sast_scan.record(repo, full=False)
    out = json.loads(capsys.readouterr().out.strip())
    assert out["status"] == "pending"
    assert "git worktree add" in out["detail"]
    assert sast_scan.read_marker(repo)["sha"] == c1


# ---------- 9. Leftover baseline worktree is pruned before scan ----------

def test_leftover_baseline_worktree_is_pruned(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    s_ok, _ = _fake_semgrep(tmp_path, results=[])
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_ok))
    sast_scan.record(repo, full=True)
    capsys.readouterr()

    # Simulate a leftover semgrep baseline worktree whose directory vanished
    leftover = tmp_path / "semgrep-baseline-leftover"
    _git(repo, "worktree", "add", "--detach", str(leftover), c1)
    import shutil
    shutil.rmtree(leftover)
    assert "prunable" in _git(repo, "worktree", "list", "--porcelain")

    _commit(repo, "app.py", "print('v2')\n", "c2")
    sast_scan.record(repo, full=False)
    out = json.loads(capsys.readouterr().out.strip())
    assert out["status"] == "pass"
    assert "prunable" not in _git(repo, "worktree", "list", "--porcelain")


# ---------- 10. Weekly never creates worktree when missing ----------

def test_weekly_never_creates_missing_worktree(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    s_ok, _ = _fake_semgrep(tmp_path, results=[])
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_ok))
    # Write a valid marker + open record without creating wt-sast
    sast_scan.write_marker(repo, c1, "1.182.0", "p/default", date.today().isoformat())
    sast_scan.write_open_findings(repo, [])
    assert not ext.worktree_path(repo, "sast").exists()

    sast_scan.record(repo, full=False)
    out = json.loads(capsys.readouterr().out.strip())
    assert out["status"] == "pending"
    assert "worktree not ready" in out["detail"]
    assert not ext.worktree_path(repo, "sast").exists()


# ---------- 11. Regression: partial/timed-out scan (rc=0 + errors) is pending ----------

def test_timeout_or_error_in_errors_is_pending_and_preserves_state(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    f1 = _finding("python.sec.sqli", "app.py", "ERROR", "cur.execute(q)")
    s_fail, _ = _fake_semgrep(tmp_path, results=[f1], name="sg_seed.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_fail))
    sast_scan.record(repo, full=True)
    capsys.readouterr()
    assert len(sast_scan.read_open_findings(repo)) == 1

    _commit(repo, "app.py", "print('v2')\n", "c2")
    s_timeout, _ = _fake_semgrep(
        tmp_path, results=[], rc=0,
        errors=[{"level": "warn", "type": "Timeout", "path": "app.py"}],
        name="sg_timeout.py",
    )
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_timeout))

    # Full scan with Timeout -> pending, marker stays at c1, open findings preserved
    sast_scan.record(repo, full=True)
    out = json.loads(capsys.readouterr().out.strip())
    assert out["status"] == "pending"
    assert "Timeout" in out["detail"] and "app.py" in out["detail"]
    assert sast_scan.read_marker(repo)["sha"] == c1
    assert len(sast_scan.read_open_findings(repo)) == 1

    # Ranged scan with level=error -> pending, marker stays at c1
    s_err, _ = _fake_semgrep(
        tmp_path, results=[], rc=0,
        errors=[{"level": "error", "type": "SemgrepError", "message": "boom"}],
        name="sg_err.py",
    )
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_err))
    sast_scan.record(repo, full=False)
    out2 = json.loads(capsys.readouterr().out.strip())
    assert out2["status"] == "pending"
    assert "SemgrepError" in out2["detail"]
    assert sast_scan.read_marker(repo)["sha"] == c1
    assert len(sast_scan.read_open_findings(repo)) == 1

    # Benign info-level or warn-level per-file parser warnings do not block completion
    s_info, _ = _fake_semgrep(
        tmp_path, results=[], rc=0,
        errors=[
            {"level": "info", "type": "Note", "message": "informational"},
            {"level": "warn", "type": "Syntax error", "path": "scripts/x.sh"},
            {"level": "warn", "type": ["PartialParsing", []], "path": ".claude/settings.json"},
        ],
        name="sg_info.py",
    )
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_info))
    sast_scan.record(repo, full=False)
    out3 = json.loads(capsys.readouterr().out.strip())
    assert out3["status"] == "fail"


# ---------- 12. Regression: 'requires login' and identical lines do not collapse ----------

def test_requires_login_and_identical_lines_do_not_collapse(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    hits = [
        _finding("python.eval", "app.py", "ERROR", "requires login", line=1, col=1, fingerprint="requires login"),
        _finding("python.eval", "app.py", "ERROR", "requires login", line=2, col=1, fingerprint="requires login"),
        _finding("python.eval", "app.py", "ERROR", "requires login", line=3, col=1, fingerprint="requires login"),
    ]
    s1, _ = _fake_semgrep(tmp_path, results=hits, name="sg_nologin_1.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s1))
    sast_scan.record(repo, full=True)
    out1 = json.loads(capsys.readouterr().out.strip())
    assert out1["status"] == "fail" and out1["open"] == 3

    _commit(repo, "app.py", "eval(a)\neval(b)\neval(c)\neval(d)\n", "c2")
    hit_new = _finding("python.eval", "app.py", "ERROR", "requires login", line=4, col=1, fingerprint="requires login")
    s2, _ = _fake_semgrep(tmp_path, results=[hit_new], name="sg_nologin_2.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s2))
    sast_scan.record(repo, full=False)
    out2 = json.loads(capsys.readouterr().out.strip())
    assert out2["status"] == "fail" and out2["open"] == 4 and out2["new"] == 1
    assert "1 new this week" in out2["detail"]

    # With login: identical matched lines at different lines also stay distinct; no code text stored
    dup_line = "eval(SECRET_IDENTICAL_CALL)"
    dup_hits = [
        _finding("python.eval", "app.py", "WARNING", dup_line, line=10, col=1),
        _finding("python.eval", "app.py", "WARNING", dup_line, line=20, col=1),
    ]
    s3, _ = _fake_semgrep(tmp_path, results=dup_hits, name="sg_duplines.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s3))
    sast_scan.record(repo, full=True)
    out3 = json.loads(capsys.readouterr().out.strip())
    assert out3["status"] == "warn" and out3["open"] == 2
    open_raw = (ext.common_git_dir(repo) / sast_scan.OPEN_FILE).read_text()
    assert dup_line not in open_raw


# ---------- 13. Regression: corrupt/missing open-findings fails closed on ranged scan ----------

def test_corrupt_or_missing_open_findings_fails_closed_on_ranged_scan(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    f1 = _finding("python.sec.sqli", "app.py", "ERROR", "cur.execute(q)")
    s_fail, _ = _fake_semgrep(tmp_path, results=[f1], name="sg_open_seed.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_fail))
    sast_scan.record(repo, full=True)
    capsys.readouterr()

    c2 = _commit(repo, "other.py", "x = 1\n", "c2")
    s_clean, _ = _fake_semgrep(tmp_path, results=[], name="sg_open_clean.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_clean))

    # Truncated/corrupt open-findings file -> pending, file untouched, marker stays c1
    open_path = ext.common_git_dir(repo) / sast_scan.OPEN_FILE
    open_path.write_text("", encoding="utf-8")
    assert sast_scan.read_open_findings(repo) is None
    assert "open-findings" in (sast_scan.full_scan_due(repo) or "")
    sast_scan.record(repo, full=False)
    out_corrupt = json.loads(capsys.readouterr().out.strip())
    assert out_corrupt["status"] == "pending"
    assert "open-findings" in out_corrupt["detail"]
    assert open_path.read_text(encoding="utf-8") == ""
    assert sast_scan.read_marker(repo)["sha"] == c1

    # Missing open-findings file beside existing marker -> pending, file not created, marker stays c1
    open_path.unlink()
    sast_scan.record(repo, full=False)
    out_missing = json.loads(capsys.readouterr().out.strip())
    assert out_missing["status"] == "pending"
    assert not open_path.exists()
    assert sast_scan.read_marker(repo)["sha"] == c1

    # Full scan recovers and rebuilds open-findings file
    sast_scan.record(repo, full=True)
    out_full = json.loads(capsys.readouterr().out.strip())
    assert out_full["status"] == "pass"
    assert open_path.exists() and sast_scan.read_open_findings(repo) == []
    assert sast_scan.read_marker(repo)["sha"] == c2


# ---------- 14. Regression: 'git worktree add' in scanned source code does not fail scan ----------

def test_git_worktree_add_in_scanned_code_does_not_fail_scan(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    code_line = "os.system('git worktree add ' + branch)"
    hit = _finding("python.sec.cmd", "app.py", "ERROR", code_line, line=5, col=1)
    s_hit, _ = _fake_semgrep(tmp_path, results=[hit], rc=0, stderr="", name="sg_wt_in_code.py")
    monkeypatch.setenv("REPO_HEALTH_SEMGREP", str(s_hit))

    sast_scan.record(repo, full=True)
    out = json.loads(capsys.readouterr().out.strip())
    assert out["status"] == "fail"
    assert out["open"] == 1
    assert sast_scan.read_marker(repo)["sha"] == c1
    open_raw = (ext.common_git_dir(repo) / sast_scan.OPEN_FILE).read_text()
    assert "git worktree add" not in open_raw


# ---------- 15. Regression: wrapper exits on SIGTERM while child ignores SIGTERM ----------

def test_stop_process_group_kills_surviving_child_after_wrapper_exits(tmp_path):
    import os
    import signal

    child_pid_file = tmp_path / "child.pid"
    wrapper = tmp_path / "wrapper.py"
    wrapper.write_text(
        f"""#!{sys.executable}
import os, signal, subprocess, sys, time
child = subprocess.Popen(
    [sys.executable, "-c",
     "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
with open({str(child_pid_file)!r}, "w", encoding="utf-8") as fh:
    fh.write(str(child.pid))
signal.signal(signal.SIGTERM, lambda s, f: sys.exit(0))
time.sleep(60)
""",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    proc = subprocess.Popen(
        [str(wrapper)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, start_new_session=True,
    )
    deadline = time.monotonic() + 5.0
    while not child_pid_file.exists() or not child_pid_file.read_text().strip():
        assert time.monotonic() < deadline, "child did not write pid"
        time.sleep(0.02)
    child_pid = int(child_pid_file.read_text().strip())
    # Confirm child is alive before stop
    os.kill(child_pid, 0)
    try:
        t0 = time.monotonic()
        sast_scan._stop_process_group(proc, t0 + 3.0, term_grace_s=0.3)
        # Wait briefly for OS to reap the SIGKILLed orphan
        reap_deadline = time.monotonic() + 2.0
        alive = True
        while time.monotonic() < reap_deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.02)
        assert not alive, f"surviving child {child_pid} was not killed by SIGKILL"
    finally:
        try:
            os.kill(child_pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

