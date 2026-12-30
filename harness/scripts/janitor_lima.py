"""Dead Lima host agents (agent_janitor's reap pass) and old Docker build cache (its daily prune).

``limactl hostagent`` runs one Linux virtual machine. A copy that gets stuck while it
starts another program keeps one core busy and ignores SIGTERM (measured: 4
copies for 2 deleted machines, about 310 core-hours in 5 days). Its ``--pidfile`` sits in
the machine's folder, so a gone folder proves that it serves nothing. Colima's healthy
host agent has the same shape and also no parent: only its folder tells them apart.

Kept out of agent_janitor.py (file-size ratchet).
"""
import os
import re
import subprocess

HOSTAGENT_RE = re.compile(r"^\S*limactl\s+hostagent\s")
# Up to the next " --flag", so a path with spaces is read whole, never cut short.
_PIDFILE_RE = re.compile(r"\s--pidfile[\s=](.+?)(?=\s--|$)")


def classify_hostagent(command: str):
    """-> (cls, reason), or None for a machine that exists: it is in use, not a leftover."""
    m = _PIDFILE_RE.search(command)
    if not m or not os.path.isabs(m.group(1)):
        return "unknown", "lima-pidfile-unnamed"
    machine = os.path.dirname(m.group(1))
    try:
        os.lstat(machine)
        return None
    except FileNotFoundError:
        # An unmounted or moved Lima home hides every machine: that proves nothing.
        if os.path.isdir(os.path.dirname(machine)):
            return "dead-session", "lima-machine-gone"
        return "unknown", "lima-home-missing"
    except OSError:
        return "unknown", "lima-machine-unreadable"


def sweep_build_cache(out, log, path):
    """Delete Docker build cache that no build used for 7 days (owner decision D1). Docker keeps
    the time of the last use itself. The uv caches are left out: uv records no last use. The virtual machine
    gives the space back to the Mac in its own daily trim."""
    cmd = ["docker", "builder", "prune", "--all", "--force", "--filter", "until=168h"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env={**os.environ, "PATH": path})
    except (OSError, subprocess.TimeoutExpired) as e:
        log("WARN", "docker-cache-sweep-failed", error=type(e).__name__)
        return
    total = re.search(r"^Total.*?([\d.]+\s?[kKMGT]?B)\s*$", p.stdout, re.M)
    if p.returncode or not total:  # a stopped virtual machine is normal: nothing to clean
        log("WARN", "docker-cache-sweep-failed", error=p.stderr.strip()[-200:] or "no total in the output")
        return
    log("INFO", "docker-cache-sweep", freed=total.group(1))
    print(f"Docker build cache not used for 7 days: {total.group(1)} deleted", file=out)
