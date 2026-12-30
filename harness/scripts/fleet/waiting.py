"""The Repositories page's blocks around the repository cards. What waits on the operator is
asked on Run Board's Today view, so this page holds no list of it.

    Banner           a collector that did not run, so a quiet page is not read as a quiet fleet
    Projects         (render.projects_block)
    Worth a look     warn + info, one line per source; the full messages sit in one fold
    Slowly piling up the left_behind counters, one line and one number each
    Closed plans     plans ended by a SUPERSEDED.md / CLOSEOUT.md, with the reason
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "assets"))
import alerts  # noqa: E402
from shell import e  # noqa: E402


def lede(text):
    return '<p class="lede">%s</p>' % e(text)


def banner(snap):
    failures = snap.get("collector_failures") or []
    if not failures:
        return ""
    return ('<div class="banner"><span class="icon">!</span><div><h2>Collector failed</h2>'
            '<p>%s did not run this snapshot, so parts of this page are missing rather than '
            'empty. Do not read a quiet page as a quiet fleet.</p></div></div>'
            % e(", ".join(failures)))


def _row(text, num):
    return '<li><span>%s</span>%s</li>' % (text, "<em>%s</em>" % num if num else "")


def _panel(title, body):
    return '<div class="panel"><details><summary>%s</summary>%s</details></div>' % (title, body)


def look_block(snap):
    """Warn and info alerts, one line per source. The full messages stay one click away."""
    quiet = [a for a in snap["alerts"] if a["severity"] in alerts.QUIET]
    if not quiet:
        return ""
    by_source = {}
    for a in quiet:
        by_source.setdefault(a.get("source") or "?", []).append(a)
    # alerts.source_words holds the wording: alert_group() needs the exact same line.
    rows = "".join(_row(e(alerts.source_words(src)), len(rs) if len(rs) > 1 else "")
                   for src, rs in by_source.items())
    counts = ", ".join("%d %s" % (n, k) for k in alerts.QUIET
                       if (n := sum(1 for a in quiet if a["severity"] == k)))
    fold = ('<details><summary>Full messages: %s</summary><div class="body alert-groups">%s'
            '</div></details>' % (counts, "".join(alerts.alert_group(f, rs, True)
                                                  for f, rs in alerts.grouped_alerts(quiet))))
    return _panel("Worth a look when you have time", '<ul class="list">%s</ul>%s' % (rows, fold))


def piling_block(snap):
    """The left_behind counters: one line and one number (or command) each; the names
    behind a count sit in one fold under the list."""
    rows = snap.get("left_behind") or []
    if not rows:
        return ""
    lines = "".join(
        _row(e(r["text"]), e(" · ".join(x for x in (
            None if r.get("count") is None else str(r["count"]),
            "run %s" % r["fix_command"] if r.get("fix_command") else None) if x)))
        for r in rows)
    named = [r for r in rows if r.get("items")]
    fold = ""
    if named:
        fold = ('<details><summary>The names behind these numbers</summary><div class="body">%s'
                '</div></details>' % "".join(
                    "<p>%s</p><ul>%s</ul>" % (e(r["text"]), "".join("<li>%s</li>" % e(i)
                                                                   for i in r["items"]))
                    for r in named))
    return _panel("Slowly piling up", '<ul class="list">%s</ul>%s' % (lines, fold))


def lower_block(snap):
    panels = look_block(snap) + piling_block(snap)
    return ('<section class="twocol" aria-label="Lower priority">%s</section>' % panels
            if panels else "")


def closed_block(snap):
    rows = [p for p in snap["plans"] if p.get("closed_reason")]
    if not rows:
        return ""
    items = "".join('<li><b>%s</b> <span class="held-why">%s</span><p>%s</p></li>'
                    % (e(p["plan"]), e(p["repo"]), e(p["closed_reason"])) for p in rows)
    return ('<details class="deferred closed"><summary>%d plans closed with a written reason'
            '</summary>%s<ul>%s</ul></details>'
            % (len(rows), lede("A SUPERSEDED.md or CLOSEOUT.md file in the plan directory ended "
                               "each of these. Delete the file to bring a plan back."), items))


def overview(snap, projects_html):
    return ("<section><h1>Every repository</h1></section>" + banner(snap) + projects_html
            + lower_block(snap) + closed_block(snap))
