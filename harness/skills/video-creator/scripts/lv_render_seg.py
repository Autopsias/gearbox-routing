"""Per-scene picture pieces: one H.264 piece per scene, kept in the lesson's scene cache and joined by stream copy.

The pieces are captured with the progress bar and its chapter marks hidden, so a piece does not depend on the total length of the
lesson; the bar and marks are drawn once over the joined picture (bar_pass). A piece is made again only when its key changes (see
scene_inputs); --full ignores the record and takes the same path.
"""

import hashlib
import math
import os
import platform
import random
import re
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from urllib.parse import unquote

import lv_cache
from lv_browser import open_page
from lv_common import H, W, sh
from lv_deps import dep

ENCODER = {"codec": "libx264", "preset": "medium", "crf": 16, "pix_fmt": "yuv420p", "capture": "jpeg-95", "join": "concat-copy"}
SECTION = re.compile(r"<(/?)section\b[^>]*>", re.I)
REF = re.compile(r"""(?:src|href|poster)\s*=\s*["']([^"']+)|url\(\s*["']?([^"')]+)""", re.I)
POSITION_CSS = re.compile(r"\.ds-scene[^{},]*:(?:nth-|first-|last-|only-)")


def kind_of(burn):
    return "render-burned" if burn else "render-soft"


def split_scenes(html):
    """({scene id: outer HTML of its top-level section}, the page with those sections cut out)."""
    sections, outside, depth, start, last, tag = {}, [], 0, 0, 0, ""
    for m in SECTION.finditer(html):
        if not m.group(1):
            if depth == 0:
                start, tag = m.start(), m.group(0)
            depth += 1
        elif depth > 0:
            depth -= 1
            sid = re.search(r"""data-scene\s*=\s*["']([^"']+)""", tag)
            if depth == 0 and sid:
                sections[sid.group(1)] = html[start : m.end()]
                outside.append(html[last:start])
                last = m.end()
    outside.append(html[last:])
    return sections, "\n".join(p.strip() for p in outside if p.strip())  # whitespace between sections draws nothing: adding a scene must not change it


SNAP = 0.02  # a start within this part of a frame (timing.json of older narrates rounds to ms: 0.015) of a whole frame lies on the grid


def snap(t, fps):
    """The whole frame that t seconds lies on, or None when t is a part of a frame away from every frame."""
    x = t * fps
    return int(round(x)) if abs(x - round(x)) <= SNAP else None


def first_frame(t, fps):
    s = snap(t, fps)
    return s if s is not None else int(math.ceil(t * fps - 1e-9))


def sample_time(sc, a, j, fps):
    """Page time of frame j of a scene whose first frame is a. A scene that starts on a whole frame (narrate pads every scene to whole
    frames) is sampled from its own start, so a length change elsewhere, which moves it by whole frames, leaves its frames and key alone;
    any other scene is sampled on the lesson frame grid, as before."""
    return sc["start"] + j / fps if snap(sc["start"], fps) is not None else (a + j) / fps


def frame_bounds(T, fps):
    """First frame of each scene, then the frame count: the capture samples the lesson frame grid at i / fps."""
    n = first_frame(T["duration"], fps)
    b = [0] + [min(n, first_frame(s["start"], fps)) for s in T["scenes"][1:]] + [n]
    for i, s in enumerate(T["scenes"]):
        if b[i + 1] <= b[i]:
            raise SystemExit(f"scene {s['id']} ({s['start']}s to {s['end']}s) has no frame on the {fps} fps grid: make it at least one frame long; render stopped")
    return b


def sha_or_marker(p):
    """sha256 of a file; 'missing' for a path that is not there; a value no key can match twice when it cannot be read."""
    try:
        return lv_cache.sha256_file(p) if Path(p).is_file() else "missing"
    except OSError:
        return "unreadable-" + str(random.random())


def refs_of(html, skip=()):
    out = set()
    for m in REF.finditer(html):
        r = (m.group(1) or m.group(2)).strip()
        if re.match(r"(?:[a-z][a-z0-9+.-]*:|//|#)", r, re.I):
            continue
        r = unquote(re.split(r"[?#]", r)[0])
        if r and not any(r == s or r.startswith(s) for s in skip):
            out.add(r)
    return sorted(out)


def ds_hash(d):
    """sha256 over every file of the lesson's _ds folder (theme, runtime, fonts) and whether a CSS file selects a scene by its position."""
    h, css = hashlib.sha256(), ""
    try:
        for p in sorted(x for x in (Path(d) / "_ds").rglob("*") if x.is_file()):
            h.update(str(p.relative_to(d)).encode() + b"\0" + lv_cache.sha256_file(p).encode() + b"\0")
            if p.suffix == ".css":
                css += p.read_text(errors="replace")
    except OSError:
        return "unreadable-" + str(random.random()), True
    return h.hexdigest(), bool(POSITION_CSS.search(css))


def scene_inputs(d, T, fps, bounds, i, burn, sections, ctx):
    """Every value that decides the frames of scene i. ctx holds the parts shared by all scenes of one run."""
    sc, a, e = T["scenes"][i], bounds[i], bounds[i + 1]
    start = sc["start"]
    caps = None
    if burn:
        t0, t1 = sample_time(sc, a, 0, fps), sample_time(sc, a, e - a - 1, fps)
        caps = [[round(c["start"] - start, 6), round(c["end"] - start, 6), c["text"]] for c in T.get("captions", []) if c["end"] > t0 and c["start"] <= t1]
    n = len(T["scenes"])
    return {
        "section": sections[sc["id"]],
        "timing": {"length": round(sc["end"] - start, 6), "cues": {k: round(v - start, 6) for k, v in sorted(sc.get("cues", {}).items())}},
        "frames": {"count": e - a, "sample0": 0.0 if snap(start, fps) is not None else round(a / fps - start, 6), "fps": fps},
        "position": {"first": i == 0, "last": i == n - 1, "index": [i, n] if ctx["position_css"] else None},
        "burn": burn,
        "captions": caps,
        "size": [W, H],
        "encoder": ENCODER,
        "ds": ctx["ds"],
        "outside": ctx["outside"],
        "assets": {r: sha_or_marker(Path(d) / r) for r in refs_of(sections[sc["id"]])},
        "platform": platform.platform(),
    }


def frame_marks(a, e):
    """The 3 frames of a piece whose PNG hashes the record keeps (first, middle, last), as offsets from its first frame."""
    return sorted({0, (e - a - 1) // 2, e - a - 1})


LEAD_FRAMES = 30  # frames played, with a picture taken of each, before a spot-check capture


def png_hashes(pg, times, lead=None):
    """PNG hash of the page at each time. lead=(scene start, fps): first play the LEAD_FRAMES frames of the scene before the time, taking a picture of each.
    Cause of the false stale FAILs (measured: 13 of 59 scenes, middle frame only): the DOM is identical, but Chromium rasters a
    frame differently when it was reached by playing the scene with a picture taken at each frame (the render) than when it was set directly;
    playing with setT alone is not stable either (x4: 1 of 5 lead lengths matched), playing with pictures matched at every length tried."""
    out = []
    for t in times:
        if lead:
            for k in range(min(LEAD_FRAMES, int((t - lead[0]) * lead[1] + 1e-6)), 0, -1):
                pg.evaluate(f"setT({t - k / lead[1]})")
                pg.screenshot(type="jpeg", quality=95)
        pg.evaluate(f"setT({t})")
        out.append(hashlib.sha256(pg.screenshot(type="png")).hexdigest())
    return out


def _capture_worker(args):
    """One page, several scenes: each scene's frames go to its own ffmpeg (a piece that starts on a key frame)."""
    d, jobs, fps, burn = args  # jobs: (scene, first frame, end frame, piece file, scene record)
    sync_playwright = dep("playwright.sync_api").sync_playwright
    done = {}
    with sync_playwright() as p:
        b, pg = open_page(p, d, captions=burn, hide_bar=True)
        for sid, a, e, seg, sc in jobs:
            part = seg + ".part.mp4"
            ff = subprocess.Popen(
                ["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg", "-i", "-"]
                + ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", "-r", str(fps), part],
                stdin=subprocess.PIPE,
            )
            assert ff.stdin is not None
            marks, png = frame_marks(a, e), {}
            for j in range(e - a):
                pg.evaluate(f"setT({sample_time(sc, a, j, fps)})")
                ff.stdin.write(pg.screenshot(type="jpeg", quality=95))
                if j in marks:
                    png[j] = hashlib.sha256(pg.screenshot(type="png")).hexdigest()
            ff.stdin.close()
            if ff.wait() != 0:
                raise RuntimeError(f"ffmpeg failed on scene {sid}")
            os.replace(part, seg)
            done[sid] = {"times": [sample_time(sc, a, j, fps) for j in marks], "rel": [sample_time(sc, a, j, fps) - sc["start"] for j in marks], "png": [png[j] for j in marks], "count": e - a}
        b.close()
    return done


def buckets_of(jobs, k):
    """Greedy balance of scene jobs over k workers, longest first."""
    out, load = [[] for _ in range(k)], [0] * k
    for j in sorted(jobs, key=lambda j: -(j[2] - j[1])):
        w = load.index(min(load))
        out[w].append(j)
        load[w] += j[2] - j[1]
    return [b for b in out if b]


def lesson_inputs(d, T, fps, burn):
    """(scene ids, first frame of each scene plus the frame count, the key inputs of every scene) of one pass."""
    d = Path(d)
    sections, outside = split_scenes((d / "scenes.html").read_text())
    ids = [s["id"] for s in T["scenes"]]
    for sid in ids:
        if sid not in sections:
            raise SystemExit(f"scene {sid} has narration but no section in scenes.html: render stopped")
    bounds = frame_bounds(T, fps)
    ds, pos = ds_hash(d)
    outside_refs = refs_of(outside, skip=("_ds/", "timing.js"))
    ctx = {"ds": ds, "position_css": pos, "outside": {"html": outside, "files": {r: sha_or_marker(d / r) for r in outside_refs}}}
    return ids, bounds, {sid: scene_inputs(d, T, fps, bounds, i, burn, sections, ctx) for i, sid in enumerate(ids)}


def render_scenes(d, T, fps, workers, burn, tmp, full):
    """Capture the scenes whose key changed, keep the others, join every piece (stream copy) into tmp. Returns the joined file."""
    d, kind, t0 = Path(d).resolve(), kind_of(burn), time.time()  # absolute: the concat list is read from tmp, not from the lesson folder
    ids, bounds, inputs = lesson_inputs(d, T, fps, burn)
    with lv_cache.Run(d, kind, ids, full) as run:
        segdir = d / ".lvcache" / kind
        segdir.mkdir(parents=True, exist_ok=True)
        jobs, kept = [], []
        for i, sid in enumerate(ids):
            if run.lookup(sid, inputs[sid]) is not None:
                kept.append(sid)
            else:
                jobs.append((sid, bounds[i], bounds[i + 1], str(segdir / f"{sid}.mp4"), T["scenes"][i]))
        if jobs:
            parts = buckets_of(jobs, max(1, min(workers, len(jobs))))
            with ProcessPoolExecutor(len(parts)) as ex:
                results = list(ex.map(_capture_worker, [(str(d), part, fps, burn) for part in parts]))
            for res in results:
                for sid, data in res.items():
                    run.store(sid, inputs[sid], [f".lvcache/{kind}/{sid}.mp4"], data)
        run.check_fresh()
        lv_cache.write_reused(d, kept, f"reused-{kind}")
        listing = tmp / f"{kind}.txt"
        listing.write_text("".join("file '{}'\n".format(str(segdir / f"{sid}.mp4").replace("'", "'\\''")) for sid in ids))
        joined = tmp / f"{kind}-joined.mp4"
        sh(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(joined)])
    print(f"{kind}: {len(jobs)} scene(s) captured, {len(kept)} kept from an earlier run, {time.time() - t0:.0f}s")
    print(f"{kind} made {[j[0] for j in jobs]}, reused {kept}")
    return joined


def _rgb(s):
    r, g, b = (int(float(x)) for x in re.findall(r"[\d.]+", s)[:3])
    return f"0x{r:02x}{g:02x}{b:02x}"


def _alpha(s):
    nums = re.findall(r"[\d.]+", s)
    return float(nums[3]) if len(nums) > 3 else 1.0


STYLE_JS = """()=>{const q=s=>{const e=document.querySelector(s);if(!e)return null;const c=getComputedStyle(e);
return {bg:c.backgroundColor,op:c.opacity,h:parseFloat(c.height),w:parseFloat(c.width)}};return {prog:q('.ds-prog'),tick:q('.ds-tick')}}"""


def bar_pass(d, T, fps, joined, out):
    """Draw the progress bar and the chapter marks over the joined picture, the way runtime.js draws them in the page."""
    sync_playwright = dep("playwright.sync_api").sync_playwright
    with sync_playwright() as p:
        b, pg = open_page(p, d, captions=False)
        st = pg.evaluate(STYLE_JS)
        b.close()
    if not st["prog"]:
        raise SystemExit("the page has no .ds-prog progress bar: the design system in _ds is not one this engine can draw the bar for")
    D, ph = T["duration"], int(round(st["prog"]["h"]))
    fc = f"[0:v][1:v]overlay=x='(t/{D}-1)*{W}':y={H - ph}:eval=frame:shortest=1"
    tk = st["tick"]
    if tk:
        col = f"{_rgb(tk['bg'])}@{_alpha(tk['bg']) * float(tk['op']):g}"
        fc += "".join(
            f",drawbox=x={int(round(c['start'] / D * W))}:y={H - int(round(tk['h']))}:w={int(round(tk['w']))}:h={int(round(tk['h']))}:color={col}:t=fill"
            for c in T.get("chapters", [])
            if c["start"] >= 0.5
        )
    sh(
        ["ffmpeg", "-y", "-i", str(joined), "-f", "lavfi", "-i", f"color=c={_rgb(st['prog']['bg'])}:s={W}x{ph}:r={fps}", "-filter_complex", fc]
        + ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", "-r", str(fps), str(out)]
    )


def stale_check(d, T, seed, held=None):
    """Rule 5 for the picture: up to 3 kept scenes (all of them when fewer were kept) are captured again and compared with the PNG hashes of the record.
    Returns (level, detail). The capture is byte-stable (s02; 4 repeats of 6 scenes here, 0 differing pixels), so the floor is 0: any difference fails.
    Cause of the earlier false FAILs (measured): a length edit upstream shifted kept scenes in the page, but the record kept absolute times."""
    d = Path(d)
    pool = []
    for burn in (False, True):
        kind = kind_of(burn)
        if held is not None:  # qa holds the lesson lock for its whole run: a second Run on it would wait for itself
            recs = held.man["kinds"].get(kind, {})
        else:
            with lv_cache.Run(d, kind, []) as run:
                recs = run.man["kinds"].get(kind, {})
        pool += [(burn, sid, recs[sid]["data"]) for sid in lv_cache.read_reused(d, f"reused-{kind}") if sid in recs]
    if not pool:
        return "SKIP", "render kept no scene picture in its last run: nothing to spot-check"
    starts = {s["id"]: s["start"] for s in T["scenes"]}
    pool.sort(key=lambda x: (x[0], x[1]))
    scenes = sorted({sid for _, sid, _ in pool})
    chosen = set(scenes if len(scenes) <= 3 else random.Random(seed).sample(scenes, 3))
    pick = [x for x in pool if x[1] in chosen]  # a chosen scene is checked in every pass that kept it
    sync_playwright = dep("playwright.sync_api").sync_playwright
    bad = []
    with sync_playwright() as p:
        for burn in (False, True):
            todo = [x for x in pick if x[0] == burn]
            if not todo:
                continue
            b, pg = open_page(p, d, captions=burn, hide_bar=True)
            for _, sid, data in todo:
                # "rel" is relative to the scene start: an edit upstream moves the scene in the page, so the stored absolute times point at another moment
                times = [starts[sid] + r for r in data["rel"]] if "rel" in data else data["times"]
                if png_hashes(pg, times, (starts[sid], T["fps"])) != data["png"]:
                    bad.append(f"{sid} ({kind_of(burn)})")
            b.close()
    names = ", ".join(sorted(chosen))
    if bad:
        return "FAIL", f"scene {', '.join(bad)}: a new picture differs from the one the render kept (seed {seed}); run lv.py render {d} --full"
    return "PASS", f"{len(chosen)} kept scene(s) captured again ({names}; seed {seed}), every frame equals the record"
