"""Sidecar JSON readers, host-aware lock evaluation, and atomic stat-signature cache."""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import threading
from typing import Any

from ._fast_status import (
    ABSENT_SENTINEL,
    STALE_LOCK_SECONDS,
    atomic_write_bytes,
    fast_meta_path,
    fast_scheduled_path,
    fast_snap_path,
    load_validated_fast_meta,
    pid_alive as _pid_alive,
    remove_fast_companion_files,
    same_host as _same_host,
    save_fast_companion_files,
    stat_token,
    try_fast_scheduled_bytes,
)
from .discover import (
    DEFAULT_ROOTS, DiscoveredCopy, PlanGroup,
    _iter_candidates_depth_0_to_2, _list_git_worktrees_pure_python, load_board_config,
)
from .model import BoardSnapshot, LifecycleState, PlanRecord, RepoInfo

_LOCAL_SIDECARS = (
    "spec.json", "manifest.json", "PLAN.html", "PLAN-HARDEN-SUMMARY.md", "run_state.json",
    "_plan_worktree.json", "_plan_worktree.json.bak", ".lock", "CLOSEOUT.md", "SUPERSEDED.md",
)
_PRIMARY_SIDECARS = ("CLOSEOUT.md", "SUPERSEDED.md", "_plan_worktree.json", "_plan_worktree.json.bak", "run_state.json")
_SHARED_SIDECARS = ("land.json", "finish.json", "worktree.json", "worktree.json.bak")


def read_json_dict(path: Path) -> tuple[str, dict[str, Any] | None, str | None]:
    """Read a JSON object file as ``(status, data, error)``."""
    if not path.exists():
        return "absent", None, None
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError) as exc:
        return "unreadable", None, f"{path.name} unreadable: {exc}"
    if isinstance(data, dict):
        return "valid", data, None
    return "unreadable", None, f"{path.name} not an object"


def read_json_with_bak(path: Path) -> tuple[str, dict[str, Any] | None, str | None]:
    """Read a JSON object file, falling back to ``<name>.bak`` on corruption."""
    if not path.exists():
        return "absent", None, None
    status, data, _ = read_json_dict(path)
    if status == "valid":
        return "valid", data, None
    b_status, b_data, _ = read_json_dict(path.with_name(path.name + ".bak"))
    if b_status == "valid":
        return "valid", b_data, None
    return "unreadable", None, f"{path.name} corrupt, no usable .bak"


def evaluate_lock_holder(plan_dir: Path, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Evaluate ``<plan_dir>/.lock`` under ``run_state_io.lock_holder()`` semantics."""
    status, info, _ = read_json_dict(plan_dir / ".lock")
    if status != "valid" or info is None:
        return None
    if not _same_host(info):
        return info
    raw_started, age = info.get("started_at"), None
    if isinstance(raw_started, str):
        try:
            dt = datetime.fromisoformat(raw_started)
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            age = ((now or datetime.now(timezone.utc)) - dt).total_seconds()
        except ValueError:
            age = None
    if (age is not None and age > STALE_LOCK_SECONDS) or not _pid_alive(info.get("pid")):
        return None
    return info


def tracked_paths(copy: DiscoveredCopy, primary_plan_dir: str | None) -> list[Path]:
    """Return every sidecar path whose stat signature governs cache validity."""
    p = Path(copy.plan_dir)
    paths = [p / name for name in _LOCAL_SIDECARS]
    if primary_plan_dir and os.path.realpath(primary_plan_dir) != os.path.realpath(copy.plan_dir):
        pp = Path(primary_plan_dir)
        paths.extend(pp / name for name in _PRIMARY_SIDECARS)
    if copy.common_dir:
        ps = Path(copy.common_dir) / "plan-state" / copy.slug
        paths.extend(ps / name for name in _SHARED_SIDECARS)
    return paths


def build_signature(copy: DiscoveredCopy, primary_plan_dir: str | None) -> dict[str, Any]:
    """Build a stat-tuple-or-ABSENT signature across every tracked sidecar path."""
    sig: dict[str, Any] = {
        "__meta__": {
            "primary_plan_dir": primary_plan_dir,
            "common_dir": copy.common_dir,
            "repo_id": copy.repo_id,
            "canonical_primary_repo_root": copy.canonical_primary_repo_root,
            "worktree_name": copy.worktree_name,
        },
    }
    for path in tracked_paths(copy, primary_plan_dir):
        try:
            st = os.stat(path)
            sig[str(path)] = [st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size]
        except OSError:
            sig[str(path)] = ABSENT_SENTINEL
    return sig


@dataclass(frozen=True)
class CacheLockToken:
    """Proof that the current thread holds the process+thread cache lock."""

    lock_key: str
    thread_id: int


_CACHE_RLOCKS: dict[str, threading.RLock] = {}
_CACHE_RLOCKS_GUARD = threading.Lock()
_CACHE_LOCK_STATE = threading.local()


def _get_cache_rlock(lock_key: str) -> threading.RLock:
    with _CACHE_RLOCKS_GUARD:
        rlock = _CACHE_RLOCKS.get(lock_key)
        if rlock is None:
            rlock = threading.RLock()
            _CACHE_RLOCKS[lock_key] = rlock
        return rlock


def _thread_lock_depths() -> dict[str, int]:
    depths = getattr(_CACHE_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _CACHE_LOCK_STATE.depths = depths
    return depths


def cache_lock_key(cache_path: Path) -> str:
    """Return canonical lock-file path string associated with ``cache_path``."""
    eff = Path(cache_path).expanduser()
    return os.path.realpath(eff.with_name(eff.name + ".lock"))


def is_held_lock(token: CacheLockToken | None, cache_path: Path) -> bool:
    """Return True if ``token`` proves the current thread holds ``cache_path``'s lock."""
    if token is None or token.thread_id != threading.get_ident():
        return False
    key = cache_lock_key(cache_path)
    return token.lock_key == key and _thread_lock_depths().get(key, 0) > 0


@contextlib.contextmanager
def cache_lock(cache_path: Path) -> Generator[CacheLockToken, None, None]:
    """Acquire the shared re-entrant RLock + exclusive flock for ``cache_path``."""
    eff = Path(cache_path).expanduser()
    eff.parent.mkdir(parents=True, exist_ok=True)
    lock_file = eff.with_name(eff.name + ".lock")
    key = os.path.realpath(lock_file)
    rlock = _get_cache_rlock(key)
    rlock.acquire()
    fh = None
    depths = _thread_lock_depths()
    depth = depths.get(key, 0)
    try:
        if depth == 0:
            fh = open(lock_file, "a+", encoding="utf-8")
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        depths[key] = depth + 1
        try:
            yield CacheLockToken(lock_key=key, thread_id=threading.get_ident())
        finally:
            remaining = depths.get(key, 1) - 1
            if remaining <= 0:
                depths.pop(key, None)
            else:
                depths[key] = remaining
    finally:
        try:
            if fh is not None:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                finally:
                    fh.close()
        finally:
            rlock.release()


def load_cache_entries(cache_path: Path) -> tuple[dict[str, Any], list[str]]:
    """Load persisted cache entries, resetting cleanly if corrupt."""
    if not cache_path.is_file():
        return {}, []
    status, data, err = read_json_dict(cache_path)
    if status != "valid" or data is None:
        return {}, [f"cache reset ({err})"]
    entries = data.get("entries")
    return (dict(entries), []) if isinstance(entries, dict) else ({}, [])


def save_cache_entries(cache_path: Path, entries: Mapping[str, Any]) -> None:
    """Atomically write cache entries via a unique temp file + ``os.replace``."""
    payload = json.dumps({"schema_version": 1, "entries": entries}, sort_keys=True).encode("utf-8")
    atomic_write_bytes(os.path.expanduser(str(cache_path)), ".cache-", payload)


def fast_cache_path(cache_path: Path) -> Path:
    """Return companion fast-path board snapshot cache file for ``cache_path``."""
    return Path(fast_snap_path(cache_path))


def fast_meta_cache_path(cache_path: Path) -> Path:
    """Return companion fast-path metadata header file for ``cache_path``."""
    return Path(fast_meta_path(cache_path))


def fast_scheduled_cache_path(cache_path: Path) -> Path:
    """Return companion fast-path scheduled JSON payload file for ``cache_path``."""
    return Path(fast_scheduled_path(cache_path))


def _add_repo_watch_dirs(repos: Sequence[RepoInfo], dirs: set[str], plans_roots: set[str]) -> None:
    for repo in repos:
        plans_roots.add(f"{repo.canonical_primary_repo_root}/_plans")
        if not repo.common_dir:
            continue
        dirs.add(f"{repo.common_dir}/worktrees")
        dirs.add(f"{repo.common_dir}/plan-state")
        for wt_path, is_bare in _list_git_worktrees_pure_python(repo.common_dir) or ():
            if not is_bare and os.path.isdir(wt_path) and not os.path.basename(wt_path).startswith("zz-"):
                plans_roots.add(f"{wt_path}/_plans")


def _add_plans_root_subdirs(plans_roots: set[str], dirs: set[str]) -> None:
    for pr in plans_roots:
        dirs.add(pr)
        try:
            with os.scandir(pr) as it:
                for entry in it:
                    if not entry.name.startswith("zz-") and entry.is_dir(follow_symlinks=True):
                        dirs.add(os.path.realpath(entry.path))
        except OSError:
            continue


def _add_group_watch_paths(
    groups: Sequence[PlanGroup],
    closed_winners: Mapping[tuple[str, str], tuple[str, str]],
    dirs: set[str],
    plans_roots: set[str],
    files: set[str],
) -> None:
    for group in groups:
        if group.common_dir:
            dirs.add(f"{group.common_dir}/plan-state/{group.slug}")
        cw = closed_winners.get((group.canonical_primary_repo_root, group.slug))
        for copy in group.copies:
            dirs.add(copy.plan_dir)
            plans_roots.add(f"{copy.checkout_root}/_plans")
            if not copy.is_primary:
                head_path = _linked_worktree_head_path(copy.checkout_root)
                if head_path:
                    files.add(head_path)
            if cw is not None and copy.plan_dir != cw[0] and not copy.is_primary:
                if not cw[1].startswith("primary:"):
                    files.add(f"{copy.plan_dir}/PLAN.html")
                    files.add(f"{copy.plan_dir}/run_state.json")
            else:
                for tp in tracked_paths(copy, group.primary_plan_dir):
                    files.add(str(tp))


def build_fast_board_sigs(
    roots: Sequence[str] | None,
    eff_config: Path,
    repos: Sequence[RepoInfo],
    groups: Sequence[PlanGroup],
    plans: Sequence[PlanRecord] = (),
    *,
    checkout_roots: Sequence[str] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build directory and existing-sidecar stat signatures for fast board cache hits."""
    if roots is not None:
        eff_roots = list(roots)
    else:
        cfg, _ = load_board_config(eff_config)
        eff_roots = [str(r) for r in cfg["roots"]] if isinstance(cfg.get("roots"), list) and cfg["roots"] else list(DEFAULT_ROOTS)
    closed_winners = {
        (p.canonical_primary_repo_root, p.slug): (p.plan_dir, p.close_reason or "")
        for p in plans
        if p.lifecycle_state == LifecycleState.CLOSED
    }
    dirs: set[str] = {os.path.expanduser(r) for r in eff_roots}
    dirs.update(str(p) for p in _iter_candidates_depth_0_to_2(eff_roots))
    plans_roots: set[str] = {f"{cr}/_plans" for cr in checkout_roots}
    files: set[str] = set()
    _add_repo_watch_dirs(repos, dirs, plans_roots)
    _add_group_watch_paths(groups, closed_winners, dirs, plans_roots, files)
    _add_plans_root_subdirs(plans_roots, dirs)
    dir_sigs = {d: stat_token(d, include_size=False) for d in sorted(dirs)}
    file_sigs: dict[str, Any] = {}
    for fp in sorted(files):
        tok = stat_token(fp, include_size=True)
        if tok != ABSENT_SENTINEL:
            file_sigs[fp] = tok
    return dir_sigs, file_sigs


def _now_to_epoch_and_iso(now: datetime | None) -> tuple[float | None, str | None]:
    if now is None:
        return None, None
    dt = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return dt.timestamp(), dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def try_fast_board_hit(
    cache_path: Path, roots_key: list[str] | None, eff_config: Path, now: datetime | None,
) -> BoardSnapshot | None:
    """Return a validated ``BoardSnapshot`` from the companion fast cache, or None."""
    now_epoch, ts_str = _now_to_epoch_and_iso(now)
    cache_str = os.path.expanduser(str(cache_path))
    cfg_str = os.path.expanduser(str(eff_config))
    meta = load_validated_fast_meta(cache_str, roots_key, cfg_str, now_epoch=now_epoch)
    if meta is None:
        return None
    snap_sig = meta.get("snap_sig")
    sched_sig = meta.get("scheduled_sig")
    snap_file = fast_cache_path(Path(cache_str))
    if not isinstance(snap_sig, list) or stat_token(str(snap_file), include_size=True) != snap_sig:
        return None
    if sched_sig is not None and (not isinstance(sched_sig, list) or stat_token(fast_scheduled_path(cache_str), include_size=True) != sched_sig):
        return None
    status, snap_dict, _ = read_json_dict(snap_file)
    if status != "valid" or snap_dict is None:
        return None
    try:
        snap = BoardSnapshot.from_dict(snap_dict)
    except (KeyError, ValueError, TypeError):
        return None
    snap.generated_at = ts_str if ts_str is not None else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return snap


def try_fast_scheduled_json(
    cache_path: Path, roots_key: list[str] | None, eff_config: Path, now: datetime | None = None,
) -> str | None:
    """Return validated scheduled ``BoardSnapshot`` JSON without opening `.fast.json`."""
    now_epoch, ts_str = _now_to_epoch_and_iso(now)
    with cache_lock(cache_path):
        raw = try_fast_scheduled_bytes(
            cache_path, roots_key, eff_config, now_epoch=now_epoch, ts_str=ts_str, lock_held=True,
        )
    return raw.decode("utf-8") if raw is not None else None


def _dominant_dev(dir_sigs: Mapping[str, Any], file_sigs: Mapping[str, Any]) -> int:
    for tok in dir_sigs.values():
        if isinstance(tok, list) and tok:
            return int(tok[0])
    for tok in file_sigs.values():
        if isinstance(tok, list) and tok:
            return int(tok[0])
    return 0


def _pack_sigs(sigs: Mapping[str, Any], def_dev: int, *, with_size: bool) -> list[list[Any]]:
    out: list[list[Any]] = []
    prev = ""
    for path in sorted(sigs):
        tok = sigs[path]
        lim = min(len(prev), len(path))
        cp = 0
        while cp < lim and prev[cp] == path[cp]:
            cp += 1
        prev = path
        if isinstance(tok, list) and tok[0] == def_dev and tok[2] == tok[3]:
            ctok: Any = [tok[1], tok[3], tok[4]] if with_size else [tok[1], tok[3]]
        else:
            ctok = tok
        out.append([cp, path[cp:], ctok])
    return out


def save_fast_board_snapshot(
    cache_path: Path, roots_key: list[str] | None, config_path: Path,
    dir_sigs: Mapping[str, Any], file_sigs: Mapping[str, Any],
    snapshot_dict: Mapping[str, Any], scheduled_json: str | None = None,
) -> None:
    """Atomically write companion `.fast.json`, `.fast.scheduled.json`, and `.fast.meta.json`."""
    lock_checks = [
        [p["plan_dir"], bool(p.get("lock_active"))]
        for p in snapshot_dict.get("plans", ())
        if isinstance(p, Mapping)
        and p.get("lifecycle_state") not in ("closed", "needs_closeout")
        and (p.get("lock_active") or f"{p.get('plan_dir')}/.lock" in file_sigs)
    ]
    def_dev = _dominant_dev(dir_sigs, file_sigs)
    packed_dirs = _pack_sigs(dir_sigs, def_dev, with_size=False)
    packed_files = _pack_sigs(file_sigs, def_dev, with_size=True)
    save_fast_companion_files(
        cache_path, roots_key, config_path, def_dev, packed_dirs, packed_files, lock_checks, snapshot_dict, scheduled_json,
    )


def remove_fast_board_snapshot(cache_path: Path) -> None:
    """Remove all three companion fast-path cache files."""
    remove_fast_companion_files(cache_path)


def _linked_worktree_head_path(checkout_root: str) -> str | None:
    dot_git = Path(checkout_root) / ".git"
    if not dot_git.is_file():
        return None
    try:
        line = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    if not line.startswith("gitdir:"):
        return None
    raw_gd = line[len("gitdir:"):].strip()
    gd = Path(raw_gd) if os.path.isabs(raw_gd) else (Path(checkout_root) / raw_gd)
    return str(gd / "HEAD")


def _linked_worktree_head_ref(checkout_root: str) -> str | None:
    head_path = _linked_worktree_head_path(checkout_root)
    if not head_path:
        return None
    try:
        head = Path(head_path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return head[len("ref:"):].strip() if head.startswith("ref:") else None


def _local_wt_targets(pdir: Path, wt_root: str) -> bool:
    lw_st, lw_d, _ = read_json_with_bak(pdir / "_plan_worktree.json")
    if lw_st != "valid" or not isinstance(lw_d, dict):
        return False
    return any(
        isinstance(lw_d.get(k), str) and lw_d[k].strip() and os.path.realpath(lw_d[k].strip()) == wt_root
        for k in ("path", "worktree_path")
    )


def is_associated_linked_copy(copy: DiscoveredCopy, rec: PlanRecord, isolated_paths: set[str]) -> bool:
    """Return True if a linked-worktree copy has plan-specific isolation or active run evidence."""
    if copy.is_primary or rec.lock_active or rec.halt_set:
        return True
    wt_root = os.path.realpath(copy.checkout_root)
    if wt_root in isolated_paths or _local_wt_targets(Path(copy.plan_dir), wt_root):
        return True
    head_ref = _linked_worktree_head_ref(wt_root)
    if head_ref == f"refs/heads/plan/{copy.slug}":
        return True
    if rec.land and rec.land.branch:
        br = rec.land.branch.strip()
        return head_ref == (br if br.startswith("refs/") else f"refs/heads/{br}")
    return False
