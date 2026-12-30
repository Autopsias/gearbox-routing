"""The dashboard rows about the job that SPENDS money.

Split out of collect_left_behind.py at its 500-line bound, along the seam the land
gate kept finding: every row here is about `fleet diagnose` (about $0.23 a run, a
daily cap). They share three questions the free rows never ask — has the job run
at all, is it failing silently, and does what the row claims about the owner's money
still hold today.

collect_left_behind.py imports these back and calls them from collect(); it stays
the one entry point, so nothing else has to learn a second module name.
"""

from datetime import datetime, timezone

import diagnose_ledger
import schedule
from collect_alerts import REPO_ROOT, left_behind

# Sort key for a ledger row whose `ts` will not parse: it orders FIRST, so an
# undatable row can never masquerade as the latest outcome.
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _outcomes(rows, now=None):
    """Every run that has ENDED, oldest first, as (event, detail).

    Two kinds end a run. A finished row says so itself. An ABANDONED one does not:
    a `started` row with no outcome, older than diagnose_ledger.ABANDON_AFTER_S,
    is a run that crashed, was killed, or died while writing its outcome — and it
    counts here as a FAILED run.

    Why count it rather than ignore it: those three failures leave a `started` row
    and nothing else, so a reader of finished rows alone can never see them, however
    often they repeat — which is the one thing this collector exists to prevent. Why
    the age cutoff: a `started` row younger than it may be a run legitimately in
    flight, and a run in progress is not a failure.

    The abort's text quotes the row's TIMESTAMP and nothing else. A ledger row also
    carries the alert_key, which is built from alert text taken from another
    repository (I6: that text is data), and this row is rendered on the dashboard.
    """
    ended = [(diagnose_ledger.parse_ts(row.get("ts")) or _EPOCH,
              row.get("event"), str(row.get("error") or ""))
             for row in diagnose_ledger.finished_runs(rows)]
    ended += [(diagnose_ledger.parse_ts(row.get("ts")) or _EPOCH, "error",
               "aborted: started %s and never recorded an outcome" % (row.get("ts") or "?"))
              for row in diagnose_ledger.abandoned_runs(rows, now=now)]
    ended.sort(key=lambda item: item[0])
    return [(event, detail) for _, event, detail in ended]


def diagnosis_failures_left_behind(ledger_path=None, now=None):
    """One row when `fleet diagnose` has failed its last FAIL_STREAK runs.

    A scheduled agent that fails every night is otherwise invisible: it writes no
    diagnosis, and its exit code reaches nobody. An aborted run is counted as a
    failure and names itself as one in the row text — see _outcomes().

    Behind the kill-switch FILE, but NOT behind _silence_is_a_choice: these failures
    were OBSERVED, and a manual run fails the same way an installed one does. Gating
    this row on installation hid three real failures in a row on a machine where the
    launchd job is not installed — which is the state of this machine today.
    """
    if diagnose_ledger.DISABLED_PATH.exists():
        return []
    outcomes = _outcomes(diagnose_ledger.read_ledger(ledger_path), now=now)
    streak = diagnose_ledger.FAIL_STREAK
    if len(outcomes) < streak or any(event != "error" for event, _ in outcomes[-streak:]):
        return []
    run = 0
    for event, _ in reversed(outcomes):
        if event != "error":
            break
        run += 1
    last_error = outcomes[-1][1][:120]
    return [left_behind(
        "diagnosis-agent",
        "diagnosis agent failed %d runs in a row: %s" % (run, last_error),
        count=run,
        # `--dry-run` ON PURPOSE, unlike the diagnose-not-run row below. This row says
        # the agent failed its last FAIL_STREAK runs, so the next step is to read what
        # it WOULD attempt, not to pay for another failure. A fix clears this row, not
        # a run.
        fix_command="python3 %s --dry-run" % (REPO_ROOT / "scripts" / "fleet" / "diagnose.py"))]


STALE_DIAGNOSE_AFTER_DAYS = 2


def _silence_is_a_choice(job):
    """Why silence from a paid job must NOT become a row, or None.

    A row the owner cannot clear is worse than no row at all: the documented kill
    switch does not remove it, waiting.piling_block() renders these rows with no
    defer control, and since the land gate's first round a bare `fleet schedule
    install` arms no paid job. So an off or absent job is a DECISION, and the
    page says nothing about it.
    """
    # The FILE only, never diagnose_ledger.disabled_reason(). That function also reads
    # FLEET_DIAGNOSE=off, which is a per-shell override for a manual run — and a shell
    # variable set in the terminal that renders the page removed the paid-job rows
    # while the launchd job, which never sees it, kept spending. The switch that stops
    # a SCHEDULED job is the file, so the file is what this may read.
    if diagnose_ledger.DISABLED_PATH.exists():
        return "disabled by %s" % diagnose_ledger.DISABLED_PATH
    if not schedule.installed(job):
        return "%s is not installed" % job
    return None


def diagnose_not_run_left_behind(ledger_path=None, now=None):
    """One row when `fleet diagnose` looks silent: no `started` row has EVER
    been written, or the newest one is more than STALE_DIAGNOSE_AFTER_DAYS old.

    See collect_left_behind's docstring, item 4, for why ledger silence itself is the
    signal rather than a bug to fix around.
    """
    if _silence_is_a_choice("fleet-diagnose"):
        return []
    now = now or diagnose_ledger.now_utc()
    # The REAL command, not `--dry-run`: a dry run returns before the reservation
    # (diagnose.py, after the eligibility screen) and writes no `started` row, so it
    # left this row standing on the next snapshot. A row must hand over a command
    # that clears it. The job is installed, so the cap already bounds the spend.
    # One limit, accepted: in a terminal that exports FLEET_DIAGNOSE=off this command
    # refuses, because the variable is a per-shell override for a manual run. The row
    # is correct — it speaks for the scheduled job, which never reads that variable.
    # The snapshot refresh comes FIRST because the diagnosis refuses a snapshot over
    # 26 hours old and writes no row when it does. A page rendered from a stale
    # snapshot shows this row, and `diagnose.py` alone then refuses for a reason the
    # row does not name — so the command could not clear the row it was offered for.
    fleet_dir = REPO_ROOT / "scripts" / "fleet"
    fix = "%s snapshot && python3 %s" % (fleet_dir / "fleet", fleet_dir / "diagnose.py")
    # `checked` counts as proof the job ran. A healthy day has nothing to diagnose and
    # so writes no `started` row; reading `started` alone said "diagnosis has never
    # run" about a job that ran every day, and offered a command that could not clear
    # it. Both events mean the job woke up and did its work.
    ran = [row for row in diagnose_ledger.read_ledger(ledger_path)
           if row.get("event") in ("started", "checked")]
    if not ran:
        return [left_behind("diagnose-not-run", "diagnosis has never run", fix_command=fix)]
    newest = max((diagnose_ledger.parse_ts(row.get("ts")) or _EPOCH) for row in ran)
    age_days = (now - newest).total_seconds() / 86400
    if age_days <= STALE_DIAGNOSE_AFTER_DAYS:
        return []
    date = newest.date().isoformat() if newest != _EPOCH else "an unknown date"
    return [left_behind("diagnose-not-run",
                         "diagnosis has not run since %s (%d days ago)" % (date, int(age_days)),
                         fix_command=fix)]
