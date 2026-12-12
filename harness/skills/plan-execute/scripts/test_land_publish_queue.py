"""Unit, concurrency, and static-safety tests for the post-CI FIFO publish-window queue."""
from __future__ import annotations
import ast, importlib.util, json, os, shutil, socket, subprocess, sys, time, uuid  # noqa: E401 — compact test module
from pathlib import Path
from typing import Any
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
QUALITY_DIR = SCRIPTS_DIR / "quality"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import _merge_publish_queue as mpq  # noqa: E402
import land_publish_queue as lpq  # noqa: E402

class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t, self.sleeps, self.on_sleep = start, [], None
    def now(self) -> float: return self.t
    def sleep(self, dt: float) -> None:
        self.sleeps.append(dt)
        self.t += dt
        if self.on_sleep is not None:
            self.on_sleep(self.t)

def _plant_ticket(qdir: Path, ticket_id: str, **overrides: Any) -> Path:
    qdir.mkdir(parents=True, exist_ok=True)
    rec: dict[str, Any] = {
        "ticket_id": ticket_id, "plan_slug": "other-plan", "host": socket.gethostname(),
        "machine_id": mpq._machine_id(), "pid": os.getpid(), "pid_start": mpq._pid_start(os.getpid()),
        "enqueued_at_ns": 1_000_000_000_000, "wait_expires_at": 1060.0,
        "acquired_at": 1000.0, "expires_at": 1240.0, "ttl_s": 240.0, "max_hold_s": 300.0,
    }
    rec.update(overrides)
    p = qdir / f"{ticket_id}{mpq.TICKET_SUFFIX}"
    p.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    return p

def _plant_stale_batch(qdir: Path, prefix: str, count: int, pid_base: int) -> None:
    for i in range(count):
        _plant_ticket(qdir, f"{prefix}-{i}", pid=pid_base + i, pid_start="Mon Jan  1 00:00:00 2020 UTC",
                      acquired_at=1000.0 if i == 0 else None, expires_at=1240.0 if i == 0 else None,
                      wait_expires_at=1240.0, enqueued_at_ns=1_000_000_000_000 + i)

@pytest.fixture(autouse=True)
def _isolated_hold_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    hdir = tmp_path / "land-holds"
    monkeypatch.setenv("LAND_HOLD_DIR", str(hdir))
    monkeypatch.delenv("PLAN_EXECUTE_PUBLISH_QUEUE", raising=False)
    return hdir

def test_engine_stdlib_only_and_loc_budgets() -> None:
    engine_src = (SCRIPTS_DIR / "_merge_publish_queue.py").read_text(encoding="utf-8")
    adapter_src = (Path(__file__).resolve().parent / "land_publish_queue.py").read_text(encoding="utf-8")
    assert len(engine_src.splitlines()) <= 300 and len(adapter_src.splitlines()) <= 120
    imported: set[str] = set()
    for node in ast.walk(ast.parse(engine_src)):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= sys.stdlib_module_names and "skills" not in imported

def test_repo_key_canonicalization_mode_and_ticket_schema(tmp_path: Path) -> None:
    assert mpq.canonical_repo_key("Example/Example-Repo") == "example__example-repo"
    assert mpq.canonical_repo_key("example/example-repo") == "example__example-repo"
    assert mpq.canonical_repo_key("Org/My Repo!@") == "org__my_repo_"
    for bad in ("", "   ", "../evil", "owner/..", "owner/."):
        with pytest.raises(ValueError):
            mpq.canonical_repo_key(bad)
    with mpq.publish_slot("Example/Demo", plan_slug="plan-a") as slot:
        assert slot.queue_dir is not None and slot.ticket_path is not None
        assert (slot.queue_dir.stat().st_mode & 0o777) == 0o700
        data = json.loads(slot.ticket_path.read_text(encoding="utf-8"))
        assert set(data) == {"ticket_id", "plan_slug", "host", "machine_id", "pid", "pid_start",
                             "enqueued_at_ns", "wait_expires_at", "acquired_at", "expires_at", "ttl_s", "max_hold_s"}
        assert data["plan_slug"] == "plan-a" and data["acquired_at"] is not None and data["expires_at"] is not None
    assert not slot.ticket_path.exists()
    real_dir, sym_dir = tmp_path / "real", tmp_path / "sym-queue"
    real_dir.mkdir()
    sym_dir.symlink_to(real_dir)
    with pytest.raises(ValueError):
        mpq.acquire_slot("demo/repo", queue_dir=sym_dir)

def _wait_for_count(qdir: Path, count: int, timeout: float = 10.0) -> list[Path]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        files = sorted(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) if qdir.is_dir() else []
        if len(files) >= count:
            return files
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {count} tickets in {qdir}")

def test_three_contender_multiprocess_fifo_order(tmp_path: Path) -> None:
    qdir, log_file, release_c1 = tmp_path / "fifo-queue", tmp_path / "events.log", tmp_path / "release-c1"
    worker = (
        f"import os, sys, time; sys.path.insert(0, {str(SCRIPTS_DIR)!r}); import _merge_publish_queue as mpq\n"
        "name, qdir, logp, gate = sys.argv[1:5]\n"
        "with mpq.publish_slot('org/repo', plan_slug=name, queue_dir=qdir, poll_s=0.03):\n"
        "    with open(logp, 'a') as f: f.write(f'enter:{name}\\n')\n"
        "    if gate != '-':\n"
        "        while not os.path.exists(gate): time.sleep(0.02)\n"
        "    else: time.sleep(0.05)\n"
        "    with open(logp, 'a') as f: f.write(f'exit:{name}\\n')\n"
    )
    procs = [subprocess.Popen([sys.executable, "-c", worker, "c1", str(qdir), str(log_file), str(release_c1)])]
    try:
        _wait_for_count(qdir, 1)
        procs.append(subprocess.Popen([sys.executable, "-c", worker, "c2", str(qdir), str(log_file), "-"]))
        _wait_for_count(qdir, 2)
        procs.append(subprocess.Popen([sys.executable, "-c", worker, "c3", str(qdir), str(log_file), "-"]))
        recs = sorted((json.loads(p.read_text()) for p in _wait_for_count(qdir, 3)), key=lambda r: r["enqueued_at_ns"])
        assert [r["plan_slug"] for r in recs] == ["c1", "c2", "c3"]
        assert recs[0]["acquired_at"] is not None and recs[1]["acquired_at"] is None and recs[1]["expires_at"] is None and recs[2]["acquired_at"] is None and recs[2]["expires_at"] is None
        release_c1.write_text("go", encoding="utf-8")
        for p in procs:
            assert p.wait(timeout=15) == 0
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
    assert log_file.read_text(encoding="utf-8").splitlines() == ["enter:c1", "exit:c1", "enter:c2", "exit:c2", "enter:c3", "exit:c3"]
    assert list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) == []

def test_waiter_never_starved_by_holders_ttl_and_renew_hard_cap() -> None:
    clock, (_, qdir), snaps = FakeClock(1000.0), mpq.queue_dir_for("org/repo"), []
    _plant_ticket(qdir, "holder-1", plan_slug="holder", acquired_at=1000.0, expires_at=1240.0, wait_expires_at=1030.0)
    clock.t = 1005.0
    clock.on_sleep = lambda _t: snaps.extend(
        d for p in qdir.glob(f"*{mpq.TICKET_SUFFIX}") if (d := json.loads(p.read_text(encoding="utf-8")))["plan_slug"] == "waiter")
    slot = mpq.acquire_slot("org/repo", plan_slug="waiter", ttl_s=240.0, max_hold_s=300.0, poll_s=10.0, now_fn=clock.now, sleep_fn=clock.sleep)
    try:
        assert len(snaps) >= 20 and all(s["acquired_at"] is None and s["expires_at"] is None for s in snaps)
        assert snaps[-1]["wait_expires_at"] > snaps[0]["wait_expires_at"]
        assert slot.acquired_at == pytest.approx(1245.0) and slot.expires_at == pytest.approx(1485.0)
        clock.t = 1400.0
        assert mpq.renew_slot(slot, now_fn=clock.now) is True and slot.expires_at == pytest.approx(1545.0)
        clock.t = 1546.0
        assert mpq.renew_slot(slot, now_fn=clock.now) is False
    finally:
        mpq.release_slot(slot)

def test_dead_pid_and_reused_pid_reclaimed(capsys: pytest.CaptureFixture[str]) -> None:
    _, qdir = mpq.queue_dir_for("org/reclaim")
    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_proc.wait(timeout=5)
    dead_file = _plant_ticket(qdir, "dead-1", pid=dead_proc.pid, acquired_at=1000.0, expires_at=1240.0)
    reused_file = _plant_ticket(qdir, "reused-1", pid=os.getpid(), pid_start="Mon Jan  1 00:00:00 2020 UTC",
                                acquired_at=1000.0, expires_at=1240.0, enqueued_at_ns=1_000_000_000_001)
    clock = FakeClock(1010.0)
    with mpq.publish_slot("org/reclaim", plan_slug="fresh", now_fn=clock.now, sleep_fn=clock.sleep) as slot:
        assert slot.waited_s == 0.0 and not dead_file.exists() and not reused_file.exists()
    err = capsys.readouterr().err
    assert "dead-pid" in err and "reused-pid" in err

def test_eperm_treated_as_alive_and_foreign_machine_skips_os_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    _, qdir = mpq.queue_dir_for("org/eperm")
    _plant_ticket(qdir, "other-user", pid=999999, pid_start=None, acquired_at=1000.0, expires_at=1240.0)
    monkeypatch.setattr(mpq.os, "kill", lambda _p, _s: (_ for _ in ()).throw(PermissionError("Operation not permitted")))
    clock = FakeClock(1010.0)
    assert mpq.active_head_ticket("org/eperm", now_fn=clock.now) is not None
    with pytest.raises(mpq.PublishQueueTimeout):
        mpq.acquire_slot("org/eperm", plan_slug="me", poll_s=5.0, deadline=1020.0, now_fn=clock.now, sleep_fn=clock.sleep)
    monkeypatch.setattr(mpq.os, "kill", lambda _p, _s: (_ for _ in ()).throw(OSError(12, "ENOMEM")))
    assert mpq.active_head_ticket("org/eperm", now_fn=clock.now) is not None
    monkeypatch.setattr(mpq.os, "kill", lambda _p, _s: (_ for _ in ()).throw(OverflowError("big")))
    assert mpq._dead_reason({"machine_id": mpq._machine_id(), "pid": 10**20}) == "invalid-pid"
    _, fqdir = mpq.queue_dir_for("org/foreign")
    _plant_ticket(fqdir, "foreign-mid", machine_id=uuid.getnode() ^ 0xFF, pid=999999, acquired_at=1000.0, expires_at=1020.0)
    _plant_ticket(fqdir, "foreign-host", machine_id=None, host="other-mac.local", pid=999998,
                  acquired_at=None, expires_at=None, wait_expires_at=1020.0, enqueued_at_ns=1_000_000_000_001)
    monkeypatch.setattr(mpq.os, "kill", lambda pid, _sig: pytest.fail(f"os.kill must never run on foreign ticket (pid={pid})"))
    fclock = FakeClock(1010.0)
    with mpq.publish_slot("org/foreign", plan_slug="local", poll_s=5.0, deadline=1050.0, now_fn=fclock.now, sleep_fn=fclock.sleep) as slot:
        assert slot.acquired_at == pytest.approx(1020.0) and slot.waited_s == pytest.approx(10.0)

def test_corrupt_json_malformed_and_skewed_ttl_reclamation(capsys: pytest.CaptureFixture[str]) -> None:
    _, qdir = mpq.queue_dir_for("org/corrupt")
    qdir.mkdir(parents=True, exist_ok=True)
    bad_json, malformed = qdir / f"bad-json{mpq.TICKET_SUFFIX}", qdir / f"malformed{mpq.TICKET_SUFFIX}"
    bad_json.write_text("{not valid json", encoding="utf-8")
    malformed.write_text(json.dumps({"ticket_id": "wrong-id", "enqueued_at_ns": "nope"}), encoding="utf-8")
    skew_old = _plant_ticket(qdir, "skew-old", acquired_at=1000.0, expires_at=9e12, max_hold_s=99999.0)
    clock = FakeClock(1350.0)
    with mpq.publish_slot("org/corrupt", plan_slug="clean", now_fn=clock.now, sleep_fn=clock.sleep) as slot:
        assert slot.waited_s == 0.0 and not bad_json.exists() and not malformed.exists() and not skew_old.exists()
    assert "reclaiming" in capsys.readouterr().err
    skew_fut = _plant_ticket(qdir, "skew-fut", acquired_at=9e12, expires_at=9e12 + 240.0, max_hold_s=99999.0)
    fclock = FakeClock(2000.0)
    with mpq.publish_slot("org/corrupt", plan_slug="after-clamp", poll_s=100.0, deadline=2500.0, now_fn=fclock.now, sleep_fn=fclock.sleep) as slot:
        assert slot.acquired_at == pytest.approx(2300.0) and not skew_fut.exists()

def test_self_token_passthrough_and_active_head_ticket() -> None:
    clock = FakeClock(1000.0)
    with mpq.publish_slot("org/self", plan_slug="plan-1", now_fn=clock.now, sleep_fn=clock.sleep) as outer:
        seen = mpq.active_head_ticket("org/self", own_ticket=None, now_fn=clock.now)
        assert seen is not None and seen["ticket_id"] == outer.ticket_id and seen["plan"] == "plan-1" and seen["reason"] == "publish-queue" and "T" in seen["expires_at_iso"]
        assert mpq.active_head_ticket("org/self", own_ticket=outer.ticket_id, now_fn=clock.now) is None
        with mpq.publish_slot("org/self", plan_slug="plan-1", own_ticket=outer.ticket_id, now_fn=clock.now, sleep_fn=clock.sleep) as inner:
            assert inner.passed_through is True and inner.owns_ticket is False and inner.waited_s == 0.0 and inner.ticket_id == outer.ticket_id
        assert outer.ticket_path is not None and outer.ticket_path.exists()
    assert mpq.active_head_ticket("org/self", now_fn=clock.now) is None

def test_deadline_timeout_exception_and_opt_out_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    _, qdir = mpq.queue_dir_for("org/timeout")
    holder, clock = _plant_ticket(qdir, "holder-1", acquired_at=1000.0, expires_at=1240.0), FakeClock(1000.0)
    with pytest.raises(mpq.PublishQueueTimeout):
        mpq.acquire_slot("org/timeout", plan_slug="waiter", poll_s=5.0, deadline=1015.0, now_fn=clock.now, sleep_fn=clock.sleep)
    assert list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) == [holder]
    with pytest.raises(KeyboardInterrupt):
        mpq.acquire_slot("org/timeout", plan_slug="interrupted", poll_s=5.0, now_fn=clock.now, sleep_fn=lambda _dt: (_ for _ in ()).throw(KeyboardInterrupt("ctrl-c")))
    assert list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) == [holder]
    holder.unlink()
    with pytest.raises(RuntimeError, match="boom"):
        with mpq.publish_slot("org/timeout", plan_slug="boom", now_fn=clock.now, sleep_fn=clock.sleep) as s:
            assert s.ticket_path is not None and s.ticket_path.exists()
            raise RuntimeError("boom")
    assert list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) == []
    _plant_ticket(qdir, "still-there", acquired_at=1000.0, expires_at=1240.0)
    monkeypatch.setenv("PLAN_EXECUTE_PUBLISH_QUEUE", "0")
    assert mpq.active_head_ticket("org/timeout", now_fn=clock.now) is None
    with mpq.publish_slot("org/timeout", plan_slug="opted-out", now_fn=clock.now, sleep_fn=clock.sleep) as off:
        assert off.disabled is True and off.owns_ticket is False

def test_adapter_canonical_key_git_common_dir_and_ndjson(tmp_path: Path) -> None:
    k1, d1 = lpq.resolve_queue_target(remote_url="git@github.com:Example/Demo-Repo.git")
    k2, d2 = lpq.resolve_queue_target(github_repo="example/demo-repo")
    assert k1 == k2 == "example__demo-repo" and d1 is None and d2 is None
    repo, wt = tmp_path / "local-repo", tmp_path / "local-wt"
    repo.mkdir()
    for cmd in (["git", "-C", str(repo), "init", "-b", "main"], ["git", "-C", str(repo), "config", "user.email", "t@example.com"],
                ["git", "-C", str(repo), "config", "user.name", "Test"], ["git", "-C", str(repo), "commit", "--allow-empty", "-m", "init"],
                ["git", "-C", str(repo), "worktree", "add", "-b", "feat", str(wt)]):
        assert subprocess.run(cmd, capture_output=True, text=True, check=False).returncode == 0
    (lk1, lq1), (lk2, lq2) = lpq.resolve_queue_target(repo), lpq.resolve_queue_target(wt)
    assert lk1 == lk2 and lq1 == lq2 and lq1 is not None
    plan_dir, clock = tmp_path / "plan-x", FakeClock(5000.0)
    plan_dir.mkdir()
    with lpq.publish_slot(plan_dir, repo, now_fn=clock.now, sleep_fn=clock.sleep) as slot:
        assert lpq.active_head_ticket(wt, own_ticket=None, now_fn=clock.now) is not None
        assert lpq.active_head_ticket(wt, own_ticket=slot.ticket_id, now_fn=clock.now) is None
        clock.t += 4.5
    _plant_ticket(lq1, "blocker", acquired_at=5000.0, expires_at=5240.0)
    with pytest.raises(lpq.PublishQueueTimeout):
        with lpq.publish_slot(plan_dir, wt, poll_s=2.0, deadline=5010.0, now_fn=clock.now, sleep_fn=clock.sleep):
            pass
    with pytest.raises(lpq.PublishQueueCancelled):
        with lpq.publish_slot(plan_dir, wt, poll_s=2.0, deadline=5050.0, now_fn=clock.now, sleep_fn=clock.sleep, cancel_fn=lambda _tl: True):
            pass
    rows = [json.loads(line) for line in (plan_dir / "run.ndjson").read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows] == ["publish_attempt_start", "land_publish_queue", "land_publish_queue", "publish_attempt_start", "land_publish_queue", "publish_attempt_start", "land_publish_queue"]
    assert rows[0]["attempt_id"] == rows[1]["attempt_id"] == rows[2]["attempt_id"]
    assert rows[1]["phase"] == "acquired" and rows[2]["phase"] == "released" and rows[2]["publish_outcome"] == "acquired" and rows[2]["held_s"] == pytest.approx(4.5)
    assert rows[3]["attempt_id"] == rows[4]["attempt_id"] and rows[4]["phase"] == "timeout" and rows[4]["publish_outcome"] == "timeout"
    assert rows[5]["attempt_id"] == rows[6]["attempt_id"] and rows[6]["phase"] == "cancelled" and rows[6]["publish_outcome"] == "doomed"
    assert len({rows[0]["attempt_id"], rows[3]["attempt_id"], rows[5]["attempt_id"]}) == 3

def test_malformed_ticket_is_removed_and_next_waiter_acquires(capsys: pytest.CaptureFixture[str]) -> None:
    _, qdir = mpq.queue_dir_for("org/malformed-r2")
    qdir.mkdir(parents=True, exist_ok=True)
    base = {"ticket_id": "t", "plan_slug": "p", "pid": os.getpid(), "machine_id": mpq._machine_id(), "host": socket.gethostname(),
            "enqueued_at_ns": 1_000_000_000_000, "wait_expires_at": 1060.0, "acquired_at": 1000.0, "expires_at": 1240.0}
    cases = [
        ("no-acq", {k: v for k, v in base.items() if k != "acquired_at"} | {"ticket_id": "no-acq"}),
        ("no-slug", {k: v for k, v in base.items() if k != "plan_slug"} | {"ticket_id": "no-slug"}),
        ("bad-slug", {**base, "ticket_id": "bad-slug", "plan_slug": 123}),
        ("huge-ts", {**base, "ticket_id": "huge-ts", "acquired_at": 10**400, "expires_at": 10**400}),
        ("huge-ns", {**base, "ticket_id": "huge-ns", "enqueued_at_ns": 10**400}),
        ("no-pid-owner", {k: v for k, v in base.items() if k not in ("pid", "machine_id", "host")} | {"ticket_id": "no-pid-owner"}),
        ("bool-pid", {**base, "ticket_id": "bool-pid", "pid": True}),
        ("no-owner", {**base, "ticket_id": "no-owner", "machine_id": None, "host": "  "}),
    ]
    files = []
    for tid, payload in cases:
        p = qdir / f"{tid}{mpq.TICKET_SUFFIX}"
        p.write_text(json.dumps(payload), encoding="utf-8")
        files.append(p)
    deep = qdir / f"deep-json{mpq.TICKET_SUFFIX}"
    deep.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    files.append(deep)
    clock = FakeClock(1010.0)
    with mpq.publish_slot("org/malformed-r2", plan_slug="next-waiter", now_fn=clock.now, sleep_fn=clock.sleep) as slot:
        assert slot.waited_s == 0.0 and all(not f.exists() for f in files)
    assert "reclaiming" in capsys.readouterr().err

def test_transient_oserror_does_not_unlink_live_holder_or_steal_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    _, qdir = mpq.queue_dir_for("org/oserror-r2")
    holder, orig_read, orig_iterdir, clock = _plant_ticket(qdir, "holder-live", acquired_at=1000.0, expires_at=1240.0), Path.read_text, Path.iterdir, FakeClock(1010.0)
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError("transient EACCES")) if self.name == holder.name else orig_read(self, *a, **k))
    with pytest.raises(PermissionError, match="transient EACCES"):
        mpq.acquire_slot("org/oserror-r2", plan_slug="intruder", now_fn=clock.now, sleep_fn=clock.sleep)
    assert holder.exists()
    monkeypatch.setattr(Path, "read_text", orig_read)
    monkeypatch.setattr(Path, "iterdir", lambda self: (_ for _ in ()).throw(OSError("EMFILE too many open files")) if self.resolve() == qdir.resolve() else orig_iterdir(self))
    with pytest.raises(OSError, match="EMFILE"):
        mpq.acquire_slot("org/oserror-r2", plan_slug="intruder2", now_fn=clock.now, sleep_fn=clock.sleep)
    assert holder.exists()

def test_heterogeneous_poll_s_slow_waiter_keeps_fifo_slot() -> None:
    _, qdir = mpq.queue_dir_for("org/hetero-poll")
    _plant_ticket(qdir, "holder-1", plan_slug="holder", acquired_at=1000.0, expires_at=1240.0, enqueued_at_ns=1_000_000_000_000)
    clock, fast_scans = FakeClock(1005.0), {"n": 0}
    def _on_sleep(t: float) -> None:
        _plant_ticket(qdir, "fast-waiter", plan_slug="fast", acquired_at=None, expires_at=None, wait_expires_at=t + 30.0, enqueued_at_ns=2_000_000_000_000)
        for probe_t in (t - 80.0, t - 40.0, t - 2.0):
            if probe_t > 1005.0:
                with mpq.repo_lock(qdir) as root:
                    assert any(r["plan_slug"] == "slow-150" for r in mpq._scan(root, probe_t, mutate=True))
                fast_scans["n"] += 1
    clock.on_sleep = _on_sleep
    with mpq.publish_slot("org/hetero-poll", plan_slug="slow-150", poll_s=150.0, deadline=1500.0, now_fn=clock.now, sleep_fn=clock.sleep) as slot:
        assert fast_scans["n"] >= 3 and all(dt <= 100.0 for dt in clock.sleeps) and slot.acquired_at == pytest.approx(1305.0)
        assert (qdir / f"fast-waiter{mpq.TICKET_SUFFIX}").exists()

def test_duplicate_explicit_ticket_id_rejected_without_stealing_slot() -> None:
    clock = FakeClock(1000.0)
    with mpq.publish_slot("org/dup-tid", plan_slug="owner", ticket_id="fixed-1", now_fn=clock.now, sleep_fn=clock.sleep) as holder:
        assert holder.ticket_path is not None and holder.ticket_path.exists()
        with pytest.raises(ValueError, match="ticket_id already active"):
            mpq.acquire_slot("org/dup-tid", plan_slug="thief", ticket_id="fixed-1", now_fn=clock.now, sleep_fn=clock.sleep)
        assert holder.ticket_path.exists() and json.loads(holder.ticket_path.read_text(encoding="utf-8"))["plan_slug"] == "owner"
        with mpq.publish_slot("org/dup-tid", plan_slug="owner", own_ticket="fixed-1", now_fn=clock.now, sleep_fn=clock.sleep) as passed:
            assert passed.passed_through is True and passed.owns_ticket is False

def test_active_head_ticket_clamps_skewed_timestamp_and_readonly_fallback(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _, qdir = mpq.queue_dir_for("org/head-skew")
    skew, clock = _plant_ticket(qdir, "skew-head", acquired_at=9e12, expires_at=9e12 + 240.0, max_hold_s=99999.0), FakeClock(2000.0)
    h1 = mpq.active_head_ticket("org/head-skew", now_fn=clock.now)
    assert h1 is not None and h1["acquired_at"] == pytest.approx(2000.0) and h1["expires_at"] == pytest.approx(2300.0)
    clock.t = 2150.0
    h2 = mpq.active_head_ticket("org/head-skew", now_fn=clock.now)
    assert h2 is not None and h2["expires_at"] == pytest.approx(2300.0)
    clock.t = 2301.0
    assert mpq.active_head_ticket("org/head-skew", now_fn=clock.now) is None and not skew.exists()
    corrupt = qdir / f"bad{mpq.TICKET_SUFFIX}"
    corrupt.write_text("{bad", encoding="utf-8")
    _plant_ticket(qdir, "live-ro", acquired_at=2300.0, expires_at=2540.0)
    capsys.readouterr()
    monkeypatch.setattr(mpq, "repo_lock", lambda _qdir: (_ for _ in ()).throw(PermissionError("read-only dir")))
    h3 = mpq.active_head_ticket("org/head-skew", now_fn=clock.now)
    assert h3 is not None and h3["ticket_id"] == "live-ro" and corrupt.exists()
    err = capsys.readouterr().err
    assert "ignoring" in err and "reclaiming" not in err

def test_acquired_event_failure_releases_slot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, qdir = mpq.queue_dir_for("org/log-leak")
    with pytest.raises(OSError):
        with lpq.publish_slot(tmp_path / "missing-plan-dir", github_repo="org/log-leak"):
            pass
    assert list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) == []
    plan_dir, orig_log = tmp_path / "real-plan-dir", lpq.rsi.log_event
    plan_dir.mkdir()
    def _boom_on_acquired(pdir: Any, ev_type: str, **kwargs: Any) -> None:
        if ev_type == "land_publish_queue" and kwargs.get("phase") == "acquired":
            assert list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) != []
            raise OSError("ndjson disk full")
        orig_log(pdir, ev_type, **kwargs)
    monkeypatch.setattr(lpq.rsi, "log_event", _boom_on_acquired)
    with pytest.raises(OSError, match="ndjson disk full"):
        with lpq.publish_slot(plan_dir, github_repo="org/log-leak"):
            pass
    assert list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) == []
    monkeypatch.setattr(lpq.rsi, "log_event", orig_log)
    with lpq.publish_slot(plan_dir, github_repo="org/log-leak") as next_slot:
        assert next_slot.owns_ticket is True and next_slot.waited_s == 0.0

def test_renew_rejects_expired_head_before_hard_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock(1000.0)
    slot = mpq.acquire_slot("org/renew-r2", plan_slug="p1", ttl_s=60.0, max_hold_s=300.0, now_fn=clock.now, sleep_fn=clock.sleep)
    try:
        clock.t = 1050.0
        assert mpq.renew_slot(slot, now_fn=clock.now) is True and slot.expires_at == pytest.approx(1110.0) and slot.ticket_path is not None
        before, orig_read = slot.ticket_path.read_text(encoding="utf-8"), mpq._read_ticket
        clock.t = 1109.0  # live before read, expires while reading ticket under repo_lock
        def _slow_read(root: Path, entry: Path, mutate: bool) -> Any:
            res = orig_read(root, entry, mutate)
            clock.t = 1111.0
            return res
        monkeypatch.setattr(mpq, "_read_ticket", _slow_read)
        assert mpq.renew_slot(slot, now_fn=clock.now) is False and slot.ticket_path.read_text(encoding="utf-8") == before
        monkeypatch.setattr(mpq, "_read_ticket", orig_read)
        clock.t = 1115.0
        assert mpq.renew_slot(slot, now_fn=clock.now) is False and slot.ticket_path.read_text(encoding="utf-8") == before
    finally:
        mpq.release_slot(slot)
    assert mpq.renew_slot(slot, now_fn=clock.now) is False

def test_passthrough_renew_rejects_expired_or_replaced_ticket() -> None:
    clock = FakeClock(2000.0)
    outer = mpq.acquire_slot("org/renew-pt", plan_slug="outer", ticket_id="pt-shared", ttl_s=60.0, max_hold_s=300.0, now_fn=clock.now, sleep_fn=clock.sleep)
    inner = mpq.acquire_slot("org/renew-pt", plan_slug="inner", own_ticket=outer.ticket_id, now_fn=clock.now, sleep_fn=clock.sleep)
    assert inner.passed_through is True and inner.owns_ticket is False and outer.ticket_path is not None
    raw_outer = outer.ticket_path.read_text(encoding="utf-8")
    clock.t = 2030.0
    assert mpq.renew_slot(inner, now_fn=clock.now) is True and outer.ticket_path.read_text(encoding="utf-8") == raw_outer
    clock.t = 2070.0
    assert mpq.renew_slot(inner, now_fn=clock.now) is False
    clock.t = 2030.0
    outer.ticket_path.write_text(json.dumps({**json.loads(raw_outer), "acquired_at": None}), encoding="utf-8")
    assert mpq.renew_slot(inner, now_fn=clock.now) is False
    clock.t = 2070.0
    repl = mpq.acquire_slot("org/renew-pt", plan_slug="repl", ticket_id="pt-shared", ttl_s=60.0, max_hold_s=300.0, now_fn=clock.now, sleep_fn=clock.sleep)
    clock.t = 2080.0
    assert repl.enqueued_at_ns != outer.enqueued_at_ns and repl.ticket_path is not None
    assert mpq.renew_slot(outer, now_fn=clock.now) is False and mpq.renew_slot(inner, now_fn=clock.now) is False
    mpq.release_slot(outer)
    assert repl.ticket_path.exists() and json.loads(repl.ticket_path.read_text(encoding="utf-8"))["plan_slug"] == "repl"
    assert mpq.renew_slot(repl, now_fn=clock.now) is True
    mpq.release_slot(repl)
    assert mpq.renew_slot(inner, now_fn=clock.now) is False and not repl.ticket_path.exists()

def _spawn_flock_holder(qdir: Path) -> tuple[subprocess.Popen[str], Path]:
    qdir.mkdir(parents=True, exist_ok=True)
    ready = qdir / ".holder-ready"
    holder = ("import fcntl, pathlib, sys, time\n"
              "lockp, ready = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
              "with open(lockp, 'a', encoding='utf-8') as fh:\n"
              "    fcntl.flock(fh.fileno(), fcntl.LOCK_EX); ready.write_text('held', encoding='utf-8'); time.sleep(30)\n")
    proc = subprocess.Popen([sys.executable, "-c", holder, str(qdir / ".queue.lock"), str(ready)], text=True)
    end = time.monotonic() + 5.0
    while time.monotonic() < end and not ready.exists():
        time.sleep(0.01)
    assert ready.exists(), "flock holder failed to acquire lock"
    return proc, ready

def test_acquire_deadline_while_queue_flock_is_held(tmp_path: Path) -> None:
    qdir = tmp_path / "busy-flock-dl"
    proc, _ = _spawn_flock_holder(qdir)
    try:
        t0 = time.monotonic()
        with pytest.raises(mpq.PublishQueueTimeout):
            mpq.acquire_slot("org/busy-dl", queue_dir=qdir, deadline=time.time() + 0.2, poll_s=0.05)
        assert time.monotonic() - t0 < 2.0 and list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) == []
    finally:
        proc.kill()
        proc.wait(timeout=5)

def test_cancel_fn_exits_while_queue_flock_is_busy(tmp_path: Path) -> None:
    qdir = tmp_path / "busy-flock-cancel"
    proc, _ = _spawn_flock_holder(qdir)
    try:
        checks = {"n": 0}
        def _cancel() -> bool:
            checks["n"] += 1
            return checks["n"] >= 2
        t0 = time.monotonic()
        with pytest.raises(mpq.PublishQueueCancelled):
            mpq.acquire_slot("org/busy-cancel", queue_dir=qdir, cancel_fn=_cancel, poll_s=0.05)
        assert checks["n"] >= 2 and time.monotonic() - t0 < 2.0 and list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) == []
    finally:
        proc.kill()
        proc.wait(timeout=5)

def test_multicast_getnode_reclaims_dead_same_host_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mpq, "_os_machine_id", lambda *_a, **_k: None)
    monkeypatch.setattr(mpq.sys, "platform", "freebsd")
    counter = {"n": 0}
    def _rand_mcast() -> int:
        counter["n"] += 1
        return (1 << 40) | (0xABCD0000 + counter["n"])
    monkeypatch.setattr(mpq.uuid, "getnode", _rand_mcast)
    expected_mid = socket.gethostname().lower().split(".")[0]
    assert mpq._machine_id() == expected_mid
    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_proc.wait(timeout=5)
    _, qdir = mpq.queue_dir_for("org/multicast-mid")
    dead_file = _plant_ticket(qdir, "dead-mcast", machine_id=expected_mid, pid=dead_proc.pid, acquired_at=1000.0, expires_at=1240.0)
    clock = FakeClock(1010.0)
    with mpq.publish_slot("org/multicast-mid", plan_slug="reclaimer", now_fn=clock.now, sleep_fn=clock.sleep) as slot:
        assert slot.waited_s == 0.0 and not dead_file.exists() and slot.ticket_path is not None
        assert json.loads(slot.ticket_path.read_text(encoding="utf-8"))["machine_id"] == expected_mid
    _plant_ticket(qdir, "foreign-mcast", machine_id="other-host", host="other-host.local", pid=999999, acquired_at=1000.0, expires_at=1020.0)
    monkeypatch.setattr(mpq.os, "kill", lambda pid, _sig: pytest.fail(f"os.kill called on foreign host pid={pid}"))
    assert mpq.active_head_ticket("org/multicast-mid", now_fn=clock.now) is not None

def test_cross_interpreter_machine_id_and_dead_pid_reclaim(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mpq, "_OS_MID_CACHE", {})
    monkeypatch.setattr(mpq.uuid, "getnode", lambda: 0x001122334455)
    m1 = mpq._machine_id()
    mpq._OS_MID_CACHE.clear()
    monkeypatch.setattr(mpq.uuid, "getnode", lambda: (1 << 40) | 0xAABBCC)
    assert m1 == mpq._machine_id() and isinstance(m1, str) and bool(m1)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=5)
    _, qdir = mpq.queue_dir_for("org/xinterp-mock")
    dead_file = _plant_ticket(qdir, "dead-x", machine_id=m1, pid=dead.pid, acquired_at=1000.0, expires_at=1240.0)
    clock = FakeClock(1010.0)
    with mpq.publish_slot("org/xinterp-mock", plan_slug="reclaimer", now_fn=clock.now, sleep_fn=clock.sleep) as slot:
        assert slot.waited_s == 0.0 and not dead_file.exists()
    cur_exe = Path(sys.executable).resolve()
    other = next((p for n in ("python3.12", "python3.14", "python3.15", "python3") if (p := shutil.which(n)) and Path(p).resolve() != cur_exe), None)
    if other is not None:
        code = (f"import os, sys; sys.path.insert(0, {str(SCRIPTS_DIR)!r}); import _merge_publish_queue as mpq; "
                "mpq.acquire_slot('org/xinterp-sub', plan_slug='crashed'); print(mpq._machine_id()); sys.stdout.flush(); os._exit(0)")
        res = subprocess.run([other, "-c", code], capture_output=True, text=True, timeout=15, check=False)
        assert res.returncode == 0 and res.stdout.strip() == m1
        with mpq.publish_slot("org/xinterp-sub", plan_slug="survivor", deadline=time.time() + 5.0) as slot:
            assert slot.waited_s == 0.0

def test_stripped_path_and_ioreg_timeout_machine_id_reclaim(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mpq, "_OS_MID_CACHE", {})
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=5)
    if sys.platform == "darwin":
        full_mid = mpq._machine_id()
        assert isinstance(full_mid, str) and bool(full_mid)
        mpq._OS_MID_CACHE.clear()
        orig_run, seen_cmds = mpq.subprocess.run, []
        monkeypatch.setenv("PATH", "/usr/bin:/bin")
        monkeypatch.setattr(mpq.subprocess, "run", lambda cmd, *a, **k: (seen_cmds.append((list(cmd), k.get("timeout"))), orig_run(cmd, *a, **k))[1])
        assert mpq._machine_id() == full_mid and seen_cmds and seen_cmds[0][0][0] == "/usr/sbin/ioreg" and seen_cmds[0][1] == 5 and all("sysctl" not in c[0] for c in seen_cmds)
        probe = (f"import sys; sys.path.insert(0, {str(SCRIPTS_DIR)!r}); import _merge_publish_queue as m; "
                 f"mid = m._machine_id(); print(mid); print(m._dead_reason({{'machine_id': mid, 'pid': {dead.pid}}}))")
        sub = orig_run([sys.executable, "-B", "-c", probe], capture_output=True, text=True, env={**os.environ, "PATH": "/usr/bin:/bin"}, timeout=15, check=False)
        assert sub.returncode == 0 and sub.stdout.splitlines() == [full_mid, "dead-pid"]
    monkeypatch.setattr(mpq, "_OS_MID_CACHE", {})
    monkeypatch.setattr(mpq.sys, "platform", "darwin")
    calls: list[list[str]] = []
    def _timeout_ioreg(cmd: Any, *_a: Any, **_k: Any) -> Any:
        calls.append(list(cmd))
        raise subprocess.TimeoutExpired(cmd, 5)
    monkeypatch.setattr(mpq.subprocess, "run", _timeout_ioreg)
    assert mpq._machine_id() is None and mpq._OS_MID_CACHE == {} and calls == [["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"]]
    assert mpq._dead_reason({"machine_id": "bf51b46d-same", "host": socket.gethostname(), "pid": dead.pid}) == "dead-pid"
    assert mpq._dead_reason({"machine_id": "bf51b46d-foreign", "host": "other-mac.local", "pid": dead.pid}) is None
    _, qdir = mpq.queue_dir_for("org/ioreg-timeout")
    t1, clock = _plant_ticket(qdir, "dead-uuid", machine_id="bf51b46d-same", pid=dead.pid, acquired_at=1000.0, expires_at=1240.0), FakeClock(1010.0)
    with mpq.publish_slot("org/ioreg-timeout", plan_slug="waiter-timeout", now_fn=clock.now, sleep_fn=clock.sleep) as s:
        assert s.waited_s == 0.0 and not t1.exists()
    monkeypatch.setattr(mpq.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess(["/usr/sbin/ioreg"], 0, '"IOPlatformUUID" = "BF51B46D-0000-0000-0000-000000000001"\n', ""))
    assert mpq._machine_id() == "bf51b46d-0000-0000-0000-000000000001"
    assert mpq._dead_reason({"machine_id": None, "host": socket.gethostname(), "pid": dead.pid}) == "dead-pid"

def test_kill_switch_file_disables_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, qdir = mpq.queue_dir_for("org/kill-sw")
    _plant_ticket(qdir, "active-1", acquired_at=1000.0, expires_at=1240.0)
    clock, off_file = FakeClock(1010.0), Path(os.environ["LAND_HOLD_DIR"]) / mpq.KILL_SWITCH_NAME
    assert mpq.publish_queue_enabled() is True and mpq.active_head_ticket("org/kill-sw", now_fn=clock.now) is not None
    off_file.parent.mkdir(parents=True, exist_ok=True)
    off_file.write_text("off\n", encoding="utf-8")
    assert mpq.publish_queue_enabled() is False and mpq.active_head_ticket("org/kill-sw", now_fn=clock.now) is None
    with mpq.publish_slot("org/kill-sw", plan_slug="bypass", now_fn=clock.now, sleep_fn=clock.sleep) as slot:
        assert slot.disabled is True and slot.owns_ticket is False
    off_file.unlink()
    assert mpq.publish_queue_enabled() is True
    monkeypatch.delenv("LAND_HOLD_DIR", raising=False)
    const_dir = tmp_path / "const-holds"
    const_dir.mkdir()
    monkeypatch.setattr(mpq, "LAND_HOLD_DIR", const_dir)
    assert mpq.publish_queue_enabled() is True
    (const_dir / mpq.KILL_SWITCH_NAME).write_text("off\n", encoding="utf-8")
    assert mpq.publish_queue_enabled() is False

def test_input_validation_lock_symlink_and_pid_start_no_none_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for bad in (float("nan"), float("inf"), float("-inf"), 0.0, -5.0, True):
        pytest.raises(ValueError, mpq.acquire_slot, "org/bad-in", ttl_s=bad)
        pytest.raises(ValueError, mpq.acquire_slot, "org/bad-in", max_hold_s=bad)
        pytest.raises(ValueError, mpq.acquire_slot, "org/bad-in", poll_s=bad)
    for bad_dl in (float("nan"), float("inf"), float("-inf")):
        pytest.raises(ValueError, mpq.acquire_slot, "org/bad-in", deadline=bad_dl)
    qdir, outside = tmp_path / "sym-lock-q", tmp_path / "outside.lock"
    qdir.mkdir()
    outside.write_text("", encoding="utf-8")
    (qdir / ".queue.lock").symlink_to(outside)
    with pytest.raises(ValueError, match="unsafe lock path"):
        mpq.acquire_slot("org/sym-lock", queue_dir=qdir)
    pid, calls = os.getpid(), []
    monkeypatch.delitem(mpq._OWN_PID_STARTS, pid, raising=False)
    def _flaky_ps(*_a: Any, **k: Any) -> Any:
        calls.append(k["timeout"])
        return subprocess.CompletedProcess(["ps"], 1 if len(calls) == 1 else 0, "" if len(calls) == 1 else "Mon Jan  1 00:00:00 2026\n", "")
    monkeypatch.setattr(mpq.subprocess, "run", _flaky_ps)
    assert mpq._pid_start(pid) is None and len(calls) == 1 and calls[0] <= 2 and pid not in mpq._OWN_PID_STARTS
    assert mpq._pid_start(pid) == "Mon Jan  1 00:00:00 2026 UTC" and mpq._OWN_PID_STARTS[pid] == "Mon Jan  1 00:00:00 2026 UTC"

def _load_quality_module(name: str) -> Any:
    if str(QUALITY_DIR) not in sys.path:
        sys.path.insert(0, str(QUALITY_DIR))
    spec = importlib.util.spec_from_file_location(name, QUALITY_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def test_static_lock_lifecycle_and_path_containment_clean() -> None:
    cll, cpc = _load_quality_module("check_lock_lifecycle"), _load_quality_module("check_path_containment")
    for path in (SCRIPTS_DIR / "_merge_publish_queue.py", Path(__file__).resolve().parent / "land_publish_queue.py"):
        src = path.read_text(encoding="utf-8")
        assert cll.lock_violations(src) == [] and cpc.containment_violations(src) == []

def test_acquire_does_not_promote_after_slow_pid_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    _, qdir = mpq.queue_dir_for("org/slow-scan")
    _plant_stale_batch(qdir, "stale", 4, 50000)
    clock, timeouts = FakeClock(1010.0), []
    monkeypatch.setattr(mpq.os, "kill", lambda _pid, _sig: None)
    def _slow_ps(cmd: Any, *_a: Any, **k: Any) -> Any:
        t = k["timeout"]
        timeouts.append(t)
        clock.t += min(0.3, t)
        if t < 0.3:
            raise subprocess.TimeoutExpired(cmd, t)
        return subprocess.CompletedProcess(cmd, 0, "Tue Feb  2 00:00:00 2026\n", "")
    monkeypatch.setattr(mpq.subprocess, "run", _slow_ps)
    with pytest.raises(mpq.PublishQueueTimeout):
        mpq.acquire_slot("org/slow-scan", plan_slug="late", deadline=1010.5, poll_s=0.2, now_fn=clock.now, sleep_fn=clock.sleep)
    assert clock.t <= 1010.7 and timeouts and all(0 < t <= 2.0 for t in timeouts) and timeouts[-1] <= 0.25
    assert all(json.loads(p.read_text())["plan_slug"] != "late" for p in qdir.glob(f"*{mpq.TICKET_SUFFIX}"))
    _, qdir2 = mpq.queue_dir_for("org/reval")
    target, c2 = _plant_ticket(qdir2, "mutated", pid=50099, pid_start="Mon Jan  1 00:00:00 2020 UTC", acquired_at=1000.0, expires_at=1240.0), FakeClock(1010.0)
    def _mutate_mid_probe(cmd: Any, *_a: Any, **_k: Any) -> Any:
        target.write_text(json.dumps({**json.loads(target.read_text(encoding="utf-8")), "plan_slug": "renewed-live"}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "Tue Feb  2 00:00:00 2026\n", "")
    monkeypatch.setattr(mpq.subprocess, "run", _mutate_mid_probe)
    with pytest.raises(mpq.PublishQueueTimeout):
        mpq.acquire_slot("org/reval", plan_slug="waiter", deadline=1010.5, poll_s=0.5, now_fn=c2.now, sleep_fn=c2.sleep)
    assert target.exists() and json.loads(target.read_text())["plan_slug"] == "renewed-live"
    # Uncached macOS ioreg must respect acquire_slot's tight deadline
    _, qdir3 = mpq.queue_dir_for("org/slow-ioreg")
    c3, ioreg_t = FakeClock(2000.0), []
    monkeypatch.setattr(mpq, "_OS_MID_CACHE", {})
    monkeypatch.setattr(mpq.sys, "platform", "darwin")
    def _slow_ioreg(cmd: Any, *_a: Any, **k: Any) -> Any:
        t = k["timeout"]
        ioreg_t.append((list(cmd)[0], t))
        c3.t += min(5.0, t)
        raise subprocess.TimeoutExpired(cmd, t)
    monkeypatch.setattr(mpq.subprocess, "run", _slow_ioreg)
    with pytest.raises(mpq.PublishQueueTimeout):
        mpq.acquire_slot("org/slow-ioreg", plan_slug="late-mid", deadline=2000.25, poll_s=0.2, now_fn=c3.now, sleep_fn=c3.sleep)
    assert ioreg_t == [("/usr/sbin/ioreg", pytest.approx(0.25))] and c3.t == pytest.approx(2000.25)
    assert list(qdir3.glob(f"*{mpq.TICKET_SUFFIX}")) == []

def test_cleanup_under_busy_flock_removes_own_ticket(tmp_path: Path) -> None:
    real_sleep = time.sleep
    def _make_sleeper(qdir: Path, bag: list[subprocess.Popen[str]]) -> Any:
        def _sleep(dt: float) -> None:
            if not bag:
                bag.append(_spawn_flock_holder(qdir)[0])
            real_sleep(dt)
        return _sleep
    qdir, bag1 = tmp_path / "busy-clean-timeout", []
    holder = _plant_ticket(qdir, "holder-1", acquired_at=time.time(), expires_at=time.time() + 240.0)
    try:
        dl = time.time() + 0.25
        with pytest.raises(mpq.PublishQueueTimeout):
            mpq.acquire_slot("org/clean-to", plan_slug="enqueued-to", queue_dir=qdir, poll_s=0.05, deadline=dl, sleep_fn=_make_sleeper(qdir, bag1))
        assert time.time() <= dl + 0.25 and [p.name for p in qdir.glob(f"*{mpq.TICKET_SUFFIX}")] == [holder.name]
    finally:
        for p in bag1:
            p.kill()
            p.wait(timeout=5)
    qdir2, bag2 = tmp_path / "busy-clean-cancel", []
    st: dict[str, Any] = {"n": 0, "t": None}
    holder2 = _plant_ticket(qdir2, "holder-2", acquired_at=time.time(), expires_at=time.time() + 240.0)
    def _cancel_second(_tl: float) -> bool:
        st["n"] += 1
        if st["n"] >= 2:
            st["t"] = time.monotonic()
            return True
        return False
    try:
        with pytest.raises(mpq.PublishQueueCancelled):
            mpq.acquire_slot("org/clean-cancel", plan_slug="enqueued-cancel", queue_dir=qdir2, poll_s=0.2,
                             deadline=time.time() + 60.0, sleep_fn=_make_sleeper(qdir2, bag2), cancel_fn=_cancel_second)
        assert st["t"] is not None and time.monotonic() - st["t"] < 0.2
        assert [p.name for p in qdir2.glob(f"*{mpq.TICKET_SUFFIX}")] == [holder2.name]
    finally:
        for p in bag2:
            p.kill()
            p.wait(timeout=5)

def test_cancel_probe_respects_acquire_deadline() -> None:
    _, qdir = mpq.queue_dir_for("org/cancel-dl")
    clock, seen_tl = FakeClock(1000.0), []
    def _slow_remote_tip(time_left_s: float) -> bool:
        seen_tl.append(time_left_s)
        clock.t += min(10.0, time_left_s)
        return False
    with pytest.raises(mpq.PublishQueueTimeout):
        mpq.acquire_slot("org/cancel-dl", plan_slug="no-promote", deadline=1003.0, poll_s=1.0, now_fn=clock.now, sleep_fn=clock.sleep, cancel_fn=_slow_remote_tip)
    assert seen_tl == [pytest.approx(3.0)] and clock.t == pytest.approx(1003.0) and list(qdir.glob(f"*{mpq.TICKET_SUFFIX}")) == []

def test_scan_tolerates_ticket_removed_mid_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    _, qdir = mpq.queue_dir_for("org/mid-vanish")
    vanishing, orig_read, removed = _plant_ticket(qdir, "vanish-1", pid=os.getpid(), acquired_at=1000.0, expires_at=1240.0), Path.read_text, {"done": False}
    def _unlink_before_read(self: Path, *a: Any, **k: Any) -> str:
        if self.name == vanishing.name and not removed["done"]:
            removed["done"] = True
            self.unlink(missing_ok=True)
        return orig_read(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", _unlink_before_read)
    clock = FakeClock(1010.0)
    with mpq.publish_slot("org/mid-vanish", plan_slug="survivor", now_fn=clock.now, sleep_fn=clock.sleep) as slot:
        assert removed["done"] is True and slot.owns_ticket is True and slot.waited_s == 0.0
    vanishing2 = _plant_ticket(qdir, "vanish-2", pid=50200, pid_start="Mon Jan  1 00:00:00 2020 UTC", acquired_at=1000.0, expires_at=1240.0)
    monkeypatch.setattr(Path, "read_text", orig_read)
    monkeypatch.setattr(mpq.os, "kill", lambda _pid, _sig: None)
    monkeypatch.setattr(mpq.subprocess, "run", lambda cmd, *_a, **_k: (vanishing2.unlink(missing_ok=True), subprocess.CompletedProcess(cmd, 0, "Tue Feb  2 00:00:00 2026\n", ""))[1])
    with mpq.publish_slot("org/mid-vanish", plan_slug="survivor2", now_fn=clock.now, sleep_fn=clock.sleep) as slot2:
        assert slot2.owns_ticket is True and not vanishing2.exists()

def test_base_move_during_slow_scan_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    _, qdir = mpq.queue_dir_for("org/scan-cancel")
    _plant_stale_batch(qdir, "holder", 5, 51000)
    clock = FakeClock(1010.0)
    state: dict[str, Any] = {"moved": False, "move_t": None, "probes": 0}
    monkeypatch.setattr(mpq.os, "kill", lambda _pid, _sig: None)
    def _slow_ps(cmd: Any, *_a: Any, **k: Any) -> Any:
        state["probes"] += 1
        t = k["timeout"]
        clock.t += min(0.12, t)
        if state["probes"] == 1:
            state["moved"], state["move_t"] = True, clock.t
        if t < 0.12:
            raise subprocess.TimeoutExpired(cmd, t)
        return subprocess.CompletedProcess(cmd, 0, "Mon Jan  1 00:00:00 2020\n", "")
    monkeypatch.setattr(mpq.subprocess, "run", _slow_ps)
    with pytest.raises(mpq.PublishQueueCancelled):
        mpq.acquire_slot("org/scan-cancel", plan_slug="doomed", poll_s=0.2, deadline=1030.0, now_fn=clock.now, sleep_fn=clock.sleep, cancel_fn=lambda _tl: state["moved"])
    assert state["probes"] < 5 and state["move_t"] is not None and clock.t - state["move_t"] <= 0.2 + 1e-6
    assert all(json.loads(p.read_text())["plan_slug"] != "doomed" for p in qdir.glob(f"*{mpq.TICKET_SUFFIX}"))
    # Also verify cancel during slow scan when deadline is None (no UnboundLocalError in probe_t)
    state.update(moved=False, move_t=None, probes=0)
    with pytest.raises(mpq.PublishQueueCancelled):
        mpq.acquire_slot("org/scan-cancel", plan_slug="doomed-nodl", poll_s=0.2, deadline=None, now_fn=clock.now, sleep_fn=clock.sleep, cancel_fn=lambda _tl: state["moved"])
    assert state["probes"] < 5 and all(json.loads(p.read_text())["plan_slug"] != "doomed-nodl" for p in qdir.glob(f"*{mpq.TICKET_SUFFIX}"))

def test_probe_straddling_cancel_check_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    _, qdir = mpq.queue_dir_for("org/straddle")
    _plant_stale_batch(qdir, "slow", 2, 52000)
    clock = FakeClock(1010.0)
    state: dict[str, Any] = {"moved": False, "timeouts": [], "calls": 0}
    monkeypatch.setattr(mpq.os, "kill", lambda _pid, _sig: None)
    def _straddling_ps(cmd: Any, *_a: Any, **k: Any) -> Any:
        state["calls"] += 1
        t = k["timeout"]
        state["timeouts"].append(t)
        if state["calls"] == 1:
            clock.t += 0.15  # next cancel check now falls due 0.1s into probe 2 (poll_s=0.25)
            return subprocess.CompletedProcess(cmd, 0, "Mon Jan  1 00:00:00 2020\n", "")
        state["moved"] = True
        clock.t += min(2.0, t)
        if t < 2.0:
            raise subprocess.TimeoutExpired(cmd, t)
        return subprocess.CompletedProcess(cmd, 0, "Mon Jan  1 00:00:00 2020\n", "")
    monkeypatch.setattr(mpq.subprocess, "run", _straddling_ps)
    with pytest.raises(mpq.PublishQueueCancelled):
        mpq.acquire_slot("org/straddle", plan_slug="straddler", poll_s=0.25, deadline=1030.0, now_fn=clock.now, sleep_fn=clock.sleep, cancel_fn=lambda _tl: state["moved"])
    assert len(state["timeouts"]) == 2 and state["timeouts"][1] == pytest.approx(0.10, abs=1e-6) and clock.t == pytest.approx(1010.25, abs=1e-6)
    assert all(json.loads(p.read_text())["plan_slug"] != "straddler" for p in qdir.glob(f"*{mpq.TICKET_SUFFIX}"))

def test_renew_slot_respects_deadline_under_busy_flock(tmp_path: Path) -> None:
    qdir = tmp_path / "busy-renew"
    slot = mpq.acquire_slot("org/busy-renew", plan_slug="holder", queue_dir=qdir, ttl_s=60.0)
    assert slot.ticket_path is not None
    before, (proc, _) = slot.ticket_path.read_text(encoding="utf-8"), _spawn_flock_holder(qdir)
    try:
        t0 = time.monotonic()
        assert mpq.renew_slot(slot, deadline=time.time() + 0.15) is False and time.monotonic() - t0 < 1.0
        assert slot.ticket_path.read_text(encoding="utf-8") == before
        assert mpq.renew_slot(slot, deadline=time.time() - 1.0) is False
    finally:
        proc.kill()
        proc.wait(timeout=5)
        mpq.release_slot(slot)

def test_unmatched_own_ticket_and_retry_populate_pid_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mpq, "_OWN_PID_STARTS", {})
    with mpq.publish_slot("review/repro", own_ticket="stale-token") as slot:
        assert slot.ticket_path is not None and slot.owns_ticket is True
        ps = json.loads(slot.ticket_path.read_text(encoding="utf-8"))["pid_start"]
        assert isinstance(ps, str) and ps.endswith(" UTC")
    _, qdir = mpq.queue_dir_for("review/retry-ps")
    _plant_ticket(qdir, "holder-1", pid_start=None, acquired_at=1000.0, expires_at=1010.0)
    monkeypatch.setattr(mpq, "_OWN_PID_STARTS", {})
    clock, attempts, orig_run = FakeClock(1002.0), {"n": 0}, mpq.subprocess.run
    def _flaky_own_ps(cmd: Any, *a: Any, **k: Any) -> Any:
        if list(cmd)[0] == "ps" and str(os.getpid()) in cmd:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise subprocess.TimeoutExpired(cmd, k.get("timeout", 2.0))
            return subprocess.CompletedProcess(cmd, 0, "Tue Dec  8 18:30:00 2026\n", "")
        return orig_run(cmd, *a, **k)
    monkeypatch.setattr(mpq.subprocess, "run", _flaky_own_ps)
    with mpq.publish_slot("review/retry-ps", plan_slug="retried", poll_s=5.0, deadline=1030.0, now_fn=clock.now, sleep_fn=clock.sleep) as s2:
        assert attempts["n"] == 2 and s2.ticket_path is not None
        assert json.loads(s2.ticket_path.read_text(encoding="utf-8"))["pid_start"] == "Tue Dec  8 18:30:00 2026 UTC"
