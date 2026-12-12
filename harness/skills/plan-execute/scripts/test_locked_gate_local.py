"""S02 local gate side of locked checks: a fresh gate environment and bytecode folder
per local run, one gate cache per plan, and the plan lifecycle locks and tombstone.

Moved out of test_locked_checks.py (800-line test file limit); it reuses that file's
plan fixture and its autouse fixtures.

Run: scripts/pytest-m skills/plan-execute/scripts/test_locked_gate_local.py -q
"""
import fcntl
import os
from pathlib import Path
from typing import Any

import pytest

import locked_checks as lc
import uv_envs
from test_locked_checks import _clean_git_env, _gate_env, _no_temp_roots, _phash, _plan  # noqa: F401 (autouse fixtures)


def _mark_env_gate(root, out, plant=True):
    """A local argv gate that records its uv env and, as uv does under umask 002, makes a
    0775 folder and a file inside the gate environment and the bytecode folder."""
    body = ('echo "$PYTHONPYCACHEPREFIX|$UV_PROJECT_ENVIRONMENT|$UV_CACHE_DIR" > "$0"'
            + ('; mkdir -p "$UV_PROJECT_ENVIRONMENT/lib" && echo x > "$UV_PROJECT_ENVIRONMENT/lib/'
               'planted.pth" && echo x > "$PYTHONPYCACHEPREFIX/planted.pyc"' if plant else ""))
    return {"name": "gate:mark", "kind": "argv", "cwd": str(root), "argv": ["sh", "-c", body, str(out)]}


def test_a_locked_sessions_gate_gets_a_fresh_empty_bytecode_cache(tmp_path):
    """Two consecutive LOCAL gate runs under umask 002: each starts from an empty gate
    environment and an empty bytecode folder under <base>/gate-pycache (inside the uv base),
    every folder 0o700; what the first run left (bytecode, a .pth) is gone."""
    import verify_pass as vp
    plan_dir, root, _ = _plan(tmp_path)
    out = tmp_path / "env.txt"
    old = os.umask(0o002)
    try:
        seen = []
        for _ in range(2):
            assert vp.run_argv(plan_dir, "s01", _mark_env_gate(root, out), dry_run=False)["returncode"] == 0
            seen.append([Path(x) for x in out.read_text().strip().split("|")])
            pyc, venv = seen[-1][:2]
            assert (pyc / "planted.pyc").is_file() and (venv / "lib" / "planted.pth").is_file()
            assert (venv / "lib").stat().st_mode & 0o777 == 0o775   # what uv leaves behind
        with lc.local_gate(plan_dir, "s01", cwd=root) as env:   # a third run, seen from inside
            pyc, venv = Path(env["PYTHONPYCACHEPREFIX"]), Path(env["UV_PROJECT_ENVIRONMENT"])
            assert venv == seen[1][1] and not list(venv.iterdir()) and not list(pyc.iterdir())
            assert not seen[0][0].exists() and not seen[1][0].exists()   # old bytecode gone
            base = lc.uv_venv_base(plan_dir, "s01")
            assert pyc.parent == base / "gate-pycache" and pyc.is_relative_to(base)
            for d in (venv, pyc, pyc.parent):
                assert d.stat().st_mode & 0o777 == 0o700
    finally:
        os.umask(old)
    assert seen[0][0] != seen[1][0]


# --------------------------------------------------------------------------
# The plan lifecycle protocol: one gate cache per plan, locks, the tombstone
# --------------------------------------------------------------------------
def _locks(tmp_path):
    d = tmp_path / "uv-venvs" / "locks"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def test_one_gate_cache_per_plan_is_shared_by_its_sessions_only(tmp_path):
    """Two sessions of one plan share <root>/gate-cache/<plan hash>; another plan gets its
    own; worker caches stay one per session. ensure_gate_uv_roots creates that folder."""
    plan_dir, root, _ = _plan(tmp_path)
    (tmp_path / "two").mkdir()
    plan2, _, _ = _plan(tmp_path / "two")
    gate = {sid: lc.uv_cache_dir(plan_dir, sid, role="gate") for sid in ("s01", "s02")}
    assert gate["s01"] == gate["s02"] == tmp_path / "uv-venvs" / "gate-cache" / _phash(plan_dir)
    assert lc.uv_cache_dir(plan2, "s01", role="gate") == tmp_path / "uv-venvs" / "gate-cache" / _phash(plan2)
    assert _phash(plan2) != _phash(plan_dir)
    assert lc.uv_cache_dir(plan_dir, "s01", role="worker") != lc.uv_cache_dir(plan_dir, "s02", role="worker")
    made = [lc.ensure_gate_uv_roots(plan_dir, sid)[1] for sid in ("s01", "s02")]
    assert made == [gate["s01"]] * 2 and gate["s01"].stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("holder,refused", [("plan-exclusive", True), ("session-exclusive", True),
                                            ("plan-shared", False)])
def test_a_held_plan_or_session_lock_is_indeterminate(tmp_path, holder, refused):
    """A teardown holding the plan lock exclusive, or another gate run holding the session
    lock, makes the gate indeterminate and it never runs. The positive control: another
    session's gate holding the plan lock SHARED does not stop this one, which then takes
    its own session lock (the file stays: lock files are never deleted)."""
    import verify_pass as vp
    plan_dir, root, marker = _plan(tmp_path)
    key = lc.uv_venv_base(plan_dir, "s01").name
    name = f"{_phash(plan_dir)}.lock" if holder.startswith("plan") else f"{key}.lock"
    fd = os.open(_locks(tmp_path) / name, os.O_RDWR | os.O_CREAT, 0o600)
    g = {"name": "gate:mark", "kind": "argv", "cwd": str(root), "argv": ["sh", "-c", f"touch '{marker}'"]}
    try:
        fcntl.flock(fd, fcntl.LOCK_SH if holder == "plan-shared" else fcntl.LOCK_EX)
        res = vp.run_argv(plan_dir, "s01", g, dry_run=False)
    finally:
        os.close(fd)
    if refused:
        assert res["returncode"] is None and res["error"] == "lock-refused" and not marker.exists()
        assert "another gate run or a teardown holds the gate environment" in res["stderr"]
    else:
        assert res["returncode"] == 0 and marker.exists()
        assert (_locks(tmp_path) / f"{key}.lock").stat().st_mode & 0o777 == 0o600


def test_a_local_gate_holding_both_locks_completes_its_setup(tmp_path):
    """The gate preparation holds the plan lock shared and the session lock exclusive, and
    still creates the gate folders, the plan's gate cache and owner.json: it calls the
    internal helper, never the public one (a second LOCK_EX would refuse, errno 35)."""
    import verify_pass as vp
    plan_dir, root, marker = _plan(tmp_path)
    base = lc.uv_venv_base(plan_dir, "s01")
    assert not base.exists()
    g = {"name": "gate:mark", "kind": "argv", "cwd": str(root), "argv": ["sh", "-c", f"touch '{marker}'"]}
    res = vp.run_argv(plan_dir, "s01", g, dry_run=False)
    assert res["returncode"] == 0 and marker.exists(), res
    assert (base / "owner.json").is_file() and (base / "gate").is_dir()
    assert (tmp_path / "uv-venvs" / "gate-cache" / _phash(plan_dir)).is_dir()
    locks = tmp_path / "uv-venvs" / "locks"
    assert locks.stat().st_mode & 0o777 == 0o700
    for name in (f"{_phash(plan_dir)}.lock", f"{base.name}.lock"):
        assert (locks / name).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("call", ["ensure_gate", "ensure_worker", "local_gate", "run_argv"])
def test_a_tombstone_refuses_every_setup_and_names_the_fix(tmp_path, call):
    """While <root>/locks/<plan hash>.retired exists (teardown wrote it), every setup
    refuses and creates nothing. The refusal names the tombstone, the teardown time and
    the fix, because `run.py redispatch` can re-run a session of a landed plan."""
    import verify_pass as vp
    from datetime import datetime, timezone
    plan_dir, root, marker = _plan(tmp_path)
    stone = _locks(tmp_path) / f"{_phash(plan_dir)}.retired"
    stone.write_text("{}")
    base = lc.uv_venv_base(plan_dir, "s01")
    if call == "run_argv":
        g = {"name": "gate:mark", "kind": "argv", "cwd": str(root), "argv": ["sh", "-c", f"touch '{marker}'"]}
        res = vp.run_argv(plan_dir, "s01", g, dry_run=False)
        assert res["returncode"] is None and res["error"] == "lock-refused" and not marker.exists()
        msg = res["stderr"]
    else:
        fn = {"ensure_gate": lc.ensure_gate_uv_roots, "ensure_worker": lc.ensure_worker_uv_roots,
              "local_gate": _gate_env}[call]
        with pytest.raises(lc.LockRefused) as e:
            fn(plan_dir, "s01")
        msg = str(e.value)
    when = datetime.fromtimestamp(stone.stat().st_mtime, timezone.utc).isoformat()
    assert stone.name in msg and when in msg and "remove the tombstone" in msg
    assert not base.exists() and not (tmp_path / "uv-venvs" / "gate-cache").exists()


@pytest.mark.parametrize("cirun,lane", [([[75, "lane_unavailable"]], "local-fallback"),
                                        ([[1, "tests_failed"]], "local-rerun"),
                                        ([[0, "passed"]], "remote")])
def test_only_a_local_run_of_a_remote_gate_gets_the_preparation(tmp_path, monkeypatch, cirun, lane):
    """A `remote` gate whose lane falls back (exit 75) or whose AWS failure is re-run
    locally gets the gate preparation (gate env, bytecode folder under gate-pycache). An
    AWS success takes no lock and touches no folder: it passes while a teardown holds the
    plan lock exclusive, and the session's uv base is never created."""
    from test_land_remote_gate import calls, fakes
    import verify_pass as vp
    plan_dir, root, _ = _plan(tmp_path)
    b = fakes(tmp_path, monkeypatch, cirun)
    out = tmp_path / "env.txt"
    g = {**_mark_env_gate(root, out, plant=False), "remote": "unit", "timeout": 120,
         "remote_rerun_local": True}
    base = lc.uv_venv_base(plan_dir, "s01")
    fd = os.open(_locks(tmp_path) / f"{_phash(plan_dir)}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if lane == "remote":
            fcntl.flock(fd, fcntl.LOCK_EX)   # a teardown in progress
        res = vp.run_argv(plan_dir, "s01", g, dry_run=False)
    finally:
        os.close(fd)
    assert len(calls(b)) == 1 and res["lane"] == lane and res["returncode"] == 0, res
    if lane == "remote":
        assert not out.exists() and not base.exists()
        assert not (tmp_path / "uv-venvs" / "gate-cache").exists()
        return
    pyc, venv, cache = (Path(x) for x in out.read_text().strip().split("|"))
    assert venv == lc.uv_venv_path(plan_dir, "s01", cwd=root, role="gate")
    assert pyc.parent == base / "gate-pycache" and (base / "owner.json").is_file()
    assert cache == tmp_path / "uv-venvs" / "gate-cache" / _phash(plan_dir)


def _spelling(plan_dir, how):
    """Another spelling of the SAME plan folder, or None where this host has none (Linux:
    no firmlink, a case-sensitive volume). Never compared with tempfile.gettempdir()."""
    p = str(Path(plan_dir).resolve())
    alt = {"plain": p, "firmlink": "/System/Volumes/Data" + p,
           "case": str(Path(p).parent / Path(p).name.swapcase())}[how]
    try:
        return alt if os.path.samefile(alt, p) else None
    except OSError:
        return None


@pytest.mark.parametrize("how", ["plain", "firmlink", "case"])
@pytest.mark.parametrize("call", ["hash", "ensure_gate", "ensure_worker", "local_gate", "busy"])
def test_every_spelling_of_a_plan_folder_is_one_plan(tmp_path, how, call):
    """The plan hash names the tombstone, the plan lock and the gate cache, so it comes from
    the folder, not the text: a firmlink (/System/Volumes/Data) or case spelling of the plan
    folder gets the plain spelling's hash, is refused by the plain spelling's tombstone, and
    cannot take the plan lock shared while a teardown holds it exclusive."""
    plan_dir, _, _ = _plan(tmp_path)
    alt = _spelling(plan_dir, how)
    if alt is None:
        pytest.skip(f"no {how} spelling of a folder on this host")
    assert uv_envs.plan_hash(alt) == uv_envs.plan_hash(plan_dir) == _phash(plan_dir)
    if call == "hash":
        assert lc.uv_venv_base(alt, "s01") == lc.uv_venv_base(plan_dir, "s01")
        return
    fd = os.open(_locks(tmp_path) / f"{_phash(plan_dir)}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if call == "busy":
            fcntl.flock(fd, fcntl.LOCK_EX)   # a teardown of the plain spelling
            want = "a gate run or a teardown holds this plan's uv environment"
            fn = lc.ensure_gate_uv_roots
        else:
            (_locks(tmp_path) / f"{_phash(plan_dir)}.retired").write_text("{}")
            want = "remove the tombstone"
            fn = {"ensure_gate": lc.ensure_gate_uv_roots, "ensure_worker": lc.ensure_worker_uv_roots,
                  "local_gate": _gate_env}[call]
        with pytest.raises(lc.LockRefused, match=want):
            fn(alt, "s01")
    finally:
        os.close(fd)
    assert not lc.uv_venv_base(plan_dir, "s01").exists()


@pytest.mark.parametrize("fault", ["mkstemp", "link"])
def test_an_owner_marker_write_error_is_indeterminate(tmp_path, monkeypatch, fault):
    """A storage error while writing owner.json (no space at the temp file, an I/O error at
    the link) is LockRefused naming the marker: run_argv records an indeterminate
    lock-refused result, the gate never runs, and no partial marker or temp file stays."""
    import errno
    import tempfile
    import verify_pass as vp
    plan_dir, root, marker = _plan(tmp_path)
    base = lc.uv_venv_base(plan_dir, "s01")

    def boom(*a, **k):
        raise OSError(errno.ENOSPC if fault == "mkstemp" else errno.EIO, f"injected {fault}")
    if fault == "mkstemp":
        real = tempfile.mkstemp
        monkeypatch.setattr(uv_envs.tempfile, "mkstemp",
                            lambda *a, **k: boom() if k.get("prefix") == ".owner." else real(*a, **k))
    else:
        real_link = os.link
        monkeypatch.setattr(uv_envs.os, "link",
                            lambda s, d, *a, **k: boom() if Path(d).name == "owner.json" else real_link(s, d, *a, **k))
    g = {"name": "gate:mark", "kind": "argv", "cwd": str(root), "argv": ["sh", "-c", f"touch '{marker}'"]}
    res = vp.run_argv(plan_dir, "s01", g, dry_run=False)
    assert res["returncode"] is None and res["error"] == "lock-refused" and not marker.exists(), res
    assert str(base / "owner.json") in res["stderr"] and f"injected {fault}" in res["stderr"]
    assert not (base / "owner.json").exists() and not list(base.glob(".owner.*"))


# --------------------------------------------------------------------------
# s03 pre-work: three fail-open paths carried from the s02 review (C1, C3, C4)
# --------------------------------------------------------------------------
@pytest.mark.parametrize("fault", ["open", "getpath"])
def test_a_plan_folder_that_cannot_be_read_is_refused_not_renamed(tmp_path, monkeypatch, fault):
    """C1: when open() or F_GETPATH fails on an EXISTING plan folder, its identity is
    unknown; using the caller's spelling would give a case alias another lock and
    tombstone name. LockRefused names the folder and the cause. A missing folder keeps
    its old answer (known positive)."""
    import errno
    import fcntl as fc
    plan_dir, _, _ = _plan(tmp_path)
    want = str(Path(plan_dir).resolve())
    missing = Path(plan_dir) / "gone" / "Deeper"
    assert uv_envs.folder_identity(missing) == str(Path(uv_envs.folder_identity(plan_dir), "gone", "Deeper"))
    if fault == "getpath" and getattr(fc, "F_GETPATH", None) is None:
        pytest.skip("no F_GETPATH on this host")
    real_open, real_fcntl = os.open, fc.fcntl

    def bad_open(p, *a, **k):
        if str(p) == want:
            raise OSError(errno.EACCES, "injected open", str(p))
        return real_open(p, *a, **k)

    def bad_fcntl(fd, cmd, *a):
        if cmd == fc.F_GETPATH:
            raise OSError(errno.EBADF, "injected getpath")
        return real_fcntl(fd, cmd, *a)
    if fault == "open":
        monkeypatch.setattr(os, "open", bad_open)
    else:
        monkeypatch.setattr(fc, "fcntl", bad_fcntl)
    with pytest.raises(lc.LockRefused, match=f"injected {fault}") as e:
        uv_envs.plan_hash(plan_dir)
    assert want in str(e.value)


def test_a_manifest_gone_after_the_lane_was_chosen_is_refused(tmp_path, monkeypatch):
    """C3: run_argv decides the session is locked, then the manifest vanishes before the
    local preparation. The gate must not run with an empty environment and no wipe: the
    locked decision is carried in, and the vanished plan is an indeterminate refusal.
    A session that is not locked still yields an empty environment (known positive)."""
    import review_context as rvs
    import verify_pass as vp
    plan_dir, root, marker = _plan(tmp_path)
    real = rvs.declared_env

    def vanish(*a, **k):   # runs after run_argv read is_locked, before the lane is entered
        (Path(plan_dir) / "manifest.json").unlink()
        return real(*a, **k)
    monkeypatch.setattr(rvs, "declared_env", vanish)
    g = {"name": "gate:mark", "kind": "argv", "cwd": str(root), "argv": ["sh", "-c", f"touch '{marker}'"]}
    res = vp.run_argv(plan_dir, "s01", g, dry_run=False)
    assert res["returncode"] is None and res["error"] == "lock-refused" and not marker.exists(), res
    assert "manifest" in res["stderr"]
    with lc.local_gate(plan_dir, "s01", cwd=root, locked=False) as env:
        assert env == {}


@pytest.mark.parametrize("fault", ["flock", "fchmod", "lstat", "mkdtemp"])
def test_a_storage_error_in_the_gate_setup_is_indeterminate(tmp_path, monkeypatch, fault):
    """C4: an OSError from the lock (flock ENOLCK, fchmod EPERM), the tombstone check
    (lstat EACCES) or the bytecode folder (mkdtemp ENOSPC) is an indeterminate
    lock-refused result naming the path and the cause, never a raw crash of run_argv."""
    import errno
    import tempfile
    import verify_pass as vp
    plan_dir, root, marker = _plan(tmp_path)
    locks = tmp_path / "uv-venvs" / "locks"
    lock_fds = set()
    real: dict[str, Any] = {"open": os.open, "flock": fcntl.flock, "fchmod": os.fchmod,
                            "lstat": os.lstat, "mkdtemp": tempfile.mkdtemp}

    def boom(code, where):
        raise OSError(code, f"injected {fault}", where)

    def track_open(p, *a, **k):
        fd = real["open"](p, *a, **k)
        if Path(str(p)).parent == locks:
            lock_fds.add(fd)
        return fd
    monkeypatch.setattr(os, "open", track_open)
    if fault == "flock":
        monkeypatch.setattr(fcntl, "flock", lambda fd, op: boom(errno.ENOLCK, None) if fd in lock_fds
                            else real["flock"](fd, op))
        where = str(locks)
    elif fault == "fchmod":
        monkeypatch.setattr(os, "fchmod", lambda fd, m: boom(errno.EPERM, None) if fd in lock_fds
                            else real["fchmod"](fd, m))
        where = str(locks)
    elif fault == "lstat":
        monkeypatch.setattr(os, "lstat", lambda p, *a, **k: boom(errno.EACCES, str(p))
                            if str(p).endswith(".retired") else real["lstat"](p, *a, **k))
        where = f"{_phash(plan_dir)}.retired"
    else:
        monkeypatch.setattr(tempfile, "mkdtemp", lambda *a, **k: boom(errno.ENOSPC, str(k.get("dir")))
                            if "gate-pycache" in str(k.get("dir")) else real["mkdtemp"](*a, **k))
        where = "gate-pycache"
    g = {"name": "gate:mark", "kind": "argv", "cwd": str(root), "argv": ["sh", "-c", f"touch '{marker}'"]}
    res = vp.run_argv(plan_dir, "s01", g, dry_run=False)
    assert res["returncode"] is None and res["error"] == "lock-refused" and not marker.exists(), res
    assert f"injected {fault}" in res["stderr"] and where in res["stderr"], res["stderr"]
