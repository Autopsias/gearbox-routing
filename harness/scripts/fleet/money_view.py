"""The money wording shared by the Money page and the Overview: the two
never-summed money panels, the coverage and floor notes. Split out of render.py
to keep it under its size bound; render.py re-exports every name here."""
from datetime import datetime

from shell import e, money


def _parse_iso(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None


def host_age_days(checked_at, generated_at):
    """Whole days between a Phoenix host's last check and the snapshot's own
    clock — never wall-clock time, so a re-render of an old snapshot reports
    the same age every time."""
    checked, now = _parse_iso(checked_at), _parse_iso(generated_at)
    if checked is None or now is None:
        return None
    return max(0, (now - checked).days)


def stale_days(snap):
    """How many days old the OLDEST cached host reading is, or None when every
    host answered this run.

    An old figure and a small figure are the same glyph. One host
    did not answer for days, the page headline showed no warning, and the only sign was a pill in a table at the foot
    of the page.
    """
    ages = [host_age_days(h.get("checked_at"), snap.get("generated_at"))
            for h in (snap.get("api_spend") or {}).get("hosts") or []
            if h.get("status") == "cached"]
    ages = [a for a in ages if a]
    return max(ages) if ages else None


def unpriced_models(models):
    """The models here that ran with no cited price, so a total is a floor."""
    return sorted(m for m, v in models.items() if v.get("unpriced"))


def unmeasured_repos(snap):
    """The repos whose API spend was never measured, and why. -> [(repo, reason)].

    A repo with no telemetry contributes 0.0 to the API total, and 0.0 renders as
    $0.00 — the same glyph a repo gets for genuinely spending nothing. Those are
    different facts and the page must never print them the same way. Repos
    with no Phoenix configured never
    reached the hosts list, and the page reported the fleet's API spend as $0.00
    while real money was being spent through a router it cannot see.

    The coverage rows are the ONE place that decides this. Deriving it here a second
    time named repos as coverage gaps that make no API call at all — so the page over-reported blindness in
    exactly the direction the first fix was meant to cure.
    """
    return [(row.get("repo"), row.get("why") or "it reports no API spend")
            for row in coverage_of(snap) if row.get("flagged")]


def coverage_of(snap):
    """-> the coverage rows: one per repo the fleet expects to spend money."""
    return (snap.get("api_spend") or {}).get("coverage") or []


def coverage_note(missing, total):
    """Names the repos the API figure does not cover. '' when it covers them all."""
    if not missing:
        return ""
    return ('<p class="sub">The API figure covers %d of %d repos. It does not include %s.</p>'
            % (total - len(missing), total,
               e("; ".join("%s (%s)" % (r, why) for r, why in missing))))


def api_headline(snap, api):
    """(value, why) for the "Real money spent" figure. One function, so the Money
    page's panels cannot drift into saying two
    different things about the same total.

    $0.00 is a measurement. Absent telemetry is not, and the two must not share a
    glyph: when NO repo reports API spend the value says so in words instead.
    """
    missing = unmeasured_repos(snap)
    # Against the repos the fleet EXPECTS to spend, not every repo it tracks. A repo
    # that makes no API call is not a gap in coverage.
    repos = len(coverage_of(snap))
    # An old reading understates spend exactly like a cheap week does, so the age
    # rides on the headline itself and not only on the host table further down.
    days = stale_days(snap)
    old = (" — read %d days ago, so it misses anything spent since"
           % days) if days else ""
    if missing and len(missing) >= repos > 0:
        return "not measured", "no repo reports API spend, so this is not a zero"
    if missing:
        # The count rides on the value, not only in the note below it. A reader who
        # takes one glance at "$0.00 — real money" has been told something false.
        return (money(api), "real money, billed by the provider — %d of %d repos, "
                "the rest report nothing%s" % (repos - len(missing), repos, old))
    return money(api), "real money, billed by the provider%s" % old


def money_panels(data, snap, api):
    """The two money tiles — 'Real money spent' and 'Subscription usage, at API
    prices', never summed — plus the subscription's per-project bars, for the
    Money page (costs_panel).

    data: spend(snap, window) for the window this call is about.
    """
    sub = sum(m["sub"] for v in data.values() for m in v.values())
    api_value, api_why = api_headline(snap, api)
    by_project = sorted(((p, sum(m["sub"] for m in v.values())) for p, v in data.items()),
                        key=lambda pv: -pv[1])
    by_project = [(p, v) for p, v in by_project if v > 0]
    top = by_project[0][1] if by_project else 0.0
    brows = "".join(
        '<div class="brow"><span>%s</span><div class="bar">'
        '<i style="width:%d%%"></i></div><b>%s</b></div>'
        % (e(p), min(100, round(100 * v / top)), e(money(v)))
        for p, v in by_project)
    return (
        '<div class="money"><div class="panel">'
        '<span class="pill calm" style="justify-self:start">Real money spent</span>'
        '<div class="big">%s</div><p class="note">%s</p></div>'
        '<div class="panel"><span class="pill calm" style="justify-self:start">'
        'Subscription usage, at API prices</span><div class="big">%s</div>'
        '<p class="note">You did not pay this. It shows what the same work would '
        'cost without the subscription.</p>%s</div></div>'
        % (e(api_value), e(api_why), e(money(sub)),
           ('<div class="brows">%s</div>' % brows) if brows else ""))


def sub_api_note(sub, api):
    """'$X subscription · $Y API', side by side — the one place a chart or tile
    words a sub/api pair, so nothing ever prints their sum instead (owner rule)."""
    return "%s subscription · %s API" % (money(sub), money(api))


def floor_note(models, what="this"):
    """Says plainly that a spend figure is a floor, and why. '' when it is not."""
    missing = unpriced_models(models)
    if not missing:
        return ""
    # A model with a computed figure is still missing from THIS total — Phoenix never
    # billed it — but saying only that reads as a contradiction beside a tile that
    # prices it by name. Name the overlap rather than leave the reader to spot it.
    computed = [m for m in missing if models[m].get("from_tokens")]
    also = (" %d of them %s a figure priced from tokens, shown apart." %
            (len(computed), "has" if len(computed) == 1 else "have")) if computed else ""
    return ('<p class="sub">%s here %s no cited price, so %s is a floor and no lead '
            'model can be named: %s.%s</p>'
            % ("%d models" % len(missing) if len(missing) > 1 else "1 model",
               "have" if len(missing) > 1 else "has", what, e(", ".join(missing)), also))

