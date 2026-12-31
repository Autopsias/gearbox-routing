"""Alert rows. Nine plans raising the same alert is one thing to know.

Grouping is the point of this block, and it is also where a reader is easiest to
mislead: a group that prints ONE fix command reads as "this is the fix for all of
them". So a value only SOME rows carry is never printed once for the group. A
missing command is a VALUE here — "this plan has none" — not a row to skip;
skipping it is exactly how one plan's command gets applied to another.

The same rule holds for the project name: a group spanning four projects says so,
it never names the first one.
"""
from datetime import datetime

from shell import e

LONG_MESSAGE = 300

# One plain line per source. Shared with the Overview's "Worth a look" list
# (waiting.look_block, which calls source_words) so a source is worded once, not
# twice — a source not named here shows a generic line instead of the tool's
# own raw text.
SOURCE_WORDS = {"brain": "Your notes vault has items for you",
                "routing-cadence": "Routing results wait for a review",
                "phoenix": "Notes from the cost tracker (Phoenix)",
                "subscription": "Notes on subscription usage",
                "gearbox-drift": "Harness files changed on this machine",
                "live-probe": "A live production probe failed or stopped reporting",
                "failed-job": "A scheduled job on this computer failed on its last run",
                "plans": "Notes on plans"}


def source_words(source):
    """A plain line for this source — never the tool's own raw wording, which can
    say anything ("your-vault ALERTS: ... run.py ...") and reads as noise here."""
    return SOURCE_WORDS.get(source, "Notes from %s" % source)


def plain_sentence(source, text):
    """ONE visible plain sentence for an alert row (OVER-04) — never the tool's
    own message, which stays behind the fold below. Two "plans" situations
    have a plain sentence, the same words explain.py uses.
    Anything else falls back to the per-source line above."""
    if "investigate blocked work" in text:
        import explain  # deferred: explain -> alert_key -> alerts would cycle at import time
        return explain.BLOCKED_HAPPENED
    if "land" in text.lower():
        import explain
        return "This plan finished, but %s did not complete." % explain.LAND
    return source_words(source)


def alert_age_days(alert, generated_at):
    """Days between an alert's first_seen and the snapshot's generated_at, or
    None when either timestamp is missing or unreadable — never raises."""
    try:
        first = datetime.fromisoformat(str(alert["first_seen"]).replace("Z", "+00:00"))
        now = datetime.fromisoformat(str(generated_at).replace("Z", "+00:00"))
        # INSIDE the handler, and this is the reason the subtraction moved here: one
        # timezone-free timestamp ("2026-09-01T00:00:00", which the schema's plain
        # "string" permits) parses, and subtracting it from an aware one raised
        # TypeError one line below the promise above -- out of the whole page, not
        # just this row. snapshot.py always stamps an aware time; a hand-edited or
        # third-party snapshot need not.
        return (now - first).total_seconds() / 86400
    except (KeyError, TypeError, ValueError):
        return None


def age_label(days):
    """'new today' for same-day, else 'open N days' — floored, so a few hours
    past midnight never claims a whole extra day."""
    if days is None:
        return None
    n = int(days)
    return "new today" if n <= 0 else "open %d day%s" % (n, "" if n == 1 else "s")


def alert_family(a):
    """Nine plans raising the same alert is one thing to know, not nine."""
    text, plan = a["text"], a.get("plan")
    if plan and text.startswith(plan + ": "):   # only the plan's own name is dropped
        text = text[len(plan) + 2:]
    return (a["severity"], a.get("source"), text)


def distinct(rows, key):
    """The distinct values of `key` over rows, first-seen order, None included.

    None is a value, not a row to skip — "has none" is a fact about that plan and
    it has to survive grouping like any other.
    """
    out = []
    for r in rows:
        value = r.get(key) or None
        if value not in out:
            out.append(value)
    return out


def _fix_note(rows, fixes):
    """One plain sentence for a group whose rows do not share one command."""
    have = sum(1 for r in rows if r.get("fix_command"))
    if not have:
        return "No fix command is recorded for these %d plans." % len(rows)
    if None not in fixes:
        return "%d different fix commands — one per plan, below." % len(fixes)
    none = len(rows) - have
    return ("%d of these %d plans %s a fix command and %d %s none — one per plan, "
            "below." % (have, len(rows), "has" if have == 1 else "have",
                        none, "has" if none == 1 else "have"))


def _place(repos):
    """One project name, or an honest count — never the first of several."""
    named = [x for x in repos if x]
    if len(repos) == 1:
        return repos[0]                 # may be None: the alert names no project
    if not named:
        return None
    return ("%d projects" % len(named)
            + ("" if len(named) == len(repos) else ", some unattributed"))


def _which_table(rows, per_plan):
    """Every plan in the group, with its OWN command when they do not all match."""
    cols = ["Plan", "Project"] + (["Fix"] if per_plan else [])
    body = ""
    for r in rows:
        name = r.get("plan") or r["text"]
        fix = ""
        if per_plan:
            fix = ('<td><pre><code>%s</code></pre></td>' % e(r["fix_command"])
                   if r.get("fix_command") else '<td class="nocmd">no command</td>')
        body += ('<tr><td><span class="plan-name" title="%s">%s</span></td>'
                 '<td>%s</td>%s</tr>' % (e(name), e(name), e(r.get("repo") or "—"), fix))
    return ('<details class="more"><summary>which %d</summary>'
            '<div class="scroll-x"><table><thead><tr>%s</tr></thead><tbody>%s'
            '</tbody></table></div></details>'
            % (len(rows), "".join("<th>%s</th>" % c for c in cols), body))


def alert_group(family, rows, show_repo=True, extra=""):
    """One row per distinct alert, and never a fix command it does not cover.

    A command is shown once ONLY when every row in the group carries that same
    command. Otherwise — they differ, or some have none — the group says so and
    each plan's own command (or "no command") sits beside its name.

    The tool's own wording — its message, and any command it wrote — is arbitrary
    prose from whatever produced the alert (a land brief, a diagnosis, a fix
    command). It cannot be rewritten in plain words here without knowing what it
    means, so it never renders open: it sits behind one fold, and only the
    severity/source/project/plan line stays default-visible (OVER-02).
    """
    severity, source, text = family
    fixes = distinct(rows, "fix_command")
    shared = fixes[0] if len(fixes) == 1 and fixes[0] else None
    per_plan = shared is None and len(fixes) > 1 and any(
        r.get("fix_command") for r in rows)

    detail = ""
    if shared:
        detail = "<pre><code>%s</code></pre>" % e(shared)
    elif len(rows) > 1:
        detail = '<p class="alert-meta">%s</p>' % e(_fix_note(rows, fixes))

    place = _place(distinct(rows, "repo")) if show_repo else None
    where = " · ".join(x for x in (source, place,
                                   rows[0].get("plan") if len(rows) == 1 else None) if x)
    if len(rows) > 1:
        detail += _which_table(rows, per_plan)
        where = "%d plans · %s" % (len(rows), where)
    scrollable = ' tabindex="0" title="Scrollable — long message" aria-label="Scrollable, long message"' \
        if len(text) > LONG_MESSAGE else ""
    msg = '<span class="alert-msg"%s>%s</span>' % (scrollable, e(text))
    fold = ('<details class="raw-msg"><summary>The tool\'s own message</summary>%s%s</details>'
            % (msg, detail))
    # OVER-04: what is wrong, in plain words, with no fold to open — the raw text
    # above stays folded, this sentence does not.
    why = '<p class="alert-why">%s</p>' % e(plain_sentence(source, text))
    return ('<div class="alert-row"><span class="dot %s"></span><div class="alert-text">'
            '<p class="alert-meta">%s</p>%s%s%s</div></div>'
            % (e(severity), e(where), why, fold, extra))


QUIET = ("warn", "info")     # everything else waits on the operator, off-schema included


def grouped_alerts(rows):
    order = {"act": 0, "warn": 1, "info": 2}
    families = {}
    for a in rows:
        families.setdefault(alert_family(a), []).append(a)
    return sorted(families.items(), key=lambda kv: (order.get(kv[0][0], 9), -len(kv[1])))
