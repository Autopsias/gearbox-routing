"""R6 §17.2 — an owner stop leaves a RESERVATION, never a lease.

A land that stops to ask the owner releases its ``git:`` lease but leaves
``<plan-locks>/<resource-slug>.reservation.json`` (default 60 minutes). Another plan's
LAND lease acquisition parks ``land-reserved`` while it is live. Only land lease
acquisition reads it here (worktree setup, ship-begin, ``push:``/``deploy:`` and ``finish`` leases ignore it);
``merge_when_green.py`` also reads the lock folder, found through the pointer below.
Every read-check-write runs inside the lease file's host mutex (``lease_guard.mutex``,
re-entrant per thread), so no plan can acquire between A's reservation and A's release.
Nothing ever extends ``expires_at``.

The owner's answer (``land-ack``/``land-record``/``land-verify``) ends it in the same mutex
hold that takes the lease, in the same process that goes on with the land (``acquire`` with
``why="answered"``); any other land run ends it when it takes the lease (``own-land``).

``publish_pointer`` registers this land's lock folder in ``~/.gearbox-state/land-holds/<owner>__<repo>.json``
(folder: ``LAND_HOLD_DIR``, list ``locks_dirs`` plus latest ``locks_dir``) so a process in any folder
can find every active clone's lock folder from the GitHub name of the repo. The land never deletes it:
the reader checks every listed lock folder itself, so a stale entry is harmless.
"""

import contextlib
import json
import os
import re
import subprocess
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import lease_guard as lg
import run_state_io as rsi
import safe_json as sj
import ship_locks as sl

SECONDS = 3600
STOPS = ("invoke-skill", "gate-on-box-verification", "land-awaits-review")


class Reserved(rsi.LockError):
    """Another plan's live reservation holds this land's turn."""

    def __init__(self, rec):
        self.rec = rec
        super().__init__(f"reserved by {rec.get('plan_slug')} ({rec.get('reason')}) until "
                         f"{rec.get('expires_at')}")


def _path(plan_dir, resource):
    lp = sl._ship_lock_path(plan_dir, resource)
    return lp.with_name(lp.name[:-len(".lock")] + ".reservation.json")


def _same(rec, plan_dir):
    return rec.get("plan_dir") == str(Path(plan_dir).resolve())


def _read(plan_dir, rp):
    """The record, or None (absent, or unreadable: ignored and logged, §17.2 inv. 10)."""
    if not rp.exists():
        return None
    try:
        rec = sj.load_dict(rp.read_bytes())
    except OSError:
        rec = None
    if rec and rec.get("plan_dir") and rec.get("expires_at"):
        return rec
    rsi.log_event(plan_dir, "land_reservation_ignored", file=str(rp), why="unreadable")
    return None


def _remaining(rec):
    try:
        return (datetime.fromisoformat(rec["expires_at"]) - datetime.now(UTC)).total_seconds()
    except (KeyError, TypeError, ValueError):
        return 0.0


def _end_locked(plan_dir, rp, rec, why):
    rp.unlink(missing_ok=True)
    rsi.log_event(rec.get("plan_dir") or plan_dir, "land_reservation_ended", why=why,
                  token=rec.get("token"), resource=rec.get("resource"))


def end(plan_dir, resource, why):
    """End THIS plan's reservation (no-op for another plan's). True when one was removed."""
    rp = _path(plan_dir, resource)
    with lg.mutex(sl._ship_lock_path(plan_dir, resource)):
        rec = _read(plan_dir, rp)
        if rec and _same(rec, plan_dir):
            _end_locked(plan_dir, rp, rec, why)
            return True
    return False


def blocking(plan_dir, resource):
    """The live reservation of ANOTHER plan, or None. An expired one is removed here."""
    rp = _path(plan_dir, resource)
    with lg.mutex(sl._ship_lock_path(plan_dir, resource)):
        rec = _read(plan_dir, rp)
        if rec is None:
            return None
        if _remaining(rec) <= 0:
            _end_locked(plan_dir, rp, rec, "expired")
            return None
        return None if _same(rec, plan_dir) else rec


def _hold_dir():
    return Path(os.environ.get("LAND_HOLD_DIR") or Path.home() / ".gearbox-state" / "land-holds").resolve()


@contextmanager
def _held(plan_dir, resource):
    """Everything that can START a hold (lease, reservation) runs inside the repo's hold mutex, then the
    lease mutex (always this order). `gearbox harvest`/`deploy` (scripts/harvest_hold.py) take the same
    file `<LAND_HOLD_DIR>/<owner>__<repo>.hold.lock.mutex`, created here if missing, so a push never
    overlaps a hold being established, even the first land of a repo (no pointer or lease file yet).
    The pointer is NOT written here: only ``acquire`` and ``reserve`` register a lock folder in the
    repo's pointer list (``locks_dirs``), so a release or a refused acquire never touches it."""
    try:
        owner, repo = (re.sub(r"[^A-Za-z0-9._-]", "_", s) for s in _repo_name(plan_dir))
        hold_lock = _hold_dir() / f"{owner}__{repo}.hold.lock"
    except (ValueError, OSError, subprocess.SubprocessError):
        owner, repo, hold_lock = None, None, None  # origin names no owner/repo: harvest cannot name it either
    held_repo = None
    with contextlib.ExitStack() as stack:
        if hold_lock is not None:
            try:
                stack.enter_context(lg.mutex(hold_lock))
                held_repo = (owner, repo)
            except (OSError, rsi.LockError) as e:   # unusable hold folder: the land goes on (harvest then defers)
                rsi.log_event(plan_dir, "land_hold_mutex_failed", why=str(e)[:200])
        stack.enter_context(lg.mutex(sl._ship_lock_path(plan_dir, resource)))
        yield held_repo


def acquire(plan_dir, resource, why="own-land", **kw):
    """``sl.acquire_ship_lock`` for LAND only: check the reservation and take the lease in one
    mutex hold. Raises ``Reserved`` (taking nothing); the reserving plan passes its own.
    ``why="answered"`` (the owner's answer, §17.2 inv. 5) ends this plan's reservation in that
    same hold whatever the lease attempt returns; ``own-land`` ends it only on success."""
    with _held(plan_dir, resource) as held_repo:
        rec = blocking(plan_dir, resource)
        if rec:
            rsi.log_event(plan_dir, "land_reservation_blocked", resource=str(resource),
                          reserved_by=rec.get("plan_slug"), reason=rec.get("reason"),
                          expires_at=rec.get("expires_at"))
            raise Reserved(rec)
        try:
            sl.acquire_ship_lock(plan_dir, resource, **kw)
            if held_repo is not None:
                try:
                    publish_pointer(plan_dir, resource, strict=True, repo_identity=held_repo)
                except rsi.LockError:
                    sl.release_ship_lock(plan_dir, resource)
                    raise
            else:
                rsi.log_event(plan_dir, "land_pointer_failed", why="hold mutex unavailable")
        except rsi.LockError:
            if why == "answered":
                end(plan_dir, resource, why)
            raise
        end(plan_dir, resource, why)
    rsi.log_event(plan_dir, "lease_acquired", resource=str(resource))    # paired with lease_released


def release(plan_dir, resource, stop=None, why="real-park"):
    """Release the land lease. At an owner ``stop`` the reservation is written first, inside
    the same mutex hold (§17.2 inv. 1); any other exit ends this plan's own reservation."""
    with _held(plan_dir, resource) as held_repo:
        if stop:
            _reserve_locked(plan_dir, resource, stop, SECONDS, held_repo)
        else:
            end(plan_dir, resource, why)
        if sl.release_ship_lock(plan_dir, resource):
            rsi.log_event(plan_dir, "lease_released", resource=str(resource))


def _reserve_locked(plan_dir, resource, reason, seconds, held_repo):
    rp = _path(plan_dir, resource)
    own = _read(plan_dir, rp)
    if own and _same(own, plan_dir) and _remaining(own) > 0:
        if held_repo is not None:
            publish_pointer(plan_dir, resource, strict=True, repo_identity=held_repo)
        return own     # a repeated stop never moves expires_at or the token
    if blocking(plan_dir, resource):
        rsi.log_event(plan_dir, "land_reservation_skipped", resource=str(resource),
                      why="another plan's reservation is live")
        return None
    if held_repo is not None:
        publish_pointer(plan_dir, resource, strict=True, repo_identity=held_repo)  # verify/publish before activating reservation
    now = datetime.now(UTC)
    rec = {"reservation_version": 1, "plan_dir": str(Path(plan_dir).resolve()),
           "plan_slug": Path(plan_dir).name, "token": uuid.uuid4().hex,
           "resource": str(resource), "reason": reason, **rsi.host_fields(),
           "created_at": now.isoformat(), "reservation_seconds": seconds,
           "expires_at": (now + timedelta(seconds=seconds)).isoformat()}
    rsi._atomic_write(rp, json.dumps(rec, indent=2))  # single-writer: _held() holds repo hold and ship-lock mutexes
    rsi.log_event(plan_dir, "land_reserved", reason=reason, token=rec["token"],
                  expires_at=rec["expires_at"])
    return rec


def reserve(plan_dir, resource, reason, seconds=SECONDS):
    """Write this plan's reservation. None (and a log line) while another plan's is live."""
    with _held(plan_dir, resource) as held_repo:
        return _reserve_locked(plan_dir, resource, reason, seconds, held_repo)


def _parse_origin_repo(url):
    """Normalize a GitHub/SSH remote URL to ``(owner, repo)``, or None for local paths."""
    url = url.strip()
    if "://" in url:
        m = re.match(r"^(?:https?|ssh|git)://[^/]+/([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    elif ":" in url and not url.startswith(("/", ".")):
        m = re.match(r"^(?:[^/@:]+@)?[^/@:]+:/?([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    else:
        m = re.search(r"(?:^|/)github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    return (m.group(1), m.group(2)) if m else None


def _repo_name(plan_dir):
    """``owner/repo`` from the origin URL (https or ssh), or raise ValueError."""
    url = subprocess.run(["git", "-C", str(plan_dir), "remote", "get-url", "origin"],
                         capture_output=True, text=True, timeout=30, check=False).stdout.strip()
    parsed = _parse_origin_repo(url)
    if not parsed:
        raise ValueError(f"no owner/repo in origin url {url!r}")
    return parsed


def _existing_lock_dirs(old):
    if not isinstance(old, dict):
        return []
    raw = old.get("locks_dirs")
    prev = [*(raw if isinstance(raw, list) else ()), old.get("locks_dir")]
    return [p for p in dict.fromkeys(prev) if isinstance(p, str) and p and os.path.isdir(p)]


def publish_pointer(plan_dir, resource, *, strict=False, repo_identity=None):
    """Register this land's lock folder for any process on this Mac. Never deletes.
    When ``strict`` is True (repo hold mutex is writable/held), raise ``LockError`` on failure
    so an active lease or reservation is never left invisible to ``harvest_hold``."""
    try:
        owner, repo = (repo_identity if repo_identity is not None
                       else tuple(re.sub(r"[^A-Za-z0-9._-]", "_", s) for s in _repo_name(plan_dir)))
        d = _hold_dir()
        d.mkdir(parents=True, exist_ok=True)
        d_resolved = d.resolve()
        pf = d_resolved / f"{owner}__{repo}.json"
        if not pf.is_relative_to(d_resolved):
            raise ValueError(f"pointer path escapes hold dir: {pf}")
        hold_lock = d_resolved / f"{owner}__{repo}.hold.lock"
        locks_dir = str(sl._ship_lock_path(plan_dir, resource).parent.resolve())
        with lg.mutex(hold_lock):
            if pf.is_symlink():
                raise ValueError(f"pointer path is a symlink: {pf}")
            pf_resolved = pf.resolve()
            if not pf_resolved.is_relative_to(d_resolved):
                raise ValueError(f"pointer path escapes hold dir: {pf}")
            try:
                old = json.loads(pf_resolved.read_text())
            except (OSError, ValueError):
                old = None
            locks_dirs = list(dict.fromkeys([*_existing_lock_dirs(old), locks_dir]))
            rec = {"hold_version": 1, "repo": f"{owner}/{repo}", "locks_dir": locks_dir,
                   "locks_dirs": locks_dirs, "resource": str(resource)}
            if isinstance(old, dict) and {k: old.get(k) for k in rec} == rec:
                return
            rec["written_at"] = datetime.now(UTC).isoformat()
            tmp = pf_resolved.with_name(f"{pf_resolved.name}.{uuid.uuid4().hex}.tmp")
            try:
                tmp.write_text(json.dumps(rec, indent=2))
                os.replace(tmp, pf_resolved)  # single-writer: guarded by lg.mutex(hold_lock)
            except OSError:
                tmp.unlink(missing_ok=True)
                raise
    except Exception as e:  # noqa: BLE001 — non-strict never fails the land; strict fails closed
        rsi.log_event(plan_dir, "land_pointer_failed", why=str(e)[:200])
        if strict:
            raise rsi.LockError(f"cannot publish land hold pointer: {e}") from e


def owner_stop(out):
    """The owner-stop name of a land result, or None for a real park, a success or an error."""
    kind = out.get("kind") if out.get("action") == "land-parked" else out.get("action")
    return kind if kind in STOPS else None


def parked(rec):
    """The ``land-reserved`` park for a blocked land. It takes nothing and writes nothing."""
    from land_brief import reserved  # noqa: PLC0415
    wait = max(1, int(_remaining(rec)))
    return {"action": "land-parked", "kind": "land-reserved", "reserved_by": rec.get("plan_slug"),
            "reason": rec.get("reason"), "expires_at": rec.get("expires_at"),
            "retry_after_seconds": wait, "brief": reserved(rec, wait)}


def retry_fields(plan_dir, resource):
    """``expires_at`` and ``retry_after_seconds`` of the lease that blocks a land (§17.2 inv. 11)."""
    try:
        exp = sl._read_lock(sl._ship_lock_path(plan_dir, resource)).get("expires_at")
    except rsi.LockError:      # an unreadable lease still answers land-locked, with the fallback wait
        exp = None
    wait = _remaining({"expires_at": exp}) or 60   # shortcut: no usable expiry, poll every minute
    return {"expires_at": exp, "retry_after_seconds": min(max(1, int(wait)), 3600)}
