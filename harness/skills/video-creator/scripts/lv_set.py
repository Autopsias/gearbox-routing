"""The film's own place and objects: DIR/set.py, written by a model for this content (SET.md) and run inside Blender.

checked(DIR) refuses a set that reaches for more than shapes: the text of a source can carry instructions to the model that wrote it.
That check finds mistakes and plain attempts; the wall is the sandbox around Blender (lv_studio.jail): no network, no other program, no
writing outside a temporary folder.
cmd_set(DIR) draws each own scene at its start, at each stop of the camera and at its end, all on one sheet, so the one who writes the set can look at it."""

import ast
import calendar
import json
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import lv_between
from lv_deps import dep
from lv_flat import PAGE

MODULES = {"math", "random", "bpy", "mathutils", "kit", "stage", "objects", "parts", "things"}
# kit and stage import some of these for themselves, so "from stage import *" would hand them on
NAMES = {"open", "exec", "eval", "compile", "input", "breakpoint", "globals", "locals", "vars", "getattr", "setattr", "delattr", "os", "sys", "json", "subprocess", "importlib", "shutil", "socket", "Path"}
OPS = {"mesh", "curve", "surface", "object"}  # the parts of bpy.ops that make shapes
HIDDEN = ("_", "f_", "gi_", "tb_", "cr_", "ag_")  # a frame of a generator or an error leads to every name of the program
BPY = {"app", "utils", "msgbus", "libraries", "texts", "handlers", "driver_namespace", "driver_add", "expression", "filepath", "modules", "load", "save", "save_render"}


def faults(code):
    """What a set may not do, as "line N: ..."."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"line {e.lineno}: {e.msg}"]
    out = []
    shapes = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in OPS}  # bpy.ops.mesh: the "bpy.ops" in it
    for n in ast.walk(tree):
        bad = None
        if isinstance(n, ast.Import):
            bad = next((f"import of {a.name}" for a in n.names if a.name not in MODULES), None)
        elif isinstance(n, ast.ImportFrom):
            whole = n.level or n.module not in MODULES - {"bpy"}  # "from bpy import ops" would hide what it reaches
            bad = f"import of {n.module}" if whole else next((f"import of {a.name}" for a in n.names if a.name in NAMES or a.name.startswith("_")), None)
        elif isinstance(n, ast.Name) and (n.id in NAMES or n.id.startswith("__")):
            bad = n.id
        elif isinstance(n, ast.Attribute):
            ops = n.attr == "ops" and id(n) not in shapes
            bad = f".{n.attr}" if ops or n.attr in NAMES | BPY or n.attr.startswith(HIDDEN) else None
        elif isinstance(n, ast.MatchClass):  # case x(__class__=c) reads an attribute without a dot
            bad = "match with a class"
        if bad:
            out.append(f"line {getattr(n, 'lineno', 0)}: {bad} is not allowed in a set")
    if not out and not any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SCENES" for t in n.targets) for n in tree.body):
        out.append('no SCENES = {"scene id": function} at the end of the file')
    return out


def files(d):
    """set.py, then set-2.py, set-3.py ...: one for each chapter, so that several helpers can write at the same time"""
    return [Path(d) / "set.py", *sorted(Path(d).glob("set-[0-9]*.py"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))]


def checked(d, name="set.py"):
    """The text of a set file. Blender runs exactly this text, not the file, so nothing can change between the check and the drawing."""
    p = (Path(d) / name).resolve()
    if not p.is_file():
        raise SystemExit(f'{p} is missing: a scene with "show": "own" needs the place of this film (SET.md)')
    code = p.read_text(encoding="utf-8")
    if bad := faults(code):
        raise SystemExit(f"{name}: " + "\n        ".join(bad[:10]))
    return code


def table_in(code):
    """{scene id: name of its function} from SCENES"""
    n = next((n.value for n in ast.parse(code).body if isinstance(n, ast.Assign) and "SCENES" in _names(ast.Tuple(n.targets))), None)
    rows = [(k, v) for d in ast.walk(n) if isinstance(d, ast.Dict) for k, v in zip(d.keys, d.values)] if n else []
    return {k.value: v.id if isinstance(v, ast.Name) else "" for k, v in rows if isinstance(k, ast.Constant)}


def whose(texts, sid):
    """the set file that makes scene sid; the first one when no file names it"""
    return next((t for t in texts if sid in table_in(t)), texts[0])


def _names(node, without=()):
    """The names that a piece of code uses, leaving out the pieces in without."""
    out, todo = set(), [node]
    while todo:
        n = todo.pop()
        if not any(n is w for w in without):
            out |= {n.id} if isinstance(n, ast.Name) else set()
            todo += ast.iter_child_nodes(n)
    return out


def part(code, sid):
    """What scene sid can reach in the set, as text: a change of another scene leaves its frames alone. The whole file when that is not clear."""
    body = ast.parse(code).body
    makes = [{n.name} if isinstance(n, (ast.FunctionDef, ast.ClassDef)) else _names(ast.Tuple(n.targets)) if isinstance(n, ast.Assign) else set() for n in body]
    table = next((n for n, m in zip(body, makes) if "SCENES" in m), None)
    rows = [v for d in ast.walk(table) if isinstance(d, ast.Dict) for k, v in zip(d.keys, d.values) if isinstance(k, ast.Constant)] if table else []
    mine = [v for d in ast.walk(table) if isinstance(d, ast.Dict) for k, v in zip(d.keys, d.values) if isinstance(k, ast.Constant) and k.value == sid] if table else []
    if len(mine) != 1:
        return code
    others = [v for v in rows if v is not mine[0]]
    used = _names(table, others)
    keep, grew = [not m for m in makes], True  # imports and loose lines always count
    for n, k in zip(body, keep):
        used |= _names(n) if k else set()
    while grew:
        grew = False
        for i, n in enumerate(body):
            if not keep[i] and n is not table and makes[i] & used:
                keep[i] = grew = True
                used |= _names(n)
    return "\n".join([ast.dump(n) for n, k in zip(body, keep) if k] + [ast.dump(mine[0]), " ".join(sorted(_names(table, rows)))])


def words_in(texts):
    """every text that stands in the set files: the names of real objects and surfaces are among them (lv_assets.py has the list)"""
    return {n.value for t in texts for n in ast.walk(ast.parse(t)) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def place_in(code):
    """PLACE of a set file: the table, the wall and the light that the ready pages of the film share with its own scenes; {} without one"""
    v = next((n.value for n in ast.parse(code).body if isinstance(n, ast.Assign) and "PLACE" in _names(ast.Tuple(n.targets))), None)
    rows = [(k.arg, k.value) for k in v.keywords] if isinstance(v, ast.Call) else [(getattr(k, "value", None), x) for k, x in zip(v.keys, v.values)] if isinstance(v, ast.Dict) else []
    return {k: x.value for k, x in rows if k in ("top", "light", "wall") and isinstance(x, ast.Constant) and isinstance(x.value, str)}


def give_place(scenes, texts):
    """a ready page stands in the place of the own scene before it; the pages before the first own scene in the place of that one"""
    now = next((s["id"] for s in scenes if s["kind"] == "own"), None)
    for s in scenes if texts and now else []:
        now = s["id"] if s["kind"] == "own" else now
        if s["kind"] in PAGE and (p := place_in(whose(texts, now))):
            s["place"] = p


def dates(texts):
    """What a calendar() of things.py prints: nobody has to list the days in film.json"""
    text = "\n".join(texts)
    return [*map(calendar.month_name.__getitem__, range(1, 13)), *map(str, range(1, 32)), *"MTWFS", *sorted(set(re.findall(r"\b20\d\d\b", text)))] if "calendar(" in text else []


def moments(sc, fps):
    """Three frames that say most (with closer() Blender draws each place that the camera goes to in place of the middle one): just after the start, after the middle item, before the end."""
    n, marks = sc["end"] - sc["first"], sorted(sc["marks"].values())
    return sorted({min(fps, n - 1), min(n - 1, int((marks[len(marks) // 2] - sc["first"] / fps + 1.2) * fps)) if marks else n // 2, max(0, n - 8)})


SMALL = 46  # height of a printed line in a picture of 1080 lines; on a phone held upright it is 9 pixels high
PAPERS = {"paper", "document", "card", "note", "notepad", "calendar", "desk_calendar", "sheet"}
OTHER = {"laptop", "tablet", "phone", "folder", "book", "display", "box", "cyl", "prism", "lathe", "rbox", "ribbon", "wire", "model", "thing"}  # a screen, or an object of the film


def unreadable(rows, words, last):
    """What a viewer cannot read, from the numbers that Blender measured: too small, covered, cut off. A word counts as it stands in the last
    picture, or as the camera shows it on its way there: closer() goes to one line and leaves the others."""
    out, good = [], {int(i) for _, i, high, free, inside in rows if inside >= 0.99 and free >= 0.95 and high >= SMALL}
    for f, i, high, free, inside in rows:
        if int(f) != last or int(i) in good:
            continue
        if inside < 0.99:
            out.append(f'"{words[int(i)]}" is cut off by the edge of the picture')
        elif not free:
            out.append(f'"{words[int(i)]}" is not to be seen at the end: right only when the viewer needs it no more')
        elif free < 0.95:
            out.append(f'"{words[int(i)]}" is {round(100 * (1 - free))}% covered')
        elif high < SMALL:
            out.append(f'"{words[int(i)]}" is {high:.0f} high, {SMALL} is the least: bigger print, a nearer view or a higher camera')
    return out


def title_lost(picture, title):
    """the contrast of the title with what lies behind it, when that is too low to read; else None"""
    np, cv = dep("numpy"), dep("cv2")
    t = cv.imread(str(title), cv.IMREAD_UNCHANGED)
    p = cv.resize(cv.imread(str(picture)), (t.shape[1], t.shape[0]), interpolation=cv.INTER_AREA)
    solid = t[..., 3] > 200
    if not solid.any():
        return None
    ys, xs = np.nonzero(solid)

    def light(c):  # relative luminance, blue green red
        c = c.reshape(-1, 3).astype(np.float32) / 255
        return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4) @ np.array([0.0722, 0.7152, 0.2126], np.float32)

    ink, back = float(np.median(light(t[..., :3][solid]))), light(p[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1])
    worst = min((max(ink, float(b)) + 0.05) / (min(ink, float(b)) + 0.05) for b in np.percentile(back, (3, 97)))
    return round(worst, 1) if worst < 4.5 else None


def _looks(code):
    """{scene id: (only paper on a table, height of the camera; None when the camera goes from the place to a line)}"""
    made = {n.name: n for n in ast.parse(code).body if isinstance(n, ast.FunctionDef)}

    def uses(name, before=()):
        n = _names(made[name])
        return n | {x for m in n & made.keys() - {name, *before} for x in uses(m, (*before, name))}

    out = {}
    for sid, name in table_in(code).items():
        if name in made:
            back = [r.value.elts[2].value for r in ast.walk(made[name]) if isinstance(r, ast.Return) and isinstance(r.value, ast.Tuple) and len(r.value.elts) == 4 and isinstance(r.value.elts[2], ast.Constant)]
            out[sid] = (bool(uses(name) & PAPERS) and not uses(name) & OTHER, back[-1] if back and "closer" not in uses(name) else None)
    return out


def alike(texts, ids):
    """What makes a film look like one long picture: three scenes in a row that are only paper on a table or that have the
    same camera height."""
    says = ("only paper on a table in every one. Show a screen, an object or an event", "the camera has the same height in every one. Change it by 15 degrees or more, or let closer() go to a line")
    out, runs, all_ = [], {0: [], 1: []}, {k: x for t in texts for k, x in _looks(t).items()}
    for i in [*ids, None]:
        paper, high = all_.get(i, (False, None))
        for k, goes_on in ((0, paper), (1, bool(high is not None and runs[1] and abs(high - all_[runs[1][0]][1]) < 7))):
            if not goes_on and len(runs[k]) > 2:
                out.append(f"{', '.join(runs[k])}: {says[k]}")
            runs[k] = [*runs[k], i] if goes_on else [i] if (paper, high is not None)[k] else []
    return out


def under_pages(places):
    """what is wrong with the table under the ready pages of a film"""
    if {} in places:
        return ['the ready pages stand on a table of their own: put PLACE = dict(top="...", light="...", wall="...") in set.py, then they belong to this film']
    if white := sorted({p["top"] for p in places if str(p.get("top")).startswith("white")}):
        return [f'the paper of the ready pages is white and so is the top "{white[0]}" of PLACE: choose ash, pale boards or steel, then the paper stands out']
    return []


def sheet(d, rows):
    """DIR/set.jpg from the small pictures, four in a row; None is an empty place"""
    if not rows:
        return
    lst, grey = d / "studio" / "set.txt", d / "studio" / "none.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=0x808080:s=640x360", "-frames:v", "1", str(grey)], check=True)
    rows = [p or grey for p in rows]
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in rows))  # single-writer: one project, one session
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-vf", f"tile=4x{-(-len(rows) // 4)}", "-frames:v", "1", "-q:v", "3", str(d / "set.jpg")], check=True)
    print("SHEET", d / "set.jpg", file=sys.stdout)


def with_title(out, title, st):
    """the small pictures of one scene for the sheet, with the title where the film shows it, and the worst contrast of the title if it is too low"""
    when = [(0, 1e9)] if (t := st.titled(out, 1e9)) is None else t
    small, lows = [], []
    for g in sorted(out.glob("*.jpg")):  # none after an error in the scene: the FIX line says it
        small.append(g.with_suffix(".png"))
        if any(a <= int(g.stem) / st.FPS <= b for a, b in when):
            lows.append(title_lost(g, title))
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(g), "-i", title, "-filter_complex", "[1]scale=960:-2[a];[0][a]overlay,scale=640:-2", str(small[-1])], check=True)
        else:  # the camera is near: no title
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(g), "-vf", "scale=640:-2", str(small[-1])], check=True)
    return small, min(filter(None, lows), default=None)


def cmd_set(d, only=()):
    """DIR/set.jpg: a row for each scene. The voice comes first: a set moves on the words. True when every scene was drawn."""
    import lv_film
    import lv_studio as st

    d = Path(d)
    F, T = lv_film.read_film(d), d / "timing.json"
    if not T.is_file() or T.stat().st_mtime < (d / "film.json").stat().st_mtime:
        lv_film.compile_film(d, F)
        if bad := lv_film.report(lv_film.fit_timing(d)):
            print(f"{len(bad)} fault(s) of the voice or the times: correct film.json")
    job, ok, rows, notes = st.prepare(d, F, lv_film.items_of), True, [], []
    o = d / "studio"
    own = [s for s in job["scenes"] if s["kind"] in {"own", *PAGE}]  # the ready pages too: the design review sees all of them

    def three(sc):
        """the test pictures of one scene; two scenes are drawn at once, as in the final film"""
        out = o / f"set-{sc['id']}"
        (o / f"one-{sc['id']}.json").write_text(json.dumps(st.alone(job, sc, 6)))  # single-writer: one project, one session # path-contained: read_film allows only [a-z0-9-] in an id
        shutil.rmtree(out, ignore_errors=True)
        return st.one_blender([str(o / f"one-{sc['id']}.json"), sc["id"], "50", "1", str(out), ",".join(map(str, moments(sc, st.FPS)))])

    todo = [s for s in own if not only or s["id"] in only]
    with ThreadPoolExecutor(st.SLOTS) as ex:
        runs = dict(zip([s["id"] for s in todo], ex.map(three, todo)))
    for sc in own:
        out = o / f"set-{sc['id']}"
        if sc["id"] in runs:
            frames, r = moments(sc, st.FPS), runs[sc["id"]]
            if (out / "words.npy").is_file():
                notes += [f"{sc['id']}: {x}" for x in unreadable(lv_between.read(out / "words.npy", (0, 5), dep("numpy").float32), list(job["labels"]), frames[-1])]
            if not (out / f"{frames[-1]:05d}.jpg").is_file():
                ok = False
                print(f"FIX {sc['id']}:", "\n".join(x for x in (r.stdout + r.stderr).splitlines() if "rror" in x or x.startswith("  "))[-1500:])
        if out.is_dir():
            made, low = with_title(out, sc["titles"][0][0], st)
            if low and (not only or sc["id"] in only):
                notes.append(f"{sc['id']}: the title has a contrast of {low} to 1 with what lies behind it, 4.5 is the least: a light top, nothing dark up there, or \"dark\": true in film.json for a white title")
            rows += [*made, *[None] * (-len(made) % 4)]
    sheet(d, rows)
    if job["sets"]:
        notes += under_pages([s.get("place") or {} for s in own if s["kind"] in PAGE])
    if not only:
        notes += alike(job["sets"], [s["id"] for s in job["scenes"] if s["kind"] == "own"])
    print("\n".join(["CHECK", *notes]) if notes else "CHECK every word can be read, the scenes differ")
    return ok
