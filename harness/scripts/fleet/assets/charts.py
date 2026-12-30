"""Inline SVG charts for the First Mate pages. No chart library, by design.

Every mark takes its colour from a CSS custom property, so one token set drives
both themes and the validated palette lives in exactly one place (style.css).
Marks are thin, stacked segments carry a 2px surface gap, and chart text uses the
theme's ink tokens so it reads on either ground.
"""
from html import escape

GAP = 2.0           # surface gap between adjacent fills
BAR_H = 14.0
RADIUS = 4.0
SERIES = ["var(--s1)", "var(--s2)", "var(--s3)",
          "var(--s4)", "var(--s5)", "var(--s6)"]
SEQ = ["var(--seq-1)", "var(--seq-2)", "var(--seq-3)",
       "var(--seq-4)", "var(--seq-5)", "var(--seq-6)"]


def _e(text):
    return escape(str(text), quote=True)


def _n(value):
    """Trim float noise out of the path data."""
    return ("%.2f" % float(value)).rstrip("0").rstrip(".")


def svg(width, height, body, label, fixed=False):
    cls = "chart fixed" if fixed else "chart"
    size = ' width="%s" height="%s"' % (_n(width), _n(height)) if fixed else ""
    return ('<svg class="%s" viewBox="0 0 %s %s"%s role="img" aria-label="%s">'
            '<title>%s</title>%s</svg>'
            % (cls, _n(width), _n(height), size, _e(label), _e(label), body))


def _rrect(x, y, w, h, left, right, style):
    """A rect with only the outer data-end rounded, anchored to the baseline."""
    w = max(w, 0.6)
    rl = min(RADIUS, w / 2) if left else 0.0
    rr = min(RADIUS, w / 2) if right else 0.0
    d = ("M%s %s h%s %s v%s %s h%s %s v%s %s z" % (
        _n(x + rl), _n(y), _n(w - rl - rr),
        ("a%s %s 0 0 1 %s %s" % (_n(rr), _n(rr), _n(rr), _n(rr))) if rr else "",
        _n(h - rr - rr), ("a%s %s 0 0 1 %s %s" % (_n(rr), _n(rr), _n(-rr), _n(rr))) if rr else "",
        _n(-(w - rl - rr)), ("a%s %s 0 0 1 %s %s" % (_n(rl), _n(rl), _n(-rl), _n(-rl))) if rl else "",
        _n(-(h - rl - rl)), ("a%s %s 0 0 1 %s %s" % (_n(rl), _n(rl), _n(rl), _n(-rl))) if rl else ""))
    return '<path d="%s" style="%s"/>' % (d, style)


def _text(x, y, s, cls="", anchor="start", size=11, weight=400, colour="var(--ink-2)",
         rotate=None):
    transform = (' transform="rotate(%s %s %s)"' % (_n(rotate), _n(x), _n(y))
                if rotate else "")
    return ('<text x="%s" y="%s" text-anchor="%s" style="font-size:%spx;'
            'font-weight:%s;fill:%s" class="%s"%s>%s</text>'
            % (_n(x), _n(y), anchor, size, weight, colour, cls, transform, _e(s)))


def _track(x, y, w, h):
    return ('<rect x="%s" y="%s" width="%s" height="%s" rx="%s" '
            'style="fill:var(--grid)"/>' % (_n(x), _n(y), _n(w), _n(h), _n(RADIUS)))


def stacked_bar(segments, width=300, height=BAR_H, scale_max=None, track=True):
    """One horizontal stacked bar. segments: [(value, colour, name)]."""
    total = sum(max(v, 0) for v, _, _ in segments)
    top = float(scale_max) if scale_max else total
    body = _track(0, 0, width, height) if track else ""
    if top <= 0:
        return body
    drawn = [(v, c, n) for v, c, n in segments if v > 0]
    span = width * (total / top) - GAP * max(len(drawn) - 1, 0)
    x = 0.0
    for i, (value, colour, name) in enumerate(drawn):
        w = span * (value / total)
        body += _rrect(x, 0, w, height, i == 0, i == len(drawn) - 1,
                       "fill:%s" % colour)
        body += "<title>%s</title>" % _e("%s %s" % (name, value))
        x += w + GAP
    return body


def dual_bar(parts, width=300, height=BAR_H, tops=None, track=True):
    """Two independently-scaled lanes for a fixed pair of series (e.g. subscription
    and API money) that the owner rule says must never share a length: adding them
    into one stacked bar draws a row's length as their sum, which is exactly the
    total the rule forbids. parts: [(value, colour, name)], length 2. `tops`:
    (max0, max1) shared across a caller's rows, or None to self-scale each lane to
    its own value (a single row with nothing to compare against)."""
    lane_h = (height - GAP) / 2.0
    tops = tops or (None, None)
    body = ""
    y = 0.0
    for i, (value, colour, name) in enumerate(parts):
        top = tops[i] if tops[i] else max(value, 1e-9)
        body += _track(0, y, width, lane_h) if track else ""
        w = width * (max(value, 0) / top) if top > 0 else 0.0
        body += _rrect(0, y, min(w, width), lane_h, True, True, "fill:%s" % colour)
        body += "<title>%s</title>" % _e("%s %s" % (name, value))
        y += lane_h + GAP
    return body


def bar_rows(rows, series, width=680, scale_max=None, unit="$", fixed=True, value_w=76.0,
            split_scale=False):
    """Labelled bars, one row per item. rows: [(label, [(value, name)], note)].

    `series` maps a segment name to its colour, so colour follows the entity and a
    filtered view never repaints the survivors. `value_w` is the room reserved for
    `note` past the bar — the default fits one short amount; a longer note (two
    figures side by side, MONEY-02) needs a wider caller-supplied value.

    `split_scale`: each row's `parts` is a fixed pair (e.g. subscription, API) drawn
    as two lanes, each scaled against the largest value in ITS OWN position across
    rows — never stacked into one bar sharing a scale, which would draw a row's
    length as the two figures' sum (MONEY-03, owner rule: never add them). Default
    False keeps every other caller's stacked-and-summed bar unchanged.
    """
    rows = list(rows)
    if not rows:
        return ""
    label_w = 132.0 if width > 420 else 0.0
    bar_w = width - label_w - value_w - 12
    row_h = 30.0 if label_w else 44.0
    top = scale_max or max(
        [sum(v for v, _ in parts) for _, parts, _ in rows] + [1e-9])
    tops = tuple(max([parts[i][0] for _, parts, _ in rows] + [1e-9]) for i in range(2)
                ) if split_scale else None
    body = ""
    y = 0.0
    for label, parts, note in rows:
        if label_w:
            body += _text(0, y + BAR_H - 3, label, size=11.5, colour="var(--ink)")
            bx, by = label_w, y
        else:
            body += _text(0, y + 10, label, size=11.5, colour="var(--ink)")
            bx, by = 0.0, y + 18
        coloured = [(v, series.get(n, SERIES[0]), n) for v, n in parts]
        bar = (dual_bar(coloured, width=bar_w, tops=tops) if split_scale else
              stacked_bar(coloured, width=bar_w, scale_max=top))
        body += '<g transform="translate(%s,%s)">%s</g>' % (_n(bx), _n(by), bar)
        total = sum(v for v, _ in parts)
        body += _text(bx + bar_w + 10, by + BAR_H - 3,
                      note if note is not None else "%s%s" % (unit, round(total, 2)),
                      size=11.5, colour="var(--ink)")
        y += row_h
    return svg(width, y, body, "Stacked bars, one row per item", fixed=fixed)


def donut(parts, size=150, thickness=20, centre_num="", centre_lbl=""):
    """parts: [(label, value, colour)]. Segments are separated by a surface gap."""
    total = sum(v for _, v, _ in parts) or 1
    r = (size - thickness) / 2.0
    circ = 2 * 3.141592653589793 * r
    body = ('<circle cx="%s" cy="%s" r="%s" fill="none" style="stroke:var(--grid)" '
            'stroke-width="%s"/>' % (_n(size / 2), _n(size / 2), _n(r), _n(thickness)))
    offset = 0.0
    for label, value, colour in parts:
        if value <= 0:
            continue
        length = circ * value / total
        body += ('<circle cx="%s" cy="%s" r="%s" fill="none" style="stroke:%s" '
                 'stroke-width="%s" stroke-dasharray="%s %s" stroke-dashoffset="%s" '
                 'transform="rotate(-90 %s %s)"><title>%s</title></circle>'
                 % (_n(size / 2), _n(size / 2), _n(r), colour, _n(thickness),
                    _n(max(length - GAP, 0.4)), _n(circ), _n(-offset),
                    _n(size / 2), _n(size / 2), _e("%s: %s" % (label, value))))
        offset += length
    if centre_num:
        body += _text(size / 2, size / 2 + 2, centre_num, anchor="middle",
                      size=26, weight=700, colour="var(--ink)")
        body += _text(size / 2, size / 2 + 18, centre_lbl, anchor="middle",
                      size=10, colour="var(--muted)")
    return svg(size, size, body, "Donut: " + ", ".join(
        "%s %s" % (name, v) for name, v, _ in parts))


def age_strip(ages, width=300, cutoff=14.0, label="days since last run"):
    """One tick per plan on a real day scale, with the 14-day cutoff drawn.

    The ticks stretch to the container width but never scale vertically, and the
    scale labels are HTML — an SVG label shrinks to 5px on a phone.
    """
    ages = [a for a in ages if a is not None]
    if not ages:
        return ""
    height = 26.0
    top = max(max(ages), cutoff * 2)
    body = ('<line x1="0" y1="%s" x2="%s" y2="%s" style="stroke:var(--rule)" '
            'stroke-width="1"/>' % (_n(height), _n(width), _n(height)))
    cx = width * cutoff / top
    body += ('<line x1="%s" y1="0" x2="%s" y2="%s" style="stroke:var(--rule)" '
             'stroke-width="1" stroke-dasharray="2 2"/>' % (_n(cx), _n(cx), _n(height)))
    for a in sorted(ages):
        x = min(width - 4, width * a / top)
        colour = "var(--critical)" if a > cutoff * 4 else (
            "var(--warning)" if a > cutoff else "var(--good)")
        body += ('<rect x="%s" y="4" width="4" height="%s" rx="1.5" '
                 'style="fill:%s"><title>%s</title></rect>'
                 % (_n(x), _n(height - 6), colour, _e("%.0f days" % a)))
    strip = ('<svg class="chart strip" viewBox="0 0 %s %s" preserveAspectRatio="none" '
             'role="img" aria-label="%s"><title>%s</title>%s</svg>'
             % (_n(width), _n(height),
                _e("%d items, oldest %.0f days" % (len(ages), max(ages))),
                _e("Age of each item in days"), body))
    return ('<div class="strip-wrap">%s<div class="strip-axis">'
            '<span>0</span><span style="left:%s%%">%.0fd</span>'
            '<span class="right">%.0f %s</span></div></div>'
            % (strip, _n(100.0 * cutoff / top), cutoff, top, _e(label)))


HEAD_LABEL_CHARS = 14  # a model id past this clips off the top of a rotated header


def _head_label(col):
    """The column header text, short enough to clear the grid at any rotation. A
    model id runs to 25+ characters (claude-haiku-4-5-20251001) — rotating the
    full string either overlaps the next column or runs off the top of the SVG.
    The full name is never lost: it is the cell's own <title> plus this one."""
    text = str(col)
    return text if len(text) <= HEAD_LABEL_CHARS else text[:HEAD_LABEL_CHARS - 1] + "…"


def heatmap(row_labels, col_labels, values, fmt=lambda v: "%.0f" % v):
    """Sequential single-hue grid. values[(row, col)] -> number or None."""
    # Slanting the header keeps every name in its own lane instead of running into
    # the next column's text at 0deg; head_h gives the slanted text room to clear
    # the grid below it once _head_label() has bounded how long that text can be.
    cell_w, cell_h, label_w, head_h = 96.0, 30.0, 126.0, 62.0
    width = label_w + cell_w * len(col_labels)
    height = head_h + cell_h * len(row_labels) + 6
    live = [v for v in values.values() if v]
    top = max(live) if live else 1.0
    body = ""
    for j, col in enumerate(col_labels):
        body += ('<g>%s<title>%s</title></g>'
                 % (_text(label_w + cell_w * j + cell_w / 2 + 8, head_h - 8,
                         _head_label(col), anchor="start", size=10.5,
                         colour="var(--muted)", rotate=-34), _e(str(col))))
    for i, row in enumerate(row_labels):
        y = head_h + cell_h * i
        body += _text(0, y + cell_h / 2 + 4, row, size=11.5, colour="var(--ink)")
        for j, col in enumerate(col_labels):
            v = values.get((row, col))
            x = label_w + cell_w * j
            if not v:
                body += ('<rect x="%s" y="%s" width="%s" height="%s" rx="3" '
                         'style="fill:var(--grid);opacity:.45"/>'
                         % (_n(x + GAP / 2), _n(y + GAP / 2),
                            _n(cell_w - GAP), _n(cell_h - GAP)))
                continue
            step = min(len(SEQ) - 1, int((v / top) * (len(SEQ) - 1) + 0.5))
            ink = "var(--seq-ink-hi)" if step >= 4 else "var(--ink)"
            body += ('<rect x="%s" y="%s" width="%s" height="%s" rx="3" '
                     'style="fill:%s"><title>%s</title></rect>'
                     % (_n(x + GAP / 2), _n(y + GAP / 2), _n(cell_w - GAP),
                        _n(cell_h - GAP), SEQ[step], _e("%s / %s: %s" % (row, col, fmt(v)))))
            body += _text(x + cell_w / 2, y + cell_h / 2 + 4, fmt(v),
                          anchor="middle", size=11, weight=600, colour=ink)
    return svg(width, height, body, "Spend by project and model", fixed=True)


def meter(frac, width=300, label=""):
    """A single 0..1 rate as a bar with its value direct-labelled."""
    height = 32.0                     # room for the label's ascender above the bar
    body = _track(0, 18, width, 10)
    if frac is not None:
        body += _rrect(0, 18, width * max(min(frac, 1.0), 0.0), 10, True, True,
                       "fill:var(--s1)")
    body += _text(0, 11, label, size=10.5, colour="var(--muted)")
    body += _text(width, 11, "—" if frac is None else "%.1f%%" % (frac * 100),
                  anchor="end", size=11, weight=700, colour="var(--ink)")
    return svg(width, height, body, "%s %s" % (label, frac))
