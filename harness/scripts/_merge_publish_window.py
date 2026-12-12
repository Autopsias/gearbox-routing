#!/usr/bin/env python3
"""Post-CI FIFO publish-window protocol shared by merge_when_green.py and land_local.py (stdlib only)."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import re
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
if (d := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, d)
import _merge_publish_queue as mpq  # noqa: E402
MAX_LOOP_BACKS, MUTEX_WAIT_S, WINDOW_GUARD_S = 3, 150.0, 5.0
_GH_URL_RX = re.compile(r"^(?i:(?:https?://(?:[^@/\s]+@)?(?:www\.)?github\.com/|(?:ssh://)?git@(?:ssh\.)?github\.com(?::443)?[:/]))([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
class MutexTimeout(TimeoutError):
    """Hold mutex stayed busy past the bounded wait."""
class RenewFailed(RuntimeError):
    """Publish slot expired or was lost before publishing."""
class QueueUnavailable(RuntimeError):
    """Queue or mutex infrastructure error; ordinary calls fail open."""
class RenewError(RuntimeError):
    """renew_slot raised after the slot was taken: never publish, never fail open."""
def _hh() -> Any:
    import harvest_hold  # noqa: PLC0415
    return harvest_hold
def _safe_under(raw: Path, root: Path, label: str) -> Path:
    if raw.is_symlink() or not (res := raw.resolve()).is_relative_to(root) or res == root:
        raise ValueError(f"unsafe {label} path: {raw}")
    return res
def _setup_queue(repo: str, queue_dir: str | Path | None = None) -> tuple[str, Path]:
    key, qdir = mpq.queue_dir_for(repo, queue_dir=queue_dir)
    with contextlib.suppress(mpq.PublishQueueTimeout), mpq.repo_lock(qdir, deadline=time.time()):
        pass
    return key, qdir
def resolve_mutex_repo(target_repo: str, cwd: str | Path | None = None) -> str:
    try:
        r = subprocess.run(["git", *(["-C", str(cwd)] if cwd else ()), "remote", "get-url", "origin"], capture_output=True, text=True, timeout=5)
        m = _GH_URL_RX.match(r.stdout.strip()) if r.returncode == 0 else None
        origin = f"{m.group(1)}/{m.group(2)}" if m else None
    except (OSError, subprocess.SubprocessError):
        origin = None
    if origin and origin.lower() == target_repo.lower():
        if origin != target_repo:
            print(f"merge-when-green: origin repo spelling {origin!r} differs from GitHub {target_repo!r}; using origin spelling for hold mutex", file=sys.stderr)
        return origin
    return target_repo
@contextlib.contextmanager
def hold_mutex(mutex_repo: str, deadline: float, *, slot: Any = None, now_fn: Callable[[], float] = time.time, sleep_fn: Callable[[float], Any] = time.sleep) -> Generator[Path]:
    try:
        raw, dl = Path(_hh()._mutex_path(mutex_repo)), min(deadline, float(now_fn()) + MUTEX_WAIT_S)
        parent = raw.parent.resolve()
        parent.mkdir(parents=True, exist_ok=True)
        safe = _safe_under(raw, parent, "mutex")
    except (ImportError, OSError, ValueError) as exc:
        raise QueueUnavailable(str(exc)) from exc
    locked = False
    try:
        with open(safe, "a", encoding="utf-8") as fh:
            while True:  # deadline checked before each attempt and after acquiring; closing fh releases a late flock
                if (now := float(now_fn())) >= dl:
                    raise MutexTimeout(f"hold mutex busy for {mutex_repo}")
                if locked:
                    break
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                except BlockingIOError:
                    try:
                        ok = slot is None or mpq.renew_slot(slot, now_fn=now_fn, sleep_fn=sleep_fn, deadline=min(dl, now + 5.0))
                    except (ImportError, OSError, ValueError) as exc:
                        raise RenewError(str(exc)) from exc
                    if not ok:
                        raise RenewFailed("publish slot lost while waiting for hold mutex")
                    sleep_fn(min(1.0, max(0.0, dl - float(now_fn()))))
            try:
                yield safe
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except (OSError, ValueError) as exc:
        if locked or isinstance(exc, MutexTimeout):
            raise
        raise QueueUnavailable(str(exc)) from exc
def _gh_once(args: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
    if timeout_s <= 0:
        raise subprocess.TimeoutExpired(["gh", *args], 0)
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout_s)
@contextlib.contextmanager
def _one_shot_gh(mwg: Any, wdl: float) -> Generator[None]:
    orig = mwg.gh
    def _once(*args: str, quiet404: bool = False, before: Any = None) -> str:
        if before and (why := before()):
            raise mwg.Refused("; ".join(why))
        r = _gh_once(list(args), min(120.0, wdl - float(mwg._now()) - WINDOW_GUARD_S))
        if r.returncode == 0:
            return r.stdout
        if quiet404 and "404" in r.stderr:
            return ""
        if mwg.TRANSIENT.search(r.stderr):
            raise TimeoutError(r.stderr.strip()[:200])
        raise mwg.GhError(f"gh {' '.join(args[:3])} failed: {r.stderr.strip()[:200]}")
    mwg.gh = _once
    try:
        yield
    finally:
        mwg.gh = orig
def _make_cancel(mwg: Any, a: Any, repo: str, base_b: str, qdir: Path, own: str | None) -> Callable[[float], bool]:
    st: list[Any] = [None, -1e9, False]
    def cancel(time_left_s: float) -> bool:
        now = float(mwg._now())
        with contextlib.suppress(OSError, ValueError):
            live = mpq._scan(qdir.resolve(), now, mutate=False, check_pids=False)
            if head := next((r for r in live if r["acquired_at"] is not None and r["ticket_id"] != own), None):
                st[2] = True
                if now - st[1] >= max(1.0, float(a.poll)):
                    print(f"merge-when-green: waiting behind ticket={head['ticket_id']} plan={head.get('plan_slug') or 'manual'} age={max(0, int(now - head['acquired_at']))}s", flush=True)
                    st[1] = now
        if not a.expect_base_sha or (not st[2] and st[0] is None) or (st[0] is not None and now - st[0] < 10.0):
            st[2] = True
            return False
        st[0] = now
        try:
            r = _gh_once(["api", f"repos/{repo}/git/ref/heads/{base_b}", "--jq", ".object.sha"], min(10.0, time_left_s))
            return r.returncode == 0 and bool(r.stdout.strip()) and r.stdout.strip() != a.expect_base_sha
        except (OSError, subprocess.SubprocessError):
            return False
    return cancel
def format_status(repo: str, now_fn: Callable[[], float] = time.time) -> str:
    _, qdir = mpq.queue_dir_for(repo)
    now = float(now_fn())
    live = mpq._scan(qdir.resolve(), now, mutate=False, check_pids=False) if qdir.is_dir() else []
    head, waiters = next((r for r in live if r["acquired_at"] is not None), None), [r for r in live if r["acquired_at"] is None]
    out = [f"head: ticket={head['ticket_id']} plan={head.get('plan_slug') or 'manual'} age={max(0, int(now - head['acquired_at']))}s expires={head['expires_at']:.0f}" if head else "head: none"]
    return "\n".join(out + [f"waiter[{i}]: ticket={w['ticket_id']} plan={w.get('plan_slug') or 'manual'} age={max(0, int(now - w['enqueued_at_ns'] / 1e9))}s expires={w['wait_expires_at']:.0f}" for i, w in enumerate(waiters, 1)])
def _load_pr() -> Any:
    import _merge_publish_pr as mpp  # noqa: PLC0415
    return mpp.publish_pr
def publish_pr(*args: Any, **kwargs: Any) -> int:
    return _load_pr()(*args, **kwargs)
if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Inspect the post-CI FIFO publish queue.")
    ap.add_argument("--status", metavar="OWNER/REPO", required=True, help="print head ticket and waiters for repo")
    print(format_status(ap.parse_args().status))
