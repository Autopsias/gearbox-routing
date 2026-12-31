"""The Today view of Run Board: what waits for the owner, what each tab does, how each plan goes, what the coordinator did.

It reads; `Today.pick` alone writes, one line in PICKS: the owner's answer to an open item. handover.py gives it to the tab
that asked; the coordinator (/coordinate) carries the rest. Every item can be answered here, also a delete or a cost (owner's
order), but such an answer needs a second click, so that a slip of the hand does nothing.
"""
import functools
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import coordinate_state as cs  # noqa: E402
import cos_brief  # noqa: E402
import owner_word as ow  # noqa: E402
from context import closed, followup_story, last_words, news, question_text, story, wrote  # noqa: E402
from fleet_items import Items, read as read_snapshot, shown as shown_job  # noqa: E402
from handover import deliver, show  # noqa: E402
from history import sj  # noqa: E402 — history puts the folder of safe_json on the path
from other_agents import agents  # noqa: E402
from start_tab import folder_of  # noqa: E402
from questions import (  # noqa: E402, F401 - `today.cards` is read by the tests
    POINTS, append, box_cards, cards, followup_card, followup_label, ident, option_risk, own_words, plain, request, risk, seen, sentences, steps, typed_after, upper, waiting,
)

HOME = Path.home()
LEDGER = HOME / ".gearbox-state" / "followups" / "ledger.json"
PLAN_SCRIPTS = HERE.parent.parent / "skills" / "plan-execute" / "scripts"
DAY_S, FIND_PLANS_S, LIMITS_S, STILL_S, OLD_S = 86400, 900, 60, 120, 60
MAX_NOTE, MAX_QUESTION = 600, 2000
SESSION_ID = re.compile(rb"\bs\d\d\b")        # "s02 passed its review": the tab that runs a plan says this most
NAMED = 4                              # an agent works on a plan when it names the plan, or a tab when it ran its commands, more often than this
SNAPSHOT_S = 900                       # the data job reads the plans first and writes the time of its snapshot at its end
STAMP = re.compile(rb'"timestamp": ?"([^"]+)"')
NEXT = re.compile(r"^\W*Next:\W*(.+?)\s*\**Needs you:", re.M)
DO, DONE, SKIP = "do", "done", "skip"                 # the owner's answer to one step of a task
OWN = {"key": "own", "text": "words, none of the options", "detail": "", "risk": None}       # each reader shows the key, the text and then the owner's words
SAYS = {DO: "Do it for me", DONE: "I did it", SKIP: "Skip"}
SENT_S = 900                           # a tab that repeats a question this soon after the answer did not read it yet
SHOW_SENT_S = 1800                     # then an answered card leaves the page, also when its tab never says that it is done
SENT_BY = re.compile(r"<cross-session-message [^>]*?from-name=\"([^\"]*)\"[^>]*>\s*(.*?)\s*</cross-session-message>", re.S)
REPLY = re.compile(r"\W*(not done|done|started)\b", re.I)               # how a tab answers a direction
WAITS = r"(?<!not )(?<!longer )\bwait(?:s|ing)? (?:for|on|until)\b[^.\n]{0,60}?(?<!\w)%s(?!\w)"      # "I wait for the tab “X”"
CLOSED = re.compile(r"\bNext:\W*nothing\W*Needs you:\W*nothing\W*(?:Improve:[^\n]*)?\Z", re.I)       # the last line of a tab with no work left
ORDER = ("you", "stopped", "tab", "finished", "works")      # the page shows the first six: a tab that needs something comes before the ones that work
LAND = {"plan_land_start", "plan_land_parked", "plan_land_complete", "land_published", "land_pr_carry"}


def answer(card, body):
    """(key, the answer in full words, its risk) for a click on this card; (None, "", None) when it does not fit the card."""
    if card["steps"]:
        given = body.get("steps")
        if not isinstance(given, list) or len(given) != len(card["steps"]) or not all(isinstance(g, str) and g in SAYS for g in given):
            return None, "", None
        pairs = list(zip(given, card["steps"]))
        return "steps", "\n".join("%d. %s: %s" % (i, SAYS[g], s["text"]) for i, (g, s) in enumerate(pairs, 1)), next(
            (s["risk"] for g, s in pairs if g == DO and s["risk"]), None)
    one = next((o for o in card["options"] + [OWN] * bool(str(body.get("note") or "").strip()) if o["key"] == body.get("key")), None)
    return (one["key"], (one["text"] + ". " + one["detail"]).strip(". ") + ".", one["risk"]) if one else (None, "", None)


def task(title, todo, why, **base):
    """An open item with no options: each step gets one of the answers in SAYS."""
    todo = [{"text": t, "risk": risk(" ".join([t, *why]))} for t in todo or why]
    return {"title": title, "steps": todo, "why": [w for w in why if w and w != todo[0]["text"]], "options": [], "pick": None, "idle": "", "text": "",
            "id": ident(title, base["session"], [s["text"] for s in todo]), **base}


def job_card(job, source, why=()):
    """A question that no tab asks yet. It takes no answer here: a new tab asks it with a card of its own, and that one takes the answer."""
    return {"title": job["title"], "why": [w for w in (job["text"], *why) if w], "steps": [], "options": [], "pick": None, "idle": "", "text": "", "id": ident("card", job["id"]),
            "job": job["id"], "cannot": job["cannot"], "tab": None, "session": "", "source": source, "asked": job["since"] or 0.0}


def fleet_cards(items, asked):
    """What the data job found for the owner. `asked` holds the plans, (repository, name), whose own tab asks the owner now."""
    found = []
    for job in items.owner:
        if job["kind"] == "login":
            command = job["alerts"][0].get("fix_command")
            found.append(task(job["title"], ["Run this in an Orca terminal: `%s`" % command], [job["text"]], tab=None, session="", source="The follow-up runner", asked=job["since"] or 0.0))
        else:
            found.append(job_card(job, "The vision of %s" % job["repo"]))
    return found + [job_card(items.question(d), "A plan with no open tab", [upper(plain((d.get("brief") or {}).get("reason") or ""))])
                    for d in items.snap.get("decisions") or [] if (d.get("repo"), d["plan"]) not in asked]


def reply(data, at, until):
    """How the tab answered a direction of `at`, before it got the next one at `until`, from the newest message that starts with one of the words in REPLY, or None."""
    word = None
    for rec in ow.records(data, (b'"text"',)):
        if rec.get("type") == "assistant" and not rec.get("isSidechain") and at < ow.epoch(rec.get("timestamp")) < until:
            said = REPLY.match("\n".join(b.get("text") or "" for b in ow.blocks(rec, "text")))
            word = said[1].capitalize() if said else word
    return word


def tab_state(tab, names):
    """(what an open tab does, the tab it waits for or None). A tab in the middle of its work has said nothing about now yet."""
    said = tab.get("said") or ""
    # A name of one word counts only in quotes: "I wait for the tests" is not about a tab "tests".
    waits = next((n for n in sorted(names, key=lambda n: -len(n)) if n != tab["name"] and re.search(
        WAITS % (re.escape(n) if " " in n else "[\"“'*]%s[\"”'*]" % re.escape(n)), said, re.I)), None)
    if waits and tab["status"] != "busy":
        return "tab", waits
    if tab["status"] != "idle":
        return "works", None
    return ("finished" if CLOSED.search(said) else "stopped"), None


def directions(data, since, names):
    """What the coordinator told the other tabs, newest first, each with the newest reply to it.
    `names` gives the tab name of an address: a message can go to either."""
    sent, replies = [], []
    for rec in ow.records(data, (b'"SendMessage"', b"<cross-session-message ")):
        at = ow.epoch(rec.get("timestamp"))
        if at < since or rec.get("isSidechain"):
            continue
        for b in ow.blocks(rec, "tool_use"):
            given = b.get("input") or {}
            if b.get("name") == "SendMessage" and str(given.get("message") or "").strip():
                sent.append({"at": at, "to": tab_name(str(given.get("to")), names),
                             "text": sentences(given["message"]), "message": given["message"], "keys": settled(given["message"]), "reply": None, "word": "No reply yet"})
        queued = rec.get("attachment")
        said = str(queued.get("prompt") or "") if isinstance(queued, dict) else "\n".join(b.get("text") or "" for b in ow.blocks(rec, "text"))
        if rec.get("type") in ("user", "attachment"):
            replies += [(at, name, body) for name, body in SENT_BY.findall(said)]
    for i, one in enumerate(sent):
        until = min((s["at"] for s in sent[i + 1:] if s["to"] == one["to"]), default=float("inf"))
        for at, name, body in replies:
            if name == one["to"] and one["at"] < at < until:
                word = REPLY.match(body)
                one.update(reply=sentences(body), word=word[1].capitalize() if word else "Answered")
    return sent[::-1]


def settled(message):
    """The options that a direction gives as the answer: its "Take A1", or each one beside the proof of the owner's answer.
    Any other message can name an option of a question that still waits for the owner."""
    return re.findall(r"\b[A-Z]\d\b", message) if 'owner_word.py "' in message else re.findall(r"\ATake ([A-Z]\d)\b", message)


def settle(shown, told, boss):
    """A direction that gives the tab an answer to its question moves the question to the answered ones."""
    for c in shown:
        keys = {o["key"] for o in c["options"]}
        one = next((d for d in told if d["to"] == c["tab"] != boss and d["at"] > c["asked"] and keys.intersection(d["keys"])), None)
        if one and not c.get("wrote"):
            c["wrote"] = {"ts": one["at"], "text": one["text"], "by": "coordinator"}


def given(card, picks):
    """The owner's answer on this page to this question, or None. An older answer to a question with the same words does not count."""
    one = picks.get(card["id"])
    return one if one and one["ts"] > card["asked"] - SENT_S else None


def tab_name(to, names):
    return names.get(to) or ("A tab that is closed now" if to.startswith("uds:") else re.sub(r" \[\w+\]$", "", to))


def limits_left(folders):
    """{plan folder: seconds left}. The plan runner knows its own limit; its modules stay out of this server."""
    if not folders:
        return {}
    code = ("import json,sys; sys.path.insert(0, sys.argv[1]); import auto_land_guards as g\n"
            "out = {}\n"
            "for p in sys.argv[2:]:\n"
            "    ok, left, why = g.plan_clock_remaining_s(p)\n"
            "    out[p] = left if ok or 'cap reached' in why else None\n"
            "print(json.dumps(out))")
    run = subprocess.run([sys.executable, "-c", code, str(PLAN_SCRIPTS), *folders], capture_output=True, text=True, timeout=60)
    if run.returncode:
        print("the time limits of the plans are not readable: " + run.stderr[-500:], file=sys.stderr)      # the rows then show no hours
    return sj.load_dict(run.stdout) or {}


def plan_runs(data, name, since):
    """How often a tab ran commands of this plan since then. A tab that only talks about a plan is not its tab: the owner looked
    for one that did not exist."""
    plan = name.encode()
    return sum(1 for line in data.split(b"\n") if plan in line and (b"plan-execute/scripts" in line or b".plan-worktrees/" + plan in line)
               and (at := STAMP.search(line)) and ow.epoch(at[1].decode()) > since)


def still_merged(row, folder, read_at):
    """True while the plan stands as the data job saw it at `read_at`. A session that is open again, or work since then, needs a new look at GitHub."""
    return row["merging"] and not cs.work(cs.events(folder / "run.ndjson"), read_at - SNAPSHOT_S)


@functools.lru_cache(maxsize=64)
def in_main(folder, name, _minute):
    """True when the main branch holds a commit that merged this plan. `_minute` makes the page look again each minute."""
    merged = r"merge plan/%s([^a-z0-9-]|$)|plan\(%s\): merge" % (re.escape(name), re.escape(name))
    return bool(cs.git(folder, "log", "-1", "--ignore-missing", "--format=%h", "-i", "-E", "--grep=" + merged, "main", "master", "origin/main", "origin/master", "--"))


def run_state(folder):
    """What /plan-execute recorded about its run of the plan, or {}."""
    path = folder / "run_state.json"
    return sj.load_dict(path.read_text(encoding="utf-8")) or {} if path.is_file() else {}


def last_tabs(folders):
    """{tab: the plan that it ran a step of last}, from the plans' own records. A tab can run one plan after the other."""
    batches = [(run_state(folder).get("last_batch") or {}, name) for name, folder in folders.items()]
    return {batch.get(key): name for batch, name in sorted(batches, key=lambda b: b[0].get("at") or "") for key in ("orchestrator_terminal", "orchestrator_session_id")}


def plan_goal(folder, manifest):
    """One clear, plain-English sentence saying what the plan is trying to achieve."""
    spec_path = folder / "spec.json"
    spec = sj.load_dict(spec_path.read_text(encoding="utf-8", errors="replace")) or {} if spec_path.is_file() else {}
    raw = str(spec.get("subtitle") or "").strip()
    if not raw and isinstance(spec.get("explainer"), dict):
        raw = str(spec["explainer"].get("recap") or "").strip()
    if not raw:
        raw = str(manifest.get("subtitle") or manifest.get("description") or "").strip()
    return sentences(plain(raw), 180) if raw else ""


def plan_row(name, folder, repo, tab, left):
    """One plan: its sessions as squares, plain-English goal, link state, and what it does now. None: it is finished."""
    manifest = sj.load_dict((folder / "manifest.json").read_text(encoding="utf-8")) or {}
    log, status = cs.events(folder / "run.ndjson"), {}
    ends = [r for _, r in log if r.get("event") in {"plan_land_complete", *cs.FINISHED}]
    if ends and (ends[-1]["event"] != "plan_land_complete" or ends[-1].get("outcome") == "landed"):
        return None                                          # merged and closed: it stands still because it is finished
    for _, rec in log:
        if rec.get("event") == "status_changed":
            status[rec.get("article")] = rec.get("to")
    ids = [s.get("id") for s in manifest.get("sessions") or [] if status.get(s.get("id")) != "WONTFIX"]
    squares = ["done" if status.get(i) == "DONE" else "run" if status.get(i) == "DOING" else "stop" if status.get(i) in ("BLOCKED", "AWAITS_REVIEW")
               else "" for i in ids]
    halt = run_state(folder).get("halt") or {}
    lands = [r["event"] for _, r in log if r.get("event") in LAND]
    done, parked = squares.count("done"), bool(lands) and lands[-1] in ("plan_land_parked", "plan_land_complete")
    merging = done == len(ids) and bool(ids)
    works = bool(tab) and (tab["status"] != "idle" or time.time() - tab["changed"] < STILL_S)
    begun = bool(done or "run" in squares or "stop" in squares)
    by_hand = merging and parked and in_main(folder, name, time.time() // 60)
    if not begun:
        shows, now = "waits", "Not started"
    elif by_hand:
        shows, now = "waits", "Merged by hand, not closed"
    elif works:
        shows, now = "works", tab["now"]
    else:
        shows = "still"
        now = plain(str(halt.get("reason") or "")) if halt.get("set") else tab["now"] if tab else "No open tab works on it"
    return {"still_since": tab["changed"] if tab and shows == "still" else None, "name": plain(manifest.get("title") or name), "plan": name, "repo": repo, "squares": squares, "done": done,
            "goal": plan_goal(folder, manifest), "has_page": (folder / "PLAN.html").is_file(),
            "merge": "done" if by_hand else "stop" if merging and parked and not works else "run" if merging else "", "merging": merging, "shows": shows,
            "now": sentences(now), "tab": tab["name"] if tab and begun else None, "said_at": tab["said_at"] if tab and begun else None, "left_s": left if begun else None}


def repo_of(folder):
    """The name of the main checkout, also for a linked worktree."""
    common = cs.git(folder, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    return Path(common).parent.name if common else folder.parent.parent.name


class Today:
    """The facts of the view. `read` runs in the server's loop; `state` and `pick` answer the page."""

    def __init__(self, home=HOME, picks=ow.PICKS, ledger=LEDGER, snapshot=cs.SNAPSHOT, deliver=deliver, agents=agents, show=show):
        self.show, self.agents, self.reading = show, agents, threading.Lock()
        self.home, self.picks, self.ledger, self.snapshot, self.deliver = home, picks, ledger, snapshot, deliver
        self.roots, self.roots_at = [], 0.0
        self.starts, self.told, self.asks = cs.Kept(ow.COORDINATE.encode()), cs.Kept(b'"SendMessage"', b"<cross-session-message "), cs.asks()
        self.runs = cs.Kept(b"plan-execute/scripts", b".plan-worktrees/", wanted=re.compile(rb'"type": ?"tool_use"'))
        self.repos, self.left, self.left_at = {}, {}, 0.0
        self.again = lambda card, one: False         # is the card of this answer open again? (start_tab.py)
        self.ordered, self.counted, self.open, self.tabs = lambda: [], lambda: None, [], []       # the directions of the coordinator behind this page (coordinator.py); each open tab, with its last message
        self.passed: list[dict[str, Any]] = []         # all directions of 24 hours of the /coordinate tab, also those from before its newest start
        self.boss: Path | None = None                  # the transcript of the last /coordinate tab: what it settled stays settled when the tab closes
        self.facts: dict[str, Any] = {"cards": [], "plans": [], "directions": [], "tabs": [], "coordinator": None, "read_at": None, "jobs": []}
        self.more: Any = list                          # gives the items of the projects (project_facts.py)
        self.contexts: dict[str, Any] = {}             # {the mark of a question's message: what stands behind it}; kept, so that it does not change under the reader
        self.plan_pages: dict[tuple[str, str], Path] = {}
        self.cos_dir = cos_brief.COS_OPS
        self.ledger_at = 0.0

    # ---- reading ----
    def open_tabs(self):
        """[{session, name, status, changed, cwd, data, now}] of the tabs whose process runs."""
        out = {}
        for rec in cs.tabs(self.home, own="-"):
            paths = list(self.home.glob(f".claude/projects/*/{rec['sessionId']}.jsonl"))
            if rec["sessionId"] in out or not paths or not ow.runs(rec):
                continue
            path = max(paths, key=lambda p: p.stat().st_mtime)
            data = cs.tail(path)
            said_at, said = last_words(data)
            prompts = [r.get("lastPrompt") for r in ow.records(data, (b'"last-prompt"',)) if r.get("type") == "last-prompt"]
            out[rec["sessionId"]] = {"session": rec["sessionId"], "name": rec.get("name") or "A tab with no name", "status": rec["status"], "path": path,
                                     "changed": rec["statusUpdatedAt"] / 1000, "cwd": rec.get("cwd") or "", "data": data, "asks": self.asks.lines(path), "said": said, "prompt": prompts[-1] if prompts else "", "address": "uds:%s" % rec.get("messagingSocketPath"), "now": sentences(said), "said_at": said_at}
        return list(out.values())

    def coordinator(self, tabs):
        """(tab, start) of the open tab where the owner typed the newest /coordinate of the last 24 hours."""
        since = time.time() - ow.COORDINATOR_DAYS * DAY_S
        starts = [(when, i) for i, t in enumerate(tabs) for when, session, _ in ow.coordinate_starts(self.starts.lines(t["path"]), since) if session == t["session"]]
        return (tabs[max(starts)[1]], max(starts)[0]) if starts else (None, 0.0)

    def find_roots(self, here):
        """Search all worktrees of all repositories for plans with work today. It takes 10 s or more."""
        listed = (sj.load_dict(self.snapshot.read_text(encoding="utf-8")) or {}).get("plans") or [] if self.snapshot.is_file() else []
        every = {p["plan_dir"].split("/_plans/")[0] for p in listed} | here
        found, _ = cs.plans_with_work(cs.checkouts(sorted(every)), time.time() - DAY_S)
        self.roots = sorted({str(folder.parent.parent) for folder, _ in found.values()})

    def find_plans(self, tabs):
        """Every plan with work today. Only the first read waits for the long search; later ones run beside it."""
        here = {t["cwd"].split("/.plan-worktrees/")[0] for t in tabs if t["cwd"]}
        if time.time() - self.roots_at > FIND_PLANS_S:
            first, self.roots_at = not self.roots_at, time.time()
            search = threading.Thread(target=self.find_roots, args=(here,), daemon=True)
            search.start()
            if first:
                search.join()
        found, _ = cs.plans_with_work(sorted(here | set(self.roots)), time.time() - DAY_S)
        return {name: folder for name, (folder, _) in found.items()}

    def repo(self, folder):
        """The name of the repository of a plan folder. The page keeps it: git is slow."""
        if folder not in self.repos:
            self.repos[folder] = repo_of(folder)
        return self.repos[folder]

    def asked(self, tabs, boss, items):
        """Every open item from the tabs and the follow-up ledger."""
        shown, contexts = [], {}
        ledger = json.loads(self.ledger.read_text(encoding="utf-8")) if self.ledger.is_file() else []  # decode-ok: the page shows a damaged ledger as a problem
        open_now: list[tuple[Any, ...]] = [(t, at, needs, *(("", box_cards(needs)) if needs.startswith("question box") else question_text(t["asks"], at, t is not boss)))
                    for t in tabs if (question := cs.question(t["asks"])) for at, needs in [question]]
        # Only a title that starts with the label of a follow-up asks it: a question that names one anywhere else hides none.
        labels = {followup_label(c["title"]) for t, *_, every in open_now if t is not boss for c in every}
        known = {item["id"] for item in ledger}
        ledger += [item for item in items.followups if item["id"] not in known]            # an alert always has its card, also when the ledger lost it
        ledger = [item for item in ledger if item.get("status") == "needs-you" and item["id"] not in labels]
        named = [t["name"] for t, *_ in open_now if t is not boss] + [item["id"] for item in ledger]
        for t, at, needs, text, every in open_now:
            # The coordinator repeats the questions of others and names their source: each shows once, at its source.
            found = [c for c in every if t is not boss or not any(name in own_words(c) for name in named)]
            whole = re.sub(r"\*\*|`|^#+ ", "", text, flags=re.M)
            base = {"tab": t["name"], "session": t["session"], "asked": at, "source": "tab", "request": request(ow.answers(t["asks"])), "context": ident(t["session"], at, text)}
            contexts[base["context"]] = self.contexts.get(base["context"]) or story(t, at, text)
            said = ow.answers(t["asks"])
            shown += [{**c, **base, "text": whole, "steps": [], "id": ident(t["session"], i, c["title"], c["options"]), "typed": typed_after(said, at, c.get("letter")),
                       "wrote": None if t is boss else wrote(t["asks"], at, c.get("letter"))} for i, c in enumerate(found)]        # the owner writes to the coordinator all day
            todo = steps(text, needs, [o["key"] for c in every for o in c["options"]])
            # The coordinator's "Needs you" line names the items of other tabs, so only its numbered steps are a task of its own.
            if (todo and not any(name in text for name in named)) if t is boss else (todo or not every):
                told, then = upper(plain(needs)), NEXT.findall(text)
                why = [] if todo and (every or POINTS.search(needs)) else [told] if todo else ["Next: " + plain(x) for x in then[-1:]]
                # "" is no decision's letter: a code answers a decision, not this task, and cs.question drops the task when the codes name all.
                shown.append({**task("To do for “%s”" % t["name"], todo or [told], why, **base), "typed": typed_after(said, at, ""), "text": whole, "wrote": None if t is boss else wrote(t["asks"], at, "")})
        for item in ledger:
            card, base = followup_card(item), {"tab": None, "session": "", "asked": ow.epoch(item.get("closed")), "source": "Follow-up " + item["id"], "words": [item.get(k) for k in ("title", "result", "needs_you")]}
            base["context"], base["intro"] = ident("followup", item["id"], item.get("result")), card["why"][-1] if card["options"] and len(card["why"]) > bool(item.get("result")) else ""
            contexts[base["context"]] = followup_story(item)
            shown.append({**card, **base, "text": "", "steps": [], "id": ident("followup", item["id"], item.get("needs_you"))} if card["options"] else
                         {**task(card["title"], [], [upper(plain(item.get("needs_you") or ""))], **base), "text": item.get("result") or ""})
        self.contexts = contexts
        return [{"request": None, **c} for c in shown]

    def read(self):
        with self.reading:                          # the button reads too
            self.ledger_at = self.ledger.stat().st_mtime if self.ledger.is_file() else 0.0
            self.read_tabs()
            self.counted()

    def news(self):
        """True when somebody wrote about a question since the last read: in a tab, or in the ledger. It costs no read of the tabs."""
        with self.reading:
            try:
                return self.ledger.is_file() and self.ledger.stat().st_mtime != self.ledger_at or any(news(self.asks, t) for t in self.tabs)
            except OSError:                          # a transcript that is gone: the next read finds out
                return False

    def check(self, _body):
        """The owner's button: read every tab now. Returns None, like `pick` with no error."""
        self.read()

    def read_tabs(self):
        tabs = self.open_tabs()
        self.tabs = tabs                               # with every message that a person typed there (start_tab.py)
        boss, began = self.coordinator(tabs)
        more, items = self.agents(), Items(read_snapshot(self.snapshot))
        shown, picks = self.asked(tabs, boss, items), {p["card"]: p for p in ow.picks(self.picks)}
        shown += closed([c for c in self.facts["cards"] if not given(c, picks)], shown, [t for t in tabs if t is not boss], SHOW_SENT_S)
        for c in (c for c in shown if "project" not in c):                # a look at a prototype deletes nothing, whatever its question says
            c["options"] = [{**o, "risk": option_risk(c, o)} for o in c["options"]]
        self.boss = boss["path"] if boss else self.boss
        told = directions(self.told.lines(self.boss), time.time() - DAY_S, {t["address"]: t["name"] for t in tabs}) if self.boss and self.boss.is_file() else []
        self.passed = told
        ours, open_ = [d.copy() for d in self.ordered()], {t["name"]: t for t in tabs + more}
        went = [(d["to"], d["at"]) for d in ours if d["word"] == "Sent"]
        for d in ours:
            if d["word"] == "Sent" and d["to"] in open_:
                d["word"] = reply(open_[d["to"]]["data"], d["at"], min((at for to, at in went if to == d["to"] and at > d["at"]), default=float("inf"))) or "Sent"
        settle(shown, told + ours, boss and boss["name"])
        folders = self.find_plans(tabs)
        if time.time() - self.left_at > LIMITS_S:
            self.left, self.left_at = limits_left([str(f) for f in folders.values()]), time.time()
        ran = last_tabs(folders)
        # The one proof that hides a plan's question or job: the tab that the plan recorded asks the owner now. A question that shows twice is
        # better than one that shows nowhere, so no guess from the words, the commands or the folder of a tab counts here (owner).
        waits = {c["session"] for c in shown if c["tab"] and not c.get("wrote") and not given(c, picks)} - {boss and boss["session"]}
        asked = {(self.repo(folders[name]), name) for tab, name in ran.items() if tab in waits}
        plans: list[dict[str, Any]] = []
        for name, folder in folders.items():
            home = ".plan-worktrees/" + name
            counts = {t["session"]: plan_runs(self.runs.lines(t["path"]), name, time.time() - DAY_S) + (NAMED + 1) * (home in t["cwd"]) for t in tabs if t is not boss}
            best = max(counts, key=lambda session: counts[session], default="")
            root = str(folder).split("/.plan-worktrees/")[0].split("/_plans/")[0]
            # A tab with another agent in the plan's own checkout comes first: a Claude tab beside it can name the plan often too.
            # The typed command counts from each folder: an agent ran a plan of your-private-harness from a folder of another project.
            typed = re.compile(rb"/plan-execute [^\n]*" + re.escape(name).encode())
            # The plan's own record comes before both: the typed command leaves the screen after some hours.
            recorded = next((t for t in more + tabs if t is not boss and ran.get(t["session"]) == name), None)
            tab = recorded or max((a for a in more if typed.search(a["data"]) or a["cwd"] == root and a["data"].count(name.encode()) > NAMED), key=lambda a: len(SESSION_ID.findall(a["data"])),
                      default=next((t for t in tabs if t["session"] == best and counts[best] > NAMED), None))
            key = self.repo(folder), name
            row = plan_row(name, folder, key[0], tab, self.left.get(str(folder)))
            if row and not (key in items.merged() and still_merged(row, folder, ow.epoch(items.snap.get("generated_at")))):
                job = items.still(*key) if row["shows"] == "still" and key not in asked else None
                if row["has_page"]:
                    self.plan_pages[key] = folder / "PLAN.html"
                plans.append({**row, "job": job and job["id"]})
        shown += [{"request": None, **c} for c in fleet_cards(items, asked) + self.more()]
        plans.sort(key=lambda p: ({"still": 0, "works": 1, "waits": 2}[p["shows"]], p["left_s"] if p["left_s"] is not None else 1e9))
        self.open = [{"said": t["now"], **{k: t[k] for k in ("name", "session", "status", "changed", "now", "said_at", "said", "prompt", "cwd", "path") if k in t}} for t in tabs + more]
        jobs = [shown_job(j) for j in items.jobs if j["kind"] != "plan" or (j["repo"], j["plan"]) not in asked]
        self.facts = {"jobs": jobs, "contexts": self.contexts, "cards": sorted(shown, key=lambda c: (bool(c.get("wrote")), -c["asked"])), "plans": plans,
                      "tabs": [{**{k: v for k, v in t.items() if k not in ("said", "prompt", "cwd", "path")}, **dict(zip(("does", "for"), tab_state(t, open_)))} for t in self.open],
                      "directions": sorted([d for d in told if d["at"] >= began] + ours, key=lambda d: -d["at"]),
                      "coordinator": {"name": boss["name"], "session": boss["session"], "since": began} if boss else None, "read_at": time.time()}

    # ---- answering ----
    def state(self):
        facts, sent = self.facts, {p["card"]: p for p in ow.picks(self.picks)}
        cards_ = [{**{k: v for k, v in c.items() if k != "raw"}, "seen": seen(c), "sent": {k: one.get(k) for k in ("key", "option", "note", "ts", "delivered")}
                   if (one := given(c, sent)) and not self.again(c, one) else None} for c in facts["cards"]]
        open_ = [c for c in cards_ if not c["sent"] or time.time() - c["sent"]["ts"] < SHOW_SENT_S]
        asks = {c["session"] for c in open_ if waiting([c])}
        tabs: list[dict[str, Any]] = [{**t, "does": "you"} if t["session"] in asks else t for t in facts["tabs"]]
        return {**facts, "cards": open_, "waiting": waiting(open_), "cos": cos_brief.summary(self.cos_dir), "repairs": [], "tabs": sorted(tabs, key=lambda t: (ORDER.index(t["does"]), -t["changed"])), "now": time.time()}

    def visit(self, body):
        """The owner wants to see the tab of one item, or of one job, in Orca (order of 2026-12-29). Returns an error text, or None."""
        card = next((c for c in self.facts["cards"] if c["id"] == body.get("card")), body)
        tab = next((t for t in self.open if t["session"] == card.get("session")), None)
        return self.show(tab) if tab else "This tab is closed."

    def pick(self, body):
        """Record one answer. Returns an error text, or None."""
        if time.time() - (self.facts["read_at"] or 0) > OLD_S:
            return "The page still reads the tabs. Try again in a moment."
        card = next((c for c in self.facts["cards"] if c["id"] == body.get("card")), None)
        if not card or card.get("closed"):
            return "This question is closed. The page shows the new state in a moment."
        if card.get("box"):
            return "This question is an open box. Only its own tab takes the answer."
        if card.get("job"):
            return "No tab asks this question yet. Start a tab for it: that tab asks, and it takes your answer."
        number = card["source"].removeprefix("Follow-up ")
        if number != card["source"] and self.ledger.is_file() and any(
                i["id"] == number and (i.get("status"), [i.get(k) for k in ("title", "result", "needs_you")]) != ("needs-you", card.get("words")) for i in json.loads(self.ledger.read_text(encoding="utf-8"))):  # decode-ok: as in asked()
            return "This follow-up changed after the page read it. The page shows the new state in a moment."
        if body.get("seen") != seen(card):
            return "The words of this question changed. Read it again, then send your answer."
        key, said, warned = answer(card, body)
        if not key:
            return "The page could not read this answer. Load the page again."
        if warned and body.get("confirmed") is not True:
            return "%s. Confirm it first." % warned
        rec = {"id": ident(card["id"], key, time.time()), "ts": time.time(), "card": card["id"], "key": key, "option": said, "risk": warned,
               "note": str(body.get("note") or "").strip()[:MAX_NOTE], "title": card["title"], "question": (card.get("raw") or card["text"])[:MAX_QUESTION], "tab": card["tab"], "session": card["session"], "source": card["source"],
               "repo": folder_of(card, self.open, self.ledger)}
        rec["delivered"] = self.deliver(rec, next((t for t in self.open if t["session"] == card["session"]), {}))          # half a second; the tab reads the line below later
        append(self.picks, rec)
        return None
