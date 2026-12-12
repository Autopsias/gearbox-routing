"""End-to-end integration tests for two-lane disjoint-path review carry and post-CI FIFO publish queue."""
from __future__ import annotations

import fcntl
import importlib.util
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO_SCRIPTS = SCRIPTS.parents[2] / "scripts"
for p in (str(SCRIPTS), str(REPO_SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import _land_fixture as fix  # noqa: E402
import _merge_publish_queue as mpq  # noqa: E402
import _merge_publish_window as mpw  # noqa: E402
import harvest_hold as hh  # noqa: E402
import land  # noqa: E402
import land_local  # noqa: E402
import land_pr  # noqa: E402
import land_publish_queue as lpq  # noqa: E402
import test_land_local as tl  # noqa: E402
import test_land_pr as tp  # noqa: E402
from worktree import git  # noqa: E402

REVIEW_ENV = ["PLAN_EXECUTE_REVIEW_BASE", "PLAN_EXECUTE_REVIEW_EXCLUDE"]


@pytest.fixture(autouse=True)
def _enable_two_lane(monkeypatch):
    """conftest.py pins PLAN_EXECUTE_TWO_LANE=0 for legacy tests; E2E two-lane tests enable it explicitly."""
    monkeypatch.setenv("PLAN_EXECUTE_TWO_LANE", "1")


def _make_review_gate(tmp_path: Path, counter_file: Path, *, body: str = "sys.exit(0)") -> dict:
    script = tmp_path / "llm_review_gate.py"
    script.write_text(
        "import pathlib, sys\n"
        f"p = pathlib.Path({str(counter_file)!r})\n"
        "p.write_text((p.read_text() if p.exists() else '') + 'run\\n')\n"
        f"{body}\n"
    )
    return {"kind": "argv", "argv": [sys.executable, str(script)], "cwd": ".", "timeout": 120,
            "env_allowlist": list(REVIEW_ENV)}


def _count(path: Path) -> int:
    return len(path.read_text().splitlines()) if path.exists() else 0


def _load_mwg():
    spec = importlib.util.spec_from_file_location("mwg_e2e", REPO_SCRIPTS / "merge_when_green.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# (a) Two concurrent disjoint PR lands succeed with 0 review re-runs and 0 merge races
def test_concurrent_disjoint_pr_lands_carry_reviews_zero_reruns_and_serialize(tmp_path, monkeypatch):
    rev_log, test_log = tmp_path / "rev.log", tmp_path / "test.log"
    gates = {
        "llm-review-high": _make_review_gate(tmp_path, rev_log),
        "code-review-gate": tp.gate(f"echo run >> {test_log}"),
    }
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates=gates, plan_gates=("llm-review-high", "code-review-gate"))
    real_helper = edge.merge_helper
    moved_once = {"done": False}

    def helper_with_disjoint_race(argv):
        assert "--publish-plan" in argv and argv[argv.index("--publish-plan") + 1] == "plan-a"
        if not moved_once["done"]:
            moved_once["done"] = True
            fix.main_side(fx, "docs/unrelated_plan_b.md", "plan B landed\n")
            edge.helper.append(argv)
            return 1, "merge-when-green: publish-slot waited=4s ticket=t-race-1\nmerge-when-green: NO MERGE x: base commit moved\n"
        rc, out = real_helper(argv)
        return rc, "merge-when-green: publish-slot waited=2s ticket=t-win-2\n" + out

    edge.merge_helper = helper_with_disjoint_race
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    assert _count(rev_log) == 1, "carryable review gate must NOT re-run after disjoint base move"
    assert _count(test_log) == 2, "test gate MUST re-run on new base"
    done = tp.events(iso["plan_dir"], "plan_land_complete")[-1]
    assert done["carried_reviews"] == ["llm-review-high"]
    assert done["publish_queue_wait_s"] == 6.0
    assert done["executed"].count("llm-review-high") == 1 and done["executed"].count("code-review-gate") == 2
    pq_events = tp.events(iso["plan_dir"], "land_publish_queue")
    assert [e["ticket_id"] for e in pq_events] == ["t-race-1", "t-win-2"]


# (b) + V15: Overlapping path and s01 AR11 force-reset paths reset and re-run reviews
@pytest.mark.parametrize("touched_path", ["src/feature.py", "pkg/rules/review.md", "package-lock.json"])
def test_overlapping_and_force_reset_paths_reset_reviews(tmp_path, monkeypatch, touched_path):
    rev_log = tmp_path / "rev.log"
    gates = {"llm-review-high": _make_review_gate(tmp_path, rev_log)}
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates=gates, plan_gates=("llm-review-high",))
    if touched_path == "src/feature.py":
        # Non-conflicting edit in a second file plan also touches
        fix.work(iso["tree"], "src/extra.py", "E = 1\n")
        touched = "src/extra.py"
    else:
        touched = touched_path
    real_helper, raced = edge.merge_helper, {"done": False}

    def helper_race(argv):
        if not raced["done"]:
            raced["done"] = True
            if touched == "src/extra.py":
                # Keep merge clean by touching a path under a dir overlapping plan's path
                fix.main_side(fx, "src/extra.py", "E = 1\n")
            else:
                fix.main_side(fx, touched, "changed on main\n")
            edge.helper.append(argv)
            return 1, "merge-when-green: NO MERGE x: base commit moved\n"
        return real_helper(argv)

    edge.merge_helper = helper_race
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    assert _count(rev_log) == 2, f"review gate must reset and re-run when main touches {touched}"


# (c) Test gates (including skill test-orchestrate) ALWAYS re-run
def test_test_gates_including_test_orchestrate_always_rerun(tmp_path, monkeypatch):
    rev_log, test_log = tmp_path / "rev.log", tmp_path / "test.log"
    gates = {
        "llm-review-high": _make_review_gate(tmp_path, rev_log),
        "code-review-gate": tp.gate(f"echo run >> {test_log}"),
        "test-orchestrate": {"kind": "skill", "skill": "test-orchestrate"},
    }
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates=gates,
                            plan_gates=("llm-review-high", "code-review-gate", "test-orchestrate"))
    first = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert first["action"] == "invoke-skill" and first["gate"] == "test-orchestrate"
    assert land.land_record(iso["plan_dir"], "test-orchestrate", "pass")["action"] == "land-gate-recorded"
    # Move main on a disjoint path before resuming land
    fix.main_side(fx, "docs/disjoint.md", "ok\n")
    second = land_pr.land_pr(iso["plan_dir"], auto=True)
    # test-orchestrate is NOT carryable -> must ask to invoke-skill again, while llm-review-high carried!
    assert second["action"] == "invoke-skill" and second["gate"] == "test-orchestrate"
    assert _count(rev_log) == 1, "llm-review-high must carry across disjoint move"
    assert _count(test_log) == 2, "code-review-gate must re-run on new base"


# (d) Carried verified-on-box preserves on_box_hold/on_box_hold_causes and reconciles via reconcile_merged_pr
def test_carried_verified_on_box_preserves_hold_and_reconciles_merged_pr(tmp_path, monkeypatch):
    rev_log = tmp_path / "rev.log"
    gates = {
        "llm-review-high": _make_review_gate(
            tmp_path, rev_log, body="print('VERIFIER: on_box_human'); sys.exit(2)",
        ) | {"indeterminate_exit": 2},
    }
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates=gates, plan_gates=("llm-review-high",))
    first = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert first["kind"] == "gate-on-box-verification" and _count(rev_log) == 1
    out = land.CLI["land-verify"](str(iso["plan_dir"]), SimpleNamespace(decision="verified-on-box", note="checked"))
    assert out["action"] == "pr-ready" and "on-box" in out["held"]
    # Move main on disjoint path and land again: verified-on-box carries, on_box_hold preserved
    fix.main_side(fx, "docs/disjoint_after_verify.md", "hi\n")
    again = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert again["action"] == "pr-ready" and "on-box" in again["held"]
    assert _count(rev_log) == 1, "verified-on-box must carry without re-running model gate"
    st = tp.state(iso["state"])
    assert "llm-review-high" in st.get("on_box_hold", []) and "llm-review-high" in st.get("on_box_hold_causes", {})
    # Once merged on GitHub, reconcile_merged_pr finishes cleanly
    edge.merged = "d" * 40
    landed = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert landed["action"] == "landed" and landed["merge_sha"] == "d" * 40


# (e) Ticket released on error/park + dead-PID reclamation
def test_publish_ticket_released_on_error_and_dead_pid_reclaimed(tmp_path, monkeypatch):
    fx, iso = tl.make(tmp_path)
    _, qdir = lpq.resolve_queue_target(fx["root"])
    assert qdir is not None
    # Seed a dead-PID head ticket in the local queue dir
    qdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    dead_rec = {"ticket_id": "00000000000000000001-999999-dead", "plan_slug": "crashed",
                "host": mpq.socket.gethostname(), "machine_id": mpq._machine_id(),
                "pid": 999999, "pid_start": None, "enqueued_at_ns": 1,
                "wait_expires_at": time.time() + 240, "acquired_at": time.time(),
                "expires_at": time.time() + 240, "ttl_s": 240.0, "max_hold_s": 300.0}
    mpq._write_ticket(qdir, dead_rec["ticket_id"], dead_rec)
    # Force push failure on first run -> must reclaim dead ticket AND release own ticket on error
    real_git = land_local.git
    monkeypatch.setattr(land_local, "git", lambda args, *a, **kw: (1, "", "fatal: denied") if args and args[0] == "push" else real_git(args, *a, **kw))
    parked = land_local.land_local(iso["plan_dir"], auto=True)
    assert parked["action"] == "land-parked" and parked["kind"] == "push-failed"
    assert not list(qdir.glob("*.ticket.json")), "dead ticket reclaimed and own ticket released on error"


# (f) Local Lane and PR Lane share one queue on a GitHub repo + Local Lane retries default-moved with carry
def test_local_lane_and_pr_lane_share_one_publish_queue_on_github_repo(tmp_path, monkeypatch):
    rev_log = tmp_path / "rev.log"
    gates = {"llm-review-high": _make_review_gate(tmp_path, rev_log)}
    fx = fix.build_repo(tmp_path, gates=gates, plan_gates=("llm-review-high",))
    iso = fix.isolate(fx, "plan-a")
    fix.work(iso["tree"], "src/feature.py", "F = 1\n")
    key_pr, _ = mpq.queue_dir_for("Acme/Shared-Repo")
    key_loc, qdir_loc = lpq.resolve_queue_target(fx["root"], github_repo="Acme/Shared-Repo")
    assert key_pr == key_loc == "acme__shared-repo" and qdir_loc is None
    # Verify Local Lane derives lowercase github_repo and retries forward default-moved with carry
    real_push_target = land_local._push_target
    monkeypatch.setattr(land_local, "_push_target", lambda ctx: {**real_push_target(ctx), "github_repo": "acme/shared-repo", "mutex_repo": "Acme/Shared-Repo"})
    real_tip, moved = land_local._tip, {"done": False}
    seen_qdirs = []
    real_ps = lpq.publish_slot

    def spy_ps(*a, **kw):
        seen_qdirs.append(kw.get("github_repo"))
        return real_ps(*a, **kw)

    monkeypatch.setattr(lpq, "publish_slot", spy_ps)

    def tip_with_disjoint_race(ctx, timeout=land_local.NET_TIMEOUT_S, **kw):
        if not moved["done"] and (Path(ctx["root"]) / ".plan-worktrees").exists() and list((Path(ctx["root"]) / ".plan-worktrees").glob("*__local-*")):
            moved["done"] = True
            fix.main_side(fx, "docs/local_disjoint.md", "other landed\n")
        return real_tip(ctx, timeout=timeout, **kw)

    monkeypatch.setattr(land_local, "_tip", tip_with_disjoint_race)
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    assert seen_qdirs and all(r == "acme/shared-repo" for r in seen_qdirs)
    assert _count(rev_log) == 1, "Local Lane default-moved retry must carry review gate"
    assert not list((fx["root"] / ".plan-worktrees").glob("*__local-*")), "temp worktrees cleaned up"


# (g) land_hold(repo) output is UNCHANGED (never lists publish tickets)
def test_land_hold_unchanged_with_active_publish_tickets(tmp_path):
    mwg = _load_mwg()
    with mpq.publish_slot("Acme/Demo", plan_slug="plan-a", ttl_s=60):
        assert mwg.land_hold("Acme/Demo") is None


# (h) harvest_hold.guarded_push defers while publish window holds mutex, and head waits while harvest holds it
def test_harvest_hold_and_publish_window_share_mutex(tmp_path):
    # 1. Publish window holds mutex -> harvest defers
    with mpq.publish_slot("Acme/Mixed", plan_slug="p1", ttl_s=60) as slot:
        with mpw.hold_mutex("Acme/Mixed", time.time() + 30, slot=slot):
            assert hh.guarded_push("Acme/Mixed", lambda: 0, timeout=0, poll=0) == hh.DEFER
    # 2. Harvest holds mutex -> publish head waits briefly then acquires when harvest finishes
    entered, release_harvest = threading.Event(), threading.Event()

    def slow_harvest_push():
        entered.set()
        release_harvest.wait(5)
        return 0

    t = threading.Thread(target=lambda: hh.guarded_push("Acme/Mixed", slow_harvest_push, timeout=10, poll=0.1))
    t.start()
    assert entered.wait(5)
    t0 = time.monotonic()

    def release_soon():
        time.sleep(0.3)
        release_harvest.set()

    threading.Thread(target=release_soon, daemon=True).start()
    with mpq.publish_slot("Acme/Mixed", plan_slug="p2", ttl_s=60) as slot:
        with mpw.hold_mutex("Acme/Mixed", time.time() + 10, slot=slot):
            waited = time.monotonic() - t0
    t.join(5)
    assert waited >= 0.25


# (i) Doomed waiter leaves queue within one poll
def test_doomed_waiter_leaves_queue_within_one_poll(tmp_path):
    _, qdir = mpq.queue_dir_for("acme/doomed")
    with mpq.publish_slot("acme/doomed", plan_slug="head", ttl_s=60):
        polls = {"n": 0}
        with pytest.raises(mpq.PublishQueueCancelled):
            mpq.acquire_slot("acme/doomed", plan_slug="waiter", poll_s=0.05, deadline=time.time() + 5,
                             cancel_fn=lambda _tl: (polls.__setitem__("n", polls["n"] + 1) or polls["n"] >= 2))
        assert polls["n"] == 2 and len(list(qdir.glob("*.ticket.json"))) == 1


# (j) G7: "Base branch was modified" maps to BaseMoved; other HTTP 405 texts stay terminal
@pytest.mark.parametrize("stderr,expect_action,expect_kind", [
    ("merge-when-green: NO MERGE x: merge call refused: gh pr merge 7 failed: GraphQL: Base branch was modified.", "landed", None),
    ("merge-when-green: NO MERGE x: merge call refused: gh pr merge 7 failed: HTTP 405: Squash merges are not allowed on this repository", "land-parked", "pr-not-merged"),
])
def test_base_branch_modified_retries_but_non_base_405_is_terminal(tmp_path, monkeypatch, stderr, expect_action, expect_kind):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    real_helper, first = edge.merge_helper, {"hit": False}

    def helper(argv):
        if not first["hit"]:
            first["hit"] = True
            edge.helper.append(argv)
            return 3, stderr + "\n"
        return real_helper(argv)

    edge.merge_helper = helper
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("kind")) == (expect_action, expect_kind), out
    assert len(edge.helper) == (2 if expect_action == "landed" else 1)


# (k) Failed renew_slot never pushes (Local Lane); a renew_slot error never falls back to an unqueued push
@pytest.mark.parametrize("renew", ["false", "oserror"])
def test_failed_renew_slot_never_pushes(tmp_path, monkeypatch, capsys, renew):
    fx, iso = tl.make(tmp_path)
    pushes = []
    real_git = land_local.git
    monkeypatch.setattr(land_local, "git", lambda args, *a, **kw: (pushes.append(args) if args and args[0] == "push" else None, real_git(args, *a, **kw))[1])
    fail = (lambda *a, **kw: False) if renew == "false" else (lambda *a, **kw: (_ for _ in ()).throw(OSError("queue disk full")))
    monkeypatch.setattr(lpq, "renew_slot", fail)
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "land-parked" and out["kind"] == "publish-slot-expired" and not pushes
    assert "publishing without it" not in capsys.readouterr().err


# (l) G8: Mixed carried/uncarried restart sequence (carried, uncarried, carried, uncarried, uncarried -> park)
def test_mixed_carried_and_uncarried_restart_sequence_parks_at_limit(tmp_path, monkeypatch):
    rev_log = tmp_path / "rev.log"
    gates = {"llm-review-high": _make_review_gate(tmp_path, rev_log)}
    fx, iso, edge = tp.make(tmp_path, monkeypatch, gates=gates, plan_gates=("llm-review-high",))
    # Sequence of moves on main: disjoint (carried #1), Makefile (uncarried #1), disjoint (carried #2),
    # Makefile (uncarried #2), Makefile (uncarried #3 -> park BEFORE running review!)
    moves = iter([
        ("docs/c1.md", "c1\n"),
        ("Makefile", "m1\n"),
        ("docs/c2.md", "c2\n"),
        ("Makefile", "m2\n"),
        ("Makefile", "m3\n"),
    ])

    def always_move(argv):
        path, text = next(moves)
        fix.main_side(fx, path, text)
        edge.helper.append(argv)
        return 1, "merge-when-green: NO MERGE x: base commit moved\n"

    edge.merge_helper = always_move
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("kind")) == ("land-parked", "base-moved"), out
    assert len(edge.helper) == 5, f"expected 5 merge calls (initial + 4 restarts before 3rd uncarried park), got {len(edge.helper)}"
    # Review ran on initial + 2 uncarried restarts = 3 times (NOT on the 2 carried restarts, NOT on the 3rd uncarried park)
    assert _count(rev_log) == 3


# V5: Stalled pre-push fetch or stalled preflight (_unchanged) in land_local._publish makes no push and releases both locks by deadline
def test_local_publish_releases_window_on_stalled_fetch(tmp_path, monkeypatch):
    fx, iso = tl.make(tmp_path / "fetch")
    real_pt = land_local._push_target
    monkeypatch.setattr(land_local, "_push_target", lambda ctx, **kw: {**real_pt(ctx, **kw), "github_repo": "acme/stalled", "mutex_repo": "Acme/Stalled"})
    _, qdir = mpq.queue_dir_for("acme/stalled")
    mutex = Path(hh._mutex_path("Acme/Stalled"))
    pushes, real_git = [], land_local.git

    def stall_fetch(args, *a, **kw):
        if args and args[0] == "push":
            pushes.append(args)
        if args and args[0] == "fetch" and kw.get("timeout", 999) <= land_local.LOCAL_PUSH_TIMEOUT_S:
            return 124, "", "timed out"
        return real_git(args, *a, **kw)

    monkeypatch.setattr(land_local, "git", stall_fetch)
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "land-parked" and out["kind"] == "fetch-failed" and not pushes
    assert not list(qdir.glob("*.ticket.json"))
    with open(mutex, "a") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    # Stalled _unchanged past window_deadline: zero _tip/push calls start past deadline, locks released
    fx2, iso2 = tl.make(tmp_path / "preflight")
    clock = {"now": 1000.0}
    monkeypatch.setattr(land_local, "git", real_git)
    monkeypatch.setattr(land_local, "_now", lambda: clock["now"])
    monkeypatch.setattr(land_local, "_sleep", lambda dt: clock.__setitem__("now", clock["now"] + dt))
    monkeypatch.setattr(land_local, "_push_target", lambda ctx, **kw: {**real_pt(ctx, **kw), "github_repo": "acme/stalled2", "mutex_repo": "Acme/Stalled2"})
    _, qdir2 = mpq.queue_dir_for("acme/stalled2")
    mutex2 = Path(hh._mutex_path("Acme/Stalled2"))
    real_unchanged, real_tip = land_local._unchanged, land_local._tip
    tip_after_stall, pushes2 = [], []

    def slow_unchanged(plan_dir, ctx, deadline=None, guard=5.0):
        res = real_unchanged(plan_dir, ctx, deadline=deadline, guard=guard)
        if deadline is not None:
            clock["now"] = deadline + 1.0
        return res

    monkeypatch.setattr(land_local, "_unchanged", slow_unchanged)
    monkeypatch.setattr(land_local, "_tip", lambda ctx, timeout=land_local.NET_TIMEOUT_S, **kw: (tip_after_stall.append(clock["now"]) if timeout <= land_local.LOCAL_PUSH_TIMEOUT_S else None, real_tip(ctx, timeout=timeout, **kw))[1])
    monkeypatch.setattr(land_local, "git", lambda args, *a, **kw: (pushes2.append(args) if args and args[0] == "push" else None, real_git(args, *a, **kw))[1])
    monkeypatch.setattr(land_local.al, "enforce_plan_clock", lambda _p: 20.0)
    out2 = land_local.land_local(iso2["plan_dir"], auto=True)
    assert out2["action"] == "land-parked" and out2["kind"] == "publish-timeout"
    assert not tip_after_stall and not pushes2 and not list(qdir2.glob("*.ticket.json"))
    with open(mutex2, "a") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


# V7 + W7 + X3: Local push timeout reconciles outside window (TimeoutExpired, tip advanced, partial push, unreadable -> publish-uncertain)
def test_local_push_timeout_reconciles_before_retry(tmp_path, monkeypatch):
    # Case 1 & 2: push lands on remote AND a 2nd publisher advances tip, yet push raises actual TimeoutExpired -> 1 push call, landed!
    fx, iso = tl.make(tmp_path / "adv")
    _, qdir = lpq.resolve_queue_target(fx["root"])
    assert qdir is not None
    pushes, real_git = [], land_local.git

    def timeout_after_push_and_advance(args, *a, **kw):
        if args and args[0] == "push":
            pushes.append(args)
            rc, o, e = real_git(args, *a, **kw)
            assert rc == 0, e
            fix.main_side(fx, "docs/second_publisher.md", "advanced\n")
            raise subprocess.TimeoutExpired(["git", *args], kw.get("timeout", 120))
        return real_git(args, *a, **kw)

    monkeypatch.setattr(land_local, "git", timeout_after_push_and_advance)
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "landed" and len(pushes) == 1 and not list(qdir.glob("*.ticket.json"))

    # Case 3 (W7): partial push to one of two push URLs -> parks partial-push, NOT success!
    fx2, iso2 = tl.make(tmp_path / "partial")
    refusing = tmp_path / "partial" / "refusing.git"
    git(["clone", "-q", "--bare", str(fx2["origin"]), str(refusing)], tmp_path, check=True)
    hook = refusing / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    for url in (fx2["origin"], refusing):
        git(["remote", "set-url", "--add", "--push", "origin", str(url)], fx2["root"], check=True)
    monkeypatch.setattr(land_local, "git", real_git)
    out2 = land_local.land_local(iso2["plan_dir"], auto=True)
    assert (out2["action"], out2.get("kind")) == ("land-parked", "partial-push")

    # Case 4 (X3 / W7): unreadable push destinations after push failure -> park publish-uncertain with 1 push call (never 2nd push!)
    fx3, iso3 = tl.make(tmp_path / "unreadable")
    mirror = tmp_path / "unreadable" / "mirror.git"
    git(["clone", "-q", "--bare", str(fx3["origin"]), str(mirror)], tmp_path, check=True)
    for url in (fx3["origin"], mirror):
        git(["remote", "set-url", "--add", "--push", "origin", str(url)], fx3["root"], check=True)
    pushes3 = []

    def fail_push_and_fetches(args, *a, **kw):
        if args and args[0] == "push":
            pushes3.append(args)
            return 1, "", "fatal: HTTP 502"
        if args and args[0] == "fetch" and pushes3:
            return 128, "", "fatal: unable to access remote"
        return real_git(args, *a, **kw)

    monkeypatch.setattr(land_local, "git", fail_push_and_fetches)
    out3 = land_local.land_local(iso3["plan_dir"], auto=True)
    assert (out3["action"], out3.get("kind")) == ("land-parked", "publish-uncertain")
    assert len(pushes3) == 1, "unreadable destinations must never trigger a 2nd push"


# W8: Helper exit 5 (MERGE UNCERTAIN) parks with merge-uncertain, no pr-queued record, one merge call
def test_merge_uncertain_parks_without_pr_queued(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    edge.helper_exit = 5
    edge.helper_out = "merge-when-green: MERGE UNCERTAIN https://github.com/acme/app/pull/7 at aaa; state unknown (HTTP 502)\n"
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("kind")) == ("land-parked", "merge-uncertain"), out
    assert len(edge.helper) == 1 and tp.state(iso["state"]).get("state") != "pr-queued"


# X7: Planned rerun gate that never runs does not appear in `executed`
def test_planned_rerun_without_execution_not_counted(tmp_path, monkeypatch):
    rev_log = tmp_path / "rev.log"
    gates2 = {
        "a-skill": {"kind": "skill", "skill": "review"},
        "llm-review-high": _make_review_gate(tmp_path, rev_log),
    }
    fx2, iso2, _ = tp.make(tmp_path / "s", monkeypatch, gates=gates2, plan_gates=("a-skill", "llm-review-high"))
    out = land_pr.land_pr(iso2["plan_dir"], auto=True)
    assert out["action"] == "invoke-skill" and out["gate"] == "a-skill"
    st = tp.state(iso2["state"])
    assert "llm-review-high" in (st.get("ran_gates") or []), "planned rerun list contains llm-review-high"
    assert "llm-review-high" not in (st.get("executed") or []), "unexecuted gate must NOT appear in executed"
    done = tp.events(iso2["plan_dir"], "plan_land_complete")[-1]
    assert "llm-review-high" not in done["executed"]


# X3b: Local Lane push is an exact-sha fast-forward leased on the pinned base (no bare --force, no + refspec)
def test_local_push_argv_is_non_forced_and_rejects_non_ff(tmp_path):
    fx, iso = tl.make(tmp_path)
    out = land_local.land_local(iso["plan_dir"])
    assert out["action"] == "land-parked" and out["kind"] == "merge-needs-person"
    assert " --force " not in out["command"] and ":refs/heads/main" in out["command"] and " +" not in out["command"]
    argv = land_local._push_argv({"remote": "origin", "default": "main"}, "a" * 40, "b" * 40)
    assert argv == ["push", f"--force-with-lease=refs/heads/main:{'a' * 40}", "origin", f"{'b' * 40}:refs/heads/main"]
    # Move origin/main forward so the printed non-forced command is rejected by git
    fix.main_side(fx, "docs/racer.md", "racer\n")
    assert subprocess.run(out["command"], shell=True, check=False).returncode != 0


# AR16 + V8: Local Lane fails open on queue setup failure (LAND_HOLD_DIR unusable or _mpw ImportError)
def test_local_publish_fails_open_on_queue_setup_and_import_error(tmp_path, monkeypatch, capsys):
    fx, iso = tl.make(tmp_path / "imp")
    monkeypatch.setattr(land_local, "_mpw", lambda: (_ for _ in ()).throw(ImportError("no window")))
    out = land_local.land_local(iso["plan_dir"], auto=True)
    err = capsys.readouterr().err
    assert out["action"] == "landed" and "publish queue unavailable:" in err

    fx2, iso2 = tl.make(tmp_path / "dir")
    monkeypatch.setattr(land_local, "_mpw", land_local.llpub._mpw)
    real_pt = land_local._push_target
    monkeypatch.setattr(land_local, "_push_target", lambda ctx, **kw: {**real_pt(ctx, **kw), "github_repo": "acme/failopen", "mutex_repo": "Acme/FailOpen"})
    monkeypatch.setenv("LAND_HOLD_DIR", "/dev/null/x")
    out2 = land_local.land_local(iso2["plan_dir"], auto=True)
    err2 = capsys.readouterr().err
    assert out2["action"] == "landed" and "publish queue unavailable:" in err2


# Step (b) + Step (d): Local Lane waits for active land_hold with sleep and loops back cleanly
def test_local_publish_waits_for_land_hold_with_sleep_and_renews_local_only(tmp_path, monkeypatch):
    fx, iso = tl.make(tmp_path / "hold")
    real_pt = land_local._push_target
    monkeypatch.setattr(land_local, "_push_target", lambda ctx, **kw: {**real_pt(ctx, **kw), "github_repo": "acme/holdwait", "mutex_repo": "Acme/HoldWait"})
    # Hold live once before slot (step b), clears, then appears once inside mutex (step d), then clears
    seq = iter([{"plan": "other", "reason": "r", "expires_at": "2099-01-01T00:00:00+00:00"}, None,
                {"plan": "other", "reason": "r", "expires_at": "2099-01-01T00:00:00+00:00"},
                {"plan": "other", "reason": "r", "expires_at": "2099-01-01T00:00:00+00:00"}, None, None])
    slept = []
    monkeypatch.setattr(mpw._hh().mwg, "land_hold", lambda _r: next(seq, None))
    monkeypatch.setattr(land_local, "_sleep", lambda dt: slept.append(dt))
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "landed" and len(slept) >= 2

    # Local-only repo (no remote) also calls renew_slot before _publish_local_ref
    fx2, iso2 = tl.make(tmp_path / "localonly", push="none")
    renews = []
    real_renew = lpq.renew_slot
    monkeypatch.setattr(lpq, "renew_slot", lambda *a, **kw: (renews.append(True), real_renew(*a, **kw))[1])
    out2 = land_local.land_local(iso2["plan_dir"], auto=True)
    assert out2["action"] == "landed" and len(renews) >= 1


# AR3 + W6: Case-insensitive deduplication of GitHub push URLs in land_local._push_target
def test_local_push_target_deduplicates_mixed_case_github_urls(tmp_path):
    fx, _ = tl.make(tmp_path)
    git(["remote", "set-url", "--push", "origin", "https://github.com/Acme/App.git"], fx["root"], check=True)
    git(["remote", "set-url", "--add", "--push", "origin", "git@github.com:acme/app.git"], fx["root"], check=True)
    target = land_local._push_target({"root": fx["root"]})
    assert target["github_repo"] == "acme/app" and target["mutex_repo"] == "Acme/App"


# G7: "Base branch was modified" without merge-call-refused/exit-3 context stays terminal
def test_g7_base_branch_modified_requires_refusal_context(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path, monkeypatch)
    edge.helper_exit = 1
    edge.helper_out = 'merge-when-green: checking acme/app#7: title "Base branch was modified"\nmerge-when-green: NO MERGE x: not green: verify=failure\n'
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert out["action"] == "land-parked" and out.get("kind") != "base-moved" and len(edge.helper) == 1


# Adversarial #1 + 0efbe1645e: checked-out fast-forward respects window_deadline & handles TimeoutExpired
def test_local_checked_out_fast_forward_respects_window_deadline(tmp_path, monkeypatch):
    fx, iso = tl.make(tmp_path / "to", push="none")
    _, qdir = lpq.resolve_queue_target(fx["root"])
    assert qdir is not None
    seen_timeouts, real_lpm_git = [], land_local.lpm.git

    def timeout_ff(args, cwd, **kw):
        if args and args[0] == "merge" and "--ff-only" in args:
            seen_timeouts.append(kw.get("timeout"))
            raise subprocess.TimeoutExpired(["git", *args], kw.get("timeout", 1))
        return real_lpm_git(args, cwd, **kw)

    monkeypatch.setattr(land_local.lpm, "git", timeout_ff)
    monkeypatch.setattr(land_local.al, "enforce_plan_clock", lambda _p: 30.0)
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("kind")) == ("land-parked", "publish-uncertain"), out
    assert seen_timeouts and seen_timeouts[0] is not None and seen_timeouts[0] < 30.0
    assert not list(qdir.glob("*.ticket.json"))


# Adversarial #2: distinct push URL checked directly + unreadable merge-base (rc=128) -> publish-uncertain
def test_local_published_distinct_push_url_and_unreadable_ancestry(tmp_path, monkeypatch):
    fx, iso = tl.make(tmp_path / "distinct")
    other = tmp_path / "distinct" / "other.git"
    git(["clone", "-q", "--bare", str(fx["origin"]), str(other)], tmp_path, check=True)
    git(["remote", "set-url", "--push", "origin", str(other)], fx["root"], check=True)
    # Advance fetch origin with a commit that is NOT on push URL `other`
    extra = fix.main_side(fx, "docs/fetch_only.md", "only on fetch\n")
    git(["fetch", "origin", "main"], fx["root"], check=True)
    ctx = {"root": fx["root"], "default": "main", "remote": "origin", "push_urls": [str(other)], "slug": "plan-a"}
    assert land_local._published(ctx, extra) is False, "must check push URL `other`, never trust fetch mirror"
    # Unreadable merge-base rc=128 -> Stop('publish-uncertain'), never False/retry_push
    real_git = land_local.git
    monkeypatch.setattr(land_local, "git", lambda args, *a, **kw: (128, "", "fatal: bad object") if args and args[0] == "merge-base" else real_git(args, *a, **kw))
    with pytest.raises(land_local.Stop) as exc_info:
        land_local._published({"root": fx["root"], "default": "main", "remote": "origin", "push_urls": [str(fx["origin"])], "slug": "plan-a"}, extra)
    assert exc_info.value.kind == "publish-uncertain"
    # _reconcile_push catches TimeoutExpired on follow-up _tip cleanly
    monkeypatch.setattr(land_local, "_published", lambda _c, _s: False)
    monkeypatch.setattr(land_local, "_tip", lambda _c: (_ for _ in ()).throw(subprocess.TimeoutExpired(["git", "fetch"], 10)))
    with pytest.raises(land_local.Stop) as exc_to:
        land_local.llpub._reconcile_push(land_local, iso["plan_dir"], ctx, "a" * 40, "b" * 40, "", "HTTP 502", auto=True)
    assert exc_to.value.kind == "fetch-failed"


# Adversarial #4 + 78d190494a: rc == 5 wins over deadline/base text; title text never triggers BaseMoved
def test_check_merge_exit_rc5_first_and_terminal_line_only(tmp_path, monkeypatch):
    fx, iso, edge = tp.make(tmp_path / "rc5", monkeypatch)
    edge.helper_exit = 5
    edge.helper_out = 'merge-when-green: checking acme/app#7: title "base commit moved"\nmerge-when-green: MERGE UNCERTAIN x at a; state unknown (deadline expired reading autoMergeRequest)\n'
    out = land_pr.land_pr(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("kind")) == ("land-parked", "merge-uncertain") and len(edge.helper) == 1

    fx2, iso2, edge2 = tp.make(tmp_path / "title", monkeypatch)
    edge2.helper_exit = 1
    edge2.helper_out = 'merge-when-green: checking acme/app#7: title "Fix base commit moved bug"\nmerge-when-green: NO MERGE x: not green: verify=failure\n'
    out2 = land_pr.land_pr(iso2["plan_dir"], auto=True)
    assert (out2["action"], out2.get("kind")) == ("land-parked", "pr-not-merged") and len(edge2.helper) == 1


# Adversarial #5 + 8a4717df77: lazy lpq import, mutex/renew fail-open, post-acquire telemetry error keeps slot
def test_local_publish_lazy_import_mutex_fail_open_and_post_acquire_log(tmp_path, monkeypatch, capsys):
    # 1. Missing land_publish_queue fails open cleanly
    fx1, iso1 = tl.make(tmp_path / "nolpq")
    monkeypatch.setitem(sys.modules, "land_publish_queue", None)
    out1 = land_local.land_local(iso1["plan_dir"], auto=True)
    assert out1["action"] == "landed" and "publish queue unavailable:" in capsys.readouterr().err
    monkeypatch.setitem(sys.modules, "land_publish_queue", lpq)

    # 2. Post-acquisition telemetry OSError keeps slot and does NOT fail open
    fx2, iso2 = tl.make(tmp_path / "logerr")
    real_log = land_local.llpub.rsi.log_event

    def boom_on_pq(pdir, ev, **kw):
        if ev == "land_publish_queue" and kw.get("phase") == "acquired":
            raise OSError("ndjson disk full")
        return real_log(pdir, ev, **kw)

    monkeypatch.setattr(land_local.llpub.rsi, "log_event", boom_on_pq)
    out2 = land_local.land_local(iso2["plan_dir"], auto=True)
    err2 = capsys.readouterr().err
    assert out2["action"] == "landed" and "publish queue unavailable:" not in err2 and "non-fatal" in err2


# 3ede0ceb44: transient HTTP 502 on pre-push fetch retries outside window and lands with 1 push
def test_local_pre_push_fetch_retries_transient_502_then_lands(tmp_path, monkeypatch):
    fx, iso = tl.make(tmp_path / "fetch502")
    real_git, failed, pushes, slept = land_local.git, {"once": False}, [], []

    def flaky_fetch(args, *a, **kw):
        if args and args[0] == "push":
            pushes.append(args)
        if args and args[0] == "fetch" and kw.get("timeout", 999) <= land_local.LOCAL_PUSH_TIMEOUT_S and not failed["once"]:
            failed["once"] = True
            return 128, "", "fatal: unable to access: HTTP 502"
        return real_git(args, *a, **kw)

    monkeypatch.setattr(land_local, "git", flaky_fetch)
    monkeypatch.setattr(land_local, "_sleep", lambda dt: slept.append(dt))
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "landed" and len(pushes) == 1 and len(slept) == 1
