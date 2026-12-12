"""Tests for commit-keyed external result store, locks, worktrees, and CLI routes."""
import json
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import card as card_mod  # noqa: E402
import external_results as ext  # noqa: E402
import health  # noqa: E402


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _make_repo(tmp_path, name="repo"):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "app.py").write_text("print('hi')\n")
    (repo / "test_app.py").write_text("def test_ok(): assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    return repo


def _head(repo):
    return _git(repo, "rev-parse", "HEAD")


def _row(repo, cid):
    c = json.loads((repo / ".claude" / "health" / "scorecard.json").read_text())
    return next(x for x in c["checks"] if x["id"] == cid)


def _scanner(tmp_path, body, name="scanner.sh"):
    f = tmp_path / name
    f.write_text("#!/bin/sh\necho \"$@\" > \"$0.argv\"\n" + body)
    return f


# ---------- store read/write, mismatch, age, forged file, dirty tree ----------

def test_collect_fills_matching_record_and_marks_dirty_tree(tmp_path):
    repo = _make_repo(tmp_path)
    head = _head(repo)
    ext.write(repo, "test.suite", "pass", "12 passed", head, "cirun", 4.2, seed=101, randomly=True)
    ext.write(repo, "test.runtime", "pass", "4.2s", head, "cirun", 4.2)
    ext.write(repo, "sec.sast", "pass", "semgrep clean", head, "sast-scan", 9.1)

    health.collect(repo)
    assert _row(repo, "test.suite")["status"] == "pass"
    assert _row(repo, "test.runtime")["status"] == "pass"
    assert _row(repo, "sec.sast")["status"] == "pass"
    assert "uncommitted edits" not in _row(repo, "test.suite")["detail"]

    # Dirty working tree still uses HEAD record, with explicit caveat
    (repo / "app.py").write_text("print('edited')\n")
    health.collect(repo, fresh=True)
    row = _row(repo, "test.suite")
    assert row["status"] == "pass"
    assert "tested committed HEAD, not the uncommitted edits" in row["detail"]


def test_clean_tree_measured_row_is_not_overridden_by_external_store(tmp_path):
    repo = _make_repo(tmp_path)
    head = _head(repo)
    health.collect(repo)
    health.set_result(repo, "test.suite", "pass", "local clean-tree run")
    ext.write(repo, "test.suite", "fail", "stale remote fail", head, "cirun", 2.0)

    health.collect(repo)
    row = _row(repo, "test.suite")
    assert row["status"] == "pass"
    assert row["detail"] == "local clean-tree run"


def test_other_commit_leaves_row_pending_with_reason(tmp_path):
    repo = _make_repo(tmp_path)
    old_sha = _head(repo)
    ext.write(repo, "test.suite", "pass", "green on old", old_sha, "cirun", 3.0)
    (repo / "app.py").write_text("print('v2')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "second")

    rec, reason = ext.read(repo, "test.suite", _head(repo))
    assert rec is None
    assert "other commit" in reason
    assert old_sha[:8] in reason
    assert "1 commit(s) ahead" in reason

    health.collect(repo)
    row = _row(repo, "test.suite")
    assert row["status"] == "pending"
    assert "other commit" in row["detail"]


def test_nine_day_old_record_leaves_row_pending_with_too_old(tmp_path):
    repo = _make_repo(tmp_path)
    head = _head(repo)
    old_ts = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat(timespec="seconds")
    ext.write(repo, "sec.sast", "pass", "clean", head, "sast-scan", 5.0, ran_at=old_ts)

    rec, reason = ext.read(repo, "sec.sast", head)
    assert rec is None
    assert "too old" in reason

    health.collect(repo)
    row = _row(repo, "sec.sast")
    assert row["status"] == "pending"
    assert "too old" in row["detail"]


def test_forged_file_in_claude_health_is_ignored(tmp_path):
    repo = _make_repo(tmp_path)
    head = _head(repo)
    forged_dir = repo / ".claude" / "health" / "repo-health-external"
    forged_dir.mkdir(parents=True)
    forged = {
        "check_id": "test.suite", "status": "pass", "detail": "forged pass",
        "commit": head, "source": "cirun",
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seconds": 1.0, "seed": 1, "randomly": True,
    }
    (forged_dir / "test.suite.json").write_text(json.dumps(forged))
    (repo / ".claude" / "health" / "test.suite.json").write_text(json.dumps(forged))

    rec, reason = ext.read(repo, "test.suite", head)
    assert rec is None and reason == "no record"
    health.collect(repo)
    assert _row(repo, "test.suite")["status"] == "pending"


def test_nine_day_old_heartbeat_reports_overnight_did_not_run(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path)
    head = _head(repo)
    nine_days_ago = datetime.now(timezone.utc) - timedelta(days=9)
    hb = tmp_path / "last-run.json"
    hb.write_text(json.dumps({"ran_at": nine_days_ago.isoformat(timespec="seconds")}))
    monkeypatch.setenv("REPO_HEALTH_OVERNIGHT_HEARTBEAT", str(hb))

    ext.write(repo, "test.suite", "pass", "ok", head, "overnight", 12.0,
              ran_at=nine_days_ago.isoformat(timespec="seconds"))
    rec, reason = ext.read(repo, "test.suite", head)
    expected = f"overnight did not run since {nine_days_ago.date().isoformat()}"
    assert rec is None and reason == expected

    health.collect(repo)
    row = _row(repo, "test.suite")
    assert row["status"] == "pending"
    assert expected in row["detail"]


# ---------- parallel-safety rule ----------

def test_parallel_safety_same_seed_diff_seeds_na_and_red_run(tmp_path):
    # 1. Same seed -> pending
    r1 = _make_repo(tmp_path, "r1")
    h1 = _head(r1)
    ext.write(r1, "test.suite", "pass", "ok", h1, "cirun", 1.0, seed=42, randomly=True)
    ext.write(r1, "test.suite", "pass", "ok", h1, "cirun", 1.0, seed=42, randomly=True)
    st, det = ext.parallel_safety(r1)
    assert st == "pending" and "same seed" in det

    # 2. Different seeds -> pass
    ext.write(r1, "test.suite", "pass", "ok", h1, "cirun", 1.0, seed=99, randomly=True)
    st, det = ext.parallel_safety(r1)
    assert st == "pass" and "42" in det and "99" in det
    health.collect(r1)
    assert _row(r1, "test.parallel-safety")["status"] == "pass"

    # 3. Red run disagreeing with green -> warn naming both commits and seeds
    (r1 / "app.py").write_text("print('v2')\n")
    _git(r1, "add", "-A")
    _git(r1, "commit", "-qm", "c2")
    h2 = _head(r1)
    ext.write(r1, "test.suite", "fail", "1 failed", h2, "cirun", 1.0, seed=77, randomly=True)
    st, det = ext.parallel_safety(r1)
    assert st == "warn"
    assert h1[:8] in det and h2[:8] in det
    assert "99" in det and "77" in det

    # 4. No seed with randomly=False -> na 'pytest-randomly not installed'
    r2 = _make_repo(tmp_path, "r2")
    h_r2 = _head(r2)
    ext.write(r2, "test.suite", "pass", "ok", h_r2, "cirun", 1.0, seed=None, randomly=False)
    st, det = ext.parallel_safety(r2)
    assert st == "na" and det == "pytest-randomly not installed"

    # 5. No seed with randomly=True -> na 'seed not visible in the remote route'
    r3 = _make_repo(tmp_path, "r3")
    h_r3 = _head(r3)
    ext.write(r3, "test.suite", "pass", "ok", h_r3, "cirun", 1.0, seed=None, randomly=True)
    st, det = ext.parallel_safety(r3)
    assert st == "na" and det == "seed not visible in the remote route"


# ---------- repo_lock, linked worktree, and --wait-lock ----------

def test_repo_lock_routes_are_independent_and_shared_across_worktrees(tmp_path):
    repo = _make_repo(tmp_path, "main")
    wt = tmp_path / "linked-wt"
    _git(repo, "worktree", "add", "--detach", str(wt), _head(repo))

    assert ext.lock_path(repo, "suite") == ext.lock_path(wt, "suite")

    with ext.repo_lock(repo, "suite", holder="test-suite"):
        # Another route is NOT blocked
        with ext.repo_lock(repo, "sast", holder="test-sast"):
            pass
        # Same route from linked worktree IS blocked
        with pytest.raises(ext.LockBusyError, match="busy:"):
            with ext.repo_lock(wt, "suite", holder="wt-caller"):
                pass


def _hold_lock_bg(repo, route, *, release_after_s=None, deadline_s=1.5, holder="other"):
    """Acquire repo_lock in a background thread; return (thread, release_event)."""
    acquired = threading.Event()
    release = threading.Event()

    def _worker():
        with ext.repo_lock(repo, route, deadline_s=deadline_s, holder=holder):
            acquired.set()
            release.wait(timeout=release_after_s if release_after_s is not None else 5.0)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    assert acquired.wait(timeout=10.0), f"failed to acquire {route} lock in background"
    return t, release


def test_scan_secrets_and_scan_sast_wait_lock(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    scanner = _scanner(tmp_path, "exit 0\n")
    monkeypatch.setenv("REPO_HEALTH_GITLEAKS", f"sh {scanner}")
    health.collect(repo)
    capsys.readouterr()

    # Hold secrets lock with generous deadline, release after 0.3s in a background thread
    t1, rel1 = _hold_lock_bg(repo, "secrets", release_after_s=0.3, deadline_s=15.0, holder="other-secrets")
    try:
        health.main(["scan-secrets", "--repo", str(repo), "--wait-lock"])
    finally:
        rel1.set()
        t1.join(timeout=5.0)
    out = json.loads(capsys.readouterr().out.strip())
    assert out["status"] == "pass"
    assert _row(repo, "sec.secrets-history")["status"] == "pass"

    # Hold sast lock with 0.6s deadline and do NOT release early -> waits until deadline, reports busy
    t2, rel2 = _hold_lock_bg(repo, "sast", release_after_s=15.0, deadline_s=0.6, holder="other-sast")
    try:
        t0 = time.monotonic()
        health.main(["scan-sast", "--repo", str(repo), "--wait-lock"])
        elapsed = time.monotonic() - t0
    finally:
        rel2.set()
        t2.join(timeout=5.0)
    assert elapsed >= 0.3
    out_sast = json.loads(capsys.readouterr().out.strip())
    assert out_sast["status"] == "pending" and "busy: other-sast" in out_sast["detail"]


# ---------- publish(), card_lock, --only-if-older-than-days ----------

def test_publish_refuses_other_commit_and_accepts_matching_commit(tmp_path):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    (repo / "app.py").write_text("print('c2')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c2")
    c2 = _head(repo)
    health.collect(repo)  # card is at c2

    # Record for c1 must be refused on card for c2
    updated = ext.publish(repo, {
        "check_id": "test.suite", "status": "pass", "detail": "c1 green",
        "commit": c1, "source": "cirun", "seconds": 2.0,
    })
    assert updated is False
    assert _row(repo, "test.suite")["status"] == "pending"

    # Record for c2 succeeds
    updated = ext.publish(repo, {
        "check_id": "test.suite", "status": "pass", "detail": "c2 green",
        "commit": c2, "source": "cirun", "seconds": 2.5,
    })
    assert updated is True
    assert _row(repo, "test.suite")["status"] == "pass"


def test_collect_writes_under_card_lock_and_only_if_older_than_days_race(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path)
    lock_entered = []
    orig_lock = health.card_lock

    def tracked_lock(r):
        lock_entered.append(r)
        return orig_lock(r)

    monkeypatch.setattr(health, "card_lock", tracked_lock)
    health.collect(repo)
    assert lock_entered == [repo]

    # Set card date to 10 days ago, then simulate another process writing a fresh
    # card AFTER collect's initial check and BEFORE collect acquires card_lock.
    old_card = card_mod.load_card(repo)
    old_card["date"] = (date.today() - timedelta(days=10)).isoformat()
    card_mod.save_card(repo, old_card)

    def racy_lock(r):
        # Simulate another process writing a fresh card with a marker row right before lock
        fresh_card = card_mod.load_card(r)
        fresh_card["date"] = date.today().isoformat()
        fresh_card["race_marker"] = "kept"
        card_mod.save_card(r, fresh_card)
        return orig_lock(r)

    monkeypatch.setattr(health, "card_lock", racy_lock)
    res = health.collect(repo, only_if_older_than_days=5)
    assert res is False
    final_card = card_mod.load_card(repo)
    assert final_card.get("race_marker") == "kept"


# ---------- scan-secrets --commit ----------

def test_scan_secrets_commit_scans_card_commit_and_refuses_other_commit(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    health.collect(repo)  # card is at c1
    (repo / "app.py").write_text("print('c2')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c2")
    c2 = _head(repo)

    scanner = _scanner(tmp_path, "exit 0\n")
    monkeypatch.setenv("REPO_HEALTH_GITLEAKS", f"sh {scanner}")

    # Passing --commit c2 when card is at c1 refuses to write the row
    health.main(["scan-secrets", "--repo", str(repo), "--commit", c2])
    assert _row(repo, "sec.secrets-history")["status"] == "pending"

    # Passing --commit c1 (or defaulting to card's commit) scans ONLY to c1 and updates card
    health.main(["scan-secrets", "--repo", str(repo), "--commit", c1])
    argv = (tmp_path / "scanner.sh.argv").read_text()
    assert f"--log-opts {c1}" in argv
    assert _row(repo, "sec.secrets-history")["status"] == "pass"


# ---------- clean_head_worktree ----------

def test_clean_head_worktree_create_reuse_dirty_reset_and_remove_on_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("REPO_HEALTH_CACHE_DIR", str(tmp_path / "cache"))
    repo = _make_repo(tmp_path, "proj")
    c1 = _head(repo)
    (repo / "app.py").write_text("print('v2')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c2")
    c2 = _head(repo)

    # Refuses to create without create=True
    with pytest.raises(ext.WorktreeNotReadyError, match="worktree not ready"):
        with ext.clean_head_worktree(repo, "suite", commit=c1):
            pass

    # Creates and checks out the requested commit c1
    with ext.clean_head_worktree(repo, "suite", commit=c1, create=True) as wt:
        assert _head(wt) == c1
        assert (wt / "app.py").read_text() == "print('hi')\n"
        # Dirty the worktree (tracked edit + untracked file)
        (wt / "app.py").write_text("dirty\n")
        (wt / "junk.tmp").write_text("untracked\n")
        wt_saved = wt
    assert wt_saved.exists()  # persistent: never removed after success

    # Reuses the worktree and resets dirty state to c2
    with ext.clean_head_worktree(repo, "suite", commit=c2, create=False) as wt2:
        assert wt2 == wt_saved
        assert _head(wt2) == c2
        assert not (wt2 / "junk.tmp").exists()
        assert (wt2 / "app.py").read_text() == "print('v2')\n"

    # Corrupt the worktree so reset fails -> must remove worktree and raise WorktreeError
    (wt_saved / ".git").write_text("gitdir: /nonexistent/broken/path\n")
    with pytest.raises(ext.WorktreeError):
        with ext.clean_head_worktree(repo, "suite", commit=c2, create=False):
            pass
    assert not wt_saved.exists()


# ---------- stub subcommands ----------

def test_stub_subcommands_registered_and_raise(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    health.main(["suite-remote", "--repo", str(repo)])
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["status"] == "na"
    seen = []
    import sast_scan
    monkeypatch.setattr(sast_scan, "record", lambda r, _s, **kw: seen.append((r, kw)))
    health.main(["scan-sast", "--repo", str(repo), "--full"])
    assert len(seen) == 1 and seen[0][1]["full"] is True


# ---------- Post-halt regression tests (6 verified findings) ----------

def test_reg1_scan_secrets_refuses_unresolvable_card_commit(tmp_path, monkeypatch, capsys):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    health.collect(repo)
    card = card_mod.load_card(repo)
    card["commit"] = "deadbee"
    card_mod.save_card(repo, card)

    scanner = _scanner(tmp_path, "exit 0\n")
    monkeypatch.setenv("REPO_HEALTH_GITLEAKS", f"sh {scanner}")
    capsys.readouterr()

    # With explicit --commit
    health.main(["scan-secrets", "--repo", str(repo), "--commit", c1])
    out1 = json.loads(capsys.readouterr().out.strip())
    assert out1.get("card_updated") is False
    assert _row(repo, "sec.secrets-history")["status"] == "pending"

    # Without --commit (defaults to scanning HEAD)
    health.main(["scan-secrets", "--repo", str(repo)])
    out2 = json.loads(capsys.readouterr().out.strip())
    assert out2.get("card_updated") is False
    assert _row(repo, "sec.secrets-history")["status"] == "pending"


def test_reg2_store_filled_rows_not_carried_by_recorded_probes(tmp_path):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    ext.write(repo, "test.suite", "pass", "green 1", c1, "cirun", 1.0, seed=1, randomly=True)
    ext.write(repo, "test.suite", "pass", "green 2", c1, "cirun", 1.0, seed=2, randomly=True)
    ext.write(repo, "sec.sast", "pass", "clean", c1, "sast-scan", 1.0)
    health.collect(repo)
    assert _row(repo, "test.suite")["status"] == "pass"
    assert _row(repo, "test.parallel-safety")["status"] == "pass"

    # (b) & (d) Newer FAIL published for same commit updates both suite and parallel-safety
    ext.publish(repo, {
        "check_id": "test.suite", "status": "fail", "detail": "red run",
        "commit": c1, "source": "cirun", "seconds": 1.0, "seed": 3, "randomly": True,
    })
    health.collect(repo)
    assert _row(repo, "test.suite")["status"] == "fail"
    assert _row(repo, "test.parallel-safety")["status"] == "warn"

    # (c) 8-day expiry applies on next collect even when tree is unchanged
    old_ts = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat(timespec="seconds")
    ext.write(repo, "sec.sast", "pass", "old clean", c1, "sast-scan", 1.0, ran_at=old_ts)
    health.collect(repo)
    assert _row(repo, "sec.sast")["status"] == "pending"
    assert "too old" in _row(repo, "sec.sast")["detail"]

    # (a) Commit B with identical tree does NOT carry Commit A's store-filled row
    _git(repo, "commit", "--allow-empty", "-qm", "empty commit same tree")
    health.collect(repo)
    assert _row(repo, "test.suite")["status"] == "pending"
    assert "other commit" in _row(repo, "test.suite")["detail"]


def test_reg3_parallel_safety_ignores_unmerged_side_branch_records(tmp_path):
    repo = _make_repo(tmp_path)
    main_head = _head(repo)
    _git(repo, "checkout", "-qb", "side")
    (repo / "app.py").write_text("print('side')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "side commit")
    side_sha = _head(repo)
    _git(repo, "checkout", "-q", "-")
    assert _head(repo) == main_head

    ext.write(repo, "test.suite", "pass", "ok", side_sha, "cirun", 1.0, seed=1, randomly=True)
    ext.write(repo, "test.suite", "pass", "ok", side_sha, "cirun", 1.0, seed=2, randomly=True)
    st, _ = ext.parallel_safety(repo)
    assert st == "pending"
    health.collect(repo)
    assert _row(repo, "test.parallel-safety")["status"] == "pending"


def test_reg4_collect_does_not_overwrite_concurrent_publish_before_card_lock(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path)
    head = _head(repo)
    health.collect(repo)
    orig_lock = health.card_lock
    published = []

    def publish_right_before_lock(r):
        if not published:
            published.append(True)
            res = ext.publish(r, {
                "check_id": "test.suite", "status": "fail", "detail": "concurrent fail",
                "commit": head, "source": "cirun", "seconds": 1.0,
            })
            assert res is True
        return orig_lock(r)

    monkeypatch.setattr(health, "card_lock", publish_right_before_lock)
    health.collect(repo)
    assert _row(repo, "test.suite")["status"] == "fail"
    assert _row(repo, "test.suite")["detail"] == "concurrent fail"


def test_reg5_publish_without_scorecard_writes_store_and_leaves_no_empty_card(tmp_path):
    repo = _make_repo(tmp_path)
    head = _head(repo)
    card_path = repo / ".claude" / "health" / "scorecard.json"
    assert not card_path.exists()

    updated = ext.publish(repo, {
        "check_id": "test.suite", "status": "pass", "detail": "green before collect",
        "commit": head, "source": "cirun", "seconds": 2.0,
    })
    assert updated is False
    assert not card_path.exists()
    rec, reason = ext.read(repo, "test.suite", head)
    assert rec is not None and rec["status"] == "pass" and reason == ""
    with pytest.raises(SystemExit, match="no scorecard"):
        health.main(["fix-routes", "--repo", str(repo)])


def test_reg6_repo_lock_flock_empty_file_and_null_deadline_wait(tmp_path):
    repo = _make_repo(tmp_path)
    # (a) Pre-existing empty lock file (unheld) is acquired immediately
    lp = ext.lock_path(repo, "suite")
    lp.write_text("")
    with ext.repo_lock(repo, "suite", holder="fresh") as got:
        assert got == lp
        info = json.loads(lp.with_suffix(".meta.json").read_text())
        assert info["route"] == "suite" and info["holder"] == "fresh"

    # (b) Holder with deadline_s=None still causes --wait-lock to wait until release
    t, rel = _hold_lock_bg(repo, "sast", release_after_s=0.25, deadline_s=None, holder="scan-sast")
    try:
        t0 = time.monotonic()
        with ext.repo_lock(repo, "sast", wait=True, deadline_s=2.0, holder="waiter"):
            waited = time.monotonic() - t0
    finally:
        rel.set()
        t.join(timeout=2.0)
    assert waited >= 0.15


def test_reg7_collect_uses_single_head_for_card_stamp_and_store_reads(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path)
    c1 = _head(repo)
    ext.write(repo, "test.runtime", "pass", "1.2s on c1", c1, "cirun", 1.2)
    orig_lock = health.card_lock
    advanced = []

    def advance_head_before_lock(r):
        if not advanced:
            advanced.append(True)
            (r / "app.py").write_text("print('c2')\n")
            _git(r, "add", "-A")
            _git(r, "commit", "-qm", "c2")
            c2 = _head(r)
            ext.write(r, "test.suite", "pass", "green on c2", c2, "cirun", 1.0, seed=11, randomly=True)
            ext.write(r, "test.suite", "pass", "green on c2", c2, "cirun", 1.0, seed=22, randomly=True)
            ext.write(r, "sec.sast", "pass", "clean on c2", c2, "sast-scan", 2.0)
        return orig_lock(r)

    monkeypatch.setattr(health, "card_lock", advance_head_before_lock)
    health.collect(repo)
    card = card_mod.load_card(repo)
    assert card["commit"] == c1[:7]
    assert _row(repo, "test.runtime")["status"] == "pass"
    assert _row(repo, "test.suite")["status"] == "pending"
    assert _row(repo, "sec.sast")["status"] == "pending"
    assert _row(repo, "test.parallel-safety")["status"] == "pending"

