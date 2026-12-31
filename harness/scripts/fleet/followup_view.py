"""Follow-ups page rendering: unmistakable date horizons, recurring vs one-off separation,
and an inline review-unneeded queue so future automated checks never feel urgent today.
"""
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import followup
import render as R
import schedule

SHOWN_CLOSED = 30
STOP_WORDS = {
    "check", "after", "from", "with", "that", "this", "have", "does", "still",
    "when", "into", "plan", "days", "first", "next", "open", "more", "than",
    "runs", "only", "their", "they", "about", "before", "each", "every", "your",
}
SCHEDULED_ROUTINES = (                     # the job of `fleet schedule`, or None for the runner of the ledger
    (None, "Follow-up runner", "Daily · 09:07", "Runs every due agent check in the ledger and surfaces decisions on Today."),
    ("fleet-snapshot", "Fleet snapshot", "Hourly", "Refreshes plans, alerts and spend."),
    ("live-probes", "Live app probes", "Periodic", "Opens your own websites and reports the ones that fail."),
    ("repo-health-overnight", "Repo health overnight", "Weekly · Mon 03:30", "Runs full test suites, SAST, and secrets scans across repos."),
    ("disk-snapshot", "Disk snapshot", "Daily · 05:10", "Records Mac disk usage trends (read-only)."),
)


def _due_dt(item):
    try:
        return followup.parse_due(item["due"])
    except (ValueError, KeyError):
        return datetime.max


def _ref_date(snap):
    raw = str((snap or {}).get("generated_at") or "")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
    except ValueError:
        return followup.now()


def date_badge(item, ref):
    """(bucket, pill_cls, primary_label, sub_label) — unmistakable timing so future items stay calm."""
    due = _due_dt(item)
    if due == datetime.max:
        return "later_month", "calm", str(item.get("due") or "Undated"), ""
    days = (due.date() - ref.date()).days
    cal = due.strftime("%-d %b") if due.year == ref.year else due.strftime("%-d %b %Y")
    clock = " · %s" % due.strftime("%H:%M") if "T" in str(item.get("due") or "") else ""
    if item["status"] == "needs-you":
        return "needs_you", "crit", "Needs you now", "Checked · due %s" % cal
    if days < 0:
        ago = abs(days)
        return "today", "crit", "Overdue %dd · %s" % (ago, cal), "Runner missed or late"
    if days == 0:
        return "today", "warn", "Today · %s%s" % (cal, clock), "Runs today"
    if days == 1:
        return "next7", "ok", "Tomorrow · %s" % cal, "Auto-runs 09:07" if item.get("who") != "owner" else "Your reminder"
    if days <= 7:
        return "next7", "calm", "In %d days · %s" % (days, cal), "Scheduled — no action today"
    if days <= 31:
        return "later_month", "calm", "In %d days · %s" % (days, cal), "Future — no action today"
    return "beyond", "calm", "%s (in %dd)" % (cal, days), "Far future — no action today"


def _title_words(title):
    return {w.rstrip("s") for w in re.findall(r"[a-z]{4,}", str(title or "").lower()) if w not in STOP_WORDS}


def review_reasons(items, ref):
    """{id: [reason, ...]} for open items that may be redundant, stale, or unneeded."""
    reasons = defaultdict(list)
    by_repo = defaultdict(list)
    for i in items:
        if i["status"] not in ("open", "needs-you"):
            continue
        by_repo[Path(i.get("repo") or "-").name].append(i)
        due = _due_dt(i)
        if due != datetime.max and (due.date() - ref.date()).days < -1 and i["status"] == "open":
            reasons[i["id"]].append("Overdue by %d days" % abs((due.date() - ref.date()).days))
        if str(i.get("check") or "").startswith("Re-booked"):
            reasons[i["id"]].append("Re-booked check — confirm still worth running")
        if not str(i.get("waits_for") or "").strip():
            reasons[i["id"]].append("No waits-for reason recorded")
    for repo_items in by_repo.values():
        word_sets = [(i, _title_words(i.get("title"))) for i in repo_items]
        for idx, (a, wa) in enumerate(word_sets):
            if len(wa) < 3:
                continue
            for b, wb in word_sets[idx + 1:]:
                inter = wa & wb
                if len(inter) >= 3 and len(inter) / max(1, min(len(wa), len(wb))) >= 0.55:
                    reasons[a["id"]].append("Similar to %s (%s)" % (b["id"], b["due"][:10]))
                    reasons[b["id"]].append("Similar to %s (%s)" % (a["id"], a["due"][:10]))
    return {k: list(dict.fromkeys(v))[:3] for k, v in reasons.items()}


def followup_controls(i, default_drop=""):
    """Move / drop, and 'Mark done' for a booked item. Needs-you items are answered on Today only."""
    if i["status"] not in ("open", "needs-you"):
        return ""
    need = i["status"] == "needs-you"
    btn = '<button type="button" class="fu-act" data-op="%s" data-id="%s" data-seen="%s">%s</button>'
    seen = followup.mark(i)
    val = (' value="%s"' % R.e(default_drop)) if default_drop else ""
    return ('<details class="defer fu"><summary>%s</summary>'
            '<div class="defer-row"><label class="grow"><input type="text" class="fu-text defer-words" '
            'maxlength="2000"%s placeholder="%s"></label>%s</div>'
            '<div class="defer-row"><label>Move to <input type="date" class="fu-date"></label>%s%s</div>'
            '<p class="hold-result"></p></details>'
            % ("Move or drop" if need else "Act / move / drop", val,
               "why you drop it" if need else "what you found, or why you drop it",
               "" if need else btn % ("answer", R.e(i["id"]), seen, "Mark done"),
               btn % ("move", R.e(i["id"]), seen, "Move"), btn % ("drop", R.e(i["id"]), seen, "Drop it")))


def followup_row(i, ref=None, flags=()):
    """Compact, date-clear follow-up card. Keeps full check text folded so the page stays scannable."""
    ref = ref or followup.now()
    repo = Path(i.get("repo") or "-").name
    cadence = followup.cadence_of(i)
    need = i["status"] == "needs-you"
    closed = i["status"] in ("done", "dropped")
    bucket, pill_cls, date_lbl, date_sub = date_badge(i, ref)
    who_badge = ('<span class="pill warn">Your reminder</span>' if i.get("who") == "owner"
                 else '<span class="pill calm">Auto check</span>')
    cad_badge = '<span class="pill ok">%s</span>' % R.e(cadence) if cadence else ""
    date_pill = ('<span class="pill calm">%s</span>' % R.e(i["status"].title()) if closed
                 else '<span class="pill %s">%s</span>' % (pill_cls, R.e(date_lbl)))
    flag_html = "".join('<span class="pill crit">%s</span>' % R.e(f) for f in flags)
    search_blob = "%s %s %s %s" % (i["id"], repo, i.get("title") or "", i.get("due") or "")
    out = ('<article class="fu-card" data-fu-repo="%s" data-fu-q="%s" data-fu-bucket="%s">'
           '<div class="fu-top">'
           '<div class="fu-badges">%s%s%s<span class="pill proj">%s</span><span class="fu-id">%s</span></div>'
           '%s'
           '</div>'
           '<h3 class="fu-title">%s</h3>'
           % (R.e(repo), R.e(search_blob.lower()), bucket,
              date_pill, who_badge, cad_badge, R.e(repo), R.e(i["id"]),
              '<span class="fu-sub">%s</span>' % R.e(date_sub) if date_sub and not closed else "",
              R.e(i["title"])))
    if flag_html:
        out += '<div class="fu-flags">%s</div>' % flag_html
    if i.get("waits_for") and not closed:
        out += '<p class="fu-wait"><b>Waits for:</b> %s</p>' % R.e(i["waits_for"])
    if i.get("result"):
        out += '<p class="fu-res"><b>Result:</b> %s</p>' % R.e(i["result"])
    if need:
        out += '<p class="fu-call">This one waits for you: <a href="/">asked on Today</a>.</p>'
    if i.get("check"):
        out += '<details class="fu-check"><summary>Check instructions</summary><p>%s</p></details>' % R.e(i["check"])
    default_drop = flags[0] if flags else ""
    return out + followup_controls(i, default_drop=default_drop) + "</article>"


def _horizon_block(title, hint, rows, ref, reasons, folded=False):
    if not rows:
        return ""
    body = '<div class="fu-list">%s</div>' % "".join(followup_row(i, ref, reasons.get(i["id"], ())) for i in rows)
    if folded:
        return ('<details class="fu-fold"><summary><b>%s</b> <span class="count">%d</span>'
                '<span class="fu-fold-hint">%s</span></summary>%s</details>'
                % (R.e(title), len(rows), R.e(hint), body))
    return ('<div class="fu-group"><div class="fu-ghead"><h3>%s</h3><span class="count">%d</span>'
            '<p>%s</p></div>%s</div>' % (R.e(title), len(rows), R.e(hint), body))


def routines():
    """The routines that this computer has: a new setup installed none of them."""
    return [(name, cadence, desc) for job, name, cadence, desc in SCHEDULED_ROUTINES
            if (schedule.installed(job) if job else followup.last_run())]


def _routines_panel(here):
    if not here:
        return ""
    rows = "".join(
        '<li><div><b>%s</b><span class="fu-routine-desc">%s</span></div><em>%s</em></li>'
        % (R.e(name), R.e(desc), R.e(cadence))
        for name, cadence, desc in here)
    return ('<div class="panel fu-routines"><h3>Always-on recurring schedules</h3>'
            '<p class="lede">These run automatically on a fixed cadence — separate from one-off dated follow-ups.</p>'
            '<ul class="list">%s</ul></div>' % rows)


def _followups_head(all_buckets, buckets, waiting, oneoffs, recurring, review_items, closed, jobs):
    repos = sorted({Path(i.get("repo") or "-").name for i in waiting})
    repo_opts = '<option value="">All repositories (%d)</option>' % len(repos) + "".join(
        '<option value="%s">%s</option>' % (R.e(r), R.e(r)) for r in repos)

    def tile(label, val, sub, cls=""):
        return '<div class="tile %s"><p class="k">%s</p><b>%d</b><span>%s</span></div>' % (cls, R.e(label), val, R.e(sub))

    n_need = len(all_buckets["needs_you"])
    n_today, n_today_one = len(all_buckets["today"]), len(buckets["today"])
    n_today_rec = n_today - n_today_one
    today_sub = ("%d one-off · %d recurring" % (n_today_one, n_today_rec)) if n_today_one and n_today_rec else "runs today"
    n_week = len(all_buckets["next7"])
    n_later = len(all_buckets["later_month"]) + len(all_buckets["beyond"])
    return ('<section class="hero">'
            '<div><div class="eyebrow"><span>Follow-ups</span></div>'
            '<h1 class="fu-h1">Every check booked for a later day</h1>'
            '<p class="lede">Dated checks &amp; recurring routines. %s — '
            'only <b>Needs you now</b> and <b>Today</b> require attention now. '
            'Recurring routines are separated from one-off checks.</p></div>'
            '<div class="tiles fu-kpis">%s%s%s%s%s</div>'
            '<div class="fu-toolbar">'
            '<div class="switch fu-tabs" role="tablist" aria-label="Follow-up views">'
            '<button type="button" role="tab" data-fu-tab="oneoff" aria-selected="true" aria-pressed="true">One-off (%d)</button>'
            '<button type="button" role="tab" data-fu-tab="recurring" aria-selected="false" aria-pressed="false">Recurring (%d)</button>'
            '<button type="button" role="tab" data-fu-tab="review" aria-selected="false" aria-pressed="false">Review unneeded (%d)</button>'
            '<button type="button" role="tab" data-fu-tab="all" aria-selected="false" aria-pressed="false">All open (%d)</button>'
            '<button type="button" role="tab" data-fu-tab="closed" aria-selected="false" aria-pressed="false">Closed (%d)</button>'
            '</div>'
            '<div class="fu-filters">'
            '<input type="search" id="fu-search" class="fu-search" placeholder="Filter by title, repo or id…" aria-label="Filter follow-ups">'
            '<select id="fu-repo" class="fu-select" aria-label="Filter by repository">%s</select>'
            '</div></div></section>'
            % ("Most open items are scheduled for future dates and run automatically at 09:07" if followup.last_run()
               else "<b>No daily runner ran yet, so nothing runs these checks by itself</b>",
               tile("Needs you now", n_need, "answer on Today", "do" if n_need else ""),
               tile("Due today / overdue", n_today, today_sub, "do" if n_today else ""),
               tile("Next 7 days", n_week, "auto-runs on due date"),
               tile("Scheduled later", n_later, "future dates — no action now"),
               tile("Recurring", len(recurring), "periodic checks + %d jobs" % jobs),
               len(oneoffs), len(recurring), len(review_items), len(waiting), len(closed), repo_opts))


def followups_page(snap):
    items = snap.get("followups", [])
    ref = _ref_date(snap)
    waiting = sorted((i for i in items if i["status"] in ("open", "needs-you")), key=_due_dt)
    closed = sorted((i for i in items if i["status"] in ("done", "dropped")),
                    key=lambda i: str(i.get("closed") or ""), reverse=True)
    reasons = review_reasons(waiting, ref)
    recurring = [i for i in waiting if followup.cadence_of(i)]
    oneoffs = [i for i in waiting if not followup.cadence_of(i)]
    review_items = [i for i in waiting if i["id"] in reasons]

    buckets, all_buckets = defaultdict(list), defaultdict(list)
    for i in oneoffs:
        buckets[date_badge(i, ref)[0]].append(i)
    for i in waiting:
        all_buckets[date_badge(i, ref)[0]].append(i)

    here = routines()
    head = _followups_head(all_buckets, buckets, waiting, oneoffs, recurring, review_items, closed, len(here))

    tomorrow_one = [i for i in buckets["next7"] if (_due_dt(i).date() - ref.date()).days <= 1]
    week_rest_one = [i for i in buckets["next7"] if (_due_dt(i).date() - ref.date()).days > 1]
    oneoff_panel = (
        _horizon_block("Needs your decision now", "The check already ran — answer these on Today.", buckets["needs_you"], ref, reasons)
        + _horizon_block("Overdue & due today", "Scheduled for today or earlier.", buckets["today"], ref, reasons)
        + _horizon_block("Tomorrow", "Auto-runs tomorrow at 09:07.", tomorrow_one, ref, reasons)
        + _horizon_block("Rest of next 7 days", "Scheduled within the week — no action needed today.", week_rest_one, ref, reasons, folded=True)
        + _horizon_block("Later this month", "Future dates — no action needed today.", buckets["later_month"], ref, reasons, folded=True)
        + _horizon_block("Next month & beyond", "Long-horizon checks — folded out of the way.", buckets["beyond"], ref, reasons, folded=True)
    ) or '<p class="empty">No open one-off follow-ups.</p>'

    rec_list = ('<div class="fu-list">%s</div>' % "".join(followup_row(i, ref, reasons.get(i["id"], ())) for i in recurring)
                if recurring else '<p class="empty">No recurring follow-up items in the ledger.</p>')
    rec_panel = _routines_panel(here) + '<div class="fu-group"><div class="fu-ghead"><h3>Recurring &amp; periodic ledger checks</h3><span class="count">%d</span><p>Weekly, monthly, daily, or re-booked checks.</p></div>%s</div>' % (len(recurring), rec_list)

    review_panel = (
        '<p class="lede">Flagged candidates: near-duplicates in the same repo, re-booked checks, overdue items, or items with no waits-for reason. Open any card to drop or defer it.</p>'
        '<div class="fu-list">%s</div>' % "".join(followup_row(i, ref, reasons.get(i["id"], ())) for i in review_items)
        if review_items else '<p class="empty">No unneeded or duplicate follow-up candidates flagged.</p>'
    )

    all_panel = (
        _horizon_block("Needs your decision now", "Answer on Today.", all_buckets["needs_you"], ref, reasons)
        + _horizon_block("Overdue & due today", "Due today or earlier.", all_buckets["today"], ref, reasons)
        + _horizon_block("Next 7 days", "Upcoming within a week.", all_buckets["next7"], ref, reasons)
        + _horizon_block("Later this month", "Scheduled later this month.", all_buckets["later_month"], ref, reasons, folded=True)
        + _horizon_block("Next month & beyond", "Scheduled beyond 31 days.", all_buckets["beyond"], ref, reasons, folded=True)
    ) or '<p class="empty">No open follow-ups.</p>'

    closed_panel = (
        '<p class="lede">The newest %d of %d items closed in the last 14 days.</p>'
        '<div class="fu-list">%s</div>'
        % (min(len(closed), SHOWN_CLOSED), len(closed), "".join(followup_row(i, ref) for i in closed[:SHOWN_CLOSED]))
        if closed else '<p class="empty">No recently closed follow-ups.</p>'
    )

    panels = (
        '<section data-fu-panel="oneoff">%s</section>' % oneoff_panel
        + '<section data-fu-panel="recurring" hidden>%s</section>' % rec_panel
        + '<section data-fu-panel="review" hidden>%s</section>' % review_panel
        + '<section data-fu-panel="all" hidden>%s</section>' % all_panel
        + '<section data-fu-panel="closed" hidden>%s</section>' % closed_panel
    )
    return R.page("Follow-ups · Run Board", head + panels, snap, "/followups")
