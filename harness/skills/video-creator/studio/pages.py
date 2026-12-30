"""Real pages that the program makes by itself: the quiet scenes of a film come from film.json alone, no model writes code for them.

The first full lesson paid a model for each of its 45 scenes. In the comparison of 2026-12-29 the settings page of things.py looked the same
from three models, and cost nothing, so the other pages work the same way now. Each kind takes items [name, text]; " | " in a text starts
the next line or column. The page lies in the place of the film's own scenes (SC["place"], the PLACE of set.py); without one the table and
the light change from page to page. The height of the camera always changes (SC["look"]). lv_studio.py gives both."""

import math
from itertools import pairwise, zip_longest

from kit import grp, mat
from parts import GREY, INK, H, come, display, grow, head, lines, sheet, slab, tag, under
from stage import IT, LABELS, ROOM, SC, T0, anim, box, fade, gone, mark, seen, show, smooth, span
from things import ACC, FULL, badge, calendar, circle, clock, day, form, lay, m_, page, paper, para, phone, put, say, settings, table, table_of, tablet

NIGHT, LIT, BUBBLE = "#1d2129", "#fbe4da", "#eceef1"
N = SC.get("look", 0)
TOPS = (("white", "day"), ("ash", "evening"), ("grey", "day"), ("white", "studio"), ("oak", "day"))
TURNS = ((-7, 1), (9, 1), (-4, 2), (8, -1), (-9, -1))  # nearly straight at the end: slanted print is hard to read


def view(high, low):
    """from above on one page, lower on the next; the side changes too"""
    a, b = TURNS[N % len(TURNS)]
    return a, b, low if N % 2 else high, FULL


def rows():
    """[(name, [lines], second, second of the next)]"""
    ts = [mark(k) for k in range(1, len(IT) + 1)] + [None]
    return [(i["title"], [x for x in (i.get("sub") or "").split(" | ") if x], t, u) for i, (t, u) in zip(IT, pairwise(ts))]


def wide(s, h):
    return h * LABELS[s]["ratio"]


def lit(Q, x, y, w, h, a, b, n=0.026, col=LIT):
    """the row that the voice speaks about, from second a to b"""
    o = form(Q, x, y, w, h, col, 0.2, n)
    show(o, a)
    gone(o, b)


def on_desk(dark=False, bar=1.2):
    """the window of a program on a display that stands on the desk: 16.7 x 7.7 with its title bar"""
    M, g = display(), grp()
    g.parent, g.location = M["root"], (0, H / 2, 0)
    S = {**M, "root": g, "w": 16.7, "h": 7.7, "print": "#ffffff" if dark else INK}
    form(S, 0, 0, 16.7, 7.7, NIGHT if dark else "#ffffff", 0.08, 0.02)
    form(S, 0, 3.85 - bar / 2, 16.7, bar, "#303642" if dark else BUBBLE, 0.08, 0.026)
    for x in (6.7, 7.2, 7.7):
        form(S, x, 3.85 - bar / 2, 0.24, 0.24, "#8b9099", 0.12, 0.04)
    return S


# ---------------------------------------------------------------- the kinds
def p_settings():
    """the settings of a program: name and value"""
    R, S = rows(), on_desk(bar=1.75)
    settings(S, SC["page"], [(name, sub[0]) for name, sub, *_ in R], [t for _, _, t, _ in R])
    return view(16, 12)


def p_choice():
    """two or three versions of one thing stand on the desk, each with the real thing it belongs to in front of it. With "page" in film.json they
    are screens with that page, for a program or an account; without it they are printed cards"""
    R = rows()
    w = 7.4 if len(R) < 3 else 6.0
    for k, (name, sub, t, _) in enumerate(R):
        side = 2 * k / (len(R) - 1) - 1  # -1 left, 0 middle, 1 right
        x, y = side * (w + 0.5) * (len(R) - 1) / 2, 0.4 * (1 - abs(side))
        (account if SC.get("page") else a_card)(k, x, y, w, -5 * side, name, sub, t)
        what, _, words = (SC.get("things") or [""] * 3)[k].partition(" ")
        if what == "phone":
            clock(phone(x + 2.3 * (side or 1), -2.7, -14 * (side or 1)), words)
        elif what == "badge":
            badge(x + 2.2 * (side or 1), -2.7, words, "COMPANY", -12 * (side or 1))
    seen(0, -3.1, 0, 14, 1, 0.2)
    return -5, 5, 20, FULL


def a_card(k, x, y, w, turn, name, sub, t):
    Q = sheet(f"card{k}", x, w, 4.9, y=y, turn=turn)
    top = head(Q, name, 1.05)
    said = lines(Q, sub, top - 0.25, 0.8, 1.65, [t + 0.3 + 0.9 * j if j or len(sub) == 1 else T0 for j in range(len(sub))])  # never an empty card
    if said:
        under(Q, said[-1], t + 0.9 * len(sub), t + 0.9 * len(sub) + 0.8)


def account(k, x, y, w, turn, name, sub, t):
    """a thin screen that leans back on its foot; the last line comes in a lit row when the voice names this version"""
    Q, h, left = tablet(w, 4.9), 4.9, -w / 2 + 0.6
    anim(Q["root"], lambda f: ((x, y, h / 2 + 0.12), (math.radians(80), 0, math.radians(turn))))
    foot = box(2.6, 1.7, 0.1, m_("foot", "#a9acb2", rough=0.36, metal=0.9), (x, y + 0.7, 0), 0.04)
    foot.rotation_euler.z = math.radians(turn)
    seen(x, y, 0, w, 1.2, h)
    S = page(Q, "#ffffff")
    form(S, 0, h / 2 - 0.45, w, 0.9, BUBBLE, 0.2, 0.026)
    form(S, left + 0.24, h / 2 - 0.45, 0.48, 0.48, "#8b9099", 0.24, 0.04)
    say(S, SC["page"], 0.42, left + 0.75, h / 2 - 0.45, "#5a5d64", fit=w * 0.7)["minor"] = True
    say(S, name, 1.05, left, 0.72)
    for j, s in enumerate(sub):
        last = j == len(sub) - 1
        yy = -1.68 if last else -0.42
        if last:
            show(form(S, 0, yy, w - 0.5, 1.12, LIT, 0.2, 0.026), t + 0.5)
        say(S, s, 0.78, left, yy, fit=w - 1.2, t=t + 0.6 if last else None)


def p_table():
    """a printed table: a name and up to three values in columns"""
    R, h, step = rows(), 1.2, 2.4
    x = [0.0]
    for c in list(zip_longest(*[[name, *sub] for name, sub, *_ in R]))[:-1]:
        x.append(x[-1] + max(wide(s, h) for s in c if s) + 0.9)
    last = max(x[len(sub)] + wide([name, *sub][-1], h) for name, sub, *_ in R)
    Q = lay(paper(last + 1.8, step * len(R) + 0.5, 3), 0, 0)
    band, top = m_("band", "#f8d9cc", rough=0.8), Q["h"] / 2 - 0.25 - step / 2
    for k, (_, _, a, b) in enumerate(R):
        o = slab(Q, 0, top - step * k, Q["w"] - 0.6, step - 0.25, 0.008, band, 0.1, 0.008)
        show(o, a)
        gone(o, b)
    table_of(Q, [(name, *sub) for name, sub, *_ in R], [u - Q["w"] / 2 + 0.9 for u in x], top, h, step)
    return view(68, 60)


def p_terms():
    """the upper part of a page of terms, near; a marker runs over each part when the voice reads it"""
    R = rows()
    Q = lay(paper(20.4, 29, 4), 0, -8)
    x, band = -9.2, m_("marker", "#f7c9b6", rough=0.9)
    col, y = max(wide(name, 1.1) for name, *_ in R) + 0.9, 10.9
    put(Q, SC["page"], 0.95, x, y + 1.9, GREY)
    for k, (name, sub, a, _) in enumerate(R):
        put(Q, name, 1.1, x, y)
        for j, s in enumerate(sub):
            w = put(Q, s, 1.1, x + col, y - 1.35 * j)["line"][2]
            grow(slab(Q, 0, 0, w + 0.5, 1.15, 0.008, band, 0.04, 0.008), x + col - 0.25, y - 1.35 * j, 0.008, w + 0.5, a + 0.7 * j, a + 0.7 * j + 0.9)
        y -= 1.35 * len(sub)
        para(Q, x, y + 0.3, 16.0, 2, 0.3, 0.09, k + 2)
        y -= 1.15
    return view(72, 64)


def p_phone():
    """the upper half of a phone, so near that it fills the picture: a list of names with one line under each"""
    Q, R = near_phone(), rows()
    y = 9.0
    for k, (name, sub, a, b) in enumerate(R):
        lit(Q, 0, y - 0.75, 14.4, 3.1, a, b)
        say(Q, name, 1.35, -6.5, y)
        come(Q, [say(Q, s, 1.0, -6.5, y - 1.5, "#5a5d64") for s in sub[:1]], a + 0.2) if sub else None
        if k < len(R) - 1:
            slab(Q, 0, y - 2.45, 13.2, 0.03, 0.04, Q["soft"], 0.01, 0.01)
        y -= 3.4
    return view(58, 50)


def p_switch():
    """one setting on a phone, very near. The items are its states; "On" and "Off" move the switch, each with what follows from it"""
    Q, R = near_phone(), rows()
    states = [(t, name.lower() == "on") for name, _, t, _ in R if name.lower() in ("on", "off")]
    form(Q, 0, 8.6, 14.4, 3.1, BUBBLE, 0.4, 0.02)
    lines_ = SC["setting"].split(" | ")
    for j, s in enumerate(lines_):
        say(Q, s, 1.15, -6.6, 8.6 + 0.68 * (len(lines_) - 1) - 1.36 * j, fit=9.4)
    keys = [(-1e3, "#a9adb5"), *[(t + 0.3, ACC if on else "#a9adb5") for t, on in states]]
    m = mat("switch", "#000000", emit=0.9, emit_col=keys[0][1])
    fade(m, keys, "Emission Color")
    slab(Q, 4.7, 8.6, 3.6, 1.9, 0.06, m, 0.94, 0.02)
    knob = form(Q, 0, 0, 1.5, 1.5, "#ffffff", 0.74, 0.09)

    def slide(f):
        x = 0.0
        for t, on in states:
            x += ((1.0 if on else 0.0) - x) * smooth(span(f, t, t + 0.4))
        return (3.85 + 1.7 * x, 8.6, 0.09), (0, 0, 0)

    anim(knob, slide)
    y, last = 5.6, len(states) - 1
    for k, (name, sub, a, b) in enumerate(R):
        moves = k <= last and name.lower() in ("on", "off")
        g = come(Q, [say(Q, name, 1.35, -6.5, y, ACC if name.lower() == "on" else INK), *[say(Q, s, 1.1, -6.5, y - 1.6, "#5a5d64") for s in sub[:1]]], a + 0.4)
        if moves and k < last:
            gone(g, b)  # the next state takes its line
        else:
            lit(Q, 0, y - 0.8, 14.4, 3.3, a, b)
            y -= 3.7
    return view(58, 52)


def near_phone():
    Q = {**paper(0.1, 0.1), "w": 15.4, "h": 26, "z": 0.7}
    slab(Q, 0, 0, 16.2, 26.8, -0.52, m_("body", "#3f4249", rough=0.34, metal=0.9), 2.0, 0.66)
    slab(Q, 0, 0, 16.0, 26.6, -0.12, m_("glass", "#08090b", rough=0.12, coat=0.6), 1.9, 0.05)
    form(Q, 0, 0, 15.4, 26, "#ffffff", 1.6, 0.01)  # well above the glass: nearer than 0.05 the glass shows through as black shapes
    form(Q, 0, 12.3, 3.2, 0.6, "#08090b", 0.3)
    say(Q, SC["page"], 1.05, 0, 11.1, "#5a5d64", align=0)
    return lay(Q, 0, -9)


def p_chat():
    """a conversation: the first who speaks stands at the right, as in a chat program"""
    R, h, st = rows(), 0.95, 1.3
    high = [st * len(sub) + 0.55 for _, sub, *_ in R]
    S = page(tablet(h=max(8.4, sum(high) + 1.35 * len(R) + 0.6)))
    y = S["h"] / 2 - 0.75
    for (name, sub, a, _), b in zip(R, high):
        me = name == R[0][0]
        w = max(wide(s, h) for s in sub) + 1.1
        x = S["w"] / 2 - 0.7 - w / 2 if me else -S["w"] / 2 + 0.7 + w / 2
        who = say(S, name, 0.92, x + w / 2 if me else x - w / 2, y, GREY, align=1 if me else -1)
        box = form(S, x, y - 0.55 - b / 2, w, b, LIT if me else BUBBLE, 0.4)
        said = [who, box, *[say(S, s, h, x - w / 2 + 0.55, y - 0.55 - 0.27 - st * (j + 0.5)) for j, s in enumerate(sub)]]
        if y < S["h"] / 2 - 0.8:  # the first words stand there from the start: never an empty screen
            come(S, said, a)
        y -= b + 1.35
    return view(66, 60)


def p_dates():
    """one to three months side by side: the day of an item gets a circle, its text a label. A name is 2026-12-18 or 2027-04"""
    R = rows()
    for k, (when, sub, t, _) in enumerate(R):
        y, m, *d = (int(v) for v in when.split("-"))
        C = calendar(7.6 * (k - (len(R) - 1) / 2), 0, y, m, (2, -2, 1)[k], None if k == 0 else t - 0.9)
        if d:
            circle(C, *day(y, m, d[0]), 0.46, t, t + 0.8)
        for s in sub[:1]:
            tag(C, s, -2.9, -3.5, t + 0.4, h=0.95)
    return view(64, 56)


PAGES = {"settings": p_settings, "choice": p_choice, "table": p_table, "terms": p_terms, "phone": p_phone, "switch": p_switch, "chat": p_chat, "dates": p_dates}


def make():
    """the page of this scene, in the place of the film or on its own table"""
    if ROOM != "night" and "place" in SC:
        table(**SC["place"])
        return PAGES[SC["kind"]]()
    k = N % len(TOPS)
    pale = SC["kind"] in ("terms", "table", "choice") and TOPS[k][0] in ("white", "grey")
    dark = ROOM == "night"  # "dark": true in film.json: the title is white
    table(*(("graphite", "walnut")[N % 2], "evening") if dark else ("ash", "evening" if SC["kind"] == "choice" else "day") if pale else TOPS[k])  # white paper needs another colour under it
    return PAGES[SC["kind"]]()
