"""The place of a scene: a table or a ground, the wall behind it, the light of the day, and real objects in their true size. The things that lie
on a table are in things.py, which also hands these names to a set."""

import math

import bpy
import objects
import rooms
from kit import area, grp, lin, link, mat, world
from mathutils import Vector as V3
from stage import F0, F1, JOB, anim, box, plane, smooth, span

R = math.radians
FULL = (0.05, 0.95, 0.06, 0.79)  # the free part of the picture for one large thing: all of it but the title
TOPS = {"ash": ("#d6c9b3", "#e4dac7", 1.0), "oak": ("#a98a63", "#c4a67d", 1.0), "walnut": ("#5b4333", "#745644", 1.0), "grey": ("#b4b3b0", "#c8c7c3", 0.6), "white": ("#e9e8e4", "#f1f0ec", 0.0), "graphite": ("#3a3c41", "#45474d", 0.0)}
METAL = {"steel": "#d3d4d5"}  # a worktop of a kitchen, a bakery, a laboratory
DARK_WALL = {"walnut": "#4a4038", "graphite": "#2f3238"}  # a dark top needs "dark": true in film.json: the title is then white
# strength and colour of the sun, colour and strength of the sky (it fills the shadows, always cooler than the sun), direction, window bars
LIGHTS = {
    "day": (3.2, "#fff6e6", "#e0e8f6", 0.55, (0.86, 0.12, -0.7), True),
    "evening": (4.1, "#ffeacb", "#e6ecf6", 0.6, (0.98, 0.12, -0.75), True),
    "studio": (2.0, "#ffffff", "#e8edf6", 0.7, (0.8, 0.2, -0.7), False),
    "outside": (5.4, "#fff0d8", "#cfe0f8", 0.7, (0.95, 0.15, -0.75), False),
    "cloudy": (0.9, "#f4f6ff", "#dfe6f1", 1.15, (0.6, 0.2, -0.6), False),
}
FACES = {"fuse box": 90, "cube shelf": 90, "coffee table": 90}  # these files show their side to the camera
CM = [3.75]  # how many cm one unit has in this place; table() and ground() set it


def m_(name, col, **k):
    return bpy.data.materials.get(name) or mat(name, col, **k)


def surface(name, k=1.0, turn=0):
    """a photographed material of the library in its true size, for the ground, a wall or an own shape: brick, wood, stone, metal sheet. k = 2:
    twice as large. On a flat piece that lies or leans (a roof, a path) the rows run away from the viewer; turn = 90: from left to right"""
    _, cm, sat, val = JOB["surface"].get(name, ("", 1, 1, 1))
    called = f"{name} {CM[0]:g} {k:g} {turn}"
    m = bpy.data.materials.get(called)
    if not m:
        m = rooms.surface(name, cm / CM[0] * k, sat, val, turn)
        m.name = called
    return m


def scan(name, x=0.0, y=0.0, turn=0.0, z=0.0, k=1.0, part=None):
    """a real object of the library, photographed from all sides, in its true size for this place: it stands at x, y with its foot at z. k = 1.5
    makes it larger than life. Some hold several pieces ("buns": three): part = 0, 1, 2 takes one. Call it after table() or ground()"""
    if name not in JOB["real"]:
        raise SystemExit(f"Error: no object {name!r} in the library: SET.md has the list")
    first = bpy.data.objects.get(f"{name} {part}")
    if first:  # the same thing again: only its place is new, its form and pictures are shared
        g = _again(first)
    else:
        g = objects.real(JOB["real"][name], metre=100 / CM[0], part=part)
        g.name = f"{name} {part}"
    g.location, g.rotation_euler, g.scale = (x, y, z), (0, 0, R(turn + FACES.get(name, 0))), (k, k, k)
    return g


def _again(o):
    c = link(o.copy())
    for q in o.children:
        w = _again(q)
        w.parent, w.matrix_parent_inverse = c, q.matrix_parent_inverse
    return c


# ---------------------------------------------------------------- the place
def _staves(a, b, k):
    """long boards; the grain runs along x"""
    m = m_("table top", a, rough=0.55)
    t = m.node_tree
    new, join, end = t.nodes.new, t.links.new, t.nodes["Principled BSDF"].inputs["Base Color"]
    if not k:
        return m
    co, br, far = new("ShaderNodeTexCoord"), new("ShaderNodeTexBrick"), new("ShaderNodeVectorMath")
    for n, v in {"Scale": 1.0, "Mortar Size": 0.01, "Brick Width": 21.0, "Row Height": 4.2, "Color1": (0, 0, 0, 1), "Color2": (1, 1, 1, 1), "Mortar": (0.5, 0.5, 0.5, 1)}.items():
        br.inputs[n].default_value = v
    join(co.outputs["Object"], br.inputs["Vector"])
    far.operation, far.inputs[1].default_value = "MULTIPLY_ADD", (37, 23, 0)  # each board is another piece of the tree
    join(br.outputs["Color"], far.inputs[0])
    join(co.outputs["Object"], far.inputs[2])

    def grain(sx, sy, detail, stops):
        mp, no, ra = new("ShaderNodeMapping"), new("ShaderNodeTexNoise"), new("ShaderNodeValToRGB")
        mp.inputs["Scale"].default_value = (sx, sy, 1)
        no.inputs["Scale"].default_value, no.inputs["Detail"].default_value, no.inputs["Distortion"].default_value = 1, detail, 0.5
        join(far.outputs[0], mp.inputs[0])
        join(mp.outputs[0], no.inputs["Vector"])
        join(no.outputs[0], ra.inputs[0])
        for e, (p, c) in zip(ra.color_ramp.elements, stops):
            e.position, e.color = p, (*lin(c), 1)
        return ra.outputs[0]

    def times(p, q, share):
        x = new("ShaderNodeMix")
        x.data_type, x.blend_type, x.inputs[0].default_value = "RGBA", "MULTIPLY", share
        join(p, x.inputs[6])
        join(q, x.inputs[7])
        return x.outputs[2]

    seam = new("ShaderNodeValToRGB")
    seam.color_ramp.elements[0].color, seam.color_ramp.elements[1].color = (1, 1, 1, 1), (0.66, 0.62, 0.56, 1)
    join(br.outputs["Fac"], seam.inputs[0])
    join(times(times(grain(0.07, 1.5, 5, ((0.32, a), (0.7, b))), grain(0.5, 22, 3, ((0.36, "#e6e1d8"), (0.56, "#ffffff"))), 0.45 * k), seam.outputs[0], 1), end)
    return m


def table(top="ash", light="day", wall=None, w=60, y0=-20, y1=11, back=16):
    """clears the room and builds a table and a wall behind it. top: ash, oak, walnut, grey, white, graphite, steel, or a surface of the library;
    wall: a colour or a surface of the library; light: day and evening = a low sun through a window, studio = soft and even, outside = sun and
    sky, cloudy. Call it first. A second place of the film gets another top, another light or another wall."""
    _clear(3.75, light)
    m = _staves(*TOPS[top]) if top in TOPS else m_("steel top", METAL[top], rough=0.4, metal=0.75) if top in METAL else surface(top)
    box(w, y1 - y0, 0.5, m, (0, (y0 + y1) / 2, -0.5), 0.05).name = "table top"
    f = plane(140, 70, m_("floor", "#a5a29b", rough=0.8))
    f.location = (0, back - 35, -9)
    _wall(wall or DARK_WALL.get(top, "#bfb5a6"), back)
    _lights(light, back, top in DARK_WALL)


def ground(under="boards", light="outside", wall="plaster", cm=10, back=8):
    """clears the room and builds a floor, a yard or a street that runs to the wall: for a place where people stand, not sit. One unit is cm
    centimetres here, so the main thing is about 10 units wide: 4 for a stove or a bench, 10 for a machine or a door, 25 for a car. under and wall:
    a surface of the library or a colour; wall="sky": no wall, the ground runs to the horizon"""
    _clear(cm, light)
    far = 160 if wall == "sky" else back
    o = plane(4 * far + 120, far + 60, surface(under) if under[0] != "#" else m_("ground", under, rough=0.85))
    o.name, o.location = "ground", (0, (far - 60) / 2, 0)
    _wall(wall, far)
    _lights(light, back)


def _clear(cm, light):
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    CM[0] = cm
    if light not in LIGHTS:
        raise SystemExit(f"Error: no light {light!r}; use one of {', '.join(LIGHTS)}")


def _wall(col, back):
    if col == "sky":
        m = mat("sky", "#000000", emit=1.0)
        t = m.node_tree
        co, ra, end = t.nodes.new("ShaderNodeTexCoord"), t.nodes.new("ShaderNodeValToRGB"), t.nodes["Principled BSDF"].inputs["Emission Color"]
        xyz = t.nodes.new("ShaderNodeSeparateXYZ")
        t.links.new(co.outputs["Generated"], xyz.inputs[0])
        t.links.new(xyz.outputs["Y"], ra.inputs[0])
        for e, (p, c) in zip(ra.color_ramp.elements, ((0.0, "#eef3f7"), (0.45, "#b9d2ec"))):
            e.position, e.color = p, (*lin(c), 1)
        t.links.new(ra.outputs[0], end)
    else:
        m = m_("wall", col, rough=0.95) if col[0] == "#" else surface(col)
    k = 6 if col == "sky" else 1
    o = plane(140 * k, 70 * k, m)
    for v in o.data.vertices:  # it stands: only then the rows of bricks and tiles are level
        v.co = (v.co.x, 0, v.co.y)
    o.name, o.location = "wall", (0, back, 35 * k if col == "sky" else 12)


def _lights(light, back, dark=False):
    power, tint, sky, fill, turn, bars = LIGHTS[light]
    world(sky, fill)
    d = bpy.data.lights.new("sun", "SUN")
    d.energy, d.angle, d.color = power, 0.06 if bars else 0.35, lin(tint)
    link(bpy.data.objects.new("sun", d)).rotation_euler = turn
    if light in ("outside", "cloudy"):  # the sky lights everything
        return
    if bars:
        grp().name = "window"
    area((-7, -8, 10), (0, 0, 0.5), 420, 7, 7, "#fffdf8")  # not the colour of the sun: white paper must stay white
    area((0, back - 5, 12), (0, back, 6), 420, 30, 4, "#fffaf0").name = "wall light"
    if dark:
        area((9, 10, 5), (0, 0, 0), 500, 14, 1.5, "#dbe7ff")  # from behind: a thin bright edge parts a dark thing from a dark table


def window(words):
    """the bars of the window: they are never in the picture, only their shadow is, on the table and on the wall. One pane of light holds all
    the points in words, so no shadow crosses what the viewer reads. scenes.py calls it when the scene is complete"""
    g = bpy.data.objects.get("window")
    if not g:
        return
    sun = bpy.data.objects["sun"].rotation_euler.to_matrix()
    q = [sun.transposed() @ p for p in words] or [V3((0, 0, 0))]
    lo, hi = [V3([f(p[i] for p in q) for i in range(2)]) for f in (min, max)]
    mid, pane = (lo + hi) / 2, V3((max(9.5, hi.x - lo.x + 1.6), max(6.5, hi.y - lo.y + 1.4)))
    m = m_("window bar", "#222222")
    for k in (-1.5, -0.5, 0.5, 1.5):
        for w, h, x, y in ((0.36, 90, mid.x + k * pane.x, mid.y), (120, 0.36, mid.x, mid.y + k * pane.y)):
            b = plane(w, h, m)
            b.location, b.parent, b.visible_camera = (x, y, 30), g, False
    g.rotation_euler, s = sun.to_euler(), bpy.data.objects["sun"]
    if "goes" in s:
        a, b, turn = s["goes"]
        for o in (s, g):
            at, r = o.location.copy(), o.rotation_euler.copy()
            anim(o, lambda f, at=at, r=r: (at, (r.x, r.y, r.z + R(turn) * (1 - smooth(span(f, a, b))))))


def deeper(pitch):
    """seen from high above, the far edge of the table would run through the picture: then the table goes on. Lower, the edge and the wall
    give the picture its depth. scenes.py calls it"""
    o = bpy.data.objects
    if pitch >= 46 and "table top" in o and "wall" in o:
        for v in o["table top"].data.vertices:
            v.co.y += 45 if v.co.y > 0 else 0
        o["wall"].location.y += 45
        o["wall light"].location.y += 45


def sun_goes(a, b, turn=55, dusk=False):
    """the light of the window goes over the table and the wall from second a to b: time passes. At b it stands as table() set it.
    dusk=True: the day also ends: the sun gets low and orange, the room gets darker and blue, and lit screens glow"""
    bpy.data.objects["sun"]["goes"] = (a, b, turn)
    if not dusk:
        return
    sky = bpy.context.scene.world.node_tree.nodes["Background"].inputs
    for o in [o for o in bpy.data.objects if o.type == "LIGHT"]:
        d, sun = o.data, o.name == "sun"
        fade_to(d, "energy", d.energy * (1.0 if sun else 0.38), a, b)
        fade_to(d, "color", lin("#ffcf94" if sun else "#c3cff2"), a, b)
    fade_to(sky[0], "default_value", (*lin("#a9bbea"), 1), a, b)
    fade_to(sky[1], "default_value", sky[1].default_value * 0.7, a, b)


def fade_to(owner, name, end, a, b):
    """a light goes from its value now to end between the seconds a and b"""
    now = getattr(owner, name)
    now, one = (now, True) if isinstance(now, float) else (tuple(now), False)
    for f in range(F0 - 1, F1 + 2):
        k = smooth(span(f, a, b))
        setattr(owner, name, now + (end - now) * k if one else [u + (v - u) * k for u, v in zip(now, end)])
        owner.keyframe_insert(name, frame=f)
