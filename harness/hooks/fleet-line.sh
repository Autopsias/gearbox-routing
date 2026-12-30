#!/usr/bin/env bash
# fleet-line.sh — SessionStart line for the First Mate fleet dashboard.
#
# Reads the LAST snapshot only (~/.gearbox-state/fleet/snapshot.json) — never collects,
# so this stays well under the 200ms session-start budget. jq is not assumed
# present; read with python3's stdlib json module.
#
# Never exits non-zero and never prints to stderr on a read/parse failure:
# stderr is not read at session start, so a silent exit would hide the
# problem. A DISK line comes first when less than 50 GB is free (owner decision
# 2026-12-22), then the update job, then TODAY (the number of open questions of
# Run Board, open_count.py). Then the snapshot: missing/unreadable/old, then a
# failed collector.
set -u
export BOARD_LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts/run_board" && pwd 2>/dev/null)"
python3 - <<'PY'
import json
import os
import sys
from datetime import datetime, timezone


def emit(line):
    if line:
        print(line)
    sys.exit(0)


try:
    st = os.statvfs(os.path.expanduser("~"))
    free = float(os.environ.get("FLEET_LINE_FREE_GB") or st.f_bavail * st.f_frsize / 1e9)
    if free < 50:
        print("DISK: only %d GB free — run /mac-disk-audit; plan sessions do not start below 30 GB" % free)
except (OSError, ValueError):
    pass  # the fleet line must still print

try:
    with open(os.path.expanduser("~/.gearbox-state/gearbox-update/status.json"), encoding="utf-8") as f:
        since = {k: datetime.fromisoformat(t) for k, t in json.load(f)["since"].items()}
    lasting = {k: t for k, t in since.items() if (datetime.now(timezone.utc) - t).total_seconds() > 3600}
    if lasting:
        print("GEARBOX: the update job fails at %s since %s — read ~/.gearbox-state/gearbox-update/status.json"
              % (", ".join(sorted(lasting)), min(lasting.values()).astimezone().strftime("%d %b %H:%M")))
except (OSError, ValueError, KeyError, TypeError, AttributeError):
    pass  # no job on this machine, or a status of an older job

sys.path.insert(0, os.environ.get("BOARD_LIB", ""))
try:
    import open_count
    today = open_count.line()
    if today:
        print(today)
except Exception:  # the lines below must still print
    print("TODAY: the page does not run — start it: ~/.claude/scripts/run-board")

path = os.path.expanduser("~/.gearbox-state/fleet/snapshot.json")
if not os.path.exists(path):
    emit("FLEET: no snapshot — run fleet")

try:
    with open(path, encoding="utf-8") as f:
        snap = json.load(f)
    failures = snap["collector_failures"]
    if not (isinstance(failures, list) and all(isinstance(f, str) for f in failures)):
        raise ValueError("collector_failures is not a list of names")
    age_h = (datetime.now(timezone.utc)
             - datetime.fromisoformat(snap["generated_at"])).total_seconds() / 3600
except Exception:
    emit("FLEET: snapshot unreadable — run fleet")

if age_h > 3:
    emit("FLEET: snapshot is %dh old — run fleet" % int(age_h))

if failures:
    emit("FLEET: collector failed (%s) — the data is not complete, run fleet status"
         % ", ".join(failures))
PY
