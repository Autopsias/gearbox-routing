"""init and lang: themes, the design system copy, a new project."""

import lv_theme
from lv_common import CACHE, HERE, VOICES, load
import glob
import json
import shutil
from pathlib import Path

# ---------------------------------------------------------------- init
# a theme pack (see lv_theme.py) is found by name; _ds/theme.css = components.css + theme + the pack's extra CSS, so a theme can
# restyle any component. Its settings reach the scenes template, the kicker, the player and the package.
def copy_ds(d, theme):
    ds = Path(d) / "_ds"
    ds.mkdir(parents=True, exist_ok=True)
    dz = HERE / "design"
    css = (dz / "components.css").read_text() + "\n" + theme.css.read_text()
    if theme.extra_css:
        css += "\n" + theme.extra_css.read_text()
        shutil.copy(theme.extra_css, ds / theme.extra_css.name)
    (ds / "theme.css").write_text(css)
    for f in ("runtime.js", "DESIGN.md"):
        shutil.copy(dz / f, ds / f)
    for f in theme.css.parent.glob(f"{theme.css.stem}-*"):
        if f.resolve().parent == theme.css.parent.resolve():  # a link to a file elsewhere is no part of the pack
            shutil.copy(f, ds / f.name)  # path-contained: a bare name from glob, checked above
    (ds / "fonts").mkdir(exist_ok=True)
    for f in glob.glob(str(CACHE / "fonts" / "*.ttf")):
        shutil.copy(f, ds / "fonts")


def cmd_init(d, theme_arg=None, style=None):
    d = Path(d)
    if style not in (None, *STYLES):
        raise SystemExit(f"--style {style}: use one of {', '.join(STYLES)}")
    th = lv_theme.choose(d, theme_arg)  # before mkdir: a theme that is not found stops the run and leaves no empty folder
    d.mkdir(parents=True, exist_ok=True)
    theme, brand = th.ref, th.brand  # recorded by name when found by name, absolute only when a path was given
    copy_ds(d, th)
    print(th.where())
    if (d / "script.json").exists():
        S = load(d)
        if style and S.get("style") != style:
            S["style"] = style
            (d / "script.json").write_text(json.dumps(S, indent=2, ensure_ascii=False))  # single-writer: init writes the new project before any other step runs
            print(f"style is now {style}: set the body class in scenes.html to {STYLES[style] or 'none'}")
        if S.get("theme") != theme and (S.get("theme") is not None or theme_arg):
            S["theme"] = theme
            S["brand"] = brand or ""
            (d / "script.json").write_text(json.dumps(S, indent=2, ensure_ascii=False))  # single-writer: init writes the new project before any other step runs
            if (d / "scenes.html").exists():
                print(
                    f"theme is now {theme}; scenes.html keeps its window.LV_BRAND line: set it to {json.dumps(brand or False)} for this theme's brand mark"
                )
    else:
        (d / "script.json").write_text(  # single-writer: init writes the new project before any other step runs
            json.dumps(
                {
                    "title": "Lesson title",
                    "theme": theme,
                    "brand": brand or "",
                    "style": style or "modern",
                    "lang": "en",
                    "voice": "kokoro:af_heart",
                    "speed": 1.0,
                    "lead_in": 0.45,
                    "gap": 0.32,
                    "tail": 1.0,
                    "pronounce": {},
                    "scenes": [
                        {
                            "id": "s1",
                            "purpose": "hook",
                            "layout": "title",
                            "visual": "what the viewer sees",
                            "narration": "First sentence. [[cue]]Second sentence.",
                        }
                    ],
                },
                indent=2,
            )
        )
    if not (d / "scenes.html").exists():
        body = STYLES[style or load(d).get("style", "modern")]
        (d / "scenes.html").write_text(SCENES_TEMPLATE.replace("__BRAND__", json.dumps(brand or False)).replace("<body>", f'<body class="{body}">' if body else "<body>"))  # single-writer: init writes the new project before any other step runs
    print(f"project ready: {d} (theme {theme})")


STYLES = {"modern": "lv-modern", "hybrid": "lv-modern lv-hybrid", "street": ""}  # style -> body class of scenes.html (MODERN.md, STREET.md)

SCENES_TEMPLATE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>lesson</title>
<link rel="stylesheet" href="_ds/theme.css"></head><body>
<section class="ds-scene" data-scene="s1">
  <div class="ds-kicker" data-anim="fade">Kicker</div>
  <h1 class="ds-display" data-anim="up">Title</h1>
</section>
<script src="timing.js"></script><script>window.LV_BRAND=__BRAND__</script><script src="_ds/runtime.js"></script>
</body></html>
"""


# ---------------------------------------------------------------- translations
def cmd_lang(d, lang):
    d = Path(d)
    t = d / lang
    t.mkdir(exist_ok=True)
    copy_ds(t, lv_theme.choose(d))
    S = load(d)
    S["lang"] = lang
    S["voice"] = VOICES.get(lang, S.get("voice"))
    S["pronounce"] = {}
    (t / "script.json").write_text(json.dumps(S, indent=2, ensure_ascii=False))
    print(
        f"{t}: now translate the narration in script.json (tight: about the English word count), caption_replace and title; "
        f'voice set to {S["voice"]}. Then: lv.py dub {d} {lang}, and add "{lang}" to "dubs" in {d / "script.json"}'
    )
