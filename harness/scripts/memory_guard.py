#!/usr/bin/env python3
"""memory-guard — stop the largest command-line job before macOS freezes.

WHY. On 2026-10-18 ten parallel search processes (4.1-6.8 GB each)
filled a 24 GB Mac. macOS's own killer (Jetsam) ran 12 times in 20 minutes but
only ever stopped small system daemons, never the jobs, and the Mac needed a
forced reset. The same pattern is in the reports for 12 and 13 October. govrun
caps test workers and brain now caps its own model work, but the next heavy
tool will be one nobody has wrapped yet. This is the net under all of them.

WHAT. Every POLL_SECONDS it reads the kernel's pressure state through
sysctlbyname (no fork: under swap thrash, starting a process is the slow part).
After STRIKES consecutive critical readings it stops ONE process: the largest
memory footprint among this user's command-line jobs (CANDIDATES), never an app
under PROTECTED_PREFIXES. SIGTERM, then SIGKILL after GRACE_SECONDS. It writes
one JSON line to LOG. COOLDOWN_SECONDS passes before it
may stop another, so memory has time to come back.

The owner approved stopping a job to save the machine (option B).
A lost job is the price; a frozen Mac loses every job and every session.

DISK. Swap lives on the data volume, so a full disk also takes away the room
memory pressure needs; it had 15 GiB free of 926. Every
DISK_EVERY_SECONDS the loop reads free space (statvfs, no fork) and, below
DISK_FLOOR_GB, writes one LOG line and shows a Mac notification, at most once per
DISK_COOLDOWN_SECONDS (hourly below DISK_CRITICAL_GB). It never deletes anything.
The disk warning is the ONE desktop notification left: #668 removed them all, and on
2026-12-22 the disk went from 122 GB to 2 GB free with no sign (owner decision B1).

    memory_guard.py            # the loop launchd runs
    memory_guard.py --check    # one reading + the process it WOULD stop; stops nothing
"""
import ctypes
import datetime
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

POLL_SECONDS = 5
CRITICAL = 4        # kern.memorystatus_vm_pressure_level: 1 normal, 2 warn, 4 critical
LOW_LEVEL = 8       # kern.memorystatus_level (% the kernel counts as free); a second trigger
STRIKES = 2         # consecutive bad readings before acting: 10 s of sustained pressure
GRACE_SECONDS = 5
DISK_FLOOR_GB = 50
DISK_CRITICAL_GB = 20
DISK_EVERY_SECONDS = 60
DISK_COOLDOWN_SECONDS = 4 * 3600
DISK_CRITICAL_COOLDOWN_SECONDS = 3600
COOLDOWN_SECONDS = 30
CANDIDATES = ("python", "node", "ffmpeg", "java", "ruby", "pytest", "brain")
PROTECTED_PREFIXES = ("/Applications/", "/System/", "/usr/libexec/", "/usr/sbin/", "/Library/")
LOG = Path(os.environ.get("GOVRUN_STATE_DIR") or Path.home() / ".machine-governor") / "memory-guard.log"

_libc = ctypes.CDLL(None)


def sysctl_int(name):
    value, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
    if _libc.sysctlbyname(name.encode(), ctypes.byref(value), ctypes.byref(size), None, 0):
        return None
    return value.value


def under_pressure(pressure, level):
    return pressure == CRITICAL or (level is not None and level < LOW_LEVEL)


def disk_free_gb(path=None):
    st = os.statvfs(path or Path.home())
    return st.f_bavail * st.f_frsize / 2**30


def warn_disk(free_gb):
    record = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "disk_free_gb": round(free_gb, 1)}
    notify_disk(f"Only {free_gb:.0f} GB free. Run /mac-disk-audit in Claude. Apps and git fail when the disk is full.")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
    print(json.dumps(record), flush=True)


def _mem_bytes(text):
    """top's MEM column: '11G', '5161M', '860K', '12B', with an optional '+'/'-'."""
    text = text.rstrip("+-")
    units = {"B": 1, "K": 2**10, "M": 2**20, "G": 2**30, "T": 2**40}
    if text and text[-1] in units:
        return int(float(text[:-1]) * units[text[-1]])
    return int(text) if text.isdigit() else 0


def processes():
    """[(pid, footprint_bytes, uid, exe_path)], largest first, from top + ps."""
    out = subprocess.run(["top", "-l", "1", "-o", "mem", "-n", "40", "-stats", "pid,mem,uid"],
                         capture_output=True, text=True, timeout=30).stdout
    rows = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0].isdigit() and parts[2].isdigit():
            rows.append((int(parts[0]), _mem_bytes(parts[1]), int(parts[2])))
    if not rows:
        return []
    ps = subprocess.run(["ps", "-o", "pid=,comm=", "-p", ",".join(str(r[0]) for r in rows)],
                        capture_output=True, text=True, timeout=30).stdout
    exe = {}
    for line in ps.splitlines():
        pid, _, path = line.strip().partition(" ")
        if pid.isdigit():
            exe[int(pid)] = path.strip()
    return [(pid, mem, uid, exe.get(pid, "")) for pid, mem, uid in rows]


def pick_victim(procs, uid, me):
    """The largest of this user's command-line jobs; None if there is none."""
    for pid, mem, owner, path in sorted(procs, key=lambda p: -p[1]):
        name = os.path.basename(path).lower()
        if (owner == uid and pid not in (me, 1) and path
                and not path.startswith(PROTECTED_PREFIXES)
                and name.startswith(CANDIDATES)):
            return pid, mem, path
    return None


def command_line(pid):
    return subprocess.run(["ps", "-o", "args=", "-p", str(pid)],
                          capture_output=True, text=True, timeout=30).stdout.strip()


def stop(pid):
    """SIGTERM, then SIGKILL after GRACE_SECONDS. Returns the signal that ended it."""
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return "gone"
    deadline = time.monotonic() + GRACE_SECONDS
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return "SIGTERM"
        time.sleep(0.2)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return "SIGTERM"
    return "SIGKILL"


def notify(text):
    return None


def notify_disk(text):
    try:
        done = subprocess.run(["osascript", "-e", f'display notification "{text}" with title "Disk almost full" sound name "Basso"'],
                              timeout=10, capture_output=True)
        if done.returncode:
            print(f"memory-guard: disk notification failed: {done.stderr!r}", file=sys.stderr, flush=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"memory-guard: disk notification: {exc}", file=sys.stderr, flush=True)


def disk_warning_due(free_gb, since_last):
    """Below the floor every 4 hours, below the critical level every hour."""
    wait = DISK_CRITICAL_COOLDOWN_SECONDS if free_gb < DISK_CRITICAL_GB else DISK_COOLDOWN_SECONDS
    return free_gb < DISK_FLOOR_GB and since_last >= wait


def act(pressure, level):
    victim = pick_victim(processes(), os.getuid(), os.getpid())
    record = {"at": datetime.datetime.now().isoformat(timespec="seconds"),
              "pressure": pressure, "memory_level": level}
    if victim is None:
        record["stopped"] = None
    else:
        pid, mem, path = victim
        record.update(pid=pid, footprint_gb=round(mem / 2**30, 1), command=command_line(pid)[:500])
        record["stopped"] = stop(pid)
        notify(f"Stopped {os.path.basename(path)} (pid {pid}, {mem / 2**30:.1f} GB) to keep the Mac responsive."
               " See ~/.machine-governor/memory-guard.log")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
    print(json.dumps(record), flush=True)


def check():
    pressure, level = sysctl_int("kern.memorystatus_vm_pressure_level"), sysctl_int("kern.memorystatus_level")
    victim = pick_victim(processes(), os.getuid(), os.getpid())
    free = disk_free_gb()
    print(json.dumps({"pressure": pressure, "memory_level": level,
                      "disk_free_gb": round(free, 1), "disk_low": free < DISK_FLOOR_GB,
                      "would_act": under_pressure(pressure, level),
                      "would_stop": None if victim is None else
                      {"pid": victim[0], "footprint_gb": round(victim[1] / 2**30, 1), "exe": victim[2]}}))
    return 0


def main():
    strikes, last_act = 0, 0.0
    last_disk_check, last_disk_warn = -DISK_EVERY_SECONDS, -DISK_COOLDOWN_SECONDS
    while True:
        now = time.monotonic()
        if now - last_disk_check >= DISK_EVERY_SECONDS:
            last_disk_check = now
            try:
                free = disk_free_gb()
                if disk_warning_due(free, now - last_disk_warn):
                    warn_disk(free)
                    last_disk_warn = now
            except OSError as exc:  # a failed disk read must not stop the memory net
                print(f"memory-guard: disk: {exc}", file=sys.stderr, flush=True)
        pressure = sysctl_int("kern.memorystatus_vm_pressure_level")
        level = sysctl_int("kern.memorystatus_level")
        strikes = strikes + 1 if under_pressure(pressure, level) else 0
        if strikes >= STRIKES and time.monotonic() - last_act >= COOLDOWN_SECONDS:
            try:
                act(pressure, level)
            except Exception as exc:  # noqa: BLE001 — top-level loop must outlive one bad reading
                print(f"memory-guard: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            strikes, last_act = 0, time.monotonic()
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(check() if "--check" in sys.argv[1:] else main())
