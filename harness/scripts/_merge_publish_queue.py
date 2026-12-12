"""Stdlib-only post-CI FIFO publish-window queue engine (zero imports from skills/)."""
from __future__ import annotations
import contextlib, fcntl, inspect, json, math, os, re, socket, subprocess, sys, tempfile, threading, time, uuid  # noqa: E401 — stdlib-only compact engine
from collections.abc import Callable, Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
DEFAULT_TTL_S, DEFAULT_MAX_HOLD_S, DEFAULT_POLL_S, MIN_WAIT_HEARTBEAT_S = 240.0, 300.0, 2.0, 30.0
OPT_OUT_ENV, HOLD_DIR_ENV, TICKET_SUFFIX, _UTC_SUFFIX = "PLAN_EXECUTE_PUBLISH_QUEUE", "LAND_HOLD_DIR", ".ticket.json", " UTC"
LAND_HOLD_DIR, KILL_SWITCH_NAME, _UNSET = Path.home() / ".gearbox-state" / "land-holds", "publish-queue.off", object()
_REQ_KEYS = frozenset({"ticket_id", "plan_slug", "pid", "enqueued_at_ns", "wait_expires_at", "acquired_at", "expires_at"})
_KEY_UNSAFE_RX, _SAFE_ID_RX, _IO_UUID_RX = re.compile(r"[^a-z0-9._-]+"), re.compile(r"^[A-Za-z0-9._-]+$"), re.compile(r'"IOPlatformUUID"\s*=\s*"([^"]+)"')
_LOCK_STATE, _OWN_PID_STARTS, _OS_MID_CACHE = threading.local(), {}, {}
class PublishQueueTimeout(TimeoutError):
    """Raised when waiting for a publish-window slot reaches the deadline."""
class PublishQueueCancelled(Exception):
    """Raised when acquire_slot's cancel_fn returns True while waiting."""
class PublishSlot:
    def __init__(self, repo_key: str, queue_dir: Path | None, ticket_id: str, plan_slug: str, ticket_path: Path | None, acquired_at: float, expires_at: float | None, waited_s: float, owns_ticket: bool = True, disabled: bool = False, passed_through: bool = False, enqueued_at_ns: int | None = None) -> None:
        self.repo_key, self.queue_dir, self.ticket_id, self.plan_slug, self.ticket_path, self.acquired_at, self.expires_at, self.waited_s, self.owns_ticket, self.disabled, self.passed_through, self.enqueued_at_ns = repo_key, queue_dir, ticket_id, plan_slug, ticket_path, acquired_at, expires_at, waited_s, owns_ticket, disabled, passed_through, enqueued_at_ns
def _check_dl(name: str, dl: float | None, now_fn: Callable[[], float]) -> float:
    if dl is not None and (now := float(now_fn())) >= dl:
        raise PublishQueueTimeout(f"publish queue deadline reached for {name}")
    return float(now_fn()) if dl is None else now
class _Budget:
    def __init__(self, key: str, dl: float | None, poll: float, now_fn: Callable[[], float], sleep_fn: Callable[[float], Any], cancel_fn: Callable[[float], bool] | None) -> None:
        self.key, self.dl, self.poll, self.now_fn, self.sleep_fn, self.cancel_fn, self.next_c = key, dl, poll, now_fn, sleep_fn, cancel_fn, -math.inf
    def check(self) -> float:
        now = _check_dl(self.key, self.dl, self.now_fn)
        if self.cancel_fn is not None and now >= self.next_c:
            if self.cancel_fn(self.dl - now if self.dl is not None else math.inf):
                raise PublishQueueCancelled(f"publish queue cancelled for {self.key}")
            self.next_c = (now := _check_dl(self.key, self.dl, self.now_fn)) + self.poll
        return now
    def probe_t(self) -> float:
        now = self.check()
        return min(2.0, self.dl - now if self.dl is not None else math.inf, self.next_c - now if self.cancel_fn is not None else math.inf)
def _hold_dir() -> Path: return Path(os.environ.get(HOLD_DIR_ENV) or LAND_HOLD_DIR).expanduser().resolve()
def publish_queue_enabled() -> bool: return os.environ.get(OPT_OUT_ENV, "").strip().lower() not in ("0", "false", "off", "no") and not (_hold_dir() / KILL_SWITCH_NAME).exists()
def _bind_cancel(fn: Callable[..., bool] | None) -> Callable[[float], bool] | None:
    with contextlib.suppress(TypeError, ValueError):
        if fn is not None and not any(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL) for p in inspect.signature(fn).parameters.values()):
            return lambda _tl: bool(fn())
    return fn
def _os_machine_id(timeout: float = 5.0) -> str | None:
    if (cached := _OS_MID_CACHE.get("id")) is not None:
        return cached
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if sys.platform == "darwin" and timeout > 0 and (p := subprocess.run(["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True, timeout=timeout, check=False)).returncode == 0 and (m := _IO_UUID_RX.search(p.stdout or "")) and (val := m.group(1).strip()):
            return _OS_MID_CACHE.setdefault("id", val.lower())
    for pth in ("/etc/machine-id", "/var/lib/dbus/machine-id") if sys.platform.startswith("linux") else ():
        with contextlib.suppress(OSError):
            if val := Path(pth).read_text(encoding="utf-8").strip():
                return _OS_MID_CACHE.setdefault("id", val.lower())
    return None
def _machine_id(timeout: float = 5.0) -> int | str | None: return mid if ((mid := _os_machine_id(timeout)) is not None or sys.platform == "darwin" or sys.platform.startswith("linux")) else (n if (((n := uuid.getnode()) >> 40) & 1) == 0 else socket.gethostname().lower().split(".")[0])
def _same_machine(rec: dict[str, Any], cur_mid: int | str | None) -> bool: return (rec.get("machine_id") == cur_mid) if (rec.get("machine_id") is not None and cur_mid is not None) else (isinstance(h := rec.get("host"), str) and bool(h.strip()) and h.strip().lower().split(".")[0] == socket.gethostname().strip().lower().split(".")[0])
def canonical_repo_key(repo: str) -> str:
    raw = (repo or "").strip()
    parts = [_KEY_UNSAFE_RX.sub("_", p.strip().lower()) for p in (raw.split("/", 1) if "/" in raw else [raw])]
    if not raw or any(not p or p in (".", "..") for p in parts):
        raise ValueError(f"invalid repo key: {repo!r}")
    return "__".join(parts)
def queue_dir_for(repo: str | None = None, *, queue_dir: str | Path | None = None) -> tuple[str, Path]:
    if queue_dir is not None:
        if (raw := Path(queue_dir).expanduser()).is_symlink():
            raise ValueError(f"queue dir must not be a symlink: {raw}")
        return canonical_repo_key(repo or raw.resolve().name), raw.resolve()
    key, base = canonical_repo_key(repo or ""), _hold_dir()
    if (raw := base / f"{key}.publish-queue").is_symlink() or not (qdir := raw.resolve()).is_relative_to(base) or qdir == base:
        raise ValueError(f"unsafe queue dir: {raw}")
    return key, qdir
def _wait_lock_retry(name: str, dl: float | None, now_fn: Callable[[], float], sleep_fn: Callable[[float], Any], cancel_fn: Callable[[float], bool] | None, step: float = 0.05) -> None:
    if cancel_fn is not None and cancel_fn(dl - _check_dl(name, dl, now_fn) if dl is not None else math.inf):
        raise PublishQueueCancelled(f"publish queue cancelled waiting on lock for {name}")
    now = _check_dl(name, dl, now_fn)
    sleep_fn(min(step, dl - now) if dl is not None else step)
@contextlib.contextmanager
def repo_lock(queue_dir: Path, deadline: float | None = None, now_fn: Callable[[], float] = time.time, sleep_fn: Callable[[float], Any] = time.sleep, cancel_fn: Callable[..., bool] | None = None, *, step: float = 0.05) -> Generator[Path]:
    if (qdir := Path(queue_dir)).is_symlink():
        raise ValueError(f"queue dir must not be a symlink: {qdir}")
    qdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(qdir, 0o700)
    root, held, b_cancel = qdir.resolve(), _LOCK_STATE.__dict__.setdefault("held", {}), _bind_cancel(cancel_fn)
    if held.get(key := str(root), 0) > 0:
        held[key] += 1
        try:
            yield root
        finally:
            held[key] -= 1
        return
    if (raw_lock := root / ".queue.lock").is_symlink() or not (lock_path := raw_lock.resolve()).is_relative_to(root) or lock_path == root:
        raise ValueError(f"unsafe lock path: {raw_lock}")
    with open(lock_path, "a", encoding="utf-8") as fh:
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                _wait_lock_retry(root.name, deadline, now_fn, sleep_fn, b_cancel, step)
        held[key] = 1
        try:
            yield root
        finally:
            held.pop(key, None)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
def _pid_start(pid: int, timeout: float | None = None) -> str | None:
    if pid == os.getpid() and pid in _OWN_PID_STARTS:
        return _OWN_PID_STARTS[pid]
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if (eff_t := 2.0 if timeout is None else min(2.0, float(timeout))) > 0 and (p := subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=eff_t, check=False, env={**os.environ, "TZ": "UTC", "LC_ALL": "C"})).returncode == 0 and (out := (p.stdout or "").strip()):
            return _OWN_PID_STARTS.setdefault(pid, out + _UTC_SUFFIX) if pid == os.getpid() else out + _UTC_SUFFIX
    return None
def _dead_reason(rec: dict[str, Any], *, cur_mid: Any = _UNSET, probe_timeout: float | None = None) -> str | None:
    if not _same_machine(rec, _machine_id() if cur_mid is _UNSET else cur_mid):
        return None
    if not isinstance((pid := rec.get("pid")), int) or isinstance(pid, bool) or pid <= 0:
        return "invalid-pid"
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError) as exc:
        return "dead-pid" if isinstance(exc, ProcessLookupError) else "invalid-pid"
    except OSError:
        pass
    return "reused-pid" if (isinstance(rs := rec.get("pid_start"), str) and rs.endswith(_UTC_SUFFIX) and (cur := _pid_start(pid, timeout=probe_timeout)) is not None and cur != rs) else None
def _is_num(v: Any) -> bool:
    with contextlib.suppress(OverflowError, ValueError, TypeError):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
    return False
def _clamp_pos(v: Any, d: float, c: float) -> float: return min(float(v), c) if (_is_num(v) and float(v) > 0) else min(d, c)
def _eff_hold(rec: dict[str, Any], now: float, path: Path | None = None) -> tuple[float, float, float]:
    mh, acq = _clamp_pos(rec.get("max_hold_s"), DEFAULT_MAX_HOLD_S, DEFAULT_MAX_HOLD_S), float(rec["acquired_at"])
    if path is not None and acq > now:
        with contextlib.suppress(OSError):
            acq = min(path.stat().st_mtime, now)
    return mh, (ea := min(acq, now)), min(float(rec["expires_at"]), ea + mh, now + mh)
def _is_expired(rec: dict[str, Any], now: float) -> bool: return (_eff_hold(rec, now)[2] <= now) if rec["acquired_at"] is not None else (min(float(rec["wait_expires_at"]), now + DEFAULT_MAX_HOLD_S) <= now)
def _drop(path: Path, msg: str, mutate: bool) -> None:
    _ = msg and print(f"publish-queue: {msg}", file=sys.stderr)
    if mutate:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
def _drop_owned(qdir: Path, path: Path, ens: int | None) -> bool: return (_drop(path, "", True), True)[1] if (ens is None or ((ld := _read_ticket(qdir, path, False)) is not None and ld[1]["enqueued_at_ns"] == ens)) else True
def _release_owned(qdir: Path, path: Path, ens: int | None, dl: float, now_fn: Callable[[], float] = time.time, sleep_fn: Callable[[float], Any] = time.sleep, step: float = 0.05) -> None:
    done = False
    with contextlib.suppress(PublishQueueTimeout, OSError), repo_lock(qdir, dl, now_fn, sleep_fn, step=step) as root:
        done = _drop_owned(root, path, ens)
    if not done:
        with contextlib.suppress(OSError):
            _drop_owned(qdir.resolve(), path, ens)
def _write_ticket(queue_dir: Path, ticket_id: str, rec: dict[str, Any]) -> Path:
    if not ticket_id or ticket_id in (".", "..") or not _SAFE_ID_RX.fullmatch(ticket_id):
        raise ValueError(f"invalid ticket_id: {ticket_id!r}")
    if (raw := (root := queue_dir.resolve()) / f"{ticket_id}{TICKET_SUFFIX}").is_symlink() or not (target := raw.resolve()).is_relative_to(root) or target == root:
        raise ValueError(f"unsafe ticket path: {raw}")
    with repo_lock(root):
        fd, tmp = tempfile.mkstemp(dir=root, prefix=f".{target.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, indent=2) + "\n")
            os.replace(tmp, target)  # single-writer: guarded by repo_lock(root)
        except BaseException:
            _drop(Path(tmp), "", True)
            raise
    return target
def _read_ticket(root: Path, entry: Path, mutate: bool) -> tuple[Path, dict[str, Any], tuple[int, str]] | None:
    if entry.is_symlink() or not (res := entry.resolve()).is_relative_to(root) or res == root:
        return _drop(entry, f"ignoring unsafe ticket path {entry.name}", False)
    verb, eid = ("reclaiming" if mutate else "ignoring"), entry.name[:-len(TICKET_SUFFIX)]
    try:
        mtime_ns, text = res.stat().st_mtime_ns, res.read_text(encoding="utf-8")
        rec = json.loads(text)
    except FileNotFoundError:
        return None
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        return _drop(res, f"{verb} corrupt ticket {entry.name}: {exc}", mutate)
    if isinstance(rec, dict):
        mid, host, pid = rec.get("machine_id"), rec.get("host"), rec.get("pid")
        mid_ok, host_ok = ((isinstance(mid, str) and bool(mid.strip())) or (isinstance(mid, int) and not isinstance(mid, bool) and mid > 0)), (isinstance(host, str) and bool(host.strip()))
        if (_REQ_KEYS <= rec.keys() and rec["ticket_id"] == eid and _SAFE_ID_RX.fullmatch(eid) is not None and isinstance(rec["plan_slug"], str) and isinstance(pid, int) and not isinstance(pid, bool) and 0 < pid <= 2_147_483_647 and (mid_ok or host_ok) and (mid is None or mid_ok) and (host is None or host_ok) and isinstance(rec["enqueued_at_ns"], int) and not isinstance(rec["enqueued_at_ns"], bool) and _is_num(rec["enqueued_at_ns"]) and _is_num(rec["wait_expires_at"]) and ((rec["expires_at"] is None or _is_num(rec["expires_at"])) if rec["acquired_at"] is None else (_is_num(rec["acquired_at"]) and _is_num(rec["expires_at"])))):
            return res, rec, (mtime_ns, text)
    return _drop(res, f"{verb} malformed ticket {entry.name}", mutate)
def _evaluate(root: Path, path: Path, rec: dict[str, Any], now: float, mutate: bool, own_id: str | None, *, check_pids: bool = True) -> dict[str, Any] | None:
    tid = rec["ticket_id"]
    if check_pids and tid != own_id and (dead := _dead_reason(rec)):
        return _drop(path, f"{'reclaiming' if mutate else 'ignoring'} {dead} ticket {path.name} (pid={rec.get('pid')})", mutate)
    if rec["acquired_at"] is not None:
        mh, ea, ee = _eff_hold(rec, now, None if mutate else path)
        if ee <= now:
            return _drop(path, "", mutate)
        skewed = ea != float(rec["acquired_at"]) or ee != float(rec["expires_at"])
        rec.update(acquired_at=ea, expires_at=ee, max_hold_s=mh)
    else:
        if tid != own_id and (ew := min(float(rec["wait_expires_at"]), now + DEFAULT_MAX_HOLD_S)) <= now:
            return _drop(path, "", mutate)
        rec["wait_expires_at"], skewed = (ew := min(float(rec["wait_expires_at"]), now + DEFAULT_MAX_HOLD_S)), (tid != own_id and ew != float(rec["wait_expires_at"]))
    if mutate and skewed:
        _drop(path, f"clamping skewed ticket {path.name}", False)
        _write_ticket(root, tid, rec)
    return rec
def _scan(root: Path, now: float, *, mutate: bool, own_id: str | None = None, check_pids: bool = True) -> list[dict[str, Any]]: return sorted([ev for e in sorted(p for p in root.iterdir() if p.name.endswith(TICKET_SUFFIX)) if (ld := _read_ticket(root, e, mutate)) and (ev := _evaluate(root, ld[0], ld[1], now, mutate, own_id, check_pids=check_pids))], key=lambda r: (0 if r["acquired_at"] is not None else 1, r["enqueued_at_ns"], r["ticket_id"]))
def _reclaim_unchanged(root: Path, dead: list[tuple[Path, str, tuple[int, str], int]]) -> None:
    for path, reason, orig_fp, pid in dead:
        if not path.is_symlink() and (res := path.resolve()).is_relative_to(root) and res != root:
            with contextlib.suppress(FileNotFoundError, UnicodeDecodeError):
                if (res.stat().st_mtime_ns, res.read_text(encoding="utf-8")) == orig_fp:
                    _drop(res, f"reclaiming {reason} ticket {res.name} (pid={pid})", True)
def _step(root: Path, cfg: tuple[str, str, str | None, str | None, float, float, float], rec: dict[str, Any] | None, budget: _Budget, t0: float, cur_mid: int | str | None, own_ps: str | None) -> tuple[PublishSlot | None, dict[str, Any] | None, Path | None]:
    key, slug, own_ticket, ticket_id, wait_ttl, ttl_s, max_hold_s, was_new = (*cfg, rec is None)
    live = _scan(root, (now := _check_dl(key, budget.dl, budget.now_fn)), mutate=True, own_id=rec["ticket_id"] if rec else None, check_pids=False)
    next_ns = max(int(now * 1_000_000_000), max((r["enqueued_at_ns"] for r in live), default=0) + 1)
    if rec is None:
        if own_ticket and (o := next((r for r in live if r["ticket_id"] == own_ticket and r["acquired_at"] is not None), None)):
            return PublishSlot(key, root, o["ticket_id"], slug or o.get("plan_slug") or "", root / f"{o['ticket_id']}{TICKET_SUFFIX}", o["acquired_at"], o["expires_at"], 0.0, False, False, True, o["enqueued_at_ns"]), None, None
        if ticket_id is not None and any(r["ticket_id"] == ticket_id for r in live):
            raise ValueError(f"ticket_id already active: {ticket_id!r}")
        rec = {"ticket_id": ticket_id or f"{next_ns:020d}-{os.getpid()}-{uuid.uuid4().hex[:8]}", "plan_slug": slug, "host": socket.gethostname(), "machine_id": cur_mid, "pid": os.getpid(), "pid_start": own_ps, "enqueued_at_ns": next_ns, "wait_expires_at": now + wait_ttl, "acquired_at": None, "expires_at": None, "ttl_s": ttl_s, "max_hold_s": max_hold_s}
    rec["wait_expires_at"], rec["pid_start"], rec["machine_id"] = now + wait_ttl, rec.get("pid_start") or own_ps or _OWN_PID_STARTS.get(os.getpid()), rec.get("machine_id") or cur_mid
    if not any(r["ticket_id"] == rec["ticket_id"] for r in live):
        rec["enqueued_at_ns"], live = next_ns, sorted([*live, rec], key=lambda r: (0 if r["acquired_at"] is not None else 1, r["enqueued_at_ns"], r["ticket_id"]))
    if live[0]["ticket_id"] == rec["ticket_id"]:
        rec["acquired_at"], rec["expires_at"] = (now := _check_dl(key, budget.dl, budget.now_fn)), min(now + rec["ttl_s"], now + rec["max_hold_s"])
        return PublishSlot(key, root, rec["ticket_id"], slug, (p := _write_ticket(root, rec["ticket_id"], rec)), now, rec["expires_at"], 0.0 if was_new else max(0.0, now - t0), enqueued_at_ns=rec["enqueued_at_ns"]), rec, p
    return None, rec, _write_ticket(root, rec["ticket_id"], rec)
def _acquire_iter(qdir: Path, cfg: tuple[str, str, str | None, str | None, float, float, float], rec: dict[str, Any] | None, budget: _Budget, t0: float | None, own_ps: str | None) -> tuple[PublishSlot | None, dict[str, Any] | None, Path | None, float, str | None]:
    if (pt := budget.probe_t()) <= 0:
        budget.check()
    cur_mid, step, lcancel = _machine_id(timeout=min(5.0, pt)), min(0.05, budget.poll), lambda _tl: (budget.check(), False)[1]
    own_ps = _pid_start(os.getpid(), timeout=budget.probe_t()) if (own_ps is None or (rec is not None and rec.get("pid_start") is None)) else own_ps
    budget.check()
    with repo_lock(qdir, budget.dl, budget.now_fn, budget.sleep_fn, lcancel, step=step) as root:
        now, t0 = (n := _check_dl(budget.key, budget.dl, budget.now_fn)), (n if t0 is None else t0)
        to_probe = [(p, r, fp) for e in sorted(p for p in root.iterdir() if p.name.endswith(TICKET_SUFFIX)) if (ld := _read_ticket(root, e, True)) for p, r, fp in (ld,) if r["ticket_id"] != (rec["ticket_id"] if rec else None) and not _is_expired(r, now) and _same_machine(r, cur_mid)]
        if not to_probe:
            return (*_step(root, cfg, rec, budget, t0, cur_mid, own_ps), t0, own_ps)
    dead = [(p, reason, fp, r["pid"]) for p, r, fp in to_probe if (reason := _dead_reason(r, cur_mid=cur_mid, probe_timeout=budget.probe_t()))]
    budget.check()
    with repo_lock(qdir, budget.dl, budget.now_fn, budget.sleep_fn, lcancel, step=step) as root:
        _check_dl(budget.key, budget.dl, budget.now_fn)
        _reclaim_unchanged(root, dead)
        return (*_step(root, cfg, rec, budget, t0, cur_mid, own_ps), t0, own_ps)
def acquire_slot(repo: str | None = None, *, plan_slug: str = "", own_ticket: str | None = None, ticket_id: str | None = None, ttl_s: float = DEFAULT_TTL_S, max_hold_s: float = DEFAULT_MAX_HOLD_S, poll_s: float = DEFAULT_POLL_S, deadline: float | None = None, queue_dir: str | Path | None = None, now_fn: Callable[[], float] = time.time, sleep_fn: Callable[[float], Any] = time.sleep, cancel_fn: Callable[..., bool] | None = None) -> PublishSlot:
    if not publish_queue_enabled():
        return PublishSlot(canonical_repo_key(repo) if repo else "disabled", None, "disabled", plan_slug, None, float(now_fn()), None, 0.0, False, True)
    if not all(_is_num(v) and float(v) > 0 for v in (ttl_s, max_hold_s, poll_s)) or (deadline is not None and not _is_num(deadline)):
        raise ValueError("ttl_s, max_hold_s, and poll_s must be finite positive numbers")
    eff_max, wait_ttl, (key, qdir), t0, rec, own_path = min(float(max_hold_s), DEFAULT_MAX_HOLD_S), min(DEFAULT_MAX_HOLD_S, max(MIN_WAIT_HEARTBEAT_S, 3.0 * float(poll_s))), queue_dir_for(repo, queue_dir=queue_dir), None, None, None
    cfg, budget, own_ps = (key, plan_slug, own_ticket, ticket_id, wait_ttl, min(float(ttl_s), eff_max), eff_max), _Budget(key, deadline, (eff_poll := min(float(poll_s), wait_ttl / 3.0)), now_fn, sleep_fn, _bind_cancel(cancel_fn)), _OWN_PID_STARTS.get(os.getpid())
    try:
        while True:
            slot, rec, own_path, t0, own_ps = _acquire_iter(qdir, cfg, rec, budget, t0, own_ps)
            if slot is not None:
                return slot
            dt = min(eff_poll, deadline - now) if (now := _check_dl(key, deadline, now_fn)) is not None and deadline is not None else eff_poll
            if (dt := min(dt, max(0.0, budget.next_c - now)) if budget.cancel_fn is not None else dt) > 0:
                sleep_fn(dt)
    except BaseException:
        if own_path is not None:
            clean_dl = min(deadline, cap) if (cap := float(now_fn()) + min(eff_poll * 0.5, 0.1)) is not None and deadline is not None else cap
            _release_owned(qdir, own_path, rec["enqueued_at_ns"] if rec else None, clean_dl, now_fn, sleep_fn, min(0.02, eff_poll))
        raise
def release_slot(slot: PublishSlot) -> None:
    if slot.owns_ticket and slot.ticket_path and slot.queue_dir:
        _release_owned(slot.queue_dir, slot.ticket_path, slot.enqueued_at_ns, time.time() + 0.5)
        slot.owns_ticket = False
def renew_slot(slot: PublishSlot, *, now_fn: Callable[[], float] = time.time, sleep_fn: Callable[[float], Any] = time.sleep, deadline: float | None = None) -> bool:
    if deadline is not None and not _is_num(deadline):
        raise ValueError("deadline must be a finite number")
    if (expired := deadline is not None and float(now_fn()) >= deadline) or slot.disabled or slot.ticket_path is None or slot.queue_dir is None or (not slot.owns_ticket and not slot.passed_through):
        return slot.disabled and not expired
    with contextlib.suppress(PublishQueueTimeout), repo_lock(slot.queue_dir, deadline if deadline is not None else float(now_fn()) + 0.5, now_fn, sleep_fn):
        if (ld := _read_ticket(slot.queue_dir, slot.ticket_path, False)) is None or (now := float(now_fn())) >= (deadline if deadline is not None else math.inf) or ld[1]["ticket_id"] != slot.ticket_id or ld[1]["acquired_at"] is None or (slot.enqueued_at_ns is not None and ld[1]["enqueued_at_ns"] != slot.enqueued_at_ns):
            return False
        rec, (mh, ea, cur_exp) = ld[1], _eff_hold(ld[1], now)
        if cur_exp <= now or not slot.owns_ticket:
            return cur_exp > now
        if (new_exp := min(now + _clamp_pos(rec.get("ttl_s"), DEFAULT_TTL_S, mh), ea + mh)) <= now:
            return False
        rec["acquired_at"], rec["expires_at"] = slot.acquired_at, slot.expires_at = ea, new_exp
        _write_ticket(slot.queue_dir, slot.ticket_id, rec)
        return True
    return False
@contextlib.contextmanager
def publish_slot(repo: str | None = None, **kwargs: Any) -> Generator[PublishSlot]:
    slot = acquire_slot(repo, **kwargs)
    try:
        yield slot
    finally:
        release_slot(slot)
def active_head_ticket(repo: str | None = None, own_ticket: str | None = None, now_fn: Callable[[], float] = time.time, *, queue_dir: str | Path | None = None) -> dict[str, Any] | None:
    with contextlib.suppress(ValueError):
        if publish_queue_enabled() and (qdir := queue_dir_for(repo, queue_dir=queue_dir)[1]).is_dir() and not qdir.is_symlink():
            try:
                with repo_lock(qdir) as root:
                    live = _scan(root, float(now_fn()), mutate=True)
            except OSError:
                live = _scan(qdir.resolve(), float(now_fn()), mutate=False)
            if head := next((r for r in live if r["acquired_at"] is not None and r["ticket_id"] != own_ticket), None):
                return {**head, "plan": head.get("plan_slug") or "another plan", "reason": "publish-queue", "expires_at_iso": datetime.fromtimestamp(head["expires_at"], UTC).isoformat()}
    return None
