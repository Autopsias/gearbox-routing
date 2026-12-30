"""Real objects for the studio scenes: model(name, size, accent) returns a group that stands on z = 0, faces the camera (-y), and is
at most `size` wide and high. A name that is not here is drawn as a bent tube from its icon lines (scenes.py). No people: see DESIGN.md."""

import math

import bpy
from kit import cyl, grp, lathe, link, mat, prism, rbox
from mathutils import Vector

WHITE, DARK, STEEL, GOLD = "#fffdf8", "#29292c", "#aeb1b8", "#d8a94a"
UP = (math.pi / 2, 0, 0)  # turns a flat part so that its top looks at the camera


def paint(col, rough=0.38):
    return mat("p" + col, col, rough=rough, coat=0.4)


def metal(col=STEEL, rough=0.26):
    return mat("m" + col, col, rough=rough, metal=1.0)


def box(w, d, h, x, y, z, m, r=0.05):
    """rounded box; z is the height of its foot"""
    o = rbox(w, d, h, min(r, w / 3, d / 3, h / 3), m, 5)
    o.location = (x, y, z + h / 2)
    return o


def wire(pts, r, m, closed=False, smooth=True):
    cu = bpy.data.curves.new("wire", "CURVE")
    cu.dimensions, cu.bevel_depth, cu.bevel_resolution, cu.use_fill_caps, cu.resolution_u = "3D", r, 6, True, 24
    sp = cu.splines.new("BEZIER")
    sp.bezier_points.add(len(pts) - 1)
    for q, p in zip(sp.bezier_points, pts):
        q.co, q.handle_left_type, q.handle_right_type = p, *(("AUTO",) * 2 if smooth else ("VECTOR",) * 2)
    sp.use_cyclic_u = closed
    cu.materials.append(m)
    return link(bpy.data.objects.new("wire", cu))


def ring(r, t, m, x=0, y=0, z=0):
    return wire([(x + r * math.cos(a), y, z + r * math.sin(a)) for a in (math.pi * i / 4 for i in range(8))], t, m, True)


def curve(raw, n=9):
    """a soft line through the points"""
    out = []
    for i in range(len(raw) - 1):
        a, b, c, d = (Vector((*raw[max(0, min(len(raw) - 1, i + q))], 0)) for q in (-1, 0, 1, 2))
        for t in (k / n for k in range(n)):
            p = 0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t + (3 * b - a - 3 * c + d) * t**3)
            out.append((p.x, p.y))
    return [*out, raw[-1]]


def car(c):
    """white like an architect's model: a car in the accent colour looks like a toy"""
    glass, tyre, rim, parts = mat("glass", "#232226", rough=0.12, coat=0.8), paint(DARK, 0.7), metal("#d9d6cf", 0.4), []
    body = [(-1.12, 0.2), *curve([(-1.14, 0.3), (-1.13, 0.5), (-1.02, 0.625), (-0.55, 0.665), (0.1, 0.655), (0.62, 0.6), (0.98, 0.49), (1.13, 0.34), (1.13, 0.24)]), (1.1, 0.2)]
    cabin = curve([(-0.98, 0.6), (-0.62, 0.8), (-0.2, 0.885), (0.16, 0.865), (0.5, 0.74), (0.8, 0.56)])
    for pts, wide, m, bev, taper in ((body, 0.92, paint(WHITE, 0.3), 0.045, 0.1), (cabin, 0.84, glass, 0.03, 0.34)):
        o = prism(pts, wide, m, bev)
        lo, hi = min(p[1] for p in pts), max(p[1] for p in pts)
        for v in o.data.vertices:  # narrower at the top and at both ends
            v.co.z *= (1 - taper * ((v.co.y - lo) / (hi - lo)) ** 1.5) * (1 - 0.16 * (abs(v.co.x) / 1.14) ** 5)
        o.rotation_euler = UP
        parts.append(o)
    for x in (-0.7, 0.72):
        for y in (-0.4, 0.4):
            parts += [cyl(0.205, 0.12, tyre, (x, y, 0.205), UP), cyl(0.14, 0.13, rim, (x, y, 0.205), UP)]
    return parts


def charger(c):
    w, d = paint(WHITE, 0.3), paint(DARK, 0.3)
    parts = [box(0.9, 0.6, 0.06, 0, 0, 0, d), box(0.74, 0.42, 2.1, 0, 0, 0, w), box(0.6, 0.02, 1.72, 0, -0.212, 0.24, d), box(0.76, 0.44, 0.1, 0, 0, 2.07, paint(c)), box(0.44, 0.012, 0.3, 0, -0.226, 1.47, mat("on" + c, "#000000", emit=1.25, emit_col=c))]
    return [*parts, wire([(0.38, -0.05, 1.35), (0.68, -0.18, 0.62), (0.44, -0.3, 0.34), (0.36, -0.27, 1.02)], 0.034, d), cyl(0.062, 0.26, d, (0.36, -0.27, 1.1))]


def plug(c):
    d, m = paint(DARK, 0.42), metal("#d8d2c4", 0.18)
    parts = [cyl(0.62, 0.62, d, (0, 0, 1.75)), cyl(0.665, 0.07, paint(c), (0, 0, 1.45)), cyl(0.55, 0.9, d, (0, 0, 0.95)), cyl(0.4, 0.6, d, (0, 0, 0.3))]
    parts += [cyl(0.42, 0.03, paint("#5a5a5e"), (0, 0, z)) for z in (0.12, 0.24, 0.36, 0.48)]
    return parts + [cyl(0.075, 0.26, m, (0.34 * math.cos(a), 0.34 * math.sin(a), 2.15)) for a in (math.pi * i / 3 for i in range(6))]


def cup(c):
    d = paint(DARK, 0.35)
    return [
        lathe([(0, 0), (0.25, 0), (0.345, 0.8), (0.36, 0.82), (0.345, 0.84), (0, 0.84)], paint(WHITE, 0.7)),
        lathe([(0.281, 0.22), (0.291, 0.22), (0.343, 0.62), (0.333, 0.62)], paint(c, 0.65)),
        lathe([(0, 0.9), (0.29, 0.9), (0.31, 0.955), (0.33, 0.95), (0.345, 0.88), (0.375, 0.87), (0.375, 0.82), (0.35, 0.82)], d),
    ]


def shop(c):
    w, lit = paint(WHITE, 0.45), mat("window", "#000000", emit=1.0, emit_col="#ffd9a0")
    parts = [box(3.1, 1.6, 1.45, 0, 0, 0, w), box(3.26, 1.76, 0.12, 0, 0, 1.45, w), box(3.29, 1.79, 0.07, 0, 0, 1.39, paint(c)), box(1.75, 0.03, 0.92, -0.45, -0.805, 0.2, lit), box(0.62, 0.03, 1.02, 0.97, -0.805, 0.03, lit)]
    return parts + [box(0.035, 0.05, 0.92, x, -0.815, 0.2, w) for x in (-1.0, -0.45, 0.1)]


def coin(c):
    m, inner, parts = metal(GOLD, 0.3), metal(GOLD, 0.42), []
    for i in range(5):
        x, y = 0.05 * math.sin(i * 2.1), 0.05 * math.cos(i * 1.7)
        parts += [cyl(0.62, 0.17, m, (x, y, 0.09 + 0.178 * i)), cyl(0.5, 0.176, inner, (x, y, 0.09 + 0.178 * i))]
    return parts


def sheet(c, x=0, y=0, turn=0.0):
    g = grp(rbox(1.5, 2.0, 0.05, 0.06, paint(WHITE, 0.6), 4))
    for i, (w, m) in enumerate(((0.7, paint(c)), (1.1, paint("#b9b4a7", 0.6)), (1.0, paint("#b9b4a7", 0.6)), (1.1, paint("#b9b4a7", 0.6)), (0.6, paint("#b9b4a7", 0.6)))):
        q = rbox(w, 0.12, 0.012, 0.02, m, 2)
        q.location, q.parent = ((w - 1.1) / 2, 0.62 - 0.3 * i, 0.028), g
    g.location, g.rotation_euler = (x, y, 1.0), (math.pi / 2 - 0.1, 0, turn)
    return g


def page(c):
    return [sheet(c, -0.12, 0, 0.08), sheet(c, 0.2, 0.3, -0.05)]


def gear(c):
    parts = []
    for r, x, z, m, turn in ((0.8, -0.25, 0.8, paint(c), 0.0), (0.5, 0.93, 1.28, metal(), 0.22)):
        n = 12 if r > 0.6 else 8
        pts = [(r * q * math.cos(t), r * q * math.sin(t)) for i in range(n) for a, q in ((-0.26, 0.82), (-0.16, 1), (0.16, 1), (0.26, 0.82)) for t in (2 * math.pi * (i + a) / n + turn,)]
        o = prism(pts, 0.3, m, 0.02)
        o.location, o.rotation_euler = (x, 0, z), UP
        parts += [o, cyl(r * 0.5, 0.38, m, (x, 0, z), UP), cyl(r * 0.24, 0.4, paint(DARK), (x, 0, z), UP)]
    return parts


def chip(c):
    g, gold, w = grp(rbox(1.6, 1.6, 0.2, 0.08, paint(DARK), 5), rbox(0.95, 0.95, 0.27, 0.06, paint(c), 5)), metal("#c9a24a"), 1.6
    for i in range(8):
        t = (i - 3.5) * w * 0.86 / 7
        for x, y, a, b in ((t, 0.86, 0.09, 0.18), (t, -0.86, 0.09, 0.18), (0.86, t, 0.18, 0.09), (-0.86, t, 0.18, 0.09)):
            q = rbox(a, b, 0.05, 0.015, gold, 2)
            q.location, q.parent = (x, y, -0.04), g
    g.location, g.rotation_euler = (0, 0, 0.95), (math.pi / 2 - 0.12, 0, 0)
    return [g]


def tool(c):
    pts = [(-0.62, 0.09), (0.28, 0.1), (0.4, 0.24), (0.62, 0.27), (0.66, 0.2), (0.5, 0.11), (0.47, 0), (0.5, -0.11), (0.66, -0.2), (0.62, -0.27), (0.4, -0.24), (0.28, -0.1), (-0.62, -0.09), (-0.7, 0)]
    o, grip = prism(pts, 0.13, metal(), 0.02), prism([(-0.7, 0), (-0.63, 0.115), (-0.1, 0.12), (-0.1, -0.12), (-0.63, -0.115)], 0.17, paint(c), 0.02)
    for q in (o, grip):
        q.location, q.rotation_euler = (0, 0, 0.56), (math.pi / 2, -math.radians(58), 0)
    return [o, grip]


def clock(c):
    d, z = paint(DARK), 1.0
    parts = [cyl(0.92, 0.2, paint(WHITE, 0.5), (0, 0, z), UP), ring(0.93, 0.085, paint(c), 0, -0.02, z)]
    for i in range(12):
        a, big = math.pi * i / 6, i % 3 == 0
        q = rbox(0.05 if big else 0.03, 0.16 if big else 0.09, 0.02, 0.008, d, 2)
        q.location, q.rotation_euler = (0.74 * math.sin(a), -0.105, z + 0.74 * math.cos(a)), (math.pi / 2, a, 0)
        parts.append(q)
    for a, n, y in ((math.radians(-55), 0.46, -0.125), (math.radians(60), 0.66, -0.145)):
        q = rbox(0.075, n, 0.025, 0.02, d, 3)
        q.location, q.rotation_euler = (n / 2 * math.sin(a), y, z + n / 2 * math.cos(a)), (math.pi / 2, a, 0)
        parts.append(q)
    return [*parts, cyl(0.08, 0.08, paint(c), (0, -0.14, z), UP)]


def lock(c):
    d = paint(DARK)
    arch = [(-0.42, 0, 0.95), (-0.42, 0, 1.45), (-0.3, 0, 1.76), (0, 0, 1.9), (0.3, 0, 1.76), (0.42, 0, 1.45), (0.42, 0, 0.95)]
    return [wire(arch, 0.1, metal()), box(1.4, 0.55, 1.15, 0, 0, 0, paint(c), 0.16), cyl(0.13, 0.03, d, (0, -0.28, 0.66), UP), box(0.1, 0.03, 0.32, 0, -0.28, 0.34, d, 0.02)]


def chart(c):
    return [box(2.0, 0.8, 0.1, 0, 0, 0, paint(DARK)), *(box(0.44, 0.44, h, x, 0, 0.1, paint(k)) for x, h, k in ((-0.6, 0.6, WHITE), (0, 1.05, WHITE), (0.6, 1.65, c)))]


def laptop(c):
    m, lines = metal("#c9cbd0", 0.35), []
    lid = grp(rbox(2.1, 1.35, 0.06, 0.08, m, 5))
    for w, h, x, y, k in ((1.98, 1.23, 0, 0, "#17181b"), (0.8, 0.1, -0.45, 0.36, c), (1.5, 0.07, -0.1, 0.14, "#8f949c"), (1.3, 0.07, -0.2, -0.04, "#8f949c"), (1.5, 0.07, -0.1, -0.22, "#8f949c")):
        q = rbox(w, h, 0.012, 0.03, mat("scr" + k, "#000000", emit=0.9, emit_col=k), 3)
        q.location, q.parent = (x, y, 0.031 + 0.006 * (k != "#17181b")), lid
        lines.append(q)
    lid.location, lid.rotation_euler = (0, 0.78, 0.72), (math.radians(76), 0, 0)
    return [box(2.1, 1.4, 0.08, 0, 0, 0, m), box(1.8, 0.6, 0.012, 0, 0.18, 0.08, paint(DARK)), box(0.6, 0.35, 0.008, 0, -0.42, 0.08, paint("#9b9da3")), lid]


def battery(c):
    return [cyl(0.5, 1.7, paint(WHITE, 0.4), (0, 0, 0.85)), cyl(0.51, 0.75, paint(c, 0.4), (0, 0, 0.42)), cyl(0.19, 0.16, metal(), (0, 0, 1.77))]


def flag(c):
    o = prism([*curve([(0, 1.25), (0.45, 1.33), (0.9, 1.2), (1.35, 1.26)]), *curve([(1.35, 0.45), (0.9, 0.39), (0.45, 0.52), (0, 0.44)])], 0.05, paint(c, 0.6), 0.015)
    o.location, o.rotation_euler = (-0.6, 0, 0.65), UP
    return [cyl(0.055, 2.0, metal(), (-0.63, 0, 1.0)), cyl(0.09, 0.09, metal(GOLD), (-0.63, 0, 2.02)), cyl(0.36, 0.1, paint(DARK), (-0.63, 0, 0.05)), o]


def building(c):
    w, lit, d = paint(WHITE, 0.5), mat("window", "#000000", emit=1.0, emit_col="#ffd9a0"), paint("#4b4d53", 0.25)
    parts = [box(1.15, 0.9, 2.1, 0, 0, 0, w, 0.03), box(0.8, 0.8, 1.2, -0.92, 0.05, 0, w, 0.03), box(1.17, 0.92, 0.08, 0, 0, 2.07, w, 0.02), box(0.3, 0.03, 0.34, 0, -0.45, 0, paint(c), 0.01)]
    parts += [box(0.17, 0.03, 0.2, -0.36 + 0.24 * i, -0.45, 0.46 + 0.31 * j, d if (i * 3 + j) % 4 else lit, 0.01) for i in range(4) for j in range(5)]
    return parts + [box(0.16, 0.03, 0.2, -1.16 + 0.24 * i, -0.35, 0.26 + 0.31 * j, d if (i + j) % 4 else lit, 0.01) for i in range(2) for j in range(3)]


def world(c):
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.82, segments=96, ring_count=48, location=(0, 0, 1.12))
    ball, a = bpy.context.object, paint(c)
    ball.data.materials.append(paint(WHITE, 0.35))
    for p in ball.data.polygons:
        p.use_smooth = True
    parts = [ball, cyl(0.42, 0.1, paint(DARK), (0, 0, 0.05)), cyl(0.06, 0.3, metal(), (0, 0, 0.2))]
    for turn in (0, 60, 120):
        q = ring(0.826, 0.022, a)
        q.location, q.rotation_euler = (0, 0, 1.12), (0, 0, math.radians(turn))
        parts.append(q)
    for z in (-0.42, 0, 0.42):
        q = ring(math.sqrt(0.826**2 - z * z), 0.022, a)
        q.location, q.rotation_euler = (0, 0, 1.12 + z), UP
        parts.append(q)
    return parts


def idea(c):
    m = metal()
    glass = [(0, 0.55), (0.24, 0.55), (0.26, 0.7), (0.36, 0.92), (0.56, 1.2), (0.6, 1.45), (0.52, 1.72), (0.32, 1.93), (0, 2.0)]
    return [lathe(curve(glass, 8), mat("bulb", "#ffe9c4", rough=0.25, coat=0.6, emit=0.55, emit_col="#ffcf87")), *(cyl(r, 0.13, m, (0, 0, z)) for r, z in ((0.27, 0.49), (0.27, 0.35), (0.27, 0.21))), cyl(0.15, 0.14, paint(DARK), (0, 0, 0.07)), cyl(0.285, 0.05, paint(c), (0, 0, 0.57))]


def risk(c):
    d = paint(DARK)
    pts = [(1.02 * math.cos(a + q), 1.02 * math.sin(a + q)) for a in (math.pi * k for k in (1 / 2, 7 / 6, 11 / 6)) for q in (-0.13, 0, 0.13)]
    o = prism(pts, 0.28, paint(c), 0.05)
    o.location, o.rotation_euler = (0, 0, 0.56), UP
    return [o, box(0.17, 0.05, 0.52, 0, -0.14, 0.52, d, 0.03), cyl(0.095, 0.05, d, (0, -0.14, 0.3), UP)]


def chat(c):
    tail = prism([(-0.55, 0.5), (-0.62, 0.0), (-0.05, 0.5)], 0.42, paint(c), 0.03)
    tail.rotation_euler = UP
    return [box(1.9, 0.45, 1.2, 0, 0, 0.42, paint(c), 0.2), tail, *(cyl(0.12, 0.05, paint(WHITE), (x, -0.23, 1.02), UP) for x in (-0.45, 0, 0.45))]


MODELS = {f.__name__: f for f in (car, charger, plug, cup, shop, coin, page, gear, chip, tool, clock, lock, chart, laptop, battery, flag, building, world, idea, risk, chat)}


def model(name, size, accent):
    g = grp(*MODELS[name](accent))
    bpy.context.view_layer.update()
    P = [o.matrix_world @ Vector(c) for o in g.children_recursive if o.type != "EMPTY" for c in o.bound_box]
    lo, hi = (Vector([f(p[i] for p in P) for i in range(3)]) for f in (min, max))
    k = size / max(hi.x - lo.x, hi.z - lo.z)
    for o in g.children:  # centred over its foot
        o.location -= Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
    g.scale = (k, k, k)
    return grp(g)


def _reach(group):
    """(left, right, front, back) of these objects on the ground"""
    P = [o.matrix_world @ Vector(c) for o in group if o.type == "MESH" for c in o.bound_box] or [Vector((0, 0, 0))]
    return min(p.x for p in P), max(p.x for p in P), min(p.y for p in P), max(p.y for p in P)


def pieces(rows, gap=0.004):
    """rows = [(object, (left, right, front, back))]: the objects that stand on or in each other are one piece; from left to right"""
    out: list = []
    for o, r in sorted(rows, key=lambda x: x[1]):
        near = [g for g in out if any(r[0] <= q[1] + gap and q[0] <= r[1] + gap and r[2] <= q[3] + gap and q[2] <= r[3] + gap for _, q in g)]
        out = [g for g in out if g not in near] + [[(o, r), *(x for g in near for x in g)]]
    return [[o for o, _ in g] for g in sorted(out, key=lambda g: min(q[0] for _, q in g))]


def real(path, size=None, metre=1.0, part=None):
    """a photographed object (glTF file) in a group that stands on z = 0, at most `size` in its longest direction, or without size in its true
    size when a metre has `metre` units. Some files hold several pieces side by side: part = 0, 1, 2 takes one of them, counted from the left"""
    old = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in old]
    if part is not None:
        bpy.context.view_layer.update()
        found = pieces([(o, _reach([o, *o.children_recursive])) for o in new if o.parent is None])
        keep = {q for o in found[part % len(found)] for q in (o, *o.children_recursive)}
        for o in set(new) - keep:
            bpy.data.objects.remove(o)
        new = [*keep]
    for m in {s.material for o in new if o.type == "MESH" for s in o.material_slots if s.material}:
        b = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if b and (b.inputs["Transmission Weight"].default_value > 0.5 or m.name.lower().endswith("glass")):  # glass turns black here: draw it as a thin clear sheet
            for k, v in (("Transmission Weight", 0), ("Alpha", 0.14), ("Base Color", (0.9, 0.95, 1, 1)), ("Roughness", 0.05)):
                for q in b.inputs[k].links:
                    m.node_tree.links.remove(q)
                b.inputs[k].default_value = v
            m.surface_render_method = "BLENDED"
    bpy.context.view_layer.update()
    P = [o.matrix_world @ Vector(c) for o in new if o.type == "MESH" for c in o.bound_box]
    lo, hi = (Vector([f(p[i] for p in P) for i in range(3)]) for f in (min, max))
    g, k = grp(*[o for o in new if o.parent is None]), size / max(hi - lo) if size else metre
    g.scale = (k, k, k)
    g.location = (-(lo.x + hi.x) / 2 * k, -(lo.y + hi.y) / 2 * k, -lo.z * k)
    return grp(g)


def symbol(lines, size, m, bev=0.05):
    """An icon as a bent tube that stands up, from the lines of the flat icon. Returns (object, height of its centre over its lowest point)."""
    cu = bpy.data.curves.new("ic", "CURVE")
    cu.dimensions, cu.bevel_depth, cu.bevel_resolution, cu.use_fill_caps = "3D", bev * size, 5, True
    for line in lines:
        sp = cu.splines.new("POLY")
        closed = len(line) > 3 and math.dist(line[0], line[-1]) < 0.02
        pts = line[:-1] if closed else line
        for _ in range(2):  # cut the corners twice: a bent tube has no sharp edge
            ring_ = zip(pts, pts[1:] + pts[:1]) if closed else zip(pts, pts[1:])
            cut = [[a[k] * (1 - w) + b[k] * w for k in (0, 1)] for a, b in ring_ for w in (0.25, 0.75)]
            pts = cut if closed else [pts[0], *cut, pts[-1]]
        sp.points.add(len(pts) - 1)
        for q, (x, y) in zip(sp.points, pts):
            q.co = (x * size, 0, y * size, 1)
        sp.use_cyclic_u = closed
    cu.materials.append(m)
    return link(bpy.data.objects.new("ic", cu)), size * (bev - min(y for line in lines for _, y in line))


def page_tile(m_line, w=0.74, d=0.98):
    """a small sheet that lies down, with an accent line and grey lines"""
    parts = [rbox(w, d, 0.05, 0.04, paint(WHITE, 0.6), 4)]
    for i, (x, m) in enumerate(((0.55, m_line), (0.78, None), (0.7, None), (0.74, None), (0.42, None))):
        q = rbox(w * x, 0.055, 0.006, 0.01, m or paint("#b9b4a7", 0.6), 2)
        q.location = (-(w * 0.84 - w * x) / 2, d * 0.34 - i * 0.15, 0.027)
        parts.append(q)
    return grp(*parts)
