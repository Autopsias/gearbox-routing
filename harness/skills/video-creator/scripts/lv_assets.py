"""Real 3D objects, surfaces and room light from Poly Haven (CC0: free for every use; lv_film.py names the library in the file data of the video), kept in ~/.cache/video-creator/assets.

asset(name) returns the folder of one asset. The first call downloads the 1K files over https and checks the md5 that the library gives.
film.json and set.py name an object by its short word in REAL and a surface by its word in SURFACE; a name outside these tables is never fetched,
so neither can start a download of its own. The tables hold only clean things of today: no rust, no weapons, nothing over 0.3 million faces."""

import hashlib
import json
import os
import tempfile
import urllib.request
from pathlib import Path

HOME = Path.home() / ".cache/video-creator/assets"
API, AGENT = "https://api.polyhaven.com/files/", {"User-Agent": "video-studio/1.0"}
# short word in film.json -> asset
REAL = {
    "compass": "seadogs_compass", "magnifier": "magnifying_glass_01", "toolbox": "metal_toolbox", "notepads": "office_notepads", "books": "book_encyclopedia_set_01",
    "chess": "chess_set", "alarm": "alarm_clock_01", "bulb": "lightbulb_01", "carton": "cardboard_box_01", "camera": "security_camera_01", "board": "standing_chalkboard_01",
    "microscope": "industrial_microscope", "clipboard": "clipboard", "target": "dartboard", "circuit": "circuit_board", "tape": "measuring_tape_01", "glasses": "round_spectacles",
    "watch": "vintage_pocket_watch", "megaphone": "Megaphone_01", "shelf": "steel_frame_shelves_02", "crate": "wooden_crate_01", "trolley": "hand_truck", "barrier": "concrete_road_barrier",
    "lamp": "desk_lamp_arm_01", "plant": "potted_plant_01", "binder": "binder_notebook",
    # food and kitchen
    "croissant": "croissant", "buns": "hamburger_buns", "cake": "carrot_cake", "bananas": "bananas", "apple": "food_apple_01", "lemon": "lemon", "tea set": "tea_set_01",
    "cutting board": "wooden_cutting_board", "basket": "wicker_basket_01", "stove": "electric_stove",
    # rooms
    "armchair": "modern_arm_chair_01", "lounge chair": "mid_century_lounge_chair", "coffee table": "modern_coffee_table_01", "sideboard": "modern_wooden_cabinet",
    "cube shelf": "wooden_display_shelves_01", "wooden table": "wooden_table_02", "school chair": "SchoolChair_01", "school desk": "SchoolDesk_01", "leafy plant": "potted_plant_02", "small plant": "potted_plant_04",
    "ceiling lamp": "modern_ceiling_lamp_01", "wall clock": "wall_clock", "projector screen": "projector_screen",
    # outside, garden, street
    "fern": "fern_02", "garden table": "outdoor_table_chair_set_01", "boots": "rubber_boots", "gloves": "garden_gloves_01",
    "watering can": "watering_can_metal_01", "hose": "garden_hose_wall_mounted_01", "covered car": "covered_car", "tyre": "old_tyre",
    # work, laboratory, building
    "ladder": "ladder_sectioned_01", "drill": "Drill_01", "screwdriver": "screwdriver", "fuse box": "power_box_01", "wet floor sign": "WetFloorSign_01",
    "generator": "portable_generator", "plastic crate": "plastic_crate_02", "wall camera": "security_camera_02", "led bulb": "lightbulb_led", "pens": "stationery_supplies", "lab glass": "chemistry_set",
    # people's things
    "wheelchair": "wheelchair_01", "lifebuoy": "lifebuoy", "life jacket": "life_jacket", "binoculars": "binoculars", "digital watch": "digital_wrist_watch",
}  # fmt: skip
# word -> (asset, width in cm of the piece that repeats, colour strength, brightness): the last two make a grey or yellow photograph clean
SURFACE = {
    "wood": ("oak_veneer_01", 183, 1, 1), "boards": ("wood_floor", 170, 1, 1), "pale boards": ("laminate_floor_02", 170, 1, 1.05), "parquet": ("herringbone_parquet", 340, 1, 1), "plywood": ("plywood", 50, 1, 1.2),
    "concrete": ("brushed_concrete", 250, 0.25, 1.9), "plaster": ("plastered_wall", 200, 1, 1), "white plaster": ("white_stucco", 200, 1, 1), "brick": ("red_brick_03", 100, 1, 1), "yellow brick": ("yellow_brick", 200, 0.8, 1),
    "white tiles": ("long_white_tiles", 127, 0.3, 1), "floor tiles": ("interior_tiles", 190, 0.8, 1), "limestone": ("marble_01", 150, 0.6, 1.1), "granite": ("granite_tile_03", 180, 0.6, 1.1),
    "asphalt": ("clean_asphalt", 210, 1, 1), "paving": ("concrete_pavement", 180, 0.5, 1.5), "hexagon paving": ("hexagonal_concrete_paving", 160, 0.8, 1), "cobbles": ("cobblestone_floor_08", 200, 1, 1), "gravel": ("gravel_floor_02", 200, 1, 1),
    "roof": ("grey_roof_01", 400, 0.5, 1.2), "metal sheet": ("corrugated_iron", 112, 0.5, 1), "container": ("container_side", 194, 1, 1),
    "rubber": ("rubber_tiles", 200, 0.5, 1.5), "linen": ("rough_linen", 27, 0.6, 1), "leather": ("fabric_leather_02", 50, 1, 1), "velvet": ("velour_velvet", 28, 1, 1),
}  # fmt: skip


def _get(url):
    if not url.startswith("https://"):
        raise SystemExit(f"{url}: not https")
    with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=60) as r:
        return r.read()


def _files(d, name):
    """[(path in the folder, url, md5)] of the 1K version."""
    if name not in {a for a, *_ in SURFACE.values()}:  # an object: its list has loose pictures too, and the list of a surface has a gltf file too
        g = d["gltf"]["1k"]["gltf"]
        return [(name + ".gltf", g["url"], g["md5"]), *((p, x["url"], x["md5"]) for p, x in g["include"].items())]
    pick = {"col.jpg": "Diffuse", "rough.jpg": "Rough", "nor.jpg": "nor_gl"}
    return [(p, d[k]["1k"]["jpg"]["url"], d[k]["1k"]["jpg"]["md5"]) for p, k in pick.items()]


def asset(name):
    out = HOME / name
    if out.is_dir():
        return out
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".new-", dir=HOME))
    for path, url, md5 in _files(json.loads(_get(API + name)), name):
        p = (tmp / path).resolve()
        if not p.is_relative_to(tmp.resolve()):
            raise SystemExit(f"{name}: {path!r} leads outside its folder")
        data = _get(url)
        if hashlib.md5(data, usedforsecurity=False).hexdigest() != md5:
            raise SystemExit(f"{name}: {path} arrived damaged; run it again")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)  # single-writer: a new folder of this run only # path-contained: checked with is_relative_to above
    try:
        os.replace(tmp, out)  # single-writer: the first complete folder wins, a later one fails here # path-contained: the name comes from REAL or SURFACE
    except OSError:  # another run was faster: its folder is complete too
        pass
    return out
