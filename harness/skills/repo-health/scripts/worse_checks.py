"""Book one follow-up for each check that got worse between saved weekly snapshots."""
import json
import re
import shlex
import subprocess
import sys
from datetime import date
from pathlib import Path

from common import parse_json
from external_results import state_lock

# Same relative place in the repo and in ~/.claude.
FOLLOWUP = Path(__file__).resolve().parents[3] / "scripts" / "followup.py"
LEVELS = {"pass": 0, "na": 0, "warn": 1, "fail": 2}
SNAPSHOT_RE = re.compile(r"\d{4}-\d{2}-\d{2}\.json")
ID_RE = re.compile(r"[\w.-]+")  # the id goes into a shell command in the check text
QUIET_DAYS = 28  # a check that moves around its limit must not fill the list


def open_events(hd):
    """(events still open, errors). An event is one rise in level that has not come back down."""
    last, events, errors = {}, [], []
    for path in sorted(p for p in hd.glob("*.json") if SNAPSHOT_RE.fullmatch(p.name)):
        try:
            data = parse_json(path.read_text(encoding="utf-8", errors="replace"), want=dict)
        except OSError as exc:
            errors.append(f"cannot read snapshot {path}: {exc}")
            continue
        if data is None or not isinstance(data.get("checks"), list):
            errors.append(f"invalid scorecard JSON: {path}")
            continue
        for row in data["checks"]:
            cid, status = (row.get("id"), row.get("status")) if isinstance(row, dict) else (None, None)
            if isinstance(row, dict) and not (isinstance(status, str) and status in LEVELS):
                continue  # pending and unknown are not measurements
            if not (isinstance(status, str) and isinstance(cid, str) and ID_RE.fullmatch(cid)):
                errors.append(f"row not compared, bad check id {cid!r}: {path}")
                continue
            level = LEVELS[status]
            events = [e for e in events if e["id"] != cid or level > e["old_level"]]
            if cid in last and level > LEVELS[last[cid][1]]:
                old_date, old = last[cid]
                events.append({"id": cid, "date": path.stem, "status": status, "path": path,
                               "old_date": old_date, "old": old, "old_level": LEVELS[old]})
            last[cid] = (path.stem, status)
    return events, errors


def _followup(*args):
    r = subprocess.run([sys.executable, str(FOLLOWUP), *args], capture_output=True, text=True, timeout=60)
    if r.returncode:
        cause = (r.stderr.strip() or "(no message)").splitlines()[-1]
        raise RuntimeError(f"followup.py {args[0]} exit {r.returncode}: {cause}")
    return r.stdout


def _already_booked(items, prefix, event_date):
    for item in items:
        key = item.get("key") or ""
        if key.startswith(prefix):
            try:
                other = date.fromisoformat(key[len(prefix):])
            except ValueError:
                continue
            if abs((other - date.fromisoformat(event_date)).days) <= QUIET_DAYS:
                return True
    return False


def book(hd, checkout):
    """Book every open event that has no entry yet. Returns error strings (empty = all booked)."""
    with state_lock(hd / "history.lock"):
        events, errors = open_events(hd)
        if not events:
            return errors
        try:
            items = json.loads(_followup("list", "--all", "--json"))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            return errors + [f"cannot read the follow-up list: {exc}"]
        for e in events:
            # The full path, not the folder name: two repos named alike must not suppress each other.
            prefix = f"health-worse:{checkout}:{e['id']}:"
            if _already_booked(items, prefix, e["date"]):
                continue
            key = prefix + e["date"]
            show = f"jq {shlex.quote(f'.checks[] | select(.id==\"{e['id']}\")')} {shlex.quote(str(e['path']))}"
            check = (
                f"{e['id']} was {e['old']} on {e['old_date']} and {e['status']} on {e['date']}. "
                f"Show the row with the command on the next line.\n{show}\n"
                "Find the cause and propose a fix. Change nothing."
            )
            try:
                print(_followup("add", f"--title={checkout.name}: health check {e['id']} got worse",
                                f"--due={date.today().isoformat()}", f"--repo={checkout}",
                                f"--check={check}", f"--key={key}").strip())
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                errors.append(f"not booked {e['id']} ({e['date']}): {exc}")
                continue
            items.append({"key": key})
    return errors
