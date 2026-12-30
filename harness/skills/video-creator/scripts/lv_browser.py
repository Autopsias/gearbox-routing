"""Headless Chromium steps: lint and stills."""

from lv_deps import dep
from lv_common import H, W, load
from lv_rules import plot_issues, screen_number_issues, script_issues
import html
import json
import math
import os
import shutil
from pathlib import Path


# ---------------------------------------------------------------- browser helpers
def browser(p):
    PlaywrightError = dep("playwright.sync_api").Error
    try:
        return p.chromium.launch()
    except PlaywrightError:
        exe = next((x for x in [os.environ.get("PW_CHROMIUM", "")] if os.path.isfile(x)), None)
        return p.chromium.launch(executable_path=exe)


HIDE_BAR = ".ds-prog,.ds-tick{display:none!important}"  # works on the runtime.js of old lessons too: it only needs those two class names


def open_page(p, d, captions=True, hide_bar=False):
    b = browser(p)
    pg = b.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
    if not captions:
        pg.add_init_script("window.LV_CAPTIONS=false")
    pg.goto(Path(os.path.abspath(d), "scenes.html").as_uri())
    pg.wait_for_function("window.LV && document.fonts.status==='loaded' && [...document.images].every(i=>i.complete)")
    if hide_bar:  # the render draws bar and chapter marks over the joined picture (lv_render_seg.bar_pass)
        pg.add_style_tag(content=HIDE_BAR)
    return b, pg


# ---------------------------------------------------------------- lint
def schedule_issues(sched, scenes):
    """Reveals that start before their scene or end less than 0.8 s before it ends."""
    issues = []
    for it in sched:
        sc = scenes.get(it["scene"])
        if not sc:
            continue
        if it["t0"] < sc["start"] - 0.01:
            issues.append({"kind": "timing", "level": "FAIL", "scene": it["scene"], "detail": f"'{it['text']}' starts before its scene"})
        if it["end"] > sc["end"] - 0.8:
            issues.append(
                {
                    "kind": "late-reveal",
                    "level": "FAIL",
                    "scene": it["scene"],
                    "detail": f"'{it['text']}' finishes at {it['end']}s, under 0.8s before the scene ends at {sc['end']}s",
                }
            )
    return issues


def lint_times(T, sched):
    """The moments the page is checked at: each scene's end and middle, each reveal's end, each caption's middle."""
    times = set()
    for s in T["scenes"]:
        times.add(round(s["end"] - 0.4, 2))
        times.add(round((s["start"] + s["end"]) / 2, 2))
        for it in sched:
            if it["scene"] == s["id"] and it["end"] < s["end"] - 0.3:
                times.add(round(it["end"] + 0.05, 2))
    for c in T["captions"]:
        times.add(round((c["start"] + c["end"]) / 2, 2))
    return sorted(times)


def page_issues(pg, times):
    issues = []
    seen = set()
    for t in times:
        for i in pg.evaluate(f"LV.lint({t})"):
            key = (i["scene"], i["kind"], i["el"])
            if key in seen:
                continue
            seen.add(key)
            i["level"] = "WARN" if i["kind"] in ("tiny-text", "image-upscaled", "image-no-credit") else "FAIL"
            issues.append(i)
    return issues


def lint_page(pg, T, S):
    issues = [{"kind": "timing", "detail": e, "level": "FAIL"} for e in pg.evaluate("LV.errors")]
    fonts = pg.evaluate("[...document.fonts].filter(f=>f.status==='loaded').map(f=>f.family)")
    if not any("LV Sans" in f for f in fonts):
        issues.append({"kind": "font", "level": "FAIL", "detail": "LV Sans not loaded; run lv.py init again"})
    sched = pg.evaluate("LV.schedule()")
    scenes = {s["id"]: s for s in T["scenes"]}
    ids_html = pg.evaluate("[...document.querySelectorAll('.ds-scene')].map(e=>e.dataset.scene)")
    for sid in scenes:
        if sid not in ids_html:
            issues.append({"kind": "timing", "level": "FAIL", "detail": f"scene {sid} has narration but no HTML"})
    issues += schedule_issues(sched, scenes)
    issues += page_issues(pg, lint_times(T, sched))
    issues += motion_issues(pg)
    issues += plot_issues(pg.evaluate("LV.plots()"))
    built = {}
    for it in sched:  # when each scene is fully built: the end of its last reveal
        built[it["scene"]] = max(built.get(it["scene"], 0), it["end"])
    return issues + script_issues(S, T, built)


def motion_issues(pg):
    """Motion check over each whole scene at 10 fps: drawings that face backwards, pass through each other, half-built bars, long still tails."""
    out = pg.evaluate("LV.motion()")
    for i in out:
        i["level"] = "WARN" if i["kind"] == "static-tail" else "FAIL"
    return out


def cmd_lint(d, quiet=False):
    sync_playwright = dep("playwright.sync_api").sync_playwright

    T = json.loads((Path(d) / "timing.json").read_text())
    with sync_playwright() as p:
        b, pg = open_page(p, d)
        issues = lint_page(pg, T, load(d)) + screen_number_issues(d)
        b.close()
    (Path(d) / "lint.json").write_text(json.dumps(issues, indent=1))
    fails = [i for i in issues if i["level"] == "FAIL"]
    if not quiet:
        for i in issues:
            print(
                f"{i['level']:<4} {i.get('scene', '')} {i['kind']}: {i.get('el', '')} {i.get('detail', '')} {('@' + str(i['t'])) if 't' in i else ''}"
            )
        print(f"lint: {len(fails)} FAIL, {len(issues) - len(fails)} WARN")
    return issues


# ---------------------------------------------------------------- stills
def contact_sheets(b, files, tmp, sheet_path, per=9):
    """Grids of frames labelled with the file name, drawn in Chromium (no ffmpeg text filters needed): 3 columns of 640x360
    for landscape, 6 columns of 300x533 for portrait. sheet_path(n) is the PNG of grid n (from 0); tmp holds the page that is drawn."""
    cols, tw = (3, 640) if W > H else (6, 300)
    th = round(tw * H / W)
    per = per if W > H else 12
    sheets, sp = [], b.new_page(viewport={"width": cols * tw, "height": th + 20})
    for i in range(0, len(files), per):
        grp = files[i : i + per]
        sheet = sheet_path(i // per)
        (tmp / "_sheet.html").write_text(  # single-writer: scratch page of this one stills run
            f"<body style='margin:0;background:#fff;font:16px Arial,sans-serif;display:grid;grid-template-columns:repeat({cols},{tw}px)'>"
            + "".join(
                f"<figure style='margin:0;height:{th + 20}px'><img src='{f.resolve().as_uri()}' width={tw} height={th} style='display:block'><figcaption style='padding:1px 8px'>{html.escape(f.stem)}</figcaption></figure>"
                for f in grp
            )
        )
        sp.set_viewport_size({"width": cols * tw, "height": (th + 20) * math.ceil(len(grp) / cols)})
        sp.goto((tmp / "_sheet.html").resolve().as_uri())
        sp.wait_for_function("[...document.images].every(i=>i.complete)")
        sp.screenshot(path=str(sheet))
        sheets.append(sheet)
    (tmp / "_sheet.html").unlink(missing_ok=True)
    return sheets


def cmd_stills(d, extra=()):
    sync_playwright = dep("playwright.sync_api").sync_playwright

    d = Path(d)
    T = json.loads((d / "timing.json").read_text())
    out = d / "stills"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    for old in d.glob("contact-*.png"):
        old.unlink()
    shots = []
    for s in T["scenes"]:
        cs = sorted(set([s["start"] + 0.6] + list(s["cues"].values()) + [s["end"] - 0.45]))
        for t in cs:
            t = min(max(t + 0.5, s["start"] + 0.5), s["end"] - 0.4)
            shots.append((s["id"], round(t, 2)))
    shots += [("x", float(t)) for t in extra]
    shots = sorted(set(shots), key=lambda x: x[1])
    with sync_playwright() as p:
        b, pg = open_page(p, d)
        files = []
        for sid, t in shots:
            pg.evaluate(f"setT({t})")
            f = out / f"{t:07.2f}-{sid}.png"
            pg.screenshot(path=str(f))
            files.append(f)
        # contact sheets: grids of frames (3x3 landscape, 6x2 portrait) labelled with time and scene, drawn in Chromium (no ffmpeg text filters needed)
        sheets = contact_sheets(b, files, out, lambda i: d / f"contact-{i + 1}.png")
        b.close()
    print(f"{len(files)} stills in {out}, contact sheets: " + ", ".join(str(s) for s in sheets))
    return files, sheets
