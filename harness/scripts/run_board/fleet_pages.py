"""The First Mate pages at Today's address: Money, Repositories, one per repository, and Follow-ups with its buttons.

`fleet render` writes the pages in ~/.gearbox-state/fleet/site. This module maps an address to one of those files,
builds the site again when the code is newer than it, and takes the one click these pages have.
"""
import base64
import contextlib
import hashlib
import io
import re
import sys
import threading
import time
import traceback
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
FLEET = SCRIPTS / "fleet"
sys.path[:0] = [p for p in (str(FLEET), str(SCRIPTS)) if p not in sys.path]
import followup  # noqa: E402
import followup_actions  # noqa: E402
import render  # noqa: E402
from today import append, ident  # noqa: E402

SITE = Path.home() / ".gearbox-state" / "fleet" / "site"
SNAPSHOT = SITE.parent / "snapshot.json"
NAMES = {"/money": "costs.html", "/repositories": "index.html", "/followups": "followups.html"}
KEYS = {"answer": "done", "move": "move", "drop": "drop"}
NO_SITE = (b"<!doctype html><meta charset=utf-8><p>This page is not built yet. "
           b"The hourly job builds it, or run: python3 ~/.claude/scripts/fleet/snapshot.py</p>")
LOCK = threading.RLock()                                # one build and one click at a time


def page(path):
    """The file of this address, or None when the address is none of ours. A missing page gives NO_SITE."""
    name = NAMES.get(path)
    if path.startswith("/project/"):
        folder, wanted = SITE / "project", path[len("/project/"):]
        # Only a name of the list: no address reaches another file.
        name = "project/" + wanted if folder.is_dir() and wanted in (p.name for p in folder.glob("*.html")) else None
    if not name:
        return None
    if stale():
        build()
    return (SITE / name).read_bytes() if (SITE / name).is_file() else NO_SITE


def stale():
    """A source file of the pages is newer than the page. Each build writes index.html."""
    built = SITE / "index.html"
    sources = [*FLEET.glob("*.py"), *(FLEET / "assets").glob("*.*")]
    return not built.is_file() or built.stat().st_mtime < max(p.stat().st_mtime for p in sources)


def build():
    """Write the site again. -> an error text, or None; the old pages stay when it fails."""
    with LOCK:
        try:
            with contextlib.redirect_stdout(io.StringIO()):     # render prints the paths that it wrote
                render.main(["--snapshot", str(SNAPSHOT), "--out", str(SITE)])
        except Exception as problem:  # noqa: BLE001 — a page that is old is better than no page
            traceback.print_exc()
            return "%s: %s" % (type(problem).__name__, problem)
    return None


def policy():
    """Only our two inline scripts can run. The hashes come from the source files, never from a page on disk."""
    shell = (FLEET / "assets" / "base.html").read_text(encoding="utf-8")
    shell = shell.replace("__SCRIPT__", (FLEET / "assets" / "app.js").read_text(encoding="utf-8"))
    hashes = " ".join("'sha256-%s'" % base64.b64encode(hashlib.sha256(block.encode()).digest()).decode()
                      for block in re.findall(r"<script>(.*?)</script>", shell, re.S))
    return ("default-src 'none'; script-src %s; style-src 'self' 'unsafe-inline'; font-src 'self' data:; "
            "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" % hashes)


def click(body, picks):
    """One button of the Follow-ups page -> (http code, answer). Only a change that the ledger took is recorded: a
    refused date or text must leave no line that reads as the owner's word."""
    op, number, text = body.get("op"), body.get("id"), body.get("text")
    if op not in KEYS or not isinstance(number, str) or not re.fullmatch(r"[0-9a-f]{6}", number) or not (isinstance(text, str) and text.strip()):
        return 400, {"error": "nothing sent", "detail": followup_actions.ASK.get(str(op), "load the page again")}
    with LOCK:
        try:
            item = next((i for i in followup.load() if i["id"] == number), None)
            if item is None or item["status"] not in (followup.OPEN, followup.NEEDS_YOU):
                return 409, {"error": "this item is no longer open in the ledger, refresh"}
            if op == "answer" and item["status"] == followup.NEEDS_YOU:
                return 409, {"error": "Answer it on Today"}
            if body.get("seen") != followup.mark(item):     # the page is older than the item, so it can hide a question
                with contextlib.suppress(OSError, ValueError, KeyError):    # nothing changed: the hourly job builds it too
                    followup_actions.refresh(SNAPSHOT)
                    build()
                return 409, {"error": "this item changed after the page was built, load the page again"}
            code, out = followup_actions.page_followup(SNAPSHOT, body, seen=item)
        except Exception as error:  # noqa: BLE001 — in doubt, record no owner word
            traceback.print_exc()
            return 500, {"error": "Not sure that the change is saved. Load the page again to see it. %s: %s" % (type(error).__name__, error)}
        if code != 200:
            return code, out
        problem = out.pop("stale", None)
        try:
            record(picks, "followup-" + number, KEYS[op], text.strip(), str(item["title"]))
        except Exception as error:  # noqa: BLE001 — the change is saved, so say what is missing
            traceback.print_exc()
            problem = "Your answer is not in the record. %s: %s" % (type(error).__name__, error)
        problem = build() or problem
        if problem:
            out["stale"] = "The change is saved, but this page is old. " + problem
        return code, out


def record(picks, card, key, said, title):
    """The same line that a click on Today leaves, so `owner_word.py "pick <id>"` proves or refuses it."""
    now = time.time()
    line = {"id": ident(card, key, now), "ts": now, "card": card, "key": key, "option": said, "note": "", "title": title,
            "tab": None, "session": "", "source": "Follow-up " + card.rsplit("-", 1)[1], "delivered": True}
    append(picks, line)
