"""The first 13 kinds of picture. Each returns its view: (turn at the start, turn at the end, height angle, free part of the picture)."""

import math

import bpy
from kit import cyl, grp, link, mat, rbox, ribbon, screen
from mathutils import Vector as V3
from objects import page_tile, wire
from stage import AT, F0, F1, FLOOR_INK, FPS, IT, JOB, LABELS, P, RIGHT, ROOM, SC, T0, WIDE, Y1, Z1, accent, anim, box, clay, drop, fade, label, lit, mark, out3, seen, sheet, show, smooth, span, thing, unit


def k_flow():
    """a message goes through the machine that decides, and a page comes out at the place that takes it"""
    n = len(IT)
    ys = [(n - 1) * 1.45 - 2.9 * i for i in range(n)]
    track = mat("track", "#2b2d32", rough=0.42, metal=0.7)
    ribbon([V3((-5.2 + i * 0.1, 0, 0.035)) for i in range(53)], [Y1] * 53, [Z1] * 53, 1.5, 0.06, track)
    unit(0, 0, 0, 3.0, 2.0, 1.45, 1, T0, words=False)
    label(SC["hub"], 0.72, "#ffffff", (0, -1.036, 0.82), up=True, fit=2.6, glow=0.95)
    label(SC["from"], 0.74, FLOOR_INK, (-3.9, -1.25, 0.004), fit=3.2)
    seen(-4.8, 0, 0, 0.8, 1.4, 0.8)
    seen(0, 0, 0, 3.0, 2.0, 1.6)
    for i, y in enumerate(ys, 1):
        c, t = accent(i), mark(i)
        pts = [V3((0.5 + 4.6 * j / 90, y * smooth((4.6 * j / 90 - 0.5) / 2.8), 0.035)) for j in range(91)]
        tan = [(pts[min(90, j + 1)] - pts[max(0, j - 1)]).normalized() for j in range(91)]
        side = [Z1.cross(v) for v in tan]
        ribbon(pts, side, [Z1] * 91, 1.5, 0.06, track)
        led = lit(f"led{i}", [(T0 - 0.1, "#3a3c42"), (t + 0.05, "#3a3c42"), (t + 0.4, c)])
        ribbon([p + V3((0, 0, 0.034 + 0.002 * i)) for p in pts], side, [Z1] * 91, 0.09, 0.012, led)
        box(1.9, 1.7, 0.1, track, (5.9, y, 0), 0.05)
        unit(9.05, y + 0.25, 0, 4.2, 0.45, 1.6, i, t + 0.7)
        seen(8.0, y, 0, 6.3, 1.7, 1.7, i)
        page = sheet([i - 1])
        page.scale = (0.62, 0.62, 0.62)
        start = T0 + 0.1 if i == 1 else mark(i - 1) + 0.9

        def go(f, t=t, start=start, pts=pts):
            u = span(f, start, t)
            if u < 1:
                return (-4.7 * (1 - smooth(u)), 0, 0.12), (0, 0, math.pi / 2)
            s = out3(span(f, t + 0.25, t + 1.35)) * 0.985
            q = pts[min(90, int(s * 90))].lerp(pts[min(90, int(s * 90) + 1)], s * 90 % 1)
            return (q.x + 0.85 * smooth((s - 0.8) / 0.18), q.y, 0.12 + 0.05 * smooth((s - 0.8) / 0.18)), (0, 0, math.pi / 2)

        anim(page, go)
        show(page, start)
    return -13, -5, 36, WIDE


def k_versus():
    """two displays side by side; the one that the voice prefers has the light in the accent colour"""
    h = 1.75 + 0.68 * max(1, *(len(x.get("points") or []) for x in IT))
    alu, glass = mat("alu", "#c4c7cd", rough=0.36, metal=0.9), mat("glass", "#0d0f13", rough=0.16, coat=0.6)
    for i, x in enumerate(IT, 1):
        cx, t, good = (-3.35, 3.35)[i - 1], mark(i), bool(x.get("good"))
        box(2.4, 1.3, 0.1, alu, (cx, 0.35, 0), 0.04)
        box(0.5, 0.14, 1.0, alu, (cx, 0.4, 0), 0.04)
        box(6.0, 0.2, h, alu, (cx, 0, 0.55), 0.09)
        box(5.8, 0.05, h - 0.2, glass, (cx, -0.1, 0.65), 0.07)
        c = P["accent"] if good else "#c9ccd3"
        box(5.2, 0.03, 0.06, lit(f"side{i}", [(T0 - 0.1, "#33363c"), (t, "#33363c"), (t + 0.25, c)], 3.2 if good else 1.0), (cx, -0.13, 0.85), 0.01)
        seen(cx, 0, 0, 6.0, 1.2, h + 0.6, i)
        for col, glow, late, dy in (("#8e929b", 0.12, T0, 0), ("#ffffff", 0.95, t, 0.001)):
            show(label(x["title"], 0.74, col, (cx - 2.6, -0.134 - dy, 0.55 + h - 0.66), up=True, align=-1, fit=5.2, glow=glow), late)
        for j, p in enumerate((x.get("points") or [])[:3]):
            z, late = 0.55 + h - 1.5 - 0.66 * j, t + 0.5 + 0.5 * j
            show(label(p, 0.52, "#e4e6ea", (cx - 2.05, -0.134, z), up=True, align=-1, fit=4.7, glow=0.7), late)
            sign = [(-0.13, 0, 0.0), (-0.03, 0, -0.11), (0.16, 0, 0.13)] if good else [(-0.12, 0, 0), (0.12, 0, 0)]
            s = wire(sign, 0.032, lit(f"sign{i}{j}", [(T0 - 0.1, c)], 2.4), smooth=False)
            s.location = (cx - 2.4, -0.15, z)
            show(s, late)
    return -10, 7, 12, WIDE


def k_cards():
    n = len(IT)
    for i, x in enumerate(IT, 1):
        cx, t, c = (i - (n + 1) / 2) * 4.0, mark(i), accent(i) if P["many"] else P["accent"]
        m = clay(f"pl{i}", P["rest"], 0.5)
        box(3.7, 2.4, 1.3, m, (cx, 0, 0), 0.05)
        big = 2.5 if x["icon"] in JOB.get("real", {}) else 1.8
        seen(cx, 0, 0, 3.7, 2.4, 1.3 + big * 0.72, i)
        ic, z = thing(x["icon"], big, c)
        drop(ic, (cx, 0.1, 1.3 + z), t, spin=(0, 0, 0.9), rot=(0, 0, 0.12))
        edge = lit(f"edge{i}", [(T0 - 0.1, P["mid"]), (t, P["mid"]), (t + 0.3, c)], 1.6)
        box(3.3, 0.03, 0.05, edge, (cx, -1.212, 0.08), 0.01)
        z = 0.92 if x.get("sub") else 0.7
        show(label(x["title"], 0.6, "#a5a198", (cx, -1.205, z), up=True, fit=3.4), T0)
        show(label(x["title"], 0.6, P["ink"], (cx, -1.207, z), up=True, fit=3.4), t)
        if x.get("sub"):
            show(label(x["sub"], 0.46, P["soft"], (cx, -1.206, 0.44), up=True, fit=3.4), t + 0.35)
    return -12, 8, 20, WIDE


def k_share():
    """a hundred beads, and the part of the whole takes the colour one by one"""
    v = round(float(SC["value"]))
    rest = clay("bead", "#e9e5dc", 0.28)
    for r in range(10):
        for c in range(10):
            i = r * 10 + c
            m, t = rest, mark(1) + 1.6 * i / max(1, v)
            if i < v:
                m = clay(f"c{i}", "#e9e5dc", 0.28)
                fade(m, [(T0 - 0.1, "#e9e5dc"), (t, "#e9e5dc"), (t + 0.24, P["accent"])])
            bpy.ops.mesh.primitive_uv_sphere_add(segments=40, ring_count=20, radius=0.27)
            o = bpy.context.object
            o.data.materials.append(m)
            for p in o.data.polygons:
                p.use_smooth = True
            x, y = (c - 4.5) * 0.62, (r - 4.5) * 0.62
            if i < v:
                anim(o, lambda f, x=x, y=y, t=t: ((x, y, 0.45 + 0.34 * math.sin(math.pi * span(f, t, t + 0.4))), (0, 0, 0)))
            else:
                o.location = (x, y, 0.45)
    box(6.7, 6.7, 0.26, mat("tray", "#2b2d32", rough=0.45, metal=0.6), (0, 0, 0), 0.06)
    seen(0, 0, 0, 6.7, 6.7, 0.7)
    return -24, -14, 36, RIGHT


def k_bars():
    top = max(float(x["value"]) for x in IT)
    n = len(IT)
    for i, x in enumerate(IT, 1):
        cx, t = (i - (n + 1) / 2) * 2.7, mark(i)
        h1 = max(0.12, 4.2 * float(x["value"]) / top)
        hot = bool(x.get("hot"))
        box(2.5, 1.9, 0.75, clay(f"foot{i}", P["rest"], 0.5), (cx, 0, 0), 0.08)
        o = rbox(1.7, 1.5, 1.0, 0.07, clay(f"bar{i}", P["accent"] if hot else P["mid"], 0.45), 8)
        anim(o, lambda f, cx=cx, t=t, h1=h1: ((cx, 0, 0.75 + max(0.02, h1 * smooth(span(f, t - 0.1, t + 1.0))) / 2), (0, 0, 0), (1, 1, max(0.02, h1 * smooth(span(f, t - 0.1, t + 1.0))))), scale=True)
        seen(cx, 0, 0, 2.5, 1.9, h1 + 1.65)
        lab = label(str(x.get("text") or x["value"]), 0.86, P["accent"] if hot else P["ink"], (cx, 0, 0), up=True, fit=2.4)
        anim(lab, lambda f, cx=cx, t=t, h1=h1: ((cx, -0.2, h1 * smooth(span(f, t - 0.1, t + 1.0)) + 1.25), (math.pi / 2, 0, 0)))
        show(lab, t + 0.1)
        show(label(x["label"], 0.58, P["ink"], (cx, -0.955, 0.4), up=True, fit=2.3), t)
    return -16, -6, 15, RIGHT


def k_number():
    """the amount as solid digits that rise from the ground"""
    t = mark(1)
    if not JOB.get("font"):  # a theme without a font file: the amount as print on a block
        r = LABELS[SC["value"]]["ratio"]
        w = min(6.6, 1.9 * r)
        o, wide, tall, deep = rbox(w + 0.9, 1.4, 3.1, 0.08, clay("block", P["rest"], 0.42), 8), w + 0.9, 3.1, 1.4
        q = label(SC["value"], w / r, P["ink"], (0, -0.703, 0), up=True)
        q.parent = o
    else:
        cu = bpy.data.curves.new("digits", "FONT")
        cu.body, cu.font, cu.align_x = SC["value"], bpy.data.fonts.load(JOB["font"]), "CENTER"
        cu.size, cu.extrude, cu.offset, cu.bevel_depth, cu.bevel_resolution = 4.0, 0.42, 0.05, 0.03, 3
        cu.materials.append(mat("digit", P["accent"] if ROOM != "colour" else "#f4f1ea", rough=0.3, coat=0.5))
        q = link(bpy.data.objects.new("digits", cu))
        bpy.context.view_layer.update()
        lo, hi = q.bound_box[0], q.bound_box[6]
        k = min(1.0, 7.2 / (hi[0] - lo[0]))
        q.scale, q.rotation_euler, q.location = (k, k, k), (math.pi / 2, 0, 0), (-(lo[0] + hi[0]) / 2 * k, 0, -(lo[1] + hi[1]) / 2 * k)
        o, wide, tall, deep = grp(q), (hi[0] - lo[0]) * k, (hi[1] - lo[1]) * k, 0.9
    anim(o, lambda f: ((0, 0, tall / 2 - (tall + 0.1) * (1 - smooth(span(f, t - 0.7, t + 0.3)))), (0, 0, 0)))
    seen(0, 0, 0, wide, deep, tall)
    return -26, -8, 9, RIGHT


def k_levels():
    """a stair: a sheet lands on the step that decides"""
    n = len(IT)
    sw, sh, line = 3.9, 0.95, clay("line1", P["accent"], 0.6)
    for i, x in enumerate(IT, 1):
        cx, h, t = (i - (n + 1) / 2) * sw, sh * i + 0.4, mark(i)
        m = clay(f"st{i}", P["rest"], 0.42)
        nxt = AT.get(i + 1)
        fade(m, [(T0 - 0.1, P["rest"]), (t - 0.05, P["rest"]), (t + 0.3, P["accent"])] + ([(nxt - 0.05, P["accent"]), (nxt + 0.3, P["rest"])] if nxt else []))
        box(sw - 0.05, 2.9, h, m, (cx, 0, 0), 0.07)
        seen(cx, 0, 0, sw, 2.9, h + 0.4, i)
        for col, a, b in ((P["ink"], T0, t + 0.12), ("#ffffff", t + 0.12, (nxt or 9e3) + 0.12), (P["ink"], (nxt or 9e3) + 0.12, 9e3)):
            if a >= b or a * FPS > F1:
                continue
            for text, hh, z in ((x["title"], 0.6, h - 0.42), (x.get("sub"), 0.46, h - 0.98)):
                q = label(text, hh, col, (cx, -1.454, z), up=True, fit=sw - 0.4)
                if q:
                    q.hide_render = True
                    q.keyframe_insert("hide_render", frame=F0 - 1)
                    q.hide_render = False
                    q.keyframe_insert("hide_render", frame=max(F0, round(a * FPS)))
                    q.hide_render = True
                    q.keyframe_insert("hide_render", frame=round(min(b, 9e2) * FPS))
        for j in range(max(1, 2 * (n - i) + 1)):
            drop(page_tile(line), (cx + (-0.62, 0.62, -0.62, 0.62, 0)[j % 5], (-0.55, -0.5, 0.6, 0.65, 0)[j % 5], h + 0.03 + 0.055 * (j // 4)), t + 0.25 + 0.16 * j, rot=(0, 0, 0.08 * ((j * 7) % 5 - 2)))
    return -14, 4, 24, WIDE


def k_steps():
    """a checklist on a clipboard: the voice names a line, the line lights up and gets its check mark"""
    n = len(IT)
    w, h, rh = 6.4, 7.2, 5.7 / max(3, n)
    paper = clay("paper", "#fbf9f3", 0.8)
    parts = [rbox(w, 0.16, h, 0.12, mat("wood", "#7a4a2b", rough=0.55, coat=0.2), 8), rbox(w - 0.5, 0.05, h - 0.75, 0.03, paper, 4), rbox(2.0, 0.34, 0.5, 0.08, mat("steel", "#b4b7bd", rough=0.28, metal=1.0), 6), cyl(0.22, 1.5, mat("steel2", "#d0d3d8", rough=0.2, metal=1.0), (0, 0, 0), (0, math.pi / 2, 0))]
    for o, at in zip(parts, ((0, 0, h / 2), (0, -0.1, h / 2 - 0.15), (0, -0.18, h - 0.2), (0, -0.36, h - 0.03))):
        o.location = at
    top = h - 0.75 - max(0, (5.7 - rh * n) / 2)
    lean = 0.2
    for i, x in enumerate(IT, 1):
        z, t, nxt = top - rh * (i - 0.5), mark(i), mark(i + 1) if i < n else None
        bar = clay(f"row{i}", "#fbf9f3", 0.8)
        fade(bar, [(T0 - 0.1, "#fbf9f3"), (t - 0.05, "#fbf9f3"), (t + 0.3, "#cfdcf2" if P["accent"] == "#1f5fbf" else "#e9e2d6")] + ([(nxt, "#cfdcf2" if P["accent"] == "#1f5fbf" else "#e9e2d6"), (nxt + 0.3, "#fbf9f3")] if nxt else []))
        b = rbox(w - 0.8, 0.02, rh - 0.12, 0.02, bar, 3)
        b.location = (0, -0.13, z)
        parts.append(b)
        for q, (dx, dz, a, c) in enumerate(((0, 0.33, 0.7, 0.05), (0, -0.33, 0.7, 0.05), (-0.33, 0, 0.05, 0.7), (0.33, 0, 0.05, 0.7))):
            e = rbox(a, 0.03, c, 0.01, clay("ink", P["ink"], 0.7), 2)
            e.location = (-2.35 + dx, -0.145, z + dz)
            parts.append(e)
        tick = wire([(-0.24, 0, 0.02), (-0.06, 0, -0.2), (0.34, 0, 0.36)], 0.06, clay("tick", P["accent"], 0.35), smooth=False)
        tick.location = (-2.35, -0.2, z)
        show(tick, t + 0.25)
        parts.append(tick)
        two = bool(x.get("sub"))
        for text, size, dz, col in ((x["title"], 0.7, 0.24 if two else 0, P["ink"]), (x.get("sub"), 0.5, -0.36, P["soft"])):
            o = label(text, min(size, rh * 0.5), col, (-1.65, -0.146, z + dz * min(1, rh / 1.4)), up=True, align=-1, fit=4.3)
            if o:
                parts.append(o)
        c, s = math.cos(lean), math.sin(lean)
        seen(0, z * s, z * c - rh * 0.62, w, 1.2, rh * 1.24, i)
    board = grp(*parts)
    board.rotation_euler = (-lean, 0, 0)
    board.location = (0, 0, 0.02)
    leg = box(0.5, 0.1, h * 0.8, bpy.data.materials["wood"], (0, h * 0.42, 0), 0.03)  # the stand behind it
    leg.rotation_euler = (0.42, 0, 0)
    leg.location = (0, h * 0.8 * math.sin(lean) + 1.1, h * 0.36)
    seen(0, 0.7, 0, w, 1.6, h)
    return -20, 4, 10, RIGHT


def k_days():
    """a time rail: a light rolls from moment to moment, and the display there comes on"""
    n, gap = len(IT), 4.3
    half = gap * n / 2 + 0.4
    alu, ink = mat("rail", "#c4c7cd", rough=0.32, metal=0.9), clay("tickm", "#3a3d44", 0.6)
    box(2 * half, 0.7, 0.16, alu, (0, -1.5, 0), 0.05)
    for j in range(int(2 * half / (gap / 10)) + 1):
        long = j % 5 == 0
        box(0.035, 0.42 if long else 0.24, 0.012, ink, (-half + gap / 10 * j, -1.62 if long else -1.7, 0.16), 0.004)
    xs = [(i - (n - 1) / 2) * gap for i in range(n)]
    for i, x in enumerate(xs, 1):
        t = mark(i)
        box(1.6, 1.1, 0.1, alu, (x, 0.2, 0), 0.04)
        box(0.3, 0.12, 0.7, alu, (x, 0.25, 0), 0.03)
        unit(x, 0, 0.55, 3.9, 0.4, 2.3, i, t)
        seen(x, -0.6, 0, 3.9, 2.4, 2.9, i)
        a = -half + 0.2 if i == 1 else xs[i - 2]
        box(x - a, 0.09, 0.02, lit(f"way{i}", [(T0 - 0.1, "#6b6e76"), (t - 0.3, "#6b6e76"), (t, P["accent"])], 1.8), ((a + x) / 2, -1.36, 0.16), 0.005)
    ball = cyl(0.34, 0.2, mat("puck", P["accent"], rough=0.25, coat=0.6), (0, 0, 0), v=96)

    def roll(f):
        p = -half + 0.5
        for i, x in enumerate(xs, 1):
            p += (x - p) * smooth(span(f, mark(i) - 0.75, mark(i)))
        return (p, -1.36, 0.28), (0, 0, 0)

    anim(ball, roll)
    return -14, 6, 17, WIDE


def k_hero():
    """title, last words, quote: one object on a round plate; the words are the title"""
    cyl(1.95, 0.22, clay("plate", P["rest"], 0.5), (0, 0, 0.11), v=160)
    ic, z = thing(SC["icon"], 3.7, P["accent"])
    anim(ic, lambda f: ((0, 0, 0.22 + z + 0.9 * (1 - out3(span(f, T0, T0 + 0.9)))), (0, 0, -0.55 + 0.85 * smooth(span(f, T0, F1 / FPS)))))
    seen(0, 0, 0, 3.9, 3.9, 3.9)
    return -20, 0, 16, RIGHT


def k_figure():
    img = bpy.data.images.load(SC["file"])
    w = 7.4
    h = w * img.size[1] / img.size[0]
    if h > 4.6:
        w, h = w * 4.6 / h, 4.6
    b = rbox(w + 0.34, 0.16, h + 0.84, 0.07, mat("frame", "#1c1d21", rough=0.35, coat=0.4), 7)  # its lower edge carries the credit
    b.location = (0, 0.1, h / 2 + 0.42)
    s = screen(SC["file"], w, h, 0.95, 0.35)
    s.location, s.rotation_euler = (0, 0.015, h / 2 + 0.67), (math.pi / 2, 0, 0)
    label(SC["credit"], 0.34, "#e6e3dc", (0, 0.016, 0.34), up=True, fit=7, glow=0.6)
    seen(0, 0.1, 0, w + 0.34, 0.2, h + 0.9)
    return -10, 5, 9, WIDE


KINDS = {"flow": k_flow, "versus": k_versus, "cards": k_cards, "share": k_share, "bars": k_bars, "number": k_number, "levels": k_levels, "days": k_days, "steps": k_steps, "title": k_hero, "words": k_hero, "quote": k_hero, "figure": k_figure}
