"""The Follow-ups page's buttons: answer (or done), move, drop -> (http code, json).

Run Board calls page_followup for a POST /followup.
It writes the ledger only through followup.py's own commands (they lock the file),
then puts the fresh ledger rows and alerts into the snapshot, so the re-rendered
page shows the change at once instead of after the next hourly snapshot.
"""
import contextlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import collect_followups
import followup
import render  # its write, not snapshot.py's: that one needs jsonschema, which the board has not
from alert_key import alert_key

OPS = ("answer", "move", "drop")
MAX_TEXT = 2000
ASK = {"answer": "write your answer (for example A1) or what you found",
       "move": "pick the new date", "drop": "write why you drop it"}


def argv_for(item, op, text):
    if op == "move":
        return ["defer", item["id"], "--to", text]
    if op == "drop":
        return ["drop", item["id"], "--why", text]
    said = ("The operator chose: " if item["status"] == followup.NEEDS_YOU else "The operator: ") + text
    return ["close", item["id"], "--result", (item["result"] + " " + said).strip()]


def refresh(snapshot_path):
    """Put the ledger's rows and alerts of now into the snapshot."""
    snap_file = Path(snapshot_path)
    part = collect_followups.collect({})
    # Read and write under one lock, or an hourly snapshot written in between is lost.
    with render.state_lock(snap_file):
        _merge(snap_file, part)


def _merge(snap_file, part):
    snap = json.loads(snap_file.read_text(encoding="utf-8"))  # decode-ok: each caller catches it
    snap["followups"] = part["followups"]
    old, seen = snap.get("alerts", []), {}
    for a in (a for a in old if a.get("source") == "followup"):
        seen.setdefault(alert_key(a), []).append(a.get("first_seen"))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for a in part["alerts"]:                      # the schema requires first_seen: keep the age of the same alert
        a["first_seen"] = (seen.get(alert_key(a)) or [None]).pop(0) or now
    snap["alerts"] = [a for a in old if a.get("source") != "followup"] + part["alerts"]
    render.write(snap_file.parent, snap_file.name, json.dumps(snap, indent=1, ensure_ascii=False))


def page_followup(snapshot_path, body, seen=None):
    op, ident, text = body.get("op"), body.get("id"), body.get("text")
    if op not in OPS:
        return 400, {"error": "op must be one of: " + ", ".join(OPS)}
    if not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{6}", ident):
        return 400, {"error": "id must be the 6-character ledger id"}
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        return 400, {"error": "nothing sent", "detail": ASK[op]}
    item = seen or next((i for i in followup.load() if i["id"] == ident), None)     # `seen`: the item as the caller read it
    if item is None or item["status"] not in (followup.OPEN, followup.NEEDS_YOU):
        return 409, {"error": "this item is no longer open in the ledger, refresh"}
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            # followup.py compares the item again under the ledger's lock: the runner can write a question at this moment
            followup.main([*argv_for(item, op, text.strip()), "--seen", json.dumps([item.get(k) for k in followup.SEEN])])
    except SystemExit as e:
        return 400, {"error": "followup.py refused", "detail": str(e.code or out.getvalue()).strip()}
    done = {"op": op, "id": ident, "said": out.getvalue().strip()}
    try:                                            # the ledger took the change: a later failure only makes the page old
        refresh(snapshot_path)
    except Exception as problem:  # noqa: BLE001 — the answer must say that the change is saved
        done["stale"] = "%s: %s" % (type(problem).__name__, problem)
    return 200, done
