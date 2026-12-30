"""Runs inside Blender: draws one scene of a film as real objects in a room.

blender -b --factory-startup -P scenes.py -- JOB.json SCENE_ID PERCENT STEP OUTDIR [FRAME,FRAME,...]

JOB.json comes from lv_studio.py: palette, labels (picture masks with their aspect), and for each scene the kind, the room, the items,
the first and last frame and the second at which the voice names each item. A scene has one or more shots: the whole picture, then close
to the item that the voice names. Every camera is placed by measurement: what it shows stays inside the part of the picture that the
title leaves free, at the start and at the end of its move."""

import linecache
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy  # noqa: E402
import numpy as np  # noqa: E402
from bpy_extras.object_utils import world_to_camera_view  # noqa: E402
from kit import camera, reset  # noqa: E402
from mathutils import Vector as V3  # noqa: E402

reset()  # before stage.py: nothing that the scene files make may exist yet
from kinds import KINDS  # noqa: E402
from more import MORE, TRAVEL  # noqa: E402
from pages import PAGES, make  # noqa: E402
from rooms import ROOMS  # noqa: E402
from stage import A, END, EXT, F0, F1, FPS, GROUP, JOB, LABELS, P, ROOM, SC, STOPS, T0, mark, smooth, span  # noqa: E402
from things import FULL, deeper, turned_pages, window  # noqa: E402

PCT, STEP, OUT = int(A[2]), int(A[3]), A[4]
ONLY = [int(x) for x in A[5].split(",")] if len(A) > 5 else None
CLOSE = (0.09, 0.91, 0.15, 0.85)  # the same for closer(): the title is away too
NEAR = (0.13, 0.87, 0.13, 0.87)  # the part of the picture that a close shot fills with one item; the title is away


def room_above(q, dx, free):
    """how far the things can go up: a box (8 corners) that stands wholly to the right of the title may reach the top of the picture, so
    a tall thing beside the title makes everything larger"""
    right, low = SC.get("title") or (1, 1)
    full = free[3] == FULL[3]
    out = []
    for i in range(0, len(q), 8):
        g = q[i : i + 8]
        beside = full and min(p.x for p in g) - dx > right + 0.03
        out.append((0.93 if beside else min(free[3], low - 0.03) if full else free[3]) - max(p.y for p in g))
    return min(out)


def place(cam, points, turn, pitch, free):
    """camera for one turn angle: far enough and shifted so that every point lies inside the free area"""
    lo, hi = [V3([f(p[i] for p in points) for i in range(3)]) for f in (min, max)]
    mid = (lo + hi) / 2
    a, b = math.radians(turn), math.radians(pitch)
    d = V3((math.sin(a) * math.cos(b), -math.cos(a) * math.cos(b), math.sin(b)))
    cam.rotation_mode, cam.rotation_quaternion = "QUATERNION", (-d).to_track_quat("-Z", "Y")
    near, far = 3.0, 180.0
    for _ in range(24):
        dist = (near + far) / 2
        cam.location, cam.data.shift_x, cam.data.shift_y = mid + d * dist, 0, 0
        bpy.context.view_layer.update()
        q = [world_to_camera_view(bpy.context.scene, cam, p) for p in points]
        x0, x1, y0 = min(p.x for p in q), max(p.x for p in q), min(p.y for p in q)
        dx, down = (x0 + x1 - free[0] - free[1]) / 2, free[2] - y0
        up = room_above(q, dx, free)
        fits = min(p.z for p in q) > 0.5 and x1 - x0 <= free[1] - free[0] and down <= up
        near, far = (near, dist) if fits else (dist, far)
    # shift is in parts of the picture width; the view moves the other way
    return cam.location.copy(), cam.rotation_quaternion.copy(), dx, -(down + up) / 2 * 9 / 16, far


def blend(a, b, w):
    return a[0].lerp(b[0], w), a[1].slerp(b[1], w), *(p + (q - p) * w for p, q in zip(a[2:], b[2:]))


def keyed(c, f, k):
    c.location, c.rotation_quaternion, c.data.shift_x, c.data.shift_y, c.data.dof.focus_distance = k
    for path in ("location", "rotation_quaternion"):
        c.keyframe_insert(path, frame=f)
    for path in ("shift_x", "shift_y"):
        c.data.keyframe_insert(path, frame=f)
    c.data.dof.keyframe_insert("focus_distance", frame=f)


def lens(stop):
    c = camera((0, -10, 3), (0, 0, 1), 70 if SC["kind"] in {"own", *PAGES} else 42, stop)  # a longer lens for a small place: straight lines stay straight
    return c


def shots(view):
    """[(first second, points, turn at the start, turn at the end, pitch, free area, f-stop, item)] for the cuts that lv_studio.py planned.
    A close shot has a camera that stands still: join() pushes in on its pictures, so the frames in which nothing moves cost no drawing."""
    t0, t1, pitch, free = view
    out = []
    for k, (at, i) in enumerate(SC["cuts"]):
        if i:
            turn = (t0 + t1) / 2 + 9 * (-1) ** i
            out.append((at, GROUP[i], turn, turn, pitch * 0.85 + 1, NEAR, 2.8, i))
        else:
            out.append((at, EXT, *((t1 + 3, t0 + 6, pitch + 3) if k else (t0, t1, pitch)), free, 4.0, 0))
    return out


def film(view):
    """one camera for each shot; returns the camera of a frame and whether it stands still"""
    plan, cams = shots(view), []
    for k, (at, points, a, b, pitch, free, stop, item) in enumerate(plan):
        f0, f1 = round(at * FPS), round(plan[k + 1][0] * FPS) if k + 1 < len(plan) else F1
        c = lens(stop)
        if item:
            keyed(c, f0, place(c, points, a, pitch, free))
        else:
            keys = [place(c, points, a + (b - a) * q, pitch, free) for q in (0, 0.25, 0.5, 0.75, 1)]
            if SC["kind"] in {"own", *PAGES}:
                c.data.dof.aperture_fstop = max(sharp(w, points) for w in keys)
            intro = mark(1) - T0 if k == 0 else 0  # the voice introduces the idea first: begin near and draw back
            step = -0.05 if SC.get("weight") == "quiet" or SC["kind"] in PAGES else 0.1  # more than 0.1 cuts words at the edges, and two reviewers called that a fault; a quiet scene is there to be read: it comes a little nearer and stays large
            for f in range(f0 - 1, f1 + 2):
                u = (f - f0) / max(1, f1 - f0)
                u = min(1, max(0, smooth(u) * 0.6 + 0.4 * u)) * 4
                i = min(3, int(u))
                w = blend(keys[i], keys[i + 1], u - i)
                near = step * (1 - smooth((f / FPS - T0) / intro)) if intro > 2.5 else 0
                keyed(c, f, (w[0] + w[1] @ V3((0, 0, -1)) * w[4] * near, *w[1:4], w[4] * (1 - near)))
        cams.append((f0, c, bool(item)))
    return lambda f: [x[1:] for x in cams if x[0] <= f or x[0] == cams[0][0]][-1]


MOVE = 1.6  # seconds that the camera needs from the whole place to a line


def sharp(w, points):
    """the f-stop with which these points are sharp (2.5 of 1920 pixels) and what lies behind them is not: the eye goes to what counts"""
    ahead = w[1] @ V3((0, 0, -1))
    off = max(abs((p - w[0]).dot(ahead) - w[4]) for p in points)
    return min(8, max(0.35, 105 * off / ((w[4] + off) * w[4])))


def corners(o, d):
    e = o.evaluated_get(d)
    return [e.matrix_world @ V3(c) for c in e.bound_box]


def goes(view):
    """one camera that shows the whole place and then goes to what closer() names, as a person leans over a desk to read. It turns slowly all
    the time, comes to rest before the words are read, and the title stays free"""
    t0, t1, pitch, free = view
    c, stops = lens(4.0), [(T0 - 9, EXT, pitch, free)]
    for t, what, high in sorted(STOPS, key=lambda x: x[0]):
        s.frame_set(min(F1 - 1, round((t + MOVE) * FPS)))
        d, pts = bpy.context.evaluated_depsgraph_get(), []
        for w in what:
            if isinstance(w, (tuple, list)):
                x, y, z, a, b, h = w
                pts += [V3((x + i * a / 2, y + j * b / 2, z + k * h)) for i in (-1, 1) for j in (-1, 1) for k in (0, 1)]
            else:
                o = w["root"] if isinstance(w, dict) else w
                pts += [p for q in [o, *o.children_recursive] if q.type != "EMPTY" for p in corners(q, d)]
        flat = pts and max(p.z for p in pts) - min(p.z for p in pts) < 1.5
        stops.append((t, pts or EXT, (high or (max(pitch, 50) if flat else pitch)) if pts else pitch, CLOSE if pts else free))
    keys = [[(*w, sharp(w, pts)) for w in (place(c, pts, a, high, area) for a in (t0, t1))] for _, pts, high, area in stops]
    for f in range(F0 - 1, F1 + 2):
        k = smooth(span(f, T0, END)) * 0.5 + 0.5 * span(f, T0, END)
        w = blend(*keys[0], k)
        for (t, *_), two in zip(stops[1:], keys[1:]):
            w = blend(w, blend(*two, k), smooth(span(f, t, t + MOVE)))
        keyed(c, f, w[:5])
        c.data.dof.aperture_fstop = w[5]
        c.data.dof.keyframe_insert("aperture_fstop", frame=f)
    return lambda f: (c, False)


def fitted():
    """the view of a set that calls no seen(): every word that can be read in the last picture, and each whole thing beside the words. Of a tall
    page only its words and its upper edge count, so the camera comes near enough to read it"""
    s.frame_set(F1 - 1)
    d, words, things = bpy.context.evaluated_depsgraph_get(), [], []
    for o in bpy.data.objects:
        if o.type == "MESH" and not o.hide_render and o.visible_camera and not o.get("minor") and not o.name.startswith("small print"):
            e = o.evaluated_get(d)
            w, h, _ = e.dimensions
            pts = [e.matrix_world @ V3(c) for c in e.bound_box]
            if "word" in o:
                words += pts
            elif w <= 30 and (w >= h or h < 9.5):
                things.append(pts)
            elif w < h <= 30:
                top = max(c[1] for c in e.bound_box)
                things.append([p for p, c in zip(pts, e.bound_box) if c[1] > top - 1e-4])
    if not words:
        return [p for q in things for p in q]
    lo, hi = [[f(p[i] for p in words) for i in (0, 1)] for f in (min, max)]
    near = [q for q in things if all(lo[i] - 8 < sum(p[i] for p in q) / len(q) < hi[i] + 8 for i in (0, 1))]  # what waits far outside stays outside
    return words + [p for q in near for p in q]


def travel(view):
    """one camera that goes from item to item while the voice goes on"""
    t0, t1, pitch, free = view
    c = lens(2.8)
    stops = [place(c, GROUP[i], t0 if i % 2 else t1, pitch, free) for i in sorted(GROUP)]
    for f in range(F0 - 1, F1 + 2):
        t = f / FPS
        k = stops[0]
        for i in range(1, len(stops)):
            k = blend(k, stops[i], smooth((t - mark(i + 1) + 1.0) / 1.5))
        push = 0.05 * smooth((t - T0) / (END - T0))
        d = k[1] @ V3((0, 0, -1))
        keyed(c, f, (k[0] + d * k[4] * push, *k[1:4], k[4] * (1 - push)))
    return lambda f: (c, False)


def eevee():
    s = bpy.context.scene
    s.render.engine = "BLENDER_EEVEE"
    e = s.eevee
    for k, v in {"taa_render_samples": JOB["samples"], "use_raytracing": True, "use_shadows": True, "use_fast_gi": True, "shadow_ray_count": 1, "shadow_step_count": 4}.items():
        if hasattr(e, k):
            setattr(e, k, v)
    for q in bpy.data.lights:
        q.use_shadow_jitter = True
    s.render.use_motion_blur, s.render.motion_blur_shutter = True, 0.45


s = bpy.context.scene
random.seed(SC["id"])
s.render.resolution_x, s.render.resolution_y, s.render.resolution_percentage = 1920, 1080, PCT
s.render.fps, s.frame_start, s.frame_end = FPS, F0, F1
s.view_settings.view_transform, s.view_settings.exposure = P["view"], 0
s.render.image_settings.file_format, s.render.image_settings.quality = "JPEG", 95
ROOMS[ROOM]()
if SC["kind"] == "own":  # the film brings its own place and objects, made for its content (SET.md)
    linecache.cache["set.py"] = (len(JOB["set"]), None, JOB["set"].splitlines(True), "set.py")  # so an error shows the line
    own = {"__name__": "own_set"}
    exec(compile(JOB["set"], "set.py", "exec"), own)  # noqa: S102 - the text that lv_set.checked passed; Blender runs in lv_studio.jail
    picture = own["SCENES"][SC["id"]]()
else:
    picture = make() if SC["kind"] in PAGES else {**KINDS, **MORE}[SC["kind"]]()
if LABELS.missing:
    raise SystemExit(LABELS.fault(SC["id"]))
deeper(picture[2])
turned_pages()
if not EXT:
    EXT.extend(fitted())
s.frame_set(F1 - 1)
now = bpy.context.evaluated_depsgraph_get()
window([p for o in bpy.data.objects if "word" in o and not o.hide_render and not o.get("minor") for p in corners(o, now)])
cam_at = (goes if STOPS else travel if SC["kind"] in TRAVEL else film)(picture)
eevee()
os.makedirs(OUT, exist_ok=True)
curves = [c for a in bpy.data.actions for la in a.layers for st in la.strips for bag in st.channelbags for c in bag.fcurves]


def moving(cs):
    """for each frame: does something move (the motion blur sees half a frame to each side)"""
    return [any(abs(c.evaluate(f + 0.5) - c.evaluate(f - 0.5)) > 1e-4 or abs(c.evaluate(f) - c.evaluate(f - 0.5)) > 1e-4 for c in cs) for f in range(F0, F1)]


def picture_of(f, samples):
    cam = cam_at(f)[0]
    s.camera, s.eevee.taa_render_samples, s.render.filepath = cam, samples, f"{OUT}/{f:05d}.part.jpg"
    s.frame_set(f)
    bpy.ops.render.render(write_still=True)
    os.replace(s.render.filepath, f"{OUT}/{f:05d}.jpg")  # single-writer: one Blender per folder # path-contained: a frame number


def lens_of(f):
    """the matrix that takes a point of the room to the picture of frame f"""
    s.camera = cam_at(f)[0]
    s.frame_set(f)
    d = bpy.context.evaluated_depsgraph_get()
    c = s.camera.evaluated_get(d)
    return c.calc_matrix_camera(d, x=1920, y=1080) @ c.matrix_world.inverted(), c.matrix_world.translation, d


def room_of(f):
    """where in the room each point of a 128 x 72 grid over the picture of frame f lies: lv_between.py moves the picture with it"""
    for o in bpy.data.objects:  # a ray also meets what the picture does not show: things that come later, the bars of a window
        o.hide_viewport = o.hide_render or not o.visible_camera
    m, eye, d = lens_of(f)
    back, out = m.inverted(), np.zeros((72, 128, 3), np.float32)
    for y in range(72):
        for x in range(128):
            v = back @ V3(((x + 0.5) / 64 - 1, 1 - (y + 0.5) / 36, 0.5, 1))
            ray = (v.xyz / v.w - eye).normalized()
            hit, at, *_ = s.ray_cast(d, eye, ray, distance=400)
            out[y, x] = at if hit else eye + ray * 400
    for o in bpy.data.objects:
        o.hide_viewport = False
    return out


def keys_only(samples, every=12, least=6):
    """In most frames only the camera moves, slowly. Then one frame in twelve is enough: lv_between.py makes the others from it."""
    lenses = {b for o in bpy.data.objects if o.type == "CAMERA" for b in (o, o.data)}
    acts = {b.animation_data.action for b in lenses if b.animation_data}
    mv = moving([c for a in bpy.data.actions if a not in acts for la in a.layers for st in la.strips for bag in st.channelbags for c in bag.fcurves])
    runs, f = [], 0
    while f < len(mv):  # a run: frames with one camera in which no object moves
        g = f
        while not mv[f] and g + 1 < len(mv) and not mv[g + 1] and cam_at(F0 + g + 1)[0] is cam_at(F0 + f)[0]:
            g += 1
        n = g - f
        if n < least:
            for k in range(f, g + 1):
                picture_of(F0 + k, samples)
        else:
            marks, k = [f], f
            while k < g:  # while the camera goes to a line the pictures change fast: then one frame in four is drawn
                fast = any(t - every / FPS < (F0 + k) / FPS < t + MOVE for t, *_ in STOPS)
                k = min(g, k + (4 if fast else every))
                marks.append(k)
            if len(marks) > 2 and marks[-1] - marks[-2] < 3:
                del marks[-2]
            runs.append([F0 + k for k in marks])
        f = g + 1
    for k in sorted({k for r in runs for k in r}):
        picture_of(k, 2 * samples)
        np.save(f"{OUT}/w{k:05d}.npy", room_of(k))
    np.save(f"{OUT}/cameras.npy", np.array([[list(row) for row in lens_of(f)[0]] for f in range(F0, F1)], np.float32))
    np.save(f"{OUT}/runs.npy", np.array([(i, k) for i, r in enumerate(runs) for k in r], np.int32).reshape(-1, 2))


def still(f):
    """nothing moves around this frame (the motion blur sees half a frame to each side)"""
    return all(abs(c.evaluate(f + d) - c.evaluate(f - STEP)) < 1e-4 for c in curves for d in (-0.5, 0, 0.5))


def words_of(f):
    """for each printed word of frame f: [frame, number of the word, height in a picture of 1080 lines, share that is not covered, share inside
    the picture]. lv_set.py tells the one who wrote the set what nobody can read."""
    s.frame_set(f)  # first: a hidden object does not follow the time, so a word that comes later would never be measured
    for o in bpy.data.objects:
        o.hide_viewport = o.hide_render or not o.visible_camera
    m, eye, d = lens_of(f)
    out = []
    for o in bpy.data.objects:
        if "word" not in o or o.hide_render or o.get("minor"):
            continue
        w, (x1, y1) = o.evaluated_get(d).matrix_world, o.data.vertices[2].co.xy

        def seen_at(u, v):
            q = m @ (w @ V3((u * x1, v * y1, 0))).to_4d()
            return q.x / q.w, q.y / q.w

        top, foot = seen_at(0, 1), seen_at(0, -1)
        pts = [(u, v) for u in (-0.9, -0.6, -0.3, 0, 0.3, 0.6, 0.9) for v in (-0.4, 0, 0.4)]
        free = inside = 0
        for u, v in pts:
            at = w @ V3((u * x1, v * y1, 0))
            hit, there, _, _, what, _ = s.ray_cast(d, eye, (at - eye).normalized(), distance=(at - eye).length + 0.01)
            free += not hit or what.name == o.name or (there - at).length < 0.03
            x, y = seen_at(u, v)
            inside += abs(x) < 0.985 and abs(y) < 0.985
        out.append([f, o["word"], math.hypot((top[0] - foot[0]) * 960, (top[1] - foot[1]) * 540), free / len(pts), inside / len(pts)])
    for o in bpy.data.objects:
        o.hide_viewport = False
    return out


if ONLY and STOPS:  # the test pictures: the beginning, each place that the camera goes to, the end
    ONLY = sorted({ONLY[0], *(min(F1 - 1, round((t + MOVE + 0.2) * FPS)) for t, *_ in STOPS), ONLY[-1]})
if STOPS:  # [from, to] in seconds: the title stands in the picture; near a line it is away
    free, since = [], 0.0
    for (t, what, _), after in zip(sorted(STOPS, key=lambda x: x[0]), [*sorted(STOPS, key=lambda x: x[0])[1:], (END, (), None)]):
        if what and since is not None:
            free, since = [*free, (since, t - T0 + 0.5)], None
        elif not what and since is None:
            since = t - T0 + MOVE - 0.6
    np.save(f"{OUT}/title.npy", np.array([*free, *([(since, END - T0)] if since is not None else [])], np.float32).reshape(-1, 2))
if STEP == 1 and not ONLY:
    keys_only(JOB["samples"])
last = None
for f in ONLY or (range(F0, F1, STEP) if STEP > 1 else ()):
    p = f"{OUT}/{f:05d}.jpg"
    cam, fixed = cam_at(f)
    if not os.path.exists(p):
        s.camera = cam
        if last and last[1] is cam and fixed and not ONLY and still(f):
            os.link(last[0], p)
        else:
            s.frame_set(f)
            s.render.filepath = p + ".part.jpg"
            bpy.ops.render.render(write_still=True)
            os.replace(p + ".part.jpg", p)  # single-writer: one Blender per folder # path-contained: lv_studio.py checks the scene id
    last = (p, cam)
if ONLY:
    np.save(f"{OUT}/words.npy", np.array([r for f in ONLY for r in words_of(f)], np.float32).reshape(-1, 5))
