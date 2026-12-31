"""What stands still or runs out on this computer, for the coordinator (coordinate_state.py calls it).

Why: a test run waited 90 minutes for a number that never came, another one ran into its time
limit while the Mac was on battery, and the owner had to ask why everything was slow.
"""
import collections
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent / "skills" / "plan-execute" / "scripts"))  # append: never shadow this folder
import safe_json as sj  # noqa: E402
from govrun_status import pid_alive  # noqa: E402

JOBS = Path.home() / ".machine-governor" / "jobs"                    # scripts/govrun.py writes one file for each job
TOLD = Path.home() / ".gearbox-state" / "dispatch" / "coordinator-alarms"     # one empty file for each alarm that was reported
QUEUED_S, NEAR_S, FREE_GB, AGAIN_S = 600, 480, 35, 3600              # plans stop at 30 GB


def out(*command):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=20, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return ""                                    # not a Mac, or no answer: no alarm


def linux_power(folder=Path("/sys/class/power_supply")):
    """The state of the battery in the words of pmset, or "" with no battery that gets empty."""
    for battery in folder.glob("BAT*"):
        try:
            if (battery / "status").read_text(encoding="utf-8").strip() == "Discharging":
                return "Battery Power %s%%;" % (battery / "capacity").read_text(encoding="utf-8").strip()
        except OSError:
            continue
    return ""


def jobs(folder=JOBS):
    found = []
    for path in folder.glob("*.json"):
        try:
            text, since = path.read_text(encoding="utf-8", errors="replace"), path.stat().st_mtime
        except OSError:
            text, since = "", 0.0                    # it ended a moment ago
        job = sj.load_dict(text) or {}               # None in the middle of a write
        if pid_alive(job.get("pid")):                # the queue clears the file of an ended job only later
            found.append((job, since))
    return found


def alarms(now, names, power=None, free_gb=None, listed=None):
    """{key: text} of what slows the work now. `names`: session id -> tab name."""
    found = {}
    power = (out("pmset", "-g", "batt") or linux_power()) if power is None else power
    if "Battery Power" in power:
        level = next((w.strip(";") for w in power.split() if w.endswith("%;")), "?")
        found["battery"] = f"this computer runs on battery ({level}), in its slow mode: ask the owner for the charger"
    free = shutil.disk_usage(Path.home()).free / 1e9 if free_gb is None else free_gb
    if free < FREE_GB:
        found["disk"] = f"only {free:.0f} GB of disk are free; plans stop at 30 GB"
    for job, since in jobs() if listed is None else listed:
        who, state, deadline = names.get(job.get("session_id")) or f"branch {job.get('branch')}", job.get("state"), job.get("deadline")
        near = min(NEAR_S, sj.get_int(job, "max_run", 0) / 5)        # the last fifth: a job with a short limit is always "near" it
        if state == "queued" and now - since > QUEUED_S:
            found[f"queued-{job['pid']}"] = f"a {job.get('program')} job of {who} waits {(now - since) / 60:.0f} minutes in the queue of this computer"
        elif state == "running" and isinstance(deadline, (int, float)) and 0 < deadline - now < near:
            found[f"limit-{job['pid']}"] = f"the queue stops a {job.get('program')} job of {who} in {(deadline - now) / 60:.0f} minutes (pid {job['pid']})"
    return found


def news(found, now, told=None):
    """What of `found` was not reported in the last hour. An alarm that ended counts as new when it comes back."""
    told = told or TOLD
    told.mkdir(parents=True, exist_ok=True)
    for old in told.iterdir():
        if old.name not in found:
            old.unlink(missing_ok=True)
    fresh = [k for k in found if not (told / k).exists() or now - (told / k).stat().st_mtime > AGAIN_S]
    for key in fresh:
        (told / key).touch()
    return {k: found[k] for k in fresh}


def processes(text):
    """{pid: (parent, processor seconds, GB, command)} of `ps -Ao pid=,ppid=,time=,rss=,command=`."""
    found = {}
    for line in text.split("\n"):
        part = line.split(None, 4)
        if len(part) == 5:
            seconds = 0.0
            for x in part[2].replace("-", ":").split(":"):
                seconds = seconds * 60 + float(x)    # shortcut: a day counts as 60 hours; only differences are used
            found[part[0]] = part[1], seconds, int(part[3]) / 1e6, part[4]
    return found


def shares(before, after, pids, seconds):
    """[(cores, GB, name)] by tab, largest first; what no tab started counts by its program. `pids`: process id -> tab name."""
    cores: collections.defaultdict[str, float] = collections.defaultdict(float)
    memory: collections.defaultdict[str, float] = collections.defaultdict(float)
    for pid, (_, used, gb, command) in after.items():
        at, steps = pid, 0
        while at in after and at not in pids and steps < 40:
            at, steps = after[at][0], steps + 1
        name = pids.get(at) or "(no tab) " + command.split(" -")[0].split("/")[-1][:40]
        cores[name] += max(0.0, used - before[pid][1]) if pid in before else min(used, seconds)
        memory[name] += gb
    return [(used / seconds, memory[name], name) for name, used in sorted(cores.items(), key=lambda one: -one[1])]


def show(pids, seconds=10):
    ps = ("ps", "-Ao", "pid=,ppid=,time=,rss=,command=")
    before = processes(out(*ps))
    time.sleep(seconds)
    rows = shares(before, processes(out(*ps)), pids, seconds)
    print(f"{sum(r[0] for r in rows):.1f} processor cores in use, by tab, over {seconds} seconds:")
    for used, gb, name in rows[:14]:
        print(f"{used:6.2f} cores {gb:5.1f} GB  {name}")
