#!/usr/bin/env python3
"""Bounded subprocess execution and process-group cleanup for /council."""
from __future__ import annotations

import contextlib
import os
import signal
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

MAX_TIMEOUT_S = 300
MIN_MAX_OUTPUT_BYTES = 4096
DEFAULT_MAX_OUTPUT_BYTES = 2 * 1024 * 1024
KILL_GRACE_S = 2.0


class ProviderProtocolError(RuntimeError):
    """Raised when client output is empty, malformed, incomplete, or tampered."""


class _ByteBudget:
    """Thread-safe shared byte cap across stdout and stderr."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._used = 0
        self._lock = threading.Lock()
        self.overflow = threading.Event()

    def consume(self, count: int) -> bool:
        with self._lock:
            self._used += count
            if self._used > self.limit:
                self.overflow.set()
                return False
            return True


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _kill_process_group(pgid: int, proc: subprocess.Popen[bytes] | None = None) -> None:
    """Terminate the entire process group (never our own) and escalate until no descendants survive."""
    try:
        own_pgid = os.getpgid(0)
    except OSError:
        own_pgid = -1
    if pgid <= 0 or pgid == own_pgid:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        return
    for sig, grace in ((signal.SIGTERM, KILL_GRACE_S), (signal.SIGKILL, 1.0)):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return
        except OSError:
            pass
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if proc is not None:
                proc.poll()
            if not _group_alive(pgid):
                return
            time.sleep(0.05)


def _read_bounded_stream(stream: Any, budget: _ByteBudget, chunks: list[bytes], on_overflow: Any) -> None:
    try:
        while data := stream.read(4096):
            if not budget.consume(len(data)):
                on_overflow()
                break
            chunks.append(data)
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _write_stdin(stream: Any, payload: bytes, errors: list[str]) -> None:
    try:
        view, written = memoryview(payload), 0
        while written < len(view):
            count = stream.write(view[written:])
            if count is None or count <= 0:
                errors.append("short write to client stdin")
                break
            written += count
        if not errors:
            stream.flush()
    except (BrokenPipeError, OSError) as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _decode_result(
    returncode: int, out_chunks: list[bytes], err_chunks: list[bytes], stdin_errors: list[str],
) -> tuple[int, str, str]:
    stderr_text = b"".join(err_chunks).decode("utf-8", errors="replace")
    raw_out = b"".join(out_chunks)
    if returncode != 0:
        return returncode, raw_out.decode("utf-8", errors="replace"), stderr_text
    if stdin_errors:
        raise ProviderProtocolError(f"incomplete stdin delivery: {stdin_errors[0]}")
    try:
        return 0, raw_out.decode("utf-8"), stderr_text
    except UnicodeDecodeError as exc:
        raise ProviderProtocolError("client stdout is not valid UTF-8") from exc


def _build_isolated_env(safe_tmp_dir: Path | None, extra_env: dict[str, str] | None) -> dict[str, str]:
    env = dict(os.environ)
    if env.get("TERM", "dumb") == "dumb":
        env["TERM"] = "xterm-256color"
    if safe_tmp_dir is not None:
        tmp_str = str(safe_tmp_dir)
        env["TMPDIR"] = tmp_str
        env["TEMP"] = tmp_str
        env["TMP"] = tmp_str
    env["GEARBOX_COUNCIL_ACTIVE"] = "1"
    if extra_env:
        env.update(extra_env)
    return env


def run_isolated_process(
    cmd: list[str],
    *,
    stdin_text: str,
    cwd: Path,
    timeout_s: int,
    max_output_bytes: int,
    safe_tmp_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Run one client in its own process group with time, combined output, and descendant cleanup."""
    bounded_timeout = max(1, min(timeout_s, MAX_TIMEOUT_S))
    bounded_output = max(MIN_MAX_OUTPUT_BYTES, max_output_bytes)
    env = _build_isolated_env(safe_tmp_dir, extra_env)
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(cwd), env=env, start_new_session=True,
    )
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        pgid = proc.pid

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    stdin_errors: list[str] = []
    budget, kill_once = _ByteBudget(bounded_output), threading.Lock()

    def _abort_group() -> None:
        with kill_once:
            _kill_process_group(pgid, proc)

    threads = [
        threading.Thread(name="stdin", target=_write_stdin, args=(proc.stdin, stdin_text.encode("utf-8"), stdin_errors), daemon=True),
        threading.Thread(name="stdout", target=_read_bounded_stream, args=(proc.stdout, budget, out_chunks, _abort_group), daemon=True),
        threading.Thread(name="stderr", target=_read_bounded_stream, args=(proc.stderr, budget, err_chunks, _abort_group), daemon=True),
    ]
    for t in threads:
        t.start()
    timed_out = False
    try:
        proc.wait(timeout=bounded_timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _abort_group()
    finally:
        _abort_group()
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass
        for t in threads:
            t.join(timeout=2.0)

    if timed_out:
        raise TimeoutError(f"client exceeded timeout of {bounded_timeout}s")
    if budget.overflow.is_set():
        raise ProviderProtocolError(f"client output exceeded limit of {bounded_output} bytes")
    unfinished = [t.name for t in threads if t.is_alive()]
    if unfinished:
        raise ProviderProtocolError(f"client I/O streams did not finish draining: {', '.join(unfinished)}")
    return _decode_result(proc.returncode, out_chunks, err_chunks, stdin_errors)


def _normalize_forbidden_roots(roots: tuple[Path, ...]) -> tuple[Path, ...]:
    return tuple(Path(os.path.realpath(str(r))) for r in roots)


def _path_overlaps_roots(candidate: Path, real_roots: tuple[Path, ...]) -> bool:
    """Return True if candidate equals, sits inside, or encloses any forbidden root."""
    real_cand = Path(os.path.realpath(str(candidate)))
    return any(
        real_cand == root or real_cand.is_relative_to(root) or root.is_relative_to(real_cand)
        for root in real_roots
    )


def _is_inside_or_equal_roots(candidate: Path, real_roots: tuple[Path, ...]) -> bool:
    """Return True if a candidate temp parent equals or sits inside any forbidden root."""
    real_cand = Path(os.path.realpath(str(candidate)))
    return any(real_cand == root or real_cand.is_relative_to(root) for root in real_roots)


def _candidate_temp_roots(preferred_roots: tuple[Path, ...]) -> list[str]:
    """Collect candidate temp roots purely in memory without probing or writing the filesystem."""
    candidates: list[str] = [os.fsdecode(r) for r in preferred_roots]
    for env_key in ("TMPDIR", "TEMP", "TMP"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.append(val)
    cached = tempfile.tempdir
    if isinstance(cached, (str, bytes, os.PathLike)):
        val = os.fsdecode(cached).strip()
        if val:
            candidates.append(val)
    with contextlib.suppress(AttributeError, ValueError, OSError):
        darwin_tmp = os.confstr("CS_DARWIN_USER_TEMP_DIR")
        if isinstance(darwin_tmp, str) and darwin_tmp.strip():
            candidates.append(darwin_tmp.strip())
    candidates.extend(["/tmp", "/var/tmp", "/usr/tmp"])
    return candidates


def resolve_safe_temp_root(
    forbidden_roots: tuple[Path, ...] = (),
    *,
    preferred_roots: tuple[Path, ...] = (),
    error_cls: type[Exception] = ValueError,
) -> Path:
    """Resolve a writable temporary parent root guaranteed outside every forbidden project root."""
    real_roots = _normalize_forbidden_roots(forbidden_roots)
    seen: set[Path] = set()
    for raw in _candidate_temp_roots(preferred_roots):
        try:
            real_cand = Path(os.path.realpath(raw))
        except OSError:
            continue
        if real_cand in seen:
            continue
        seen.add(real_cand)
        if _is_inside_or_equal_roots(real_cand, real_roots):
            continue
        if not real_cand.is_dir() or not os.access(real_cand, os.W_OK | os.X_OK):
            continue
        return real_cand
    raise error_cls("could not resolve a writable temporary root strictly outside project root")


@contextlib.contextmanager
def private_temp_dir(
    prefix: str,
    *,
    forbidden_roots: tuple[Path, ...] = (),
    preferred_roots: tuple[Path, ...] = (),
    error_cls: type[Exception] = ValueError,
) -> Generator[Path, None, None]:
    """Create a 0700 temporary directory strictly outside every forbidden project root."""
    real_roots = _normalize_forbidden_roots(forbidden_roots)
    base = resolve_safe_temp_root(real_roots, preferred_roots=preferred_roots, error_cls=error_cls)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=str(base)) as raw_dir:
        os.chmod(raw_dir, 0o700)
        real_dir = Path(os.path.realpath(raw_dir))
        if _path_overlaps_roots(real_dir, real_roots):
            raise error_cls("temporary directory overlaps project root")
        yield real_dir


def validate_empty_guest_dir(
    guest_dir: Path,
    *,
    repo_root: Path | None = None,
    extra_repo_roots: tuple[Path, ...] = (),
    error_cls: type[Exception] = ValueError,
) -> Path:
    """Verify a persistent guest workspace is real, owner-only, empty, and outside repo_root."""
    if not isinstance(guest_dir, Path):
        raise error_cls("guest_dir must be a Path")
    try:
        st = os.lstat(guest_dir)
    except OSError as exc:
        raise error_cls(f"guest_dir does not exist or is inaccessible: {guest_dir}") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise error_cls(f"guest_dir must be a non-symlink directory: {guest_dir}")
    if (st.st_mode & 0o077) != 0:
        raise error_cls(f"guest_dir has overly permissive mode {stat.S_IMODE(st.st_mode):o}; expected 0700")
    real_dir = Path(os.path.realpath(str(guest_dir)))
    roots = tuple(([repo_root] if repo_root is not None else []) + list(extra_repo_roots))
    if _path_overlaps_roots(real_dir, _normalize_forbidden_roots(roots)):
        raise error_cls("guest_dir must be strictly outside project root")
    try:
        first_entry = next(real_dir.iterdir(), None)
    except OSError as exc:
        raise error_cls(f"guest_dir could not be inspected: {guest_dir}") from exc
    if first_entry is not None:
        raise error_cls(f"guest_dir must be empty to preserve empty_cwd isolation: {guest_dir}")
    return real_dir
