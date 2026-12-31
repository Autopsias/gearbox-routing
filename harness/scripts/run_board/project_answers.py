"""The owner's answers on the Projects page: one item for each open question of a specification and each prototype to look at.

An item is a card as Today has it, so one address (/pick) takes every click and `owner_word.py "pick <id>"` proves it. The page
writes only the file of the clicks. A tab of the project writes the answer into the specification, and then the item is gone.

    python3 project_answers.py <project>     # what that tab reads: the answers that the specification does not have yet
"""
import sys
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(HERE.parent),) if p not in sys.path]
import owner_word as ow  # noqa: E402
import start_tab  # noqa: E402
from project_pages import many, to_look  # noqa: E402
from questions import append, ident, seen  # noqa: E402
from today import MAX_NOTE, MAX_QUESTION, answer  # noqa: E402

DAY_S, AGAIN_S = 86400, 900             # an answer with no tab is tried again for one day
WAIT_S = 60                             # after the last answer: the owner can answer five questions, and one tab gets all of them
LOOK = [{"key": "yes", "text": "Go on with it", "detail": "", "risk": None}, {"key": "change", "text": "Change it first", "detail": "Write below what to change.", "risk": None}]
QUESTION = ("Open question %s of the project “%s”, in %s. Write the answer there and close the question as /spec-builder does (~/.claude/skills/spec-builder/references/contract.md), "
            "then change what the answer decides. Its line: %s")
PROTOTYPE = ("Prototype %s of the project “%s”. Write the owner's words into `owner_look` of its record, in %s. When the owner wants a change, make it first, and then write `waiting: ` before the words: the page then asks for a new look. "
             "What it shows: %s")


def item(p, number, title, why, raw, options=(), **more):
    return {"id": ident("project", p["address"], number, title), "project": p["address"], "number": number, "letter": "", "title": title, "why": [w for w in why if w], "steps": [],
            "options": list(options), "pick": None, "idle": "", "text": "", "raw": raw, "tab": None, "session": "", "asked": 0.0, "source": "The project “%s”" % p["name"],
            "repo": p["root"], "show": None, "now": True, **more}


def stops_now(q, plans):
    """True when this question stops all work, or a plan that runs or comes next: then Today asks it too."""
    names = {"plan %d" % x["n"] for x in plans if x["state"] in ("run", "stop") or x["words"] == "comes next"}
    return q["blocking"] or bool(names & {x.strip() for x in q["stops"].replace(" and ", ",").split(",")})


def items(p):
    """What only the owner can do in this project, as cards."""
    out = [item(p, q["id"], q["title"], [("Needed for: %s." % q["stops"] if q["stops"] else "No work waits for it, and perhaps it needs no answer now." if q["old"] else "No work waits for it."), q["more"], q["about"]],
                QUESTION % (q["id"], p["name"], p["spec"], " ".join([q["title"], q["more"]])), now=stops_now(q, p["plans"])) for q in p["questions"] if q["who"] == "you"]
    for r in p["prototypes"] or []:
        if to_look(r):
            shown = next((i for i, f in enumerate(p["files"]) if f[2] == "look" and f[0] == str(r.get("id")) and f[3:] == (r["folder"],)), None)
            look = str(r.get("owner_look") or "")
            last = look.partition("waiting:")[2].strip()                              # what the owner said at the last look
            out.append(item(p, str(r.get("id")), str(r["question"]), ["Agents made this for you. Look at it, then decide." if not last else "Agents changed it. Look at it again, then decide.",
                            "Your last words: %s" % last if last else "", "" if shown is not None else str(r["evidence"])],
                            PROTOTYPE % (r.get("id"), p["name"], r["file"], r["evidence"]), LOOK, show=shown,
                            id=ident("project", p["address"], str(r.get("id")), str(r["question"]), look)))      # each new look is a new question
    return out


class Answers:
    """`pick` keeps an answer at once. One minute after the last one, `carry` gives the answers of a project to its open tab, or starts one tab for all of them."""

    def __init__(self, projects, today, starts, wait=WAIT_S):
        self.projects, self.today, self.starts, self.wait = projects, today, starts, wait
        self.lock, self.one, self.timers = threading.Lock(), threading.Lock(), {}

    def pick(self, card, body):
        """Record one answer. Returns an error text, or None."""
        if body.get("seen") != seen(card):
            return "The words of this question changed. Load the page again, then send your answer."
        note = str(body.get("note") or "").strip()[:MAX_NOTE]
        key, _, _ = answer(card, body)
        if not key or key in ("change", "own") and not note:
            return "Write your answer first."
        now = time.time()
        append(self.today.picks, {"id": ident(card["id"], key, now), "ts": now, "card": card["id"], "key": key, "option": next((o["text"] + "." for o in card["options"] if o["key"] == key), "The owner's own words:"), "risk": None, "note": note,
                                  "title": card["title"], "question": card["raw"][:MAX_QUESTION], "tab": None, "session": "", "source": card["source"], "repo": card["repo"],
                                  "project": card["project"], "number": card["number"], "delivered": False})
        self.later(card["project"], self.wait)
        return None

    def later(self, address, seconds):
        with self.lock:
            if old := self.timers.pop(address, None):
                old.cancel()
            self.timers[address] = clock = threading.Timer(seconds, self.carry, (address,))
        clock.daemon = True
        clock.start()

    def tab(self, address, repo):
        """The open tab of this project: the one that got its answers before, else the one that runs a plan of it, else the only one in its folder."""
        p, boss = self.projects.read().get(address) or {}, (self.today.facts["coordinator"] or {}).get("session")
        tabs = [t for t in self.today.open if t["session"] != boss]
        had, plans = self.starts.holder(repo, start_tab.PROJECT % (address, address)), {x["name"] for x in p.get("plans", []) if x["name"]}
        runs = {row["tab"] for row in self.today.facts["plans"] if row["tab"] and row["plan"] in plans}
        here = [t for t in tabs if any((t["cwd"] + "/").startswith(tree + "/") for tree in p.get("trees", []))]
        return next((t for t in tabs if had and t["session"] == had["session"]), None) or next((t for t in tabs if t["name"] in runs), None) or (here[0] if len(here) == 1 else None)

    def left(self, address):
        """The answers of this project that no tab has."""
        return [j for j in self.starts.answers() if j["project"] == address]

    def carry(self, address):
        """When this fails, nothing is lost: the answers wait on Today, with a button that starts a tab."""
        try:
            with self.one:
                self.today.read()
                self.starts.sync()
                if not (jobs := self.left(address)):
                    return
                clicks, tab = {p["id"]: p for p in ow.picks(self.today.picks)}, self.tab(address, jobs[0]["path"])
                for j in jobs if tab else ():
                    if self.today.deliver({**clicks[j["id"]], "tab": tab["name"], "session": tab["session"]}, tab):
                        self.starts.add(j["id"], "carried", by="project", tab=tab["name"])
                if not tab and (why := self.starts.start({"job": jobs[-1]["id"]}, clicked=False)):
                    print("no tab started for the answers of %s: %s" % (address, why), file=sys.stderr)
                if any(j["since"] > time.time() - DAY_S for j in self.left(address)):
                    self.later(address, AGAIN_S)
        except Exception:  # noqa: BLE001 — a timer has no caller; the answers stay in the file and on Today
            traceback.print_exc()


def main(argv):
    import project_facts  # noqa: PLC0415 — it uses this module
    if len(argv) != 1:
        print(__doc__)
        return 2
    p = project_facts.Projects(SimpleNamespace(open=[], facts={"cards": []})).read().get(argv[0])
    if not p or "problem" in p:
        print("The project %s is not readable: %s" % (argv[0], p["problem"] if p else "no SPEC.md has this name"))
        return 1
    clicks, found = {}, 0
    for one in ow.picks():
        if one.get("project") == argv[0]:
            clicks[one["number"]] = one                                  # the newest one of each question
    for c in p["asks"]:
        if (one := clicks.get(c["number"])) and (not c["options"] or one["card"] == c["id"]):              # a look that waits again has no answer yet
            found += 1
            print("%d. %s\n   The owner's answer: %s %s\n   Prove it first: python3 ~/.claude/scripts/owner_word.py \"pick %s\"\n   %s%s\n" % (
                found, c["title"], one["option"] if one["key"] != "own" else "", one["note"], one["id"], c["raw"],
                "" if one["card"] == c["id"] else "\n   The words of the question changed after this answer. Ask the owner when the answer does not fit any more."))
    print("%s not in the specification yet. Follow the rules of the repository for the commit and the merge." % many(found, "answer of the owner is", "answers of the owner are") if found else
          "The specification has every answer of the owner. Nothing to do.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
