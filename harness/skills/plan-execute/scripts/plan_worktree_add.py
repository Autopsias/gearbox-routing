"""Safe `git worktree add` execution, timeout reaping, and bounded cleanup (LND-06).

Split out of ``plan_worktree.py`` to keep that module under the 500-LOC bound.

Invariants:
  * ``git worktree add`` runs in its own process group so a timeout can reap
    the git parent and its children together.
  * Before removing any ``index.lock`` or half-written directory, we wait up to
    ``LOCK_WAIT_TIMEOUT`` for the process group and any live lock holder to end.
  * We NEVER remove an ``index.lock`` while a live process holds it (or when
    liveness cannot be verified — fail closed). Instead we keep the tree and
    lock, record the owner in ``$GIT_COMMON_DIR/plan-state/<slug>/
    worktree_add_pending_cleanup.json``, and let a later ``begin`` clean up
    only after the owner has ended.
  * Cleanup removes ONLY paths this call created: a user file planted beside
    the worktree or a pre-existing ``index.lock`` is never touched.
  * A failed re-attach restores the pre-existing worktree registration and
    never deletes the existing branch.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import lease_guard as lg
import proc_group as pg
import run_state_io as rsi
import ship_locks as sl
import ship_state_io as ssio
import worktree as wt
from worktree import WorktreeError, git

WORKTREE_ADD_TIMEOUT = wt.GIT_TIMEOUT
LOCK_WAIT_TIMEOUT = 15.0
LOCK_POLL_INTERVAL = 0.1
PENDING_CLEANUP_FILENAME = "worktree_add_pending_cleanup.json"
_PLAN_STATE_DIRNAME = "plan-state"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _real(p: Path | str) -> str:
    return str(Path(p).resolve())


def _state_dir(root: Path, slug: str) -> Path:
    common = sl._git_common_dir(root)
    return (common / _PLAN_STATE_DIRNAME / slug) if common else (root / f".{_PLAN_STATE_DIRNAME}" / slug)


def pending_cleanup_path(root: Path, slug: str) -> Path:
    return _state_dir(root, slug) / PENDING_CLEANUP_FILENAME


def has_pending_cleanup(root: Path, slug: str) -> bool:
    return pending_cleanup_path(root, slug).exists()


def _clear_claim(root: Path, slug: str) -> None:
    for name in ("worktree.json", "worktree.json.bak"):
        (_state_dir(root, slug) / name).unlink(missing_ok=True)


def _pgid_alive(pgid: int | None) -> bool:
    if not pgid or pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _lock_holder_pids(lock_path: Path) -> tuple[list[int], bool]:
    """Return ``(live_pids, uncertain)`` for ``lock_path``. Fails closed."""
    if not lock_path.exists():
        return [], False
    try:
        p = subprocess.run(
            ["lsof", "-t", "--", str(lock_path)],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return [], True
    pids = [int(ln.strip()) for ln in (p.stdout or "").splitlines() if ln.strip().isdigit()]
    if p.returncode == 0:
        return pids, not pids
    if p.returncode == 1 and not (p.stderr or "").strip():
        return [], False
    return [], True


def _recorded_owner_alive(pid: int, recorded_start: str | None) -> bool:
    if not rsi._pid_alive(pid):
        return False
    if not recorded_start:
        return True
    now_start = lg.pid_start(pid)
    return now_start is None or now_start == recorded_start


def _wait_for_release(pgid: int | None, lock_paths: list[Path], limit: float) -> tuple[list[int], bool]:
    deadline = time.monotonic() + max(0.0, float(limit))
    while True:
        live: list[int] = []
        uncertain = False
        for lp in lock_paths:
            pids, unc = _lock_holder_pids(lp)
            live.extend(pids)
            uncertain = uncertain or unc
        pg_up = _pgid_alive(pgid)
        if not live and not uncertain and not pg_up:
            return [], False
        if time.monotonic() >= deadline:
            return sorted(set(live)), uncertain or pg_up
        time.sleep(min(LOCK_POLL_INTERVAL, max(0.01, deadline - time.monotonic())))


def _admin_entries(common_dir: Path | None) -> set[Path]:
    if not common_dir:
        return set()
    wt_root = common_dir / "worktrees"
    return set(wt_root.iterdir()) if wt_root.is_dir() else set()


def _admin_points_to_path(entry: Path, path: Path) -> bool:
    """True only when ``entry/gitdir`` resolves to ``<path>/.git``."""
    gitdir_file = entry / "gitdir"
    if not gitdir_file.is_file():
        return False
    try:
        raw = gitdir_file.read_text().strip()
    except OSError:
        return False
    if not raw:
        return False
    raw_path = Path(raw)
    if not raw_path.is_absolute():
        raw_path = (entry / raw_path).resolve()
    return _real(raw_path) == _real(path / ".git")


def _our_new_admin_dirs(common_dir: Path | None, before_admin: set[Path], path: Path) -> list[Path]:
    """Return new admin dirs under ``$GIT_COMMON_DIR/worktrees`` proven to belong to ``path``."""
    return sorted(
        entry for entry in (_admin_entries(common_dir) - before_admin)
        if _admin_points_to_path(entry, path)
    )


def _find_existing_admin_dir(common_dir: Path | None, path: Path) -> Path | None:
    if not common_dir:
        return None
    for entry in _admin_entries(common_dir):
        if _admin_points_to_path(entry, path):
            return entry
    return None


def _candidate_lock_paths(
    path: Path,
    created_admin_dirs: list[Path],
) -> list[Path]:
    """Return ``index.lock`` paths strictly inside admin dirs proven to be ours.
    Never includes the main checkout's ``$GIT_COMMON_DIR/index.lock``."""
    locks: list[Path] = []
    our_admins = {_real(d) for d in created_admin_dirs}
    for admin in created_admin_dirs:
        lp = admin / "index.lock"
        if lp.exists():
            locks.append(lp)
    dotgit = path / ".git"
    if dotgit.is_file():
        try:
            first = dotgit.read_text().splitlines()[0].strip()
        except (OSError, IndexError):
            first = ""
        if first.startswith("gitdir:"):
            gdir = Path(first.split(":", 1)[1].strip())
            if not gdir.is_absolute():
                gdir = (path / gdir).resolve()
            if _real(gdir) in our_admins and (gdir / "index.lock").exists():
                locks.append(gdir / "index.lock")
    return list(dict.fromkeys(locks))


def _remove_created_paths(
    root: Path,
    slug: str,
    branch: str,
    path: Path,
    *,
    created_path: bool,
    created_admin_dirs: list[Path],
    lock_paths: list[Path],
    created_branch: bool,
    reattach_backup: tuple[Path, Path] | None = None,
) -> None:
    for lp in lock_paths:
        if lp.exists():
            pids, unc = _lock_holder_pids(lp)
            if not pids and not unc:
                lp.unlink(missing_ok=True)
    if created_path and path.exists():
        shutil.rmtree(path, ignore_errors=False)
    for admin in created_admin_dirs:
        if admin.exists():
            shutil.rmtree(admin, ignore_errors=False)
    if reattach_backup is not None:
        orig_admin, backup_dir = reattach_backup
        if backup_dir.exists() and not orig_admin.exists():
            orig_admin.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(backup_dir, orig_admin)
        bak_root = backup_dir.parent if backup_dir.parent.name.startswith(".reattach-bak-") else backup_dir
        shutil.rmtree(bak_root, ignore_errors=True)
        return
    git(["worktree", "prune"], root)
    if created_branch:
        git(["branch", "-D", branch], root)
        _clear_claim(root, slug)


def _lstat_ino(p: Path) -> int | None:
    try:
        return os.lstat(p).st_ino
    except OSError:
        return None


def _branch_tip(root: Path, branch: str) -> str | None:
    if not branch:
        return None
    rc, out, _ = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], root)
    return out.strip() if rc == 0 and out.strip() else None


def _write_pending_marker(
    root: Path,
    slug: str,
    branch: str,
    path: Path,
    *,
    created_branch: bool,
    created_path: bool,
    created_admin_dirs: list[Path],
    lock_paths: list[Path],
    reattach_backup: tuple[Path, Path] | None,
    live_pids: list[int],
    pgid: int,
    detail: str,
) -> Path:
    marker = pending_cleanup_path(root, slug)
    owner_starts = {str(pid): lg.pid_start(pid) for pid in live_pids}
    admin_inos = {str(d): ino for d in created_admin_dirs if (ino := _lstat_ino(d)) is not None}
    ssio.durable_write_json(marker, {  # single-writer: caller holds git:<root> ship lock (plan_worktree.ensure)
        "path": str(path), "path_ino": _lstat_ino(path),
        "branch": branch, "branch_tip": _branch_tip(root, branch) if created_branch else None,
        "slug": slug, "created_branch": created_branch, "created_path": created_path,
        "created_admin_dirs": [str(d) for d in created_admin_dirs], "admin_inos": admin_inos,
        "lock_paths": [str(lp) for lp in lock_paths],
        "reattach_backup": [str(reattach_backup[0]), str(reattach_backup[1])]
        if reattach_backup is not None else None,
        "owner_pids": live_pids, "owner_starts": owner_starts,
        "pgid": pgid, "reason": detail, "recorded_at": _now(),
    })
    return marker


def _verify_pending_identity(root: Path, rec: dict, marker: Path) -> None:
    """Refuse deferred cleanup if any recorded path, admin dir, or branch changed identity."""
    mismatches: list[str] = []
    raw_path = str(rec.get("path") or "")
    if raw_path and os.path.lexists(raw_path):
        expected_ino = rec.get("path_ino")
        actual_ino = _lstat_ino(Path(raw_path))
        if expected_ino is None or actual_ino != expected_ino:
            mismatches.append(f"path {raw_path} inode changed ({expected_ino} -> {actual_ino})")
    admin_inos = rec.get("admin_inos")
    admin_map = admin_inos if isinstance(admin_inos, dict) else {}
    for raw_admin in (rec.get("created_admin_dirs") or []):
        if os.path.lexists(raw_admin):
            expected_ino = admin_map.get(str(raw_admin))
            actual_ino = _lstat_ino(Path(raw_admin))
            if expected_ino is None or actual_ino != expected_ino:
                mismatches.append(
                    f"admin dir {raw_admin} inode changed ({expected_ino} -> {actual_ino})"
                )
    branch = str(rec.get("branch") or "")
    if bool(rec.get("created_branch")) and branch:
        cur_tip = _branch_tip(root, branch)
        if cur_tip is not None:
            expected_tip = rec.get("branch_tip")
            if not expected_tip or cur_tip != expected_tip:
                mismatches.append(
                    f"branch refs/heads/{branch} tip changed ({expected_tip} -> {cur_tip})"
                )
    if mismatches:
        raise WorktreeError(
            "refusing to clean up stale failed worktree add: recorded identity no longer "
            f"matches ({'; '.join(mismatches)}). Left worktree, branch, and marker untouched; "
            f"inspect and remove the stale marker safely: {marker}"
        )


def cleanup_pending(root: Path, slug: str) -> None:
    """Clean up a deferred failed `worktree add` once its live lock holder has ended."""
    marker = pending_cleanup_path(root, slug)
    if not marker.exists():
        return
    rec = ssio.read_json_with_bak(marker) or {}
    owner_starts = rec.get("owner_starts") or {}
    still_alive = [
        int(pid) for pid in (rec.get("owner_pids") or [])
        if _recorded_owner_alive(int(pid), owner_starts.get(str(pid)))
    ]
    lock_paths = [Path(p) for p in (rec.get("lock_paths") or [])]
    uncertain = False
    for lp in lock_paths:
        pids, unc = _lock_holder_pids(lp)
        still_alive.extend(pids)
        uncertain = uncertain or unc
    pgid = rec.get("pgid")
    if still_alive or uncertain or _pgid_alive(pgid):
        holders = sorted(set(still_alive))
        raise WorktreeError(
            f"cannot clean up prior failed worktree add at {rec.get('path')}: "
            f"index.lock is still held by live process(es) {holders or ['unknown']}. "
            f"Tree and index.lock preserved (owner record: {marker})."
        )
    _verify_pending_identity(root, rec, marker)
    raw_bak = rec.get("reattach_backup")
    reattach_backup = (
        (Path(raw_bak[0]), Path(raw_bak[1]))
        if isinstance(raw_bak, list) and len(raw_bak) == 2
        else None
    )
    _remove_created_paths(
        root, slug, str(rec.get("branch") or ""), Path(str(rec.get("path") or "")),
        created_path=bool(rec.get("created_path")),
        created_admin_dirs=[Path(p) for p in (rec.get("created_admin_dirs") or [])],
        lock_paths=lock_paths,
        created_branch=bool(rec.get("created_branch")),
        reattach_backup=reattach_backup,
    )
    marker.unlink(missing_ok=True)
    marker.with_suffix(".json.bak").unlink(missing_ok=True)


def _exec_add(argv: list[str], root: Path) -> tuple[int, str, str, int, bool]:
    started_pgid: list[int] = []
    try:
        cp = pg.run(argv, cwd=str(root), timeout=WORKTREE_ADD_TIMEOUT, on_start=started_pgid.append)
        pgid = started_pgid[0] if started_pgid else 0
        return cp.returncode, cp.stdout, cp.stderr, pgid, False
    except subprocess.TimeoutExpired:
        pgid = started_pgid[0] if started_pgid else 0
        return 124, "", f"timed out after {WORKTREE_ADD_TIMEOUT}s", pgid, True


def _build_add_argv(root: Path, branch: str, path: Path, base: str | None, reason: str) -> list[str]:
    lock = ["--lock", "--reason", reason]
    if git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], root)[0] == 0:
        return ["git", "worktree", "add", *lock, str(path), branch]
    if base is None:
        raise WorktreeError(
            f"refusing to re-attach {path}: its worktree registration survives but "
            f"refs/heads/{branch} does not — the branch was deleted out of band. "
            "Recover the tip via `git fsck --lost-found`, re-create the branch, "
            "or retire this plan's state deliberately."
        )
    return ["git", "worktree", "add", *lock, "-b", branch, str(path), base]


def run_worktree_add(
    root: Path,
    slug: str,
    branch: str,
    path: Path,
    base: str | None,
    reason: str,
    *,
    created_branch: bool,
    reattach: bool = False,
) -> None:
    """Run ``git worktree add`` with process-group timeout and bounded cleanup."""
    common_dir = sl._git_common_dir(root)
    path_existed_before = path.exists()
    reattach_backup: tuple[Path, Path] | None = None

    if reattach:
        existing_admin = _find_existing_admin_dir(common_dir, path)
        if existing_admin is not None and common_dir is not None:
            bak = Path(tempfile.mkdtemp(prefix=".reattach-bak-", dir=str(common_dir))) / existing_admin.name
            shutil.copytree(existing_admin, bak)
            reattach_backup = (existing_admin, bak)
        wt._unlock_worktree(root, path)
        git(["worktree", "prune"], root)

    before_admin = _admin_entries(common_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        argv = _build_add_argv(root, branch, path, base, reason)
    except WorktreeError:
        if reattach_backup is not None:
            _remove_created_paths(
                root, slug, branch, path, created_path=False, created_admin_dirs=[],
                lock_paths=[], created_branch=False, reattach_backup=reattach_backup,
            )
        raise

    rc, out, err, pgid, timed_out = _exec_add(argv, root)
    if rc == 0:
        if reattach_backup is not None:
            shutil.rmtree(reattach_backup[1].parent, ignore_errors=True)
        return

    created_admin_dirs = _our_new_admin_dirs(common_dir, before_admin, path)
    lock_paths = _candidate_lock_paths(path, created_admin_dirs)
    live_pids, still_busy = _wait_for_release(pgid, lock_paths, LOCK_WAIT_TIMEOUT)
    detail = f"timed out after {WORKTREE_ADD_TIMEOUT}s" if timed_out else f"rc={rc}: {(err or out).strip()}"

    if live_pids or still_busy:
        marker = _write_pending_marker(
            root, slug, branch, path,
            created_branch=created_branch, created_path=not path_existed_before,
            created_admin_dirs=created_admin_dirs, lock_paths=lock_paths,
            reattach_backup=reattach_backup, live_pids=live_pids, pgid=pgid, detail=detail,
        )
        raise WorktreeError(
            f"git worktree add failed in {root} ({detail}); index.lock is still held "
            f"by live process(es) {live_pids or ['unknown']} after waiting {LOCK_WAIT_TIMEOUT}s. "
            f"Kept {path} and index.lock untouched (owner recorded in {marker}); "
            "a later begin will clean up once the holder ends."
        )

    _remove_created_paths(
        root, slug, branch, path,
        created_path=not path_existed_before,
        created_admin_dirs=created_admin_dirs,
        lock_paths=lock_paths,
        created_branch=created_branch,
        reattach_backup=reattach_backup,
    )
    raise WorktreeError(
        f"git worktree add failed in {root} ({detail}); cleaned up half-written tree "
        f"and stale lock for {path}."
    )
