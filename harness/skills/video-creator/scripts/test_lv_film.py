"""film.json -> video: the compiler, the timing repair and the two gates of `lv.py make`. No browser, no voice, no Blender."""

import ast
import importlib.util
import json
import re
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import lv_assets
import lv_between
import lv_film
import lv_flat
import lv_set
import lv_studio
from lv_draft_page import keep_seen, write_page

FILM: dict[str, Any] = {
    "title": "Sort <first>",
    "source": "note",
    "look": "flat",
    "say_as": {"forty percent": "40%"},
    "scenes": [
        {"id": "a", "show": "title", "icon": "chat", "head": "Sort *first*", "say": "Every message needs its own answer, so sort it first."},
        {"id": "b", "show": "flow", "head": "Then send", "from": "Message", "hub": "Router", "items": [["Questions", "Answer"], ["Refunds"]], "say": "It names the kind. [1] Questions go one way [2] and refunds go another."},
        {"id": "c", "show": "share", "head": "Few drivers", "value": 40, "label": "of the energy", "rest": "Others share the rest", "say": "[1] About forty percent goes to them.", "facts": [["40%", "about 40%"]]},
        {"id": "d", "show": "steps", "head": "In order", "items": [["Name"], ["Test"], ["Build"]], "say": "[1] First name them, [2] then test, [3] then build."},
    ],
}


def film(**change):
    return json.loads(json.dumps({**FILM, **change}))


@pytest.fixture
def project(tmp_path):
    (tmp_path / "script.json").write_text(json.dumps({"title": "", "theme": "neutral", "brand": "", "lang": "en", "speed": 0.92, "gap": 0.3, "tail": 1.0, "scenes": []}))
    (tmp_path / "film.json").write_text(json.dumps(FILM))
    return tmp_path


def test_compile_writes_what_the_engine_reads(project):
    lv_film.compile_film(project, film())
    script = json.loads((project / "script.json").read_text())
    page, claims = (project / "scenes.html").read_text(), json.loads((project / "claims.json").read_text())["claims"]
    assert [s["id"] for s in script["scenes"]] == list("abcd")
    assert script["scenes"][1]["narration"] == "It names the kind. [[m1]]Questions go one way [[m2]]and refunds go another."
    assert page.count("<section") == 4 and 'data-in="@m2"' in page
    assert claims == [{"id": "c-1", "scene": "c", "said": "40%", "on_screen": "", "source": "note", "passage": "about 40%", "verdict": "supported", "note": ""}]
    assert not lv_film.cmd_factcheck(project, script, quiet=True)  # step numbers are drawn by CSS: they are no unproved numbers


@pytest.mark.planted("skills/video-creator/studio/more.py", '"gate": k_gate, ', "")
def test_every_kind_has_a_studio_scene():
    old, new, pages = ((lv_film.HERE / "studio" / f).read_text() for f in ("kinds.py", "more.py", "pages.py"))
    tables = old[old.index("\nKINDS = {") :] + new[new.index("\nMORE = {") :] + pages[pages.index("\nPAGES = {") :]
    assert [k for k in lv_flat.KINDS if f'"{k}": ' not in tables] == ["own"]  # the film itself brings that one


@pytest.mark.planted("skills/video-creator/studio/rooms.py", '"desk": desk, ', "")
def test_the_program_and_blender_know_the_same_rooms_and_travels():
    rooms, more = ((lv_film.HERE / "studio" / f).read_text() for f in ("rooms.py", "more.py"))
    assert [k for k in lv_studio.ROOMS if f'"{k}": ' not in rooms[rooms.index("\nROOMS = {") :]] == []
    assert set(lv_studio.PALETTE["rooms"]) <= set(lv_studio.ROOMS)
    travel = more[more.index("\nTRAVEL = ") :]
    assert [k for k in lv_flat.KINDS if f'"{k}"' in travel and k not in lv_studio.ONE_VIEW] == []


def shown(*kinds):
    return [{"id": f"s{i}", "show": k} for i, k in enumerate(kinds)]


def test_a_long_video_needs_different_pictures():
    good = shown("screen", "flow", "gate", "team", "loop", "road", "flow", "words")
    assert lv_film.variety(good) == []
    assert lv_film.variety(shown(*["cards"] * 7)) == []  # short: the rule does not hold
    faults = lv_film.variety(shown("screen", "cards", "steps", "cards", "gate", "cards", "road", "words"))
    assert len(faults) == 1 and 's5: the third "cards"' in faults[0]
    assert lv_film.variety(shown(*["own"] * 40)) == []  # made for this film: no ready kind repeats
    assert "2 kinds of picture in 8 scenes; use at least 5" in lv_film.variety(shown(*["flow", "gate"] * 4))[-1]


def test_each_chapter_gets_another_room():
    s = shown("screen", "flow", "gate", "team", "loop", "road", "steps", "words")
    at = {x["id"]: {"start": 10.0 * i} for i, x in enumerate(s)}
    rooms = ["studio", "desk", "concrete"]
    assert list(lv_studio.auto_rooms(s, at, rooms).values()) == ["studio"] * 6 + ["desk", "colour"]  # no chapters: after about a minute
    for i, title in ((0, "One"), (2, "Two"), (4, "Three")):
        s[i]["chapter"] = title
    assert list(lv_studio.auto_rooms(s, at, rooms).values()) == ["studio", "studio", "desk", "desk", "concrete", "concrete", "concrete", "colour"]
    assert set(lv_studio.auto_rooms(s[:3], at, ["studio"]).values()) == {"studio"}


def test_the_camera_goes_close_when_there_is_time_to_look():
    x = {"kind": "line", "first": 240, "end": 480, "items": [{}, {}, {}], "marks": {"1": 11.0, "2": 14.0, "3": 15.0}}
    assert lv_studio.cuts(x)[1] == [15.0 - 0.12, 3]  # item 1 comes too soon after the opening, item 2 has one second only
    x["marks"] = {"1": 12.0, "2": 15.0, "3": 16.0}
    assert lv_studio.cuts(x) == [[10.0, 0], [11.88, 1], [14.88, 0]]  # after a close view the whole again, and it stays for the last item
    for change in ({"kind": "road"}, {"kind": "words"}, {"shots": "one"}, {"marks": {"1": 12.0}}):
        assert lv_studio.cuts({**x, **change}) == [[10.0, 0]]
    v = lv_studio.views({**x, "cuts": [[10.0, 0], [12.0, 1]]})
    assert v == [(0.0, 2.0, 0), (2.0, 10.0, 1)]


def one_page(show, items, **more):
    say = " ".join(f"[{i}] word" for i in range(1, len(items) + 1))
    return {"id": "p", "show": show, "head": "H", "say": say, "items": items, **more}


def test_a_ready_page_refuses_what_a_phone_cannot_show():
    good = one_page("settings", [["Training", "on until you turn it off"], ["History", "kept"]], page="ChatGPT personal")
    assert "Training" in lv_flat.section(good, 1)
    for bad, why in (
        ({**good, "page": ""}, 'needs "page"'),
        (one_page("settings", [["A name that is far too long", "x"], ["B", "y"]], page="P"), "too long"),
        (one_page("table", [["A", "1 | 2 | 3 | 4"], ["B", "1"]]), "too long"),
        (one_page("chat", [["You", "a | b | c"], ["AI", "a | b | c"], ["You", "a | b | c"]]), "9 lines are too many"),
        (one_page("chat", [["You", ""], ["AI", "yes"]]), "what they write"),
        (one_page("dates", [["December", "Today"]]), "2026-12-18"),
    ):
        with pytest.raises(lv_flat.FilmError, match=re.escape(why)):
            lv_flat.section(bad, 1)


def test_a_card_may_have_a_real_thing_in_front_of_it():
    good = one_page("choice", [["Personal", "Her own account"], ["Corporate", "Her company seat"]], things=["phone 16:40", "badge Marta"])
    assert "Personal" in lv_flat.section(good, 1)
    for bad in ({**good, "things": ["phone"]}, {**good, "things": ["phone", "robot"]}, one_page("table", [["A", "1"], ["B", "2"]], things=["phone", ""])):
        with pytest.raises(lv_flat.FilmError, match='"things" belongs to "choice"'):
            lv_flat.section(bad, 1)
    T = {"scenes": [{"id": "p", "start": 0.0, "end": 5.0, "cues": {"m1": 1, "m2": 2}}]}
    assert {"16:40", "Marta", "COMPANY"} <= set(lv_studio.words_of(lv_studio.scenes_of({"scenes": [good]}, T, lv_film.items_of)[0]))


def test_the_title_is_away_while_the_camera_is_near(tmp_path):
    np = pytest.importorskip("numpy")
    assert lv_studio.titled(tmp_path, 9.0) is None  # a scene without closer(): the title stays
    np.save(tmp_path / "title.npy", np.array([[0, 2.5], [4, 4.3], [6, 12]], np.float32))  # 0.3 s: nobody reads that, and its fade would start before the film
    assert lv_studio.titled(tmp_path, 9.0) == [(0.0, 2.5), (6.0, 9.0)]


def test_a_tall_thing_beside_the_title_may_reach_the_top():
    """the camera comes nearer when only the corner of the title is free, not the full width of the picture"""
    code = ast.parse((Path(lv_set.__file__).parent.parent / "studio/scenes.py").read_text(encoding="utf-8"))
    fn = next(n for n in code.body if isinstance(n, ast.FunctionDef) and n.name == "room_above")
    space: dict = {"SC": {"title": [0.3, 0.83]}, "FULL": (0.05, 0.95, 0.06, 0.79)}
    exec(compile(ast.Module([fn], []), "scenes.py", "exec"), space)  # noqa: S102  the function alone: the file needs Blender
    up = lambda x, y, free=space["FULL"]: round(space["room_above"]([SimpleNamespace(x=x + k * 0.01, y=y) for k in range(8)], 0, free), 3)  # noqa: E731
    assert (up(0.5, 0.7), up(0.1, 0.7), up(0.28, 0.7)) == (0.23, 0.09, 0.09)
    assert up(0.5, 0.7, (0.1, 0.9, 0.1, 0.85)) == 0.15  # a near view has no title


def test_a_set_that_counts_the_items_from_zero_is_refused():
    """the first Sonnet set of 2026-12-29 did it: every event came one item too early, and no still picture shows that"""
    code = ast.parse((Path(lv_set.__file__).parent.parent / "studio/stage.py").read_text(encoding="utf-8"))
    fn = next(n for n in code.body if isinstance(n, ast.FunctionDef) and n.name == "mark")
    space: dict = {"SC": {"kind": "own"}, "IT": [{}, {}], "AT": {1: 2.5, 2: 4.0}, "T0": 0.0}
    exec(compile(ast.Module([fn], []), "stage.py", "exec"), space)  # noqa: S102  the function alone: the file needs Blender
    assert (space["mark"](1), space["mark"](2)) == (2.5, 4.0)
    for i in (0, 3):
        with pytest.raises(SystemExit, match="counted from 1, and this scene has 2"):
            space["mark"](i)


def test_the_evening_light_starts_and_ends_where_it_must():
    """a light, one number or a colour, keeps its value until second a and has the new one from second b"""
    code = ast.parse((Path(lv_set.__file__).parent.parent / "studio/place.py").read_text(encoding="utf-8"))
    fn = next(n for n in code.body if isinstance(n, ast.FunctionDef) and n.name == "fade_to")
    space: dict = {"F0": 0, "F1": 40, "smooth": lambda k: k, "span": lambda f, a, b: min(1, max(0, (f / 10 - a) / (b - a)))}
    exec(compile(ast.Module([fn], []), "place.py", "exec"), space)  # noqa: S102  the function alone: the file needs Blender
    seen: dict = {}
    lamp = SimpleNamespace(energy=4.0, color=(1.0, 1.0, 0.0))
    lamp.keyframe_insert = lambda name, frame: seen.__setitem__((name, frame), getattr(lamp, name))
    space["fade_to"](lamp, "energy", 2.0, 1, 3)
    space["fade_to"](lamp, "color", (0.0, 1.0, 1.0), 1, 3)
    assert [seen["energy", f] for f in (0, 10, 20, 30, 41)] == [4.0, 4.0, 3.0, 2.0, 2.0]
    assert (seen["color", 10], seen["color", 41]) == ([1.0, 1.0, 0.0], [0.0, 1.0, 1.0])


def test_ready_pages_get_their_words_and_a_look_each():
    F = {"scenes": [{**one_page("table", [["ChatGPT", "Free | Plus"], ["Claude", "Pro"]]), "id": "a"}, {**one_page("switch", [["On", "5 years"], ["Off", "30 days"]], page="Claude", setting="Use my chats | for training"), "id": "b"}]}
    T = {"scenes": [{"id": i, "start": k * 5.0, "end": k * 5.0 + 5, "cues": {"m1": k * 5.0 + 1, "m2": k * 5.0 + 2}} for k, i in enumerate("ab")]}
    a, b = lv_studio.scenes_of(F, T, lv_film.items_of)
    assert (a["look"], b["look"], a["room"], a["cuts"]) == (0, 1, "model", [[0.0, 0]])
    assert lv_studio.words_of(a) == ["ChatGPT", "Free", "Plus", "Claude", "Pro"]
    assert {"Claude", "Use my chats", "for training", "On", "30 days"} <= set(lv_studio.words_of(b))


def test_the_guide_names_every_ready_page():
    guide = (Path(lv_set.__file__).parent.parent / "FILM.md").read_text()
    assert [k for k in lv_flat.PAGE if f"| `{k}` |" not in guide] == []


def test_ready_pages_count_as_quiet_scenes():
    F = story("SSSS", "clear")
    assert "allows 2" in lv_film.rhythm({**F, "scenes": F["scenes"] + [{"id": "p", "show": "chat"}] * 2})[0]
    mixed = story("SSS", "case")
    S, page = mixed["scenes"], {"id": "p", "show": "table"}
    assert lv_film.rhythm({**mixed, "scenes": [S[0], page, page, page, S[1], page, S[2]]}) == []
    assert "fourth quiet" in lv_film.rhythm({**mixed, "scenes": [S[0], page, page, page, page, S[1], S[2]]})[0]
    assert lv_film.rhythm({**mixed, "scenes": [S[0], page, page, page, {"id": "e", "show": "switch"}, page, S[1], S[2]]}) == []


SET = "from stage import *\ndef one():\n    box(1, 1, 1, clay('a', '#fff'), (0, 0, 0))\n    return -20, -10, 25, WIDE\nSCENES = {'a': one}\n"


def story(weights, level="case", **more):
    return {"story": level, "thread": "Anna wants her money back", "scenes": [{"id": f"s{i}", "show": "own", "weight": {"S": "strong", "q": "quiet"}[w]} for i, w in enumerate(weights)], **more}


def test_strong_and_quiet_scenes_change_places():
    assert lv_film.rhythm(story("SqqSqqqS")) == [] == lv_film.rhythm(story("SqqqSS")) == lv_film.rhythm(story("SSSSSS", "film"))
    assert lv_film.rhythm({"scenes": story("qqqqq")["scenes"]}) == []  # a short film is free
    assert "fourth quiet scene in a row" in lv_film.rhythm(story("SqqqqS"))[0]
    assert "first and the last" in lv_film.rhythm(story("qSqqqS"))[0] and "first and the last" in lv_film.rhythm(story("SqqSqq"))[0]
    assert '4 strong scenes of 6; "story": "case" allows 3' in lv_film.rhythm(story("SSqSqS"))[0]
    assert "allows 2" in lv_film.rhythm(story("SqSqqS", "clear"))[0]
    assert '"thread"' in lv_film.rhythm(story("SqqqqS", thread=""))[0] and '"story"' in lv_film.rhythm(story("SqqqqS", "big"))[0]
    bare = story("SqqqqS")
    del bare["scenes"][2]["weight"]
    assert lv_film.rhythm(bare)[0].startswith('scene s2: say "weight"')


def test_the_guide_names_the_parts_that_exist():
    skill = Path(lv_set.__file__).parent.parent
    guide = (skill / "SET.md").read_text()
    for file, start in (("parts.py", "## Parts for words and data"), ("place.py things.py", "## Common things")):
        source = "\n".join((skill / "studio" / name).read_text() for name in file.split())
        made = {n.name: [a.arg for a in n.args.args] for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
        told = {m[1]: m[2] for m in re.finditer(r"`(\w+)\(([^`]*)\)`", guide.split(start)[1].split("\n## ")[0])}
        assert len(told) > 9 and told.keys() - made.keys() == set(), file
        for name, args in told.items():
            assert {a for a in re.findall(r"(\w+)=", args)} <= set(made[name]), name


@pytest.mark.parametrize(
    "line, message",
    [
        ("import os", "line 1: import of os"),
        ("from subprocess import run", "import of subprocess"),
        ("x = open('/etc/hosts').read()", "open is not allowed"),
        ("sys.exit()", "sys is not allowed"),  # stage.py imports it, so a star import would hand it on
        ("bpy.ops.wm.save_as_mainfile(filepath='x')", ".ops is not allowed"),
        ("bpy.data.images.load('/x.png')", ".load is not allowed"),
        ("().__class__", ".__class__ is not allowed"),
        ("from stage import sys as s", "import of sys"),
        ("g = (i for i in ())\nb = g.gi_frame.f_builtins", ".f_builtins is not allowed"),
        ("import kit\nkit.os.remove('x')", ".os is not allowed"),
        ("o = bpy.ops\no.wm.quit_blender()", ".ops is not allowed"),
        ("from bpy import ops as o", "import of bpy"),
        ("import bpy.ops as o", "import of bpy.ops"),
        ("match 1:\n    case int(__class__=c): pass", "match with a class"),
        ("def broken(:", "line 1"),
    ],
)
def test_a_set_may_only_make_shapes(tmp_path, line, message):
    (tmp_path / "set.py").write_text(line + "\n" + SET)
    with pytest.raises(SystemExit, match=re.escape(message)):
        lv_set.checked(tmp_path)


def test_a_set_that_makes_shapes_passes(tmp_path):
    with pytest.raises(SystemExit, match="set.py is missing"):
        lv_set.checked(tmp_path)
    (tmp_path / "set.py").write_text("import math\nimport bpy\n" + SET.replace("    return", "    bpy.ops.mesh.primitive_uv_sphere_add()\n    return"))
    assert lv_set.checked(tmp_path) == (tmp_path / "set.py").read_text()
    (tmp_path / "set.py").write_text(SET.replace("SCENES", "SCENE"))
    with pytest.raises(SystemExit, match="no SCENES"):
        lv_set.checked(tmp_path)


def test_a_changed_set_needs_a_new_drawing_and_a_new_approval(project):
    sc = {"id": "a", "kind": "own", "first": 0, "end": 48, "marks": {}, "items": [], "cuts": [[0.0, 0]]}
    keys, hashes = [], []
    for colour in ("#fff", "#eee"):
        (project / "set.py").write_text(SET.replace("#fff", colour))
        job = {"palette": {}, "sets": [lv_set.checked(project)]}
        keys.append((lv_studio.scene_key(job, sc, (75, 1)), lv_studio.scene_key(job, {**sc, "kind": "flow"}, (75, 1))))
        hashes.append(lv_film.film_hash(project))
    assert keys[0][0] != keys[1][0] and keys[0][1] == keys[1][1]  # a ready kind keeps its frames
    assert hashes[0] != hashes[1]


def test_a_change_of_one_scene_leaves_the_frames_of_the_others_alone():
    code = """from stage import *
RED = "#f00"
def place(): box(1, 1, 1, clay("a", RED), (0, 0, 0))
def one(): place(); return 1, 2, 3, WIDE
def two(): place(); return 4, 5, 6, WIDE
def on_base(f): return lambda: f()
SCENES = {k: on_base(v) for k, v in {"a": one, "b": two}.items()}
"""
    was = {k: lv_set.part(code, k) for k in "ab"}
    for old, new, changed in (("4, 5, 6", "4, 5, 7", "b"), ("#f00", "#e00", "ab"), ("return lambda: f()", "return f", "ab"), ("def two", "# a note\ndef two", ""), ("import *", "import box", "ab"), ("\"b\": two", "\"b\": one", "b")):
        assert "".join(k for k in "ab" if lv_set.part(code.replace(old, new), k) != was[k]) == changed, (old, new)
    unclear = code.replace("{\"a\": one, \"b\": two}", "dict(a=one, b=two)")
    assert lv_set.part(unclear, "a") == unclear


def test_the_check_names_the_error_of_a_scene_that_drew_nothing(tmp_path, monkeypatch, capsys):
    """the empty picture folder of such a scene stopped the check of all scenes with a second error"""
    (tmp_path / "film.json").write_text("{}")
    (tmp_path / "timing.json").write_text("{}")
    (tmp_path / "studio" / "set-a").mkdir(parents=True)
    scene = {"id": "a", "kind": "settings", "first": 0, "end": 90, "marks": {}, "titles": [["t.png"]]}
    monkeypatch.setattr(lv_film, "read_film", lambda d: {})
    monkeypatch.setattr(lv_studio, "prepare", lambda *a: {"scenes": [scene], "labels": {}, "sets": []})
    monkeypatch.setattr(lv_studio, "alone", lambda *a: {})

    def draws_nothing(args):
        Path(args[4]).mkdir()
        return subprocess.CompletedProcess(args, 1, "", "KeyError: 'Not'")

    monkeypatch.setattr(lv_studio, "one_blender", draws_nothing)
    assert lv_set.cmd_set(tmp_path) is False
    assert "FIX a: KeyError: 'Not'" in capsys.readouterr().out


def test_only_real_pictures_leave_the_folder_of_the_set(tmp_path):
    src, out, secret = tmp_path / "src", tmp_path / "out", tmp_path / "secret.jpg"
    lv_studio.take_pictures(src, out)  # nothing drawn: the caller reports that
    src.mkdir()
    secret.write_bytes(b"\xff\xd8 private")
    (src / "00000.jpg").write_bytes(b"\xff\xd8 frame")
    lv_studio.take_pictures(src, out)
    assert [(p.name, p.read_bytes()) for p in out.iterdir()] == [("00000.jpg", b"\xff\xd8 frame")]
    bad = {
        "00001.jpg": lambda p: p.symlink_to(secret),
        "00002.jpg": lambda p: p.hardlink_to(secret),
        "00003.jpg": lambda p: p.write_text("#EXTM3U"),
        "00004.jpg": lambda p: p.mkdir(),
        "key": lambda p: p.write_bytes(b"\xff\xd8"),
    }
    for name, make in bad.items():
        make(src / name)
        with pytest.raises(SystemExit, match=f"{name} is not a picture"):
            lv_studio.take_pictures(src, out)
        (src / name).rmdir() if name == "00004.jpg" else (src / name).unlink()
    assert len(list(out.iterdir())) == 1


def test_only_the_number_files_of_the_program_leave_it_too(tmp_path):
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    for name in ("w00012.npy", "cameras.npy", "runs.npy", "words.npy", "title.npy"):
        (src / name).write_bytes(b"\x93NUMPY data")
    lv_studio.take_pictures(src, out)
    assert len(list(out.iterdir())) == 5
    for name, data in (("other.npy", b"\x93NUMPY"), ("w00013.npy", b"\x80\x04 a pickle"), ("cameras.jpg", b"\x93NUMPY")):
        (src / name).write_bytes(data)
        with pytest.raises(SystemExit, match=f"{name} is not a picture"):
            lv_studio.take_pictures(src, out)
        (src / name).unlink()


def test_every_frame_between_two_drawn_ones_is_made_once_with_the_full_weight():
    made = lv_between.jobs([[0, 12, 24, 35], [50, 57]])
    assert [f for f, _ in made] == [*range(36), *range(50, 58)]
    assert [f for f, w in made if abs(sum(w.values()) - 1) >= 0.01 or not w.keys() <= {0, 12, 24, 35, 50, 57}] == []
    assert {max(w, key=lambda k: w[k]) for f, w in made if 11 < f < 25} == {12, 24}


def test_a_number_file_with_other_content_is_refused(tmp_path):
    np = pytest.importorskip("numpy")
    f = tmp_path / "runs.npy"
    np.save(f, np.zeros((3, 2), np.int32))
    assert lv_between.read(f, (0, 2), np.int32).shape == (3, 2)
    for bad in (np.zeros((3, 3), np.int32), np.zeros((3, 2), np.float64), np.array([[np.inf, 0]], np.float32)):
        np.save(f, bad)
        with pytest.raises(SystemExit, match="not the numbers"):
            lv_between.read(f, (0, 2), np.int32 if bad.dtype != np.float32 else np.float32)
    np.save(f, np.array([{"a": 1}], object), allow_pickle=True)
    with pytest.raises(ValueError, match="pickle"):
        lv_between.read(f, (0, 2), np.int32)


def test_a_moved_camera_moves_the_picture(tmp_path):
    np, cv2 = pytest.importorskip("numpy"), pytest.importorskip("cv2")
    h, w, rows, cols = 144, 256, lv_between.ROWS, lv_between.COLS
    x, y = np.meshgrid((np.arange(cols) + 0.5) / cols * 2 - 1, 1 - (np.arange(rows) + 0.5) / rows * 2)
    # a flat wall that the camera passes: frame f sees the point x at x - 0.01 f
    cams = np.repeat(np.eye(4, dtype=np.float32)[None], 11, 0)
    cams[:, 0, 3] = -0.01 * np.arange(11)
    np.save(tmp_path / "cameras.npy", cams)
    np.save(tmp_path / "runs.npy", np.array([[0, 0], [0, 10]], np.int32))
    wall = lambda f: (127 + 120 * np.sin((np.arange(w) + 0.5) / w * 2 * 9 + 0.09 * f)).astype(np.uint8)  # noqa: E731
    for f in (0, 10):
        cv2.imwrite(str(tmp_path / f"{f:05d}.jpg"), np.repeat(np.repeat(wall(f)[None, :, None], h, 0), 3, 2), [cv2.IMWRITE_JPEG_QUALITY, 98])
        np.save(tmp_path / f"w{f:05d}.npy", np.stack([x + 0.01 * f, y, np.zeros_like(x)], 2).astype(np.float32))
    assert lv_between.fill(tmp_path) == 9
    got = cv2.imread(str(tmp_path / "00005.jpg"))[h // 2, 20:-20, 0].astype(float)
    assert np.abs(got - wall(5)[20:-20]).max() < 6 < np.abs(got - wall(0)[20:-20]).max()
    assert sorted(p.suffix for p in tmp_path.iterdir()) == [".jpg"] * 11


def test_a_calendar_needs_no_list_of_its_days():
    assert lv_set.dates(["table()"]) == []
    out = lv_set.dates(["C = calendar(1, 2, 2027, 4)"])
    assert out[:12][3] == "April" and {"1", "31", "2027"} <= set(out)


def test_words_that_nobody_can_read_are_named():
    rows = [(9, 0, 60, 1, 1), (9, 1, 30, 1, 1), (9, 2, 60, 0.5, 1), (9, 3, 60, 1, 0.8), (9, 4, 60, 0, 1), (5, 1, 10, 0, 0)]
    out = lv_set.unreadable(rows, ["fine", "small", "half", "edge", "gone"], 9)
    assert [o.split('"')[1] for o in out] == ["small", "half", "edge", "gone"]
    near = [*rows, (7, 1, 90, 1, 1), (7, 3, 90, 1, 1)]  # the camera went to these two before
    assert [o.split('"')[1] for o in lv_set.unreadable(near, ["fine", "small", "half", "edge", "gone"], 9)] == ["half", "gone"]
    assert "30 high" in out[0] and "50% covered" in out[1] and "cut off" in out[2] and "not to be seen" in out[3]


def scenes_with(*looks):
    body = "".join(f"def f{i}():\n    {what}\n    return 5, -5, {high}, WIDE\n" for i, (what, high) in enumerate(looks))
    return body + "SCENES = {" + ", ".join(f'"s{i}": f{i}' for i in range(len(looks))) + "}\n"


def test_scenes_that_look_like_one_are_named():
    ids = [f"s{i}" for i in range(4)]
    mixed = scenes_with(("paper(1, 1)", 60), ("page(tablet())", 40), ("paper(1, 1)", 20), ("call(phone(0, 0))", 62))
    assert lv_set.alike([mixed], ids) == []
    papers = lv_set.alike([scenes_with(("paper(1, 1)", 60), ("card(0, 0)", 40), ("lay(paper(1, 1))", 20), ("phone(0, 0)", 62))], ids)
    assert len(papers) == 1 and papers[0].startswith("s0, s1, s2: only paper")
    level = lv_set.alike([scenes_with(("phone(0, 0)", 20), ("paper(1, 1)", 37), ("tablet()", 39), ("paper(1, 1)", 36))], ids)
    assert len(level) == 1 and level[0].startswith("s1, s2, s3: the camera")
    goes = lv_set.alike([scenes_with(("phone(0, 0)", 36), ("closer(1); phone(0, 0)", 36), ("phone(0, 0)", 36))], ids[:3])
    assert goes == []  # the camera goes near: the pictures differ


def test_each_chapter_can_have_its_own_set_file(tmp_path):
    (tmp_path / "set.py").write_text(SET)
    (tmp_path / "set-10.py").write_text(SET.replace("'a'", "'c'"))
    (tmp_path / "set-2.py").write_text(SET.replace("'a'", "'b'"))
    assert [p.name for p in lv_set.files(tmp_path)] == ["set.py", "set-2.py", "set-10.py"]
    texts = [lv_set.checked(tmp_path, p.name) for p in lv_set.files(tmp_path)]
    assert [texts.index(lv_set.whose(texts, s)) for s in ("a", "b", "c", "none")] == [0, 1, 2, 0]
    sc = {"id": "b", "kind": "own", "first": 24, "end": 48, "marks": {}, "cuts": []}
    assert lv_studio.alone({"sets": texts}, sc, 4)["set"] == texts[1]


def test_one_broken_scene_does_not_stop_the_others(tmp_path, monkeypatch):
    done = []
    (tmp_path / "studio").mkdir()

    def fake(args):
        done.append(args[1])
        Path(args[4]).mkdir(parents=True)
        for f in range(0 if args[1] == "bad" else 24):
            (Path(args[4]) / f"{f:05d}.jpg").write_bytes(b"\xff\xd8")
        return subprocess.CompletedProcess(args, 0, "KeyError: a word", "")

    monkeypatch.setattr(lv_studio, "one_blender", fake)
    scenes = [{"id": i, "kind": "flow", "first": 0, "end": 24, "marks": {}, "cuts": []} for i in ("bad", "good", "last")]
    with pytest.raises(SystemExit, match="scene bad: Blender drew 0 of 24 frames"):
        lv_studio.draw(tmp_path, {"palette": {}, "sets": [], "scenes": scenes}, (75, 1, 4))
    assert sorted(done) == ["bad", "good", "last"] and (tmp_path / "studio" / "f75-last" / "key").exists()


def test_a_blender_that_macos_holds_back_stops_with_the_reason(tmp_path, monkeypatch):
    b = tmp_path / "blender"
    b.write_text("#!/bin/sh\nexec sleep 20\n")
    b.chmod(0o755)
    monkeypatch.setattr(lv_studio, "BLENDER", [b])
    monkeypatch.setattr(lv_studio, "START_S", 0.3)
    lv_studio.blender.cache_clear()
    with pytest.raises(SystemExit, match="click Open"):
        lv_studio.blender()


@pytest.mark.skipif(not Path(lv_studio.JAIL).exists(), reason="the sandbox is a part of macOS")
def test_the_jail_lets_a_set_write_in_a_temporary_folder_only(tmp_path, monkeypatch):
    home, film = tmp_path / "home", tmp_path / "home" / "film"
    out, beside = tmp_path / "run", film / "studio" / "beside.txt"
    out.mkdir()
    beside.parent.mkdir(parents=True)
    (film / "words").write_text("words\n")
    (home / "key").write_text("key\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(lv_studio, "blender", lambda: "/bin/bash")
    monkeypatch.setattr(lv_studio.tempfile, "gettempdir", lambda: str(tmp_path / "t" / "T"))
    with socket.create_server(("127.0.0.1", 0)) as s:
        tries = """{ echo x > "$1/a"; } && echo inside; { echo x > "$2"; } && echo beside
        { : 3<>"/dev/tcp/127.0.0.1/$3"; } && echo network
        read -r a < "$4/film/words" && echo "$a"; read -r a < "$4/key" && echo "$a"; /bin/echo program"""
        run = ["/bin/bash", "-c", tries, "tries", str(out), str(beside), str(s.getsockname()[1]), str(home)]
        free, shut = (subprocess.run([*first, *run], capture_output=True, text=True, check=False) for first in ([], lv_studio.jail(out, film)))
        assert (free.returncode, free.stdout.split()) == (0, ["inside", "beside", "network", "words", "key", "program"]), free.stderr
        assert (shut.returncode > 0, shut.stdout.split()) == (True, ["inside", "words"]), shut.stderr


@pytest.mark.skipif(not Path(lv_studio.JAIL).exists(), reason="the sandbox is a part of macOS")
def test_the_jail_does_not_let_a_set_put_a_link_in_place_of_its_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(lv_studio, "blender", lambda: "/bin/zsh")
    monkeypatch.setattr(lv_studio.tempfile, "gettempdir", lambda: str(tmp_path / "t" / "T"))
    run = tmp_path / "run"
    (run / "a").mkdir(parents=True)
    swap = ["/bin/zsh", "-fc", 'zmodload zsh/files; rmdir "$1/a" && echo inside; rmdir "$1" && ln -s / "$1" && echo link', "swap", str(run)]
    shut = subprocess.run([*lv_studio.jail(run, tmp_path / "film"), *swap], capture_output=True, text=True, check=False)
    assert (shut.returncode > 0, shut.stdout.split(), run.is_symlink()) == (True, ["inside"], False), shut.stderr


def test_a_scene_in_the_own_place_stands_on_the_empty_table():
    F = {"scenes": [{"id": "a", "show": "own", "weight": "quiet", "head": "H", "items": [["A"], ["B"]], "words": ["Desk"], "say": "[1] a [2] b"}]}
    t = {"scenes": [{"id": "a", "start": 0, "end": 9, "cues": {"m1": 2.5, "m2": 5.5}}]}
    (sc,) = lv_studio.scenes_of(F, t, lv_film.items_of, ["desk"])
    assert (sc["room"], sc["cuts"]) == ("model", [[0.0, 0]])  # one quiet view: the scene itself decides what is near
    assert sc["weight"] == "quiet"  # the camera needs it: a quiet scene stays large
    assert lv_studio.words_of(sc) == ["Desk", "A", "B"]
    assert lv_set.moments(sc, 24) == [24, 160, 208]


@pytest.mark.parametrize("path, md5, message", [("../../evil.sh", "0cc175b9c0f1b6a831c399e269772661", "leads outside"), ("a.bin", "00", "damaged")])
def test_a_downloaded_object_stays_in_its_folder_and_is_complete(tmp_path, monkeypatch, path, md5, message):
    listing = {"gltf": {"1k": {"gltf": {"url": "https://x/m.gltf", "md5": "0cc175b9c0f1b6a831c399e269772661", "include": {path: {"url": "https://x/a", "md5": md5}}}}}}
    monkeypatch.setattr(lv_assets, "HOME", tmp_path / "assets")
    monkeypatch.setattr(lv_assets, "_get", lambda url: json.dumps(listing).encode() if "/files/" in url else b"a")
    with pytest.raises(SystemExit, match=message):
        lv_assets.asset("thing")
    assert not (tmp_path / "assets" / "thing").exists() and not (tmp_path / "evil.sh").exists()


@pytest.mark.parametrize(
    "scene, message",
    [
        ({"id": "x", "show": "pie", "say": "Hi."}, "no picture kind 'pie'"),
        ({"id": "x", "show": "steps", "head": "H", "items": [["A"], ["B"]], "say": "[1] Only one."}, r"no mark \[2\]"),
        ({"id": "x", "show": "cards", "head": "H", "items": [["zebra", "A"], ["tool", "B"]], "say": "[1] a [2] b"}, "no icon 'zebra'"),
        ({"id": "x", "show": "bars", "head": "H", "items": [["A", 1]], "say": "[1] a"}, "takes 2 to 4 items"),
        ({"id": "x", "show": "number", "head": "H", "label": "l", "say": "a"}, 'needs "value"'),
        ({"id": "x", "show": "title", "head": "H"}, '"say" is missing'),
    ],
)
def test_a_wrong_scene_names_the_fix(project, scene, message):
    with pytest.raises(SystemExit, match=message):
        lv_film.compile_film(project, film(scenes=[scene]))


@pytest.mark.planted("skills/video-creator/scripts/lv_flat.py", "if name not in ICONS and name not in REAL:", "if name not in ICONS:")
def test_cards_and_titles_take_photographed_objects(project):
    cards = {"id": "x", "show": "cards", "head": "H", "items": [["toolbox", "A"], ["lock", "B"]], "say": "[1] a [2] b"}
    lv_film.compile_film(project, film(look="studio", scenes=[{"id": "t", "show": "title", "icon": "compass", "head": "H", "say": "a"}, cards]))


def test_a_studio_title_needs_an_icon(project):
    f = film(look="studio")
    del f["scenes"][0]["icon"]
    with pytest.raises(SystemExit, match="scene a"):
        lv_film.compile_film(project, f)


def fake_voice(d, full=False):
    """timing.json as narrate makes it, for a voice that says 3 words a second at speed 1"""
    s, t, out = json.loads((d / "script.json").read_text()), 0.0, []
    for sc in s["scenes"]:
        start, words = t, len(lv_film.re.sub(r"\[\[\w+\]\]", "", sc["narration"]).split())
        voice = words / 3 / s["speed"]
        cues = {m: start + 0.45 + voice * i / 4 for i, m in enumerate(lv_film.re.findall(r"\[\[(\w+)\]\]", sc["narration"]), 1)}
        t = start + 0.45 + voice + sc.get("tail", 1.0)
        out.append({"id": sc["id"], "start": start, "end": t, "cues": cues, "words": words, "wpm": 0, "sentences": [{"start": start + 0.45, "end": start + 0.45 + voice}]})
    (d / "timing.json").write_text(json.dumps({"duration": t, "scenes": out, "captions": []}))


def test_the_repair_finds_the_pace_and_the_hold(project, monkeypatch):
    calls = []
    monkeypatch.setattr(lv_film, "cmd_narrate", lambda d: (calls.append(1), fake_voice(d)))
    long = film(look="studio")
    for s in long["scenes"]:
        s["say"] += " This sentence only makes the scene long enough for a normal pace of the voice in the film."
    lv_film.compile_film(project, long)
    left = lv_film.fit_timing(project)
    t = json.loads((project / "timing.json").read_text())
    assert [i for i in left if i["level"] == "FAIL"] == []
    assert 130 <= round(sum(s["words"] for s in t["scenes"]) / t["duration"] * 60) <= 145
    assert len(calls) <= 4
    assert lv_film.SPEED[0] <= json.loads((project / "script.json").read_text())["speed"] <= lv_film.SPEED[1]


def test_no_final_video_without_the_owner(project, monkeypatch, capsys):
    monkeypatch.setattr(lv_film, "compile_film", lambda *a: pytest.fail("a gate was open"))
    assert not lv_film.cmd_make(project) and "no draft" in capsys.readouterr().out
    (project / "draft").mkdir()
    (project / "draft" / "film.sha").write_text(lv_film.film_hash(project))
    assert not lv_film.cmd_make(project) and "not approved" in capsys.readouterr().out
    (project / "draft" / "approved.txt").write_text("0123 the operator: yes\n")  # an approval of an earlier version
    assert not lv_film.cmd_make(project) and "earlier version" in capsys.readouterr().out
    (project / "film.json").write_text(json.dumps(film(title="Changed")))
    assert not lv_film.cmd_make(project, approved_by="the operator: yes") and "no draft" in capsys.readouterr().out


def test_every_word_on_an_object_gets_a_picture():
    t = {"scenes": [{"id": s["id"], "start": i, "end": i + 1, "cues": {"m1": i + 0.5}} for i, s in enumerate(FILM["scenes"])]}
    scenes = {s["id"]: s for s in lv_studio.scenes_of(FILM, t, lv_film.items_of)}
    assert lv_studio.words_of(scenes["b"]) == ["Router", "Message", "Questions", "Answer", "Refunds"]
    assert lv_studio.words_of(scenes["d"]) == ["Name", "Test", "Build"]
    assert (scenes["b"]["first"], scenes["b"]["end"], scenes["b"]["marks"]) == (24, 48, {"1": 1.5})


def test_a_scene_keeps_its_frames_when_only_an_earlier_one_changes():
    a = {"id": "b", "kind": "flow", "first": 24, "end": 48, "marks": {"1": 1.5}, "items": [], "cuts": [[1.0, 0], [1.4, 1]]}
    job = {"palette": {}, "samples": 12}
    moved = {**a, "first": 72, "end": 96, "marks": {"1": 3.5}, "cuts": [[3.0, 0], [3.4, 1]]}
    assert lv_studio.scene_key(job, a, (75, 1)) == lv_studio.scene_key(job, moved, (75, 1))
    assert lv_studio.scene_key(job, a, (75, 1)) != lv_studio.scene_key(job, {**a, "marks": {"1": 1.6}}, (75, 1))


def test_the_review_page_shows_words_facts_and_no_markup(tmp_path, monkeypatch):
    monkeypatch.setattr("lv_draft_page.subprocess.run", lambda c, check: (tmp_path / "sheet.jpg" if "tile" in str(c) else tmp_path / str(c[-1]).split("/")[-1]).write_bytes(b"x"))
    (tmp_path / "draft.mp4").write_bytes(b"x")
    f = film()
    f["scenes"][0].update(chapter="One", check={"ask": "Yes <or> no?", "options": ["Yes", "No"], "right": 2, "why": "Because."})
    write_page(tmp_path, f, {"scenes": [{"id": s["id"], "start": i, "end": i + 1} for i, s in enumerate(f["scenes"])]}, tmp_path)
    page = (tmp_path / "index.html").read_text()
    assert "Yes &lt;or&gt; no?" in page and "<li>No <b>(right)</b></li>" in page
    assert "Sort &lt;first&gt;" in page and "about 40%" in page and "[1]" not in page and page.count("<textarea id=") == 4


@pytest.mark.planted("skills/video-creator/scripts/lv_draft_page.py", "zip(a, b)) > LIMIT", "zip(a, b)) > 999")
def test_the_next_draft_page_marks_what_changed_since_the_owner_saw_one(tmp_path, monkeypatch):
    """2026-12-29: old and new pages were built by hand ten times so that the owner could see what changed"""
    o, look = tmp_path / "draft", {"n": 0}
    o.mkdir()
    (o / "draft.mp4").write_bytes(b"x")
    at = {"scenes": [{"id": s["id"], "start": i, "end": i + 1} for i, s in enumerate(FILM["scenes"])]}
    ids = [s["id"] for s in FILM["scenes"]]

    def ffmpeg(c, **kw):  # the second scene gets another picture in the second drawing
        if "rawvideo" in c:
            return SimpleNamespace(stdout=Path(c[4]).read_bytes())
        name = Path(c[-1]).name
        (o / name.replace("%d", "")).write_bytes(bytes([10, 10 + 90 * (name == "s2.jpg") * look["n"]]))

    monkeypatch.setattr("lv_draft_page.subprocess.run", ffmpeg)
    page = lambda film: write_page(tmp_path, film, at, o) or (o / "index.html").read_text()  # noqa: E731
    assert "draft that you saw" not in page(FILM)
    keep_seen(tmp_path)
    assert "No scene changed since the draft that you saw" in page(FILM)
    look["n"] = 1
    other = {**FILM, "scenes": [{**s, "say": s["say"] + " More."} if s["id"] == ids[2] else s for s in FILM["scenes"]]}
    for _ in range(2):  # a draft that the owner did not see does not become the one to compare with
        got = page(other)
        assert f'scenes <a href="#at-{ids[1]}">2</a>, <a href="#at-{ids[2]}">3</a>.' in got
        assert got.count("<b>Other picture</b>") == got.count("<b>Other words</b>") == got.count(" before\">") == 1


def test_a_second_language_comes_after_the_approval(project, monkeypatch):
    before = lv_film.film_hash(project)
    say = {i: f"Texto {i}." for i in "abcd"}
    f = film(dubs={"es": {"say": say, "say_as": {"cuarenta": "40"}}})
    (project / "film.json").write_text(json.dumps(f))
    assert lv_film.film_hash(project) == before
    monkeypatch.setattr(lv_film, "cmd_lang", lambda d, x: ((d / x).mkdir(), (d / x / "script.json").write_text((d / "script.json").read_text())))
    lv_film.compile_film(project, f)
    es = json.loads((project / "es" / "script.json").read_text())
    assert [s["narration"] for s in es["scenes"]] == list(say.values()) and es["caption_replace"] == {"cuarenta": "40"}
    with pytest.raises(SystemExit, match="no text for scene d"):
        lv_film.compile_film(project, film(dubs={"es": {"say": {i: "x" for i in "abc"}}}))


def test_a_pack_colours_the_studio(tmp_path, monkeypatch):
    (tmp_path / "acme.css").write_text(":root{--accent:#ab12cd}")
    (tmp_path / "acme.json").write_text(json.dumps({"studio": {"rest": "#ffffff"}}))
    monkeypatch.setattr(lv_studio.lv_theme, "choose", lambda d: lv_studio.lv_theme.find(str(tmp_path / "acme.css")))
    p = lv_studio.palette(tmp_path)
    assert (p["accent"], p["kinds"][0], p["rest"], p["ground"]) == ("#ab12cd", "#ab12cd", "#ffffff", lv_studio.PALETTE["ground"])
    (tmp_path / "acme.json").write_text(json.dumps({"studio": {"colour": "#ffffff"}}))
    with pytest.raises(SystemExit, match="colour"):
        lv_studio.palette(tmp_path)


def test_a_file_name_never_leaves_the_project(project, tmp_path):
    f = film()
    f["scenes"][0]["id"] = "../up"
    (project / "film.json").write_text(json.dumps(f))
    with pytest.raises(lv_film.FilmError, match="names files"):
        lv_film.read_film(project)
    with pytest.raises(SystemExit, match="leads outside"):
        lv_studio.put(project / "studio", "../../x.txt", "x")


@pytest.mark.parametrize("file", ["../secret.png", "/etc/hosts", "https://example.com/a.png", "assets/missing.png"])
def test_a_picture_comes_only_from_the_project(project, file):
    (project.parent / "secret.png").write_bytes(b"x")
    f = film()
    f["scenes"].append({"id": "e", "show": "figure", "head": "H", "file": file, "credit": "C", "say": "See this."})
    (project / "film.json").write_text(json.dumps(f))
    with pytest.raises(lv_film.FilmError, match="not a picture in the project"):
        lv_film.read_film(project)


def test_a_language_code_is_no_path(project):
    (project / "film.json").write_text(json.dumps(film(dubs={"../es": {"say": {}}})))
    with pytest.raises(lv_film.FilmError, match="language code"):
        lv_film.read_film(project)


def test_a_picture_of_the_project_and_known_languages_pass(project):
    (project / "assets").mkdir()
    (project / "assets" / "a.png").write_bytes(b"x")
    f = film(dubs={"es": {}, "pt-PT": {}})
    f["scenes"].append({"id": "e", "show": "figure", "head": "H", "file": "assets/a.png", "credit": "C", "focus": [[10, 20.5, 30, 40]], "say": "[1] See this."})
    (project / "film.json").write_text(json.dumps(f))
    assert "left:10%;top:20.5%" in lv_flat.section(lv_film.read_film(project)["scenes"][-1], 5)


def test_a_focus_box_holds_only_numbers():
    with pytest.raises(lv_film.FilmError, match="as numbers"):
        lv_flat.section({"id": "e", "show": "figure", "head": "H", "file": "a.png", "credit": "C", "focus": [['0"><script>', 1, 2, 3]], "say": "[1] See."}, 1)


@pytest.mark.planted("skills/video-creator/studio/objects.py", "for f in (car, charger,", "for f in (cart, charger,")
def test_the_models_and_the_icons_have_the_same_names():
    code = (lv_film.HERE / "studio" / "objects.py").read_text()
    names = [x.strip() for x in code.split("for f in (")[1].split(")}")[0].split(",")]
    assert set(names) <= set(lv_flat.ICONS)


def test_every_scene_that_breaks_a_limit_is_named_at_once(project):
    f = film()
    for s in f["scenes"][:2]:
        s.update(show="table", head="A head", say="[1] One. [2] Two.", items=[["A name that is much too long for a table", "x"], ["b", "y"]])
    with pytest.raises(lv_film.FilmError) as e:
        lv_film.compile_film(project, f)
    assert re.findall(r"scene (\w+): item 1 is too long", str(e.value)) == ["a", "b"]


def test_one_drawing_names_every_word_that_film_json_does_not_list():
    path = Path(lv_film.__file__).parent.parent / "studio" / "words.py"
    spec = importlib.util.spec_from_file_location("words", path)
    assert spec and spec.loader
    words = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(words)
    w = words.Words({"Known": {"ratio": 2, "file": "k.png"}})
    assert w["Known"]["ratio"] == 2 and w.fault("a") == ""
    for text in ("Contacts", "555 0100", "Contacts"):
        assert w[text]["ratio"] > 0 and text in list(w)
    assert '["Contacts", "555 0100"]' in w.fault("callback") and "scene callback" in w.fault("callback")
