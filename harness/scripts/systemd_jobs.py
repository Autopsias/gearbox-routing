"""The scheduled jobs on Linux, as systemd user units.

launchd/<label>.plist says what a job does, on a Mac and here, so a job has one definition. launchd reads that file as it is.
On Linux it becomes <label>.service, and <label>.timer when the job has a time, in ~/.config/systemd/user.
fleet/schedule.py and agent_janitor.py call install, remove and state."""
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

ON = sys.platform.startswith("linux")
FOLDER = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
TIMEOUT_S = 30
DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")          # launchd: 0 and 7 are both Sunday
KNOWN = {"Label", "ProgramArguments", "EnvironmentVariables", "StartInterval", "StartCalendarInterval", "RunAtLoad", "KeepAlive",
         "StandardOutPath", "StandardErrorPath", "ProcessType", "Nice", "LowPriorityIO"}


def _quoted(text, *doubled):
    """One word of a unit file. systemd reads \\ and " in it, and also each sign in `doubled`."""
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    for sign in doubled:
        text = text.replace(sign, sign * 2)
    return '"%s"' % text


def _calendar(when):
    """One StartCalendarInterval as systemd writes it: a part that is not given means each one."""
    day = "%s " % DAYS[when["Weekday"]] if "Weekday" in when else ""
    month, date, hour, minute = ("%02d" % when[k] if k in when else "*" for k in ("Month", "Day", "Hour", "Minute"))
    return f"{day}*-{month}-{date} {hour}:{minute}:00"


def job_of(plist):
    """The facts of a job file. Its comments go first: launchd accepts one that names a --flag, and Python's reader does not."""
    return plistlib.loads(re.sub(r"<!--.*?-->", "", plist, flags=re.DOTALL).encode("utf-8"))


def units(job):
    """{file name: text} of one job file. A key that nobody translated stops here: a job without one of its rules is wrong."""
    if unknown := set(job) - KNOWN:
        raise ValueError("%s has keys with no Linux form: %s" % (job.get("Label"), ", ".join(sorted(unknown))))
    label, always = job["Label"], bool(job.get("KeepAlive"))
    # caffeinate keeps a Mac awake; the machine of a systemd timer does not sleep in the middle of a job
    words = [w.removeprefix("caffeinate -i ") for w in job["ProgramArguments"]]
    lines = ["[Unit]", "Description=Gearbox job %s" % label, "", "[Service]", "Type=%s" % ("simple" if always else "oneshot"),
             "ExecStart=" + " ".join(_quoted(w, "%", "$") for w in words)]
    lines += ["Environment=" + _quoted("%s=%s" % pair, "%") for pair in job.get("EnvironmentVariables", {}).items()]
    lines += ["%s=append:%s" % (ours, job[theirs].replace("%", "%%")) for ours, theirs in
              (("StandardOutput", "StandardOutPath"), ("StandardError", "StandardErrorPath")) if theirs in job]
    if always:
        lines += ["Restart=always", "RestartSec=10"]                      # launchd also waits 10 seconds
    if nice := job.get("Nice", 10 if job.get("ProcessType") == "Background" else 0):
        lines.append("Nice=%d" % nice)
    if job.get("LowPriorityIO"):
        lines.append("IOSchedulingClass=idle")
    at_login = always or job.get("RunAtLoad")
    found = {label + ".service": "\n".join([*lines, *(["", "[Install]", "WantedBy=default.target"] if at_login else [])]) + "\n"}
    times = job.get("StartCalendarInterval", [])
    timer = ["OnCalendar=" + _calendar(t) for t in (times if isinstance(times, list) else [times])]
    timer += ["Persistent=true"] if timer else []                         # a time that passed while the machine was off runs once, as launchd does
    if every := job.get("StartInterval"):
        timer += ["OnActiveSec=%d" % every, "OnUnitActiveSec=%d" % every]
    if timer:
        found[label + ".timer"] = "\n".join(["[Unit]", "Description=Times of the Gearbox job %s" % label, "", "[Timer]", *timer, "",
                                             "[Install]", "WantedBy=timers.target"]) + "\n"
    return found


def _ctl(runner, *args):
    """(exit code, output) of systemctl for this user; the exit code is None when it did not run."""
    try:
        done = runner(["systemctl", "--user", *args], capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as problem:
        return None, str(problem)
    return done.returncode, "%s%s" % (done.stdout, done.stderr)


def install(plist, runner=subprocess.run):
    """Write and start the job of this plist text. Returns an error text, or None."""
    job = job_of(plist)
    files = units(job)
    code, said = _ctl(runner, "show-environment")                         # before the first file: no systemd, no change
    if code != 0:
        return "systemd does not answer for this user: %s" % (said.strip() or "no reason given")
    FOLDER.mkdir(parents=True, exist_ok=True)
    for log in {job[k] for k in ("StandardOutPath", "StandardErrorPath") if k in job}:
        Path(log).parent.mkdir(parents=True, exist_ok=True)               # systemd starts no job whose log folder does not exist
    _ctl(runner, "stop", *files)                                          # the first time there is nothing to stop
    for name, text in files.items():
        (FOLDER / name).write_text(  # single-writer: only the install command that a person types writes these files
            text, encoding="utf-8")  # path-contained: the name is the label of a job file of this repository
    starts = [n for n, text in files.items() if "[Install]" in text]
    for step in (("daemon-reload",), ("enable", *starts), ("start", "--no-block", *starts)):
        code, said = _ctl(runner, *step)
        if code != 0:
            return "systemctl %s failed: %s" % (step[0], said.strip())
    return None


def remove(label, runner=subprocess.run):
    """Stop the job and delete its files."""
    files = [label + ".timer", label + ".service"]
    for name in files:                                                    # one at a time: a missing one stops the whole command
        _ctl(runner, "disable", "--now", name)
    for name in files:
        (FOLDER / name).unlink(missing_ok=True)
    _ctl(runner, "daemon-reload")


def written(label):
    return any((FOLDER / (label + end)).exists() for end in (".timer", ".service"))


def state(label, runner=subprocess.run):
    """"loaded", "not-loaded" or "unknown", from systemd itself. The timer counts when the job has one: between two runs its service is off."""
    answers = []
    for end in (".timer", ".service"):
        code, said = _ctl(runner, "show", "--property=LoadState,ActiveState", label + end)
        facts = dict(line.split("=", 1) for line in said.split("\n") if "=" in line)
        if code != 0 or "ActiveState" not in facts:
            return "unknown"
        answers.append(facts["LoadState"] == "loaded" and facts["ActiveState"] not in ("inactive", "deactivating"))
    return "loaded" if any(answers) else "not-loaded"
