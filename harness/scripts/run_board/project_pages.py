"""The HTML of the Projects view: the list of projects, and the page of one project. project_facts.py reads the facts."""
import json
import sys
import time
from html import escape as e
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "skills" / "plan-builder" / "scripts"))
import history  # noqa: E402, F401 — it puts the scripts that prototypes.py needs on the path
import prototypes  # noqa: E402
from questions import sentences, upper  # noqa: E402


def many(n, one, more=None):
    return "%d %s" % (n, one if n == 1 else more or one + "s")


def day(date):
    """"2026-12-05" as "5 December", with the year when it is not this year. What is no date stays as it is."""
    try:
        return time.strftime("%-d %B" if date[:4] == time.strftime("%Y") else "%-d %B %Y", time.strptime(date, "%Y-%m-%d"))
    except ValueError:
        return date


def late(p):
    """The checks after a merge that nobody did before their date."""
    return [x for x in p["later"] if x["due"] and x["due"] < time.strftime("%Y-%m-%d")]


def stopping(p):
    """The questions that stop work and are not for the owner."""
    return [q for q in p["questions"] if q["who"] != "you" and (q["stops"] or q["blocking"])]


def to_look(r):
    """Agents made it, and the owner did not speak yet: a run with nobody there writes "waiting"."""
    return r.get("kind") in prototypes.OWNER_LOOK_KINDS and r.get("status") != "skipped" and bool(r.get("evidence")) and str(r.get("owner_look") or "waiting").lower().startswith("waiting")


def button(p, i, words, kind="link"):
    return '<button class="%s" type="button" data-open="%d" data-project="%s">%s</button>' % (kind, i, e(p["address"]), e(words))


def counts(p):
    return {s: sum(r["state"] == s for r in p["reqs"]) for s in ("met", "gap", "never", "soon", "none")}


def in_no_plan(p):
    """The heading of the requirements that no plan has. The specification can say why with one first sentence that they share."""
    why = {r["about"] for r in p["reqs"] if r["state"] == "none"}
    return "In no plan" + (": %s" % (one[0].lower() + one[1:]) if len(why) == 1 and (one := why.pop()) else "")


def standing(p):
    """How far the requirements are, in words."""
    c, all_ = counts(p), len(p["reqs"])
    if not all_:
        return "The specification lists no requirement."
    first = ("%d of %d requirements are not met" % (c["gap"], all_) if c["gap"] else "All %s are met" % many(all_, "requirement") if c["met"] == all_ else
             "%d of %d requirements are met" % (c["met"], all_) if c["met"] else "%s, nothing is checked yet" % many(all_, "requirement")) + "."
    return first + (" %d %s." % (c["none"], in_no_plan(p)[0].lower() + in_no_plan(p)[1:]) if c["none"] else "")


def waits(p, cards):
    """[(title, link)]: what only the owner can do in this project and did not do yet. `cards` are the ones that a tab asks on Today."""
    return [(c["title"], "/") for c in cards] + [(c["title"], "/projects/%s#q%s" % (p["address"], c["id"])) for c in p["asks"] if not c["sent"]]


def reply(p, c):
    """An item: its form, or the answer that the owner gave. Only the Save button sends; projects.js does it."""
    show = "<p class=\"see\">%s</p>" % button(p, c["show"], "Show it", "visit") if c["show"] is not None else ""
    choice = "".join('<label class="opt"><input type="radio" name="%s" value="%s"><span><b>%s</b>%s</span></label>' % (
        c["id"], o["key"], e(o["text"]), "<small>%s</small>" % e(o["detail"]) if o["detail"] else "") for o in c["options"])
    form = ('<form class="reply" data-card="%s" data-seen="%s">%s<label class="own"><span>%s <small>(no passwords)</small></span><textarea rows="2" maxlength="600"></textarea></label>'
            '<div class="send"><button type="submit" disabled>Save</button></div><p class="said" role="alert"></p></form>' % (
                c["id"], c["seen"], "<fieldset><legend class=\"sr\">%s</legend>%s</fieldset>" % (e(c["title"]), choice) if choice else "", "What to change" if choice else "Your answer"))
    if not c["sent"]:
        return show + form
    one = c["sent"]
    words = " ".join(x for x in (one["option"] if one["key"] != "own" else "", one["note"]) if x)
    return show + ('<p class="given"><b>You answered on %s:</b> %s</p><p>It is not in the specification yet. A tab of the project writes it there.</p>'
                   '<details><summary class="visit">Change the answer</summary>%s</details>' % (time.strftime("%-d %B at %H:%M", time.localtime(one["ts"])), e(words), form))


def answers_page(projects):
    """Each item without an answer, one at a time. The browser turns the pages, and a turn never answers."""
    all_ = [(p, c) for p in projects for c in p["asks"] if not c["sent"]]
    if not all_:
        return "One by one", '<p class="crumb"><a href="/projects">All projects</a></p><h1>No question waits for you</h1><p class="advice">The questions that tabs ask are on <a href="/">Today</a>.</p>'
    cards = "".join('<li class="card" id="q%s"><p>%d of %d, <a href="/projects/%s">%s</a></p><h2>%s</h2>%s%s</li>' % (
        c["id"], i, len(all_), e(p["address"]), e(p["name"]), e(c["title"]), "".join("<p>%s</p>" % e(w) for w in c["why"]), reply(p, c)) for i, (p, c) in enumerate(all_, 1))
    return "One by one", ('<p class="crumb"><a href="/projects">All projects</a></p><h1>%s</h1><p class="advice">Only Save sends an answer. Back, Next and a swipe only turn the page.</p>'
                          '<ul class="turns" tabindex="0" aria-label="The questions">%s</ul><div class="turn"><button type="button" data-turn="-1">Back</button><button type="button" data-turn="1">Next</button></div>' % (
                              many(len(all_), "question waits for you", "questions wait for you"), cards))


def other(p):
    """"other " when the owner has questions here too."""
    return "other " if any(q["who"] == "you" for q in p["questions"]) else ""


def behind(p):
    """[(words, place on the page)]: what goes wrong when nobody acts, and is not a question for the owner."""
    n, m, k = len(late(p)), len(stopping(p)), sum(r["state"] == "gap" and r["next"] is None for r in p["reqs"])
    return ([(many(k, "requirement is", "requirements are") + " not met, and no later plan checks " + ("it" if k == 1 else "them"), "whole")] if k else []) + (
        [(many(n, "check after a merge is", "checks after a merge are") + " late", "later")] if n else []) + (
        [(many(m, "question for another person stops", "questions for other people stop") + " work", "others")] if m else [])


def dots(plans):
    return '<ol class="dots">%s</ol>' % "".join('<li class="num %s" title="%s"><span class="sr">Plan </span>%d<span class="sr">, %s</span></li>' % (
        p["state"], e("%s: %s" % (p["short"], p["words"])), p["n"], e(p["words"])) for p in plans)


def list_page(projects, cards, repos):
    """All projects, and what waits for the owner in each."""
    all_ = [(p, waits(p, cards.get(p["address"], []))) for p in projects]
    total, places, asks = sum(len(w) for _, w in all_), sum(bool(w) for _, w in all_), sum(not c["sent"] for p in projects for c in p["asks"])
    rows = ""
    for p, mine in all_:
        also, given = " ".join(words + "." for words, _ in behind(p)), sum(bool(c["sent"]) for c in p["asks"])
        also = " ".join(x for x in (many(given, "answer") + " from you " + ("is" if given == 1 else "are") + " not in the specification yet." if given else "", also) if x)
        rows += ('<li><div><h3><a href="/projects/%s">%s</a></h3><p>%s</p></div><div>%s<p>%s</p></div><div>%s%s</div></li>' % (
            e(p["address"]), e(p["name"]), e(sentences(p["outcome"], 150).replace(" …", "\u00a0…")), dots(p["plans"]), e(standing(p)),
            '<ul class="mine">%s</ul>' % "".join('<li><a href="%s">%s</a></li>' % (e(link), e(title)) for title, link in mine)
            if mine else '<p>Nothing waits for you.</p>', '<p>%s</p>' % e(also) if also else ""))
    seen = {x["state"] for p in projects for x in p["plans"]}
    key = "".join('<li><i class="num %s"></i>%s</li>' % k for k in (("done", "done"), ("run", "runs"), ("stop", "stopped"), ("", "not started")) if k[0] in seen)
    lines = "".join('<li><a href="/%s">%s</a><span>%s</span><span>%s</span></li>' % (e(r["page"]), e(r["name"]), e(r["now"]), many(r["plans"], "plan")) for r in repos)
    return ("Projects", '<h1>%s</h1><p class="advice">%s</p>' % (
        ("%s for you" % many(total, "thing waits", "things wait") if total else "Nothing waits for you"),
        "In %d of your %s.%s" % (places, many(len(projects), "project"), ' <a href="/answers">Answer %s one by one</a>' % ("them" if asks == total else "%d of them" % asks) if asks else "")
        if total else "You have %s." % many(len(projects), "project"))
        + '<section class="part"><div class="hk"><h2>Projects</h2><ul class="signs"><li>Plans, in build order:</li>%s</ul></div><ul class="projs card">%s</ul></section>' % (key, rows)
        + '<section class="part"><h2>Repositories</h2><p>Plans with no project specification are here. <a href="/repositories">See their notices and spending</a></p><ul class="repos">%s</ul></section>' % (lines or "<li>The data job has no list yet.</li>"))


def meter(p):
    """The requirements as one bar. SVG widths, because the page's policy refuses a style in a tag."""
    c, x, bar, words = counts(p), 0.0, "", []
    for state, name in (("met", "met"), ("gap", "not met"), ("never", "never checked"), ("soon", "not checked yet"), ("none", "in no plan")):
        if c[state]:
            width = 100 * c[state] / len(p["reqs"])
            bar += '<rect class="%s" x="%.2f%%" width="%.2f%%" height="12"/>' % (state, x, width)
            x += width
            words.append('<li><i class="q %s"></i><b>%d</b> %s</li>' % (state, c[state], name))
    return '<div class="howfar"><svg width="100%%" height="12" aria-hidden="true">%s</svg><ul class="signs"><li><b>%s</b></li>%s</ul></div>' % (bar, many(len(p["reqs"]), "requirement"), "".join(words)) if p["reqs"] else ""


def who_next(p, r):
    return "Plan %d checks it again" % p["plans"][r["next"]]["n"] if r["next"] is not None else "No later plan checks it"


def requirement(p, r):
    """One requirement as a line that opens: its full words, and each check with its proof."""
    word = {"met": "Met", "gap": "Not met", "never": "Never checked", "soon": "Not checked yet", "none": "In no plan"}
    story = "".join("<li><b>%s</b> in plan %d%s%s</li>" % (word[c["s"]], p["plans"][i]["n"], ", " + day(c["d"]) if c["d"] else "", ". " + e(c["proof"]) if c["proof"] else "")
                    for i, c in sorted(r["on"].items(), reverse=True) if c["s"] != "soon")
    side = who_next(p, r) if r["state"] == "gap" else "" if r["state"] == "none" else word[r["state"]]       # its heading says "In no plan"
    return '<li><details><summary><i class="q %s"></i><span>%s</span>%s</summary><p>%s</p><ul>%s</ul></details></li>' % (
        r["state"], e(r["short"]), side and '<em%s>%s</em>' % (' class="bad"' if r["state"] == "gap" and r["next"] is None else "", e(side)), e(" ".join(x for x in (r["id"] + ".", r["about"] and r["about"] + ".", r["rest"] or r["short"] + ".") if x)), story)


def plan_line(p, x):
    here = [r for r in p["reqs"] if x["i"] in r["on"]]
    soon, met = [r for r in here if r["on"][x["i"]]["s"] == "soon"], sum(r["now"] == x["i"] and r["state"] == "met" for r in here)
    moved = sum(r["now"] is not None and r["now"] > x["i"] for r in here)
    done = ", and ".join(w for w in (many(met, "requirement") + " met" if met else "", (str(moved) if met else many(moved, "requirement")) + " that a later plan checked again" if moved else "") if w)
    again = sum(r["now"] is not None or r["next"] != x["i"] for r in soon)          # an earlier plan checks it too
    share = "" if not again else " again" if again == len(soon) else ", %d of them again" % again
    return ('<li class="%s"><span class="num %s">%d</span><div><h4>%s</h4>%s<p>%s</p></div><div>%s</div></li>' % (
        x["state"], x["state"], x["n"], e(x["short"]), "<p>%s</p>" % e(more) if (more := upper(x["title"][len(x["short"]):].strip(" :,"))) else "", e(upper(x["words"]) + "."),
        many(len(soon), "requirement") + " to check" + share if soon else done))


def whole(p):
    """The plans and the requirements as text. projects.js draws the same facts as a building."""
    bad = [r for r in p["reqs"] if r["state"] == "gap"]
    bad.sort(key=lambda r: r["next"] is not None)
    groups = ""
    for x in [*p["plans"], None]:
        mine = [r for r in p["reqs"] if r["first"] == (x["i"] if x else None)]
        if mine:
            groups += '<h4>%s</h4><ul class="miss">%s</ul>' % (e("Plan %d, %s" % (x["n"], x["short"]) if x else "In no plan"), "".join(requirement(p, r) for r in mine))
    plans = '<section><h3>Plans, in build order</h3><ol class="way">%s</ol></section>' % "".join(plan_line(p, x) for x in p["plans"])
    miss = '<section><h3>Not met, and who acts next</h3><ul class="miss">%s</ul></section>' % "".join(requirement(p, r) for r in bad) if bad else ""
    lost = "".join(requirement(p, r) for r in p["reqs"] if r["state"] == "none")
    miss += '<section><h3>%s</h3><ul class="miss">%s</ul></section>' % (e(in_no_plan(p)), lost) if lost else ""
    every = '<details class="every"><summary>All %s, with the proof</summary>%s</details>' % (many(len(p["reqs"]), "requirement"), groups)
    facts = {"name": p["name"], "lost": in_no_plan(p), "plans": [{k: x[k] for k in ("n", "short", "title", "state", "words")} for x in p["plans"]],
             "reqs": [{**{k: r[k] for k in ("id", "short", "rest", "about", "now", "next", "first", "state", "healed")}, "on": {i: {**c, "d": day(c["d"])} for i, c in r["on"].items()}} for r in p["reqs"]]}
    return ('<section class="part" id="whole"><h2>The whole project</h2><p id="note">Each plan and each requirement.</p>'
            '<div class="tower aslist" data-project="%s"><div class="aslines">%s%s%s</div></div></section>' % (e(json.dumps(facts, ensure_ascii=False)), plans, miss, every))


def project_page(p, cards):
    tiles = "".join('<li class="card"><h3>%s</h3><p>Today asks it.</p><a href="/">Answer it on Today</a></li>' % e(c["title"]) for c in cards)
    asks = ["".join('<li class="card" id="q%s"><h3>%s</h3>%s%s</li>' % (c["id"], e(c["title"]), "".join("<p>%s</p>" % e(w) for w in c["why"]), reply(p, c))
                    for c in p["asks"] if bool(c["sent"]) == sent) for sent in (False, True)]
    asked = "".join('<section class="part"><h2>%s</h2>%s</section>' % (title, '<ul class="yours">%s</ul>' % some if some else "<p>Nothing.</p>")
                    for title, some in (("Waits for you", tiles + asks[0]), ("You answered", asks[1])) if some or title != "You answered")
    asked += '<p class="also">Also: %s.</p>' % " · ".join('<a href="#%s">%s</a>' % (place, words) for words, place in behind(p)) if behind(p) else ""
    boxes = ""
    kept = p["prototypes"]
    if kept is None:
        boxes += "<section><h2>Prototypes</h2><p>Not read: a record is damaged.</p></section>"
    elif kept:
        now = [r for r in kept if to_look(r)]
        tried, left = ([r for r in kept if r.get("status") in some and r not in now] for some in (prototypes.RAN, ("planned",)))      # each one counts once
        skipped = [r for r in kept if r.get("status") == "skipped"]
        fold = "".join('<details><summary><b>%d</b> %s</summary><ul>%s</ul></details>' % (len(rows), words, "".join("<li>%s</li>" % e(str(r.get("question") or r.get("id"))) for r in rows))
                       for words, rows in (("for you to look at", now), ("to come", left), ("answered", tried), ("skipped, with a reason", skipped)) if rows)
        boxes += "<section><h2>%s</h2>%s</section>" % (many(len(kept), "prototype"), fold)
    for kind, title in (("document", "Documents"), ("view", "To show other people")):
        lines = "".join("<li>%s</li>" % button(p, i, name) for i, (name, _, k) in enumerate(p["files"]) if k == kind)
        boxes += '<section><h2>%s</h2><ul class="docs">%s</ul></section>' % (title, lines) if lines else ""
    others = [q for q in p["questions"] if q["who"] != "you"]
    if others:
        others.sort(key=lambda q: not (q["stops"] or q["blocking"]))
        line = ["<li>%s<small>%s</small></li>" % (e(q["title"]), e(" · ".join(x for x in (upper(q["who"]) or "Nobody is named", "stops " + q["stops"] if q["stops"] else "stops work" if q["blocking"] else "", q["about"]) if x))) for q in others]
        first = max(4, sum(bool(q["stops"] or q["blocking"]) for q in others))               # each one that stops work, and then a fold
        more = '<details><summary>%d more</summary><ul class="docs">%s</ul></details>' % (len(line) - first, "".join(line[first:])) if len(line) > first else ""
        boxes += '<section id="others"><h2>%s</h2><ul class="docs">%s</ul>%s</section>' % (many(len(others), other(p) + "open question"), "".join(line[:first]), more)
    if p["later"]:
        title, line = {r["id"]: r["short"] for r in p["reqs"]}, ""
        for x in sorted(p["later"], key=lambda x: x["due"] or "9"):
            number, _, when = x["id"].partition("-")                             # "R10-after-landing", "R15-release-1.2"
            line += "<li>After %s: %s<small%s>%s</small><details><summary>What to check</summary><p>%s</p></details></li>" % (
                "the merge" if when == "after-landing" else e(when.removeprefix("after-").replace("-", " ")), e(title.get(number, x["id"])), ' class="bad"' if x in late(p) else "",
                e(("Late: it was due " if x in late(p) else "Due ") + day(x["due"]) if x["due"] else "No date"), e(x["proof"]))
        box = '<section id="later"><h2>%s after a merge</h2><ul class="docs">%s</ul></section>' % (many(len(p["later"]), "check"), line)
        boxes = box + boxes if late(p) else boxes + box
    unread = '<p class="bad">%s of SPEC.md %s in a form that this page cannot read.</p>' % (many(p["unread"], "line"), "is" if p["unread"] == 1 else "are") if p["unread"] else ""
    short = sentences(p["outcome"], 320)
    goal = '<p class="advice">%s</p>' % e(short) + ('<details class="goal"><summary>The whole goal</summary><p>%s</p></details>' % e(p["outcome"]) if short.endswith(" …") or len(short) < len(p["outcome"]) - 1 else "")
    return (p["name"], '<p class="crumb"><a href="/projects">All projects</a></p><h1>%s</h1>%s%s%s%s%s<div class="boxes">%s</div>'
            '<p class="foot">Read from the copy that changed last, on %s: %s</p>' % (
                e(p["name"]), goal, meter(p), unread, asked, whole(p), boxes, time.strftime("%-d %B, %H:%M", time.localtime(p["when"])) if p["when"] else "no commit", e(p["folder"])))
