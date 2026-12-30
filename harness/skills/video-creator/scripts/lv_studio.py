"""The studio look of film.json: every scene as real objects in a light studio, drawn by Blender (studio/scenes.py), titles laid over it.

prepare() writes studio/job.json (timing, palette, the words as picture masks, the icons as lines) and one title picture per scene;
draw() runs one Blender for each scene, two at once; join() lays the titles over the frames and
joins the scenes. Frames of a scene are kept until its words, its timing or the scene code change."""

import fcntl
import functools
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import lv_between
import lv_set
import lv_theme
from lv_assets import REAL, SURFACE, asset
from lv_common import HERE, H, W, put, read_json, sh
from lv_deps import dep
from lv_flat import PAGE

FPS, SLOTS = 24, 2
# percent of 1920x1080, every n-th frame, samples. 12 samples take 2.5 times as long as 4 and look the same after the light noise filter in join()
FINAL, DRAFT = (75, 1, 4), (34, 3, 4)
JAIL = "/usr/bin/sandbox-exec"
START_S = 90  # seconds that Blender gets for its first answer; it needs 1 to 5
BLENDER = [Path(os.environ.get("BLENDER", "/Applications/Blender.app/Contents/MacOS/Blender")), Path("/usr/bin/blender")]
ONE_VIEW = {"road", "team", "own", *PAGE}  # no cuts: the camera travels from item to item, or the picture is one whole
SECTION = 55  # seconds in one room when the film has no chapters
PUSH = 0.045  # how far join() pushes in during a close shot
LIGHT_TEXT = {"night", "colour"}  # rooms so dark or strong that the title is white
PROPS = {"screen": {"lamp", "plant"}, "gate": {"carton"}}  # real objects that belong to a kind
ROOM_SURFACE = {"desk": "wood", "concrete": "concrete"}
ROOMS = ("model", "studio", "desk", "concrete", "night", "colour")
ALONE = {"title", "words", "quote", "share", "bars", "number"}  # one view, the title stands left of the object
LEFT = ALONE | {"steps"}  # the title stands left; else above the picture
# The room and the objects without a brand. A theme pack changes any of these in its settings file, key "studio"; its --accent is the accent.
# kinds: colours of parallel things; many: may "cards" use all of them, or only the accent; mark: a line of text at the top right;
# rooms: the places that the chapters take in turn.
PALETTE: dict[str, Any] = {"accent": "#1f5fbf", "kinds": ["#1f5fbf", "#0e6f6a", "#c4581c", "#5b3f8c"], "many": True, "rest": "#dedbd3", "mid": "#a9a79f", "ink": "#1d1e21", "soft": "#4c4d50", "ground": "#b9b7b2", "fill": 0.66, "view": "Khronos PBR Neutral", "title": "#1a1b1f", "mark": "", "rooms": ["studio", "desk", "concrete", "night"]}


def palette(d):
    th = lv_theme.choose(d)
    m = re.search(r"--accent:\s*(#[0-9a-fA-F]{6})", th.css.read_text())
    own = {"accent": m[1], "kinds": [m[1], *PALETTE["kinds"][1:]]} if m and th.name != "neutral" else {}
    extra = th.settings["studio"]
    if set(extra) - set(PALETTE):
        raise SystemExit(f"{th.css.with_suffix('.json')}: unknown studio setting(s) {sorted(set(extra) - set(PALETTE))}; allowed: {', '.join(sorted(PALETTE))}")
    return {**PALETTE, **own, **extra}


@functools.cache
def blender():
    """The Blender program, after one start that answered: macOS can hold a program until somebody answers its question on the screen, and gives no error."""
    for b in BLENDER:
        if b.exists():
            try:
                subprocess.run([str(b), "--version"], capture_output=True, timeout=START_S, check=True)
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as e:
                raise SystemExit(f"Blender does not start ({type(e).__name__}). macOS probably waits for an answer on the screen: open Blender once by hand, click Open, then run this again") from None
            return str(b)
    raise SystemExit('the studio look needs Blender (free): brew install --cask blender. Or set "look": "flat" in film.json')


def words_of(sc):
    """Every text that stands on an object of the scene."""
    if sc["kind"] == "screen":  # its words are in the pictures of the display
        return []
    out = [f"{sc.get('worker', 'Worker')} {i}" for i in (1, 2, 3)] if sc["kind"] == "team" else []
    out += sc.get("words") or []
    out += [w for t in sc.get("things") or [] for w in (t.partition(" ")[2], "COMPANY" if t.startswith("badge") else "")]
    out += [sc.get(k) for k in ("hub", "from", "credit", "page")] + str(sc.get("setting") or "").split(" | ") + ([str(sc["value"])] if sc["kind"] == "number" else [])
    for i, x in enumerate(sc["items"], 1):
        out += [x.get("title"), *str(x.get("sub") or "").split(" | " if sc["kind"] in PAGE else "\0"), x.get("label"), *(x.get("points") or [])]
        out += [str(x.get("text") or x.get("value"))] if sc["kind"] == "bars" else []
    return [str(t).replace("*", "") for t in out if t]


def plain(x):
    """Item texts without the * marks: an object has one colour."""
    return {k: v.replace("*", "") if isinstance(v, str) else [p.replace("*", "") for p in v] if k == "points" else v for k, v in x.items()}


def scenes_of(F, T, items_of, rooms=("studio",)):
    """The scenes in frames of the whole film: [first, end) and the second at which the voice names each item."""
    out, at, room = [], {s["id"]: s for s in T["scenes"]}, None
    auto = auto_rooms(F["scenes"], at, rooms)
    for n, sc in enumerate(F["scenes"], 1):
        t = at[sc["id"]]
        x = {k: sc[k] for k in ("hub", "from", "credit", "file", "icon", "worker", "shots", "words", "weight", "page", "setting", "things") if sc.get(k)}
        room = sc.get("room") or (None if sc.get("chapter") else room)  # a named room holds until the next chapter or the next name
        x["room"] = "night" if sc.get("dark") else sc.get("room") or "model" if sc["show"] in {"own", *PAGE} else room or auto[sc["id"]]
        if x["room"] not in ROOMS:
            raise SystemExit(f'scene {sc["id"]}: no room {x["room"]!r}; use one of {", ".join(ROOMS)}')
        if sc.get("value") is not None:
            x["value"] = str(sc["value"])
        x.update(id=sc["id"], kind=sc["show"], first=round(t["start"] * FPS), end=round(t["end"] * FPS), items=[plain(i) for i in items_of(sc, n)])
        x["marks"] = {k[1:]: v for k, v in t["cues"].items() if re.fullmatch(r"m\d", k)}
        x["cuts"] = cuts(x)
        if x["kind"] in PAGE:
            x["look"] = sum(s["kind"] in PAGE for s in out)  # its table, light and view: another one than the page before it
        out.append(x)
    return out


def auto_rooms(scenes, at, rooms):
    """{scene id: room}: each chapter has its own room; without chapters a new room comes after about a minute. The last words of a longer
    video stand in the strong colour of the brand."""
    chapters, out, k, start = any(s.get("chapter") for s in scenes[1:]), {}, 0, 0.0
    for s in scenes:
        t = at[s["id"]]["start"]
        if s is not scenes[0] and (s.get("chapter") if chapters else t - start >= SECTION):
            k, start = k + 1, t
        out[s["id"]] = rooms[k % len(rooms)]
    if len(scenes) >= 8 and scenes[-1]["show"] in ("words", "title") and len(rooms) > 1:
        out[scenes[-1]["id"]] = "colour"
    return out


def cuts(x):
    """[[second, item]]: the whole picture (item 0), then the item that the voice names when there is time to look at it, then the whole
    picture again. A new view when the meaning changes keeps a long video alive and shows what the voice speaks about."""
    first, end, n = x["first"] / FPS, x["end"] / FPS, len(x["items"])
    out = [[first, 0]]
    if n < 2 or x["kind"] in ALONE | ONE_VIEW or x.get("shots") == "one":
        return out
    at = [x["marks"].get(str(i)) for i in range(1, n + 1)]
    if None in at:
        return out
    for i, (a, b) in enumerate(zip(at, [*at[1:], end]), 1):
        if b - a >= 2.2 and a - 0.12 - out[-1][0] >= 1.8:
            out.append([a - 0.12, i])
        elif out[-1][1]:
            out.append([a - 0.12, 0])
    if out[-1][1] and end - out[-1][0] >= 5:
        out.append([max(out[-1][0] + 2.5, end - 3.4), 0])
    return [[round(t, 3), i] for t, i in out]


def fonts(theme_dir):
    """@font-face rules: the pack's own faces when it has them, else the engine's Inter."""
    css = (theme_dir / "theme.css").read_text()
    return "\n".join(re.findall(r"@font-face\s*\{[^}]*\}", css))


def icons_of(scenes):
    return {i["icon"] for s in scenes for i in s["items"] if i.get("icon")} | {s["icon"] for s in scenes if s.get("icon")}


SIDE = "<aside>" + "<div><u></u><u></u></div>" * 6 + "</aside><footer></footer>"  # grey rows: other conversations; the line to write in


def display(pg, items, f, pal):
    """The picture on a display after some lines: a conversation, or code when "who" is "code"."""
    import html

    rows, code = "", any(x["who"] == "code" for x in items)
    for x in items:
        who, text = html.escape(x["who"]), html.escape(x["text"]).replace("\n", "<br>")
        side = "me" if x["who"].lower() in ("you", "customer", "user") else "ai"
        rows += f"<pre>{text}</pre>" if x["who"] == "code" else f'<div class="m {side}"><i>{who}</i><p>{text}</p></div>'
    css = f"""<style>#d{{position:absolute;inset:0;background:#fbfaf7;font-family:'LV Sans';color:#1d1e21}}#d header{{height:92px;border-bottom:2px solid #e4e1d9;display:flex;align-items:center;gap:14px;padding:0 44px}}
    #d header b{{width:20px;height:20px;border-radius:50%;background:#d9d5cb}}#d aside{{position:absolute;top:92px;bottom:0;left:0;width:330px;background:#f1eee7;border-right:2px solid #e4e1d9;padding:30px 26px;display:flex;flex-direction:column;gap:26px}}#d aside div{{height:76px;border-radius:14px;padding:18px 14px 0 76px;position:relative}}
    #d aside div:first-child{{background:#fff}}#d aside div::before{{content:'';position:absolute;left:14px;top:14px;width:48px;height:48px;border-radius:50%;background:#d3cec2}}#d aside u{{display:block;height:12px;border-radius:6px;background:#cfcabd;margin-bottom:14px}}#d aside u+u{{width:60%;background:#dfdbd0}}
    #d footer{{position:absolute;left:372px;right:42px;bottom:36px;height:88px;border:2px solid #dcd8cd;border-radius:44px;background:#fff}}#d section{{padding:40px 56px;display:flex;flex-direction:column;gap:30px}}.m{{max-width:84%}}.m i{{font-style:normal;font-size:34px;font-weight:600;color:#68655d}}
    .m p{{margin-top:8px;padding:34px 44px;border-radius:32px;font-size:62px;line-height:1.24;font-weight:520;background:#ebe8e0}}.me{{align-self:flex-end;text-align:right}}.me p{{background:{pal['accent']};color:#fff;text-align:left}}
    pre{{font:500 40px/1.42 ui-monospace,Menlo,monospace;color:#22242a}}</style>"""
    pg.set_viewport_size({"width": 1600, "height": 960})
    pg.evaluate("h=>{document.body.style.background='#fff';document.body.innerHTML=h}", f"{css}<div id=d><header><b></b><b></b><b></b></header>{'' if code else SIDE}<section style='margin-left:{0 if code else 330}px'>{rows}</section></div>")
    if pg.evaluate("document.querySelector('#d section').scrollHeight+92") > (960 if code else 836):
        raise SystemExit(f"{f.name}: the text does not fit on the display; shorten the lines")
    pg.wait_for_timeout(60)
    pg.screenshot(path=str(f))
    return str(f)


def pictures(d, F, scenes, pal, o, more=()):
    """Word masks, icon lines and title pictures, all from one browser page. Returns (labels, icons)."""
    from lv_flat import ICONS, txt

    labels, icons, ds = {}, {}, d / "_ds"
    page = f"<!doctype html><meta charset=utf-8><base href='{ds.resolve().as_uri()}/'><style>{fonts(ds)}*{{margin:0;box-sizing:border-box}}body{{font-family:'LV Sans',sans-serif;background:transparent}}.ds-accent{{color:{pal['accent']}}}.light .ds-accent{{color:color-mix(in srgb,{pal['accent']} 45%,#fff)}}</style>"
    put(o, "page.html", page + "<body></body>")
    with dep("playwright.sync_api").sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": W, "height": H})
        pg.goto((o / "page.html").resolve().as_uri())
        for t in dict.fromkeys([*(w for s in scenes for w in words_of(s)), *more]):
            pg.evaluate("t=>{document.body.style.background='#000';document.body.innerHTML='<span id=x style=\"display:inline-block;padding:14px 10px;font-size:150px;font-weight:750;line-height:1.05;letter-spacing:-.01em;white-space:nowrap;color:#fff\"></span>';x.textContent=t}", t.lstrip("#") if re.fullmatch(r"#\d", t) else t)
            pg.evaluate("document.fonts.ready")
            r = pg.evaluate("(()=>{const r=x.getBoundingClientRect();return [r.width,r.height]})()")
            pg.set_viewport_size({"width": max(200, int(r[0]) + 4), "height": 240})
            f = o / f"w{hashlib.sha256(t.encode()).hexdigest()[:12]}.png"
            pg.screenshot(path=str(f), clip={"x": 0, "y": 0, "width": r[0], "height": r[1]})
            labels[t] = {"file": str(f), "ratio": r[0] / r[1]}
        for s in (s for s in scenes if s["kind"] == "screen"):
            s["stages"] = [display(pg, s["items"][:k], o / f"s-{s['id']}-{k}.png", pal) for k in range(len(s["items"]) + 1)]
        for name in icons_of(scenes) - set(REAL):
            icons[name] = pg.evaluate(
                """s=>{document.body.innerHTML='<svg viewBox="0 0 24 24" width=24 height=24>'+s+'</svg>';const out=[];
                document.querySelectorAll('svg *').forEach(e=>{const d=e.getAttribute('d');const parts=d?d.split(/(?=M)/).filter(x=>x.trim()):[null];
                parts.forEach(q=>{let g=e;if(q){g=document.createElementNS('http://www.w3.org/2000/svg','path');g.setAttribute('d',q);e.parentNode.append(g)}
                const n=g.getTotalLength(),k=Math.max(2,Math.ceil(n/.35)),L=[];for(let i=0;i<=k;i++){const p=g.getPointAtLength(n*i/k);L.push([(p.x-12)/24,(12-p.y)/24])}if(n>.01)out.push(L)})});return out}""",
                ICONS[name],
            )
        pg.set_viewport_size({"width": W, "height": H})
        mark = f'<div style="position:absolute;right:56px;top:46px;font-size:24px;line-height:1.25;font-weight:500;color:{pal["soft"]}">{pal["mark"]}</div>' if pal["mark"] else ""
        logo = next(iter(sorted(ds.glob("*-logo.svg"))), None)
        logo = f'<img src="{logo.name}" style="position:absolute;left:62px;top:968px;height:52px">' if logo else ""
        for sc, st in zip(F["scenes"], scenes):
            light = st["room"] in LIGHT_TEXT
            big, col = sc["show"] in ("title", "words"), "#f3f1ec" if light else pal["title"]
            head = "".join(f'<div class="line">{txt(i["t"] if isinstance(i, dict) else i[0] if isinstance(i, list) else i)}</div>' for i in sc["items"]) if sc["show"] == "words" else f"“{txt(sc['quote'])}”" if sc["show"] == "quote" else txt(sc.get("head"))
            sub = sc.get("who") if sc["show"] == "quote" else sc.get("label") if sc["show"] in ("number", "share") else sc.get("sub")
            width, soft = (700 if sc["show"] in LEFT else 1500), "#c9c7c0" if light else pal["soft"]
            small = f'<div style="margin-top:26px;font-size:44px;line-height:1.28;font-weight:480;color:{soft}">{txt(sub)}</div>' if sub else ""
            big_no = f'<div style="margin:30px 0 -14px;font-size:190px;line-height:1;font-weight:700" class="ds-accent">{sc["value"]}%</div>' if sc["show"] == "share" else ""
            note = f'<div style="margin-top:20px;font-size:30px;line-height:1.3;color:{soft}">{txt(sc.get("note") or sc.get("rest"))}</div>' if sc.get("note") or sc.get("rest") else ""
            y = "top:50%;transform:translateY(-54%)" if sc["show"] in LEFT else "top:92px"
            style = f"position:absolute;left:104px;{y};width:{width}px;font-size:{104 if big else 92}px;line-height:1.04;font-weight:680;letter-spacing:-.035em;text-wrap:balance;color:{col}"
            pg.evaluate("h=>{document.body.style.background='transparent';document.body.innerHTML=h}", f'<div id=t class="{'light' if light else ''}" style="{style}">{head}{big_no}<div style="letter-spacing:-.01em">{small}{note}</div></div>')
            pg.wait_for_timeout(60)
            tall = pg.evaluate("t.getBoundingClientRect().bottom")
            right = pg.evaluate("()=>{const w=document.createTreeWalker(t,4),r=document.createRange();let x=0;while(w.nextNode()){r.selectNodeContents(w.currentNode);for(const q of r.getClientRects())x=Math.max(x,q.right)}return x}")
            st["title"] = [round(right / W, 3), round(1 - tall / H, 3)]  # the camera keeps only this corner free, not the full width
            if sc["show"] not in LEFT and tall > 300:
                raise SystemExit(f'scene {sc["id"]}: the headline needs more than two lines; shorten "head"')
            st["titles"] = []  # [picture, second in the scene]: each last word comes when the voice says it
            lines = len(sc["items"]) if sc["show"] == "words" else 1
            for k in range(lines):
                if lines > 1:
                    pg.evaluate("k=>[...t.querySelectorAll('.line')].forEach((e,i)=>e.style.visibility=i==k?'visible':'hidden')", k)
                f = o / f"t-{sc['id']}{f'-{k + 1}' if k else ''}.png"
                pg.screenshot(path=str(f), omit_background=True)
                st["titles"].append([str(f), round(st["marks"].get(str(k + 1), st["first"] / FPS) - st["first"] / FPS, 3) if lines > 1 else 0.15])
        pg.evaluate("h=>{document.body.innerHTML=h}", mark + logo)
        pg.wait_for_timeout(120)
        pg.screenshot(path=str(o / "frame.png"), omit_background=True)
        b.close()
    return labels, icons


def prepare(d, F, items_of):
    """studio/job.json and the pictures it names. Returns the job."""
    d, o = Path(d), Path(d) / "studio"
    o.mkdir(exist_ok=True)
    T = read_json(d / "timing.json")
    pal = palette(d)
    own = any(s["show"] in {"own", *PAGE} for s in F["scenes"])  # then a ready kind stands on the same quiet table as the film's own place
    scenes = scenes_of(F, T, items_of, ["model"] if own else pal["rooms"])
    for s in scenes:
        if s.get("file"):
            s["file"] = str((d / s["file"]).resolve())
    sets = [lv_set.checked(d, p.name) for p in lv_set.files(d)] if any(s["kind"] == "own" for s in scenes) else []
    days = ["calendar(" + str([x["title"] for x in s["items"]]) for s in scenes if s["kind"] == "dates"]
    labels, icons = pictures(d, F, scenes, pal, o, lv_set.dates([*sets, *days]))
    said = lv_set.words_in(sets)
    lv_set.give_place(scenes, sets)
    names = (icons_of(scenes) | said).union(*(PROPS.get(s["kind"], set()) for s in scenes))
    real = {n: str(asset(REAL[n]) / f"{REAL[n]}.gltf") for n in sorted(names & set(REAL))}
    face = re.search(r"url\([\"']?([^)\"']+\.(?:ttf|otf))", fonts(d / "_ds"))  # solid digits need the font file itself
    under = {ROOM_SURFACE[s["room"]] for s in scenes if s["room"] in ROOM_SURFACE} | said & set(SURFACE)
    surface = {w: [str(asset(SURFACE[w][0])), *SURFACE[w][1:]] for w in sorted(under)}
    job = {"fps": FPS, "palette": pal, "labels": labels, "icons": icons, "real": real, "surface": surface, "font": str((d / "_ds" / face[1]).resolve()) if face else "", "scenes": scenes, "set": "", "sets": sets}
    put(o, "job.json", json.dumps(job))
    return job


def from_zero(sc):
    """the scene as if the film began with it: its frame numbers then do not depend on the scenes before it"""
    a = sc["first"] / FPS
    return {**sc, "first": 0, "end": sc["end"] - sc["first"], "marks": {k: round(v - a, 3) for k, v in sc["marks"].items()}, "cuts": [[round(t - a, 3), i] for t, i in sc["cuts"]]}


def alone(job, sc, samples):
    """the job of one scene, with the one set file that makes it"""
    return {**job, "samples": samples, "sets": [], "set": lv_set.whose(job["sets"], sc["id"]) if sc["kind"] == "own" else "", "scenes": [from_zero(sc)]}


def scene_key(job, sc, size):
    """What decides the frames of a scene. Times count from its start, so a longer scene before it leaves its frames alone."""
    code = "".join(f.read_text() for f in [*sorted((HERE / "studio").glob("*.py")), Path(lv_between.__file__)]) + (lv_set.part(lv_set.whose(job["sets"], sc["id"]), sc["id"]) if sc["kind"] == "own" else "")
    rel = {k: v for k, v in from_zero(sc).items() if k != "titles"}  # join() lays the titles over the frames
    return hashlib.sha256(json.dumps([rel, job["palette"], size, code], sort_keys=True).encode()).hexdigest()


def jail(tmp, film):
    """Words before the Blender command: no network, no other program, nothing opened through macOS, no second process, writing
    only in the temporary folder of this run, and of the home folder it reads only this skill, the models and the film."""
    if not Path(JAIL).exists():
        raise SystemExit("a film with its own set needs the macOS sandbox: the set is code that a model wrote")

    def under(*folders):
        return " ".join(f"(subpath {json.dumps(str(Path(x).resolve()))})" for x in folders)

    cache = Path(tempfile.gettempdir()).parent / "C"  # the system keeps the compiled light programs of Blender here
    rules = ["(version 1)(allow default)(deny network*)(deny lsopen)(deny appleevent-send)(deny job-creation)(deny process-fork)"]
    rules += [f"(deny process-exec*)(allow process-exec* (literal {json.dumps(str(Path(blender()).resolve()))}))"]
    rules += [f'(deny file-write*)(allow file-write* {under(tmp, cache)} (literal "/dev/null"))']
    rules += [f"(deny file-write-unlink file-write-create (literal {json.dumps(str(Path(tmp).resolve()))}))"]  # it cannot put a link in place of the folder itself
    rules += [f"(deny file-read-data {under(Path.home())})(allow file-read-data {under(HERE, Path.home() / '.cache/video-creator', film, tmp)})"]
    return [JAIL, "-p", "".join(rules)]


def take_pictures(src, out):
    """Copies the frames out of the folder that the set could write. Nothing else reads that folder: a link in it would lead to any file."""
    out.mkdir(parents=True, exist_ok=True)
    for name in sorted(os.listdir(src)) if src.is_dir() and not src.is_symlink() else []:
        try:
            with open(os.open(src / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                st = os.fstat(f.fileno())
                data = f.read() if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 else b""
        except OSError:
            data = b""
        jpg, npy = re.fullmatch(r"\d{5}\.jpg", name) and data[:2] == b"\xff\xd8", re.fullmatch(r"(w\d{5}|cameras|runs|words|title)\.npy", name) and data[:6] == b"\x93NUMPY"
        if not jpg and not npy:
            raise SystemExit(f"{name} is not a picture: the set of this film did more than draw. Look at set.py")
        (out / name).write_bytes(data)  # single-writer: one run owns its project folder # path-contained: the name is one of the four shapes above


def one_blender(args):
    """One Blender run in a free slot. The slots count for the whole machine: two at once draw 1.9 times as fast as one, more only slow the Mac."""
    folder = Path.home() / ".cache/video-creator"
    folder.mkdir(parents=True, exist_ok=True)
    while True:
        for i in range(SLOTS):
            with open(folder / f"blender-{i}.lock", "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                with tempfile.TemporaryDirectory(prefix="lv-blender-") as tmp:
                    first = jail(tmp, Path(args[0]).parent.parent) if json.loads(Path(args[0]).read_text())["set"] else []  # decode-ok: our own job file, written just before this call
                    cmd = ["nice", "-n", "10", *first, blender(), "-b", "--factory-startup", "-P", str(HERE / "studio" / "scenes.py"), "--", *args[:4], str(Path(tmp) / "pictures"), *args[5:]]
                    done = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, "TMPDIR": tmp})
                    take_pictures(Path(tmp) / "pictures", Path(args[4]))
                return done
        time.sleep(1)


def titled(folder, dur):
    """[(from, to)] in seconds: when the title stands in the picture of an own scene whose camera goes near (closer() of the set).
    Under 1.2 s nobody can read it, and ffmpeg refuses a fade that starts before the film (the bakery film of 2026-12-29)"""
    f = Path(folder) / "title.npy"
    if not f.is_file():
        return None
    times = [(max(0.0, float(a)), min(dur, float(b))) for a, b in lv_between.read(f, (0, 2), dep("numpy").float32)]
    return [(a, b) for a, b in times if b - a >= 1.2]


def views(sc):
    """[(from second, to second, item)] in the time of the scene"""
    c = from_zero(sc)["cuts"]
    return [(t, c[k + 1][0] if k + 1 < len(c) else (sc["end"] - sc["first"]) / FPS, i) for k, (t, i) in enumerate(c)]


def draw(d, job, size):
    """Frames of every scene that changed, SLOTS scenes at once. Returns {scene id: folder}."""
    o, t0 = Path(d) / "studio", time.time()
    faults: list[str] = []

    def scene(sc):
        f = o / f"f{size[0]}-{sc['id']}"
        rec, key, length = f / "key", scene_key(job, sc, size), sc["end"] - sc["first"]
        if rec.exists() and rec.read_text() == key:
            return 0
        shutil.rmtree(f, ignore_errors=True)
        put(o, f"one-{sc['id']}.json", json.dumps(alone(job, sc, size[2])))
        r = one_blender([str(o / f"one-{sc['id']}.json"), sc["id"], str(size[0]), str(size[1]), str(f)])
        made = lv_between.fill(f)
        want, got = len(range(0, length, size[1])), len(list(f.glob("*.jpg"))) if f.is_dir() else 0
        if got != want:  # the other scenes go on: a night of drawing must not stop at one mistake
            faults.append(f"scene {sc['id']}: Blender drew {got} of {want} frames\n" + "\n".join(x for x in (r.stdout + r.stderr).splitlines() if "rror" in x or "File" in x)[-1500:])
            return got
        put(f, "key", key)
        return want - made

    with ThreadPoolExecutor(SLOTS) as ex:
        made = sum(ex.map(scene, job["scenes"]))
    print(f"studio: {made} frame(s) drawn in {time.time() - t0:.0f}s")
    if faults:
        raise SystemExit("\n".join(faults))
    return {sc["id"]: o / f"f{size[0]}-{sc['id']}" for sc in job["scenes"]}


def join(d, job, F, size, out, crf=18):
    """Titles and brand marks over the frames, scene by scene, then all scenes in one silent file."""
    o, dirs = Path(d) / "studio", {s["id"]: Path(d) / "studio" / f"f{size[0]}-{s['id']}" for s in job["scenes"]}
    tmp = Path(tempfile.mkdtemp(prefix="lv-st-"))
    w = W if size == FINAL else 960

    def part(sc):
        n = sc["end"] - sc["first"]
        lst = "".join(f"file '{(dirs[sc['id']] / f'{f // size[1] * size[1]:05d}.jpg').resolve()}'\nduration {1 / FPS:.6f}\n" for f in range(n))
        put(tmp, f"{sc['id']}.txt", lst)
        dur = n / FPS
        near = [(round(t * FPS), round(u * FPS)) for t, u, i in views(sc) if i]
        z = "+".join(f"between(on,{a},{b - 1})*{PUSH / 2}*(on-{a})/{b - a}" for a, b in near)
        push = f",perspective=x0='W*({z})':y0='H*({z})':x1='W*(1-({z}))':y1='H*({z})':x2='W*({z})':y2='H*(1-({z}))':x3='W*(1-({z}))':y3='H*(1-({z}))':interpolation=cubic:eval=frame" if near else ""
        shown = "+".join(f"between(t,{t:.3f},{u - 0.02:.3f})" for t, u, i in views(sc) if not i)
        layers = [(f, s, dur, shown) for f, s in sc["titles"]]
        if (when := titled(dirs[sc["id"]], dur)) is not None:
            layers = [(sc["titles"][0][0], max(a, 0.15), b, f"between(t,{a:.3f},{b:.3f})") for a, b in when]
        fc = (
            f"[0]fps={FPS},hqdn3d=1:1:5:5,scale={w}:-2:flags=lanczos,setsar=1{push}[v0];[1]scale={w}:-2[m];"
            + "".join(
                f"[{k + 2}]scale={w}:-2,format=rgba,fade=in:st={s}:d=0.35:alpha=1,fade=out:st={e - 0.3:.3f}:d=0.25:alpha=1[t{k}];"
                f"[v{k}][t{k}]overlay=0:'{w * 0.011:.1f}*pow(1-min(1,max(0,(t-{s})/.55)),3)':enable='{on}'[v{k + 1}];"
                for k, (_, s, e, on) in enumerate(layers)
            )
            + f"[v{len(layers)}][m]overlay=0:0,format=yuv420p[o]"
        )
        titles = [x for f, *_ in layers for x in ("-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", f)]
        sh(["ffmpeg", "-y", "-v", "error", "-r", str(FPS), "-f", "concat", "-safe", "0", "-i", str(tmp / f"{sc['id']}.txt"), "-i", str(o / "frame.png"), *titles, "-filter_complex", fc, "-map", "[o]", "-frames:v", str(n), "-r", str(FPS), "-c:v", "libx264", "-crf", str(crf), "-preset", "fast", "-threads", "3", str(tmp / f"{sc['id']}.mp4")])

    with ThreadPoolExecutor(3) as ex:
        list(ex.map(part, job["scenes"]))
    put(tmp, "all.txt", "".join(f"file '{tmp / s['id']}.mp4'\n" for s in job["scenes"]))
    sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(tmp / "all.txt"), "-c", "copy", str(out)])
    shutil.rmtree(tmp, ignore_errors=True)
    return out

