"""More kinds of picture, each for one idea: a screen, an assembly line, a gate, a balance, a team, a loop, a road.
Same contract as kinds.py: build the scene, return its view."""

import math
import random

import bpy
from kit import cyl, grp, mat, rbox, ribbon, screen
from mathutils import Vector as V3
from objects import wire
from stage import F1, FPS, IT, JOB, P, SC, T0, WIDE, Z1, accent, anim, box, clay, face, fade, gone, label, lit, mark, plane, seen, sheet, show, smooth, span, thing, unit

STEEL, GUN, RUBBER = ("#b4b7bd", 0.28, 1.0), ("#26282d", 0.34, 0.85), ("#1d1e21", 0.6, 0.0)
END = F1 / FPS


def m3(c):
    return mat("m" + c[0], c[0], rough=c[1], metal=c[2])


def k_screen():
    """a display on a desk: the pictures of the conversation (or the code) come from the browser, one for each line"""
    w, h, foot = 8.0, 4.8, 0.75
    dark = m3(GUN)
    b = rbox(w + 0.22, 0.16, h + 0.22, 0.1, dark, 8)
    b.location = (0, 0.1, foot + h / 2)
    box(1.1, 0.12, foot + 0.6, m3(STEEL), (0, 0.32, 0), 0.05)
    cyl(1.25, 0.07, m3(STEEL), (0, 0.35, 0.035), v=96)
    for i, f in enumerate(SC["stages"]):
        s = screen(f, w, h, 0.95, 0.3)
        s.location, s.rotation_euler = (0, 0.012 - 0.004 * i, foot + h / 2), (math.pi / 2, 0, 0)
        if i:
            show(s, mark(i))
    keys = box(4.4, 1.35, 0.12, clay("kb", "#e8e5dd", 0.5), (-0.2, -2.3, 0), 0.12)
    keys.rotation_euler[2] = 0.04
    cap = clay("cap", "#fbf9f4", 0.55)
    for r in range(4):
        for c in range(13):
            box(0.27, 0.24, 0.05, cap, (-2.15 + 0.325 * c + 0.05 * r, -1.83 - 0.31 * r, 0.115), 0.04)
    box(0.62, 1.0, 0.2, clay("ms", "#e8e5dd", 0.4), (2.9, -2.35, 0), 0.24)
    for name, x, y, size, turn in (("lamp", -5.9, 0.6, 5.2, 0.5), ("plant", 6.0, 0.9, 3.6, 0.3)):
        if name in JOB.get("real", {}):
            o, _ = thing(name, size, P["accent"])
            o.location, o.rotation_euler = (x, y, 0), (0, 0, turn)
    seen(0, 0, 0, w + 0.4, 0.3, foot + h + 0.2)
    n = len(IT)
    for i in range(1, n + 1):
        seen(0, 0, foot + h - (h - 0.5) * i / n - 0.5, w * 0.94, 0.3, (h - 0.5) / n + 0.3, i)
    return -15, -3, 12, WIDE


def k_line():
    """an assembly line: a page goes through every station and comes out with one more band"""
    n, gap = len(IT), 4.9
    xs = [(i - (n - 1) / 2) * gap for i in range(n)]
    half = gap * n / 2 + 1.6
    ribbon([V3((-half + 2 * half * j / 60, 0, 1.0)) for j in range(61)], [V3((0, 1, 0))] * 61, [Z1] * 61, 2.3, 0.14, m3(RUBBER))
    for y in (-1.25, 1.25):
        box(2 * half, 0.12, 0.34, m3(STEEL), (0, y, 0.8), 0.04)
        for j in range(n + 1):
            box(0.16, 0.16, 0.85, m3(STEEL), (-half + 0.8 + j * (2 * half - 1.6) / n, y, 0), 0.03)
    for j in range(int(2 * half / 0.5)):
        cyl(0.045, 0.04, m3(GUN), (-half + 0.25 + 0.5 * j, -1.32, 0.97), (math.pi / 2, 0, 0), v=16)
    for i, x in enumerate(xs, 1):
        unit(x, 0, 0.5, 3.4, 3.0, 2.3, i, mark(i))
        seen(x, 0, 0.3, 3.8, 3.0, 2.7, i)
    stops = [xs[0] - gap / 2 - 0.35] + [x + gap / 2 for x in xs[:-1]] + [xs[-1] + gap / 2 + 0.35]
    for b in range(n + 1):  # the page with b bands lives between station b and b + 1
        o = sheet(range(b))
        a = T0 if b == 0 else mark(b) + 0.35
        z = mark(b + 1) if b < n else END + 1

        def go(f, b=b, a=a, z=z):
            k0 = smooth(span(f, a, a + 0.9)) if b else 1
            k1 = smooth(span(f, z - 0.35, z + 0.4)) if b < n else 0
            x = (xs[b - 1] if b else stops[0]) + (stops[b] - (xs[b - 1] if b else stops[0])) * k0
            return (x + ((xs[b] - stops[b]) * k1 if b < n else 0), 0, 1.1), (0, 0, math.pi / 2)

        anim(o, go)
        show(o, a)
        if b < n:
            for q in o.children_recursive:
                q.hide_render = True
                q.keyframe_insert("hide_render", frame=round((z + 0.42) * FPS))
    return -22, -8, 24, WIDE


def k_gate():
    """a check on the way: what is right goes on, what is wrong leaves the line. Both ends have a display that says what it means"""
    belt, frame = m3(RUBBER), mat("post", "#c4c7cd", rough=0.34, metal=0.9)
    ribbon([V3((-6.2 + 0.2 * j, 0, 0.1)) for j in range(54)], [V3((0, 1, 0))] * 54, [Z1] * 54, 2.5, 0.12, belt)
    t1, t2 = mark(1), mark(2)
    good, bad = P["kinds"][1] if P["many"] else P["accent"], "#c9372c"
    light = lit("light", [(T0 - 0.1, "#63646a"), (t1 - 0.5, "#63646a"), (t1 - 0.2, good), (t2 - 0.7, good), (t2 - 0.3, bad)], 3.6)
    for y in (-1.6, 1.6):
        box(0.8, 0.5, 3.1, frame, (0, y, 0), 0.06)
        box(0.05, 0.12, 2.6, light, (-0.42, y, 0.3), 0.02)
    box(0.8, 3.7, 0.55, frame, (0, 0, 3.0), 0.06)
    box(0.05, 3.2, 0.12, light, (-0.42, 0, 3.22), 0.02)
    scan = mat("scan", good, emit=1.6, emit_col=good, alpha=0.2)
    scan.surface_render_method = "BLENDED"
    fade(scan, [(T0 - 0.1, good), (t2 - 0.7, good), (t2 - 0.3, bad)], "Emission Color")
    p = plane(2.7, 2.8, scan)
    p.location, p.rotation_euler = (0, 0, 1.6), (math.pi / 2, 0, math.pi / 2)
    for i, (x, y) in enumerate(((7.6, 0), (1.7, -5.0)), 1):
        box(6.6, 2.7, 0.16, m3(GUN), (x, y, 0), 0.08)
        unit(x + 1.15, y + 0.6, 0.16, 4.0, 0.5, 1.9, i, mark(i) + 0.6, colour=(good, bad)[i - 1])
        seen(x, y, 0, 6.6, 2.7, 2.1, i)
    seen(0, 0, 0, 0.8, 3.7, 3.6)
    seen(-4.6, 0, 0, 1.0, 2.0, 1.2)
    if "carton" in JOB.get("real", {}):  # the real box; the wrong one lies askew
        ok, no = grp(thing("carton", 1.9, "")[0]), grp(thing("carton", 1.9, "")[0])
        no.children[0].rotation_euler, foot = (0.0, 0.16, 0.35), 0.16
    else:
        ok, no = (grp(rbox(1.15, 1.15, 1.15, 0.05, clay(n, "#fbf7ee", 0.4), 7)) for n in ("ok", "no"))
        no.children[0].rotation_euler, foot = (0.0, 0.12, 0.2), 0.735

    def right(f):
        return (-5.0 + 3.0 * smooth(span(f, T0, t1 - 0.6)) + 7.3 * smooth(span(f, t1 - 0.3, t1 + 0.9)), -0.1, foot), (0, 0, 0)

    def wrong(f):
        k, q = smooth(span(f, t1 + 0.4, t2 - 0.5)), span(f, t2, t2 + 0.75)
        s = smooth(q)
        return (-6.0 + 4.4 * k + 1.2 * s, -5.1 * s, foot + 0.9 * math.sin(math.pi * s)), (0.0, 0.0, -1.2 * s)

    anim(ok, right)
    anim(no, wrong)
    show(no, t1 + 0.35)
    return -20, -6, 22, WIDE


def spring(f, t, k=2.6, w=5.5):
    """0 before t, then 1 after a few damped swings"""
    s = f / FPS - t
    return 0 if s <= 0 else 1 if s > 2.6 else 1 - math.exp(-k * s) * math.cos(w * s)


def k_balance():
    """two weights on a beam: each one tips it when the voice names it; "heavy": true wins, without it they hang level"""
    brass, dark = mat("brass", "#c79a4b", rough=0.24, metal=1.0), m3(GUN)
    cyl(1.5, 0.22, dark, (0, 0.6, 0.11), v=128)
    cyl(0.15, 5.0, brass, (0, 0.6, 2.6), v=48)
    cyl(0.3, 0.5, brass, (0, 0.6, 5.1), (math.pi / 2, 0, 0), v=64)
    arm, drop_, top = 3.9, 3.1, 5.1
    tip = 0.2 if IT[1].get("heavy") else -0.2 if IT[0].get("heavy") else 0.0
    ts = mark(1), mark(2)

    def tilt(f):
        return -0.17 * spring(f, ts[0] + 0.34) + (0.17 + tip) * spring(f, ts[1] + 0.34)  # over 0: the right side goes down

    beam = grp(rbox(2 * arm + 0.3, 0.2, 0.26, 0.05, brass, 5))
    anim(beam, lambda f: ((0, 0.6, top), (0, tilt(f), 0)))
    for i, side in enumerate((-1, 1), 1):
        parts = [cyl(1.75, 0.1, brass, (0, 0, -drop_), v=128)]
        parts += [wire([(0, 0, 0), (1.55 * math.cos(a), 1.55 * math.sin(a), -drop_)], 0.022, brass, smooth=False) for a in (0, math.pi / 2, math.pi)]
        pan = grp(*parts)

        def hang(f, side=side):
            a = tilt(f)
            return (side * arm * math.cos(a), 0.6, top - side * arm * math.sin(a)), (0, 0, 0)

        anim(pan, hang)
        c = accent(i) if P["many"] else (P["accent"] if i == 1 else P["mid"])
        w = grp(rbox(3.0, 1.3, 1.45, 0.05, clay(f"w{i}", c, 0.42), 8))
        for text, h, dz in ((IT[i - 1]["title"], 0.6, 0.26 if IT[i - 1].get("sub") else 0), (IT[i - 1].get("sub"), 0.42, -0.34)):
            o = label(text, h, "#ffffff", (0, -0.653, dz), up=True, fit=2.7)
            if o:
                o.parent = w
        t = ts[i - 1]

        def fall(f, side=side, t=t):
            (x, y, z), _ = hang(f, side)
            return (x, y, z - drop_ + 0.78 + 3.4 * (1 - span(f, t, t + 0.36) ** 2)), (0, 0, 0)

        anim(w, fall)
        show(w, t)
        seen(side * arm, 0.6, top - drop_ - 0.75, 3.5, 3.5, 2.6, i)
    seen(0, 0.6, 0, 3, 3, 5.5)
    return -16, 7, 12, WIDE


def k_team():
    """a model that delegates: the page comes apart, each worker gets a part, the parts come back as one page. Three items = the three phases"""
    track = mat("track", "#2b2d32", rough=0.42, metal=0.7)
    hub, ws, t = V3((0, 1.7, 0)), [V3((x, -2.1, 0)) for x in (-4.7, 0, 4.7)], [mark(i) for i in (1, 2, 3)]
    unit(hub.x, hub.y, 0, 7.6, 2.2, 2.0, 1, T0, words=False)
    for i in range(1, len(IT) + 1):  # the front says which phase it is
        face(0, hub.y - 1.1, 0.12, 7.36, 1.76, i, None if i == 1 else mark(i), 0.9, 0.56, mark(i + 1) if i < len(IT) else None, False)
    seen(0, 1.7, 0, 7.6, 2.2, 3.1)
    for j, w in enumerate(ws):
        a, b = V3((hub.x + 2.2 * (j - 1), hub.y - 1.1, 0.035)), V3((w.x, w.y + 1.1, 0.035))
        pts = [V3((a.x + (b.x - a.x) * smooth(s / 60), a.y + (b.y - a.y) * s / 60, 0.035)) for s in range(61)]
        tan = [(pts[min(60, s + 1)] - pts[max(0, s - 1)]).normalized() for s in range(61)]
        ribbon(pts, [Z1.cross(v) for v in tan], [Z1] * 61, 1.25, 0.06, track)
        led = lit(f"led{j}", [(T0 - 0.1, "#3a3c42"), (t[1], "#3a3c42"), (t[1] + 0.4, accent(j + 1))])
        ribbon([p + V3((0, 0, 0.036)) for p in pts], [Z1.cross(v) for v in tan], [Z1] * 61, 0.09, 0.012, led)
        unit(w.x, w.y, 0, 4.1, 2.2, 1.1, j + 1, t[1] + 0.9, words=False)
        for k, (col, glow, late) in enumerate((("#8e929b", 0.12, T0), ("#ffffff", 0.95, t[1] + 0.9))):
            show(label(SC.get("worker", "Worker") + f" {j + 1}", 0.62, col, (w.x, w.y - 1.135 - 0.001 * k, 0.65), up=True, fit=3.5, glow=glow), late)
        seen(w.x, w.y, 0, 4.1, 2.2, 1.7)
        home, apart, desk = V3((hub.x, hub.y, 2.14)), V3((hub.x + 2.45 * (j - 1), hub.y, 2.14)), w + V3((0, 0, 1.24))
        part = sheet([j])

        def go(f, o0=home, o1=apart, o2=desk, j=j):
            a, b, c = smooth(span(f, t[0], t[0] + 0.6)), smooth(span(f, t[1], t[1] + 1.0)), smooth(span(f, t[2], t[2] + 1.0))
            p = o0.lerp(o1, a).lerp(o2, b).lerp(o0, c)
            return (p.x, p.y, p.z + 0.9 * math.sin(math.pi * b) * (1 - c) + 0.9 * math.sin(math.pi * c) + 0.01 * j), (0, 0, math.pi / 2)

        anim(part, go)
        show(part, t[0])
        gone(part, t[2] + 0.98)
    for a, b in ((T0, t[0]), (t[2] + 0.98, None)):  # the whole page, before and after
        whole = sheet([0, 1, 2])
        anim(whole, lambda f: ((hub.x, hub.y, 2.14 + 0.25 * math.sin(math.pi * span(f, t[2] + 0.98, t[2] + 1.5))), (0, 0, math.pi / 2)))
        show(whole, a)
        gone(whole, b)
    return -13, 9, 29, WIDE


def k_loop():
    """something goes round between the stations and gets better with every round"""
    n, r = len(IT), 3.0
    ang = {2: (180, 0), 3: (205, -25, 90), 4: (215, -35, 35, 145)}[n]
    ring = [V3((r * math.cos(a), r * math.sin(a), 0.05)) for a in (2 * math.pi * k / 120 for k in range(121))]
    out = [V3((math.cos(a), math.sin(a), 0)) for a in (2 * math.pi * k / 120 for k in range(121))]
    ribbon(ring, out, [Z1] * 121, 1.5, 0.1, mat("track", "#2b2d32", rough=0.42, metal=0.7))
    t1, t2 = mark(1), mark(2)
    a0 = math.radians(ang[0])
    step = (math.radians(ang[1]) - a0) % (2 * math.pi)
    lap, begin = 2.3, t2 + 0.5

    def angle(f):
        """clockwise seen from the camera side: along the front from the first to the second station"""
        s = step * smooth(span(f, t1 + 0.7, t2))
        run = max(0.0, f / FPS - begin)
        ease = min(1, run / 0.8)
        return a0 + s + 2 * math.pi / lap * (run - 0.8 + 0.4 * ease if run > 0.8 else run * ease / 2)

    beads = 90
    bead = lit("bead", [(T0 - 0.1, P["accent"])], 2.4)
    for k in range(beads):
        a = a0 + 2 * math.pi * k / beads
        f = next((f for f in range(round(T0 * FPS), F1 + 1) if angle(f) >= a), None)
        if f:
            o = cyl(0.05, 0.03, bead, (r * math.cos(a), r * math.sin(a), 0.115), v=16)
            show(o, f / FPS)
    for i, g in enumerate(ang, 1):
        a, t = math.radians(g), mark(i)
        x, y = (r + 2.8) * math.cos(a), (r + 1.4) * math.sin(a)
        unit(x, y, 0, 3.9, 1.2, 2.0, i, t)
        seen(x, y, 0, 3.9, 1.2, 2.0, i)
    seen(0, 0, 0, 2 * r + 1.4, 2 * r + 1.4, 1.2)
    rounds = [begin + lap * k for k in range(9) if begin + lap * k < END]
    stones = 4
    for q in range(stones):  # the stone: rough at first, smooth and coloured at the end
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=5, radius=0.66)
        o = bpy.context.object
        rnd, rough = random.Random(4), (0.34, 0.2, 0.09, 0.0)[q]
        cuts = [(V3((rnd.gauss(0, 1), rnd.gauss(0, 1), rnd.gauss(0, 1))).normalized(), 0.66 * (1 - rough * rnd.uniform(0.35, 1))) for _ in range(26)]
        for v in o.data.vertices:
            for d, h in cuts:
                over = v.co.dot(d) - h
                if rough and over > 0:
                    v.co -= d * over
        for p in o.data.polygons:
            p.use_smooth = q == stones - 1
        o.data.materials.append(clay(f"stone{q}", ("#8d887d", "#b5afa3", "#ddd8cc", P["accent"])[q], (0.85, 0.6, 0.45, 0.22)[q]))
        s = grp(o)
        anim(s, lambda f: ((r * math.cos(angle(f)), r * math.sin(angle(f)), 0.72), (0, 0, 3 * angle(f))))
        when = [T0, t2, *rounds[1:]]
        start = when[q] if q < len(when) else END + 1
        stop = when[q + 1] if q + 1 < min(stones, len(when)) else END + 1
        if start < END:
            show(s, start)
            for z in s.children_recursive:
                z.hide_render = True
                z.keyframe_insert("hide_render", frame=round(stop * FPS))
    return -10, 10, 30, WIDE


def k_road():
    """a road with a sign for every stage; the camera travels from sign to sign"""
    n, gap = len(IT), 8.0
    pts = [V3((1.9 * math.sin(y / 5.0), y, 0.03)) for y in [-9 + (gap * n + 26) * j / 160 for j in range(161)]]
    tan = [(pts[min(160, j + 1)] - pts[max(0, j - 1)]).normalized() for j in range(161)]
    side = [v.cross(Z1) for v in tan]
    ribbon(pts, side, [Z1] * 161, 2.7, 0.06, mat("road", "#2b2d32", rough=0.75))
    white = clay("dash", "#f1eee7", 0.6)
    for j in range(2, 160, 4):
        d = box(0.13, 0.62, 0.02, white, (pts[j].x, pts[j].y, 0.06), 0.01)
        d.rotation_euler[2] = math.atan2(tan[j].y, tan[j].x) - math.pi / 2
    for i in range(1, n + 1):
        y, s, c, t = gap * (i - 1), (-1, 1)[i % 2], accent(i) if P["many"] else P["accent"], mark(i)
        x = 1.9 * math.sin(y / 5.0) + s * 3.6
        m = clay(f"sg{i}", P["rest"], 0.42)
        fade(m, [(T0 - 0.1, P["rest"]), (t - 0.05, P["rest"]), (t + 0.3, c)])
        for q in (-1.2, 1.2):
            cyl(0.07, 1.5, m3(STEEL), (x + q, y, 0.75), v=24)
        box(4.0, 0.22, 2.1, m, (x, y, 1.1), 0.05)
        two = bool(IT[i - 1].get("sub"))
        for col, late, dy in ((P["ink"], T0, 0.113), ("#ffffff", t + 0.12, 0.115)):
            for text, h, dz in ((IT[i - 1]["title"], 0.74, 0.3 if two else 0), (IT[i - 1].get("sub"), 0.5, -0.36)):
                show(label(text, h, col, (x, y - dy, 2.15 + dz), up=True, fit=3.6), late)
        seen(x - s * 1.6, y, 0, 7.4, 1.0, 3.3, i)
    return -4, 4, 13, WIDE


MORE = {"screen": k_screen, "line": k_line, "gate": k_gate, "balance": k_balance, "team": k_team, "loop": k_loop, "road": k_road}
TRAVEL = {"road"}  # the camera moves from item to item instead of a cut
