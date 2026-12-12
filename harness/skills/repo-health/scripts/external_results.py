#!/usr/bin/env python3
"""Commit-keyed external result store, route locks, and persistent clean worktrees.

Results live under the repo's COMMON git dir (`git rev-parse --git-common-dir`
-> repo-health-external/), never in the tracked tree, so a commit cannot forge
a passing record.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from card import card_lock, health_dir, load_card, save_card
from common import parse_json, run, typed

COMMIT_RE = re.compile(r"[0-9a-f]{40}")
HEX_REF_RE = re.compile(r"[0-9a-f]{4,40}")
CHECK_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]*")
VALID_STATUSES = ("pass", "fail", "warn")
VALID_ROUTES = ("suite", "sast", "secrets")
EXTERNAL_CHECKS = ("test.suite", "test.runtime", "test.parallel-safety", "sec.sast")
MAX_AGE_DAYS = 8
PARALLEL_SAFETY_DAYS = 14
HISTORY_LIMIT = 20
DEFAULT_WORKTREE_TIMEOUT_S = 900
DEFAULT_WAIT_LOCK_S = 900


class LockBusyError(RuntimeError):
    """Raised when a route lock is held by another live process."""
    def __init__(self, message, info=None):
        super().__init__(message)
        self.info = info or {}


class WorktreeError(RuntimeError):
    """Raised when preparing or resetting a persistent clean worktree fails."""


class WorktreeNotReadyError(WorktreeError):
    """Raised when a worktree does not exist and create=False."""


def common_git_dir(repo):
    """Resolved common git dir shared by the main checkout and linked worktrees."""
    rc, out = run(["git", "rev-parse", "--git-common-dir"], repo)
    if rc != 0 or not out.strip():
        return None
    return (Path(repo) / out.strip()).resolve()


def store_dir(repo):
    gd = common_git_dir(repo)
    return gd / "repo-health-external" if gd is not None else None


def _contained(base, filename):
    if any(c in filename for c in ("/", "\\", "..", "\x00")):
        raise ValueError(f"unsafe filename: {filename!r}")
    base_res = base.resolve()
    target = (base_res / filename).resolve()
    if not target.is_relative_to(base_res):
        raise ValueError(f"path escapes store dir: {filename!r}")
    return target


def _atomic_write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_path, path)  # single-writer: atomic temp-file swap helper; callers hold the lock
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


@contextlib.contextmanager
def state_lock(lock_file, *_targets):
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_file, "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def resolve_commit(repo, ref, *, allow_head=False):
    """Resolve a hex commit ref (or HEAD when allowed) to a full 40-hex sha."""
    if not isinstance(ref, str):
        return ""
    ref = ref.strip()
    if ref == "HEAD":
        if not allow_head:
            return ""
    elif not HEX_REF_RE.fullmatch(ref):
        return ""
    rc, out = run(["git", "rev-parse", "--verify", f"{ref}^{{commit}}"], repo)
    sha = out.strip()
    return sha if rc == 0 and COMMIT_RE.fullmatch(sha) else ""


def resolve_card_commit(repo, card):
    return resolve_commit(repo, typed(card.get("commit"), str, "").strip())


def _parse_iso_dt(value):
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    raw = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        try:
            d = date.fromisoformat(raw[:10])
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        except ValueError:
            return None
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).astimezone(timezone.utc)


def _utc_now(now=None):
    if now is None:
        return datetime.now(timezone.utc)
    return (now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now).astimezone(timezone.utc)


def write(repo, check_id, status, detail, commit, source, seconds,
          seed=None, randomly=None, ran_at=None):
    """Write the latest record and bounded history for check_id under common git dir."""
    if not isinstance(check_id, str) or not CHECK_ID_RE.fullmatch(check_id):
        raise ValueError(f"invalid check_id: {check_id!r}")
    if status not in VALID_STATUSES:
        raise ValueError(f"invalid status {status!r}; expected one of {VALID_STATUSES}")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        raise ValueError(f"commit must be a full 40-hex sha, got {commit!r}")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a non-empty string")
    sd = store_dir(repo)
    if sd is None:
        raise ValueError(f"not a git repository: {repo}")
    sd.mkdir(parents=True, exist_ok=True)
    ts = ran_at.strip() if isinstance(ran_at, str) and ran_at.strip() else datetime.now(timezone.utc).isoformat(timespec="seconds")
    rec = {
        "check_id": check_id, "status": status, "detail": " ".join(str(detail).splitlines()).strip(),
        "commit": commit, "source": source.strip(), "ran_at": ts, "seconds": seconds,
        "seed": seed, "randomly": None if randomly is None else bool(randomly),
    }
    latest_p, hist_p = _contained(sd, f"{check_id}.json"), _contained(sd, f"{check_id}.history.jsonl")
    with state_lock(sd / "store.lock", latest_p, hist_p):
        _atomic_write_text(latest_p, json.dumps(rec, indent=1) + "\n")
        entries = (history(repo, check_id) + [rec])[-HISTORY_LIMIT:]
        _atomic_write_text(hist_p, "".join(json.dumps(e) + "\n" for e in entries))
    return rec


def history(repo, check_id):
    """Return up to HISTORY_LIMIT stored records for check_id, oldest first."""
    if not isinstance(check_id, str) or not CHECK_ID_RE.fullmatch(check_id):
        return []
    sd = store_dir(repo)
    if sd is None or not sd.is_dir():
        return []
    hist_path = _contained(sd, f"{check_id}.history.jsonl")
    if not hist_path.is_file():
        return []
    try:
        lines = hist_path.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return []
    out = [item for ln in lines if ln.strip() and (item := parse_json(ln)) is not None]
    return out[-HISTORY_LIMIT:]


def _default_heartbeat_path():
    env = os.environ.get("REPO_HEALTH_OVERNIGHT_HEARTBEAT")
    return Path(env) if env else (Path.home() / ".gearbox-state" / "repo-health-overnight" / "last-run.json")


def overnight_heartbeat_miss(now=None, heartbeat_path=None):
    """Return miss reason when the overnight heartbeat is missing or older than 8 days."""
    now_dt = _utc_now(now)
    hb = Path(heartbeat_path) if heartbeat_path is not None else _default_heartbeat_path()
    try:
        data = parse_json(hb.read_text(encoding="utf-8", errors="replace")) if hb.is_file() else None
    except OSError:
        data = None
    if data is None:
        return "overnight did not run since never"
    dt = next((d for k in ("ran_at", "finished_at", "ts", "date") if (d := _parse_iso_dt(data.get(k)))), None)
    if dt is None:
        return "overnight did not run since never"
    if (now_dt - dt) > timedelta(days=MAX_AGE_DAYS):
        return f"overnight did not run since {dt.date().isoformat()}"
    return ""


def _other_commit_reason(repo, tested, head):
    rc, out = run(["git", "rev-list", "--count", f"{tested}..{head}"], repo)
    if rc == 0 and out.strip().isdigit():
        return f"other commit ({tested[:8]}, HEAD is {int(out.strip())} commit(s) ahead)"
    return f"other commit ({tested[:8]}, not an ancestor of HEAD)"


def _load_latest(repo, check_id):
    sd = store_dir(repo)
    if sd is None or not sd.is_dir():
        return None
    p = _contained(sd, f"{check_id}.json")
    try:
        rec = parse_json(p.read_text(encoding="utf-8", errors="replace")) if p.is_file() else None
    except OSError:
        return None
    if rec is None:
        return None
    if not COMMIT_RE.fullmatch(typed(rec.get("commit"), str, "")):
        return None
    return rec if typed(rec.get("status"), str, "") in VALID_STATUSES else None


def read(repo, check_id, head, *, now=None, heartbeat_path=None):
    """Return (record, '') on a valid match for head within 8 days, else (None, reason)."""
    if not (isinstance(head, str) and COMMIT_RE.fullmatch(head)
            and isinstance(check_id, str) and CHECK_ID_RE.fullmatch(check_id)):
        return None, "no record"
    rec = _load_latest(repo, check_id)
    if rec is None:
        return None, "no record"
    now_dt = _utc_now(now)
    is_overnight = rec.get("source") == "overnight"
    if rec["commit"] != head:
        if is_overnight and (hb := overnight_heartbeat_miss(now=now_dt, heartbeat_path=heartbeat_path)):
            return None, hb
        return None, _other_commit_reason(repo, rec["commit"], head)
    ran_dt = _parse_iso_dt(rec.get("ran_at"))
    if ran_dt is None or (now_dt - ran_dt) > timedelta(days=MAX_AGE_DAYS):
        if is_overnight and (hb := overnight_heartbeat_miss(now=now_dt, heartbeat_path=heartbeat_path)):
            return None, hb
        age_d = int((now_dt - ran_dt).total_seconds() // 86400) if ran_dt else MAX_AGE_DAYS + 1
        return None, f"too old ({age_d}d > {MAX_AGE_DAYS}d)"
    return rec, ""


def _is_head_or_ancestor(repo, commit, head, cache):
    if not commit or not head or not COMMIT_RE.fullmatch(commit):
        return False
    if commit == head:
        return True
    if commit not in cache:
        cache[commit] = run(["git", "merge-base", "--is-ancestor", commit, head], repo)[0] == 0
    return cache[commit]


def parallel_safety(repo, *, head=None, now=None):
    """Compute (status, detail) for test.parallel-safety from HEAD/ancestor test.suite history."""
    head = resolve_commit(repo, "HEAD", allow_head=True) if head is None else head
    cutoff = _utc_now(now) - timedelta(days=PARALLEL_SAFETY_DAYS)
    cache = {}
    recent = [r for r in history(repo, "test.suite")
              if (dt := _parse_iso_dt(r.get("ran_at"))) is not None and dt >= cutoff
              and _is_head_or_ancestor(repo, typed(r.get("commit"), str, ""), head, cache)]
    if not recent:
        return "pending", "no recent test.suite runs within 14 days"
    if len(recent) >= 2 and {recent[-2].get("status"), recent[-1].get("status")} == {"pass", "fail"}:
        a, b = recent[-2], recent[-1]
        return ("warn", f"suite runs disagreed: {str(a.get('commit', '?'))[:8]} "
                f"(seed={a.get('seed')}, {a.get('status')}) vs "
                f"{str(b.get('commit', '?'))[:8]} (seed={b.get('seed')}, {b.get('status')})")
    latest = recent[-1]
    if latest.get("randomly") is False:
        return "na", "pytest-randomly not installed"
    if latest.get("randomly") is True and latest.get("seed") is None:
        return "na", "seed not visible in the remote route"
    greens = [r for r in recent if r.get("status") == "pass"]
    if len(greens) < 2:
        return "pending", f"only {len(greens)} green run(s) within 14 days; need 2 with different seeds"
    g1, g2 = greens[-2], greens[-1]
    s1, s2 = g1.get("seed"), g2.get("seed")
    if s1 is not None and s2 is not None:
        if str(s1) != str(s2):
            return "pass", f"2 green runs with different seeds ({s1}, {s2}) within 14 days"
        return "pending", f"last 2 green runs used the same seed ({s1}); need a second seed"
    if g1.get("randomly") is False or g2.get("randomly") is False:
        return "na", "pytest-randomly not installed"
    if g1.get("randomly") is True or g2.get("randomly") is True:
        return "na", "seed not visible in the remote route"
    return "pending", "green runs have no seed recorded"


def apply_to_checks(repo, checks, tree_key, *, head=None, now=None, heartbeat_path=None):
    """Fill pending external checks from the store without overriding measured rows."""
    head = resolve_commit(repo, "HEAD", allow_head=True) if head is None else head
    is_dirty = not bool(tree_key)
    filled = []
    for c in checks:
        cid = c.get("id")
        if cid not in EXTERNAL_CHECKS or c.get("status") != "pending":
            continue
        if cid == "test.parallel-safety":
            st, det = parallel_safety(repo, head=head, now=now)
            if st != "pending":
                c["status"], c["detail"], c["external"] = st, det, True
                filled.append(cid)
            elif history(repo, "test.suite"):
                c["detail"] = f"{c['detail']} — {det}" if c["detail"] else det
            continue
        rec, miss = read(repo, cid, head, now=now, heartbeat_path=heartbeat_path)
        if rec is not None:
            c["status"] = rec["status"]
            detail = rec["detail"]
            if is_dirty:
                detail = f"{detail} (tested committed HEAD, not the uncommitted edits)"
            c["detail"], c["recorded"], c["external"] = detail, rec["ran_at"][:10], True
            filled.append(cid)
        elif miss and miss != "no record":
            c["detail"] = f"{c['detail']} — {miss}" if c["detail"] else miss
    return filled


def publish(repo, record):
    """Write record to store and update scorecard only if card commit matches record commit."""
    commit = record.get("commit", "")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        raise ValueError(f"publish requires a full 40-hex commit sha, got {commit!r}")
    cid, status = record["check_id"], record["status"]
    detail = " ".join(str(record.get("detail", "")).splitlines()).strip()
    if status in VALID_STATUSES:
        write(repo, cid, status, detail, commit, record.get("source", "external"), record.get("seconds"),
              seed=record.get("seed"), randomly=record.get("randomly"), ran_at=record.get("ran_at"))
    card_path = health_dir(repo) / "scorecard.json"
    if not card_path.is_file() or card_path.stat().st_size == 0:
        return False
    with card_lock(repo):
        try:
            card = load_card(repo)
        except (OSError, ValueError):
            return False
        if resolve_card_commit(repo, card) != commit:
            return False
        for c in card["checks"]:
            if c["id"] == cid:
                c["status"], c["detail"], c["external"] = status, detail, True
                c["recorded"] = date.today().isoformat()
                save_card(repo, card)
                return True
        return False


def card_is_recent(repo, max_days, *, today=None):
    """True when scorecard.json exists and its date is within max_days of today."""
    try:
        card = load_card(repo)
        card_date = date.fromisoformat(typed(card.get("date"), str, "").strip())
    except (OSError, ValueError):
        return False
    age = ((today or date.today()) - card_date).days
    return 0 <= age <= max_days


def lock_path(repo, route):
    if route not in VALID_ROUTES:
        raise ValueError(f"invalid route {route!r}; expected one of {VALID_ROUTES}")
    gd = common_git_dir(repo)
    if gd is None:
        raise ValueError(f"not a git repository: {repo}")
    return _contained(gd, f"repo-health-{route}.lock")


def _read_lock_info(lp):
    try:
        return parse_json(lp.read_text(encoding="utf-8", errors="replace")) or {}
    except OSError:
        return {}


@contextlib.contextmanager
def repo_lock(repo, route, *, wait=False, deadline_s=None, holder="repo-health"):
    """Acquire an fcntl.flock lock for (repo, route) in the common git dir."""
    lp = lock_path(repo, route)
    meta_p = lp.with_suffix(".meta.json")
    lp.parent.mkdir(parents=True, exist_ok=True)
    fallback_until = time.time() + (deadline_s if deadline_s is not None else DEFAULT_WAIT_LOCK_S)
    with open(lp, "a+", encoding="utf-8") as fh:  # single-writer: lockfile handle; flock(LOCK_EX) held before any write
        locked = False
        try:
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError:
                    info = _read_lock_info(meta_p)
                    hd = info.get("deadline")
                    wait_until = float(hd) if isinstance(hd, (int, float)) else fallback_until
                    if wait and time.time() < wait_until:
                        time.sleep(min(0.05, max(0.01, wait_until - time.time())))
                        continue
                    who = info.get("holder") or f"pid {info.get('pid')}"
                    raise LockBusyError(f"busy: {who}", info) from None
            deadline = (time.time() + deadline_s) if deadline_s is not None else None
            payload = json.dumps({
                "route": route, "pid": os.getpid(),
                "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "deadline": deadline, "holder": holder,
            }) + "\n"
            _atomic_write_text(meta_p, payload)  # single-writer: flock(LOCK_EX) held on lp
            yield lp
        finally:
            if locked:
                with contextlib.suppress(OSError):
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _cache_root():
    env = os.environ.get("REPO_HEALTH_CACHE_DIR")
    return Path(env) if env else (Path.home() / ".cache" / "repo-health")


def worktree_path(repo, route):
    if route not in VALID_ROUTES:
        raise ValueError(f"invalid route {route!r}; expected one of {VALID_ROUTES}")
    gd = common_git_dir(repo)
    if gd is None:
        raise ValueError(f"not a git repository: {repo}")
    name = gd.parent.name if gd.name == ".git" else Path(repo).resolve().name
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "repo"
    digest = hashlib.sha1(str(gd).encode("utf-8")).hexdigest()
    root = _cache_root().resolve()
    wt = (root / f"{safe}-{digest}" / f"wt-{route}").resolve()
    if not wt.is_relative_to(root):
        raise ValueError(f"worktree path escapes cache root: {wt}")
    return wt


def _run_git(args, cwd, timeout_s):
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return p.returncode, (p.stdout + p.stderr).strip()


def _remove_worktree(repo, wt):
    _run_git(["worktree", "remove", "--force", str(wt)], repo, 60)
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)
    _run_git(["worktree", "prune"], repo, 60)


@contextlib.contextmanager
def clean_head_worktree(repo, route, commit="HEAD", *, create=False, timeout_s=DEFAULT_WORKTREE_TIMEOUT_S):
    """Prepare a persistent clean detached worktree at `commit` and yield its Path."""
    target = resolve_commit(repo, commit or "HEAD", allow_head=True)
    if not target:
        raise WorktreeError(f"cannot resolve commit {commit!r} in {repo}")
    wt = worktree_path(repo, route)
    if not wt.exists():
        if not create:
            raise WorktreeNotReadyError(f"{route} worktree not ready; the overnight job creates it")
        wt.parent.mkdir(parents=True, exist_ok=True)
        _run_git(["worktree", "prune"], repo, 60)
        rc, out = _run_git(["worktree", "add", "--detach", str(wt), target], repo, timeout_s)
        if rc != 0:
            _remove_worktree(repo, wt)
            raise WorktreeError(f"git worktree add failed: {out}")
    else:
        rc1, out1 = _run_git(["checkout", "--detach", "--force", target], wt, timeout_s)
        rc2, out2 = _run_git(["clean", "-ffdx"], wt, timeout_s) if rc1 == 0 else (rc1, out1)
        rc3, head_out = _run_git(["rev-parse", "HEAD"], wt, 60) if rc2 == 0 else (rc2, out2)
        rc4, st_out = _run_git(["status", "--porcelain"], wt, 60) if rc3 == 0 else (rc3, head_out)
        if any(r != 0 for r in (rc1, rc2, rc3, rc4)) or head_out.strip() != target or st_out.strip():
            _remove_worktree(repo, wt)
            raise WorktreeError(f"worktree reset failed for {wt}: {out1 or out2 or head_out or st_out}")
    yield wt


def dispatch_route(cmd, repo, set_result, ns):
    """Dispatch health.py route subcommands (scan-secrets, suite-remote, scan-sast)."""
    if cmd == "scan-secrets":
        import secrets_scan
        secrets_scan.record(repo, set_result, commit=ns.commit, wait_lock=ns.wait_lock)
    elif cmd == "suite-remote":
        import suite_remote
        suite_remote.record(repo, set_result, commit=ns.commit, wait_lock=ns.wait_lock)
    elif cmd == "scan-sast":
        import sast_scan
        sast_scan.record(repo, set_result, commit=ns.commit, wait_lock=ns.wait_lock, full=ns.full)
