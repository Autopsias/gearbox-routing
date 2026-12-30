"""What every scene file shares: the job, time and movement, materials, printed words, and the points that the camera must keep in view.
Runs only inside Blender, imported by scenes.py."""

import json
import math
import sys

import bpy
from kit import grp, lin, link, mat, rbox
from mathutils import Vector as V3
from objects import MODELS, model, page_tile, real, symbol
from words import Words

A = sys.argv[sys.argv.index("--") + 1 :]
JOB = json.load(open(A[0]))  # decode-ok: lv_studio.py wrote it a second ago; a bad byte stops this run, which reports it
SC = next(s for s in JOB["scenes"] if s["id"] == A[1])
PCT, STEP, OUT = int(A[2]), int(A[3]), A[4]
ONLY = [int(x) for x in A[5].split(",")] if len(A) > 5 else None
FPS, F0, F1 = JOB["fps"], SC["first"], SC["end"]
P, LABELS, IT, AT = JOB["palette"], Words(JOB["labels"]), SC.get("items") or [], {int(k): v for k, v in SC["marks"].items()}
T0, END, X1, Y1, Z1 = F0 / FPS, F1 / FPS, V3((1, 0, 0)), V3((0, 1, 0)), V3((0, 0, 1))
EXT: list = []  # points the camera must keep in the picture
STOPS: list = []  # closer(): (second, objects or a box, height of the camera)
GROUP: dict = {}  # the same for one item: number -> points; a close shot shows only these
ROOM = SC.get("room", "studio")
FLOOR_INK = "#f1eee7" if ROOM in ("night", "colour") else P["ink"]  # a word that lies on the floor


# ---------------------------------------------------------------- time and movement
def smooth(k):
    k = min(1, max(0, k))
    return k * k * k * (k * (k * 6 - 15) + 10)


def span(f, a, b):
    return min(1, max(0, (f / FPS - a) / (b - a)))


def out3(k):
    return 1 - (1 - min(1, max(0, k))) ** 3


def mark(i, default=0.6):
    """Second at which the voice names item i (from 1); without a mark, shortly after the scene opens."""
    if i < 1 or (SC["kind"] == "own" and i > max(1, len(IT))):  # no picture shows this fault: every event would come at the wrong word
        raise SystemExit(f"Error: mark({i}): the items are counted from 1, and this scene has {len(IT)}")
    return AT.get(i, T0 + default + 0.5 * (i - 1))


def anim(o, fn, scale=False):
    """fn(frame) -> location, rotation (and scale): a key on every frame, so motion blur is right."""
    for f in range(F0 - 1, F1 + 2):
        v = fn(f)
        o.location, o.rotation_euler = v[0], v[1]
        o.keyframe_insert("location", frame=f)
        o.keyframe_insert("rotation_euler", frame=f)
        if scale:
            o.scale = v[2]
            o.keyframe_insert("scale", frame=f)


def key(sock, f, v):
    sock.default_value = v
    sock.keyframe_insert("default_value", frame=f)


def fade(m, seq, sock="Base Color"):
    """seq = [(second, colour)]: smooth colour change; the first colour holds from the start."""
    s = m.node_tree.nodes["Principled BSDF"].inputs[sock]
    c = [(t, (*lin(v), 1)) for t, v in seq]
    for i, (t, v) in enumerate(c):
        key(s, t * FPS, v)
        if i + 1 < len(c) and c[i + 1][0] - t > 0.35:
            key(s, (c[i + 1][0] - 0.3) * FPS, v)


def show(o, t):
    if o is None:  # an item without a small text
        return
    for q in [o, *o.children_recursive]:
        q.hide_render = True
        q.keyframe_insert("hide_render", frame=F0 - 1)
        q.hide_render = False
        q.keyframe_insert("hide_render", frame=max(F0, round(t * FPS)))


def drop(o, loc, t, h=2.4, d=0.38, rot=(0, 0, 0), spin=(0.2, 0.1, 0.25)):
    """falls, bounces once, rests"""

    def go(f):
        k, b = span(f, t, t + d), span(f, t + d, t + d + 0.22)
        e = 1 - k * k
        return V3(loc) + V3((0, 0, h * e + 0.045 * h * math.sin(math.pi * b))), tuple(r + s * e for r, s in zip(rot, spin))

    anim(o, go)
    show(o, t)


# ---------------------------------------------------------------- materials and parts
def clay(name, col, rough=0.42):
    return mat(name, col, rough=rough, coat=0.4)


def lit(name, seq, k=2.2):
    m = mat(name, "#000000", emit=k, emit_col=seq[0][1])
    fade(m, seq, "Emission Color")
    return m


def plane(w, h, m):
    me = bpy.data.meshes.new("pl")
    me.from_pydata([(-w / 2, -h / 2, 0), (w / 2, -h / 2, 0), (w / 2, h / 2, 0), (-w / 2, h / 2, 0)], [], [(0, 1, 2, 3)])
    u = me.uv_layers.new(name="UVMap")
    for i, c in enumerate(((0, 0), (1, 0), (1, 1), (0, 1))):
        u.data[i].uv = c
    me.materials.append(m)
    return link(bpy.data.objects.new("pl", me))


def printed(k, col, glow=0.0):
    """a word as print: its picture is the mask, the colour is free; glow = it shines, as on a display"""
    m = mat("print", col, rough=0.7, emit=glow or (0.35 if col == "#ffffff" else 0), emit_col=col)  # white print stays white in the shade
    t = m.node_tree
    im = t.nodes.new("ShaderNodeTexImage")
    im.image = bpy.data.images.load(LABELS[k]["file"], check_existing=True)
    im.image.colorspace_settings.name, im.interpolation, im.extension = "Non-Color", "Cubic", "CLIP"
    t.links.new(im.outputs[0], t.nodes["Principled BSDF"].inputs["Alpha"])
    m.surface_render_method = "BLENDED"  # clean letters also with few samples
    return m


def label(text, h, col, loc, up=False, align=0, fit=None, extent=True, glow=0.0):
    """printed word of height h (smaller when it would be wider than fit); up = stands and faces the camera"""
    if not text:
        return None
    r = LABELS[text]["ratio"]
    h = min(h, fit / r) if fit else h
    o = plane(h * r, h, printed(text, col, glow))
    o.location = V3(loc) + V3((-align * h * r / 2, 0, 0))
    o.rotation_euler = (math.pi / 2 if up else 0, 0, 0)
    o["word"] = list(LABELS).index(text)
    if extent and not up:
        EXT.extend(o.location + V3((sx * h * r / 2, sy * h / 2, 0)) for sx in (-1, 1) for sy in (-1, 1))
    return o


def seen(x, y, z, w, d, h, i=None):
    """the box around an object (centre of its foot) belongs in the picture; i = the item it shows"""
    pts = [V3((x + a * w / 2, y + b * d / 2, z + c * h)) for a in (-1, 1) for b in (-1, 1) for c in (0, 1)]
    EXT.extend(pts)
    if i:
        GROUP.setdefault(i, []).extend(pts)


def closer(t, *what, pitch=None):
    """from second t the camera goes in 1.6 seconds to these things: printed lines, things with a "root", or one box (x, y, z, w, d, h) as in
    seen(). closer(t) alone: back to the whole place. Say pitch to look more from above; without it a flat page is seen from 50 or higher"""
    STOPS.append((t, what, pitch))
    for o in what:
        if not isinstance(o, (dict, tuple, list)):
            o["minor"] = False


def box(w, d, h, m, loc, r=0.08):
    o = rbox(w, d, h, min(r, w / 3, d / 3, h / 3), m, 6)
    o.location = (loc[0], loc[1], loc[2] + h / 2)
    return o


def thing(name, size, col):
    """(object, height of its origin over the ground): a real object, or the icon as a bent tube when there is no model"""
    if name in JOB.get("real", {}):
        return real(JOB["real"][name], size), 0.0
    if name in MODELS:
        return model(name, size, col), 0.0
    o, z = symbol(JOB["icons"][name], size, clay("ic" + col, col, 0.35))
    return grp(o), z


WIDE = (0.06, 0.95, 0.12, 0.68)  # left, right, bottom, top of the picture that a wide scene may fill (title above, logo below)
RIGHT = (0.42, 0.95, 0.08, 0.92)  # the title is on the left, the object on the right


def accent(i):
    return P["kinds"][(i - 1) % len(P["kinds"])]


# ---------------------------------------------------------------- the machine, its display and the page
def gone(o, t):
    if o and t is not None:
        for q in [o, *o.children_recursive]:
            q.hide_render = True
            q.keyframe_insert("hide_render", frame=round(t * FPS))


def face(x, y, z, w, h, i, t=None, title=0.6, sub=0.42, hide=None, wait=True):
    """the words of item i on black glass that stands and faces the camera: grey at first (not with wait=False), bright from second t on.
    t = None: bright from the start; hide = second at which the words go away"""
    it, two, room = IT[i - 1], bool(IT[i - 1].get("sub")), h - 0.3
    title, sub = min(title, room * (0.5 if two else 0.7)), min(sub, room * 0.36)
    for text, size, dz in ((it["title"], title, room * 0.2 if two else 0), (it.get("sub"), sub, -room * 0.27)):
        for k, (col, glow, a, b) in enumerate((("#8e929b", 0.12, T0, t), ("#ffffff", 0.95, t or T0, hide))):
            if k or (wait and t is not None):
                o = label(text, size, col, (x, y - 0.034 - 0.001 * k, z + h / 2 + 0.06 + dz), up=True, fit=w - 0.35, glow=glow)
                show(o, a)
                gone(o, b)


def unit(x, y, z, w, d, h, i, t, words=True, colour=None):
    """a machine: aluminium housing, glass front with the words of item i, a light line that comes on when the voice names it"""
    if "alu" not in bpy.data.materials:
        mat("alu", "#c4c7cd", rough=0.36, metal=0.9)
        mat("glass", "#0d0f13", rough=0.16, coat=0.6)
    box(w, d, h, bpy.data.materials["alu"], (x, y, z), 0.07)
    front = y - d / 2
    box(w - 0.24, 0.05, h - 0.24, bpy.data.materials["glass"], (x, front, z + 0.12), 0.05)
    line = lit(f"line{i}", [(T0 - 0.1, "#33363c"), (t, "#33363c"), (t + 0.25, colour or accent(i))], 3.2)
    box(w - 0.6, 0.03, 0.055, line, (x, front - 0.03, z + 0.22), 0.01)
    if words:
        face(x, front, z + 0.12, w - 0.24, h - 0.24, i, t)


def sheet(bands):
    """a page; one colour band for each station that worked on it (bands = their numbers from 0)"""
    parts = [page_tile(clay("ln", "#8f8b80", 0.7), 1.5, 1.9)]
    for j in bands:
        q = rbox(1.26, 0.2, 0.012, 0.02, clay(f"band{j}", accent(j + 1), 0.5), 3)
        q.location = (0, 0.2 - 0.42 * j, 0.034)
        parts.append(q)
    return grp(*parts)
