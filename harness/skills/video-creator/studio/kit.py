"""Small studio kit for headless Blender: room, light, camera, materials, ribbons, slabs, screens."""

import math

import bpy
from mathutils import Vector


def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    w = bpy.data.worlds.new("W")
    bpy.context.scene.world = w
    w.use_nodes = True
    return bpy.context.scene


def world(col, k):
    b = bpy.context.scene.world.node_tree.nodes["Background"]
    b.inputs[0].default_value = (*lin(col), 1)
    b.inputs[1].default_value = k


def lin(h):
    if not isinstance(h, str):
        return h
    v = [int(h[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    return tuple(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in v)


def link(o):
    bpy.context.scene.collection.objects.link(o)
    return o


def aim(o, target):
    o.rotation_euler = (Vector(target) - o.location).to_track_quat("-Z", "Y").to_euler()


def area(loc, target, power, sx, sy, col="#ffffff", camera=False, spread=180):
    d = bpy.data.lights.new("A", "AREA")
    d.shape = "RECTANGLE"
    d.size, d.size_y, d.energy, d.color = sx, sy, power, lin(col)
    d.spread = math.radians(spread)
    o = link(bpy.data.objects.new("A", d))
    o.location = loc
    aim(o, target)
    o.visible_camera = camera
    return o


def camera(loc, target, lens=85, fstop=None, focus=None):
    c = bpy.data.cameras.new("C")
    c.lens = lens
    c.clip_start = 0.01
    c.clip_end = 500
    o = link(bpy.data.objects.new("C", c))
    o.location = loc
    aim(o, target)
    if fstop:
        c.dof.use_dof = True
        c.dof.aperture_fstop = fstop
        c.dof.focus_distance = (Vector(focus or target) - Vector(loc)).length
        c.dof.aperture_blades = 9
    bpy.context.scene.camera = o
    return o


def mat(name, col="#ffffff", **k):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (*lin(col), 1)
    names = dict(
        rough="Roughness",
        metal="Metallic",
        coat="Coat Weight",
        coat_rough="Coat Roughness",
        trans="Transmission Weight",
        ior="IOR",
        sheen="Sheen Weight",
        emit="Emission Strength",
        aniso="Anisotropic",
        alpha="Alpha",
        sss="Subsurface Weight",
        spec="Specular IOR Level",
    )
    for a, v in k.items():
        if a == "emit_col":
            b.inputs["Emission Color"].default_value = (*lin(v), 1)
        else:
            b.inputs[names[a]].default_value = v
    return m


def ribbon(P, W, Nn, width, thick, material, name="belt"):
    """Sweep a rounded rectangle along points P with width directions W and normals Nn."""
    r = thick * 0.45
    hw, ht = width / 2, thick / 2
    sec = []
    for cx, cy, a0 in (
        (hw - r, ht - r, 0),
        (-hw + r, ht - r, 90),
        (-hw + r, -ht + r, 180),
        (hw - r, -ht + r, 270),
    ):
        for k in range(4):
            a = math.radians(a0 + k * 30)
            sec.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    m = len(sec)
    V, F, UV = [], [], []
    s = 0
    for i, p in enumerate(P):
        if i:
            s += (p - P[i - 1]).length
        for x, y in sec:
            V.append(p + W[i] * x + Nn[i] * y)
            UV.append((s, x + hw))
    for i in range(len(P) - 1):
        for j in range(m):
            F.append(
                (
                    i * m + j,
                    i * m + (j + 1) % m,
                    (i + 1) * m + (j + 1) % m,
                    (i + 1) * m + j,
                )
            )
    F.append(tuple(range(m))[::-1])
    F.append(tuple((len(P) - 1) * m + j for j in range(m)))
    me = bpy.data.meshes.new(name)
    me.from_pydata(V, [], F)
    u = me.uv_layers.new(name="UVMap")
    for lp in me.loops:
        u.data[lp.index].uv = UV[lp.vertex_index]
    for q in me.polygons:
        q.use_smooth = len(q.vertices) == 4
    me.materials.append(material)
    me.validate()
    me.update()
    return link(bpy.data.objects.new(name, me))


def cyc(col, rough=0.6, depth=14, wide=60, radius=5, name="cyc"):
    """Seamless studio sweep: floor that curves up into the wall."""
    pr = (
        [(-30, 0), (depth, 0)]
        + [
            (depth + radius * math.sin(a), radius - radius * math.cos(a))
            for a in [math.pi / 2 * i / 24 for i in range(1, 25)]
        ]
        + [(depth + radius, 40)]
    )
    V = [(x, y, z) for y, z in pr for x in (-wide, wide)]
    F = [(2 * i, 2 * i + 1, 2 * i + 3, 2 * i + 2) for i in range(len(pr) - 1)]
    me = bpy.data.meshes.new(name)
    me.from_pydata(V, [], F)
    [setattr(p, "use_smooth", True) for p in me.polygons]
    m = mat(name, col, rough=rough) if isinstance(col, (str, tuple)) else col
    me.materials.append(m)
    return link(bpy.data.objects.new(name, me))


def rbox(w, d, h, r, material, seg=5, name="box"):
    """Box with rounded vertical corners and a small bevel on the flat edges; origin at the centre."""
    import bmesh

    bm = bmesh.new()
    pts = []
    for cx, cy, a0 in (
        (w / 2 - r, d / 2 - r, 0),
        (-w / 2 + r, d / 2 - r, 90),
        (-w / 2 + r, -d / 2 + r, 180),
        (w / 2 - r, -d / 2 + r, 270),
    ):
        for k in range(seg + 1):
            a = math.radians(a0 + 90 * k / seg)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    f = bm.faces.new([bm.verts.new((x, y, -h / 2)) for x, y in pts])
    e = bmesh.ops.extrude_face_region(bm, geom=[f])
    bmesh.ops.translate(
        bm,
        vec=(0, 0, h),
        verts=[v for v in e["geom"] if isinstance(v, bmesh.types.BMVert)],
    )
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(material)
    o = link(bpy.data.objects.new(name, me))
    b = o.modifiers.new("b", "BEVEL")
    b.width = min(h * 0.22, r * 0.6)
    b.segments = 3
    b.limit_method = "ANGLE"
    b.angle_limit = math.radians(50)
    for p in me.polygons:
        p.use_smooth = True
    o.modifiers.new("n", "WEIGHTED_NORMAL").keep_sharp = False
    return o


def screen(path, w, h, strength=1.0, gloss=0.08, crop=(0, 0, 1, 1)):
    """A lit display face: picture as light, with a thin glass coat."""
    x0, y0, x1, y1 = crop
    me = bpy.data.meshes.new("scr")
    me.from_pydata(
        [
            (-w / 2, -h / 2, 0),
            (w / 2, -h / 2, 0),
            (w / 2, h / 2, 0),
            (-w / 2, h / 2, 0),
        ],
        [],
        [(0, 1, 2, 3)],
    )
    u = me.uv_layers.new(name="UVMap")
    for i, c in enumerate(((x0, y0), (x1, y0), (x1, y1), (x0, y1))):
        u.data[i].uv = c
    m = mat("scr", "#000000", rough=gloss, coat=1.0, coat_rough=0.03)
    t = m.node_tree
    im = t.nodes.new("ShaderNodeTexImage")
    im.image = bpy.data.images.load(path, check_existing=True)
    im.interpolation = "Cubic"
    b = t.nodes["Principled BSDF"]
    t.links.new(im.outputs[0], b.inputs["Emission Color"])
    b.inputs["Emission Strength"].default_value = strength
    me.materials.append(m)
    return link(bpy.data.objects.new("scr", me))


def grp(*parts):
    r = link(bpy.data.objects.new("g", None))
    for o in parts:
        o.parent = r
    return r


def cyl(r, h, m, loc=(0, 0, 0), rot=(0, 0, 0), v=64):
    bpy.ops.mesh.primitive_cylinder_add(radius=r, depth=h, vertices=v, location=loc, rotation=rot)
    o = bpy.context.object
    o.data.materials.append(m)
    b = o.modifiers.new("b", "BEVEL")
    b.width, b.segments, b.limit_method = min(0.03, h / 4), 3, "ANGLE"
    for p in o.data.polygons:
        p.use_smooth = len(p.vertices) == 4
    return o


def prism(pts, h, m, bev=0.02):
    """outline in x-y, extruded in z around the centre"""
    import bmesh

    bm = bmesh.new()
    f = bm.faces.new([bm.verts.new((x, y, -h / 2)) for x, y in pts])
    e = bmesh.ops.extrude_face_region(bm, geom=[f])
    bmesh.ops.translate(bm, vec=(0, 0, h), verts=[v for v in e["geom"] if isinstance(v, bmesh.types.BMVert)])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new("prism")
    bm.to_mesh(me)
    bm.free()
    me.materials.append(m)
    for p in me.polygons:
        p.use_smooth = True
    o = link(bpy.data.objects.new("prism", me))
    b = o.modifiers.new("b", "BEVEL")
    b.width, b.segments, b.limit_method, b.angle_limit = bev, 4, "ANGLE", math.radians(35)
    o.modifiers.new("n", "WEIGHTED_NORMAL")
    return o


def lathe(profile, m, n=96):
    """(radius, height) points turned around the z axis"""
    pts = [(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n), z) for r, z in profile for i in range(n)]
    faces = [(j * n + i, j * n + (i + 1) % n, (j + 1) * n + (i + 1) % n, (j + 1) * n + i) for j in range(len(profile) - 1) for i in range(n)]
    me = bpy.data.meshes.new("lathe")
    me.from_pydata(pts, [], faces)
    me.materials.append(m)
    for p in me.polygons:
        p.use_smooth = True
    me.update()
    o = link(bpy.data.objects.new("lathe", me))
    o.modifiers.new("e", "EDGE_SPLIT").split_angle = math.radians(50)
    return o
