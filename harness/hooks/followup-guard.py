#!/usr/bin/env python3
"""PreToolUse(CronCreate): refuse a one-shot timer due more than 6 h ahead.

A CronCreate timer lives only in its session. Measured over 30 days:
one-shot timers due within 6 h were lost 4% of the time (73 of 1,651), later ones
40% (70 of 174). The refusal names scripts/followup.py, whose ledger outlives the
session and whose daily runner does the check. Recurring timers are in-session
polls and pass. Never blocks on its own error (a broken guard must not stop work).
"""
import json
import sys
from datetime import datetime, timedelta

LIMIT = timedelta(hours=6)
CMD = 'python3 ~/.claude/scripts/followup.py add --title "<short name>" --due YYYY-MM-DD[THH:MM] --check "<what to run; what done means>" --waits-for "<what does not exist yet, who makes it>" --repo <repo path>'


def fire_time(cron, at):
    """Next local fire time of a cron that pins minute, hour, day and month; else None."""
    f = cron.split()
    if len(f) != 5 or not all(x.isdigit() for x in f[:4]):
        return None
    mi, h, d, mo = map(int, f[:4])
    for year in (at.year, at.year + 1):
        try:
            t = datetime(year, mo, d, h, mi)
        except ValueError:
            return None
        if t >= at - timedelta(minutes=1):
            return t
    return None


def verdict(tool_input, at=None):
    at = at or datetime.now()
    if tool_input.get("recurring", True) is not False:
        return None
    t = fire_time(str(tool_input.get("cron", "")), at)
    if t is None or t - at <= LIMIT:
        return None
    if t.year > at.year and (t.month, t.day) == (at.month, at.day):
        return ("%s already passed today (it is now %s local), so this timer would first fire next year. "
                "Pick a later minute, or book it in the follow-up ledger: %s"
                % (t.strftime("%H:%M"), at.strftime("%H:%M"), CMD))
    return ("This timer is due %s, more than 6 hours ahead, and dies when this session ends "
            "(40%% of such timers were lost in 30 days). Book it in the follow-up ledger instead; "
            "a daily runner does the check and Today (http://127.0.0.1:8790/) shows the result: %s" % (t.strftime("%Y-%m-%d %H:%M"), CMD))


def main():
    try:
        ev = json.loads(sys.stdin.read() or "{}")
        reason = verdict(ev.get("tool_input") or {}) if ev.get("tool_name") == "CronCreate" else None
    except Exception:  # noqa: BLE001 — fail open: see docstring
        return 0
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
