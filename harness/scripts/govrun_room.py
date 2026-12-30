"""Is there room on this machine for one more job? Memory and CPU, measured now.

WHY. One slot of 4 workers was once the whole budget, whatever its holder really used, so a
job that hardly used the CPU could hold up every other job. A replay of past waits showed that
a second slot cuts the waiting far more than running short jobs first. So: a second slot,
plain arrival order.

The one-slot rule came from a memory death (too many large test workers at once), not from a
CPU one. So memory is a hard rule and CPU a soft one:

- Nothing else runs: the job starts, always. The queue can never stop.
- MEMORY: the job needs its expected size and RESERVE_GB must stay free. It waits as long as
  that is false: too little memory ends processes.
- CPU: OFF since 2026-12-29 (owner, trial to 2027-01-01). It made a job wait, above CALM_CORES handed
  out, while the machine was more than BUSY busy, but at most PATIENCE_S. Programs outside the queue
  keep the CPU busy, so the wait bought little: 5.8 of 20.4 hours of waiting in 3 days. The core tokens
  still limit the queue's own use. On again, with no deploy: {"cpu_rule": true} in <state dir>/config.json.

SIZES. Run Board (scripts/run_board) sees the real peak of each job and writes
`<state dir>/usual.json`: {size key: {"gb": peak}} (the key: govrun_reaper.size_key). Without it a worker counts as 0.75 GB:
of 143 jobs with 4 workers (December 2026) half used 1 GB at most and 9 of 10 used 2.9 GB at most, and the old guess of 6 GB
held up most jobs that waited for memory. A job above the guess has RESERVE_GB; its real size counts from its next run.

shortcut: two queue heads can both see the same free memory in one instant and start together;
upgrade to one lock around the check when that ends a process.
"""
import ctypes
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.append(str(Path(__file__).resolve().parent.parent / "skills" / "plan-execute" / "scripts"))  # append: never shadow this folder
import safe_json as sj  # noqa: E402

from govrun_config import _read_json, state_dir

RESERVE_GB = 2.0
CALM_CORES = 4
BUSY = 0.90
PATIENCE_S = 300
SAMPLE_S = 5
STARTING_S = 60        # a job this young has not grown to its size yet
GB_PER_WORKER, GB_SINGLE = 0.75, 0.5

_cpu: dict[str, Any] = {"at": 0.0, "ticks": None, "busy": None}
_memory: dict[str, Any] = {"at": -SAMPLE_S, "gb": None}


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def expected_gb(size_key, workers):
    """What this job will use: its own peak from past runs plus a fifth, else a guess from its workers."""
    known = sj.as_dict((sj.load_dict(_read(state_dir() / "usual.json")) or {}).get(size_key)) or {}
    gb = known.get("gb")
    if isinstance(gb, (int, float)) and not isinstance(gb, bool) and 0 < gb < 1024:
        return round(gb * 1.2, 2)
    return GB_SINGLE if workers == 1 else workers * GB_PER_WORKER


def _given(name):
    """A measure given by the environment: the tests must not depend on how busy this machine is."""
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return None


def available_gb():
    """Memory that a new job can take without a swap. None when it cannot be measured."""
    if (given := _given("GOVRUN_FREE_GB")) is not None:
        return given
    if time.monotonic() - _memory["at"] < SAMPLE_S:
        return _memory["gb"]
    _memory.update(at=time.monotonic(), gb=_available())
    return _memory["gb"]


def _available():
    linux = re.search(r"^MemAvailable:\s+(\d+) kB", _read("/proc/meminfo"), re.M)
    if linux:
        return int(linux[1]) / 2**20
    try:
        out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    pages = {k: int(n) for k, n in re.findall(r"^Pages (free|inactive|speculative|purgeable):\s+(\d+)\.", out, re.M)}
    size = re.search(r"page size of (\d+) bytes", out)
    return sum(pages.values()) * int(size[1]) / 2**30 if size and len(pages) == 4 else None


def _ticks():
    """(busy, all) CPU ticks since the start of this Mac, or None on another system."""
    try:
        libc = ctypes.CDLL(None)
        info, size = (ctypes.c_uint32 * 4)(), ctypes.c_uint32(4)         # user, system, idle, nice
        if libc.host_statistics(libc.mach_host_self(), 3, info, ctypes.byref(size)):
            return None
    except (AttributeError, OSError):
        return None
    return sum(info) - info[2], sum(info)


def cpu_busy():
    """Share of the CPU in use over the last SAMPLE_S or more; None until two samples exist. 0.0 where it cannot be read."""
    if (given := _given("GOVRUN_CPU_BUSY")) is not None:
        return given
    now = time.monotonic()
    if _cpu["ticks"] is None or now - _cpu["at"] >= SAMPLE_S:
        ticks = _ticks()
        if ticks is None:
            return 0.0
        if _cpu["ticks"] is not None and ticks[1] > _cpu["ticks"][1]:
            _cpu["busy"] = (ticks[0] - _cpu["ticks"][0]) / (ticks[1] - _cpu["ticks"][1])
        _cpu.update(at=now, ticks=ticks)
    return _cpu["busy"]


def _promised(own_pid, placed):
    """GB that the free memory does not show yet: of jobs that started a moment ago and, when `placed`,
    of jobs that have their slot and still wait for cores."""
    total = 0.0
    for path in (state_dir() / "jobs").glob("*.json"):
        job = sj.load_dict(_read(path)) or {}
        deadline, gb = job.get("deadline"), job.get("gb")
        if job.get("pid") == own_pid or not isinstance(gb, (int, float)):
            continue
        if not isinstance(deadline, (int, float)):
            total += gb if placed and job.get("placed") else 0
        elif 0 <= time.time() - (deadline - sj.get_int(job, "max_run", 0)) < STARTING_S:
            total += gb
    return total


def cpu_rule():
    config = _read_json(state_dir() / "config.json")
    return isinstance(config, dict) and config.get("cpu_rule") is True


def shortage(cores, gb, held, waited, own_pid=None, placed=False):
    """Why this job must wait: "memory", "cpu", or "" when there is room. `held`: core tokens other jobs have. `placed`: see _promised."""
    if held <= 0:
        return ""
    free = available_gb()
    if free is None or free - RESERVE_GB - _promised(own_pid, placed) < gb:
        return "memory"
    if held + cores > CALM_CORES and waited < PATIENCE_S and cpu_rule():
        busy = cpu_busy()
        if busy is None or busy > BUSY:
            return "cpu"
    return ""
