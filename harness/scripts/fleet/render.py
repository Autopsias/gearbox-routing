#!/usr/bin/env python3
"""Render the First Mate pages from a fleet snapshot.

Every page is one self-contained HTML file: CSS and JS are inlined, there is no
external host of any kind, and the file works opened straight off disk. Nothing
on disk carries a token or a port.

The shared page furniture lives in shell.py and the alert rows in alerts.py;
both are re-exported here, so `render.e(...)` and `render.alert_group(...)` keep
working for render_pages.py and the gate.

  python3 render.py --snapshot fixtures/snapshot.realistic.json --out /tmp/site
"""
import argparse
import contextlib
import fcntl
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "assets"))
import charts  # noqa: E402
from alerts import alert_family, alert_group  # noqa: E402,F401
from money_view import (api_headline, coverage_note, coverage_of,  # noqa: E402,F401
                        floor_note, host_age_days, money_panels, stale_days,
                        sub_api_note, unmeasured_repos, unpriced_models)
from shell import (ASSETS, PAGES, e, legend,  # noqa: E402,F401
                   local_time, money, page, project_path, section, slug)

STATE_COLOURS = {"active": "var(--good)", "stale": "var(--warning)",
                 "blocked": "var(--critical)", "done": "var(--rule)"}
SUB_API = {"Subscription": "var(--s1)", "API": "var(--s2)"}


# ---------------------------------------------------------------- aggregation

def spend(snap, window):
    """project -> model -> {'sub': usd, 'api': usd, 'unpriced': bool}.

    `unpriced` marks a model that ran in this window with no cited price. Its usd
    is 0 because nobody priced it, NOT because nothing ran — two different facts,
    and a total that folds them together reads as complete when it is a floor.
    """
    out = {}

    def cell(project, model):
        return out.setdefault(project, {}).setdefault(
            model, {"sub": 0.0, "api": 0.0, "from_tokens": 0.0, "unpriced": False})

    for provider in ("claude_code", "codex"):
        for project, models in (snap["subscription_usage"].get(provider) or {}).get(
                window, {}).items():
            for model, row in models.items():
                got = cell(project, model)
                got["sub"] += row.get("usd_equiv") or 0.0
                got["unpriced"] |= row.get("usd_equiv") is None
    for project, models in (snap["api_spend"].get("windows") or {}).get(window, {}).items():
        for model, row in models.items():
            got = cell(project, model)
            got["api"] += row.get("usd") or 0.0
            # Kept APART from api on purpose. Phoenix prices LLM-kind spans only, so
            # tokens on a chain or tool span are real money it will never bill for.
            # This is that money, computed from Phoenix's own price rows — an honest
            # figure, but not a measured one, and the page must not add the two.
            got["from_tokens"] += row.get("usd_from_tokens") or 0.0
            got["unpriced"] |= row.get("usd") is None
    return out


def model_colours(snap):
    """Colour follows the model, fleet-wide — a filtered view never repaints."""
    totals = {}
    for window in ("7d", "30d"):
        for models in spend(snap, window).values():
            for model, row in models.items():
                totals[model] = totals.get(model, 0.0) + row["sub"] + row["api"]
    order = sorted(totals, key=lambda m: (-totals[m], m))
    return {m: charts.SERIES[i % len(charts.SERIES)] for i, m in enumerate(order)}


def plan_state(plan):
    if plan["blocked_sessions"] or plan["next_action"] == "blocked":
        return "blocked"
    if plan["stale"]:
        return "stale"
    if plan["lifecycle"] in ("active", "stale-lock"):
        return "active"
    return "done"


def fleet(snap):
    """Everything the pages need, derived once."""
    by_repo: dict[str, dict] = {}  # rows mix lists, counters and flags
    names = [repo["name"] for repo in snap["repos"]]
    for repo in snap["repos"]:
        by_repo[repo["name"]] = {
            "repo": repo, "plans": [], "states": {"active": 0, "stale": 0,
                                                  "blocked": 0, "done": 0},
            "alerts": [], "spend": {}, "uncovered": False, "phoenix": None,
            "page": project_path(repo["name"], names)}
    for plan in snap["plans"]:
        row = by_repo.get(plan["repo"])
        if row is None:
            continue                        # counted by orphans(), never silent
        row["plans"].append(plan)
        row["states"][plan_state(plan)] += 1
    for alert in snap["alerts"]:
        row = by_repo.get(alert.get("repo"))
        if row is not None:
            row["alerts"].append(alert)
    for project, models in spend(snap, "30d").items():
        if project in by_repo:
            by_repo[project]["spend"] = models
    for cov in snap["api_spend"].get("coverage") or []:
        row = by_repo.get(cov["repo"])
        if row is not None:
            row["uncovered"] = bool(cov.get("flagged"))
            row["phoenix"] = cov["state"]
    return by_repo


def orphans(snap):
    """Rows naming a project this snapshot does not list.

    fleet() cannot place them, so they appear in no project card. Dropping them
    quietly is how a filtered fleet comes to read as the whole fleet, so the
    projects block says how many it could not place.
    """
    known = {r["name"] for r in snap["repos"]}
    return {"plans": [p for p in snap["plans"] if p["repo"] not in known],
            "alerts": [a for a in snap["alerts"]
                       if a.get("repo") and a["repo"] not in known]}


def top_model(models):
    """The model with the largest spend here, or None when that cannot be said.

    None when nothing is priced, when a model that ran here has no cited price (it
    could outrank the leader and nothing here can tell), or when two models tie. A
    leader badge is a claim about money; it is not worth a guess.
    """
    if not models or any(m.get("unpriced") for m in models.values()):
        return None
    ranked = sorted(((m["sub"] + m["api"], name) for name, m in models.items()),
                    reverse=True)
    if ranked[0][0] <= 0:
        return None
    if len(ranked) > 1 and ranked[1][0] == ranked[0][0]:
        return None
    return ranked[0][1]


# ------------------------------------------------------------------ projects

def project_card(row, colours, scale_max, prefix=""):
    repo = row["repo"]
    states = row["states"]
    bar = charts.stacked_bar(
        [(states[k], STATE_COLOURS[k], k) for k in ("active", "stale", "blocked")],
        width=300, scale_max=max(states["active"] + states["stale"] +
                                 states["blocked"], 1))
    sub = sum(m["sub"] for m in row["spend"].values())
    api = sum(m["api"] for m in row["spend"].values())
    # Two lanes, never one stacked bar: a shared length would draw sub+api, the
    # exact sum the owner rule forbids (MONEY-03). scale_max may be a single float
    # (one shared cap, e.g. from a test) or a (sub_cap, api_cap) pair.
    tops = scale_max if isinstance(scale_max, (tuple, list)) else (scale_max, scale_max)
    spend_bar = charts.dual_bar([(sub, SUB_API["Subscription"], "Subscription"),
                                 (api, SUB_API["API"], "API")],
                                width=300, tops=tops)
    lead = top_model(row["spend"])
    pill = '<span class="pill %s">%d plan%s blocked</span>' % (
        "crit" if states["blocked"] else "calm", states["blocked"],
        "" if states["blocked"] == 1 else "s")
    badges = '<span class="badge">%d plans</span><span class="badge %s">%s</span>' % (
        repo["plan_count"], "prod" if repo["kind"] == "prod" else "", e(repo["kind"]))
    if row["uncovered"]:
        badges += '<span class="badge warn">no Phoenix</span>'
    if lead:
        badges += ('<span class="badge" title="largest 30-day spend">'
                   '<i class="swatch" style="background:%s;display:inline-block;'
                   'margin-right:5px"></i>%s</span>' % (colours.get(lead, "var(--s1)"),
                                                        e(lead)))
    return ('<div class="proj"><div class="proj-top"><h3><a href="%s%s">'
            '%s</a></h3>%s</div>'
            '<div class="badges">%s</div>'
            '<div><p class="chart-lbl">Plans needing a look</p>%s%s</div>'
            '<div><p class="chart-lbl">30-day spend</p>%s'
            '<div class="kv"><span>subscription <b>%s</b></span>'
            '<span>API <b>%s</b></span></div>%s</div></div>'
            % (prefix, e(row["page"]), e(repo["name"]), pill,
               badges,
               '<svg class="chart" viewBox="0 0 300 14" role="img" aria-label="%s">%s'
               '</svg>' % (e("%d active, %d stale, %d blocked"
                             % (states["active"], states["stale"], states["blocked"])),
                           bar),
               legend([("%d active" % states["active"], STATE_COLOURS["active"]),
                       ("%d stale" % states["stale"], STATE_COLOURS["stale"]),
                       ("%d blocked" % states["blocked"], STATE_COLOURS["blocked"])]),
               '<svg class="chart" viewBox="0 0 300 14" role="img" aria-label="%s">%s'
               '</svg>' % (e("subscription %s, API %s" % (money(sub), money(api))),
                           spend_bar),
               e(money(sub)), e(money(api)),
               floor_note(row["spend"], "this total")))


def projects_block(snap, by_repo, colours, prefix=""):
    totals = {"active": 0, "stale": 0, "blocked": 0, "done": 0}
    for row in by_repo.values():
        for k, v in row["states"].items():
            totals[k] += v
    donut = charts.donut(
        [(k, totals[k], STATE_COLOURS[k]) for k in ("active", "stale", "blocked", "done")],
        size=150, centre_num=str(sum(totals.values())), centre_lbl="plans")
    stale_ages = [p["run_state_age_days"] for p in snap["plans"] if p["stale"]]
    # Subscription and API get their OWN cap, never a shared sum (MONEY-03) — each
    # project's two-lane bar scales against the fleet's largest of that same figure.
    scale_max = (max([sum(m["sub"] for m in r["spend"].values())
                      for r in by_repo.values()] + [1e-9]),
                max([sum(m["api"] for m in r["spend"].values())
                     for r in by_repo.values()] + [1e-9]))
    lost = orphans(snap)
    missing = ""
    if lost["plans"] or lost["alerts"]:
        missing = ('<p class="sub">%d plans and %d alerts name a repository this snapshot '
                   'does not list, so they are in no card below.</p>'
                   % (len(lost["plans"]), len(lost["alerts"])))
    summary = (
        '<div class="tiles" style="margin-bottom:14px">'
        '<div class="tile"><p class="chart-lbl">Every plan, by state</p>'
        '<div style="max-width:170px">%s</div>%s<p class="sub">Each plan is counted '
        'once: blocked first, then stale, then active.</p>%s</div>'
        '<div class="tile"><p class="chart-lbl">Stale plans, by days since last run</p>'
        '%s<p class="sub">%d active plans have not moved in over 14 days.</p></div>'
        '</div>' % (donut,
                    legend([("%s %d" % (k, totals[k]), STATE_COLOURS[k])
                            for k in ("active", "stale", "blocked", "done")]),
                    missing,
                    charts.age_strip(stale_ages, width=420) or
                    '<p class="sub">No stale plans.</p>', len(stale_ages)))
    grid = '<div class="grid">%s</div>' % "".join(
        project_card(by_repo[r["name"]], colours, scale_max, prefix) for r in snap["repos"])
    return section("Repositories", len(snap["repos"]), summary + grid,
                   "every plan by state — a picture of the fleet, not a task list")


# ---------------------------------------------------------------------- pages

def index_page(snap):
    by_repo = fleet(snap)
    colours = model_colours(snap)
    import waiting
    body = waiting.overview(snap, projects_block(snap, by_repo, colours))
    return page("Repositories · First Mate", body, snap, "/projects")


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


@contextlib.contextmanager
def state_lock(target):
    """One writer of snapshot.json at a time: the hourly job and a button of the page."""
    folder = Path(target).parent
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY)              # the folder itself: no lock file beside the snapshot
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def write(out_dir, rel, html):
    """Replace one page, atomically — same idiom as snapshot.write_atomic().

    `path.write_text()` truncates the file and THEN encodes, so one unencodable
    character (a lone surrogate from a model reply reaches the page through
    an alert's text) left index.html at 0 bytes and took the last good
    page with it. Every later render hit the same stored record and the same
    zero. Encoding into a temp file first means a render that cannot be encoded
    leaves the previous page exactly where it was.
    """
    path = Path(out_dir) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(html)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    # The DEFAULT is the live snapshot, not the fixture. Until 2026-09-16 it was the
    # fixture, so `fleet render` and the bare `fleet` command both rendered demo
    # projects and a made-up API total over the real one — a dashboard that reads
    # plausibly and describes nothing. Point the fixture at it with --snapshot.
    ap.add_argument("--snapshot", default=os.path.expanduser(
        "~/.gearbox-state/fleet/snapshot.json"))
    ap.add_argument("--out", default=os.path.expanduser("~/.gearbox-state/fleet/site"))
    args = ap.parse_args(argv)
    snap = load(args.snapshot)
    written = [write(args.out, "index.html", index_page(snap))]
    import render_pages
    written += render_pages.render(snap, args.out)
    for p in written:
        print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
