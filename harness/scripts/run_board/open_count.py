"""Today's number in a file, for the lines that name it: hooks/fleet-line.sh and `fleet status`.

The server writes it (board_server.py); the two lines only read it. The number is the one that the page shows. A file that
is old or missing means that the page does not run. The session hook imports this file at each start, so keep it small.
"""
import json
import os
import threading
import time
import traceback
from pathlib import Path

PATH = Path.home() / ".gearbox-state" / "run-board" / "open.json"
OLD_S = 3600
DOWN = "TODAY: the page does not run — start it: ~/.claude/scripts/run-board"
LOCK = threading.Lock()                 # an older number must not land after a newer one


def write(path, today):
    """Whole or not at all. A failure is printed and never breaks a read or a click: the file then gets old."""
    with LOCK:
        try:
            if not today.facts["read_at"]:          # nothing is read yet, so there is no number
                return
            tmp = path.with_name(path.name + ".tmp")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"open": today.state()["waiting"], "at": today.facts["read_at"]}), encoding="utf-8")  # single-writer: the Run Board server, under LOCK
            os.replace(tmp, path)                   # single-writer: the Run Board server
        except Exception:  # noqa: BLE001 — whatever broke, the old file stays and ages
            traceback.print_exc()


def line(path=PATH):
    """The line about Today, or None when nothing waits."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))  # decode-ok: every failure is the same answer
        number, at = found["open"], float(found["at"])
        if type(number) is not int or time.time() - at > OLD_S:
            return DOWN
        clock = time.strftime("%H:%M", time.localtime(at))
    except Exception:  # noqa: BLE001 — a missing or damaged file
        return DOWN
    return "TODAY: %d %s for you (%s)" % (number, "waits" if number == 1 else "wait", clock) if number else None
