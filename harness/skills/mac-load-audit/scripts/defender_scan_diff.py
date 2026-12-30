#!/usr/bin/env python3
"""Which processes make Microsoft Defender scan files, measured over a window.

Read-only by default: it takes two snapshots of Defender's own statistics and
prints the difference. Defender CPU is a result; the process that writes or
reads many files is the cause.

    defender_scan_diff.py                # 60 s window
    defender_scan_diff.py --seconds 240
    defender_scan_diff.py --probe DIR    # does an exclusion on DIR work? (writes 200 temp files)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time


def counters() -> dict[tuple[str, str], tuple[int, float, str]]:
    """(pid, name) -> (files scanned, scan seconds, executable path)."""
    try:
        out = subprocess.run(["mdatp", "diagnostic", "real-time-protection-statistics", "--output", "json"],
                             capture_output=True, text=True, timeout=120).stdout
        data = json.loads(out)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}
    rows = data.get("counters", []) if isinstance(data, dict) else data
    return {(str(r.get("id")), str(r.get("name") or "?")): (int(r.get("totalFilesScanned") or 0),
                                                     int(r.get("totalScanTime") or 0) / 1e9,
                                                     str(r.get("path") or ""))
            for r in rows if isinstance(r, dict)}


def diff(before: dict, after: dict) -> list[tuple[int, float, str, str, str]]:
    rows = []
    for key, (files, secs, path) in after.items():
        f0, s0, _ = before.get(key, (0, 0.0, ""))
        if files - f0 > 0:
            rows.append((files - f0, secs - s0, key[1], key[0], path))
    return sorted(rows, reverse=True)


def watch_names(seconds: int) -> dict[str, str]:
    """pid -> program name, sampled once a second: a short program is gone when the window ends."""
    names: dict[str, str] = {}
    end = time.monotonic() + seconds
    while True:
        out = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "comm="], capture_output=True, text=True, check=True).stdout
        for line in out.splitlines():
            pid, _, comm = line.strip().partition(" ")
            names[pid] = comm.strip().rsplit("/", 1)[-1]
        left = end - time.monotonic()
        if left <= 0:
            return names
        time.sleep(min(1.0, left))


def by_program(rows: list, names: dict[str, str]) -> list[tuple[int, float, int, str]]:
    """(files, scan seconds, processes, program) per program, most files first."""
    totals: dict[str, tuple[int, float, int]] = {}
    for files, secs, name, pid, _path in rows:
        if name == "?":  # Defender gives no name for some processes
            name = names.get(pid, "? (exited before it was seen)")
        f, t, n = totals.get(name, (0, 0.0, 0))
        totals[name] = (f + files, t + secs, n + 1)
    return sorted(((f, t, n, name) for name, (f, t, n) in totals.items()), reverse=True)


def probe(target: str) -> None:
    """Write 200 files in DIR and in a control folder; print how many Defender scanned."""
    me = str(os.getpid())

    def mine() -> int:
        return sum(v[0] for k, v in counters().items() if k[0] == me)

    control = tempfile.mkdtemp(prefix="defender-probe-control-")
    made = tempfile.mkdtemp(prefix="defender-probe-", dir=target)
    try:
        for label, folder in ((f"inside {target}", made), ("control (not excluded)", control)):
            start = mine()
            for i in range(200):
                path = os.path.join(folder, f"f{i}.py")
                with open(path, "w") as fh:
                    fh.write(f"print({i})\n")
                with open(path) as fh:
                    fh.read()
            time.sleep(3)
            print(f"{label:<44} scanned {mine() - start} of 200 files")
    finally:
        shutil.rmtree(made, ignore_errors=True)
        shutil.rmtree(control, ignore_errors=True)
    print("An exclusion works when the first line is near 0 and the control line is near 200.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--probe", metavar="DIR")
    args = ap.parse_args()
    before = counters()
    if not before:
        print("No Defender statistics: `mdatp` is absent or returned no counters. Nothing to measure.")
        return
    if args.probe:
        probe(args.probe)
        return
    names = watch_names(args.seconds)
    rows = diff(before, counters())
    total = sum(r[0] for r in rows)
    print(f"{args.seconds} s window: {total} files scanned, {sum(r[1] for r in rows):.1f} scan-seconds\n")
    print(f"{'files':>7} {'scan s':>7} {'procs':>6}  program")
    for files, secs, count, name in by_program(rows, names)[:10]:
        print(f"{files:7d} {secs:7.1f} {count:6d}  {name}")
    print(f"\n{'files':>7} {'scan s':>7}  process (pid)  executable")
    for files, secs, name, pid, path in rows[:15]:
        if name == "?":
            name = names.get(pid, "? (exited)")
        print(f"{files:7d} {secs:7.1f}  {name} ({pid})  {path}")


if __name__ == "__main__":
    main()
