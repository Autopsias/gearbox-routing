"""The Projects view: one page for each project, and the list of them.

A project is a SPEC.md that starts with `endeavour: <name>` (spec-builder contract, section 6): at the root of a work folder
or in a plan folder. This module finds each one, takes its newest copy, and reads what the owner needs: the plans, the
requirements with their dated results, the prototypes, the open questions and the documents. It writes nothing.
A part that it cannot read says so on the page: a wrong 0 would look like good news.
"""
import os
import pwd
import re
import subprocess
import sys
import textwrap
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [p for p in (str(HERE.parent),) if p not in sys.path]
import coordinate_state as cs  # noqa: E402
import handover  # noqa: E402
import owner_word as ow  # noqa: E402
from history import sj  # noqa: E402 — history puts the plan scripts on the path
from project_answers import items  # noqa: E402
from project_pages import answers_page, day, e, list_page, project_page, to_look, waits  # noqa: E402
from questions import plain, seen, upper  # noqa: E402
from today import given, plan_row  # noqa: E402

import next_plan  # noqa: E402
import prototypes  # noqa: E402

HOME = Path.home()
TITLE = 110                             # letters of a requirement that a list shows; its full words open below it
FIND_S, READ_S, NOW_S = 120, 5, 30      # look for new folders, read the files again for a page, and for Today
ID = r"[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+"
REQUIREMENT = re.compile(rf"- ({ID}): (.+)")
RESULT = re.compile(r"- (?:(\d{4}-\d\d-\d\d) — )?([A-Z][\w.-]*): (ACHIEVED|GAP|NEVER CHECKED) — (?:(\d{4}-\d\d-\d\d) — )?(.+)")
QUESTION = re.compile(r"- ((?:E\d+-)?[A-Z]+-?\d+): (.+)")          # "OQ1", "OQ-1", "E01-OQ-1"
CLOSED = re.compile(r"^closed\b|\b(?:SETTLED|CLOSED|WITHDRAWN)\b|\bAnswered (?:yes|no)\b|\bReplaced by\b")
SOURCES = re.compile(r"\s*(?:\[(?:L\d+|S\d+|ASSUMPTION|OPEN)\]|\(L\d+\))")
TAG = re.compile(r"(?i)(?:\s*(?:—|;)\s*|\s+|^)(owner|blocks)\s*: ([^;—]+?)(?=\s*(?:;|—|\.?$)|\. )\.?")     # "— owner: X — blocks: Y", or "Owner: X; blocks: Y."
OWNER = {"owner", "the owner", "cto", *pwd.getpwuid(os.getuid()).pw_gecos.lower().split()[:1]}          # and the first name of this Mac account
STATE = {"ACHIEVED": "met", "GAP": "gap", "NEVER CHECKED": "never"}
NAMES = {"SPEC": "Specification", "VISION": "Vision", "prd": "Requirements", "architecture": "Architecture", "brief": "Brief"}
SHOWN = {".html", ".pdf", ".mp4", ".svg", ".png"}                 # the Mac shows these; Orca shows the text files
TEXTS = {".md", ".txt"}                 # no other kind opens: the Mac RUNS a .command file


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


# ---- find ----
def folders(home, snapshot):
    """Every work folder of every repository beside a repository of the data job, or in an Orca workspace."""
    listed = (sj.load_dict(snapshot.read_text(encoding="utf-8")) or {}).get("repos") or [] if snapshot.is_file() else []
    beside = {Path(r["path"]).expanduser().parent for r in listed if r.get("path")}
    near = [p for b in sorted(beside | {home}) if b.is_dir() for p in b.iterdir()] + list((home / "orca" / "workspaces").glob("*/*"))
    one = {repository(p): str(p) for p in near if (p / ".git").exists()}          # one folder names all others of its repository
    return [Path(t) for t in cs.checkouts(sorted(one.values()))]


def repository(tree):
    """The git folder that all work folders of one repository share. Read from the files: git needs one process for each folder."""
    git = tree / ".git"
    try:
        if git.is_file():
            git = tree / git.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
            if (git / "commondir").is_file():
                git /= (git / "commondir").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        pass                                            # a damaged folder counts as a repository of its own
    return git.resolve()


def front(text):
    """The lines between the first two --- as {key: value}."""
    head = re.match(r"---\n(.*?)\n---\n", text, re.S)
    return dict(re.findall(r"^(\w+): (.+)$", head[1], re.M)) if head else {}


def specs(trees):
    """{address: (name, file, tree)} of the newest copy of each project, by the last commit that changed it."""
    copies = []
    for tree in trees:
        for file in (tree / "SPEC.md", *(tree / "_plans").glob("*/SPEC.md")):
            if file.is_file() and (name := front(file.read_text(encoding="utf-8", errors="replace")).get("endeavour")):
                copies.append((re.split(r" \(", name.strip("\"'"))[0], file, tree))
    with ThreadPoolExecutor(8) as pool:
        dates = pool.map(lambda c: int(cs.git(c[2], "log", "-1", "--format=%ct", "--", str(c[1])).strip() or 0), copies)
    # Two copies of one commit: the shorter path is the main folder, which stays when the plan ends.
    newest = sorted(zip(dates, copies), key=lambda c: (c[0], -len(str(c[1][1]))))
    return {slug(name): (name, file, tree, when) for when, (name, file, tree) in newest}


# ---- read ----
def cut_first(text):
    """(short, rest) of a requirement: its first sentence, cut at the first colon or semicolon when that says enough."""
    text = re.split(r" — (?:shown by|canonical|from):", SOURCES.sub("", text))[0]
    text = re.sub(rf"\s*\((?:{ID}(?:, )?)+\)", "", plain(text)).strip()
    first = re.split(r"(?<=[a-z\d)])\. ", text)[0]
    short = re.split(r"[:;] | — ", first)[0]
    short = (short if len(short) > 24 else first).rstrip(".")
    rest = upper(text if len(short) > TITLE else text[len(short):].strip(" .:;—")).rstrip(".")
    return upper(cut(short, TITLE)), rest + "." if rest else ""


def cut(text, n):
    return textwrap.shorten(text, n, placeholder="\u00a0…")          # the space that never breaks: no line holds only "…"


def in_main(tree, path):
    """The lines of this file on the main branch. A plan writes its results before it merges, so its lines there say that it merged."""
    refs = ("origin/main", "origin/master", "main", "master")
    return {line for ref in refs for line in cs.git(tree, "show", "%s:%s" % (ref, path)).split("\n")}


def plan_of(told):
    """The plan folder that a result line names, or None: the first form of these lines names none."""
    m = re.match(r"_plans/([\w-]+)", told)
    return m[1] if m else None


def plan_folders(trees, path):
    """({plan id: plan name}, {plan name: title}) for the plans that name this SPEC.md in their manifest."""
    found, titles = {}, {}
    for tree in trees:
        for file in sorted((tree / "_plans").glob("*/manifest.json")):
            name = file.parent.name
            if name not in titles:
                titles[name] = plain(str((sj.load_dict(file.read_text(encoding="utf-8", errors="replace")) or {}).get("title") or name))
                ref = next_plan._spec_ref(file.parent)
                if ref and ref[0] == path:
                    found[ref[1]] = max(name, found.get(ref[1], ""), key=lambda n: n[-10:])      # the newest date
    return found, titles


def run_of(trees, name):
    """(state, words, merge) of a plan that has a run log, or None: nobody ran it here."""
    logs = sorted((log for tree in trees if (log := tree / "_plans" / name / "run.ndjson").is_file()), key=lambda p: -p.stat().st_mtime)
    # A late clock notice in the main folder is newer than the finished copy, so a log counts only with work or a finish in it.
    folder = next((log.parent for log in logs if any(r.get("event") in cs.FINISHED or not cs.housekeeping(r) for _, r in cs.events(log))), None)
    if not folder or not (folder / "manifest.json").is_file():
        return None
    row = plan_row(name, folder, "", None, None)
    if row is None or row["merge"] == "done":
        return "done", "done", "done"
    squares, all_, done = row["squares"], len(row["squares"]), row["done"]
    if row["merging"]:
        return ("stop", "the merge stopped", "stop") if row["merge"] == "stop" else ("run", "merges now", "run")
    if "stop" in squares:
        return "stop", "stopped, %d of %d sessions done" % (done, all_), ""
    return ("run", "%d of %d sessions done" % (done, all_), "") if done or "run" in squares else ("", "planned, not started", "")


def read_plans(sections, trees, path):
    """The plans in build order. A plan with results that the list does not name comes last: the work is real."""
    named, titles = plan_folders(trees, path)
    plans = [{**p, "name": named.get(p["plan"]), "status": p["status"]} for p in next_plan._plans(sections.get("plans", []))]
    known = {p["name"] for p in plans}
    for line in sections.get("results", []):
        if (m := RESULT.match(line)) and (name := plan_of(m[5])) and name not in known:
            known.add(name)
            plans.append({"plan": "P%d" % (max([int(p["plan"][1:]) for p in plans], default=0) + 1), "title": titles.get(name, name),
                          "status": "thin", "covers": [], "name": name, "extra": True})
    for i, p in enumerate(plans):
        title = SOURCES.sub("", plain(p["title"]))
        p.update(i=i, n=int(p["plan"][1:]), title=title, short=re.split(r"[:,] ", title)[0])
    return plans


def place(plans, results, trees, merged):
    """What each plan does now. `merged` holds the plans whose results are on the main branch: such a plan is done, whatever
    the specification or a stopped merge step still says."""
    before = None
    for p in plans:
        ran = run_of(trees, p["name"]) if p["name"] else None
        if (ran and ran[0] == "done") or (p["i"] in merged and (not ran or ran[2])) or (not ran and p["status"] == "done"):
            ran = "done", "done", "done"
        waiting = "starts after plan %d" % before["n"] if before and before["state"] != "done" else "comes next"
        p["state"], p["words"], _ = ran or ("", waiting, "")
        before = p


def read_results(lines, plans, wanted):
    """([(requirement, plan index, state, date, proof, line)], [check for later], lines that nobody can read)."""
    by_name = {p["name"]: p["i"] for p in plans if p["name"]}
    out, later, unread, turn = [], [], 0, {}
    for line in lines:
        m = RESULT.match(line)
        if not m:
            unread += line.startswith("- ")
            continue
        name = plan_of(m[5])
        proof = plain(re.sub(r"^.*?evidence: ", "", m[5]))
        if m[2] not in wanted and re.fullmatch(ID, m[2]):
            continue                                    # the owner took this requirement out
        if m[2] not in wanted:                          # "R10-after-landing": a check that is due after the merge
            due = re.search(r"\bdue (\d{4}-\d\d-\d\d)", proof)
            if m[3] != "ACHIEVED":
                later.append({"id": m[2], "due": due[1] if due else "", "proof": proof})
            continue
        covering = [p["i"] for p in plans if m[2] in p["covers"]]
        # The first form of these lines names no plan: then the first result belongs to the first plan that covers it.
        i = by_name.get(name) if name else covering[min(turn.get(m[2], 0), len(covering) - 1)] if covering else None
        turn[m[2]] = turn.get(m[2], 0) + 1
        if i is None:
            unread += 1
            continue
        out.append((m[2], i, STATE[m[3]], m[1] or m[4] or "", proof, line))
    return out, later, unread


def read_requirements(lines, plans, results):
    """Each requirement with its checks: on = {plan index: state, date, proof}, now = its newest result, next = the plan that checks it next."""
    out = []
    for line in lines:
        m = REQUIREMENT.match(line)
        if not m or m[2].startswith("WITHDRAWN"):
            continue
        short, rest = cut_first(m[2])
        on = {p["i"]: {"s": "never" if p["state"] == "done" else "soon", "d": "", "proof": ""} for p in plans if m[1] in p["covers"]}
        for r, i, state, when, proof, _ in results:
            if r == m[1] and when >= on.get(i, {}).get("d", ""):
                on[i] = {"s": state, "d": when, "proof": proof}
        known = [i for i in on if on[i]["s"] != "soon"]
        now = max(known, key=lambda i: (on[i]["d"], i), default=None)
        state = on[now]["s"] if now is not None else "soon" if on else "none"
        nxt = min((i for i in on if on[i]["s"] == "soon" and i > (-1 if now is None else now)), default=None)
        out.append({"id": m[1], "short": short, "rest": rest, "about": "", "on": on, "now": now, "next": nxt, "state": state,
                    "first": min(on, default=None), "healed": state == "met" and any(c["s"] == "gap" for c in on.values())})
    for r in out:                                       # "Later. The gate opens", "Later. The lamp works": a first sentence that several share is no title
        if r["rest"] and sum(x["short"] == r["short"] for x in out) > 1:
            r["about"] = r["short"]
    for r in out:
        if r["about"]:
            r["short"], r["rest"] = cut_first(r["rest"])
    return out


def read_questions(lines):
    """The open questions: whose they are (you | the name | nobody), what each one stops, and its words."""
    out = []
    for line in lines:
        m = QUESTION.match(line)
        if not m or CLOSED.search(m[2]):
            continue
        text = re.sub(r"\b\d{4}-\d\d-\d\d\b", lambda d: day(d[0]), SOURCES.sub("", m[2]))
        tags = {k.lower(): v for k, v in TAG.findall(text)}
        blocking = bool(re.search(r" — blocking\b", text))
        words = plain(re.sub(r" — blocking\b", "", TAG.sub("", text)))
        ask, mark, more = words.partition("? ") if "? " in words else words.partition(" — ")
        if len(ask) > 140 and "; " in ask:              # "X is built; keep it or drop it?": the question is the last part
            more, _, ask = ask.rpartition("; ")
            ask = "%s: %s" % (named[0], ask) if (named := re.match(ID, more)) else ask
        ask = upper(ask).rstrip("?.") + "?"
        who = tags.get("owner", "")
        stops = tags.get("blocks", "")
        out.append({"id": m[1], "title": ask, "more": upper(more), "who": "you" if who.lower() in OWNER else who,
                    "stops": "" if stops.lower().startswith("nothing") else in_words(stops), "blocking": blocking})
    return out


def in_words(stops):
    """What a question stops, without the short names of the specification."""
    said = re.sub(r"\bplan-for-(\w+)", r"the plan for \1", re.sub(r"\bP(\d+)\b", r"plan \1", stops.strip()))
    return "the pages for other people" if said == "views" else said


def explain(questions, reqs, plans):
    """A question can name a requirement by its number, or stop a plan that is done already: say so, because then it is perhaps old."""
    now = {"met": "It is met now.", "gap": "It is not met."}
    for q in questions:
        named = [r for r in reqs if re.search(r"\b%s\b" % re.escape(r["id"]), q["title"])]
        q["about"] = " ".join("%s is: %s %s" % (r["id"], re.sub(r"(?<!…)$", ".", cut(r["short"], 80)), now.get(r["state"], "")) for r in named).strip()
        if any(q["stops"] == "the plan for " + r["id"] and r["state"] == "met" for r in reqs):
            q["stops"] = ""
        over = next((p for p in plans if q["stops"] == "plan %d" % p["n"] and p["state"] == "done"), None)
        if over:
            q["stops"], q["about"] = "", ("Plan %d is done without this answer. %s" % (over["n"], q["about"])).strip()
        q["old"] = bool(over) or not q["stops"] and bool(named) and all(r["state"] == "met" for r in named)
    return questions


def read_prototypes(address, spec, trees, plans, home):
    """[record] of the project and of its plans, or None when a file is damaged."""
    where = [home / ".gearbox-state" / "prototypes" / address, spec.parent]
    where += [t / "_plans" / p["name"] for p in plans if p["name"] for t in trees if (t / "_plans" / p["name"] / "spec.json").is_file()][:len(plans)]
    out = {}
    try:
        for folder in where:
            if folder.is_dir() and ((folder / "docs/spec/prototypes.json").is_file() or (folder / "spec.json").is_file()):
                file = next(f for f in (folder / "spec.json", folder / "docs/spec/prototypes.json") if f.is_file())          # the order of prototypes.load
                for r in prototypes.load(folder)[0] or []:
                    own = folder / "_evidence/prototypes" / ("%s.json" % r.get("id"))                              # a session writes its record here, and it wins over spec.json
                    out.setdefault(r.get("question"), {**r, "file": str(own if own.is_file() else file), "folder": str(folder)})            # a private trial folder and its plan hold the same records
    except (OSError, ValueError, AttributeError, KeyError):
        traceback.print_exc()
        return None
    return list(out.values())


def inside(file, *roots):
    """The real file behind this name, or None when it lies outside the project's folders or is of a kind that the board does not show.
    Agents write the specification, so a name in it is not trusted."""
    real = file.resolve()
    return real if real.is_file() and any(real.is_relative_to(Path(r).resolve()) for r in roots) and real.suffix.lower() in SHOWN | TEXTS else None


def look_file(r, roots):
    """The file that shows this prototype, or None: `evidence` can be a file, a folder, or only words."""
    named = str(r["evidence"]).strip()
    for base in (Path(r["folder"]), Path(roots[0])):
        path = base / Path(named).expanduser() if len(named) < 300 else base
        found = [path] if path.is_file() else [path / "index.html", *sorted(path.glob("*"))] if path != base and path.is_dir() else []
        if file := next((f for f in found if inside(f, *roots) and (f.suffix.lower() in SHOWN or f == path)), None):
            return file
    return None


def read_files(address, spec, head, tree):
    """[(name, file, kind)]: the documents that the specification names, and the pages for other people."""
    listed = [x.strip(" \"'") for x in head.get("documents", "").strip("[]").split(",") if x.strip(" \"'")]
    out = []
    for name in ["SPEC.md", *listed]:
        if file := inside(spec.parent / name, tree):
            title = re.search(r"^# (.+)$", file.read_text(encoding="utf-8", errors="replace"), re.M)
            title = re.sub(r"\s*\([^)]*\)$", "", plain(title[1])) if title else file.stem
            out.append((NAMES.get(file.stem) or upper(title), file, "document"))
    views = sorted((spec.parent / "docs/spec/views").glob("*"))
    views = [f for f in views if f.suffix in SHOWN - {".svg", ".png"} and inside(f, tree)]
    stems = [f.stem for f in views]                     # each name starts with the project: its address, or a short name of its own
    same = address if all(x.startswith(address + "-") for x in stems) else os.path.commonprefix(stems).rpartition("-")[0]
    for file in views:
        words = file.stem.removeprefix(same).strip("-").replace("-", " ")
        out.append((upper(words) + (" (PDF)" if file.suffix == ".pdf" else ""), file, "view"))
    return out


def read(address, name, spec, tree, when, trees, home=HOME):
    """All facts of one project."""
    text = spec.read_text(encoding="utf-8", errors="replace")
    head, sections = front(text), next_plan._sections(text)
    path = spec.relative_to(tree).as_posix()
    plans = read_plans(sections, trees, path)
    wanted = {m[1] for line in sections.get("requirements", []) if (m := REQUIREMENT.match(line))}
    results, later, unread = read_results(sections.get("results", []), plans, wanted)
    for r, i, *_ in results:
        if plans[i].get("extra") and r not in plans[i]["covers"]:
            plans[i]["covers"].append(r)
    there = in_main(tree, path)
    place(plans, results, trees, {i for _, i, *_, line in results if line in there})
    unread += sum(line.startswith("- P") for line in sections.get("plans", [])) - sum(not p.get("extra") for p in plans)
    unread += sum(line.startswith("- ") and not REQUIREMENT.match(line) for line in sections.get("requirements", []))
    reqs = read_requirements(sections.get("requirements", []), plans, results)
    for p in plans:                                     # a floor counts what stands on it, and nothing else
        p["open"] = sum(r["state"] == "gap" and r["now"] == p["i"] for r in reqs)
        if p["open"]:
            p["words"] += ", %d not met" % p["open"]
    outcome = " ".join(x for x in sections.get("outcome", []) if x.strip())
    kept, roots = read_prototypes(address, spec, trees, plans, home), [str(tree), str(home / ".gearbox-state" / "prototypes")]
    files = read_files(address, spec, head, tree) + [(str(r.get("id")), file, "look") for r in kept or [] if to_look(r) and (file := look_file(r, roots))]
    found = {"address": address, "name": plain(name), "outcome": plain(SOURCES.sub("", outcome)), "plans": plans, "reqs": reqs,
            "later": later, "questions": explain(read_questions(sections.get("open questions", [])), reqs, plans), "prototypes": kept,
             "files": files, "root": str(tree), "roots": roots, "spec": str(spec), "unread": unread, "when": when, "folder": str(tree).replace(str(HOME), "~"), "trees": [str(t) for t in trees]}
    return {**found, "asks": items(found)}


class Projects:
    """The facts of the view. A page shows the last facts at once; a thread reads the files again, and the page takes the new facts when they differ."""

    def __init__(self, today, snapshot=cs.SNAPSHOT, home=HOME, find=None, show=subprocess.run, ask=handover.orca):
        self.today, self.snapshot, self.home, self.show, self.ask = today, snapshot, home, show, ask
        self.find = find or (lambda: folders(home, snapshot))
        self.sources, self.found_at, self.facts, self.read_at, self.lock, self.finding = {}, 0.0, {}, 0.0, threading.Lock(), threading.Lock()

    def search(self):
        with self.finding:
            if time.time() - self.found_at < FIND_S:
                return
            trees = self.find()
            repo = {t: repository(t) for t in trees}
            self.sources = {a: (*found, [t for t in trees if repo[t] == repo[found[2]]]) for a, found in specs(trees).items()}
            self.found_at = time.time()

    def read(self):
        """{address: facts}. One damaged project keeps its row and says so; the others stay."""
        if not self.found_at:
            self.search()                               # the first look waits for it
        with self.lock:
            if time.time() - self.read_at > READ_S:
                with ThreadPoolExecutor(8) as pool:                                  # git takes most of the time
                    self.facts = dict(zip(self.sources, pool.map(self.one, self.sources.items())))
                self.read_at = time.time()
        if time.time() - self.found_at > FIND_S and not self.finding.locked():       # after the files: the two would slow each other down
            threading.Thread(target=self.search, daemon=True).start()
        return self.facts

    def last(self):
        """The last facts, at once. Old ones are read again beside the page. Only the first look waits."""
        if not self.read_at:
            return self.read()
        self.renew(READ_S)
        return self.facts

    def renew(self, age):
        if time.time() - self.read_at > age and not self.lock.locked() and not self.finding.locked():
            threading.Thread(target=self.read, daemon=True).start()

    def one(self, source):
        address, (name, file, tree, when, trees) = source
        try:
            return read(address, name, file, tree, when, trees, self.home)
        except Exception as problem:  # noqa: BLE001 — a page with no project would look calm and be wrong
            traceback.print_exc()
            return {"address": address, "name": name, "problem": "%s: %s" % (type(problem).__name__, problem)}

    def cards(self, facts):
        """{address: [card]} of the questions that Today shows, by the folder of the tab that asks."""
        where = {t["session"]: t.get("cwd") or "" for t in self.today.open}
        out = {}
        for c in self.today.facts["cards"]:
            cwd = where.get(c.get("session"), "")
            for a, p in facts.items():
                if cwd and any((cwd + "/").startswith(t + "/") for t in p.get("trees", [])):
                    out.setdefault(a, []).append(c)
        return out

    def item(self, number):
        """The question or the prototype with this number, or None: then it is a question of Today, and that click waits for no file."""
        def look(facts):
            return next((c for p in facts.values() for c in p.get("asks", []) if c["id"] == number), None)
        return look(self.facts) and look(self.read())

    def now(self):
        """The items that Today shows too: a prototype that is ready, and a question that stops work that runs or comes next.
        Today never waits for the files: a thread reads them, and the next look has them."""
        self.renew(NOW_S)
        return [c for p in self.facts.values() for c in p.get("asks", []) if c["now"]]

    def asked(self, p, picks):
        """The items of a project, each with its mark and with the answer that the owner gave."""
        out = []
        for c in p["asks"]:
            one = given(c, picks)
            out.append({**c, "seen": seen(c), "sent": one if one and not self.today.again(c, one) else None})
        return out

    def repos(self):
        """The repositories of the data job, with their number of plans."""
        import render  # noqa: PLC0415 — fleet_pages puts its folder on the path
        snap = sj.load_dict(self.snapshot.read_text(encoding="utf-8")) or {} if self.snapshot.is_file() else {}
        rows = [r for r in snap.get("repos") or [] if r.get("plan_count")]
        names = [r["name"] for r in snap.get("repos") or []]
        return [{"name": r["name"], "page": render.project_path(r["name"], names), "plans": r["plan_count"],
                 "now": " and ".join(x for x in ("%d active" % r["active_count"] if r["active_count"] else "", "%d with no change for 14 days" % r["stale_count"] if r["stale_count"] else "") if x) or "None is active"}
                for r in sorted(rows, key=lambda r: -r["active_count"])]

    def page(self, path):
        """(title, html, time of the facts) for this address, or None: the address is not ours."""
        address = path.removeprefix("/projects").strip("/")
        if path not in ("/projects", "/answers") and not path.startswith("/projects/"):
            return None
        read_at = self.read_at                          # before the facts: a read that ends now must not make old facts look new
        facts = self.last()
        broken = "".join('<p class="bad">%s is not read. %s</p>' % (e(p["name"]), e(p["problem"])) for p in facts.values() if "problem" in p)
        picks, cards = {p["card"]: p for p in ow.picks(self.today.picks)}, self.cards(facts)
        good = {a: {**p, "asks": self.asked(p, picks)} for a, p in facts.items() if "problem" not in p}
        if path == "/answers":
            title, body = answers_page([p for p in good.values() if any(not c["sent"] for c in p["asks"])])
        elif not address:
            rank = sorted(good.values(), key=lambda p: (-bool(waits(p, cards.get(p["address"], []))), all(x["state"] == "done" for x in p["plans"]), -p["when"]))
            title, body = list_page(rank, cards, self.repos())
        elif address in good:
            title, body = project_page(good[address], cards.get(address, []))
        elif address in facts:
            title, body = facts[address]["name"], "<h1>%s</h1>" % e(facts[address]["name"])
        else:
            return None
        return title, body + broken, read_at or self.read_at

    def open(self, body):
        """Show one file of the lists: a page or a film in its own app, a text file in Orca. Returns an error text, or None."""
        project = self.facts.get(str(body.get("project")), {})
        files = project.get("files") or []
        i = body.get("file")
        path = inside(Path(files[i][1]), *project["roots"]) if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(files) else None
        if path is None:
            return "This file is not there any more. Load the page again."
        text = path.suffix.lower() in TEXTS
        if text and self.ask("file", "open", str(path), "--focus") is not None:
            return None
        try:
            self.show(["open", *["-t"] * text, str(path)] if sys.platform == "darwin" else ["xdg-open", str(path)], check=True, capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return "This computer did not open %s" % path
        return None
