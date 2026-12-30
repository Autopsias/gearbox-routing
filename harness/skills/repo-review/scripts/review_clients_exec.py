#!/usr/bin/env python3
"""review_clients_exec.py — isolated read-only workspace and bounded subprocess runner.

Stdlib-only. Creates a private 0700 workspace outside target_root with a 0500
read-only input directory holding 0400 packet/schema files, runs child processes
with argument arrays (shell=False), bounded stdout/stderr capture, timeout and
cancellation enforcement, and guaranteed cleanup.
"""
from __future__ import annotations

import inspect
import json
import os
import shutil
import signal
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, IO, Mapping

import review_packet_fs as rpf

DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_MAX_OUTPUT_BYTES = 4 * 1024 * 1024
_READ_CHUNK_BYTES = 16_384
_POLL_INTERVAL_SECONDS = 0.02
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
_DIR_NOFOLLOW_FLAGS = _DIR_FLAGS | getattr(os, "O_NOFOLLOW", 0)


@dataclass(frozen=True)
class SubprocessOutcome:
    returncode: int | None
    stdout_bytes: bytes
    stderr_bytes: bytes
    stdout_truncated: bool
    stderr_truncated: bool
    timed_out: bool
    cancelled: bool
    duration_seconds: float
    spawn_error: str | None = None


class IsolatedClientWorkspace:
    """Private workspace outside target_root with a read-only input directory."""

    def __init__(self, target_root: Path | str, *, prefix: str = "rr-cli-") -> None:
        self._base = rpf.PrivateWorkspace(target_root, prefix=prefix)
        self.root: Path | None = None
        self.input_ro_dir: Path | None = None
        self.out_dir: Path | None = None
        self.packet_path: Path | None = None
        self.schema_path: Path | None = None
        self.cleaned: bool = False

    def prepare(self, packet_bytes: bytes, schema: Mapping[str, Any]) -> None:
        self.root = self._base.__enter__()
        input_dir = self.root / "input_ro"
        out_dir = self.root / "out"
        input_dir.mkdir(mode=0o700)
        out_dir.mkdir(mode=0o700)
        pkt_path = input_dir / "packet.json"
        sch_path = input_dir / "schema.json"
        pkt_path.write_bytes(packet_bytes)  # single-writer: fresh private workspace
        sch_path.write_text(  # single-writer: fresh private workspace
            json.dumps(schema, sort_keys=True, indent=2, ensure_ascii=True),
            encoding="utf-8",
        )
        os.chmod(pkt_path, 0o400)
        os.chmod(sch_path, 0o400)
        os.chmod(input_dir, 0o500)
        self.input_ro_dir = input_dir
        self.out_dir = out_dir
        self.packet_path = pkt_path
        self.schema_path = sch_path

    def cleanup(self) -> bool:
        target = self.root if self.root is not None else self._base.path
        if target is not None and target.exists():
            _make_dirs_writable(target)
            shutil.rmtree(target, ignore_errors=True)
        self._base.__exit__(None, None, None)
        self.cleaned = target is None or not target.exists()
        return self.cleaned


def _chmod_dirs_fd(dir_fd: int, my_uid: int) -> None:
    """Make only real owned directories 0o700 via pinned dir_fds; never chmod files or links."""
    try:
        st = os.fstat(dir_fd)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != my_uid:
            return
        os.fchmod(dir_fd, 0o700)
    except OSError:
        return
    fresh_fd = -1
    try:
        fresh_fd = os.open(".", _DIR_FLAGS, dir_fd=dir_fd)
        with os.scandir(fresh_fd) as it:
            names = [entry.name for entry in it]
    except OSError:
        return
    finally:
        if fresh_fd >= 0:
            os.close(fresh_fd)
    for name in names:
        try:
            lst = os.lstat(name, dir_fd=dir_fd)
        except OSError:
            continue
        if not stat.S_ISDIR(lst.st_mode):
            continue
        child_fd = -1
        try:
            child_fd = os.open(name, _DIR_NOFOLLOW_FLAGS, dir_fd=dir_fd)
            _chmod_dirs_fd(child_fd, my_uid)
        except OSError:
            continue
        finally:
            if child_fd >= 0:
                os.close(child_fd)


def _make_dirs_writable(root: Path) -> None:
    """Restore 0o700 on workspace directories only; POSIX unlink never needs file chmod."""
    root_fd = -1
    try:
        root_fd = os.open(str(root), _DIR_NOFOLLOW_FLAGS)
        _chmod_dirs_fd(root_fd, os.geteuid())
    except OSError:
        return
    finally:
        if root_fd >= 0:
            os.close(root_fd)


def _bounded_reader(
    stream: IO[bytes] | None,
    max_bytes: int,
    buf: bytearray,
    flag: list[bool],
) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            remaining = max_bytes - len(buf)
            if remaining > 0:
                buf.extend(chunk[:remaining])
            if len(chunk) > remaining:
                flag[0] = True
    except OSError:
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _write_stdin_async(stream: IO[bytes] | None, data: bytes) -> None:
    if stream is None:
        return
    try:
        if data:
            stream.write(data)
            stream.flush()
    except OSError:
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _pgid_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _terminate_process_group(proc: subprocess.Popen[bytes]) -> None:
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + 0.5
    if proc.poll() is None:
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
    while time.monotonic() < deadline and _pgid_alive(pgid):
        time.sleep(_POLL_INTERVAL_SECONDS)
    if proc.poll() is not None and not _pgid_alive(pgid):
        return
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    if proc.poll() is None:
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass
    kill_wait = time.monotonic() + 1.0
    while time.monotonic() < kill_wait and _pgid_alive(pgid):
        time.sleep(_POLL_INTERVAL_SECONDS)


def run_bounded_subprocess(
    argv: tuple[str, ...],
    *,
    cwd: str,
    env: Mapping[str, str],
    stdin_bytes: bytes,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    cancel_event: threading.Event | None = None,
) -> SubprocessOutcome:
    """Run argv with shell=False, bounded output capture, timeout, and cancellation."""
    if cancel_event is not None and cancel_event.is_set():
        return SubprocessOutcome(None, b"", b"", False, False, False, True, 0.0)
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            start_new_session=True,
        )
    except OSError as exc:
        return SubprocessOutcome(
            None, b"", b"", False, False, False, False,
            time.monotonic() - started, spawn_error=f"spawn_failed: {exc.strerror or type(exc).__name__}",
        )

    out_buf, err_buf = bytearray(), bytearray()
    out_trunc, err_trunc = [False], [False]
    t_in = threading.Thread(target=_write_stdin_async, args=(proc.stdin, stdin_bytes), daemon=True)
    t_out = threading.Thread(target=_bounded_reader, args=(proc.stdout, max_output_bytes, out_buf, out_trunc), daemon=True)
    t_err = threading.Thread(target=_bounded_reader, args=(proc.stderr, max_output_bytes, err_buf, err_trunc), daemon=True)
    t_in.start()
    t_out.start()
    t_err.start()

    timed_out = False
    cancelled = False
    leader_reaped = False
    deadline = started + max(0.05, float(timeout_seconds))
    while True:
        if not leader_reaped and proc.poll() is not None:
            try:
                proc.wait(timeout=0)
            except subprocess.TimeoutExpired:
                pass
            leader_reaped = True
        pipes_done = not t_out.is_alive() and not t_err.is_alive()
        if leader_reaped and pipes_done:
            break
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            _terminate_process_group(proc)
            break
        if time.monotonic() >= deadline:
            timed_out = True
            _terminate_process_group(proc)
            break
        time.sleep(_POLL_INTERVAL_SECONDS)

    if not timed_out and not cancelled and _pgid_alive(proc.pid):
        _terminate_process_group(proc)

    t_in.join(timeout=1.0)
    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)
    return SubprocessOutcome(
        returncode=proc.returncode,
        stdout_bytes=bytes(out_buf),
        stderr_bytes=bytes(err_buf),
        stdout_truncated=out_trunc[0],
        stderr_truncated=err_trunc[0],
        timed_out=timed_out,
        cancelled=cancelled,
        duration_seconds=round(time.monotonic() - started, 4),
    )


def _bind_cancel_signal(
    fn: Callable[..., Any],
    args: tuple[Any, ...],
    stop_event: threading.Event,
) -> tuple[tuple[Any, ...], dict[str, Any], bool]:
    """Pass stop_event to fn when its signature accepts cancel_event or an extra positional arg."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return args, {}, False
    params = sig.parameters
    cancel_param = params.get("cancel_event")
    if cancel_param is not None and cancel_param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    ):
        return args, {"cancel_event": stop_event}, True
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return args, {"cancel_event": stop_event}, True
    positional = sum(
        1
        for p in params.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        and p.default is inspect.Parameter.empty
    )
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params.values())
    if has_varargs or positional >= len(args) + 1:
        return (*args, stop_event), {}, True
    return args, {}, False


@dataclass(frozen=True)
class CallableOutcome:
    value: Any
    timed_out: bool
    cancelled: bool
    started: bool
    worker_stopped: bool
    duration_seconds: float
    error: str | None = None


def _stop_callable_worker(
    stop_event: threading.Event,
    worker: threading.Thread,
    *,
    accepts_signal: bool,
    on_cancel: Callable[[], None] | None,
    grace_seconds: float,
) -> tuple[bool, list[str]]:
    """Signal worker, run optional on_cancel within a shared deadline, and report survivors."""
    stop_event.set()
    grace = max(0.05, float(grace_seconds)) if (accepts_signal or on_cancel is not None) else 0.05
    deadline = time.monotonic() + grace
    cancel_thread: threading.Thread | None = None
    cancel_err: list[str | None] = [None]
    if on_cancel is not None:
        def _run_cancel() -> None:
            try:
                on_cancel()
            except Exception as exc:  # noqa: BLE001 — isolate user cancel hook failure
                cancel_err[0] = f"on_cancel_failed: {type(exc).__name__}"

        cancel_thread = threading.Thread(target=_run_cancel, daemon=True)
        cancel_thread.start()
    worker.join(timeout=max(0.0, deadline - time.monotonic()))
    if cancel_thread is not None:
        cancel_thread.join(timeout=max(0.0, deadline - time.monotonic()))
    issues: list[str] = []
    if worker.is_alive():
        issues.append("host_worker_still_running")
    if cancel_thread is not None and cancel_thread.is_alive():
        issues.append("on_cancel_still_running")
    if cancel_err[0] is not None:
        issues.append(cancel_err[0])
    all_stopped = not worker.is_alive() and (cancel_thread is None or not cancel_thread.is_alive())
    return all_stopped, issues


def run_bounded_callable(
    fn: Callable[..., Any],
    args: tuple[Any, ...],
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    on_cancel: Callable[[], None] | None = None,
    cancel_grace_seconds: float = 0.5,
) -> CallableOutcome:
    """Run a host callable with bounded timeout, bounded on_cancel, and stop verification."""
    if cancel_event is not None and cancel_event.is_set():
        return CallableOutcome(None, False, True, False, True, 0.0, "cancelled")
    started = time.monotonic()
    box: list[Any] = [None]
    err_box: list[str | None] = [None]
    done = threading.Event()
    stop_event = threading.Event()
    call_args, call_kwargs, accepts_signal = _bind_cancel_signal(fn, args, stop_event)

    def _target() -> None:
        try:
            box[0] = fn(*call_args, **call_kwargs)
        except Exception as exc:  # noqa: BLE001 — isolate arbitrary host handler errors
            err_box[0] = f"host_handler_error: {type(exc).__name__}: {exc}"
        finally:
            done.set()

    worker = threading.Thread(target=_target, daemon=True)
    worker.start()
    deadline = started + max(0.05, float(timeout_seconds))
    while not done.is_set():
        if cancel_event is not None and cancel_event.is_set():
            stopped, issues = _stop_callable_worker(
                stop_event, worker, accepts_signal=accepts_signal,
                on_cancel=on_cancel, grace_seconds=cancel_grace_seconds,
            )
            msg = "cancelled" + (f"; {'; '.join(issues)}" if issues else "")
            return CallableOutcome(None, False, True, True, stopped, round(time.monotonic() - started, 4), msg)
        if time.monotonic() >= deadline:
            stopped, issues = _stop_callable_worker(
                stop_event, worker, accepts_signal=accepts_signal,
                on_cancel=on_cancel, grace_seconds=cancel_grace_seconds,
            )
            base = f"timeout: exceeded {timeout_seconds}s"
            msg = base + (f"; {'; '.join(issues)}" if issues else "")
            return CallableOutcome(None, True, False, True, stopped, round(time.monotonic() - started, 4), msg)
        done.wait(timeout=_POLL_INTERVAL_SECONDS)
    worker.join(timeout=0.1)
    dur = round(time.monotonic() - started, 4)
    return CallableOutcome(box[0], False, False, True, not worker.is_alive(), dur, err_box[0])
