"""LND-06 (S06): warm begin without waiting for a shipping lease, dead-pid lock
takeover, and bounded cleanup of failed or timed-out `git worktree add`.

Split beside ``test_plan_worktree.py`` to stay under the 800-LOC test-file limit.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parent.parent / "plan-builder" / "scripts"))

import article_block as ab  # noqa: E402
import build_plan  # noqa: E402
import lease_guard as lg  # noqa: E402
import plan_worktree as pwt  # noqa: E402
import run  # noqa: E402
import run_state_io as rsi  # noqa: E402
import ship_locks as sl  # noqa: E402
import test_plan_worktree as tpw  # noqa: E402
import worktree as wt  # noqa: E402
from worktree import WorktreeError, git  # noqa: E402


def _second_plan(root, slug):
    spec = {
        "title": f"Plan {slug}",
        "categories": [{"key": "work", "label": "Work"}],
        "items": [{"id": "i1", "title": "I1", "category": "work", "touches": "src/alpha.py"}],
        "phases": [],
        "sessions": [{"id": "s01", "title": "Only", "model": "Opus", "items": ["i1"],
                      "prompt": "edit alpha", "dispatch": {"depends_on": []},
                      "post_session": {"git": "none"}}],
        "infographic": {"type": "phase-journey", "title": "t",
                        "phases": [{"num": 1, "name": "P1", "items": ["i1"]}],
                        "anchor_now": {"name": "a", "tagline": "b"},
                        "anchor_goal": {"name": "c", "tagline": "d"}},
    }
    plan_dir = root / "_plans" / slug
    build_plan.build(spec, plan_dir, project_root=str(root))
    return plan_dir


def _install_fake_git(tmp_path, worktree_add_body):
    """Put a git wrapper ahead of real git that intercepts ONLY `worktree add`."""
    real_git = shutil.which("git")
    assert real_git, "git binary not found"
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    wrapper = fake_bin / "git"
    wrapper.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "worktree" ] && [ "$2" = "add" ]; then\n'
        f"{worktree_add_body}\n"
        "fi\n"
        f'exec "{real_git}" "$@"\n'
    )
    wrapper.chmod(0o755)
    return fake_bin


def test_warm_begin_starts_while_another_plan_holds_shipping_lease(
    tmp_path, monkeypatch, capsys, ssot
):
    """LND-06(a): a verified, already prepared worktree starts without waiting for
    another plan's shipping lease; cold creation still requires the lease."""
    ssot()
    root, plan_a = tpw._begin_fixture(tmp_path)
    plan_b = _second_plan(root, "holder-plan")
    plan_c = _second_plan(root, "cold-plan")
    monkeypatch.setenv("PLAN_EXECUTE_EGRESS_ROOT", str(root))

    # First (cold) begin prepares plan_a's branch + locked worktree.
    run.cmd_begin(plan_a, ["s01"], isolate=True)
    capsys.readouterr()
    run.cmd_release(plan_a)
    capsys.readouterr()

    # Reset s01 back to TODO so plan_a can run a second (warm) begin.
    ab.apply_mutation(plan_a / "PLAN.html", "s01", status="TODO", note=None)

    # Plan B holds the live repo-scoped git: shipping lease.
    res = f"git:{root}"
    sl.acquire_ship_lock(plan_b, res, guarded_timeout=1800, holder_kind=lg.LAND)
    lp = sl._ship_lock_path(plan_b, res)
    before_token = json.loads(lp.read_text())["token"]
    try:
        # Warm begin succeeds while plan B holds the lease, leaving B's lease untouched.
        run.cmd_begin(plan_a, ["s01"], isolate=True)
        payload = json.loads(capsys.readouterr().out)
        assert payload["batch"][0]["id"] == "s01"
        assert json.loads(lp.read_text())["token"] == before_token
        run.cmd_release(plan_a)
        capsys.readouterr()

        # Control: cold worktree creation for plan C still requires the lease and refuses.
        with pytest.raises(rsi.LockError):
            pwt.ensure_plan_worktree(plan_c, project_root=root)
    finally:
        sl.release_ship_lock(plan_b, res)


def test_begin_takes_over_lock_of_dead_pid(tmp_path, monkeypatch, capsys, ssot):
    """Finding stale-lock-after-killed-land-2026-12-02: a stopped land leaves
    .git/plan-locks/<repo>.lock behind with a dead pid; another plan's begin
    takes over the dead lock and proceeds."""
    ssot()
    root, plan_a = tpw._begin_fixture(tmp_path)
    plan_b = _second_plan(root, "taking-plan")
    monkeypatch.setenv("PLAN_EXECUTE_EGRESS_ROOT", str(root))

    # Produce a guaranteed-dead pid on this host.
    exited = subprocess.Popen([sys.executable, "-c", "pass"])
    exited.wait(timeout=10)
    dead_pid = exited.pid

    res = f"git:{root}"
    sl.acquire_ship_lock(plan_a, res, guarded_timeout=1800, holder_kind=lg.LAND)
    lp = sl._ship_lock_path(plan_a, res)
    with lg.mutex(lp):
        info = json.loads(lp.read_text())
        info["pid"] = dead_pid
        lp.write_text(json.dumps(info, indent=2))

    # Cold begin for plan B must take over the dead land lock and succeed.
    run.cmd_begin(plan_b, ["s01"], isolate=True)
    payload = json.loads(capsys.readouterr().out)
    assert payload["batch"][0]["id"] == "s01"
    events = [json.loads(line) for line in (plan_b / "run.ndjson").read_text().splitlines()
              if line.strip()]
    takeovers = [e for e in events if e.get("event") == "shipping_lease_taken_over"]
    assert takeovers and takeovers[-1]["cause"] == "pid-dead"
    run.cmd_release(plan_b)
    capsys.readouterr()


def test_begin_refuses_lock_of_live_pid(tmp_path, monkeypatch, capsys, ssot):
    """Control for stale-lock-after-killed-land-2026-12-02: while the land
    holder pid is alive on this host, another plan's cold begin still refuses."""
    ssot()
    root, plan_a = tpw._begin_fixture(tmp_path)
    plan_b = _second_plan(root, "blocked-plan")
    monkeypatch.setenv("PLAN_EXECUTE_EGRESS_ROOT", str(root))

    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        res = f"git:{root}"
        sl.acquire_ship_lock(plan_a, res, guarded_timeout=1800, holder_kind=lg.LAND)
        lp = sl._ship_lock_path(plan_a, res)
        with lg.mutex(lp):
            info = json.loads(lp.read_text())
            info["pid"] = holder.pid
            info["pid_start"] = lg.pid_start(holder.pid)
            lp.write_text(json.dumps(info, indent=2))
        before_token = info["token"]

        with pytest.raises(SystemExit, match="plan isolation failed"):
            run.cmd_begin(plan_b, ["s01"], isolate=True)
        capsys.readouterr()
        assert json.loads(lp.read_text())["token"] == before_token
    finally:
        holder.kill()
        holder.wait(timeout=10)
        sl.release_ship_lock(plan_a, res)


def test_failed_add_removes_half_tree_and_stale_lock_and_preserves_user_file(
    tmp_path, monkeypatch
):
    """LND-06(b): a timed-out or failed git worktree add removes the half-written
    tree and stale index.lock created by the script, and leaves a user file
    planted beside it untouched."""
    root = tpw._repo(tmp_path)
    plan_dir = tpw._plan(root, "half-tree-plan")
    wt_parent = root / wt.WORKTREE_DIRNAME
    wt_parent.mkdir(parents=True, exist_ok=True)
    user_file = wt_parent / "user-notes.txt"
    user_file.write_text("do not delete this user file\n")

    path = pwt.plan_worktree_path(root, "half-tree-plan")
    admin_dir = root / ".git" / "worktrees" / "half-tree-plan"
    fake_bin = _install_fake_git(
        tmp_path,
        f'mkdir -p "{path}" "{admin_dir}"\n'
        f'echo "half" > "{path}/partial.txt"\n'
        f'echo "gitdir: {admin_dir}" > "{path}/.git"\n'
        f'echo "{path}/.git" > "{admin_dir}/gitdir"\n'
        f'touch "{admin_dir}/index.lock"\n'
        "sleep 5\n",
    )
    monkeypatch.setenv("PATH", f"{fake_bin}:{os.environ['PATH']}")
    monkeypatch.setattr(wt, "GIT_TIMEOUT", 1)
    monkeypatch.setattr(pwt.pwa, "WORKTREE_ADD_TIMEOUT", 1)
    monkeypatch.setattr(pwt.pwa, "LOCK_WAIT_TIMEOUT", 2.0)

    with pytest.raises(WorktreeError):
        pwt.ensure_plan_worktree(plan_dir, project_root=root)

    assert not path.exists(), "half-written worktree directory survived"
    assert not (admin_dir / "index.lock").exists(), "stale index.lock survived"
    assert not admin_dir.exists(), "half-created worktree admin dir survived"
    assert user_file.read_text() == "do not delete this user file\n"


def test_failed_reattach_preserves_existing_branch_and_worktree_registration(
    tmp_path, monkeypatch
):
    """LND-06(b) hardened: a failed re-attach cleans up only the half-written
    attempt and preserves both the existing branch and worktree registration."""
    root = tpw._repo(tmp_path)
    plan_dir = tpw._plan(root, "reattach-plan")
    state = pwt.ensure_plan_worktree(plan_dir, project_root=root)
    path = Path(state["path"])
    branch = state["branch"]

    # Commit real work on the plan branch, then delete the directory by hand.
    (path / "src" / "work.py").write_text("WORK = 1\n")
    git(["add", "src/work.py"], path, check=True)
    git(["commit", "-q", "-m", "session work"], path, check=True)
    committed_sha = git(["rev-parse", f"refs/heads/{branch}"], root, check=True)[1]
    shutil.rmtree(path)
    assert pwt.worktree_entry(root, path) is not None
    assert pwt.is_locked(root, path)

    admin_dir = root / ".git" / "worktrees" / "reattach-plan"
    fake_bin = _install_fake_git(
        tmp_path,
        f'mkdir -p "{path}" "{admin_dir}"\n'
        f'echo "half" > "{path}/partial.txt"\n'
        f'echo "{path}/.git" > "{admin_dir}/gitdir"\n'
        f'touch "{admin_dir}/index.lock"\n'
        "exit 1\n",
    )
    monkeypatch.setenv("PATH", f"{fake_bin}:{os.environ['PATH']}")
    monkeypatch.setattr(pwt.pwa, "LOCK_WAIT_TIMEOUT", 2.0)

    with pytest.raises(WorktreeError):
        pwt.ensure_plan_worktree(plan_dir, project_root=root)

    assert not path.exists(), "partial reattach directory survived"
    assert git(["rev-parse", f"refs/heads/{branch}"], root, check=True)[1] == committed_sha
    assert pwt.worktree_entry(root, path) is not None, "worktree registration was lost"
    assert pwt.is_locked(root, path), "worktree registration lost its lock"


def test_timeout_cleanup_leaves_live_lock_alone(tmp_path, monkeypatch):
    """LND-06(b): when a timed-out git worktree add leaves a live child holding
    index.lock past the wait limit, cleanup keeps the tree and index.lock,
    records the owner, returns a clear error, and a later begin cleans up only
    after the owner has ended."""
    root = tpw._repo(tmp_path)
    plan_dir = tpw._plan(root, "live-lock-plan")
    path = pwt.plan_worktree_path(root, "live-lock-plan")
    admin_dir = root / ".git" / "worktrees" / "live-lock-plan"
    lock_file = admin_dir / "index.lock"
    pid_file = tmp_path / "holder.pid"
    holder_script = tmp_path / "hold_lock.py"
    holder_script.write_text(
        "import os, pathlib, sys, time\n"
        "lock_p, pid_p = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
        "lock_p.parent.mkdir(parents=True, exist_ok=True)\n"
        "f = open(lock_p, 'w')\n"
        "f.write('locked')\n"
        "f.flush()\n"
        "pid_p.write_text(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    launcher = tmp_path / "spawn_holder.py"
    launcher.write_text(
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2], sys.argv[3]],\n"
        "                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
        "                     stderr=subprocess.DEVNULL, start_new_session=True)\n"
        "time.sleep(10)\n"
    )
    fake_bin = _install_fake_git(
        tmp_path,
        f'mkdir -p "{path}" "{admin_dir}"\n'
        f'echo "half" > "{path}/partial.txt"\n'
        f'echo "{path}/.git" > "{admin_dir}/gitdir"\n'
        f'"{sys.executable}" "{launcher}" "{holder_script}" "{lock_file}" "{pid_file}"\n'
        "exit 1\n",
    )
    orig_path = os.environ["PATH"]
    monkeypatch.setenv("PATH", f"{fake_bin}:{orig_path}")
    monkeypatch.setattr(wt, "GIT_TIMEOUT", 1)
    monkeypatch.setattr(pwt.pwa, "WORKTREE_ADD_TIMEOUT", 1)
    monkeypatch.setattr(pwt.pwa, "LOCK_WAIT_TIMEOUT", 0.5)

    holder_pid = None
    try:
        with pytest.raises(WorktreeError, match="index.lock"):
            pwt.ensure_plan_worktree(plan_dir, project_root=root)

        holder_pid = int(pid_file.read_text().strip())
        assert lock_file.exists(), "live index.lock was deleted"
        assert path.is_dir(), "tree was deleted while live lock holder ran"
        owner_file = pwt.plan_state_dir(root, "live-lock-plan") / "worktree_add_pending_cleanup.json"
        assert owner_file.is_file(), "owner record file was not created"
        owner_rec = json.loads(owner_file.read_text())
        assert holder_pid in owner_rec["owner_pids"]

        # Restore real git PATH; while the holder still lives, a later begin still refuses.
        monkeypatch.setenv("PATH", orig_path)
        with pytest.raises(WorktreeError, match="index.lock"):
            pwt.ensure_plan_worktree(plan_dir, project_root=root)
        assert lock_file.exists() and path.is_dir()

        # Once the holder ends, a later begin cleans up and succeeds.
        os.kill(holder_pid, signal.SIGTERM)
        for _ in range(50):
            try:
                os.kill(holder_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        holder_pid = None

        state = pwt.ensure_plan_worktree(plan_dir, project_root=root)
        assert not owner_file.exists()
        assert not lock_file.exists()
        assert Path(state["path"]).is_dir()
        assert pwt.is_locked(root, Path(state["path"]))
    finally:
        if holder_pid is not None:
            try:
                os.kill(holder_pid, signal.SIGKILL)
            except OSError:
                pass


def test_failed_add_preserves_foreign_worktree_created_during_add(tmp_path, monkeypatch):
    """Finding 1: a foreign worktree added by another process during the failed
    add window keeps its directory, admin dir, and git status intact."""
    root = tpw._repo(tmp_path)
    plan_dir = tpw._plan(root, "plan-add-fails")
    foreign_wt = tmp_path / "foreign-wt"

    def fake_exec_add(_argv, r):
        git(["worktree", "add", "-b", "foreign-branch", str(foreign_wt), "HEAD"], r, check=True)
        (foreign_wt / "staged.txt").write_text("foreign change\n")
        git(["add", "staged.txt"], foreign_wt, check=True)
        return 1, "", "simulated add failure", 0, False

    monkeypatch.setattr(pwt.pwa, "_exec_add", fake_exec_add)
    monkeypatch.setattr(pwt.pwa, "LOCK_WAIT_TIMEOUT", 1.0)

    with pytest.raises(WorktreeError):
        pwt.ensure_plan_worktree(plan_dir, project_root=root)

    foreign_admin = root / ".git" / "worktrees" / "foreign-wt"
    assert foreign_admin.is_dir(), "foreign worktree admin dir was deleted"
    rc, out, err = git(["status", "--porcelain"], foreign_wt)
    assert rc == 0, f"foreign worktree git status failed: {err}"
    assert "A  staged.txt" in out


def test_failed_add_does_not_delete_main_index_lock_during_commit(tmp_path, monkeypatch):
    """Finding 2: cleanup never touches the main checkout's .git/index.lock while
    a real git commit holds it during a pre-commit hook."""
    root = tpw._repo(tmp_path)
    plan_dir = tpw._plan(root, "main-lock-plan")
    tracked = root / "tracked.txt"
    tracked.write_text("v1\n")
    git(["add", "tracked.txt"], root, check=True)
    git(["commit", "-qm", "seed tracked"], root, check=True)
    tracked.write_text("v2\n")
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nsleep 3\n")
    hook.chmod(0o755)

    commit_holder = {}
    main_lock = root / ".git" / "index.lock"

    def fake_exec_add(_argv, r):
        proc = subprocess.Popen(
            ["git", "commit", "-qam", "user commit"],
            cwd=str(r), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        commit_holder["proc"] = proc
        deadline = time.monotonic() + 5.0
        while not main_lock.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert main_lock.exists(), "git commit did not create .git/index.lock"
        return 1, "", "simulated add failure", 0, False

    monkeypatch.setattr(pwt.pwa, "_exec_add", fake_exec_add)
    monkeypatch.setattr(pwt.pwa, "LOCK_WAIT_TIMEOUT", 1.0)

    try:
        with pytest.raises(WorktreeError):
            pwt.ensure_plan_worktree(plan_dir, project_root=root)
        proc = commit_holder["proc"]
        assert proc.poll() is None, "user commit already exited before assertion"
        assert main_lock.exists(), "main .git/index.lock was deleted by cleanup"
        out, err = proc.communicate(timeout=10)
        assert proc.returncode == 0, f"user git commit failed: {out} {err}"
    finally:
        proc = commit_holder.get("proc")
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_exec_add_kills_child_when_caller_receives_sigterm(tmp_path):
    """Finding 3: SIGTERM to the caller's process group reaps the git worktree
    add child instead of leaving it orphaned."""
    root = tpw._repo(tmp_path)
    pid_file = tmp_path / "child.pid"
    caller_code = (
        f"import pathlib, sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
        "import plan_worktree_add as pwa; "
        f"pwa._exec_add(['/bin/sh', '-c', 'echo $$ > {pid_file}; exec sleep 30'], pathlib.Path({str(root)!r}))"
    )
    caller = subprocess.Popen(
        [sys.executable, "-c", caller_code],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    )
    child_pid = None
    try:
        deadline = time.monotonic() + 5.0
        while (not pid_file.exists() or not pid_file.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        child_pid = int(pid_file.read_text().strip())

        os.killpg(caller.pid, signal.SIGTERM)
        caller.wait(timeout=5)

        dead = False
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                dead = True
                break
            time.sleep(0.05)
        assert dead, f"child pid {child_pid} was orphaned after caller SIGTERM"
        child_pid = None
    finally:
        if caller.poll() is None:
            caller.kill()
            caller.wait(timeout=5)
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except OSError:
                pass


def test_warm_begin_refuses_when_same_plan_holds_live_land_lease(tmp_path, monkeypatch, capsys, ssot):
    """Finding 6: warm begin refuses when this SAME plan holds a live land lease,
    while still succeeding when ANOTHER plan holds a live land lease."""
    ssot()
    root, plan_a = tpw._begin_fixture(tmp_path)
    plan_b = _second_plan(root, "other-live-land")
    monkeypatch.setenv("PLAN_EXECUTE_EGRESS_ROOT", str(root))

    run.cmd_begin(plan_a, ["s01"], isolate=True)
    capsys.readouterr()
    run.cmd_release(plan_a)
    capsys.readouterr()
    ab.apply_mutation(plan_a / "PLAN.html", "s01", status="TODO", note=None)

    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    res = f"git:{root}"
    try:
        sl.acquire_ship_lock(plan_a, res, guarded_timeout=1800, holder_kind=lg.LAND)
        lp = sl._ship_lock_path(plan_a, res)
        with lg.mutex(lp):
            info = json.loads(lp.read_text())
            info["pid"] = holder.pid
            info["pid_start"] = lg.pid_start(holder.pid)
            lp.write_text(json.dumps(info, indent=2))

        with pytest.raises(rsi.LockError):
            pwt.ensure_plan_worktree(plan_a, project_root=root)

        # Clean up plan_a's simulated live lease and acquire one for plan_b instead.
        lp.unlink(missing_ok=True)
        sl.acquire_ship_lock(plan_b, res, guarded_timeout=1800, holder_kind=lg.LAND)
        with lg.mutex(lp):
            info = json.loads(lp.read_text())
            info["pid"] = holder.pid
            info["pid_start"] = lg.pid_start(holder.pid)
            lp.write_text(json.dumps(info, indent=2))

        state = pwt.ensure_plan_worktree(plan_a, project_root=root)
        assert state["branch"] == pwt.plan_branch(pwt.plan_slug(plan_a))
    finally:
        holder.kill()
        holder.wait(timeout=5)
        sl._ship_lock_path(plan_a, res).unlink(missing_ok=True)


def test_pending_cleanup_restores_reattach_backup(tmp_path, monkeypatch):
    """Finding 7: on a failed re-attach with a busy lock, the backup of the
    original worktree registration is recorded in the marker and restored by
    cleanup_pending once the lock holder ends."""
    root = tpw._repo(tmp_path)
    slug = "reattach-busy-plan"
    plan_dir = tpw._plan(root, slug)
    state = pwt.ensure_plan_worktree(plan_dir, project_root=root)
    path = Path(state["path"])
    orig_admin = root / ".git" / "worktrees" / slug
    marker_file = orig_admin / "reflog-marker.txt"
    marker_file.write_text("original-registration\n")

    shutil.rmtree(path)
    lock_file = orig_admin / "index.lock"
    pid_file = tmp_path / "reattach-holder.pid"
    holder_script = tmp_path / "hold_reattach_lock.py"
    holder_script.write_text(
        "import os, pathlib, sys, time\n"
        "lock_p, pid_p = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
        "lock_p.parent.mkdir(parents=True, exist_ok=True)\n"
        "f = open(lock_p, 'w')\n"
        "f.write('locked')\n"
        "f.flush()\n"
        "pid_p.write_text(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    launcher = tmp_path / "spawn_reattach_holder.py"
    launcher.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2], sys.argv[3]],\n"
        "                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
        "                 stderr=subprocess.DEVNULL, start_new_session=True)\n"
        "time.sleep(0.3)\n"
    )
    fake_bin = _install_fake_git(
        tmp_path,
        f'mkdir -p "{path}" "{orig_admin}"\n'
        f'echo "half" > "{path}/partial.txt"\n'
        f'echo "{path}/.git" > "{orig_admin}/gitdir"\n'
        f'"{sys.executable}" "{launcher}" "{holder_script}" "{lock_file}" "{pid_file}"\n'
        "exit 1\n",
    )
    orig_path = os.environ["PATH"]
    monkeypatch.setenv("PATH", f"{fake_bin}:{orig_path}")
    monkeypatch.setattr(pwt.pwa, "LOCK_WAIT_TIMEOUT", 0.5)

    holder_pid = None
    try:
        with pytest.raises(WorktreeError, match="index.lock"):
            pwt.ensure_plan_worktree(plan_dir, project_root=root)

        holder_pid = int(pid_file.read_text().strip())
        pending = pwt.pwa.pending_cleanup_path(root, slug)
        rec = json.loads(pending.read_text())
        assert rec.get("reattach_backup") and len(rec["reattach_backup"]) == 2
        assert Path(rec["reattach_backup"][1]).is_dir()

        os.kill(holder_pid, signal.SIGTERM)
        for _ in range(50):
            try:
                os.kill(holder_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        holder_pid = None

        monkeypatch.setenv("PATH", orig_path)
        pwt.pwa.cleanup_pending(root, slug)

        assert not pending.exists()
        assert not path.exists()
        assert marker_file.read_text() == "original-registration\n"
        assert pwt.worktree_entry(root, path) is not None
        assert pwt.is_locked(root, path)
        assert not list((root / ".git").glob(".reattach-bak-*"))
    finally:
        if holder_pid is not None:
            try:
                os.kill(holder_pid, signal.SIGKILL)
            except OSError:
                pass


def test_cleanup_pending_refuses_when_worktree_or_branch_recreated(tmp_path, monkeypatch):
    """Rule 4 (identity check): if the owner removes the failed path and recreates
    the worktree/branch at the same path before the next begin, cleanup_pending
    refuses naming the marker path and preserves the folder, uncommitted files,
    branch, and marker."""
    root = tpw._repo(tmp_path)
    slug = "p1"
    plan_dir = tpw._plan(root, slug)
    path = pwt.plan_worktree_path(root, slug)
    admin_dir = root / ".git" / "worktrees" / slug
    lock_file = admin_dir / "index.lock"
    pid_file = tmp_path / "p1-holder.pid"
    holder_script = tmp_path / "hold_p1_lock.py"
    holder_script.write_text(
        "import os, pathlib, sys, time\n"
        "lock_p, pid_p = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
        "lock_p.parent.mkdir(parents=True, exist_ok=True)\n"
        "f = open(lock_p, 'w')\n"
        "f.write('locked')\n"
        "f.flush()\n"
        "pid_p.write_text(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    launcher = tmp_path / "spawn_p1_holder.py"
    launcher.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2], sys.argv[3]],\n"
        "                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
        "                 stderr=subprocess.DEVNULL, start_new_session=True)\n"
        "time.sleep(0.3)\n"
    )
    fake_bin = _install_fake_git(
        tmp_path,
        f'mkdir -p "{path}" "{admin_dir}"\n'
        f'echo "half" > "{path}/partial.txt"\n'
        f'echo "{path}/.git" > "{admin_dir}/gitdir"\n'
        f'"{sys.executable}" "{launcher}" "{holder_script}" "{lock_file}" "{pid_file}"\n'
        "exit 1\n",
    )
    orig_path = os.environ["PATH"]
    monkeypatch.setenv("PATH", f"{fake_bin}:{orig_path}")
    monkeypatch.setattr(pwt.pwa, "LOCK_WAIT_TIMEOUT", 0.5)

    holder_pid = None
    try:
        with pytest.raises(WorktreeError, match="index.lock"):
            pwt.ensure_plan_worktree(plan_dir, project_root=root)

        holder_pid = int(pid_file.read_text().strip())
        marker = pwt.pwa.pending_cleanup_path(root, slug)
        assert marker.is_file()

        os.kill(holder_pid, signal.SIGTERM)
        for _ in range(50):
            try:
                os.kill(holder_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        holder_pid = None

        # Owner manually removes the partial tree and recreates the worktree + branch.
        monkeypatch.setenv("PATH", orig_path)
        shutil.rmtree(path)
        shutil.rmtree(admin_dir, ignore_errors=True)
        git(["worktree", "add", "-b", f"plan/{slug}", str(path), "HEAD"], root, check=True)
        (path / "mine.txt").write_text("owner commit\n")
        git(["add", "mine.txt"], path, check=True)
        git(["commit", "-qm", "owner work"], path, check=True)
        (path / "uncommitted.txt").write_text("owner wip\n")

        with pytest.raises(WorktreeError) as exc_info:
            pwt.pwa.cleanup_pending(root, slug)
        assert str(marker) in str(exc_info.value)

        assert marker.is_file(), "stale marker was deleted on identity mismatch"
        assert path.is_dir(), "recreated worktree folder was deleted"
        assert (path / "uncommitted.txt").read_text() == "owner wip\n"
        assert (path / "mine.txt").read_text() == "owner commit\n"
        rc, _, _ = git(["rev-parse", "--verify", f"refs/heads/plan/{slug}"], root)
        assert rc == 0, "recreated plan/p1 branch was deleted"
    finally:
        if holder_pid is not None:
            try:
                os.kill(holder_pid, signal.SIGKILL)
            except OSError:
                pass
