#!/usr/bin/env python3
"""Run Board: two local views. "Today": what waits for the owner, and how the plans go (today.py).
"Test runs": every test run and CI run on this Mac and on AWS, now.

    scripts/run-board --open

"Projects": every project with its plans, requirements, prototypes and documents (project_facts.py), read only.

It also shows the First Mate pages (fleet_pages.py): /money, /repositories and /followups.

A click can start a tab for a job that nobody does (POST /start, start_tab.py), and it can change four things: an item of the follow-up ledger (POST /followup), the owner's order of the runs that WAIT (queue_line.click), the
owner's pick on an open question, which the coordinator passes on (Today.pick), and the coordinator
that works behind the page (coordinator.py). No click starts, stops or changes a test run that works. The server listens on 127.0.0.1 only and refuses
a foreign Host header (a DNS rebinding guard); a click also needs this page's own Origin and the
token that each start of the server puts in the page. GitHub is asked only while somebody looks at
the page; the Mac is scanned all the time, slowly when nobody looks, because the usual times and
sizes come from those scans.
"""
import argparse
import errno
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import webbrowser
from urllib.parse import unquote
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cos_brief  # noqa: E402
import fleet_pages  # noqa: E402
import local_runs  # noqa: E402
import open_count  # noqa: E402
import plan_view  # noqa: E402
import queue_line  # noqa: E402
from ci_runs import CiRuns  # noqa: E402
from coordinator import Coordinator  # noqa: E402
from history import History  # noqa: E402
from project_answers import Answers  # noqa: E402
from project_facts import Projects  # noqa: E402
from start_tab import Starts, copy_launch  # noqa: E402
from today import Today  # noqa: E402

import safe_json as sj  # noqa: E402 — history puts its folder on the path
from owner_word import LEDGER  # noqa: E402

PORT = 8790
STORE = Path.home() / ".gearbox-state" / "run-board" / "history.json"
WATCHED_S = 30                        # a page asked for the state this short ago: somebody looks
SCAN_S, IDLE_SCAN_S = 2, 15
FINISHED_ROWS = 60
RELOAD_S = 20
MAX_BODY = 9000                       # 2000 characters of the owner's words, also with accents
TODAY_S = 6                           # between two reads of the tabs, when nobody writes about a question
NEWS_S = 0.4                          # the owner answers in a tab: the page looks this often for new words there
UNSEEN_S = 600                        # with nobody at the page: the session line shows Today's number (open_count.py), also when the coordinator reads nothing
TOTAL_GB = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30      # as Apple names it: 24 GB
FONTS = HERE.parent / "fleet" / "assets" / "fonts"
FILES = {"/": (HERE / "today.html", "text/html; charset=utf-8"),
         "/runs": (HERE / "page.html", "text/html; charset=utf-8"),
         "/today.css": (HERE / "today.css", "text/css; charset=utf-8"),
         "/message.js": (HERE / "message.js", "text/javascript; charset=utf-8"),
         "/today.js": (HERE / "today.js", "text/javascript; charset=utf-8"),
         "/projects.css": (HERE / "projects.css", "text/css; charset=utf-8"),
         "/projects.js": (HERE / "projects.js", "text/javascript; charset=utf-8"),
         "/viewer.css": (HERE / "viewer.css", "text/css; charset=utf-8"),
         "/viewer.js": (HERE / "viewer.js", "text/javascript; charset=utf-8"),
         "/board.css": (HERE / "board.css", "text/css; charset=utf-8"),
         "/board.js": (HERE / "board.js", "text/javascript; charset=utf-8"),
         **{"/fonts/%s.woff2" % name: (FONTS / ("%s.woff2" % name), "font/woff2")
            for name in ("bricolage-grotesque", "figtree", "jetbrains-mono")}}
EVALUATIONS = "Model evaluations"


def group_evaluations(runs):
    """Model trials start many short test runs at once: show each session's trials as one run.
    Works for the runs of now and for the ended ones, never for a mix."""
    out, groups = [], {}
    for run in runs:
        if run["repo"] == EVALUATIONS:
            groups.setdefault(run["session"] or "", []).append(run)
        else:
            out.append(run)
    for session, members in groups.items():
        members.sort(key=lambda r: r["started_at"] or r["queued_at"])
        ends = [r["eta"] for r in members]
        jobs = [{"steps": [], "url": None, "machine": None, "name": r["title"],
                 **{k: r.get(k) for k in ("state", "place", "queued_at", "started_at", "finished_at", "eta")}} for r in members]
        out.append({**members[0], "id": "trials-" + session, "jobs": jobs, "output": {},
                    "title": "1 test of model trials" if len(jobs) == 1 else "%d tests of model trials" % len(jobs),
                    "command": None, "folder": None, "usual": None, "progress": None, "eta": max(ends) if all(ends) else None,
                    "finished_at": max((r.get("finished_at") or 0 for r in members)) or None,
                    "used_gb": sum(r.get("used_gb") or 0 for r in members), "used_cores": sum(r.get("used_cores") or 0 for r in members)})
    return out


def fold_repeats(runs):
    """An ended Mac run that a session repeated (the same test, the same result) is one row with a count."""
    rows = {}
    for run in runs:                        # newest first, so the newest run keeps its times
        key = (run["repo"], run["title"], run["session"], run["state"]) if run["place"] == "mac" and "jobs" not in run else run["id"]
        rows.setdefault(key, {**run, "times": 0})["times"] += 1
    return list(rows.values())


def join_ci(local, live):
    """A test that a CI job started on a Mac runner belongs to that job, not to the list."""
    machines = [j["machine"] for r in live for j in r["jobs"] if j["machine"] and j["state"] == "running"]
    return [r for r in local if not (r["ci_runner"] and any(m.startswith(r["ci_runner"]) for m in machines))]


class Board:
    def __init__(self, store=STORE, ledger=LEDGER, today=None):
        self.history = History(store, local_runs.past_queue_durations())
        self.local, self.ci = local_runs.LocalRuns(self.history), CiRuns(self.history)
        self.mac_runs, self.scanned_at, self.senders, self.spaces, self.slow_at = [], None, {}, {}, 0
        self.seen, self.today, self.today_seen = 0.0, today or Today(), 0.0
        self.open_file, self.today.counted = store.parent / open_count.PATH.name, self.count
        self.coordinator = Coordinator(self.today, ledger)
        self.today.ordered = self.coordinator.directions
        self.starts = Starts(self.today, self.coordinator)
        self.projects = Projects(self.today)
        self.answers, self.today.more = Answers(self.projects, self.today, self.starts), self.projects.now
        self.problem, self.scanning = {}, threading.Lock()
        self.token = secrets.token_urlsafe(32)          # in memory only; also tells an open page that the server is new

    def watched(self):
        return time.time() - self.seen < WATCHED_S

    def count(self):
        """Write Today's number: after each read of the tabs and after each click."""
        open_count.write(self.open_file, self.today)

    def due(self):
        """True when the tabs must be read: somebody looks, or the last read is old (also once at the start)."""
        return time.time() - self.today_seen < WATCHED_S or time.time() - (self.today.facts["read_at"] or 0) > UNSEEN_S

    def rest(self):
        """Wait until the tabs must be read again: TODAY_S, or less when somebody wrote about a question. Returns the seconds that are left to wait."""
        end = time.time() + TODAY_S
        while self.due() and time.time() < end:
            if self.today.news():
                return 0
            time.sleep(NEWS_S)
        return 0 if self.due() else 0.5

    def scan_mac(self):
        with self.scanning:                         # a click scans too
            self.mac_runs = self.local.scan()
            self.scanned_at = time.time()
        if time.time() - self.slow_at > 20:         # facts that change slowly
            self.senders = {k: self.local.sender(v) for k, v in local_runs.remote_index().items()}
            self.slow_at = time.time()

    def read_owners(self):
        if self.watched():
            self.spaces = local_runs.branch_owners()

    def loop(self, name, work, pause):
        """Run `work` for ever. A failure is shown on the page and the loop goes on."""
        while True:
            try:
                work()
                self.problem.pop(name, None)
            except Exception as problem:  # noqa: BLE001 — a dead loop would leave a page that looks calm and is wrong
                self.problem[name] = "%s: %s" % (type(problem).__name__, problem)
                traceback.print_exc()
            time.sleep(pause())

    def start(self):
        fleet_pages.build()                         # a page on disk can be older than this code
        mac = (self.scan_mac, lambda: SCAN_S if self.watched() else IDLE_SCAN_S)
        ci = (lambda: self.ci.tick() if self.watched() else None, lambda: 0.5)
        owners = (self.read_owners, lambda: 120 if self.spaces else 3)      # up to 6 s of git, so in its own loop
        today = (lambda: self.read_today() if self.due() else None, self.rest)
        boss = (self.coordinator.tick, lambda: 5 if self.problem.get("coordinator") else 0)       # a tick waits for itself
        threading.Thread(target=self.projects.read, daemon=True).start()      # so that the first look does not wait
        for name, (work, pause) in {"mac": mac, "ci": ci, "owners": owners, "today": today, "coordinator": boss}.items():
            threading.Thread(target=self.loop, args=(name, work, pause), daemon=True).start()

    def click(self, body):
        """The owner changed the order of the line. Returns an error text, or None."""
        problem = queue_line.click(body.get("action"), body.get("ticket"), self.mac_runs)
        self.scan_mac()                             # the answer already shows the new order
        return problem

    def pick(self, body):
        """An answer to an item of a project, or to any other question of Today. Returns an error text, or None."""
        card = self.projects.item(body.get("card"))
        return self.answers.pick(card, body) if card else self.today.pick(body)

    def read_today(self):
        self.today.read()
        self.starts.sync()

    def reread(self):
        try:
            self.today.read()                       # it writes the number too
        except Exception:  # noqa: BLE001 — the click is saved; the loop reads again
            traceback.print_exc()

    def today_state(self):
        self.today_seen = time.time()
        return {**self.starts.state(self.today.state()), "server": self.token[:8], "problem": self.problem.get("today"),
                "boss": {**self.coordinator.state(), "problem": self.problem.get("coordinator")}}

    def _mac(self):
        """How full this Mac is, with the measure that the queue uses, and who fills it."""
        used = {name: {"gb": round(gb, 1), "cores": round(cores, 1)} for name, (gb, cores) in self.local.used.items()}
        return {"load": round(os.getloadavg()[0], 1), "cores": os.cpu_count(), "total_gb": round(TOTAL_GB), "scanned_at": self.scanned_at,
                "used": used, "apps": self.local.apps, **self.local.limits}

    def _owner(self, run):
        """Which session, space and plan a CI run belongs to: from cirun's ledger, else its branch."""
        found = self.senders.get(run["run_id"]) or self.spaces.get((run["repo"].lower(), run["branch"])) or {}
        run.update({k: v for k, v in found.items() if v})
        return run

    def state(self):
        self.seen = time.time()
        live, done = self.ci.snapshot()
        github = self.ci.health()
        for run in [*live, *done]:
            self._owner(run)
        sent = {r.get("job") for r in [*live, *done]}       # AWS shows these; a second row on the Mac would count them twice
        mac = group_evaluations(join_ci([r for r in self.mac_runs if r.get("why") != "aws" or r["id"] not in sent], live))
        finished = group_evaluations([r for r in self.history.recent() if not r.get("ci_runner")]) + done
        finished.sort(key=lambda r: r["finished_at"], reverse=True)
        return {"now": time.time(), "runs": mac + live, "finished": fold_repeats(finished)[:FINISHED_ROWS], "github": github,
                "mac": self._mac(), "server": self.token[:8],
                "problems": dict(self.problem)}


def code_stamp():
    fleet = fleet_pages.FLEET                       # the board imports from there too
    return max(p.stat().st_mtime for p in (*HERE.glob("*.py"), *fleet.glob("*.py"), *fleet.glob("assets/*.py")))


def reload_when_changed(began):
    """A deploy changes the files under a server that is always on: start again with the new code."""
    while True:
        time.sleep(RELOAD_S)
        if began < code_stamp() < time.time() - RELOAD_S:          # and the copy is complete
            os.execv(sys.executable, [sys.executable, __file__, *(a for a in sys.argv[1:] if a != "--open")])


def project_html(title, body, read_at, token):
    """The body goes in last: words of a specification must not be able to name another gap of the page."""
    page = (HERE / "projects.html").read_text(encoding="utf-8")
    for gap, words in (("token", token), ("read", "%.3f" % read_at), ("mark", hashlib.sha256(body.encode()).hexdigest()[:16]), ("time", time.strftime("%H:%M", time.localtime(read_at))), ("title", escape(title)), ("body", body)):
        page = page.replace("{{%s}}" % gap, words, 1)
    return page.encode()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    board: Board


class Handler(BaseHTTPRequestHandler):
    server: Server  # ty: ignore[invalid-mutable-override]
    server_version = "run-board"

    def log_message(self, format, *args):       # noqa: A002 — the base class names it so; a line each 2 s helps nobody
        pass

    def _send(self, code, body, ctype, policy=None, frame="DENY"):
        self.send_response(code)
        for name, value in (("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                            ("X-Frame-Options", frame), ("X-Content-Type-Options", "nosniff"),
                            ("Content-Security-Policy", policy or "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
                             "connect-src 'self'; img-src 'self' data:; media-src 'self'; frame-src 'self'; object-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")):
            self.send_header(name, value)
        if ctype == "font/woff2":                       # a plan page has no origin of its own (sandbox), and a font needs a leave for that
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, data):
        self._send(code, json.dumps(data).encode(), "application/json")

    def _own_host(self):
        port = self.server.server_address[1]
        if self.headers.get("Host") in ("127.0.0.1:%d" % port, "localhost:%d" % port):
            return True
        self._send(403, b"foreign Host header", "text/plain")
        return False

    def _view_policy(self, ctype, media):
        """Strict CSP for /view/* responses: sandbox every HTML/SVG (opaque origin, never allow-same-origin); keep PDF renderable."""
        if ctype == "application/pdf" or media == "pdf":
            return "default-src 'none'; object-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
        if ctype.startswith("text/html"):
            return ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                    "img-src data:; media-src data:; font-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
        if ctype == "image/svg+xml":
            return "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
        return "sandbox; default-src 'none'; img-src 'self' data:; media-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"

    def _view(self, path):
        """Serve scoped read-only files (COS morning brief, active PLAN.html, project documents/visuals/videos) for the in-page drawer."""
        board = self.server.board
        if path == "/view/cos/latest":
            data = cos_brief.view_html(getattr(board.today, "cos_dir", cos_brief.COS_OPS))
            if data is None:
                return self._send(404, b"No recent COS morning brief available.", "text/plain; charset=utf-8")
            csp = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
            return self._send(200, data, "text/html; charset=utf-8", policy=csp, frame="SAMEORIGIN")
        parts = [unquote(p) for p in path.split("/")[2:]]
        if len(parts) == 3 and parts[0] == "plan":
            repo, plan_name = parts[1], parts[2]
            found = getattr(board.today, "plan_pages", {}).get((repo, plan_name))
            if found is None and hasattr(board.projects, "plan_page"):
                found = board.projects.plan_page(repo, plan_name)
            if not found or not Path(found).is_file():
                return self._send(404, b"Plan page not found.", "text/plain; charset=utf-8")
            csp = self._view_policy("text/html", "iframe").replace("font-src data:", "font-src data: http://%s" % self.headers["Host"])
            return self._send(200, plan_view.page(found), "text/html; charset=utf-8", policy=csp, frame="SAMEORIGIN")
        if len(parts) == 3 and parts[0] == "project" and parts[2].isdigit():
            found = board.projects.view_file(parts[1], int(parts[2])) if hasattr(board.projects, "view_file") else None
            if not found:
                return self._send(404, b"File not found.", "text/plain; charset=utf-8")
            file_path, ctype, media = found
            return self._send(200, file_path.read_bytes(), ctype, policy=self._view_policy(ctype, media), frame="SAMEORIGIN")
        return self._send(404, b"not found", "text/plain")

    def do_GET(self):
        if not self._own_host():
            return None
        path = re.sub(r"[?#].*", "", self.path)
        if path.startswith("/view/"):
            return self._view(path)
        if path == "/state.json":
            return self._json(200, self.server.board.state())
        if path == "/today.json":
            return self._json(200, self.server.board.today_state())
        project = self.server.board.projects.page(path)
        if project is not None:
            return self._send(200, project_html(*project, self.server.board.token), "text/html; charset=utf-8")
        shown = fleet_pages.page(path)
        if shown is not None:
            meta = b'<meta name="board-token" content="%s">' % self.server.board.token.encode()
            return self._send(200, shown.replace(b"</head>", meta + b"</head>", 1), "text/html; charset=utf-8", fleet_pages.policy())
        if path not in FILES:
            return self._send(404, b"not found", "text/plain")
        file, ctype = FILES[path]
        body = file.read_bytes()
        self._send(200, body.replace(b"{{token}}", self.server.board.token.encode()) if file.suffix == ".html" else body, ctype)

    def do_POST(self):
        """One click: on a waiting run {"action": first | hold | release | aws, "ticket": name}, or on an open
        item {"card": id, "seen": its mark, "key": option or "steps": [do | done | skip, ...], "note": text, "confirmed": bool}, or /check with {}: read all tabs now, or /visit with {"card": id} or {"session": id}: show its tab in Orca,
        or /coordinator with {"do": start | pause | resume | stop | order, "text": the owner's words},
        or /followup with {"op": answer | move | drop, "id": ledger id, "text": the owner's words},
        or /start with {"job": id}: start a tab for this job (start_tab.py),
        or /open with {"project": address, "file": its place in the list}: show a file of a project (project_facts.py)."""
        if not self._own_host():
            return None
        if self.path not in ("/order", "/pick", "/check", "/visit", "/coordinator", "/followup", "/start", "/open", "/prioritize", "/start-req"):
            return self._send(404, b"not found", "text/plain")
        kind = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        sent = (self.headers.get("X-Board-Token") or "").encode()
        if kind != "application/json" or self.headers.get("Origin") != "http://" + self.headers["Host"] or not hmac.compare_digest(
                sent, self.server.board.token.encode()):
            return self._json(403, {"error": "This page is older than the board. Load it again."})
        size = self.headers.get("Content-Length") or ""
        body = sj.load_dict(self.rfile.read(int(size)).decode("utf-8", "replace")) if size.isdigit() and int(size) <= MAX_BODY else None
        if body is None:
            return self._json(400, {"error": "The board could not read the click."})
        board = self.server.board
        if self.path == "/open":
            problem = board.projects.open(body)
            return self._json(409 if problem else 200, {"error": problem} if problem else {})
        if self.path == "/prioritize":
            is_on, problem = board.projects.prioritize(body)
            return self._json(409 if problem else 200, {"error": problem} if problem else {"prioritized": is_on})
        if self.path == "/start-req":
            problem = board.projects.start_req(body, board.starts)
            return self._json(409 if problem else 200, {"error": problem} if problem else {})
        if self.path in ("/pick", "/followup") and getattr(board, "copy", False):       # they write the real record and ledger
            return self._json(409, {"error": "This is a test copy of the page, so it takes no answer."})
        if self.path == "/followup":
            code, out = fleet_pages.click(body, board.today.picks)
            if code == 200:
                board.reread()                      # only a new read sees the ledger's change
            return self._json(code, out)
        act, show = {"/pick": (board.pick, board.today_state), "/check": (board.today.check, board.today_state), "/visit": (board.today.visit, board.today_state),
                     "/coordinator": (board.coordinator.click, board.today_state), "/start": (board.starts.start, board.today_state), "/order": (board.click, board.state)}[self.path]
        problem = act(body)
        board.count()
        return self._json(409 if problem else 200, {"error": problem} if problem else show())


def only_the_real_page_starts(board, port):
    if port != PORT:                    # a copy for a test never starts a real agent
        board.copy = True
        board.starts.launch, board.starts.path = copy_launch, board.starts.path.with_name("starts-copy.ndjson")
        board.open_file = board.open_file.with_name("open-copy.json")  # nor writes the number that the session line reads


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--open", action="store_true", help="show the page in the browser")
    args = ap.parse_args(argv)
    url = "http://127.0.0.1:%d/" % args.port
    try:
        server = Server(("127.0.0.1", args.port), Handler)
    except OSError as problem:
        if problem.errno != errno.EADDRINUSE:
            raise
        print("Port %d is in use, so Run Board probably runs already: %s" % (args.port, url))
        if args.open:
            webbrowser.open(url)
        return 0 if args.open else 1
    server.board = Board()
    only_the_real_page_starts(server.board, args.port)
    server.board.start()
    threading.Thread(target=reload_when_changed, args=(code_stamp(),), daemon=True).start()
    print("Run Board: http://127.0.0.1:%d/" % server.server_address[1], flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
