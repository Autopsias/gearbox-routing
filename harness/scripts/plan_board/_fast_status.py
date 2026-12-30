"""Minimal-import fast-path validator and reader for `plan-board status --json`."""

from __future__ import annotations

import fcntl
import json
import os
import sys
import time

TYPE_CHECKING = False
if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Any

STALE_LOCK_SECONDS = 3600
ABSENT_SENTINEL = "ABSENT"
FAST_SCHEMA_VERSION = 4
_GENERATED_AT_MARKER = b'\n  "generated_at": "'
_DAYS_IN_MONTH = (0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def fast_snap_path(cache_path: str | os.PathLike[str]) -> str:
    """Return `<cache>.fast.json` path string holding serialized `BoardSnapshot`."""
    return f"{os.path.expanduser(os.fspath(cache_path))}.fast.json"


def fast_meta_path(cache_path: str | os.PathLike[str]) -> str:
    """Return `<cache>.fast.meta.json` path string holding compact validation sigs."""
    return f"{os.path.expanduser(os.fspath(cache_path))}.fast.meta.json"


def fast_scheduled_path(cache_path: str | os.PathLike[str]) -> str:
    """Return `<cache>.fast.scheduled.json` path string holding raw scheduled JSON."""
    return f"{os.path.expanduser(os.fspath(cache_path))}.fast.scheduled.json"


def stat_token(path: str, *, include_size: bool) -> list[int] | str:
    """Return a compact stat signature list or `ABSENT_SENTINEL`."""
    try:
        st = os.stat(path)
    except OSError:
        return ABSENT_SENTINEL
    if include_size:
        return [st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size]
    return [st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns]


def _dir_stat_ok(st: os.stat_result, want: Any, def_dev: int) -> bool:
    if not isinstance(want, list):
        return False
    if len(want) == 2:
        return st.st_mtime_ns == want[1] and st.st_ctime_ns == want[1] and st.st_ino == want[0] and st.st_dev == def_dev
    return len(want) == 4 and st.st_mtime_ns == want[3] and st.st_ctime_ns == want[2] and st.st_ino == want[1] and st.st_dev == want[0]


def _file_stat_ok(st: os.stat_result, want: Any, def_dev: int) -> bool:
    if not isinstance(want, list):
        return False
    if len(want) == 3:
        return st.st_mtime_ns == want[1] and st.st_size == want[2] and st.st_ctime_ns == want[1] and st.st_ino == want[0] and st.st_dev == def_dev
    return len(want) == 5 and st.st_mtime_ns == want[3] and st.st_size == want[4] and st.st_ctime_ns == want[2] and st.st_ino == want[1] and st.st_dev == want[0]


def dir_sigs_match(packed: list[Any], def_dev: int) -> bool:
    """Verify every front-coded directory's `(dev, ino, ctime_ns, mtime_ns)` matches."""
    stat, cur = os.stat, ""
    for item in packed:
        if not isinstance(item, list) or len(item) != 3 or not isinstance(item[0], int) or not isinstance(item[1], str):
            return False
        cur = cur[: item[0]] + item[1]
        want = item[2]
        try:
            st = stat(cur)
        except OSError:
            if want != ABSENT_SENTINEL:
                return False
            continue
        if not _dir_stat_ok(st, want, def_dev):
            return False
    return True


def file_sigs_match(packed: list[Any], def_dev: int) -> bool:
    """Verify every front-coded file's `(dev, ino, ctime_ns, mtime_ns, size)` matches."""
    stat, cur = os.stat, ""
    for item in packed:
        if not isinstance(item, list) or len(item) != 3 or not isinstance(item[0], int) or not isinstance(item[1], str):
            return False
        cur = cur[: item[0]] + item[1]
        try:
            st = stat(cur)
        except OSError:
            return False
        if not _file_stat_ok(st, item[2], def_dev):
            return False
    return True


def same_host(info: Mapping[str, Any]) -> bool:
    """Return True if `.lock` metadata belongs to the local machine."""
    host = info.get("host")
    if not host or str(host).lower().split(".")[0] == os.uname().nodename.lower().split(".")[0]:
        return True
    mid = info.get("machine_id")
    if mid is None:
        return False
    import uuid

    return bool(mid == uuid.getnode())


def pid_alive(pid: Any) -> bool:
    """Return True if `pid` is a positive live OS process."""
    if isinstance(pid, bool) or not isinstance(pid, int):
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (ProcessLookupError, OSError, OverflowError):
        return False
    return True


def _parse_tz_offset(rest: str) -> int | None:
    if rest in ("", "Z", "z"):
        return 0
    if len(rest) == 6 and rest[0] in "+-" and rest[3] == ":" and rest[1:3].isdigit() and rest[4:6].isdigit():
        tz_h, tz_m = int(rest[1:3]), int(rest[4:6])
        if tz_h <= 23 and tz_m <= 59:
            return (1 if rest[0] == "+" else -1) * (tz_h * 3600 + tz_m * 60)
    return None


def _civil_days(y: int, m: int, d: int) -> int | None:
    if not (1 <= m <= 12):
        return None
    is_leap = y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
    max_d = 29 if (m == 2 and is_leap) else _DAYS_IN_MONTH[m]
    if not (1 <= d <= max_d):
        return None
    y_adj = y - (1 if m <= 2 else 0)
    era = y_adj // 400
    yoe = y_adj - era * 400
    doy = (153 * (m + (9 if m <= 2 else -3)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def _fast_iso_epoch(s: str) -> float | None:
    if not (len(s) >= 19 and s[4] == "-" and s[7] == "-" and s[10] in "T t" and s[13] == ":" and s[16] == ":"):
        return None
    if not (s[0:4].isdigit() and s[5:7].isdigit() and s[8:10].isdigit()):
        return None
    if not (s[11:13].isdigit() and s[14:16].isdigit() and s[17:19].isdigit()):
        return None
    hh, mm, ss = int(s[11:13]), int(s[14:16]), int(s[17:19])
    if not (hh <= 23 and mm <= 59 and ss <= 59):
        return None
    days = _civil_days(int(s[0:4]), int(s[5:7]), int(s[8:10]))
    if days is None:
        return None
    rest, frac = s[19:], 0.0
    if rest.startswith("."):
        idx = 1
        while idx < len(rest) and rest[idx].isdigit():
            idx += 1
        if idx == 1:
            return None
        frac, rest = float("0." + rest[1:idx]), rest[idx:]
    tz_sec = _parse_tz_offset(rest)
    if tz_sec is None:
        return None
    return days * 86400 + hh * 3600 + mm * 60 + ss - tz_sec + frac


def _iso_to_epoch(raw: str) -> float | None:
    fast = _fast_iso_epoch(raw)
    if fast is not None:
        return fast
    from datetime import datetime, timezone

    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def lock_holder_active(plan_dir: str, *, now_epoch: float | None = None) -> bool:
    """Return True if `<plan_dir>/.lock` has a valid, non-stale live holder."""
    try:
        with open(f"{plan_dir}/.lock", "rb") as fh:
            info = json.loads(fh.read())
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(info, dict):
        return False
    if not same_host(info):
        return True
    raw_started = info.get("started_at")
    age: float | None = None
    if isinstance(raw_started, str):
        ep = _iso_to_epoch(raw_started)
        if ep is not None:
            age = (time.time() if now_epoch is None else now_epoch) - ep
    if (age is not None and age > STALE_LOCK_SECONDS) or not pid_alive(info.get("pid")):
        return False
    return True


def lock_checks_match(lock_checks: list[Any], *, now_epoch: float | None = None) -> bool:
    """Verify every recorded `[plan_dir, expected_active]` lock state still holds."""
    for item in lock_checks:
        if not isinstance(item, list) or len(item) != 2:
            return False
        if lock_holder_active(str(item[0]), now_epoch=now_epoch) != bool(item[1]):
            return False
    return True


def _meta_header_matches(
    meta: Mapping[str, Any], cache_str: str, roots_key: list[str] | None, cfg_str: str,
) -> bool:
    if meta.get("schema_version") != FAST_SCHEMA_VERSION:
        return False
    if meta.get("roots_key") != roots_key or meta.get("config_path") != cfg_str:
        return False
    return (
        stat_token(cache_str, include_size=True) == meta.get("cache_file_sig")
        and stat_token(cfg_str, include_size=True) == meta.get("config_sig")
    )


def load_validated_fast_meta(
    cache_str: str, roots_key: list[str] | None, cfg_str: str, *, now_epoch: float | None = None,
) -> dict[str, Any] | None:
    """Read and validate `<cache>.fast.meta.json`, returning its dict or None."""
    try:
        with open(fast_meta_path(cache_str), "rb") as fh:
            meta = json.loads(fh.read())
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(meta, dict) or not _meta_header_matches(meta, cache_str, roots_key, cfg_str):
        return None
    def_dev = meta.get("default_dev")
    dir_sigs, file_sigs, lock_checks = meta.get("dir_sigs"), meta.get("file_sigs"), meta.get("lock_checks")
    if isinstance(def_dev, bool) or not isinstance(def_dev, int):
        return None
    if not (isinstance(dir_sigs, list) and isinstance(file_sigs, list) and isinstance(lock_checks, list)):
        return None
    if not dir_sigs_match(dir_sigs, def_dev) or not file_sigs_match(file_sigs, def_dev):
        return None
    return meta if lock_checks_match(lock_checks, now_epoch=now_epoch) else None


def _patch_generated_at_bytes(raw: bytes, ts_bytes: bytes) -> bytes | None:
    idx = raw.find(_GENERATED_AT_MARKER)
    if idx < 0:
        return None
    val_start = idx + len(_GENERATED_AT_MARKER)
    val_end = raw.find(b'"', val_start)
    if val_end < 0:
        return None
    return raw[:val_start] + ts_bytes + raw[val_end:]


def _read_scheduled_under_lock(
    cache_str: str, roots_key: list[str] | None, cfg_str: str, now_epoch: float | None, ts_bytes: bytes,
) -> bytes | None:
    meta = load_validated_fast_meta(cache_str, roots_key, cfg_str, now_epoch=now_epoch)
    if meta is None:
        return None
    sched_sig = meta.get("scheduled_sig")
    sched_path = fast_scheduled_path(cache_str)
    if not isinstance(sched_sig, list) or stat_token(sched_path, include_size=True) != sched_sig:
        return None
    try:
        with open(sched_path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    return _patch_generated_at_bytes(raw, ts_bytes)


def try_fast_scheduled_bytes(
    cache_path: str | os.PathLike[str], roots_key: list[str] | None, config_path: str | os.PathLike[str],
    *, now_epoch: float | None = None, ts_str: str | None = None, lock_held: bool = False,
) -> bytes | None:
    """Validate `.fast.meta.json` under lock and return patched `.fast.scheduled.json` bytes."""
    cache_str = os.path.expanduser(os.fspath(cache_path))
    if not os.path.isfile(fast_meta_path(cache_str)):
        return None
    cfg_str = os.path.expanduser(os.fspath(config_path))
    if ts_str is not None:
        ts_bytes = ts_str.encode("ascii")
    else:
        gmt = time.gmtime() if now_epoch is None else time.gmtime(now_epoch)
        ts_bytes = time.strftime("%Y-%m-%dT%H:%M:%SZ", gmt).encode("ascii")
    if lock_held:
        return _read_scheduled_under_lock(cache_str, roots_key, cfg_str, now_epoch, ts_bytes)
    io_cache = sys.modules.get("scripts.plan_board._io_cache")
    if io_cache is not None:
        with io_cache.cache_lock(cache_str):
            return _read_scheduled_under_lock(cache_str, roots_key, cfg_str, now_epoch, ts_bytes)
    lock_path = f"{cache_str}.lock"
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            return _read_scheduled_under_lock(cache_str, roots_key, cfg_str, now_epoch, ts_bytes)
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def atomic_write_bytes(dest_path: str, prefix: str, data: bytes) -> None:
    """Atomically write `data` to `dest_path` via a sibling temp file + `os.replace`."""
    import tempfile

    parent = os.path.dirname(dest_path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def save_fast_companion_files(
    cache_path: str | os.PathLike[str], roots_key: list[str] | None, config_path: str | os.PathLike[str],
    default_dev: int, packed_dirs: list[Any], packed_files: list[Any], lock_checks: list[Any],
    snapshot_dict: Mapping[str, Any], scheduled_json: str | None = None,
) -> None:
    """Atomically write `.fast.json`, `.fast.scheduled.json`, and `.fast.meta.json` last."""
    cache_str = os.path.expanduser(os.fspath(cache_path))
    cfg_str = os.path.expanduser(os.fspath(config_path))
    snap_path, sched_path = fast_snap_path(cache_str), fast_scheduled_path(cache_str)
    atomic_write_bytes(snap_path, ".fast-snap-", json.dumps(snapshot_dict, separators=(",", ":")).encode("utf-8"))
    sched_sig: list[int] | str | None
    if scheduled_json is not None:
        atomic_write_bytes(sched_path, ".fast-sched-", scheduled_json.encode("utf-8"))
        sched_sig = stat_token(sched_path, include_size=True)
    else:
        try:
            os.unlink(sched_path)
        except OSError:
            pass
        sched_sig = None
    meta = {
        "schema_version": FAST_SCHEMA_VERSION, "roots_key": roots_key, "config_path": cfg_str,
        "cache_file_sig": stat_token(cache_str, include_size=True),
        "config_sig": stat_token(cfg_str, include_size=True),
        "snap_sig": stat_token(snap_path, include_size=True), "scheduled_sig": sched_sig,
        "default_dev": default_dev, "dir_sigs": packed_dirs, "file_sigs": packed_files, "lock_checks": lock_checks,
    }
    atomic_write_bytes(fast_meta_path(cache_str), ".fast-meta-", json.dumps(meta, separators=(",", ":")).encode("utf-8"))


def remove_fast_companion_files(cache_path: str | os.PathLike[str]) -> None:
    """Remove all three companion fast-cache files (`meta`, `scheduled`, `json`)."""
    for path in (fast_meta_path(cache_path), fast_scheduled_path(cache_path), fast_snap_path(cache_path)):
        try:
            os.unlink(path)
        except OSError:
            pass


def _consume_kv_flag(tokens: Any, idx: int, flag: str) -> tuple[str | None, int]:
    tok = tokens[idx]
    prefix = f"{flag}="
    if tok.startswith(prefix):
        return tok[len(prefix) :], idx + 1
    if tok == flag and idx + 1 < len(tokens) and not tokens[idx + 1].startswith("-"):
        return tokens[idx + 1], idx + 2
    return None, idx


def parse_fast_status_args(tokens: Any) -> tuple[list[str] | None, str | None] | None:
    """Parse strict `status --json` CLI args (`--roots`, `--cache-path`), or return None."""
    seen_status, seen_json = False, False
    pre_roots: list[str] = []
    post_roots: list[str] = []
    cache_path: str | None = None
    idx, n = 0, len(tokens)
    while idx < n:
        tok = tokens[idx]
        if tok == "status" and not seen_status:
            seen_status, idx = True, idx + 1
            continue
        if tok == "--json" and seen_status:
            seen_json, idx = True, idx + 1
            continue
        r_val, next_idx = _consume_kv_flag(tokens, idx, "--roots")
        if next_idx > idx:
            (post_roots if seen_status else pre_roots).append(r_val or "")
            idx = next_idx
            continue
        c_val, next_idx = _consume_kv_flag(tokens, idx, "--cache-path")
        if next_idx > idx:
            cache_path, idx = c_val, next_idx
            continue
        return None
    if not (seen_status and seen_json):
        return None
    return (post_roots if post_roots else (pre_roots if pre_roots else None)), cache_path


def try_cli_fast_status(tokens: Any, default_cache_str: str, default_config_str: str) -> bool:
    """Write validated warm `status --json` directly to `sys.stdout` on hit."""
    parsed = parse_fast_status_args(tokens)
    if parsed is None:
        return False
    roots, raw_cache = parsed
    if raw_cache is not None:
        eff_cache_str = os.path.expanduser(raw_cache)
    else:
        coll_mod = sys.modules.get("scripts.plan_board.collect")
        eff_cache_str = os.fspath(coll_mod.DEFAULT_CACHE_PATH) if coll_mod is not None else default_cache_str
    disc_mod = sys.modules.get("scripts.plan_board.discover")
    eff_cfg_str = os.fspath(disc_mod.DEFAULT_CONFIG_PATH) if disc_mod is not None else default_config_str
    roots_key = [os.path.realpath(os.path.expanduser(r)) for r in roots] if roots is not None else None
    out_bytes = try_fast_scheduled_bytes(eff_cache_str, roots_key, eff_cfg_str)
    if out_bytes is None:
        return False
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        sys.stdout.flush()
        buf.write(out_bytes)
        buf.flush()
    else:
        sys.stdout.write(out_bytes.decode("utf-8"))
    return True
