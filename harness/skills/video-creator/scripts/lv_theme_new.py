"""Theme pack helpers: lv.py theme new | check | sheet.

new    writes a starting pack (css + json) from the neutral pack, every token listed with a one-line note.
check  finds missing tokens, text/background pairs under WCAG AA, unknown settings and assets the renderer would not copy.
sheet  one still per layout of the component set, on one contact sheet PNG.
"""

import json
import re
import sys
import tempfile
from pathlib import Path

import lv_theme
from lv_common import HERE

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "contrast-pairs.json"
COMPONENTS = HERE / "design" / "components.css"
NEUTRAL = lv_theme.ENGINE_THEMES / "neutral.css"
NOTES = {
    "bg": "paper colour of every light scene",
    "surface": "cards, panels, tags and prompts sit on this",
    "ink": "main text colour",
    "ink-2": "secondary text: leads and body copy",
    "muted": "quiet text: kickers, credits, captions of numbers",
    "line": "borders and card shadows",
    "accent": "the one highlight colour (one idea per scene gets it)",
    "accent-soft": "pale tint of the accent: the highlighter behind a marked word",
    "good": "the 'good' colour: text and bars",
    "good-soft": "pale tint of good: the positive panel on a light scene",
    "info": "the 'info' colour: text and bars",
    "info-soft": "pale tint of info",
    "dark-bg": "paper colour of the one dark scene",
    "dark-ink": "text colour on a dark scene",
    "dark-ink-2": "secondary text on a dark scene",
    "idx-fg-dark": "number on the number badge in a dark scene (the badge itself is dark-ink)",
    "good-soft-dark": "the positive panel on a dark scene: a deep tone, so light text reads on it",
    "mark-dark": "the highlighter behind a marked word on a dark scene",
    "font": "text font; keep the family name LV Sans so lint can see it loaded",
    "mono": "prompt font; keep the family name LV Mono",
    "t-display": "size of the title-card headline",
    "t-h1": "size of a statement headline",
    "t-h2": "size of a content headline",
    "t-lead": "size of the supporting sentence",
    "t-body": "size of body text",
    "t-meta": "size of the small caps label (nothing may go under 24px)",
    "t-cap": "size of the subtitle text the player shows",
    "pad-x": "left and right margin of every scene",
    "pad-top": "top margin of every scene",
    "cap-zone": "bottom strip kept free for captions",
    "radius": "corner radius of cards, panels and frames",
}
LAYOUTS = {  # the component set of design/DESIGN.md, one scene each
    "title": '<div class="ds-kicker">Course · Week 1</div><h1 class="ds-display">A title with <span class="ds-accent">one accent</span></h1><p class="ds-lead">One supporting sentence under the headline.</p>',
    "statement": '<div class="ds-kicker">Statement</div><div class="ds-statement"><span class="ds-line">Short.</span><span class="ds-line ds-accent">Sharp.</span></div>',
    "content": '<div class="ds-kicker">Content</div><h2 class="ds-h2">A headline with a <span class="ds-mark" style="--m:1">marked word</span></h2><p class="ds-body">Body text in the secondary ink, then <span class="ds-good">good</span>, <span class="ds-info">info</span> and <span class="ds-dim">dim</span>.</p>',
    "tags": '<div class="ds-kicker">Tags</div><h2 class="ds-h2">Short pills</h2><div class="ds-tags"><span class="ds-tag">first</span><span class="ds-tag">second</span><span class="ds-tag">third</span></div>',
    "before-after": '<div class="ds-kicker">Before and after</div><h2 class="ds-h2">A or B</h2><div class="ds-vs"><div class="ds-panel is-bad"><div class="ds-label">Before</div><p class="ds-body">The old way.</p></div><div class="ds-arrow">→</div><div class="ds-panel is-good"><div class="ds-label">After</div><p class="ds-body">The new way.</p></div></div>',
    "bars": '<div class="ds-kicker">Numbers</div><h2 class="ds-h2">Two numbers</h2><div class="ds-bars"><div class="ds-barcol"><div class="ds-num">12</div><div class="ds-bar" style="height:40%"></div><div class="ds-label">Before</div><div class="ds-sub">minutes</div></div><div class="ds-barcol"><div class="ds-num ds-accent">4</div><div class="ds-bar is-accent" style="height:15%"></div><div class="ds-label">After</div><div class="ds-sub">minutes</div></div></div>',
    "stat": '<div class="ds-kicker">One number</div><div class="ds-stat"><div class="ds-num ds-accent">87%</div><p class="ds-body">of the readers finish the lesson.</p></div>',
    "cards": '<div class="ds-kicker">Cards</div><h2 class="ds-h2">Three options</h2><div class="ds-cards">' + "".join('<div class="ds-card"><span class="ds-idx">%d</span><div class="ds-card-title">Option %d</div><div class="ds-card-meta">meta</div><div class="ds-card-body">What this one does.</div></div>' % (i, i) for i in (1, 2, 3)) + "</div>",
    "steps": '<div class="ds-kicker">Steps</div><h2 class="ds-h2">Three habits</h2><div class="ds-steps">' + "".join('<div class="ds-step"><span class="ds-idx is-accent">%d</span><div><div class="ds-step-title">Step %d</div><div class="ds-step-body">What to do.</div></div></div>' % (i, i) for i in (1, 2, 3)) + "</div>",
    "prompt": '<div class="ds-kicker">Prompt</div><div class="ds-who">You</div><div class="ds-prompt"><span>Explain this in plain words.</span><span class="ds-caret"></span></div>',
    "quote": '<div class="ds-kicker">Quote</div><div class="ds-quote">A short quotation that fits on two lines.</div><div class="ds-cite">A source, 2026</div>',
    "figure": '<div class="ds-kicker">Figure</div><h2 class="ds-h2">An image from the source</h2><div class="ds-figure"><div class="ds-frame" style="--fig-h:480px"><div class="ds-zoom"><img src="data:image/svg+xml;utf8,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' width=\'800\' height=\'480\'%3E%3Crect width=\'800\' height=\'480\' fill=\'%23ccc\'/%3E%3C/svg%3E"></div></div><figcaption class="ds-credit">Source: a made-up diagram</figcaption></div>',
    "split": '<div class="ds-kicker">Split</div><div class="ds-split"><div><h2 class="ds-h2">Text left</h2><p class="ds-lead">Picture right.</p></div><div class="ds-figure"><div class="ds-frame" style="--fig-h:480px"><div class="ds-zoom"><img src="data:image/svg+xml;utf8,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' width=\'480\' height=\'480\'%3E%3Crect width=\'480\' height=\'480\' fill=\'%23ccc\'/%3E%3C/svg%3E"></div></div></div></div>',
    "chapter": '<div class="ds-chapter-num">2</div><div class="ds-chapter-title">A chapter title</div>',
    "dark-cards": '<div class="ds-kicker">Dark scene</div><h2 class="ds-h2">Cards and a <span class="ds-mark" style="--m:1">mark</span></h2><div class="ds-cards">' + "".join('<div class="ds-card"><span class="ds-idx">%d</span><div class="ds-card-title">Option %d</div><div class="ds-card-body">What this one does.</div></div>' % (i, i) for i in (1, 2, 3)) + "</div>",
    "dark-before-after": '<div class="ds-kicker">Dark scene</div><h2 class="ds-h2">A or B</h2><div class="ds-vs"><div class="ds-panel is-bad"><div class="ds-label">Before</div><p class="ds-body">The old way.</p></div><div class="ds-arrow">→</div><div class="ds-panel is-good"><div class="ds-label">After</div><p class="ds-body">The new way.</p></div></div>',
}


def strip_comments(css):
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def tokens_of(css):
    """The --name: value declarations of a stylesheet (the last one of a name wins)."""
    return {m[0]: m[1].strip() for m in re.findall(r"--([\w-]+)\s*:\s*([^;{}]+)", strip_comments(css))}


def required_tokens(components=COMPONENTS):
    """Tokens that components.css uses as var(--x) with no CSS fallback (var(--x,3) is optional)."""
    return sorted(set(re.findall(r"var\(--([\w-]+)\s*\)", strip_comments(components.read_text()))))


def parse_color(v):
    v = v.strip().lower()
    m = re.fullmatch(r"#([0-9a-f]{3,8})", v)
    if m:
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) in (6, 8):
            return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))
    m = re.fullmatch(r"rgba?\(\s*(\d+)[ ,]+(\d+)[ ,]+(\d+).*\)", v)  # shortcut: alpha is ignored, so a translucent fill is read as opaque
    return tuple(int(x) for x in m.groups()) if m else None


def luminance(rgb):
    lin = [(c / 255 / 12.92) if c / 255 <= 0.03928 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def resolve(expr, tokens, depth=0):
    """An alternatives string such as 'idx-fg-dark?bg' -> the first colour text that is defined, else None."""
    for alt in expr.split("?"):
        v = alt if alt.startswith(("#", "rgb")) else tokens.get(alt)
        if v is None:
            continue
        m = re.fullmatch(r"var\(--([\w-]+)(?:\s*,\s*(.*))?\)", v.strip())
        if m and depth < 8:
            v = resolve(m.group(1), tokens, depth + 1) or (m.group(2) or None)
        if v:
            return v
    return None


def load_pairs():
    return json.loads(FIXTURE.read_text())


def pair_ratios(tokens, rows=None):
    """[(row, ratio or None)]: the contrast of every fixture row for a pack's tokens (None: a colour is missing or unreadable)."""
    out = []
    for r in rows or load_pairs():
        fg, bg = (parse_color(resolve(r[k], tokens) or "") for k in ("fg", "bg"))
        out.append((r, ratio(fg, bg) if fg and bg else None))
    return out


def threshold(row):
    return 3.0 if row["large"] else 4.5


def asset_names(css_text):
    refs = re.findall(r"url\(\s*[\"']?([^)\"']+?)[\"']?\s*\)", strip_comments(css_text))
    return [r for r in refs if not r.startswith(("fonts/", "data:", "http", "#"))]


def check(ref):
    """(faults, number of pairs tested): one text per fault."""
    try:
        th = lv_theme.find(ref)
    except SystemExit as e:
        if ".json" not in str(e):  # a bad settings file is a fault of the pack; a pack that is not found stops the run
            raise
        return [f"settings: {e}"], 0
    css, faults = th.css, []
    text = css.read_text()
    toks = tokens_of(text)
    for t in required_tokens():
        if t not in toks:
            faults.append(f"missing token --{t}: components.css uses it with no fallback")
    try:
        lv_theme.settings_of(css)
    except SystemExit as e:
        faults.append(f"settings: {e}")
    rows = load_pairs()
    for r, x in pair_ratios(toks, rows):
        need = threshold(r)
        where = f"{r['selector']} ({r['layout']}, {r['mode']}): {r['fg']} on {r['bg']}"
        if x is None:
            if not any(f.startswith("missing token") for f in faults):  # a missing token is already reported
                faults.append(f"unreadable colour in a pair, cannot test: {where}")
        elif x < need:
            faults.append(f"contrast {x:.2f}:1 is under {need:g}:1 for {where}")
    faults += asset_faults(th, text)
    return faults, len(rows)


def asset_faults(th, text):
    """Faults of the files a pack names: each must sit beside it and be named <name>-*."""
    css, name, extra, faults = th.css, th.name, th.extra_css, []
    for ref_ in dict.fromkeys(asset_names(text) + (asset_names(extra.read_text()) if extra else [])):
        if not (css.parent / ref_).is_file():
            faults.append(f"asset '{ref_}' is named in the pack but is not beside it")
        elif not ref_.startswith(f"{name}-"):
            faults.append(f"asset '{ref_}' is beside the pack but not named {name}-*: the renderer copies only {name}-* files")
    return faults


def cmd_new(name, repo=None):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise SystemExit(f"theme name '{name}' must be lowercase letters, digits and dashes")
    top = Path(repo).resolve() if repo else lv_theme.git_top()
    if not top:
        raise SystemExit("not inside a git repo: pass --repo PATH")
    folder = top / ".claude" / "video-themes"
    css, js = folder / f"{name}.css", folder / f"{name}.json"
    for f in (css, js):
        if f.exists():
            raise SystemExit(f"{f} already exists: theme new never overwrites a pack; pick another name or edit that file")
    src = NEUTRAL.read_text()
    brand = name.replace("-", " ").title()
    lines = [f'/* Theme "{name}" (lv-brand: {brand}): a starting pack made from neutral. Change the values, keep the names;'
             f" then: lv.py theme check {css} and lv.py theme sheet {css}. */"]
    lines += re.findall(r"^@font-face.*$", src, flags=re.M) + ["", ":root{"]
    for k, v in tokens_of(src).items():
        lines.append(f"  --{k}:{v}; /* {NOTES.get(k, 'from the neutral pack')} */")
    lines.append("}")
    folder.mkdir(parents=True, exist_ok=True)
    css.write_text("\n".join(lines) + "\n")
    js.write_text(json.dumps({"brand": brand}, indent=2) + "\n")
    print(f"wrote {css} and {js}")
    return css


def cmd_check(ref):
    faults, n = check(ref)
    for f in faults:
        print(f"FAIL {f}")
    print(f"theme check: {len(faults)} fault(s) in {n} text/background pairs")
    return not faults


def cmd_sheet(ref, out=None):
    from lv_browser import browser, contact_sheets
    from lv_deps import dep
    from lv_project import copy_ds

    th = lv_theme.find(ref)
    tmp = Path(tempfile.mkdtemp(prefix="lv-sheet-"))
    copy_ds(tmp, th)
    scenes = "".join(f'<section class="ds-scene{" is-dark" if n.startswith("dark") else ""}" data-layout="{n}">{h}</section>' for n, h in LAYOUTS.items())
    (tmp / "sheet.html").write_text(
        '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="_ds/theme.css">'
        "<style>.ds-scene{display:none;opacity:1!important}.ds-scene.on{display:flex}</style>" + scenes
    )
    out = Path(out or f"{th.name}-sheet.png").resolve()
    with dep("playwright.sync_api").sync_playwright() as p:
        b = browser(p)
        pg = b.new_page(viewport={"width": 1920, "height": 1080})
        pg.goto((tmp / "sheet.html").as_uri())
        pg.wait_for_function("document.fonts.status==='loaded' && [...document.images].every(i=>i.complete)")
        files = []
        for n in LAYOUTS:
            pg.evaluate("n=>document.querySelectorAll('.ds-scene').forEach(s=>s.classList.toggle('on',s.dataset.layout===n))", n)
            files.append(tmp / f"{n}.png")
            pg.screenshot(path=str(files[-1]))
        contact_sheets(b, files, tmp, lambda i: out, per=len(files))
        b.close()
    print(f"contact sheet of {len(files)} layouts: {out}")
    return True


def main(argv):
    """argv: new NAME [--repo PATH] | check NAME_OR_PATH | sheet NAME_OR_PATH [--out PNG]"""
    usage = "usage: lv.py theme new NAME [--repo PATH] | check NAME_OR_PATH | sheet NAME_OR_PATH [--out PNG]"
    if len(argv) < 2 or argv[0] not in ("new", "check", "sheet"):
        print(usage)
        return 2
    def opt(f):
        return argv[argv.index(f) + 1] if f in argv and argv.index(f) + 1 < len(argv) else None

    if argv[0] == "new":
        cmd_new(argv[1], opt("--repo"))
        return 0
    if argv[0] == "check":
        return 0 if cmd_check(argv[1]) else 1
    return 0 if cmd_sheet(argv[1], opt("--out")) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
