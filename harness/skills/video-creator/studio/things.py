"""The common things of office and home, ready made: a table in a chosen light, paper, screens that show real pages, small desk things.

A film brings its own place, case, words and main object (SET.md). These parts save the work that is the same in every film; two
reviewers judged them, and their faults are corrected here: small print, shadow bars, pens and stamps on top of words.
1 unit = 3.75 cm: an A4 page is 5.6 x 7.92. z = 0 is the table top. A thing is a surface as in parts.py: text, head, lines, under, tag,
tick and come work on it."""

import math
import random

import bpy
from kit import cyl, grp, lathe, link, rbox
from mathutils import Vector as V3
from objects import wire
from parts import GREY, INK, come, grow, lines, slab, text
from place import FULL, R, deeper, ground, m_, scan, sun_goes, surface, table, window  # noqa: F401  a set gets them from here
from stage import F0, F1, FPS, T0, P, anim, box, gone, show, smooth, span

ACC, PAPER = P["accent"], "#fbfaf7"


# ---------------------------------------------------------------- movement
def move(Q, path, d=1.4, lift=0.7):
    """path = [(second, (x, y, z), (rx, ry, rz) in degrees), ...]: it lies at the first, then goes calmly to each next one"""

    def go(f):
        p, r, up = V3(path[0][1]), V3(path[0][2]), 0
        for t, p1, r1 in path[1:]:
            k = smooth(span(f, t, t + d))
            p, r, up = p.lerp(V3(p1), k), r.lerp(V3(r1), k), up + lift * math.sin(math.pi * k)
        return p + V3((0, 0, up)), tuple(R(a) for a in r)

    anim(Q["root"], go)


def lay(Q, x, y, turn=0, t=None, frm=(26, 0)):
    """a thing lies at x, y; with t it glides in from outside the picture at that second and is put down"""
    end = ((x, y, Q["z"]), (0, 0, turn))
    Q["at"] = (x, y, turn)
    move(Q, [(0, *end)] if t is None else [(0, (x + frm[0], y + frm[1], Q["z"]), (0, 0, turn - 8)), (t, *end)])
    return Q


def spot(Q, x, y):
    """where a point of a lying thing is in the room"""
    a = R(Q["at"][2])
    return (Q["at"][0] + x * math.cos(a) - y * math.sin(a), Q["at"][1] + x * math.sin(a) + y * math.cos(a))


# ---------------------------------------------------------------- paper
def _surface(w, h, z, ink=INK):
    return {"root": grp(), "w": w, "h": h, "print": ink, "z": z, "soft": m_("soft", "#c4c2bc", rough=0.8), "ink": m_("ink", INK, rough=0.6), "acc": m_("acc", ACC, rough=0.55), "white": m_("white", "#ffffff", rough=0.6)}


def paper(w, h, n=1, col=PAPER, curl=0.0):
    """a sheet w x h on n - 1 other sheets. curl (0.1 to 0.3) lifts its lower right corner: print nothing there"""
    Q, m = _surface(w, h, 0.03 + 0.035 * (n - 1)), m_("paper" + col, col, rough=0.75, spec=0.25)
    c, v = 30, []
    for j in range(c + 1):
        for i in range(c + 1):
            u = max(0, i / c - j / c - 0.66)
            v.append(((i / c - 0.5) * w, (j / c - 0.5) * h, curl * 6 * u * u))
    me = bpy.data.meshes.new("sheet")
    me.from_pydata(v, [], [(j * (c + 1) + i, j * (c + 1) + i + 1, (j + 1) * (c + 1) + i + 1, (j + 1) * (c + 1) + i) for j in range(c) for i in range(c)])
    me.materials.append(m)
    for p in me.polygons:
        p.use_smooth = True
    link(bpy.data.objects.new("sheet", me)).parent = Q["root"]
    rnd = random.Random(7)
    for k in range(1, n):
        q = rbox(w, h, 0.026, 0.02, m, 3)
        q.location, q.rotation_euler, q.parent = (rnd.uniform(-0.05, 0.05), rnd.uniform(-0.05, 0.05), -0.005 - 0.035 * k), (0, 0, R(rnd.uniform(-0.7, 0.7))), Q["root"]
    return Q


def put(Q, s, h, x, y, col=None, fit=None, align=-1, minor=False):
    """print on a thing, from x to the right. minor = nobody must read it (the name of a firm on a badge): the check leaves it out"""
    room = Q["w"] / 2 - 0.3 - x if align == -1 else Q["w"] - 0.4  # never over the edge of the thing
    o = text(Q, s, h, x, y, col, 0.022, align, min(fit or room, room) if room > 0 else fit)
    o["minor"] = minor
    return o


def rule(Q, x, y, w, m="soft", h=0.025):
    """a thin printed line from x to the right"""
    return slab(Q, x + w / 2, y, w, h, 0.012, Q[m], 0.01, 0.01)


def para(Q, x, y, w, n, step=0.3, h=0.07, seed=1):
    """n lines of small print that nobody must read, pale. Keep it short and away from the point of the scene: grey bars look unfinished"""
    rnd, v = random.Random(seed), []
    for j in range(n):
        a, end = x, x + w * (0.55 if j == n - 1 and n > 1 else 1)
        while a < end - 0.12:
            b = min(end, a + rnd.uniform(0.14, 0.55))
            v += [(a, y - j * step, 0), (b, y - j * step, 0), (b, y - j * step + h, 0), (a, y - j * step + h, 0)]
            a = b + 0.08
    me = bpy.data.meshes.new("small print")
    me.from_pydata(v, [], [(i, i + 1, i + 2, i + 3) for i in range(0, len(v), 4)])
    me.materials.append(m_("small print", "#b7b5b0", rough=0.9))
    o = link(bpy.data.objects.new("small print", me))
    o.location, o.parent = (0, 0, 0.014), Q["root"]
    return o


def document(firm, title, body, sign=(), n=6, turn=0, x=0, y=0, t=None):
    """a real printed document on n sheets, A4 (5.6 x 7.92): mark and name of the firm, title, the lines of body with small print between
    them, two signatures. A line that begins with a digit is a heading. ["words"] = {line: its print} for under() and closer(): the check
    asks only of those lines that a viewer can read them, the others are there because a real page has them"""
    Q = paper(5.6, 7.92, n, curl=0.3)
    Q["words"] = {}
    slab(Q, -2.02, 3.38, 0.36, 0.36, 0.012, Q["ink"], 0.05, 0.012)
    slab(Q, -1.95, 3.31, 0.15, 0.15, 0.022, Q["white"], 0.02, 0.012)
    put(Q, firm, 0.4, -1.72, 3.38, fit=2.9, minor=True)
    para(Q, 1.3, 3.42, 0.95, 2, 0.16, 0.055, 3)
    rule(Q, -2.2, 3.03, 4.4)
    Q["words"][title] = put(Q, title, 0.72, -2.24, 2.5, fit=4.5, minor=True)
    end = -2.7 if sign else -3.3
    step = min(1.35, (1.85 - end) / max(1, len(body)))
    for k, s in enumerate(body):
        v = 1.85 - step * k
        Q["words"][s] = put(Q, s, 0.36 if s[0].isdigit() else 0.4, -2.22, v, fit=4.5, minor=True)
        rows = int((step - 0.44) / 0.23)
        if rows > 0:
            para(Q, -2.2, v - 0.42, 4.4, rows, 0.23, 0.07, 4 + k)
    pen = [(0, 0), (0.18, 0.42), (0.26, 0.02), (0.42, 0.26), (0.55, 0.03), (0.72, 0.22), (0.86, 0.05), (1.35, 0.16)]
    for a, who in zip((-2.2, 0.3), sign):
        rule(Q, a, -3.2, 1.9, "ink", 0.018)
        put(Q, who, 0.24, a - 0.02, -3.42, GREY, 1.9, minor=True)
        wire([(a + 0.15 + u, -3.14 + v * (1 if a < 0 else 0.8), 0.018) for u, v in pen], 0.014, m_("blue ink", "#26365e", rough=0.6)).parent = Q["root"]
    wire([(-2.55, 3.62, 0.0), (-2.52, 3.64, 0.03), (-2.25, 3.77, 0.03), (-2.22, 3.79, 0.0)], 0.014, m_("steel", "#babdc3", rough=0.3, metal=1.0), smooth=False).parent = Q["root"]
    return lay(Q, x, y, turn, t)


def table_of(Q, rows, x, y, h=0.9, step=1.5, when=None):
    """a printed table. rows = [(name, value, value, ...)], x = [left edge of each column]; when = the second at which each row's values
    come. One size for all values. Returns the rows as lists of printed lines, for under()"""
    out = []
    for j, row in enumerate(rows):
        v = y - step * j
        line = [put(Q, s, h * (1 if i == 0 else 0.9), x[i], v, None if i == 0 else "#3c4048") for i, s in enumerate(row)]
        if when:
            come(Q, line[1:], when[j])
        if j < len(rows) - 1:
            rule(Q, x[0], v - step / 2, Q["w"] / 2 - 0.6 - x[0])
        out.append(line)
    return out


def circle(Q, x, y, r, a, b):
    """a circle is drawn with a pen around a word or a day between the seconds a and b"""
    o = wire([(x + r * 1.12 * math.cos(1.9 + 0.55 * i), y + r * math.sin(1.9 + 0.55 * i), 0.05) for i in range(13)], 0.035, Q["acc"])
    o.parent = Q["root"]
    for f in range(F0 - 1, F1 + 2):
        o.data.bevel_factor_end = smooth(span(f, a, b))
        o.data.keyframe_insert("bevel_factor_end", frame=f)
    show(o, a)


def strike(Q, o, a, b):
    """a thin line goes through a printed line o: no more true. The words stay readable"""
    x, y, w = o["line"]
    grow(slab(Q, 0, 0, w + 0.2, 0.035, 0.03, Q["acc"], 0.01, 0.01), x - 0.1, y + 0.36, 0.03, w + 0.2, a, b)


# ---------------------------------------------------------------- screens
def _glass(w, h, r):
    Q = _surface(w, h, 0.27)
    slab(Q, 0, 0, w + 0.2, h + 0.2, -0.13, m_("body", "#3f4249", rough=0.34, metal=0.9), r + 0.08, 0.24)
    slab(Q, 0, 0, w + 0.14, h + 0.14, -0.012, m_("glass", "#08090b", rough=0.12, coat=0.6), r + 0.05, 0.024)
    return Q


def phone(x, y, turn=0, t=None, k=1.0):
    """a thin phone, glass up, 1.86 x 4. k = 1.8 for a scene that happens on its screen. Give it pages with page()"""
    Q = _glass(1.72, 3.86, 0.27)
    glass = m_("glass", "#08090b", rough=0.12, coat=0.6)
    slab(Q, 0.33, 1.32, 1.1, 1.1, -0.245, m_("body", "#3f4249", rough=0.34, metal=0.9), 0.28, 0.05)
    for u, v in ((0.08, 1.57), (0.08, 1.07), (0.58, 1.32)):
        cyl(0.19, 0.03, glass, (u, v, -0.278)).parent = Q["root"]
    Q["root"].scale, Q["z"] = (k, k, k), 0.27 * k
    return lay(Q, x, y, turn, t)


def tablet(w=19.2, h=8.4, x=0, y=0, turn=0, t=None):
    """a large screen that lies on the table and fills the picture: for a settings page, a form, a chat, a program. Give it a page()"""
    return lay(_glass(w, h, 0.36), x, y, turn, t)


def face_down(x, y, turn=0, k=1.0):
    """place and rotation of a phone on its glass, for move()"""
    return (x, y, 0.03 * k), (0, 180, turn)


def laptop(x, y, turn=0):
    """an open laptop, 8.3 x 5.7. Returns its standing screen, 8 x 5.2: give it an app() or a page(), and go there with closer(t, screen, pitch=20)"""
    metal, dark, base = m_("laptop", "#a9acb2", rough=0.36, metal=0.9), m_("keys", "#24262b", rough=0.6), grp()
    base.location, base.rotation_euler, deck = (x, y, 0), (0, 0, R(turn)), {"root": base}
    slab(deck, 0, 0, 8.3, 5.7, 0.13, metal, 0.3, 0.22)
    for j in range(5):
        for i in range(13):
            slab(deck, -3.42 + 0.57 * i, 1.95 - 0.55 * j, 0.49, 0.47, 0.255, dark, 0.07, 0.05)
    slab(deck, 0, -1.75, 3.1, 1.7, 0.243, m_("pad", "#9a9da3", rough=0.3, metal=0.8), 0.12, 0.01)
    Q = tablet(8.0, 5.2)
    Q["root"].parent = base
    anim(Q["root"], lambda f: ((0, 3.5, 2.95), (R(75), 0, 0)))
    return Q


def app(Q, name, a=None, b=None):
    """the window of a chat program on a screen: its name, other conversations as grey lines, the field to write in. Returns the page;
    ["left"], ["right"] and ["top"] are the edges of the free part between the name and the field"""
    S = page(Q, "#ffffff", a, b)
    w, h = Q["w"], Q["h"]
    side, left = w * 0.2, -w / 2 + w * 0.2 + 0.35
    form(S, -w / 2 + side / 2 + 0.1, 0, side, h - 0.2, "#e9ebee", 0.15, 0.02)
    for k in range(4):
        form(S, -w / 2 + side / 2 + 0.1, h / 2 - 0.7 - 0.45 * k, side * 0.7, 0.1, "#c3c7cd", 0.04)
    say(S, name, h * 0.115, left, h / 2 - h * 0.125, fit=w / 2 - left - 0.3)
    form(S, (left + w / 2 - 0.3) / 2, -h / 2 + 0.75, w / 2 - 0.3 - left, 0.8, "#e9ebee", 0.3)
    return {**S, "left": left, "right": w / 2 - 0.3, "top": h / 2 - h * 0.25}


TURNED: list = []  # the pages of this scene: (group, first second, last second)


def page(Q, col="#ffffff", a=None, b=None):
    """a lit page on a phone or a tablet, from second a to b. Print on it with say(); returns the page as a surface"""
    g = grp()
    g.parent = Q["root"]
    S = {**Q, "root": g, "print": INK if col > "#8" else "#ffffff"}
    slab(S, 0, 0, Q["w"], Q["h"], 0.004, m_("page" + col, "#000000", rough=0.25, emit=0.9, emit_col=col), 0.24, 0.02)
    show(g, T0 if a is None else a)
    gone(g, b)
    TURNED.append((g, a, b))
    return S


def turned_pages():
    """what was printed on a page after page() made it comes and goes with that page. scenes.py calls it when the scene is complete"""
    for g, a, b in TURNED:
        for q in g.children_recursive:
            act = q.animation_data and q.animation_data.action
            timed = act and any(c.data_path == "hide_render" for la in act.layers for st in la.strips for bag in st.channelbags for c in bag.fcurves)
            if not timed:  # gone() alone would hide it from the first frame
                show(q, T0 if a is None else a)
            gone(q, b)


def say(S, s, h, x, y, col=None, align=-1, fit=None, t=None):
    """words on a page, over the lit forms; t = the second at which they come"""
    o = text(S, s, h, x, y, col, 0.07, align, fit)
    if t is not None:
        come(S, [o], t)
    return o


def form(S, x, y, w, h, col, r=0.12, n=0.03):
    """a flat lit form on a page: a button, a field, a bubble. x, y = its middle"""
    return slab(S, x, y, w, h, n, m_("form" + col, "#000000", rough=0.35, emit=0.9, emit_col=col), r, 0.012)


def clock(Q, time, day="", a=None, b=None):
    """a phone at rest: the time, the day"""
    S = page(Q, "#1d2129", a, b)
    for words, h, y, col in ((time, 0.62, 0.95, None), (day, 0.34, 0.42, "#b9bec8")):
        if words:
            say(S, words, h, 0, y, col, 0, 1.5)["minor"] = True
    form(S, 0, -1.72, 0.62, 0.05, "#c9ced8", 0.02)
    return S


def switch(S, x, y, on=True, k=1.0):
    """the switch of a setting"""
    form(S, x, y, 1.5 * k, 0.8 * k, ACC if on else "#b9bcc3", 0.4 * k, 0.04)
    form(S, x + (0.34 if on else -0.34) * k, y, 0.62 * k, 0.62 * k, "#ffffff", 0.31 * k, 0.056)


def settings(S, title, rows, when, h=0.95):
    """a real settings page: rows = [(name, value)]. The row that the voice speaks about is lit, the value comes with it"""
    top, left = S["h"] / 2, -S["w"] / 2 + 0.7
    step = (S["h"] - 2.15) / len(rows)  # some room under the last row
    say(S, title, h, left, top - 0.95)
    for i, (name, value) in enumerate(rows):
        y, t = top - 1.75 - step * (i + 0.5), when[i]
        slab(S, 0, y + step / 2, S["w"] - 1.4, 0.03, 0.02, S["soft"], 0.01, 0.01)
        lit = form(S, 0, y, S["w"] - 0.6, step * 0.92, "#fbe4da", 0.2, 0.026)
        show(lit, t)
        gone(lit, when[i + 1] if i + 1 < len(rows) else None)
        say(S, name, h, left, y)
        first = value.split(" ")[0].lower()
        say(S, value, h * 0.94, left + S["w"] * 0.31, y, "#3c4048", fit=S["w"] * (0.52 if first in ("on", "off") else 0.62), t=t + 0.35)
        if first in ("on", "off"):  # the real control, when the value says how it stands
            a = grp()
            a.parent = S["root"]
            switch({**S, "root": a}, S["w"] / 2 - 1.5, y, first == "on")
            come(S, [a], t + 0.35)


def call(Q, who, state, a=None, b=None, live=True):
    """a phone call: name, state, the round buttons with their handsets. live = it rings and can be answered"""
    S = page(Q, "#1d2129", a, b)
    say(S, who, 0.42, 0, 0.95, align=0, fit=1.5)
    say(S, state, 0.28, 0, 0.45, "#b9bec8", align=0, fit=1.5)
    for x, col, turn in ((-0.44, "#d0392b", 180), (0.44, "#2f9a57", 45)) if live else ((0, "#d0392b", 180),):
        form(S, x, -1.2, 0.62, 0.62, col, 0.31)
        o = wire([(0.17 * math.cos(R(200 + 14 * i)), 0.17 * math.sin(R(200 + 14 * i)) + 0.08, 0) for i in range(11)], 0.034, m_("handset", "#ffffff", emit=0.9, emit_col="#ffffff"))
        ends = [cyl(0.055, 0.05, m_("handset", "#ffffff"), (s * 0.155, 0.04, 0)) for s in (-1, 1)]
        g = grp(o, *ends)
        g.parent, g.location, g.rotation_euler = S["root"], (x, -1.2, 0.07), (0, 0, R(turn))
    return S


# ---------------------------------------------------------------- small things of a desk
def badge(x, y, name, firm, turn=0, t=None):
    """a badge on its clip"""
    Q = _surface(1.75, 2.6, 0.09)
    slab(Q, 0, 0, 1.75, 2.6, -0.04, m_("card", "#f7f6f2", rough=0.35, coat=0.3), 0.14, 0.06)
    slab(Q, 0, 0.62, 1.75, 0.5, -0.005, Q["ink"], 0.02, 0.012)
    put(Q, firm, 0.3, 0, 0.62, "#ffffff", 1.5, 0, True)
    put(Q, name, 0.56, 0, -0.05, None, 1.45, 0, True)
    para(Q, -0.55, -0.55, 1.1, 1, seed=8)
    for i, w in enumerate((3, 1, 2, 1, 1, 3, 1, 2, 2, 1, 3, 1)):
        slab(Q, -0.55 + 0.1 * i, -0.92, 0.02 * w, 0.3, 0.004, Q["ink"], 0.004, 0.008)
    steel = m_("steel", "#babdc3", rough=0.3, metal=1.0)
    cyl(0.07, 0.04, steel, (0, 1.42, 0.035)).parent = Q["root"]
    slab(Q, 0, 1.1, 0.46, 0.11, -0.004, m_("slot", "#4c4d50", rough=0.8), 0.05, 0.012)
    slab(Q, 0, 1.42, 0.3, 0.78, 0.01, m_("strap", "#d9dadb", rough=0.25, coat=0.5), 0.1, 0.03)
    slab(Q, 0, 1.98, 0.42, 0.62, 0.03, steel, 0.06, 0.12)
    slab(Q, 0, 2.2, 0.5, 0.1, 0.07, steel, 0.03, 0.1)
    return lay(Q, x, y, turn, t)


def note(x, y, words, turn=0, t=None, w=3.2, col="#f3dc82"):
    """a sticky note with one to three lines; ["lines"] are its lines"""
    Q = paper(w, w, col=col)
    Q["z"] = 0.06
    Q["lines"] = lines(Q, words, w / 2 - 0.65, 0.62, 1.3, x=-w / 2 + 0.25)
    return lay(Q, x, y, turn, t)


def card(x, y, w, h, words, size=0.7, turn=0, t=None, col=PAPER):
    """a printed card or slip with one to three lines; ["lines"] are its lines"""
    Q = paper(w, h, col=col)
    Q["lines"] = lines(Q, words, h / 2 - 0.35 - size * 0.4, size, 1.4)
    return lay(Q, x, y, turn, t)


def notepad(x, y, words=(), turn=0, w=7.6, h=6.6, size=0.85, t=None):
    """a ruled notepad with a wire at its top; words = lines written on it, ["lines"]"""
    Q = paper(w, h, 9)
    y0, st = h / 2 - 1.25, size * 1.5
    for k in range(int((h - 1.4) / st) + 1):
        rule(Q, -w / 2 + 0.3, y0 - size * 0.62 - st * k, w - 0.6, h=0.014)
    Q["lines"] = [put(Q, s, size, -w / 2 + 0.5, y0 - st * k, fit=w - 0.9) for k, s in enumerate(words)]
    c, r = int(w / 0.24), 0.13
    wire([(-w / 2 + 0.2 + (w - 0.4) * i / (c * 4), h / 2 - 0.12 + r * math.cos(i * math.pi / 2), -0.1 + 1.3 * r * math.sin(i * math.pi / 2)) for i in range(c * 4)], 0.018, m_("wire", "#2b2d32", rough=0.4, metal=0.6)).parent = Q["root"]
    return lay(Q, x, y, turn, t)


def pen(col="#26282d"):
    """a slim pen along x; its tip is the origin. Lay it beside the paper, never on words"""
    body, steel = m_("pen" + col, col, rough=0.3, coat=0.5), m_("steel", "#babdc3", rough=0.3, metal=1.0)
    tip, point = lathe([(0.012, 0), (0.03, 0.06), (0.1, 0.42), (0.115, 0.5), (0.115, 3.7), (0.09, 3.76), (0, 3.76)], body, 40), lathe([(0.013, -0.01), (0.032, 0.06), (0.07, 0.26)], steel, 32)
    tip.rotation_euler = point.rotation_euler = (0, math.pi / 2, 0)
    return {"root": grp(tip, point, cyl(0.121, 0.09, steel, (2.35, 0, 0), (0, math.pi / 2, 0)), box(1.05, 0.06, 0.03, steel, (3.05, 0, 0.13), 0.01)), "z": 0.12}


def stamp(Q, words, x, y, t, w=3.2, turn=4, away=(16, -5)):
    """a hand stamp comes down on thing Q at second t, leaves its print in the accent and goes out of the picture within one second"""
    g = grp(box(w + 0.2, 1.1, 0.1, m_("rubber", "#3a2320", rough=0.7), (0, 0, 0), 0.02), box(w + 0.3, 1.2, 0.4, m_("stamp wood", "#8a5a34", rough=0.4, coat=0.4), (0, 0, 0.1), 0.05), lathe([(0.0, 2.3), (0.26, 2.24), (0.36, 2.0), (0.3, 1.7), (0.17, 1.35), (0.17, 0.9), (0.3, 0.5)], m_("stamp grip", "#26282d", rough=0.3, coat=0.6)))
    (px, py), z = spot(Q, x, y), turn + Q["at"][2]
    out = (px + away[0], py + away[1], 0)
    ks = [(T0, out), (t - 1.2, out), (t - 0.3, (px, py, 1.6)), (t, (px, py, Q["z"] + 0.02)), (t + 0.2, (px, py, Q["z"] + 0.02)), (t + 0.45, (px + away[0] * 0.1, py + away[1] * 0.1, 1.4)), (t + 1.0, out)]

    def go(f):
        for (a, p0), (b, p1) in zip(ks, ks[1:]):
            if f / FPS <= b:
                return V3(p0).lerp(V3(p1), smooth(span(f, a, b)) if b > a else 1), (0, 0, R(z))
        return V3(out), (0, 0, R(z))

    anim(g, go)
    s = {**Q, "root": grp()}
    s["root"].parent, s["root"].location, s["root"].rotation_euler = Q["root"], (x, y, 0.012), (0, 0, R(turn))
    for u, v, a, b in ((0, 0.48, w, 0.05), (0, -0.48, w, 0.05), (-w / 2, 0, 0.05, 1.0), (w / 2, 0, 0.05, 1.0)):
        slab(s, u, v, a, b, 0.012, Q["acc"], 0.01, 0.01)
    put(s, words, 0.85, 0, 0, ACC, w - 0.3, 0)
    show(s["root"], t + 0.08)


def book(x, y, w, h, d, col, turn=0, t=None, ink="#ffffff"):
    """a thick bound document or a binder: two covers, a spine, the pages between them. Its cover is the surface to print on"""
    Q = _surface(w, h, d, ink)
    c, pg = m_("cover" + col, col, rough=0.5, coat=0.15), m_("pages", "#ece7da", rough=0.9)
    for n in (-0.04, -d + 0.04):
        slab(Q, 0, 0, w, h, n, c, 0.06, 0.08)
    slab(Q, -w / 2 + 0.05, 0, 0.1, h, -d / 2, c, 0.03, d)
    slab(Q, -0.02, 0, w - 0.2, h - 0.2, -d / 2, pg, 0.03, d - 0.14)
    return lay(Q, x, y, turn, t)


def folder(x, y, words, turn=0, w=6.3, h=8.4, opens=None, col="#d8bd86"):
    """a card folder with a label. opens = the second at which its cover turns over to the left; lay the pages at x, y inside it"""
    m = m_("folder", col, rough=0.8)
    base = grp(box(w, h, 0.06, m, (0, 0, 0), 0.03), box(2.2, 0.7, 0.06, m, (w / 2 - 1.4, h / 2 + 0.2, 0), 0.03))
    base.location, base.rotation_euler = (x, y, 0), (0, 0, R(turn))
    Q = _surface(w, h, 0.2)
    Q["root"].parent = base
    slab(Q, w / 2, 0, w, h, -0.03, m, 0.05, 0.06)
    slab(Q, w / 2, h * 0.14, w * 0.78, 1.7, 0.004, m_("card", "#f7f6f2", rough=0.35, coat=0.3), 0.04, 0.014)
    text(Q, words, 0.95, w / 2, h * 0.14, None, 0.022, 0, w * 0.68)
    anim(Q["root"], lambda f: ((-w / 2, 0, 0.2), (0, -R(179) * (smooth(span(f, opens, opens + 1.6)) if opens else 0), 0)))
    return Q


# ---------------------------------------------------------------- the calendar
MONTH = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


def weekday(y, m, d):
    """0 = Monday"""
    y -= m < 3
    return (y + y // 4 - y // 100 + y // 400 + (0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4)[m - 1] + d + 6) % 7


def day(y, m, d):
    """the middle of a day on a leaf of the calendar, for circle()"""
    c = weekday(y, m, 1) + d - 1
    return -2.52 + 0.84 * (c % 7), 1.0 - 0.8 * (c // 7)


def calendar(x, y, year, month, turn=0, t=None):
    """one month, 6.4 x 7, with the true weekdays. Write the year as a number in the set: the program makes its print by itself"""
    Q = paper(6.4, 7.0, 6)
    put(Q, MONTH[month - 1], 0.9, -2.85, 2.7)
    put(Q, str(year), 0.75, 2.85, 2.7, GREY, align=1)
    rule(Q, -2.9, 1.75, 5.8)
    for d in range(1, 32 if month in (1, 3, 5, 7, 8, 10, 12) else 31 if month != 2 else 30 if year % 4 == 0 else 29):
        u, v = day(year, month, d)
        put(Q, str(d), 0.55, u, v, GREY if weekday(year, month, d) > 4 else None, None, 0, True)
    return lay(Q, x, y, turn, t)


def desk_calendar(x, y, months, flips=(), turn=-6, k=0.75):
    """a month calendar that stands on the desk. months = [(2026, 12), (2027, 1), ...], flips = the second at which each leaf turns over.
    Returns its leaves; circle(leaf, *day_of(y, m, d), 0.42, a, b) marks a day"""
    base, out, lean, top = grp(), [], 72, 7.0 * math.sin(R(72)) + 0.15
    base.location, base.rotation_euler, base.scale = (x, y, 0), (0, 0, R(turn)), (k, k, k)
    for i, (year, month) in enumerate(months):
        Q = calendar(0, 0, year, month)
        for j, s in enumerate("MTWTFSS"):
            put(Q, s, 0.4, -2.52 + 0.84 * j, 1.8, GREY, None, 0, True)
        for o in Q["root"].children:
            o.location.y -= 3.6
            if 0 < i < len(months) - 1 and "word" in o:
                o["minor"] = True  # it only passes
            if o.location.z < -0.001:  # one leaf, not a pad
                o.hide_render = True
        Q["root"].animation_data_clear()
        Q["root"].parent, a = base, flips[i] if i < len(flips) else None

        def go(f, a=a, i=i):
            q = smooth(span(f, a, a + 0.8)) if a else 0
            return (0, 0.1 * i + q * (1.3 - 0.2 * i), top), (R(lean - q * (180 + 2 * lean)), 0, 0)

        anim(Q["root"], go)
        out.append(Q)
    b = m_("board", "#c9c2b2", rough=0.9)
    for s in (1, -1):
        e = grp(rbox(6.5, 7.15, 0.07, 0.03, b, 3))
        e.children[0].location = (0, -3.6, 0)
        e.parent, e.location, e.rotation_euler = base, (0, 0.56 + 0.3 * (s < 0), top), (R(lean if s > 0 else 180 - lean), 0, 0)
    c = grp()
    c.parent, c.location = base, (0, 0.1, top)
    for i in range(20):
        wire([(-2.85 + 0.3 * i, 0.13 * math.cos(v), 0.13 * math.sin(v)) for v in (0, 1.57, 3.14, 4.71)], 0.02, m_("wire", "#2b2d32", rough=0.4, metal=0.6), closed=True).parent = c
    return out


def day_of(y, m, d):
    """the middle of a day on a leaf of desk_calendar()"""
    u, v = day(y, m, d)
    return u, v - 3.6
