"""Admission for tests that drive the real engine: the same gate as a lvlock.sh heavy step, with one deadline.

A heavy step in lvlock.sh waits while the machine has no room (free processor below LV_MIN_CPU_FREE or free memory below LV_MIN_FREE,
both in percent) and then takes core tokens from govrun (--cores N). A test does the same here: wait on the same machine test, then run the engine under
govrun with the same core budget. Both limits and the core count are read from lvlock.sh, so a change there reaches the tests.

Not the load: on a Mac it also counts processes that only wait for a file, so it can stay high while half of the processor is free.

One absolute deadline covers the whole wait. govrun can hand over its cores one poll after its own wait ended, so the engine is
started through a small launcher (this file, run as a script) that checks the deadline again and refuses to start past it.
"""

import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

def find_lvlock():
    """The queue script: LV_QUEUE_SCRIPT, else the one at <media root>/work/lvlock.sh of this machine (the media folder is any ~/*-media)."""
    if os.environ.get("LV_QUEUE_SCRIPT"):
        return Path(os.environ["LV_QUEUE_SCRIPT"])
    return next(iter(sorted(Path.home().glob("*-media/work/lvlock.sh"))), Path.home() / "lv-media" / "work" / "lvlock.sh")


LVLOCK = find_lvlock()
GOVRUN = Path.home() / ".claude" / "scripts" / "govrun"
VENV_PYTHON = Path.home() / ".cache" / "video-creator" / "venv" / "bin" / "python"
EX_WAIT = 75  # govrun exits 75 when its wait ends; the launcher uses it when the deadline passed before the engine started
EX_STEP_TIMEOUT = 124
POLL_SECONDS = 3


class AdmissionTimeout(AssertionError):
    """The deadline passed while waiting for the machine or for cores. A failure, never a skip: the wait is the finding."""


def lvlock_limits(path=LVLOCK):
    """The machine test and core budget of a lvlock.sh heavy step, read from the script itself."""
    text = Path(path).read_text()
    found = {
        "min_cpu_free": re.search(r"LV_MIN_CPU_FREE:-(\d+)", text),
        "min_free": re.search(r"LV_MIN_FREE:-(\d+)", text),
        "cores": re.search(r"--cores (\d+)", text),
    }
    missing = [k for k, m in found.items() if not m]
    if missing:
        raise AssertionError(f"{path} no longer shows {missing}: update lv_admission.lvlock_limits to its new shape")
    return {k: int(m.group(1)) for k, m in found.items() if m is not None}


def cpu_free():
    """Percent of the processor that was free in the last seconds: govrun's own measure, from two samples."""
    for d in (Path(__file__).resolve().parents[3] / "scripts", GOVRUN.parent):  # this checkout, else the deployed copy
        if (d / "govrun_room.py").is_file():
            sys.path.append(str(d))
            break
    import govrun_room

    govrun_room.cpu_busy()  # the first sample: without it the share would count from the step before
    time.sleep(govrun_room.SAMPLE_S)
    return round(100 * (1 - (govrun_room.cpu_busy() or 0.0)))


def read_machine():
    """(free processor percent, free memory percent), read the way lvlock.sh does: govrun_room and memory_pressure."""
    cpu = cpu_free()
    try:
        out = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=30, check=True).stdout
        m = re.search(r"free percentage:\s*(\d+)%", out)
        free = int(m.group(1)) if m else 100
    except (OSError, subprocess.SubprocessError):
        free = 100  # lvlock.sh: ${F:-100}
    return cpu, free


class Admission:
    def __init__(self, deadline, limits, govrun=GOVRUN, read=read_machine, clock=time.time, sleep=time.sleep, step_timeout=900):
        self.deadline, self.limits, self.govrun = deadline, limits, str(govrun)
        self.read, self.clock, self.sleep, self.step_timeout = read, clock, sleep, step_timeout
        self.waited = 0.0  # seconds spent waiting for admission over the whole run

    def wait_machine(self):
        t0 = self.clock()
        while True:
            cpu, free = self.read()
            if cpu >= self.limits["min_cpu_free"] and free >= self.limits["min_free"]:
                self.waited += self.clock() - t0
                return
            if self.clock() >= self.deadline:
                self.waited += self.clock() - t0
                raise AdmissionTimeout(
                    f"engine test waited {self.clock() - t0:.0f}s for the machine to have room (free processor {cpu}% below {self.limits['min_cpu_free']}%"
                    f" or free memory {free}% below {self.limits['min_free']}%) and the deadline passed"
                )
            self.sleep(POLL_SECONDS)

    def run(self, argv, cwd=None, env=None):
        """Wait for the machine, then run argv under govrun with the core budget. Returns the CompletedProcess."""
        self.wait_machine()
        left = self.deadline - self.clock()
        if left <= 0:
            raise AdmissionTimeout("engine test waited for the machine and had no time left to wait for cores: the deadline passed")
        t0 = self.clock()
        cmd = [self.govrun, "--cores", str(self.limits["cores"]), "--max-wait", str(max(1, math.ceil(left))), "--"]
        cmd += [
            sys.executable,
            str(Path(__file__).resolve()),
            "--deadline",
            repr(self.deadline),
            "--step-timeout",
            str(self.step_timeout),
            "--",
            *argv,
        ]
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
        if proc.returncode == EX_WAIT:
            self.waited += self.clock() - t0
            raise AdmissionTimeout(
                f"engine test waited {self.clock() - t0:.0f}s for {self.limits['cores']} cores and the deadline passed before the engine started: "
                + (proc.stderr.strip().splitlines() or ["no govrun output"])[-1]
            )
        return proc


def launch(argv):
    """Launcher: start the engine only if the absolute deadline has not passed; the step timeout counts from the start."""
    args = argv[1 : argv.index("--")]
    cmd = argv[argv.index("--") + 1 :]
    opts = dict(zip(args[::2], args[1::2]))
    if time.time() >= float(opts["--deadline"]):
        print("launcher: the deadline passed while waiting for cores; the engine was not started", file=sys.stderr)
        return EX_WAIT
    try:
        return subprocess.run(cmd, timeout=float(opts["--step-timeout"])).returncode
    except subprocess.TimeoutExpired:
        print(f"launcher: the engine step ran past {opts['--step-timeout']}s and was stopped", file=sys.stderr)
        return EX_STEP_TIMEOUT


if __name__ == "__main__":
    sys.exit(launch(sys.argv))
