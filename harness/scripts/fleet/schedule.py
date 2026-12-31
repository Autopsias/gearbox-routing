#!/usr/bin/env python3
"""fleet schedule — install/uninstall/status for the fleet's scheduled jobs: launchd on a Mac, systemd on Linux.

Follows the house rule in scripts/agent_janitor.py (see the comment above
_install_one): this tool PREPARES and installs its own scheduled jobs only
when the OWNER runs `install`/`uninstall` — no plan session ever invokes
either. Idempotent the same way: `bootout` first (first-run "no such
service" swallowed), then `bootstrap`. `launchctl load` is never used.

On Linux the same three commands write systemd user units from the same job files
(systemd_jobs.py).

JOBS is the one list a later session extends to add a second scheduled job:
add a "name" -> label mapping and nothing else here changes.

    python3 schedule.py install [name] [--all]   # bare install = the FREE jobs only
    python3 schedule.py uninstall [name]
    python3 schedule.py status
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append(str(Path(__file__).resolve().parent.parent))          # append: never shadow this folder

import diagnose_ledger  # noqa: E402
import diagnose_lockdown  # noqa: E402
import systemd_jobs as systemd  # noqa: E402
from collect_alerts import CMD_TIMEOUT_S  # noqa: E402

HOME = os.path.expanduser("~")
UID = os.getuid()
LAUNCHD_DIR = os.path.join(HOME, "Library", "LaunchAgents")
LAUNCHD_SRC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "launchd")

# `launchctl print gui/<uid>/<label>` exits 113 ("Could not find service") only when
# the job is genuinely gone. installed() and status_one() both key off this one number.
LAUNCHCTL_NOT_LOADED = 113

# Module-level so collect_paid_jobs.installed(job) -- called with no runner of its
# own -- still goes through an injectable seam: tests monkeypatch THIS name rather
# than threading a runner through every caller of installed().
LAUNCHCTL_RUNNER = subprocess.run

# A later session adds a second job by adding one entry here.
JOBS = {
    "fleet-snapshot": "com.gearbox.fleet-snapshot",
    "fleet-diagnose": "com.gearbox.fleet-diagnose",
    # Not a fleet job, but the one installer for gearbox launchd jobs. Free: it
    # spends nothing, and stops a job only under critical memory pressure.
    "memory-guard": "com.gearbox.memory-guard",
    # Zero-LLM live production probes (HTTP + local sync freshness). Free.
    "live-probes": "com.gearbox.live-probes",
    # Monday 03:30 local overnight job for repo-health (local suite + due full scans). Free.
    "repo-health-overnight": "com.gearbox.repo-health-overnight",
    # Daily 05:10 disk record: sizes only, deletes nothing. Free.
    "disk-snapshot": "com.gearbox.disk-snapshot",
    # Always on: Run Board, the local page of the tests and CI runs of now. Free.
    "run-board": "com.gearbox.run-board",
}


# These two read the memory pressure and the disk of a Mac, so Linux has no use for them.
MAC_ONLY = ("memory-guard", "disk-snapshot")


def _plist_src(label: str) -> str:
    return os.path.join(LAUNCHD_SRC_DIR, f"{label}.plist")


def _plist_dest(label: str) -> str:
    return os.path.join(LAUNCHD_DIR, f"{label}.plist")


def _render_plist(label: str) -> str:
    with open(_plist_src(label)) as fh:
        return fh.read().replace("__HOME__", HOME)


# The jobs that spend. A bare `install` refuses these and names them; installing one
# is always a typed choice.
PAID = ("fleet-diagnose",)

# One diagnosis, measured: docs/adr/0003-alert-diagnosis-agent.md's `total_cost_usd`
# row. The ADR is also where the owner's daily cap lives, and read_cap() is what the
# job itself obeys — so the figure printed here is BUILT from the cap at print time.
# A hardcoded "3 a day, $4.74 a week" went stale the moment he edited that cap, in
# the expensive direction as easily as the cheap one.
COST_PER_DIAGNOSIS_USD = 0.2256474


def cost_line(name):
    """What `name` spends, in one line, read from the job's own sources."""
    cap = diagnose_ledger.read_cap()
    if cap is None:
        return ("no usable daily cap in %s — the job will run nothing until one is set"
                % diagnose_ledger.ADR_RELPATH)
    # BOTH numbers, because this line is the last thing the owner reads before the
    # job is armed and "up to about $4.74" was not the ceiling — it was the measured
    # AVERAGE. What the code actually allows is the per-run budget in
    # diagnose_lockdown, 4.4x higher. A cost line that understates the ceiling on
    # the arming step is the one place that must not round in our favour.
    return ("%d diagnoses a day — about $%.2f a week of subscription usage at the "
            "measured average, $%.2f a week if every run spends its full $%.2f budget"
            % (cap, cap * 7 * COST_PER_DIAGNOSIS_USD,
               cap * 7 * diagnose_lockdown.MAX_BUDGET_USD, diagnose_lockdown.MAX_BUDGET_USD))


def _launchd_state(name, runner=None) -> str:
    """-> "loaded", "not-loaded" or "unknown", asking launchd itself (on Linux: systemd).

    Measured on this machine: launchd keeps a job LOADED after its
    plist file is deleted, so a caller that only checked the file read a live
    job as gone. Only exit 113 ("Could not find service") proves launchd has
    really let it go; exit 0 proves it is loaded. Everything else -- exit 112
    ("Could not find domain", seen under ssh or with no GUI session),
    launchctl missing (OSError), or a hang past CMD_TIMEOUT_S -- is UNKNOWN,
    and the caller treats unknown as loaded so a real failure never goes
    quiet just because this machine could not be asked.
    """
    run = runner or LAUNCHCTL_RUNNER
    if systemd.ON:
        return systemd.state(JOBS[name], run)
    target = f"gui/{UID}/{JOBS[name]}"
    try:
        r = run(["launchctl", "print", target], capture_output=True, text=True,
                timeout=CMD_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError):
        return "unknown"
    if r.returncode == 0:
        return "loaded"
    if r.returncode == LAUNCHCTL_NOT_LOADED:
        return "not-loaded"
    return "unknown"


def installed(name, runner=None) -> bool:
    """Is `name`'s launchd job in place? The DASHBOARD asks this (see
    collect_paid_jobs._silence_is_a_choice): silence from a job the owner never
    installed is his decision, not a failure to report.

    True when the plist exists, when launchd still holds the job loaded with no
    plist (deleting the file does not unload it), or when the answer is unknown
    -- only a confirmed "not loaded" answers False. The plist is checked FIRST
    and, when it exists, no process is started at all: the page renders on the
    hourly snapshot's clock, so the common case -- both files present -- must
    still cost nothing. `launchctl print` runs at most once per paid job per
    snapshot, and only once its plist is already missing.
    """
    if systemd.written(JOBS[name]) if systemd.ON else os.path.exists(_plist_dest(JOBS[name])):
        return True
    return _launchd_state(name, runner) != "not-loaded"


def _job_names(name):
    if name:
        if name not in JOBS:
            raise SystemExit(f"unknown job {name!r}; known: {', '.join(JOBS)}")
        return [name]
    return list(JOBS)


def _install_names(name, install_all=False):
    """Which jobs an `install` touches. A bare `install` takes the FREE jobs only.

    Until 2026-09-21 it took every job in JOBS, so one unqualified command armed
    the daily diagnosis agent and a second agent that
    spends, while the only help text the owner reads called it "the launchd
    hourly snapshot job". Spending is opt-in by name now, or `--all`.
    """
    if name:
        return _job_names(name)
    here = [n for n in JOBS if not (systemd.ON and n in MAC_ONLY)]
    return here if install_all else [n for n in here if n not in PAID]


def install_one(name: str, runner=subprocess.run, out=sys.stdout) -> bool:
    label = JOBS[name]
    if systemd.ON:
        fault = "this job works only on a Mac" if name in MAC_ONLY else systemd.install(_render_plist(label), runner)
        print(f"NOT installed: {label}: {fault}" if fault else f"installed {label} -> {systemd.FOLDER}", file=sys.stderr if fault else out)
        return not fault
    dest = _plist_dest(label)
    target = f"gui/{UID}/{label}"
    os.makedirs(LAUNCHD_DIR, exist_ok=True)
    with open(dest, "w") as fh:
        fh.write(_render_plist(label))
    runner(["launchctl", "bootout", target], capture_output=True)  # first-run "no such service" swallowed
    r = runner(["launchctl", "bootstrap", f"gui/{UID}", dest], capture_output=True, text=True)
    if r.returncode != 0:
        print(f"bootstrap FAILED for {label}: {r.stderr.strip()}", file=sys.stderr)
        return False
    print(f"installed {label} -> {dest}", file=out)
    return True


def uninstall_one(name: str, runner=subprocess.run, out=sys.stdout):
    label = JOBS[name]
    if systemd.ON:
        systemd.remove(label, runner)
    else:
        runner(["launchctl", "bootout", f"gui/{UID}/{label}"], capture_output=True)
        try:
            os.remove(_plist_dest(label))
        except OSError:
            pass
    print(f"uninstalled {label}", file=out)


_STATUS_TEXT = {"loaded": "installed", "not-loaded": "not installed", "unknown": "unknown"}


def status_one(name: str, runner=subprocess.run, out=sys.stdout):
    label = JOBS[name]
    print(f"{name} ({label}): {_STATUS_TEXT[_launchd_state(name, runner)]}", file=out)


def cmd_install(args, runner=subprocess.run, out=sys.stdout) -> int:
    names = _install_names(args.name, getattr(args, "all", False))
    for name in names:                    # the cost is printed BEFORE it is armed
        if name in PAID:
            print(f"{name} spends: {cost_line(name)}", file=out)
    skipped = [n for n in PAID if n not in names]
    # all([...]) over a LIST, never a generator: `all(gen)` stops at the first
    # False, so one job whose bootstrap failed skipped every job after it. The
    # owner then read a cost line for each paid job and got neither installed.
    # Every named job is attempted; the exit code still reports any failure.
    ok = all([install_one(n, runner, out) for n in names])
    if skipped:
        print("not installed (they spend money — name one, or pass --all): "
              + ", ".join(skipped), file=out)
    return 0 if ok else 1


def cmd_uninstall(args, runner=subprocess.run, out=sys.stdout) -> int:
    for n in _job_names(args.name):
        uninstall_one(n, runner, out)
    return 0


def cmd_status(args, runner=subprocess.run, out=sys.stdout) -> int:
    for n in _job_names(None):
        status_one(n, runner, out)
        if n in PAID:                      # read-only: prints the cost, arms nothing
            print(f"  spends: {cost_line(n)}", file=out)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    install = sub.add_parser(
        "install", help="OWNER-run only: install the named job, or the free jobs")
    install.add_argument("name", nargs="?", default=None, choices=list(JOBS) + [None])
    install.add_argument("--all", action="store_true",
                         help="also install the jobs that spend: " + ", ".join(PAID))
    install.set_defaults(func=cmd_install)

    uninstall = sub.add_parser("uninstall", help="remove the named job, or every job")
    uninstall.add_argument("name", nargs="?", default=None, choices=list(JOBS) + [None])
    uninstall.set_defaults(func=cmd_uninstall)

    status = sub.add_parser("status", help="print one line per job")
    status.set_defaults(func=cmd_status)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
