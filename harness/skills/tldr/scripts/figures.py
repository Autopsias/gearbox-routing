#!/usr/bin/env python3
"""Write explainer figures as HTML for assets/explainer.css. Scales are computed here.

Why: in the 2026-12-08 review every hand-drawn figure failed somewhere (a timeline that
looked to scale and was not, a bar for a EUR 1 value, two quantities on one bar). This
script draws only shapes that encode a number on a shared, computed scale.

Usage: figures.py spec.json > figures.html   (one <figure> per spec entry, in order)
       figures.py --selftest

Spec: a JSON list. Every entry has "kind", "claim" (the one title: the finding as a
sentence), "unit" (small grey line: what is measured, in which unit) and "note" (the
source line: "Source: full document, section 3; numbers rounded"). Optional "id".
Colour fields take: orange blue green navy brown peach purple red.

  bars:     rows [{label, sub?, value, text?, lo?, hi?, c?, hi_light?}], max? (then max_text: the full bar in words)
            One measure per chart. lo/hi draw a range whisker on the same scale.
  stack:    legend [{label, c}], rows [{label, parts [numbers], total_text?}]
            Parts are shares of ONE whole; never put a second measure in total_text.
  scale:    min, max, ticks [numbers], fmt ("{}%"), lanes [{label, bands [{lo,hi,c,text?}],
            points [{x, c, text, align? l|r}]}]
  timeline: events [{year, text, c?}], spans? [{from, to, text, c}]  years on a true scale
  flow:     steps [{title, text?, c?}], band? {text, c}   use only for a real sequence
  kpis:     tiles [{value, text, c?}]                       no "claim" needed
  compare:  items [{value, num, text, c}]                   num sets the bar length
  options:  items [{key, name, sub?, pick?, metrics [{label, num, text}], verdict? {text, c}}]
            Option cards side by side (pathways, scenarios). Each metric label gets one
            mini bar scale shared across the cards; "pick": true marks the recommended one.
  pairs:    legend [{label, c}, {label, c}], rows [{label, values [a, b], texts? [a, b]}], max?
            Two series per row on one scale (survey answer vs follow-up, ours vs theirs).
  share:    items [{value (0-100), text, c?}]   one ring per share of a whole; max three
  list:     items [{title, text?}], cols?, band? {text, c}
            A list with no measure and no order, drawn as equal cards (never arrows).
"""
import html
import json
import sys

E = html.escape


def pct(v, lo, hi):
    return round((v - lo) / (hi - lo) * 100, 2) if hi != lo else 0


def card(f, body):
    fid = f' id="{E(f["id"])}"' if f.get("id") else ""
    unit = f'<p class="fig__unit">{E(f["unit"])}</p>' if f.get("unit") else ""
    if not f.get("note"):
        raise SystemExit(f'figure "{f.get("claim", f["kind"])}": "note" (the source line) is required')
    return (f'<figure class="fig"{fid}><figcaption><p class="fig__claim">{E(f["claim"])}</p>{unit}</figcaption>'
            f'{body}<p class="fig__note">{E(f["note"])}</p></figure>')


SCALE_KEY = "The longest bar is the highest value, not a full scale."


def keyed(f, auto, key=SCALE_KEY):
    """Add the scale key to the unit line when bar length is relative to the data (Codex review:
    a 47% bar filling its track read as near 100%)."""
    u = f.get("unit", "").rstrip(". ")
    return dict(f, unit=f"{u}. {key}" if u else key) if auto else f


def bars(f):
    top = f.get("max") or max(max(r["value"], r.get("hi", 0)) for r in f["rows"])
    if f.get("max") and not f.get("max_text"):
        raise SystemExit(f'bars "{f["claim"]}": "max" needs "max_text", the full bar in words ("50% of sales")')
    f = keyed(f, True, SCALE_KEY if not f.get("max") else f'The full bar is {f["max_text"]}.')
    out = []
    for r in f["rows"]:
        c = f' c-{r["c"]}' if r.get("c") else ""
        hl = " hi" if r.get("hi_light") else ""
        sub = f'<small>{E(r["sub"])}</small>' if r.get("sub") else ""
        rng = (f'<span class="rng" style="--lo:{pct(r["lo"], 0, top)};--hi:{pct(r["hi"], 0, top)}"></span>'
               if "lo" in r and "hi" in r else "")
        out.append(f'<li class="{(c + hl).strip()}"><span class="lbl">{E(r["label"])}{sub}</span>'
                   f'<span class="trk"><span class="fill" style="--w:{pct(r["value"], 0, top)}"></span>{rng}</span>'
                   f'<span class="val">{E(r.get("text", str(r["value"])))}</span></li>')
    return card(f, f'<ul class="bars">{"".join(out)}</ul>')


def legend(items):
    return '<ul class="legend">' + "".join(f'<li class="c-{i["c"]}">{E(i["label"])}</li>' for i in items) + "</ul>"


def stack(f):
    lg = f["legend"]
    rows = []
    for r in f["rows"]:
        if len(r["parts"]) != len(lg):
            raise SystemExit(f'stack row "{r["label"]}": {len(r["parts"])} parts for {len(lg)} legend items')
        tot = sum(r["parts"])
        segs = "".join(
            f'<span class="seg c-{lg[i]["c"]}{" dark" if lg[i]["c"] in ("navy", "purple", "brown", "green", "red") else ""}'
            f'{" thin" if pct(p, 0, tot) < 8 else ""}" style="--w:{pct(p, 0, tot)}" title="{E(lg[i]["label"])}: {round(pct(p, 0, tot))}%">'
            f'{round(pct(p, 0, tot))}%</span>' for i, p in enumerate(r["parts"]))
        # A segment under 8% hides its number; print it after the bar so every share stays readable.
        thin = [f'{lg[i]["label"]} {round(pct(p, 0, tot))}%' for i, p in enumerate(r["parts"]) if pct(p, 0, tot) < 8]
        tn = f'<span class="thin-note">{E("; ".join(thin))}</span>' if thin else ""
        rows.append(f'<li><span class="lbl">{E(r["label"])}</span><span class="row">{segs}</span>'
                    f'<span class="val">{E(r.get("total_text", ""))}</span>{tn}</li>')
    return card(f, legend(lg) + f'<ul class="stack">{"".join(rows)}</ul>')


def scale(f):
    lo, hi, fmt = f["min"], f["max"], f.get("fmt", "{}")
    lanes = []
    for ln in f["lanes"]:
        parts = [f'<span class="lane-lbl">{E(ln["label"])}</span>'] if ln.get("label") else []
        for b in ln.get("bands", []):
            pos = f'--lo:{pct(b["lo"], lo, hi)};--hi:{pct(b["hi"], lo, hi)}'
            parts.append(f'<span class="band c-{b["c"]}" style="{pos}"></span>')
            if b.get("text"):  # the band's meaning is printed under it, never only in a tooltip
                parts.append(f'<span class="band-lbl c-{b["c"]}" style="{pos}">{E(b["text"])}</span>')
        prev, up = None, False
        for p in sorted(ln.get("points", []), key=lambda q: q["x"]):
            x = pct(p["x"], lo, hi)
            # labels of points closer than 40% of the axis would collide on a phone: put every other one higher
            up = (not up) if prev is not None and x - prev < 40 else False
            prev = x
            al = (p.get("align") or ("l" if x < 12 else "r" if x > 88 else "")) + (" up" if up else "")
            al = al.strip()
            parts.append(f'<span class="pt c-{p["c"]}" style="--x:{x}"></span>'
                         f'<span class="pt-lbl c-{p["c"]}{" " + al if al else ""}" style="--x:{x}">{E(p["text"])}</span>')
        tall = " lane--tall" if any(b.get("text") for b in ln.get("bands", [])) else ""
        lanes.append(f'<div class="lane{tall}">{"".join(parts)}</div>')
    ticks = "".join(f'<span class="tick" style="--x:{pct(t, lo, hi)}">{E(fmt.format(t))}</span>' for t in f["ticks"])
    return card(f, f'<div class="scale">{"".join(lanes)}<div class="axis">{ticks}</div></div>')


def timeline(f):
    ev = sorted(f["events"], key=lambda e: e["year"])
    ys = [e["year"] for e in ev] + [y for s in f.get("spans", []) for y in (s["from"], s["to"])]
    y0, y1 = min(ys), max(ys)
    rows, prev = [], None
    for e in ev:
        if prev is not None and e["year"] - prev > 2:
            # no computed number here: ledger_check.py would flag it (the year pills carry the gap)
            rows.append('<div class="ev"><span></span><span class="gap">later</span></div>')
        c = f' c-{e["c"]}' if e.get("c") else ""
        rows.append(f'<div class="ev{c}"><span class="yr">{e["year"]}</span><span class="txt">{E(e["text"])}</span></div>')
        prev = e["year"]
    axis = ""
    if f.get("spans"):
        spans = "".join(f'<span class="span c-{s["c"]}" style="--lo:{pct(s["from"], y0, y1)};--hi:{pct(s["to"], y0, y1)}">'
                        f'{E(s["text"])}</span>' for s in f["spans"])
        marks = "".join(f'<span class="dot{" c-" + e["c"] if e.get("c") else ""}" style="--x:{pct(e["year"], y0, y1)}"></span>'
                        for e in ev)
        lbl = [y0]  # label a year only when it clears the last label by 12% of the axis
        for y in sorted({e["year"] for e in ev} - {y0, y1}):
            if pct(y, y0, y1) - pct(lbl[-1], y0, y1) >= 12 and pct(y1, y0, y1) - pct(y, y0, y1) >= 12:
                lbl.append(y)
        lbl.append(y1)
        marks += "".join(f'<span class="mk" style="--x:{pct(y, y0, y1)}">{y}</span>' for y in lbl)
        # The list above spaces events evenly; only this strip is to scale, so say so here (Codex review).
        axis = f'<p class="tl-cap">The same years on a true scale</p><div class="tl-axis" aria-hidden="true">{spans}<div class="line"></div>{marks}</div>'
    return card(f, f'<div class="tl">{"".join(rows)}</div>{axis}')


def flow(f):
    st = "".join(f'<li{" class=" + chr(34) + "c-" + s["c"] + chr(34) if s.get("c") else ""}><b>{E(s["title"])}</b>'
                 f'{E(s.get("text", ""))}</li>' for s in f["steps"])
    band = (f'<p class="flow-band c-{f["band"].get("c", "red")}">{E(f["band"]["text"])}</p>' if f.get("band") else "")
    return card(f, f'<ol class="flow" style="--n:{len(f["steps"])}">{st}</ol>{band}')


def kpis(f):
    t = "".join(f'<div class="kpi c-{k.get("c", "orange")}{" kpi--long" if len(k["value"]) > 7 else ""}"><b>{E(k["value"])}</b><span>{E(k["text"])}</span></div>'
                for k in f["tiles"])
    return f'<div class="kpis">{t}</div>'


def compare(f):
    top = max(i["num"] for i in f["items"])
    it = "".join(f'<div class="c-{i["c"]}"><b>{E(i["value"])}</b><span>{E(i["text"])}</span>'
                 f'<i style="--w:{pct(i["num"], 0, top)}"></i></div>' for i in f["items"])
    return card(f, f'<div class="cmp" style="--n:{len(f["items"])}">{it}</div>')


def options(f):
    items = f["items"]
    tops = {}
    for it in items:
        for m in it["metrics"]:
            tops[m["label"]] = max(tops.get(m["label"], 0), m["num"])
    cards = []
    for it in items:
        ms = "".join(f'<div class="opt__m"><span class="opt__ml">{E(m["label"])}</span><b>{E(m["text"])}</b>'
                     f'<i style="--w:{pct(m["num"], 0, tops[m["label"]])}"></i></div>' for m in it["metrics"])
        v = it.get("verdict")
        vd = f'<p class="opt__v c-{v.get("c", "orange")}">{E(v["text"])}</p>' if v else ""
        sub = f'<span class="opt__sub">{E(it["sub"])}</span>' if it.get("sub") else ""
        cls = "opt c-orange is-pick" if it.get("pick") else "opt c-brown"
        cards.append(f'<li class="{cls}"><span class="opt__k">{E(it["key"])}</span><span class="opt__n">{E(it["name"])}{sub}</span>'
                     f'<div class="opt__ms">{ms}</div>{vd}</li>')
    f = keyed(f, True, "Each measure has its own scale: the longest bar is the highest value, not a full scale.")
    return card(f, f'<ul class="opts" style="--n:{len(items)}">{"".join(cards)}</ul>')


def pairs(f):
    lg = f["legend"]
    top = f.get("max") or max(v for r in f["rows"] for v in r["values"])
    f = keyed(f, not f.get("max"))
    rows = []
    for r in f["rows"]:
        texts = r.get("texts") or [str(v) for v in r["values"]]
        bs = "".join(f'<span class="pr__b c-{lg[i]["c"]}"><span class="fill" style="--w:{pct(v, 0, top)}"></span>'
                     f'<span class="val">{E(texts[i])}</span></span>' for i, v in enumerate(r["values"]))
        rows.append(f'<li><span class="lbl">{E(r["label"])}</span><span class="pr__bs">{bs}</span></li>')
    return card(f, legend(lg) + f'<ul class="pairs">{"".join(rows)}</ul>')


def share(f):
    it = "".join(f'<div class="ring c-{i.get("c", "orange")}" style="--v:{i["value"]}">'
                 f'<span class="ring__d" aria-hidden="true"><b>{E(str(i["value"]))}%</b></span><span class="ring__t">'
                 f'<b class="sr">{E(str(i["value"]))}%</b> {E(i["text"])}</span></div>' for i in f["items"])
    return card(f, f'<div class="rings">{it}</div>')


def lst(f):
    it = "".join(f'<li><b>{E(i["title"])}</b>{E(i.get("text", ""))}</li>' for i in f["items"])
    band = (f'<p class="flow-band c-{f["band"].get("c", "red")}">{E(f["band"]["text"])}</p>' if f.get("band") else "")
    return card(f, f'<ul class="cards" style="--cols:{f.get("cols", min(len(f["items"]), 5))}">{it}</ul>{band}')


KINDS = dict(bars=bars, stack=stack, scale=scale, timeline=timeline, flow=flow, kpis=kpis, compare=compare,
             options=options, pairs=pairs, share=share, list=lst)


COLOURS = {"orange", "blue", "green", "navy", "brown", "peach", "purple", "red"}


def check(x, where="spec"):
    # The spec comes from a model that read untrusted sources: colours and the numbers
    # written raw into class and style attributes must not carry markup.
    if isinstance(x, list):
        for i, v in enumerate(x):
            check(v, f"{where}[{i}]")
    elif isinstance(x, dict):
        if "c" in x and x["c"] not in COLOURS:
            raise SystemExit(f"{where}: colour {x['c']!r} is not one of {sorted(COLOURS)}")
        for k in ("cols", "year", "from", "to"):  # written raw into class, style and text
            if k in x and (isinstance(x[k], bool) or not isinstance(x[k], int)):
                raise SystemExit(f"{where}: {k} must be an integer")
        if x.get("kind") == "share":
            for i, it in enumerate(x.get("items", [])):
                if isinstance(it.get("value"), bool) or not isinstance(it.get("value"), (int, float)):
                    raise SystemExit(f"{where}.items[{i}]: share value must be a number")
        for k, v in x.items():
            check(v, f"{where}.{k}")


def render(spec):
    check(spec)
    return "\n".join(KINDS[f["kind"]](f) for f in spec)


def selftest():
    s = render([{"kind": "bars", "claim": "A wins", "unit": "EUR", "note": "Source: x",
                 "rows": [{"label": "A", "value": 1.0, "c": "orange"}, {"label": "B", "value": 0.5, "lo": 0.4, "hi": 0.6}]},
                {"kind": "timeline", "claim": "t", "note": "n", "events": [{"year": 2027, "text": "a"}, {"year": 2032, "text": "b"}],
                 "spans": [{"from": 2028, "to": 2032, "text": "payback", "c": "peach"}]}])
    assert "--w:100.0" in s and "--w:50.0" in s, "bar scale"
    assert "--lo:40.0;--hi:60.0" in s, "whisker on the bar scale"
    assert s.count('class="gap"') == 1, "gap marker only for a jump over 2 years"
    o = render([{"kind": "options", "claim": "c", "note": "n", "items": [
        {"key": "A", "name": "a", "pick": True, "metrics": [{"label": "m", "num": 1.0, "text": "1.0"}]},
        {"key": "B", "name": "b", "metrics": [{"label": "m", "num": 0.4, "text": "0.4"}]}]},
        {"kind": "pairs", "claim": "c", "note": "n", "legend": [{"label": "x", "c": "orange"}, {"label": "y", "c": "peach"}],
         "rows": [{"label": "r", "values": [44, 22]}]}])
    st = render([{"kind": "stack", "claim": "c", "note": "n", "legend": [{"label": "Food", "c": "orange"}, {"label": "Tobacco", "c": "brown"}],
                  "rows": [{"label": "r", "parts": [95, 5]}]}])
    assert "Tobacco 5%" in st, "a thin segment's share is printed after the bar"
    assert SCALE_KEY in s and "true scale" in s, "relative bars and the timeline strip say how they scale"
    assert "is-pick" in o and o.count("is-pick") == 1, "one recommended option"
    sc = render([{"kind": "scale", "claim": "c", "note": "n", "min": 0, "max": 20, "ticks": [0, 20],
                  "lanes": [{"bands": [{"lo": 10, "hi": 20, "c": "brown", "text": "Peers"}], "points": []}]}])
    sp = render([{"kind": "scale", "claim": "c", "note": "n", "min": 0, "max": 25, "ticks": [0, 25],
                  "lanes": [{"points": [{"x": 5.5, "c": "orange", "text": "a"}, {"x": 14, "c": "brown", "text": "b"}]}]}])
    assert sp.count(" up\"") == 1, "close point labels are staggered"
    assert 'band-lbl' in sc and ">Peers<" in sc, "band label printed"
    assert "--w:40.0" in o and "--w:50.0" in o, "option metric and pair scales"
    assert "--lo:20.0;--hi:100.0" in s, "span on the true year scale"
    for bad in ([{"kind": "bars", "claim": "c", "note": "n", "rows": [{"label": "A", "value": 1, "c": 'x" onmouseover="y'}]}],
                [{"kind": "share", "claim": "c", "note": "n", "items": [{"value": "1;}</style>", "text": "t"}]}],
                [{"kind": "timeline", "claim": "c", "note": "n", "events": [{"year": "2030<script>", "text": "t"}]}]):
        try:
            render(bad)
        except SystemExit:
            continue
        raise AssertionError("markup in a colour or a style number must be refused")
    try:
        render([{"kind": "bars", "claim": "x", "rows": [{"label": "a", "value": 1}]}])
        raise AssertionError("a figure with no source line must fail")
    except SystemExit:
        pass
    print("selftest ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        selftest()
    elif len(sys.argv) == 2:
        print(render(json.load(open(sys.argv[1], encoding="utf-8"))))
    else:
        raise SystemExit(__doc__)
