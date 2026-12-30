"""The page furniture every First Mate page shares: escaping, the HTML shell,
and the two wrappers (section, legend) that give each block its heading.

It lives apart from render.py so the blocks that need it — the alerts block, the
problem cards — can import it without importing each other. render.py re-exports
every name here, so `render.e(...)` and friends keep working.
"""
import hashlib
import os
import re
import shlex
from datetime import datetime
from html import escape
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
PLAN_BOARD_LAUNCHER = Path(__file__).resolve().parent.parent / "plan-board"
PLAN_BOARD_OUTPUT = "~/.gearbox-state/plan-board/index.html"
# One top bar for all pages, served by Run Board. No host and no port: a copy on
# another port stays on that port. Opened from disk the bar leads nowhere.
RUN_BOARD = "/"
PAGES = [(RUN_BOARD, "Today"), ("/money", "Money"), ("/projects", "Projects"),
         ("/followups", "Follow-ups"), ("/runs", "Test runs")]


def e(text):
    return escape("" if text is None else str(text), quote=True)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-") or "x"


def project_path(name, names):
    """The file a repo's page lives at — different for every repo in ``names``.

    slug() is lossy: "a.b", "a-b" and "a_b" all slug to "a-b", and a writer that
    trusts the slug keeps one page of the three. So the readable slug stands only
    while it is the only one; a repo whose slug another repo shares gets a short
    digest of its own, untouched name appended.
    """
    s = slug(name)
    if sum(1 for other in names if slug(other) == s) > 1:
        s += "-" + hashlib.blake2s(str(name).encode("utf-8")).hexdigest()[:8]
    return "project/%s.html" % s


def money(usd):
    if usd is None:
        return "—"
    # $26.5k, not $26464 — a reader scans digits, not commas, past four of them.
    if usd >= 1000:
        return "$%.1fk" % (usd / 1000)
    return "$%s" % (("%.0f" % usd) if usd >= 100 else ("%.2f" % usd))


def local_time(iso):
    """An ISO 8601 time as this machine's wall clock, zone named: '2026-09-15 00:54 WEST'.

    The snapshot stores UTC, and a bare UTC clock read as local is an hour or more
    wrong. A time with no offset cannot be converted, so it is shown as written.
    """
    try:
        when = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        when = None
    if when is None or when.tzinfo is None:
        return str(iso or "")[:16].replace("T", " ")
    return when.astimezone().strftime("%Y-%m-%d %H:%M %Z")


def plan_board_banner(launcher=None):
    """Render the top pointer banner when scripts/plan-board is executable."""
    target = Path(PLAN_BOARD_LAUNCHER if launcher is None else launcher).resolve()
    if not (target.is_file() and os.access(target, os.X_OK)):
        return ""
    cmd = "%s serve --open" % shlex.quote(str(target))
    escaped_cmd = e(cmd)
    return (
        '<div class="plan-board-strip">'
        '<aside class="wrap plan-board-banner" aria-label="Plan Board">'
        '<span class="plan-board-label">Plan Board</span>'
        '<span class="plan-board-desc">Cross-repo wave scheduling and closeout hygiene:</span>'
        '<code class="plan-board-cmd">%s</code>'
        '<button type="button" class="copy plan-board-copy" data-copy="%s" '
        'data-copied="Copied command to clipboard." '
        'data-copy-failed="Could not copy automatically. Select the command and copy it.">'
        'Copy command</button>'
        '<span class="plan-board-path">Output: <code>%s</code></span>'
        '<span class="copy-status" role="status" aria-live="polite"></span>'
        '</aside></div>'
        % (escaped_cmd, escaped_cmd, e(PLAN_BOARD_OUTPUT))
    )


def page(title, body, snap, active, foot=""):
    shell = (ASSETS / "base.html").read_text(encoding="utf-8")
    nav = "".join(
        '<a href="%s"%s>%s</a>' % (href, ' aria-current="page"' if href == active else "", label)
        for href, label in PAGES)
    stamp = local_time(snap["generated_at"])
    return (shell
            .replace("__TITLE__", e(title))
            .replace("__STYLE__", (ASSETS / "style.css").read_text(encoding="utf-8"))
            .replace("__SCRIPT__", (ASSETS / "app.js").read_text(encoding="utf-8"))
            .replace("__NAV__", nav)
            .replace("__GENERATED_FULL__", e(snap["generated_at"]))
            .replace("__GENERATED__", e(stamp))
            .replace("__PLAN_BOARD_BANNER__", plan_board_banner())
            .replace("__BODY__", body)
            .replace("__FOOT__", foot or
                     "Rendered from the fleet snapshot. On Run Board the buttons write; "
                     "opened from disk this page shows commands to copy."))


def section(eyebrow, count, body, hint=""):
    """The mockup's .sec-head pattern: an <h2> plus one line under it. The
    <h2> carries an id so a page tab (see PAGES) can link straight to it,
    same as the mockup's single-page anchors."""
    anchor = slug(eyebrow)
    parts = []
    if count is not None:
        parts.append('<span class="count">%s</span>' % e(count))
    if hint:
        parts.append(e(hint))
    head = '<div class="sec-head"><h2 id="%s">%s</h2>' % (anchor, e(eyebrow))
    if parts:
        head += "<p>%s</p>" % " · ".join(parts)
    head += "</div>"
    return '<section aria-labelledby="%s">%s%s</section>' % (anchor, head, body)


def legend(pairs):
    return '<div class="legend">%s</div>' % "".join(
        '<span><i class="swatch" style="background:%s"></i>%s</span>' % (colour, e(name))
        for name, colour in pairs)
