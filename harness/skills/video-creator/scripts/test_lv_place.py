"""The place of a film: photographed surfaces and objects from the fixed list, one place for the own scenes and the ready pages. No Blender, no browser, no network."""

import ast
import json
import re
from pathlib import Path
from typing import Any

import pytest

import lv_assets
import lv_film
import lv_flat
import lv_set
import lv_studio

SKILL = Path(lv_set.__file__).parent.parent
SET = """PLACE = dict(top="steel", light="day", wall="white tiles")
def dawn():
    ground("paving", "outside", "brick", cm=8)
    for n in ("croissant", "no such thing"):
        scan(n, 0, 0)
    return 1, 2, 12, FULL
SCENES = {"dawn": dawn}
"""


def page(show, items, **more):
    return {"id": "p", "show": show, "head": "H", "items": items, "say": "".join(f"[{i}] word " for i in range(1, len(items) + 1)), **more}


def alone(file, name, space):
    """one function of a file that needs Blender"""
    fn = next(n for n in ast.parse((SKILL / "studio" / file).read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module([fn], []), file, "exec"), space)  # noqa: S102  our own file
    return space[name]


def test_a_table_shows_every_value_that_film_json_gives():
    """the bakery film of 2026-12-29 lost "40 loaves" without a word"""
    rows = lv_film.items_of(page("table", [["Tomorrow", "rain", "40 loaves"], ["Friday", "sun | 60 loaves"], ["Sunday"]]), 1)
    assert [r.get("sub") for r in rows] == ["rain | 40 loaves", "sun | 60 loaves", None]
    with pytest.raises(lv_flat.FilmError, match="too long"):
        lv_flat.section(page("table", [["A", "1", "2", "3", "4"], ["B", "1"]]), 1)


def test_a_ready_kind_refuses_a_part_that_it_cannot_show():
    with pytest.raises(lv_flat.FilmError, match="has 3 parts"):
        lv_film.items_of(page("steps", [["Read", "all of it", "twice"], ["Write", "one page"]]), 1)


def test_only_things_of_the_list_are_fetched_for_a_set(tmp_path, monkeypatch):
    (tmp_path / "set.py").write_text(SET)
    (tmp_path / "_ds").mkdir()
    (tmp_path / "_ds/theme.css").write_text("")
    cue = {"cues": {"m1": 1, "m2": 2}}
    (tmp_path / "timing.json").write_text(json.dumps({"scenes": [{"id": "dawn", "start": 0, "end": 5, **cue}, {"id": "p", "start": 5, "end": 9, **cue}]}))
    fetched: list = []
    monkeypatch.setattr(lv_studio, "asset", lambda name: fetched.append(name) or Path("/lib") / name)
    monkeypatch.setattr(lv_studio, "palette", lambda d: lv_studio.PALETTE)
    monkeypatch.setattr(lv_studio, "pictures", lambda *a: ({}, {}))
    own = {"id": "dawn", "show": "own", "head": "H", "items": [["Oven"]], "say": "[1] Oven"}
    job = lv_studio.prepare(tmp_path, {"scenes": [own, page("table", [["A", "1"], ["B", "2"]])]}, lv_film.items_of)
    assert sorted(fetched) == sorted(["croissant", *(lv_assets.SURFACE[w][0] for w in ("paving", "brick", "white tiles"))])
    assert job["real"] == {"croissant": "/lib/croissant/croissant.gltf"}
    assert job["surface"]["brick"] == ["/lib/red_brick_03", 100, 1, 1]
    assert job["scenes"][1]["place"] == {"top": "steel", "light": "day", "wall": "white tiles"}


def test_a_ready_page_stands_in_the_place_of_the_scene_before_it():
    other = SET.replace("steel", "oak").replace('"dawn"', '"shop"')
    scenes: list[dict[str, Any]] = [{"id": i, "kind": k} for i, k in (("a", "table"), ("dawn", "own"), ("b", "chat"), ("shop", "own"), ("c", "terms"), ("d", "number"))]
    lv_set.give_place(scenes, [SET, other])
    assert [s.get("place", {}).get("top") for s in scenes] == ["steel", None, "steel", None, "oak", None]
    lv_set.give_place(scenes := [{"id": "a", "kind": "table"}], [])
    assert scenes == [{"id": "a", "kind": "table"}]  # a film without own scenes


@pytest.mark.parametrize("line, place", [('PLACE = {"top": "oak", "size": "9"}', {"top": "oak"}), ("PLACE = dict(top=X, light='day')", {"light": "day"}), ("PLACE = make()", {}), ("", {})])
def test_only_plain_texts_count_as_the_place(line, place):
    assert lv_set.place_in(line) == place


def test_white_paper_does_not_lie_on_a_white_top():
    """the table page of the heat pump film of 2026-12-29 could hardly be seen"""
    assert "is white" in lv_set.under_pages([{"top": "steel"}, {"top": "white plaster"}])[0]
    assert "PLACE" in lv_set.under_pages([{}, {"top": "steel"}])[0]
    assert lv_set.under_pages([{"top": "steel"}]) == lv_set.under_pages([]) == []


def test_an_object_comes_with_its_form_and_a_surface_with_its_pictures():
    """the library lists loose pictures for an object too: the first download of 2026-12-29 brought 49 objects without their form"""
    x = {"url": "https://u", "md5": "m"}
    d = {"gltf": {"1k": {"gltf": {**x, "include": {"textures/a.jpg": x}}}}, **{k: {"1k": {"jpg": x}} for k in ("Diffuse", "Rough", "nor_gl")}}
    assert [p for p, *_ in lv_assets._files(d, "croissant")] == ["croissant.gltf", "textures/a.jpg"]
    assert [p for p, *_ in lv_assets._files(d, "red_brick_03")] == ["col.jpg", "rough.jpg", "nor.jpg"]


def test_the_guide_names_everything_in_the_library():
    guide = (SKILL / "SET.md").read_text(encoding="utf-8")
    lists = guide[guide.index("**Surfaces:**") : guide.index("A strong scene that is not at a desk")]
    assert [w for w in (*lv_assets.SURFACE, *lv_assets.REAL) if not re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", lists)] == []


def test_pieces_that_touch_are_one_and_count_from_the_left():
    pieces = alone("objects.py", "pieces", {})
    rows = [("bun 2", (0.2, 0.3, 0, 1)), ("lid", (0.55, 0.7, 0, 1)), ("bun 1", (0, 0.1, 0, 1)), ("pot", (0.5, 0.6, 0, 1)), ("behind the pot", (0.58, 0.6, 2, 3))]
    assert [sorted(p) for p in pieces(rows)] == [["bun 1"], ["bun 2"], ["lid", "pot"], ["behind the pot"]]
