"""Thin plan-execute adapter over `scripts/_merge_publish_queue.py`.

Resolves canonical lowercase `repo_key` via `land_lane.github_repo(...)` (with
a git-common-dir fallback for local-only repos) and logs `publish_attempt_start`
and `land_publish_queue` terminal events to `<plan_dir>/run.ndjson`.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import sys
import time
import uuid
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import land_lane as ll
import run_state_io as rsi


def _load_engine() -> Any:
    if (existing := sys.modules.get("_merge_publish_queue")) is not None:
        return existing
    path = Path(__file__).resolve().parents[3] / "scripts" / "_merge_publish_queue.py"
    spec = importlib.util.spec_from_file_location("_merge_publish_queue", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"land_publish_queue: cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_merge_publish_queue"] = mod
    spec.loader.exec_module(mod)
    return mod


_ENGINE = _load_engine()
DEFAULT_TTL_S, DEFAULT_MAX_HOLD_S, DEFAULT_POLL_S = _ENGINE.DEFAULT_TTL_S, _ENGINE.DEFAULT_MAX_HOLD_S, _ENGINE.DEFAULT_POLL_S
PublishQueueTimeout, PublishQueueCancelled, PublishSlot = _ENGINE.PublishQueueTimeout, _ENGINE.PublishQueueCancelled, _ENGINE.PublishSlot
publish_queue_enabled, canonical_repo_key, renew_slot = _ENGINE.publish_queue_enabled, _ENGINE.canonical_repo_key, _ENGINE.renew_slot

def _github_repo_from_root(repo_root: str | Path) -> str | None:
    try:
        remotes = ll._remotes(repo_root, ll.run_git)
        name, _ = ll.pick_remote(remotes)
        if name and len(repos := {ll.github_repo(u) for u in remotes[name]}) == 1:
            if (only := next(iter(repos))) is not None:
                return only
    except ll.LaneError:
        pass
    rc, out, _ = ll.run_git(["remote", "get-url", "origin"], repo_root)
    return ll.github_repo(out.strip()) if rc == 0 else None


def resolve_queue_target(repo_root: str | Path | None = None, *, github_repo: str | None = None, remote_url: str | None = None) -> tuple[str, Path | None]:
    """Return `(canonical_repo_key, queue_dir_override_or_None)`."""
    if github_repo:
        return canonical_repo_key(ll.github_repo(github_repo) or github_repo), None
    if remote_url and (gh := ll.github_repo(remote_url)):
        return canonical_repo_key(gh), None
    if repo_root is not None:
        if gh := _github_repo_from_root(repo_root):
            return canonical_repo_key(gh), None
        rc, out, _ = ll.run_git(["rev-parse", "--git-common-dir"], repo_root)
        if rc == 0 and (raw := out.strip()):
            common = (Path(raw) if Path(raw).is_absolute() else Path(repo_root) / raw).resolve()
            digest = hashlib.sha256(str(common).encode("utf-8")).hexdigest()[:16]
            return f"local__{digest}", common / "plan-publish-queue"
    raise ValueError("cannot resolve publish queue target: provide github_repo or a git checkout")


def log_queue_event(plan_dir: str | Path | None, phase: str, **fields: Any) -> None:
    if plan_dir is not None:
        rsi.log_event(plan_dir, "land_publish_queue", phase=phase, **fields)


@contextlib.contextmanager
def publish_slot(
    plan_dir: str | Path | None, repo_root: str | Path | None = None, *,
    plan_slug: str | None = None, github_repo: str | None = None, remote_url: str | None = None,
    own_ticket: str | None = None, ttl_s: float = DEFAULT_TTL_S, max_hold_s: float = DEFAULT_MAX_HOLD_S,
    poll_s: float = DEFAULT_POLL_S, deadline: float | None = None,
    now_fn: Callable[[], float] = time.time, sleep_fn: Callable[[float], Any] = time.sleep, cancel_fn: Callable[..., bool] | None = None,
) -> Generator[Any]:
    """Acquire the repo's FIFO publish slot, logging start and terminal events to `run.ndjson`."""
    repo_key, qdir = resolve_queue_target(repo_root, github_repo=github_repo, remote_url=remote_url)
    slug, attempt_id = plan_slug or (Path(plan_dir).name if plan_dir is not None else ""), uuid.uuid4().hex[:16]
    if plan_dir is not None:
        rsi.log_event(plan_dir, "publish_attempt_start", attempt_id=attempt_id, repo_key=repo_key, plan_slug=slug)
    try:
        slot = _ENGINE.acquire_slot(
            repo_key, plan_slug=slug, own_ticket=own_ticket, ttl_s=ttl_s, max_hold_s=max_hold_s,
            poll_s=poll_s, deadline=deadline, queue_dir=qdir, now_fn=now_fn, sleep_fn=sleep_fn, cancel_fn=cancel_fn,
        )
    except BaseException as exc:
        phase, outcome = ("timeout", "timeout") if isinstance(exc, PublishQueueTimeout) else (("cancelled", "doomed") if isinstance(exc, PublishQueueCancelled) else ("error", "error"))
        with contextlib.suppress(OSError):
            log_queue_event(plan_dir, phase, repo_key=repo_key, plan_slug=slug, attempt_id=attempt_id, publish_outcome=outcome, error=str(exc))
        raise
    was_owned, logged = slot.owns_ticket, False
    try:
        phase = "disabled" if slot.disabled else ("passthrough" if slot.passed_through else "acquired")
        extra = {} if was_owned else {"publish_outcome": "disabled" if slot.disabled else "acquired"}
        log_queue_event(plan_dir, phase, repo_key=slot.repo_key, ticket_id=slot.ticket_id, plan_slug=slug, attempt_id=attempt_id, waited_s=round(slot.waited_s, 3), **extra)
        logged = True
        yield slot
    finally:
        _ENGINE.release_slot(slot)
        if was_owned:
            held_s = round(max(0.0, float(now_fn()) - slot.acquired_at), 3)
            with contextlib.suppress(OSError):
                log_queue_event(plan_dir, "released", repo_key=slot.repo_key, ticket_id=slot.ticket_id, plan_slug=slug, attempt_id=attempt_id, publish_outcome="acquired" if logged else "error", held_s=held_s)


def active_head_ticket(repo_root: str | Path | None = None, *, github_repo: str | None = None, remote_url: str | None = None, own_ticket: str | None = None, now_fn: Callable[[], float] = time.time) -> dict[str, Any] | None:
    """Active foreign head publish ticket for the repo, or None."""
    with contextlib.suppress(ValueError):
        repo_key, qdir = resolve_queue_target(repo_root, github_repo=github_repo, remote_url=remote_url)
        return _ENGINE.active_head_ticket(repo_key, own_ticket=own_ticket, now_fn=now_fn, queue_dir=qdir)
    return None
