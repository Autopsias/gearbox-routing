#!/usr/bin/env python3
"""The deeper First Mate pages: one per project, one for money, one for the
follow-ups. Same shell, same cards and the same inline-SVG charts as
the landing page — render.py owns those pieces.
"""
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent / "assets"), str(Path(__file__).resolve().parent.parent)]
import charts  # noqa: E402
import followup  # noqa: E402
import render as R  # noqa: E402
import waiting  # noqa: E402

WINDOWS = ("30d", "7d")
STATE_ORDER = {"blocked": 0, "stale": 1, "active": 2, "done": 3}
# A plan's state
# is a pill everywhere on the page, never its own one-off "state" chip.
STATE_PILL = {"blocked": "crit", "stale": "warn", "active": "ok", "done": "calm"}


# One rule for a host reading's age, shared with the Money panels that now
# print it beside the headline figure (money_view.stale_days).
host_age_days = R.host_age_days


def tile(label, value, sub="", cls=""):
    return ('<div class="tile %s"><p class="k">%s</p><p class="v">%s</p>'
            '<p class="sub">%s</p></div>' % (cls, R.e(label), R.e(value), R.e(sub)))


def window_switch():
    return ('<div class="switch" role="group" aria-label="Time window">%s</div>'
            % "".join('<button type="button" data-window="%s" aria-pressed="%s">'
                      'Last %s</button>' % (w, "true" if i == 0 else "false", w[:-1] +
                                            " days")
                      for i, w in enumerate(WINDOWS)))


# ------------------------------------------------------------- project page

def plan_rows(plans):
    rows = ""
    for p in plans:
        state = R.plan_state(p)
        age = p["run_state_age_days"]
        name = p["title"] or p["plan"]
        link = ('<a class="plan-name" href="%s" title="%s">%s</a>'
                % (R.e(p["plan_url"]), R.e(p["plan"]), R.e(name))
                if p["plan_url"] else
                '<span class="plan-name" title="%s">%s</span>' % (R.e(p["plan"]),
                                                                  R.e(name)))
        rows += ('<tr><td>%s</td><td><span class="pill %s">%s</span></td>'
                 '<td class="num">%s</td><td>%s</td></tr>'
                 % (link, STATE_PILL[state], state,
                    "—" if age is None else "%dd" % round(age),
                    R.e(p["next_action"] or "—")))
    return ('<div class="scroll-x"><table><thead><tr><th>Plan</th><th>State</th>'
            '<th>Last run</th><th>Next action</th></tr></thead><tbody>%s</tbody>'
            '</table></div>' % rows)


def project_page(snap, row, colours):
    repo = row["repo"]
    states = row["states"]
    live = sorted([p for p in row["plans"] if R.plan_state(p) != "done"],
                  key=lambda p: (STATE_ORDER[R.plan_state(p)],
                                 -(p["run_state_age_days"] or 0)))
    done = [p for p in row["plans"] if R.plan_state(p) == "done"]
    sub = sum(m["sub"] for m in row["spend"].values())
    api = sum(m["api"] for m in row["spend"].values())

    head = ('<section><div class="eyebrow"><span>Project</span></div>'
            '<h1 style="font-size:clamp(26px,5vw,36px)">%s</h1>'
            '<p class="lede">%s checkout at <code>%s</code>.%s</p>'
            '<div class="tiles">%s%s%s%s%s</div>%s</section>'
            % (R.e(repo["name"]), R.e(repo["kind"]), R.e(repo["path"]),
               " No Phoenix host covers it, so its API spend is invisible."
               if row["uncovered"] else "",
               tile("Plans", repo["plan_count"], "%d not finished" % (
                   states["active"] + states["stale"] + states["blocked"])),
               tile("Blocked", states["blocked"], "waiting on a fix", ""),
               tile("Stale", states["stale"], "no run in 14+ days"),
               # Two tiles, never one: owner rule, subscription value and API money
               # are never added together (MONEY-02).
               tile("Subscription usage, at API prices", R.money(sub),
                    "what this would cost without the subscription"),
               tile("Real money spent", R.money(api),
                    "No Phoenix host covers it" if row["uncovered"] else
                    "billed by the provider"),
               R.floor_note(row["spend"], "the 30-day subscription and API breakdown")))

    by_model = sorted(row["spend"].items(),
                      key=lambda kv: -(kv[1]["sub"] + kv[1]["api"]))
    # width/value_w wider than the chart's own default: the note is now two figures
    # side by side ("$X subscription · $Y API"), not one short amount (MONEY-02).
    spend_body = R.legend([(k, v) for k, v in R.SUB_API.items()]) + charts.bar_rows(
        [(m, [(v["sub"], "Subscription"), (v["api"], "API")], R.sub_api_note(v["sub"], v["api"]))
         for m, v in by_model], R.SUB_API, width=760, value_w=190,
        split_scale=True) if by_model else (
        '<p class="empty">No spend recorded for this project in the last 30 days.</p>')

    body = (head
            + R.section("Spend by model", None,
                        '<div class="scroll-x">%s</div>' % spend_body,
                        "last 30 days, subscription and API side by side")
            + R.section("Plans", len(row["plans"]), plan_rows(live) + (
                '<details class="more"><summary>%d finished plans</summary>%s</details>'
                % (len(done), plan_rows(done)) if done else ""),
                "blocked first, then stale")
            # Facts only: an alert that needs the owner is asked on Today.
            + waiting.look_block({**snap, "alerts": [a for a in snap["alerts"]
                                                     if a.get("repo") == repo["name"]]}))
    return R.page("%s · First Mate" % repo["name"], body, snap, "")


# ---------------------------------------------------------------- costs page

def costs_panel(snap, window, colours):
    data = R.spend(snap, window)
    projects = sorted(data, key=lambda p: -sum(m["sub"] + m["api"]
                                               for m in data[p].values()))
    models = sorted({m for v in data.values() for m in v},
                    key=lambda m: -sum(v.get(m, {}).get("sub", 0) +
                                       v.get(m, {}).get("api", 0)
                                       for v in data.values()))
    api = sum(m["api"] for v in data.values() for m in v.values())

    from_tokens = sum(m.get("from_tokens", 0.0) for v in data.values() for m in v.values())
    # Third tile only when there is something to say. A $0.00 "priced from tokens"
    # on every host would train the eye to ignore the one host where it is $20.
    extra = ('<div class="tiles">%s</div>'
             % tile("API, priced from tokens", R.money(from_tokens),
                    "tokens Phoenix holds but will not cost, at its own list prices",
                    "lead-3")) if from_tokens else ""
    # missing/repos feed coverage_note below — unmeasured_repos() is the ONE place
    # that decides which repos the API figure does not cover.
    missing = R.unmeasured_repos(snap)
    repos = len(R.coverage_of(snap))
    # Two panels, never one: adding sub to api never happens.
    money_html = R.money_panels(data, snap, api) + extra
    # `from_tokens` rides along, or the note lists a model as simply unpriced while
    # the tile beside it prices that same model by name.
    floor = R.floor_note({m: {"unpriced": any(v.get(m, {}).get("unpriced")
                                               for v in data.values()),
                              "from_tokens": sum(v.get(m, {}).get("from_tokens") or 0.0
                                                 for v in data.values())}
                          for m in models}, "this total") + R.coverage_note(missing, repos)
    bars = R.legend([(k, v) for k, v in R.SUB_API.items()]) + charts.bar_rows(
        [(p, [(sum(m["sub"] for m in data[p].values()), "Subscription"),
              (sum(m["api"] for m in data[p].values()), "API")],
          # A bare `None` here falls back to bar_rows' own total-of-the-row label
          # — sub + api added together. Say both figures instead (MONEY-02).
          R.sub_api_note(sum(m["sub"] for m in data[p].values()),
                         sum(m["api"] for m in data[p].values())))
         for p in projects], R.SUB_API, width=760, value_w=190, split_scale=True)
    grid = charts.heatmap(projects, models,
                          {(p, m): data[p].get(m, {}).get("sub", 0) +
                           data[p].get(m, {}).get("api", 0)
                           for p in projects for m in models},
                          fmt=R.money)

    rates = ""
    for provider, wins in (snap["subscription_usage"].get("cache_hit_rate") or {}).items():
        for project, rate in sorted((wins.get(window) or {}).items()):
            rates += charts.meter(rate, width=300,
                                  label="%s · %s" % (provider.replace("_", " "), project))
    return ('<div data-window-panel="%s"%s>%s'
            '<p class="chart-lbl" style="margin-top:24px">Spend by project</p>'
            '<div class="scroll-x">%s</div>'
            '<p class="chart-lbl" style="margin-top:24px">Project by model</p>'
            '<div class="scroll-x">%s</div>'
            '<p class="chart-lbl" style="margin-top:24px">Cache hit rate — the share '
            'of input tokens read from cache</p><div class="grid">%s</div></div>'
            % (window, "" if window == WINDOWS[0] else " hidden", money_html + floor, bars,
               grid, rates or '<p class="empty">No cache figures in this window.</p>'))


def host_status_cell(h, generated_at):
    """A cached host says how stale its number is, in days — not a timestamp a
    reader has to do the subtraction on themselves."""
    if h.get("status") == "cached":
        days = host_age_days(h.get("checked_at"), generated_at)
        if days is not None:
            return '<span class="pill calm">data is %d days old</span>' % days
    stamp = (" · %s" % R.local_time(h["checked_at"])) if h.get("checked_at") else ""
    return R.e("%s%s" % (h["status"], stamp))


def costs_page(snap, colours):
    cov = snap["api_spend"].get("coverage") or []
    hosts = snap["api_spend"].get("hosts") or []

    cover_rows = "".join(
        '<tr><td>%s</td><td><span class="state s-%s">%s</span></td><td>%s</td></tr>'
        % (R.e(c["repo"]), "blocked" if c.get("flagged") else
           ("active" if c["state"] == "covered" else "stale"),
           R.e("no Phoenix" if c.get("flagged") else c["state"].replace("-", " ")),
           R.e(", ".join(c.get("clients") or []) or "—"))
        for c in cov)
    host_rows = "".join(
        '<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>'
        % (R.e(h["repo"]), R.e(h["url"]), R.e(h["reach"]),
           host_status_cell(h, snap.get("generated_at")))
        for h in hosts)

    # The unpriced-model sentence lives once per window panel (floor_note, below,
    # names the model by name and says the total is a floor) — this page never
    # says it a second time in different words.
    body = ('<section><div class="eyebrow"><span>Costs</span></div>'
            '<h1 style="font-size:clamp(26px,5vw,36px)">Where the money goes</h1>'
            '<p class="lede">Subscription use is priced as if it were API spend, so '
            'the two figures are comparable. Only "Real money spent" is real money.</p>'
            '%s</section><section>%s%s</section>'
            % (window_switch(),
               costs_panel(snap, WINDOWS[0], colours),
               costs_panel(snap, WINDOWS[1], colours)))
    body += R.section(
        "Cost observability", len([c for c in cov if c.get("flagged")]),
        '<div class="scroll-x"><table><thead><tr><th>Repo</th><th>Phoenix</th>'
        '<th>LLM clients</th></tr></thead><tbody>%s</tbody></table></div>'
        '<p class="chart-lbl" style="margin-top:20px">Phoenix hosts</p>'
        '<div class="scroll-x"><table><thead><tr><th>Repo</th><th>URL</th>'
        '<th>Reach</th><th>Status</th></tr></thead><tbody>%s</tbody></table></div>'
        % (cover_rows or '<tr><td colspan="3">—</td></tr>',
           host_rows or '<tr><td colspan="4">No Phoenix host configured.</td></tr>'),
        "a flagged repo runs an LLM client with nothing watching its cost")
    return R.page("Fleet Costs · First Mate", body, snap, "/money")


# ------------------------------------------------------------- follow-ups page

SHOWN_CLOSED = 30


def followup_controls(i):
    """Move / drop, and "Mark done" for a booked item. An item that waits for the owner is
    answered on Today only. Run Board runs them; opened from disk the page names the command."""
    if i["status"] not in ("open", "needs-you"):
        return ""
    need = i["status"] == "needs-you"
    btn = '<button type="button" class="fu-act" data-op="%s" data-id="%s" data-seen="%s">%s</button>'
    seen = followup.mark(i)
    return ('<details class="defer fu"><summary>%s</summary>'
            '<div class="defer-row"><label class="grow"><input type="text" class="fu-text defer-words" '
            'maxlength="2000" placeholder="%s"></label>%s</div>'
            '<div class="defer-row"><label>Move to <input type="date" class="fu-date"></label>%s%s</div>'
            '<p class="hold-result"></p></details>'
            % ("Move or drop it" if need else "Act on it",
               "why you drop it" if need else "what you found, or why you drop it",
               "" if need else btn % ("answer", R.e(i["id"]), seen, "Mark done"),
               btn % ("move", R.e(i["id"]), seen, "Move"), btn % ("drop", R.e(i["id"]), seen, "Drop it")))


def followup_row(i):
    out = '<div class="tile"><p class="chart-lbl">%s · due %s · %s</p><p><b>%s</b></p>' % (
        R.e(i["id"]), R.e(i["due"]), R.e(Path(i.get("repo") or "-").name), R.e(i["title"]))
    need = i["status"] == "needs-you"
    for label, key in (("Result", "result"), ("Your call", "needs_you"), ("Check", "check")):
        if i.get(key) and not (need and key == "needs_you"):
            out += "<p>%s: %s</p>" % (label, R.e(i[key]))
    if need:
        out += '<p>This one waits for you: <a href="/">asked on Today</a>.</p>'
    return out + followup_controls(i) + "</div>"


def followups_page(snap):
    items = snap.get("followups", [])
    body = ('<section><div class="eyebrow"><span>Follow-ups</span></div>'
            '<h1 style="font-size:clamp(26px,5vw,36px)">Every check booked for a later day</h1>'
            '<p class="lede">Sessions book these, and they outlive the session. A daily runner '
            'does each check on its date and writes the result here. Move or drop an item with '
            'its buttons on Run Board; one that waits for your answer is asked on Today. '
            'To book one, type <code>/followups</code> in any Claude session.</p></section>')
    cards = lambda rows: ('<div class="cards">%s</div>' % "".join(map(followup_row, rows))  # noqa: E731
                          if rows else '<p class="empty">None.</p>')
    waiting = sorted((i for i in items if i["status"] in ("open", "needs-you")),
                     key=lambda i: str(i["due"]))
    closed = sorted((i for i in items if i["status"] in ("done", "dropped")),
                    key=lambda i: str(i.get("closed") or ""), reverse=True)
    body += R.section("Open", len(waiting), cards(waiting), "by date")
    if closed:
        total = ('<p class="lede">The newest %d of %d items closed in the last 14 days.</p>'
                 % (min(len(closed), SHOWN_CLOSED), len(closed)))
        body += R.section("Closed", len(closed), total + cards(closed[:SHOWN_CLOSED]))
    return R.page("Follow-ups · First Mate", body, snap, "/followups")


def render(snap, out_dir):
    colours = R.model_colours(snap)
    by_repo = R.fleet(snap)
    # An older render left this page on disk; its old list must not be shown again.
    (Path(out_dir) / "decisions.html").unlink(missing_ok=True)
    written = [R.write(out_dir, "costs.html", costs_page(snap, colours)),
               R.write(out_dir, "followups.html", followups_page(snap))]
    for repo in snap["repos"]:
        rel = by_repo[repo["name"]]["page"]
        if any(p == Path(out_dir) / rel for p in written):
            # project_path() keeps this from happening; a silent overwrite here
            # would lose a project's page, so it is an error, never a warning.
            raise ValueError("two repos would write %s" % rel)
        written.append(R.write(out_dir, rel,
                               project_page(snap, by_repo[repo["name"]], colours)))
    return written


if __name__ == "__main__":
    raise SystemExit(R.main())
