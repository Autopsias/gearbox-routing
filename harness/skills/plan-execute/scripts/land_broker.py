"""Processes whose working folder is a DELETED copy of the land worktree.

`run.py land` deletes and recreates the `__land-*` worktree at the same path on every
run. A codex-companion broker started by an earlier review keeps the old folder as its
cwd, so the next review from that path fails "failed to load configuration" (2026-09-26,
2026-11-11). Same path, different inode = stale. This only reports: the orchestrator
stops the brokers ITS review started, never another session's.
"""

import os
import subprocess
import sys
from pathlib import Path


def stale_cwd_pids(path):
    """PIDs whose cwd is `path` by name but not the folder now at `path`. [] when lsof is
    missing or slow: the review still runs, and a stale broker fails it loudly."""
    try:
        now = os.stat(path).st_ino
        out = subprocess.run(["lsof", "-d", "cwd", "-Fpin"], capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    want, pids, pid, ino = os.path.realpath(path), [], None, None
    for line in out.splitlines():
        tag, val = line[:1], line[1:]
        if tag == "p":
            pid, ino = int(val), None
        elif tag == "i":
            ino = int(val)
        elif tag == "n" and ino is not None and ino != now and os.path.realpath(val) == want:
            pids.append(pid)
    return sorted(set(pids))


def stop_brokers(plan_tree):
    """Stop the Codex brokers of a MERGED plan: those serving `plan_tree` or one of its group
    member folders (`<plan_tree>__*`). A later Codex call there starts a new one. The janitor
    only stops a broker whose folder is gone, and a parked merge keeps the folder
    (2026-12-08: two such plans held 2.3 GB). Never fails the land."""
    scripts = str(Path(__file__).resolve().parents[3] / "scripts")
    if scripts not in sys.path:
        sys.path.append(scripts)
    try:
        import agent_janitor as aj  # noqa: PLC0415
        from janitor_codex_broker import broker_cwd  # noqa: PLC0415

        want = os.path.realpath(plan_tree)
        procs = aj.ps_snapshot()
        kids = aj.children_map(procs)
        for p in procs:
            cwd = aj.BROKER_RE.search(p.command) and broker_cwd(p.command)
            if not cwd:
                continue
            real = os.path.realpath(cwd)
            if real != want and not real.startswith(want + "__"):
                continue
            if os.getpid() in aj.descendants(p.pid, kids):
                continue          # this land runs under that broker
            aj.kill_tree(aj.Candidate(p, "codex-broker", "merged-plan", None, "pr-merged"),
                         aj.module_hash())
    except (ImportError, OSError, subprocess.SubprocessError) as exc:
        print(f"land_broker: Codex brokers of {plan_tree} were not stopped: {exc}", file=sys.stderr)
