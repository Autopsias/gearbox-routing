#!/usr/bin/env python3
"""Shared cross-process budget ledger and private path validation for /council callers (S06).

Standard-library only. Validates path boundaries, ownership, and symlinks before any filesystem
mutation, enforces cumulative initial/follow-up/total caps, and stores only metadata/counters
(zero raw prompts or guest replies).
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from providers import SUPPORTED_GUESTS, CouncilError, CouncilInputError, PrivacyGateError  # noqa: E402
from room import resolve_private_state_root  # noqa: E402

BUDGET_SCHEMA = "council.budget.v1"
COUNCIL_BUDGET_TOKEN_ENV = "GEARBOX_COUNCIL_BUDGET_TOKEN"
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FINAL_EVENT_STATUSES: frozenset[str] = frozenset({"ok", "partial", "error", "unknown"})
_ALL_EVENT_STATUSES: frozenset[str] = _FINAL_EVENT_STATUSES | {"in_progress"}
_VALID_EVENT_OPS: frozenset[str] = frozenset({"ask", "one_shot", "follow"})


class CallerPolicyError(CouncilError):
    """Raised when a caller is unknown, unauthorized, or violates its trusted policy."""


class BudgetExceededError(CallerPolicyError):
    """Raised when a caller or nested request exceeds its approved call budget."""


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def brief_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _validate_filename(filename: str, label: str) -> str:
    if not filename or filename in (".", "..") or "/" in filename or os.sep in filename or "\x00" in filename:
        raise PrivacyGateError(f"invalid {label} file name")
    return filename


def _assert_outside_repo(path: Path, real_repo: Path) -> None:
    if path == real_repo or path.is_relative_to(real_repo) or real_repo.is_relative_to(path):
        raise PrivacyGateError("budget token file must stay strictly outside project root")


def _fd_real_path(dir_fd: int, fallback: Path) -> Path:
    if hasattr(fcntl, "F_GETPATH"):
        with contextlib.suppress(OSError):
            decoded = fcntl.fcntl(dir_fd, fcntl.F_GETPATH, b"\x00" * 1024).split(b"\x00", 1)[0].decode("utf-8", errors="surrogateescape")
            if decoded:
                return Path(decoded)
    with contextlib.suppress(OSError):
        return Path(os.readlink(f"/proc/self/fd/{dir_fd}"))
    return Path(os.path.realpath(str(fallback)))


def _check_dir_fd_private(dir_fd: int, label: Path) -> None:
    st = os.fstat(dir_fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_nlink == 0:
        raise PrivacyGateError(f"budget directory must be a live real directory: {label}")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise PrivacyGateError(f"budget directory must be owned by current user: {label}")
    if (st.st_mode & 0o077) != 0:
        raise PrivacyGateError(f"existing budget directory must have private 0700 permissions: {label}")


def _step_dir_fd(cur_fd: int, part: str, *, allow_root_os_link: bool, label: Path) -> int:
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        return os.open(part, dir_flags | getattr(os, "O_NOFOLLOW", 0), dir_fd=cur_fd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        st = None
        with contextlib.suppress(OSError):
            st = os.stat(part, dir_fd=cur_fd, follow_symlinks=False)
        if st is not None and stat.S_ISLNK(st.st_mode):
            if allow_root_os_link and st.st_uid == 0:
                return os.open(part, dir_flags, dir_fd=cur_fd)
            raise PrivacyGateError(f"refusing symlinked budget directory or ancestor: {label}") from exc
        raise PrivacyGateError(f"budget directory must be a real directory: {label}: {exc}") from exc


def _create_subdir_fd(cur_fd: int, part: str, *, real_repo: Path | None, label: Path) -> int:
    if hasattr(os, "getuid") and os.fstat(cur_fd).st_uid != os.getuid():
        raise PrivacyGateError(f"budget directory ancestor must be owned by current user: {label}")
    if real_repo is not None:
        _assert_outside_repo(_fd_real_path(cur_fd, label) / part, real_repo)
    created = False
    try:
        os.mkdir(part, 0o700, dir_fd=cur_fd)
        created = True
    except FileExistsError:
        pass
    except OSError as exc:
        raise PrivacyGateError(f"could not create budget directory {label}: {exc}") from exc
    nxt_fd = _step_dir_fd(cur_fd, part, allow_root_os_link=False, label=label)
    if created:
        os.fchmod(nxt_fd, 0o700)
    return nxt_fd


def _open_private_dir_fd(parent: Path, *, real_repo: Path | None = None, create: bool = False) -> tuple[int, Path]:
    if not parent.is_absolute() or ".." in parent.parts:
        raise PrivacyGateError("budget directory path must be absolute without '..' segments")
    if real_repo is not None:
        _assert_outside_repo(Path(os.path.realpath(str(parent))), real_repo)
    cur_fd = os.open("/", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
    parts = parent.parts[1:]
    try:
        for idx, part in enumerate(parts):
            try:
                nxt_fd = _step_dir_fd(cur_fd, part, allow_root_os_link=(idx == 0 and idx < len(parts) - 1), label=parent)
            except FileNotFoundError as exc:
                if not create:
                    raise PrivacyGateError(f"budget directory does not exist: {parent}") from exc
                nxt_fd = _create_subdir_fd(cur_fd, part, real_repo=real_repo, label=parent)
            os.close(cur_fd)
            cur_fd = nxt_fd
        _check_dir_fd_private(cur_fd, parent)
        real_parent = _fd_real_path(cur_fd, parent)
        if real_repo is not None:
            _assert_outside_repo(real_parent, real_repo)
        return cur_fd, real_parent
    except BaseException:
        os.close(cur_fd)
        raise


def _ensure_private_parent(parent: Path, real_repo: Path) -> Path:
    dir_fd, real_parent = _open_private_dir_fd(parent, real_repo=real_repo, create=True)
    os.close(dir_fd)
    return real_parent


def _is_explicit_budget_path(raw: str) -> bool:
    return any(ch in raw for ch in ("/", os.sep)) or raw.endswith(".json") or raw.startswith((".", "~"))


def _check_regular_owned_file(st: os.stat_result, label: str) -> None:
    if stat.S_ISLNK(st.st_mode):
        raise PrivacyGateError(f"refusing symlinked {label}")
    if not stat.S_ISREG(st.st_mode):
        raise PrivacyGateError(f"{label} must be a regular file")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise PrivacyGateError(f"{label} must be owned by current user")


def _validate_ledger_target(parent: Path, filename: str, real_repo: Path) -> Path:
    clean_name = _validate_filename(filename, "--budget-token")
    dir_fd, real_parent = _open_private_dir_fd(parent, real_repo=real_repo, create=True)
    try:
        with contextlib.suppress(FileNotFoundError):
            _check_regular_owned_file(os.stat(clean_name, dir_fd=dir_fd, follow_symlinks=False), "budget ledger file")
    finally:
        os.close(dir_fd)
    return real_parent / clean_name


def _parse_budget_token_raw(budget_token: str) -> tuple[bool, str | Path]:
    if not isinstance(budget_token, str) or not budget_token.strip() or "\x00" in budget_token:
        raise CouncilInputError("--budget-token must be a non-empty path or token ID")
    raw = budget_token.strip()
    if _is_explicit_budget_path(raw):
        cand = Path(os.path.expanduser(raw))
        if not cand.is_absolute():
            raise PrivacyGateError("--budget-token path must be absolute and outside the project root")
        if ".." in cand.parts:
            raise PrivacyGateError("--budget-token path must not contain '..' segments")
        if cand.is_symlink():
            raise PrivacyGateError("refusing symlinked --budget-token path")
        return True, cand
    if not _SAFE_TOKEN_RE.fullmatch(raw):
        raise CouncilInputError(f"invalid --budget-token identifier {raw!r}")
    return False, raw


def _candidate_budget_path_no_create(budget_token: str, real_repo: Path, state_root: Path | None) -> Path:
    is_explicit, parsed = _parse_budget_token_raw(budget_token)
    if is_explicit:
        assert isinstance(parsed, Path)
        if parsed.parent.is_symlink():
            raise PrivacyGateError("refusing symlinked --budget-token path")
        return Path(os.path.realpath(str(parsed.parent))) / parsed.name
    _, real_state = resolve_private_state_root(real_repo, state_root, create=False)
    return Path(os.path.realpath(str(real_state / "budgets"))) / f"{parsed}.json"


def resolve_budget_path(budget_token: str, repo_root: Path, state_root: Path | None = None) -> Path:
    """Resolve --budget-token (path or token ID) to a private 0700 path strictly outside repo_root."""
    is_explicit, parsed = _parse_budget_token_raw(budget_token)
    real_repo = Path(os.path.realpath(str(repo_root)))
    if is_explicit:
        assert isinstance(parsed, Path)
        return _validate_ledger_target(parsed.parent, parsed.name, real_repo)
    _, real_state = resolve_private_state_root(real_repo, state_root, create=True)
    return _validate_ledger_target(real_state / "budgets", f"{parsed}.json", real_repo)


def resolve_effective_budget_path(
    budget_token: str | None, repo_root: Path, state_root: Path | None = None,
    *, env: dict[str, str] | None = None, required: bool = False,
) -> Path | None:
    """Resolve explicit or inherited budget token; refuse missing required or conflicting tokens."""
    inherited = (os.environ if env is None else env).get(COUNCIL_BUDGET_TOKEN_ENV, "").strip() or None
    if inherited is not None:
        if "\x00" in inherited or not Path(inherited).is_absolute():
            raise CallerPolicyError(f"inherited {COUNCIL_BUDGET_TOKEN_ENV} must be an absolute budget ledger path")
        inherited_path = resolve_budget_path(inherited, repo_root, state_root=None)
        if budget_token is not None:
            explicit_path = _candidate_budget_path_no_create(budget_token, Path(os.path.realpath(str(repo_root))), state_root)
            if explicit_path != inherited_path:
                raise CallerPolicyError("nested caller cannot switch or override inherited budget token")
        return inherited_path
    if budget_token is not None:
        return resolve_budget_path(budget_token, repo_root, state_root=state_root)
    if required:
        raise CallerPolicyError(f"caller dispatch requires --budget-token or inherited {COUNCIL_BUDGET_TOKEN_ENV}")
    return None


@contextlib.contextmanager
def file_lock(budget_path: Path, *, repo_root: Path | None = None) -> Generator[int, None, None]:
    """Pin and validate budget_path.parent once as dir_fd, then lock <name>.lock inside that dir_fd."""
    filename = _validate_filename(budget_path.name, "budget ledger")
    lock_name = _validate_filename(f"{filename}.lock", "budget lock")
    real_repo = Path(os.path.realpath(str(repo_root))) if repo_root is not None else None
    dir_fd, _ = _open_private_dir_fd(budget_path.parent, real_repo=real_repo, create=False)
    lock_fd: int | None = None
    try:
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            lock_fd = os.open(lock_name, flags, 0o600, dir_fd=dir_fd)  # single-writer: exclusive lock file # path-contained: validated filename in O_NOFOLLOW dir_fd
        except OSError as exc:
            raise PrivacyGateError(f"refusing symlinked or unreadable budget lock {lock_name}: {exc}") from exc
        st = os.fstat(lock_fd)
        _check_regular_owned_file(st, f"budget lock {lock_name}")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            _check_dir_fd_private(dir_fd, budget_path.parent)
            if real_repo is not None:
                _assert_outside_repo(_fd_real_path(dir_fd, budget_path.parent), real_repo)
            try:
                cur_st = os.stat(lock_name, dir_fd=dir_fd, follow_symlinks=False)
            except OSError as exc:
                raise PrivacyGateError(f"budget lock unavailable during acquisition: {lock_name}: {exc}") from exc
            if (cur_st.st_dev, cur_st.st_ino) != (st.st_dev, st.st_ino):
                raise PrivacyGateError(f"budget lock replaced during acquisition: {lock_name}")
            yield dir_fd
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        os.close(dir_fd)


_REQUIRED_NONNEG_INTS: tuple[str, ...] = (
    "effective_max_total_calls", "effective_max_followups", "effective_max_initial_guests",
    "effective_max_initial_calls", "calls_attempted", "initial_calls_attempted",
    "calls_succeeded", "calls_failed", "followups_attempted",
)


def _validate_single_event(ev: Any, idx: int, seen_seqs: set[int], name: str) -> tuple[str, int, int, int]:
    if not isinstance(ev, dict):
        raise CallerPolicyError(f"invalid event #{idx} in budget ledger {name}")
    seq, op, attempts = ev.get("seq"), ev.get("operation"), ev.get("attempts")
    ev_succ, ev_fail, status = ev.get("succeeded"), ev.get("failed"), ev.get("status")
    if not _is_strict_int(seq) or seq < 1 or seq in seen_seqs:
        raise CallerPolicyError(f"invalid or duplicate event seq in budget ledger {name}")
    if not isinstance(op, str) or op not in _VALID_EVENT_OPS:
        raise CallerPolicyError(f"invalid or missing event operation for seq={seq} in budget ledger {name}")
    if not _is_strict_int(attempts) or attempts < 1:
        raise CallerPolicyError(f"invalid event attempts for seq={seq} in budget ledger {name}")
    if not _is_strict_int(ev_succ) or ev_succ < 0 or not _is_strict_int(ev_fail) or ev_fail < 0:
        raise CallerPolicyError(f"invalid event outcome counts for seq={seq} in budget ledger {name}")
    if not isinstance(status, str) or status not in _ALL_EVENT_STATUSES:
        raise CallerPolicyError(f"invalid event status for seq={seq} in budget ledger {name}")
    if status == "in_progress" and (ev_succ != 0 or ev_fail != 0):
        raise CallerPolicyError(f"in_progress event seq={seq} has non-zero outcomes in {name}")
    if status != "in_progress" and ev_succ + ev_fail != attempts:
        raise CallerPolicyError(f"finalized event seq={seq} counts do not match attempts in {name}")
    seen_seqs.add(seq)
    return op, attempts, ev_succ, ev_fail


def _validate_ledger_events(events: Any, data: dict[str, Any], name: str) -> None:
    if not isinstance(events, list):
        raise CallerPolicyError(f"invalid events list in budget ledger {name}")
    seen_seqs: set[int] = set()
    s_init = s_follow = s_att = s_succ = s_fail = 0
    for idx, ev in enumerate(events):
        op, att, succ, fail = _validate_single_event(ev, idx, seen_seqs, name)
        s_att, s_succ, s_fail = s_att + att, s_succ + succ, s_fail + fail
        s_init, s_follow = (s_init, s_follow + att) if op == "follow" else (s_init + att, s_follow)
    expected = (data["initial_calls_attempted"], data["followups_attempted"], data["calls_attempted"], data["calls_succeeded"], data["calls_failed"])
    if (s_init, s_follow, s_att, s_succ, s_fail) != expected:
        raise CallerPolicyError(f"event history totals disagree with ledger counters in {name}")


def _validate_ledger_schema(data: Any, name: str) -> dict[str, Any]:
    if not isinstance(data, dict) or data.get("schema") != BUDGET_SCHEMA:
        raise CallerPolicyError(f"invalid budget ledger schema in {name}")
    for key in ("token", "root_caller"):
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            raise CallerPolicyError(f"invalid or missing {key!r} in budget ledger {name}")
    for key in _REQUIRED_NONNEG_INTS:
        val = data.get(key)
        if not _is_strict_int(val) or val < 0:
            raise CallerPolicyError(f"invalid or missing integer counter {key!r} in budget ledger {name}")
    if data["effective_max_total_calls"] < 1 or data["effective_max_initial_guests"] < 1:
        raise CallerPolicyError(f"invalid budget caps in {name}")
    if data["effective_max_initial_calls"] > data["effective_max_total_calls"]:
        raise CallerPolicyError(f"inconsistent initial call cap in budget ledger {name}")
    if data["effective_max_followups"] > data["effective_max_total_calls"]:
        raise CallerPolicyError(f"inconsistent follow-up cap in budget ledger {name}")
    if data["initial_calls_attempted"] + data["followups_attempted"] != data["calls_attempted"]:
        raise CallerPolicyError(f"inconsistent attempt counters in budget ledger {name}")
    if data["calls_succeeded"] + data["calls_failed"] > data["calls_attempted"]:
        raise CallerPolicyError(f"inconsistent outcome counters in budget ledger {name}")
    cap = data.get("effective_max_initial_inquiries")
    if cap is not None and (not _is_strict_int(cap) or cap < 1):
        raise CallerPolicyError(f"invalid effective_max_initial_inquiries in budget ledger {name}")
    _validate_ledger_events(data.get("events"), data, name)
    return data


def _read_budget_locked(dir_fd: int, filename: str) -> dict[str, Any] | None:
    name = _validate_filename(filename, "budget ledger")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PrivacyGateError(f"refusing unreadable or symlinked budget ledger {name}: {exc}") from exc
    with os.fdopen(fd, "rb") as fh:
        _check_regular_owned_file(os.fstat(fh.fileno()), f"budget ledger {name}")
        raw = fh.read()
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise CallerPolicyError(f"corrupt or unreadable budget ledger {name}: {exc}") from exc
    return _validate_ledger_schema(data, name)


def _write_budget_atomic_locked(dir_fd: int, filename: str, ledger: dict[str, Any]) -> None:
    name = _validate_filename(filename, "budget ledger")
    tmp_name = _validate_filename(f".{name}.{secrets.token_hex(6)}.tmp", "budget temp")
    with contextlib.suppress(FileNotFoundError):
        _check_regular_owned_file(os.stat(name, dir_fd=dir_fd, follow_symlinks=False), f"budget ledger {name}")
    payload = (json.dumps(ledger, indent=2, sort_keys=True) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(tmp_name, flags, 0o600, dir_fd=dir_fd)  # single-writer: exclusive file_lock # path-contained: validated temp name in O_NOFOLLOW dir_fd
    try:
        view, written = memoryview(payload), 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError("short write writing budget ledger")
            written += n
        os.fchmod(fd, 0o600)
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp_name, dir_fd=dir_fd)
        raise
    os.close(fd)
    os.replace(tmp_name, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)  # single-writer: caller holds exclusive file_lock
    with contextlib.suppress(OSError):
        os.fsync(dir_fd)


def _budget_view(ledger: dict[str, Any]) -> dict[str, Any]:
    return {k: ledger[k] for k in ("token", "calls_attempted", "calls_succeeded", "calls_failed", "effective_max_total_calls", "initial_calls_attempted", "effective_max_initial_calls", "followups_attempted", "effective_max_followups")}


def _new_ledger(budget_path: Path, policy: Any) -> dict[str, Any]:
    return {
        "schema": BUDGET_SCHEMA, "token": budget_path.stem, "root_caller": policy.caller_id,
        "effective_max_total_calls": policy.max_total_calls, "effective_max_followups": policy.max_followups,
        "effective_max_initial_guests": policy.max_initial_guests, "effective_max_initial_calls": policy.max_total_calls - policy.max_followups,
        "calls_attempted": 0, "initial_calls_attempted": 0, "calls_succeeded": 0, "calls_failed": 0, "followups_attempted": 0, "events": [],
    }


def _check_initial_inquiry_cap(ledger: dict[str, Any], policy: Any, operation: str, token_name: str) -> int | None:
    caps = [c for c in (ledger.get("effective_max_initial_inquiries"), getattr(policy, "max_initial_inquiries", None)) if c is not None]
    eff_cap = min(caps) if caps else None
    if eff_cap is not None and operation in ("ask", "one_shot") and sum(1 for ev in ledger["events"] if ev.get("operation") in ("ask", "one_shot")) >= eff_cap:
        raise BudgetExceededError(f"initial inquiry limit ({eff_cap}) exceeded for shared budget {token_name!r}")
    return eff_cap


def reserve_budget(budget_path: Path, policy: Any, *, operation: str, guests: list[str], brief_sha256: str, repo_root: Path | None = None) -> tuple[int, dict[str, Any]]:
    """Atomically validate and reserve call attempts before any provider subprocess runs."""
    if operation not in ("ask", "one_shot", "follow"):
        raise CouncilInputError(f"unsupported budget operation {operation!r}")
    requested = len(guests)
    if requested <= 0:
        raise CouncilInputError("cannot reserve zero provider calls")
    bad_guests = [g for g in guests if not isinstance(g, str) or g not in SUPPORTED_GUESTS]
    if bad_guests:
        raise CouncilInputError(f"unknown guest(s) in budget reservation: {bad_guests!r}")
    with file_lock(budget_path, repo_root=repo_root) as dir_fd:
        ledger = _read_budget_locked(dir_fd, budget_path.name) or _new_ledger(budget_path, policy)
        eff_total = min(ledger["effective_max_total_calls"], policy.max_total_calls)
        eff_follow = min(ledger["effective_max_followups"], policy.max_followups)
        eff_init = min(ledger["effective_max_initial_guests"], policy.max_initial_guests)
        eff_init_total = min(ledger["effective_max_initial_calls"], policy.max_total_calls - policy.max_followups, eff_total - eff_follow)
        init_attempted, followups_attempted = ledger["initial_calls_attempted"], ledger["followups_attempted"]
        eff_inquiries = _check_initial_inquiry_cap(ledger, policy, operation, budget_path.stem)
        if operation in ("ask", "one_shot") and (requested > eff_init or init_attempted + requested > eff_init_total):
            raise BudgetExceededError(f"caller {policy.caller_id!r} initial call limit exceeded ({init_attempted} + {requested} > {eff_init_total}, per-call max {eff_init})")
        if operation == "follow" and followups_attempted + requested > eff_follow:
            raise BudgetExceededError(f"follow-up limit ({eff_follow}) exceeded for shared budget {budget_path.stem!r}: {followups_attempted} attempted + {requested} requested")
        if ledger["calls_attempted"] + requested > eff_total:
            raise BudgetExceededError(f"shared call budget ({eff_total}) exceeded: {ledger['calls_attempted']} attempted + {requested} requested")
        ledger["effective_max_total_calls"], ledger["effective_max_followups"] = eff_total, eff_follow
        ledger["effective_max_initial_guests"], ledger["effective_max_initial_calls"] = eff_init, eff_init_total
        if eff_inquiries is not None:
            ledger["effective_max_initial_inquiries"] = eff_inquiries
        ledger["calls_attempted"] = ledger["calls_attempted"] + requested
        if operation in ("ask", "one_shot"):
            ledger["initial_calls_attempted"] = init_attempted + requested
        if operation == "follow":
            ledger["followups_attempted"] = followups_attempted + requested
        seq = max((ev["seq"] for ev in ledger["events"]), default=0) + 1
        ledger["events"].append({
            "seq": seq, "timestamp": _utc_now(), "caller": policy.caller_id, "operation": operation,
            "guests_requested": list(guests), "attempts": requested, "succeeded": 0, "failed": 0,
            "status": "in_progress", "brief_sha256": brief_sha256,
        })
        _write_budget_atomic_locked(dir_fd, budget_path.name, ledger)
        return seq, _budget_view(ledger)


def finalize_budget(budget_path: Path, seq: int, *, succeeded: int, failed: int, status: str, repo_root: Path | None = None) -> dict[str, Any]:
    """Record final attempt outcomes once per active reservation without refunding attempts."""
    if not _is_strict_int(seq) or seq < 1:
        raise CouncilInputError(f"invalid budget reservation seq: {seq!r}")
    if not _is_strict_int(succeeded) or succeeded < 0 or not _is_strict_int(failed) or failed < 0:
        raise CouncilInputError(f"invalid finalize counts: succeeded={succeeded!r}, failed={failed!r}")
    if not isinstance(status, str) or status not in _FINAL_EVENT_STATUSES:
        raise CouncilInputError(f"invalid final budget status {status!r}")
    with file_lock(budget_path, repo_root=repo_root) as dir_fd:
        ledger = _read_budget_locked(dir_fd, budget_path.name)
        if ledger is None:
            raise CallerPolicyError(f"budget ledger vanished before finalize: {budget_path.name}")
        target_ev = next((ev for ev in ledger["events"] if ev.get("seq") == seq), None)
        if target_ev is None:
            raise CallerPolicyError(f"unknown budget reservation seq={seq} in {budget_path.name}")
        if target_ev.get("status") != "in_progress":
            raise CallerPolicyError(f"budget reservation seq={seq} already finalized with status {target_ev.get('status')!r}")
        reserved_attempts = target_ev.get("attempts")
        if not _is_strict_int(reserved_attempts) or succeeded + failed != reserved_attempts:
            raise CallerPolicyError(f"finalize counts ({succeeded}+{failed}) do not match reserved attempts ({reserved_attempts}) for seq={seq}")
        new_succ = ledger["calls_succeeded"] + succeeded
        new_fail = ledger["calls_failed"] + failed
        if new_succ + new_fail > ledger["calls_attempted"]:
            raise CallerPolicyError(f"finalize counts exceed total attempted calls in {budget_path.name}")
        target_ev["succeeded"], target_ev["failed"], target_ev["status"] = succeeded, failed, status
        ledger["calls_succeeded"], ledger["calls_failed"] = new_succ, new_fail
        _validate_ledger_schema(ledger, budget_path.name)
        _write_budget_atomic_locked(dir_fd, budget_path.name, ledger)
        return _budget_view(ledger)
