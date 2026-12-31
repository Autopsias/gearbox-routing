#!/usr/bin/env python3
"""Open-plans page: reads each plan's live state, writes one HTML page and, when Orca is installed, names the session tabs.
The order and the notes come from ~/.gearbox-state/dispatch/open-plans-order.json (the owner's order; plans_scan.py --init writes the first one).
All state is measured."""
import argparse
import concurrent.futures
import datetime
import glob
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
HERE = HOME + "/.gearbox-state/dispatch"
CFG = HERE + "/open-plans-order.json"
OUT = HERE + "/open-plans.html"
SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN = os.path.join(os.path.dirname(SKILL), "plan-execute", "scripts", "run.py")
QUIET_MIN, LONG_GATE_MIN = 60, 90
if sys.version_info < (3, 11):  # plan-execute needs 3.11: with an older Python each plan would falsely show "check"
    sys.exit("plans-tidy needs Python 3.11 or newer, and %s is %d.%d. In a scheduled job, write the full path that `command -v python3` prints." % (sys.executable, *sys.version_info[:2]))


def E(v):
    return html.escape(str(v), quote=True)


def etime_min(s):  # ps etime: [[dd-]hh:]mm:ss
    d, _, rest = s.rpartition("-")
    parts = [int(x) for x in rest.split(":")]
    parts = [0] * (3 - len(parts)) + parts
    return int(d or 0) * 1440 + parts[0] * 60 + parts[1] + parts[2] / 60


def procs():
    res = subprocess.run(["ps", "-axo", "etime=,command="], capture_output=True, text=True)
    rows = []
    for line in res.stdout.splitlines() if res.returncode == 0 else []:
        m = re.match(r"\s*(\S+)\s+(.*)", line)
        if m and "run.py" in m.group(2) and "_plans/" in m.group(2):
            rows.append((etime_min(m.group(1)), m.group(2)))
    return rows


def plan_proc(slug, rows):
    for mins, cmd in rows:
        if "_plans/" + slug in cmd:
            bits = [re.search(p, cmd) for p in (r"run\.py (\S+)", r"--session (\S+)", r"--gate (?:gate:)?(\S+)")]
            return mins, " ".join(b.group(1) for b in bits if b)
    return None


def read_plan(d):
    p = {"dir": d, "slug": os.path.basename(d), "status": None, "manifest": {}, "quiet": None, "last": ""}
    try:
        res = subprocess.run([sys.executable, RUN, "status", d], cwd=d.split("/_plans/")[0], capture_output=True, text=True, timeout=150)
        start = re.search(r"^\{", res.stdout, re.M)  # a halted plan prints a banner first
        if not start:
            raise ValueError("exit %d: %s" % (res.returncode, res.stderr.strip()[-120:]))
        p["status"] = json.loads(res.stdout[start.start():])
    except Exception as e:  # noqa: BLE001 - the page must still render; the plan shows as "status did not answer"
        p["error"] = str(e)[:160]
    try:
        p["manifest"] = json.load(open(d + "/manifest.json"))
    except (OSError, ValueError):
        pass
    log = d + "/run.ndjson"
    if os.path.exists(log):
        p["quiet"] = (time.time() - os.path.getmtime(log)) / 60
        with open(log, "rb") as f:
            f.seek(max(0, os.path.getsize(log) - 20000))
            p["quiet"], p["last"] = last_work(f.read().decode("utf-8", "replace"), p["quiet"], time.time())
    return p


NOISE = ("lock_acquired", "lock_released", "plan_isolation_gate", "concurrent_begin_isolated")


def last_work(text, fallback, now):
    """(minutes since the last event that is work, its name). A start that only took and released the lock is not work."""
    for line in reversed(text.strip().splitlines()):
        m = re.search(r'"ts": "([^"]+)".*?"event": "([^"]+)"', line)
        if m and m.group(2) not in NOISE:
            try:
                return (now - datetime.datetime.fromisoformat(m.group(1)).timestamp()) / 60, m.group(2)
            except ValueError:
                break
    return fallback, ""


def counts(s):
    by = s.get("sessions_by_status") or {}
    return by, sum(len(v) for v in by.values()), len(by.get("DONE") or []) + len(by.get("WONTFIX") or [])


def is_landed(p):
    s = p.get("status") or {}
    land = s.get("land") or {}
    return land.get("state") == "landed" or ((s.get("next") or {}).get("action") == "complete" and land.get("action") == "not-isolated")


def first_line(t):
    return (str(t or "").strip().splitlines() or [""])[0][:260]


def classify(p, proc, landed):
    """One plan -> level (owner, check, run, ready, harden, wait, done), a headline, what to do, a command."""
    d = p["dir"]
    ex, s = "/plan-execute " + d, p.get("status")

    def r(level, head, do="", cmd=ex):
        return {"level": level, "head": head, "do": do, "cmd": cmd}

    if not s:
        return r("check", "The status command did not answer", "Run it by hand and read the error. " + p.get("error", ""), ex + " --status")
    if is_landed(p):
        return r("done", "Merged")
    return _stopped(s, r, ex) or _working(proc, r) or _asks(s, r, d) or _progress(p, landed, r)


def _stopped(s, r, ex):
    """A halt or a replan question: nothing moves before an answer or a repair."""
    halt = s.get("halt") or {}
    if halt.get("set"):
        why, who = first_line(halt.get("reason")), str(halt.get("by_session") or "the plan")
        if re.search(r"failed at|_error\b|timed? ?out", why):  # a failed step: the plan's session repairs it, the owner answers nothing
            return r("check", "Halted by %s: a step failed" % who, "Reason: %s. You answer nothing. Ask the plan's session to fix the cause, run the step again and clear the halt." % why, ex + " --status")
        return r("owner", "Halted by " + who, "Reason: %s. Answer it in the plan's session; the session then clears the halt." % why, ex + " --clear-halt")
    if s.get("replan_pending"):
        return r("owner", "A replan question waits for you", "Open the plan session and answer the replan brief.")
    return None


def _working(proc, r):
    """A process of the plan runs now."""
    if not proc:
        return None
    mins, what = proc
    if mins > LONG_GATE_MIN:
        return r("check", "%s runs for %d min" % (what, mins), "That is long. Look at its session: is the gate still making progress?")
    return r("run", "%s runs for %d min" % (what, mins))


def _asks(s, r, d):
    """A checkpoint, a blocked session or a parked land."""
    nxt, land = s.get("next") or {}, s.get("land") or {}
    act, lstate = nxt.get("action", ""), str(land.get("state") or "")
    if act in ("checkpoint", "awaits-review", "land-awaits-review") or "await" in lstate:
        return r("owner", "Waits for your answer", first_line(nxt.get("message") or nxt.get("hint") or land.get("brief")) or "Open the plan session and answer the checkpoint.")
    if counts(s)[0].get("BLOCKED") or act == "blocked":
        return r("owner", "A session is blocked", first_line(nxt.get("message")) or "Open the plan session and read why.")
    if land.get("park"):
        return r("owner", "Land parked: " + str((land.get("park") or {}).get("kind")), first_line(land.get("brief")) + " Decide: fix and land again, or accept.", "python3 " + RUN + " land-status " + d)
    return None


def _progress(p, landed, r):
    """No stop and no question: is the plan ready, does it wait for another plan, or did it go quiet?"""
    s, d = p["status"], p["dir"]
    nxt, (by, _, fin) = s.get("next") or {}, counts(s)
    act = nxt.get("action", "")
    ids = ", ".join(b.get("id", "?") for b in nxt.get("batch") or []) or ", ".join(nxt.get("sessions") or [])
    started = fin > 0 or bool(by.get("DOING") or by.get("PARTIAL") or s.get("last_batch"))
    hard = p["manifest"].get("hardening") or {}
    if not started and not hard.get("recommend_exit_now"):
        return r("harden", "Not hardened" if not hard else "Hardening said: do not start yet", "Run the hardening before any session.", "/plan-harden " + d)
    waits = [a for a in p.get("after") or [] if a not in landed]
    if not started and waits:
        return r("wait", "Waits for %s to merge" % ", ".join("#%d" % a for a in waits))
    if act == "land":
        return r("ready", "All sessions are done: land it", "Start the land when no other land runs (one land at a time).")
    if started:
        q = p.get("quiet")
        if q is not None and q < QUIET_MIN:
            return r("run", "Active: last event %d min ago (%s)%s" % (q, p.get("last"), "; next " + ids if ids else ""))
        return r("check", "Quiet for %s: no event and no gate process" % ("%d min" % q if q is not None else "an unknown time"),
                 "Open its session. If it stopped or it waits on a hold, run the command; it resumes at %s." % (ids or "the next session"))
    return r("ready", "Ready to start" + (": " + ids if ids else ""), "Start it when fewer than 3 plan sessions run and the load is under %d." % ((os.cpu_count() or 4) * 10 // 3))


def upcoming(p, num):
    """Sessions that will stop for the owner: (text, is_next)."""
    s = p.get("status") or {}
    state = {i: k for k, v in (s.get("sessions_by_status") or {}).items() for i in v}
    rows = []
    for ses in p["manifest"].get("sessions") or []:
        dsp = ses.get("dispatch") or {}
        if dsp.get("requires_human_checkpoint") and state.get(ses["id"]) not in ("DONE", "WONTFIX"):
            ready = all(state.get(x) in ("DONE", "WONTFIX") for x in dsp.get("depends_on") or [])
            rows.append(("#%d %s — %s" % (num, ses["id"], ses.get("title", "")), ready))
    return rows


def holder(path):
    """The record of a lock file whose process is alive, else None."""
    try:
        rec = json.load(open(path))
        os.kill(int(rec["pid"]), 0)
        return rec
    except (OSError, ValueError, KeyError, TypeError):
        return None


def machine(dirs):
    """Load, the test slot of govrun and the git lease of each repository with a plan, as one line."""
    bits = ["load %.2f %.2f %.2f" % os.getloadavg()]
    if os.path.isdir(HOME + "/.machine-governor"):
        h = holder(HOME + "/.machine-governor/shared.holder.json")
        bits.append("test slot HELD by pid %s" % h["pid"] if h else "test slot FREE")
    for repo in sorted({d.split("/_plans/")[0] for d in dirs}):
        for lk in filter(None, map(holder, glob.glob(repo + "/.git/plan-locks/git-*.lock"))):  # a linked worktree has no .git folder: its lease is in the main checkout
            bits.append("%s git lease held by %s to %sZ" % (os.path.basename(repo), os.path.basename(lk.get("plan_dir", "?")), str(lk.get("expires_at", ""))[11:16]))
    return " · ".join(bits)


CLS = {"owner": "blocked", "check": "unhardened", "harden": "unhardened", "run": "ready", "ready": "ready", "done": "ready", "wait": ""}
LABEL = {"owner": "Needs you", "check": "Check", "harden": "Harden first", "run": "Running", "ready": "Ready", "done": "Merged", "wait": "Waits"}


def card(x, full=True):
    p, c = x["p"], x["c"]
    by, total, fin = counts(p.get("status") or {})
    title = p["manifest"].get("title") or p["slug"]
    chips = "".join('<span class="chip">%s</span>' % E(t) for t in (os.path.basename(p["dir"].split("/_plans/")[0]), "%d/%d sessions done" % (fin, total)))
    note = '<p class="why">%s</p>' % E(x.get("note")) if full and x.get("note") else ""
    if full and x.get("session"):
        note += '<p class="why">Session tab: %s</p>' % E(x["session"])
    cmd = '<div class="cmd-row"><code class="cmd-box">%s</code><button class="btn copy-btn" data-cmd="%s">Copy</button></div>' % (E(c["cmd"]), E(c["cmd"])) if c["level"] not in ("run", "done", "wait") else ""
    return ('<article class="item %s"><div></div><div><div class="meta-row"><span class="step-num">#%d</span><span class="badge %s">%s</span>%s</div>'
            '<div class="plan-title"><a href="file://%s/PLAN.html">%s</a></div><p class="why"><strong>%s.</strong> %s</p>%s%s</div>'
            '<div class="actions"><a class="btn" href="file://%s/PLAN.html">Open PLAN.html →</a></div></article>'
            % (CLS[c["level"]], x["n"], CLS[c["level"]] or "chip", LABEL[c["level"]], chips, E(p["dir"]), E(title), E(c["head"]), E(c["do"]), note, cmd, E(p["dir"])))


def section(title, note, body):
    return '<section class="wave"><div class="wave-head"><h2 class="wave-title">%s</h2><span class="wave-note">%s</span></div><div class="list">%s</div></section>' % (E(title), E(note), body)


def render(cfg, items, mach, now):
    def pick(*lv):
        return [x for x in items if x["c"]["level"] in lv]

    def empty(t):
        return '<article class="item"><div></div><div><p class="why">%s</p></div><div></div></article>' % t

    owner, check, run = pick("owner"), pick("check"), pick("run")
    ups = [u for x in items for u in upcoming(x["p"], x["n"])]
    lands = ["#%d %s — land it" % (x["n"], x["p"]["manifest"].get("title") or x["p"]["slug"]) for x in pick("ready") if "land" in x["c"]["head"]]
    up_html = "".join("<p class='why'>%s %s</p>" % ("<strong>Next:</strong>" if nx else "Later:", E(t)) for t, nx in sorted(ups, key=lambda u: not u[1])) + "".join("<p class='why'><strong>Ready to land:</strong> %s</p>" % E(t) for t in lands)
    cards = HERE + "/NEEDS-OWNER.md"
    cards = '<p class="why">Dispatcher cards for the owner: <a href="file://%s">NEEDS-OWNER.md</a> (last change %sZ).</p>' % (E(cards), time.strftime("%H:%M", time.gmtime(os.path.getmtime(cards)))) if os.path.exists(cards) else ""
    top = (section("Needs you now (%d)" % len(owner), "A halt, a checkpoint, a parked land or a blocked session. Nothing moves until you answer.", "".join(card(x) for x in owner) or empty("Nothing waits for you."))
           + cards
           + section("Check these — kick the tires (%d)" % len(check), "In progress but quiet for %d min, or a gate that runs over %d min. Open the session; run the command if it stopped." % (QUIET_MIN, LONG_GATE_MIN), "".join(card(x, False) for x in check) or empty("Nothing to check."))
           + section("Coming up for you", "Sessions that stop for your answer, and plans ready to land.", empty(up_html) if up_html else empty("Nothing soon."))
           + section("Running — leave alone (%d)" % len(run), mach, "".join(card(x, False) for x in run) or empty("Nothing runs.")))
    by_n = {x["n"]: x for x in items}
    waves = "".join(section(w["title"], w.get("note", ""), "".join(card(by_n[q["n"]]) for q in w["plans"])) for w in cfg["waves"])
    done = "".join("<li><span>✓</span>%s</li>" % E(t) for t in cfg.get("done", []) + ["#%d %s" % (x["n"], x["p"]["slug"]) for x in pick("done")])
    stamp = time.strftime("%Y-%m-%d %H:%M", time.gmtime(now))
    return """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="60">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Open Plans — %s UTC</title><style>__CSS__
#stale { display:none; background: var(--blocked); color:#fff; padding:10px 14px; border-radius: var(--r-md); margin-bottom:16px; font-weight:600; }</style></head><body><div class="wrap">
<div id="stale">This page is old: the updater did not write it for over 15 minutes. Check the job that runs open_plans_page.py, or run it by hand.</div>
<header><div><h1>Open Plans</h1><div class="sub">Written %s UTC · the order comes from ~/.gearbox-state/dispatch/open-plans-order.json · no plan runs unhardened</div></div>
<div class="progress-pill">%d need you · %d to check · %d running</div></header>
%s%s<section class="done-box"><h2>Completed · %s</h2><ul class="done-list">%s</ul></section></div>
<script>if (Date.now() - %d > 15 * 60 * 1000) document.getElementById('stale').style.display = 'block';
document.querySelectorAll('.copy-btn').forEach(b => b.addEventListener('click', async () => { try { await navigator.clipboard.writeText(b.dataset.cmd); const o = b.textContent; b.textContent = 'Copied!'; setTimeout(() => { b.textContent = o; }, 1200); } catch (_) {} }));</script></body></html>
""" % (stamp, stamp, len(owner), len(check), len(run), top, waves, E(cfg.get("footer", "")), done, int(now * 1000))


def orca_path():
    """The Orca command, or None: without Orca the page and the numbers work, and no tab gets a name."""
    app = "/Applications/Orca.app/Contents/Resources/bin/orca"
    # On Linux a bare `orca` is mostly the screen reader of GNOME, and a call starts it. Only the terminals of Orca put its own command first.
    name = "orca-ide" if sys.platform.startswith("linux") and not os.environ.get("ORCA_TERMINAL_HANDLE") else "orca"
    return shutil.which(name) or (app if os.path.exists(app) else None)


def orca_call(*a, limit=90):
    """One Orca command. Orca can take over a minute under load; a command with no answer stops the caller with a clear message."""
    try:
        return subprocess.run([orca_path(), *a, "--json"], capture_output=True, text=True, timeout=limit)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError("orca %s did not answer: %s" % (" ".join(a[:2]), type(e).__name__)) from e


def orca_json(*a):
    res = orca_call(*a, limit=300)
    try:
        answer = json.loads(res.stdout)
        if res.returncode == 0:
            return answer["result"]
        why = answer["error"]["message"]
    except (ValueError, KeyError, TypeError):
        why = "exit %d %s" % (res.returncode, " ".join(res.stderr.split())[:200])
    raise RuntimeError("orca %s failed: %s" % (" ".join(a[:2]), why))


def tab_titles(node, tab=None, out=None):
    """Terminal handle -> title of its tab. The tab title is in visualLayouts, not in the terminal record."""
    out = {} if out is None else out
    if isinstance(node, dict):
        tab = node["title"] if "panes" in node else tab
        if node.get("type") == "terminal" and tab is not None:
            out[node["handle"]] = tab
        for v in node.values():
            tab_titles(v, tab, out)
    elif isinstance(node, list):
        for v in node:
            tab_titles(v, tab, out)
    return out


def git_common_dir(path):
    """Canonical shared .git directory for a checkout or worktree, or None outside a git repo."""
    if not path or not os.path.exists(path):
        return None
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        r = subprocess.run(["git", "-C", path, "rev-parse", "--git-common-dir"], capture_output=True, text=True, timeout=15, env=env)
        if r.returncode != 0 or not r.stdout.strip():
            return None
        return os.path.realpath(os.path.join(path, r.stdout.strip()))
    except (OSError, subprocess.SubprocessError):
        return None


def positions(rows, done):
    """Plan number -> position. Plans with the same position can run at the same time: none waits for
    another ('after') and none shares a declared file with another ('clash' in the order file)."""
    by = {q["n"]: q for q in rows}
    clash = {n: set(by[n].get("clash") or []) for n in by}
    pos = {}
    def place(n, seen=()):
        if n in pos or n in seen:  # a loop in 'after' must not recurse forever
            return pos.get(n, 0)
        p = 1 + max([place(a, seen + (n,)) for a in by[n].get("after") or [] if a in by and a not in done] or [0])
        while any(pos[o] == p and (o in clash[n] or n in clash[o]) for o in pos):
            p += 1
        pos[n] = p
        return p
    # plans with a session tab first, so work that runs gets the lowest free number
    for q in sorted(rows, key=lambda q: not q.get("term")):
        if q["n"] not in done:
            place(q["n"])
    return pos


def tab_names(rows, done):
    """Terminal handle -> tab name, for the plans that name a session tab ('term' and 'label' in the order file)."""
    ps, names = positions(rows, done), {}
    tabbed = [q for q in rows if q.get("term")]
    for q in tabbed:
        if q["n"] in done:
            names[q["term"]] = "done · #%d %s" % (q["n"], q.get("label", ""))
            continue
        same = sorted((o["n"] for o in tabbed if ps.get(o["n"]) == ps[q["n"]]), key=lambda n: (isinstance(n, str), n))  # plans first, then sessions with no plan
        letter = "abcdefghijklmnopqrstuvwxyz"[same.index(q["n"]) % 26] if len(same) > 1 else ""
        names[q["term"]] = ("%d%s · %s" if isinstance(q["n"], str) else "%d%s · #%d %s") % ((ps[q["n"]], letter) + (() if isinstance(q["n"], str) else (q["n"],)) + (q.get("label", ""),))
    return names


def add_clashes(rows):
    """Add to each plan's 'clash' the plans of the same repository that declare a same file (manifest items[].touches)."""
    def info(q):
        try:
            items = json.load(open(os.path.join(q["dir"], "manifest.json"))).get("items") or []
        except (OSError, ValueError, AttributeError):  # an unreadable plan declares no file
            return None, set()
        ts = [i.get("touches") for i in items if isinstance(i, dict)]
        return git_common_dir(q["dir"]), {x.strip() for t in ts for x in (t if isinstance(t, list) else re.split(r"[,\n]", t or "")) if x.strip() and x.strip() != "[]"}
    inf = [info(q) for q in rows]
    for q, (r, t) in zip(rows, inf):
        q["clash"] = sorted(set(q.get("clash") or []) | {o["n"] for o, (r2, t2) in zip(rows, inf) if o is not q and r and r == r2 and t & t2})


PERSISTED_TITLES = HERE + "/.titles-persisted.json"


def title_js(title):
    """Set document.title and persist it in sessionStorage/localStorage so PLAN.html reloads keep the label."""
    t = json.dumps(title)
    return ("(function(t){document.title=t;try{sessionStorage.setItem('__orca_plan_title',t);"
            "localStorage.setItem('__orca_plan_title:'+location.pathname,t);}catch(_){}})(%s)" % t)


def rename_sessions(want):
    """Give the session tabs their wanted names; returns the exit code of each rename. A name set here is fixed text: Orca never updates it."""
    title = tab_titles(orca_json("terminal", "list", "--include-visual-layouts")["visualLayouts"])
    working = {a.get("address") for w in orca_json("worktree", "ps")["worktrees"] for a in w.get("agents") or [] if a.get("state") == "working"}
    codes = []
    for h, t in title.items():
        if h in want and t != want[h]:
            codes.append(orca_call("terminal", "rename", "--terminal", h, "--title", want[h]).returncode)
        elif h not in want and t.startswith("done · ") and h in working:  # a finished tab got new work: back to Orca's own title
            codes.append(orca_call("terminal", "rename", "--terminal", h).returncode)
    return codes


def title_pages(pages):
    """Give the open PLAN.html tabs their titles; returns the exit code of each change."""
    try:
        saved = json.load(open(PERSISTED_TITLES))
    except (OSError, ValueError):
        saved = {}
    before = saved if isinstance(saved, dict) else {}
    tabs = [t for t in orca_json("tab", "list", "--worktree", "all")["tabs"] if t.get("browserPageId")]
    now, codes = {t["browserPageId"]: before[t["browserPageId"]] for t in tabs if t["browserPageId"] in before}, []
    for t in tabs:
        pid, m = t["browserPageId"], re.search(r"/_plans/([^/]+)/PLAN\.html", t.get("url") or "")
        w = m and pages.get(m.group(1))
        if w and (t.get("title") != w or now.get(pid) != w):
            codes.append(orca_call("eval", "--page", pid, "--expression", title_js(w)).returncode)
            if codes[-1] == 0:
                now[pid] = w
    if now != saved:
        tmp = PERSISTED_TITLES + ".%d.tmp" % os.getpid()
        with open(tmp, "w") as f:
            json.dump(now, f)
        os.replace(tmp, PERSISTED_TITLES)  # single-writer: the page job; a lost entry only makes the next run set that title again
    return codes


def sync_tabs(want, pages):
    codes = rename_sessions(want) + title_pages(pages)
    failed = sum(c != 0 for c in codes)
    return "tabs renamed %d" % len(codes) + (" (%d failed)" % failed if failed else "")


def main(out_path):
    if not os.path.exists(CFG):
        sys.exit("open_plans_page: there is no %s. Write the first one: %s --init FOLDER" % (CFG, os.path.join(SKILL, "scripts", "plans_scan.py")))
    try:
        cfg = json.load(open(CFG))
    except (OSError, ValueError) as e:
        sys.exit("open_plans_page: cannot read %s: %s" % (CFG, e))
    rows = [q for w in cfg["waves"] for q in w["plans"]]
    add_clashes(rows)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        plans = list(pool.map(read_plan, [q["dir"] for q in rows]))
    ps = procs()
    landed = {q["n"] for q, p in zip(rows, plans) if is_landed(p)}
    items = []
    for q, p in zip(rows, plans):
        p["after"] = q.get("after")
        c = classify(p, plan_proc(p["slug"], ps), landed)
        if q.get("owner_decided") and c["level"] == "owner" and not (p.get("status") or {}).get("halt", {}).get("set"):
            c = {"level": "wait", "head": q["owner_decided"], "do": "", "cmd": ""}  # the owner answered; do not ask again
        items.append({"n": q["n"], "note": q.get("note", ""), "session": q.get("session"), "p": p, "c": c})
    done_n = {x["n"] for x in items if x["c"]["level"] == "done"}
    # sessions with no plan ('sessions' in the order file): numbered with the plans, from the owner's judgement in 'after' and 'clash'
    names = tab_names(rows + [dict(s, n="s%d" % i) for i, s in enumerate(cfg.get("sessions") or [])], done_n)
    pos_n = positions(rows, done_n)
    # plan page title: the name of its session tab, or the position alone when no session tab exists
    pages = {os.path.basename(q["dir"]): (names[q["term"]] if q.get("term") else ("done · #%d %s" % (q["n"], q.get("label", "")) if q["n"] in done_n else "%d · #%d %s · no session" % (pos_n[q["n"]], q["n"], q.get("label", "")))) + " · plan" for q in rows}
    for x, q in zip(items, rows):
        if q.get("term") in names:
            x["session"] = '%s / "%s"' % (q.get("session") or "", names[q["term"]])
    page = render(cfg, items, machine([q["dir"] for q in rows]), time.time()).replace("__CSS__", open(os.path.join(SKILL, "assets", "open-plans-page.css")).read())
    tmp = out_path + ".%d.tmp" % os.getpid()
    with open(tmp, "w") as f:
        f.write(page)
    os.replace(tmp, out_path)  # single-writer: the page job; each run writes the whole page
    try:
        tabs = sync_tabs(names, pages) if orca_path() else "no Orca: no tab to name"
    except Exception as e:  # noqa: BLE001 - Orca can take over a minute under load; the page is already written
        tabs = "tabs not synced: %s: %s" % (type(e).__name__, e)
    print(time.strftime("%H:%MZ", time.gmtime()), " ".join("#%d=%s" % (x["n"], x["c"]["level"]) for x in items), tabs)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Write the open-plans page and, when Orca is installed, name the session tabs.")
    p.add_argument("--page", default=OUT, help="the HTML file to write (default: %(default)s)")
    main(os.path.expanduser(p.parse_args().page))
