"""Scheduled jobs of the owner whose last run failed.

Why: launchd (on Linux: systemd) keeps the exit code of each job and tells nobody. Two jobs that failed each week were found by hand.
The rule is in fleet.config.json, `failed_jobs`: whose jobs count, and which report in another way."""
import plistlib
import sys
from pathlib import Path
from xml.parsers.expat import ExpatError

from collect_alerts import _CmdFailed, _run_checked, alert

sys.path.append(str(Path(__file__).resolve().parents[1]))          # scripts/: append, never shadow this folder
import systemd_jobs as systemd  # noqa: E402

AGENTS = Path.home() / "Library" / "LaunchAgents"
HEADER = ["PID", "Status", "Label"]
STOPPED = -15  # SIGTERM: a restart or an update stopped it, that is no fault


def _log_of(label):
    """The command that shows why, or None: the error log that the job's own plist names."""
    try:
        job = plistlib.loads((AGENTS / f"{label}.plist").read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError):  # launchd loads XML that expat refuses
        return None
    path = job.get("StandardErrorPath") or job.get("StandardOutPath")
    return f"tail -20 '{path}'" if path else None


def _systemd(rule):
    """The same on Linux: systemd itself lists the failed ones."""
    command = ["systemctl", "--user", "list-units", "--type=service", "--state=failed", "--plain", "--no-legend"]
    try:
        names = [line.split()[0].removesuffix(".service") for line in _run_checked(command).out.split("\n") if line.strip()]
    except _CmdFailed as e:
        return [alert("failed-job", "act", f"the scheduled jobs are UNKNOWN: systemctl failed ({e.returncode})", " ".join(command))]
    return [alert("failed-job", "act", f"the scheduled job {name} failed on its last run", f"systemctl --user status '{name}.service'")
            for name in names if name.startswith(tuple(rule["prefixes"])) and name not in rule.get("ignore", {})]


def failed_job_alerts(config):
    rule = config.get("failed_jobs") or {}
    if not rule.get("prefixes"):
        return []
    if systemd.ON:
        return _systemd(rule)
    try:
        rows = [line.split("\t") for line in _run_checked(["launchctl", "list"]).out.split("\n")]
    except _CmdFailed as e:
        return [alert("failed-job", "act", f"the scheduled jobs are UNKNOWN: launchctl list failed ({e.returncode})",
                      "launchctl list")]
    if rows[0] != HEADER:
        return [alert("failed-job", "act", "the scheduled jobs are UNKNOWN: launchctl list has a new format",
                      "launchctl list")]
    found = []
    for pid, status, label in (row for row in rows[1:] if len(row) == 3):
        if pid != "-" or status in ("0", str(STOPPED)) or label in rule.get("ignore", {}):
            continue  # it runs now, it was good, or it reports in another way
        if label.startswith(tuple(rule["prefixes"])):
            found.append(alert("failed-job", "act", f"the scheduled job {label} failed on its last run (exit {status})",
                               _log_of(label)))
    return found
