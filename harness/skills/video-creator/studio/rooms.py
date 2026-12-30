"""The rooms: ground, wall and light. A chapter keeps one room, so a long video changes its place and stays one family."""

import math

import bpy
from kit import area, cyc, lin, link, mat, world
from stage import JOB, P, plane


def surface(name, size, sat=1.0, val=1.0, turn=0.0):
    """a photographed surface that repeats every `size` units on floor and wall; sat and val change its colour strength and brightness;
    turn (degrees) is only for a flat piece"""
    if name not in JOB["surface"]:
        raise SystemExit(f"Error: no surface {name!r} in the library: SET.md has the list")
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    t, b = m.node_tree, m.node_tree.nodes["Principled BSDF"]
    co, mp = t.nodes.new("ShaderNodeTexCoord"), t.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value, mp.inputs["Rotation"].default_value = (1 / size,) * 3, (0, 0, math.radians(turn))
    t.links.new(co.outputs["Object"], mp.inputs[0])

    def image(f, data):
        n = t.nodes.new("ShaderNodeTexImage")
        n.image = bpy.data.images.load(f"{JOB['surface'][name][0]}/{f}.jpg")
        n.projection, n.projection_blend = "BOX", 0.3
        if data:
            n.image.colorspace_settings.name = "Non-Color"
        t.links.new(mp.outputs[0], n.inputs[0])
        return n

    tone = t.nodes.new("ShaderNodeHueSaturation")
    tone.inputs["Saturation"].default_value, tone.inputs["Value"].default_value = sat, val
    t.links.new(image("col", False).outputs[0], tone.inputs["Color"])
    t.links.new(tone.outputs[0], b.inputs["Base Color"])
    t.links.new(image("rough", True).outputs[0], b.inputs["Roughness"])
    nor = t.nodes.new("ShaderNodeNormalMap")
    nor.inputs[0].default_value = 0.5
    t.links.new(image("nor", True).outputs[0], nor.inputs[1])
    t.links.new(nor.outputs[0], b.inputs["Normal"])
    return m


def sun(rot, power, soft, col):
    d = bpy.data.lights.new("sun", "SUN")
    d.energy, d.angle, d.color = power, soft, lin(col)
    o = link(bpy.data.objects.new("sun", d))
    o.rotation_euler = rot
    return o


def studio(k=1.0, ground=None, fill=None, sky="#fcfbf9", back=2300):
    world(sky, P["fill"] if fill is None else fill)
    cyc(ground or P["ground"], 0.8, depth=15)
    area((-6, -6, 9), (0, 0, 0.5), 560 * k, 5, 5, "#fff7ee")
    area((8, 1, 5), (0, 0, 0.5), 230 * k, 1.6, 6)
    area((0, 7, 7), (0, 0, 0.5), 330 * k, 12, 2)
    area((0, 5, 11), (0, 20, 5), back, 30, 4)


def night():
    studio(1.7, "#3a3e49", 0.75, "#5b6273", 1500)
    area((-9, 5, 6), (0, 0, 1), 700, 1.2, 7, "#cfe0ff")  # a cool edge light parts the objects from the wall


def desk():
    """an oak table at a window: warm low sun through the bars, the wall far behind"""
    world("#eef1f6", 0.62)
    o = plane(60, 34, surface("wood", 7.0))
    o.location = (0, 1, 0)
    w = plane(80, 40, mat("wall", "#cfc8bb", rough=0.9))
    w.location, w.rotation_euler = (0, 17.9, 0), (1.5708, 0, 0)
    sun((0.95, 0.12, -0.75), 2.7, 0.03, "#ffe6c4")
    for i in range(5):  # window bars: only their shadow is in the picture
        b = plane(0.5, 30, mat("bar", "#222222"))
        b.location, b.rotation_euler, b.visible_camera = (-13 + 4.2 * i, -9, 11), (0.6, 0, 0), False
    area((-7, -6, 8), (0, 0, 0.5), 330, 6, 6, "#fff4e6")
    area((0, 8, 9), (0, 18, 5), 900, 30, 4, "#fff1dd")


def concrete():
    """a gallery: raw concrete and one long skylight"""
    world("#eef2f7", 0.5)
    cyc(surface("concrete", 9.0, 0.2, 3.4), 0.8, depth=11, radius=0.6)
    area((-2, 1, 12), (0, 1.5, 0), 1500, 16, 1.6, "#fffaf2")
    area((-8, -7, 6), (0, 0, 1), 420, 4, 6, "#fff6ea")
    area((9, -2, 5), (0, 0, 1), 200, 2, 6, "#dfe9ff")
    area((0, 5, 12), (0, 11.6, 5), 2600, 30, 3, "#fff8ee")


def colour():
    """one saturated colour from floor to wall and a hard sun: long clean shadows"""
    world(P["accent"], 0.75)
    cyc(P["accent"], 0.75, depth=15)
    sun((0.86, 0.0, -0.72), 3.4, 0.012, "#fff3e2")
    area((-6, -7, 8), (0, 0, 0.5), 260, 6, 6)
    area((2, -10, 7), (0, 0, 1.5), 1500, 12, 7)  # from the camera: a dark object keeps its detail


def model():
    """an empty table for an architect's model: one soft key light, a quiet ground, nothing else"""
    studio(1.05, "#bdbab3", 0.7, "#fbfaf7", 1900)


ROOMS = {"model": model, "studio": studio, "night": night, "desk": desk, "concrete": concrete, "colour": colour}
