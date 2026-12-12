#!/usr/bin/env python3
"""Process-tree termination and bounded subprocess runner for overnight.py."""
import contextlib
import os
import signal
import subprocess
import time


def _descendant_tree(root_pid: int) -> tuple[set[int], set[int]]:
    children: dict[int, list[int]] = {}
    pgids_by_pid: dict[int, int] = {}
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        out = subprocess.run(["ps", "-eo", "pid=,ppid=,pgid="], capture_output=True, text=True, errors="replace", timeout=5)
        for parts in (ln.split() for ln in (out.stdout.splitlines() if out.returncode == 0 else ())):
            if len(parts) == 3 and all(p.isdigit() for p in parts):
                pid, ppid, pgid = int(parts[0]), int(parts[1]), int(parts[2])
                children.setdefault(ppid, []).append(pid)
                pgids_by_pid[pid] = pgid
    pids, stack = {root_pid}, [root_pid]
    while stack:
        for ch in children.get(stack.pop(), ()):
            if ch not in pids:
                pids.add(ch)
                stack.append(ch)
    own = os.getpgrp()
    pgids = {pg for p in pids if (pg := pgids_by_pid.get(p)) is not None and pg != own}
    return pids, (pgids | {root_pid}) if root_pid != own else pgids


def _signal_tree(pids: set[int], pgids: set[int], sig: int) -> None:
    for fn, ids in ((os.killpg, pgids), (os.kill, pids)):
        for target in ids:
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                fn(target, sig)


def _alive_pids(pids: set[int]) -> list[int]:
    alive: list[int] = []
    for pid in pids:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        alive.append(pid)
    return alive


def _terminate_tree(proc: subprocess.Popen, grace_s: float = 2.0) -> None:
    pids, pgids = _descendant_tree(proc.pid)
    _signal_tree(pids, pgids, signal.SIGTERM)
    deadline = time.monotonic() + max(0.05, grace_s)
    while time.monotonic() < deadline:
        if proc.poll() is not None and not _alive_pids(pids - {proc.pid}):
            break
        time.sleep(0.05)
    for pid in _alive_pids(pids):
        ep, eg = _descendant_tree(pid)
        pids, pgids = pids | ep, pgids | eg
    _signal_tree(pids, pgids, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)


def _default_runner(argv: list[str], env: dict[str, str], timeout_s: int) -> tuple[int, str, str]:
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", env=env, start_new_session=True)
    except OSError as exc:
        return 127, "", f"cannot start {argv[0]}: {exc.strerror or exc}"
    try:
        stdout, stderr = proc.communicate(timeout=max(1, timeout_s))
        return proc.returncode, stdout, stderr
    except subprocess.TimeoutExpired:
        _terminate_tree(proc)
        for stream in (s for s in (proc.stdout, proc.stderr) if s is not None):
            with contextlib.suppress(OSError):
                stream.close()
        return 124, "", f"step timed out after {timeout_s}s"
