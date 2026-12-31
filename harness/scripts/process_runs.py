"""Does the process that wrote a record still run? A later process can get the same number, so the start counts too."""
import os
import subprocess
from pathlib import Path

PROC = Path("/proc")


def process_runs(pid, started):
    """`started` is what Claude Code records: the text of `ps` on a Mac, the number of the kernel on Linux (2.1.358)."""
    if started.isdigit():
        try:
            stat = (PROC / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return stat.rsplit(")", 1)[-1].split()[19:20] == [started]        # field 22; the name before ")" can hold spaces
    for zone in ({}, {"TZ": "UTC"}):
        ps = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, check=False,
                            env={**os.environ, "LC_ALL": "C", **zone})
        if ps.returncode == 0 and " ".join(ps.stdout.split()) == started:
            return True
    return False
