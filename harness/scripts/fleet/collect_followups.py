"""Follow-ups: the ledger of scripts/followup.py, for First Mate.

Two outputs. `followups` carries every open or waiting item, plus items closed in
the last 14 days, for the Follow-ups page. `alerts` carries one act alert per item
that waits on the owner (so it counts in "need you" and can be deferred like any
card), and one warn alert per open item more than a day past due, which means the
daily runner did not run (the Mac was off, Orca was closed, or the runner failed).
When items are late and the runner has not finished for over a day, one act alert
says so and names the usual cause: the Claude login the runner uses has expired.
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # scripts/, for followup.py
import followup  # noqa: E402

KEEP_CLOSED_DAYS = 14
RUNNER_STALE = timedelta(hours=26)
RUNNER_ID = "<your-runner-id>"  # the Orca automation that runs the follow-ups each day (`orca automations list`)


def alert(severity, text, fix_command, repo):
    rec = {"source": "followup", "severity": severity, "text": text, "fix_command": fix_command}
    return {**rec, "repo": repo} if repo else rec


def collect(config, at=None):
    at = at or followup.now()
    items = followup.load()
    shown, alerts = [], []
    for i in items:
        closed = i.get("closed") or ""
        if i["status"] in (followup.OPEN, followup.NEEDS_YOU) or (
                closed and datetime.fromisoformat(closed) >= at - timedelta(days=KEEP_CLOSED_DAYS)):
            shown.append(i)
        repo = Path(i["repo"]).name if i.get("repo") else ""
        if i["status"] == followup.NEEDS_YOU:
            alerts.append(alert(
                "act", "Follow-up %s (%s): %s Your call: %s" % (i["id"], i["title"], i["result"], i["needs_you"]),
                "python3 ~/.claude/scripts/followup.py close %s --result '<your pick>'" % i["id"], repo))
        elif followup.is_due(i, at - timedelta(days=1)):
            alerts.append(alert(
                "warn", "Follow-up %s (%s) was due %s and has not run." % (i["id"], i["title"], i["due"]),
                "python3 ~/.claude/scripts/followup.py due", repo))
    late = sum(a["severity"] == "warn" for a in alerts)
    last = followup.last_run()
    if late and (last is None or last < at - RUNNER_STALE):
        alerts.append(alert(
            "act", "The daily follow-up runner has not finished since %s, and %d checks are late. "
            "The usual cause: the Claude login it uses expired (or Orca was closed). Log in again in "
            "an Orca terminal, then start the runner." % (last.isoformat(" ") if last else "it was set up", late),
            "claude auth login && orca automations run --id " + RUNNER_ID, ""))
    shown.sort(key=lambda i: followup.parse_due(i["due"]))
    return {"followups": shown, "alerts": alerts}
