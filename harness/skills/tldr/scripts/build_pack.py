#!/usr/bin/env python3
"""Build the matrioska (layered pack): ONE self-contained HTML, every tldr output nested by depth.

    uv run --no-project --with pillow --with pikepdf python build_pack.py pack.json OUT.html [--no-video]

Design C: light ground, white nested cards (two shells peek out under every level that holds another,
deeper levels sit further in), a frosted bar with a segmented level control (minutes chip, orange on the
active level), the system font stack. Every key feature works with scripts off (the iPhone file preview).

Levels are OPTIONAL and come from the outputs that exist, in depth order: Watch (video), Slides (deck PDF),
then pack.json "levels" in order (the short version first, the full document last). At least two levels.
Level 1 always opens with the proposal: pill, title, the governing sentence and three tiles. With a video,
the video sits next to the governing sentence; without one (no "video" key, or --no-video) the proposal
takes the full width and the first remaining output follows it inside level 1. Counts, the bar, the
go-deeper buttons, the dolls, the doors and the downloads renumber themselves.

The governing sentence is word for word the same in every layer: the build stops when a document level,
the slides PDF or a level PDF does not carry it.

pack.json keys (paths relative to pack.json):
  title                       the page <title>
  file_stem                   start of every PDF file name ("Public EV charging" -> "Public EV charging - slides.pdf")
  eyebrow, mark, logo         line above the pill; confidentiality line; optional logo image for the bar
  opening                     {title, governing, why, different, ask}: the proposal card (tiles reuse the explainer's opening words)
  video                       optional: the `lv.py phone` folder (video.mp4, voice-<lang>.m4a, poster.jpg, lesson.json)
  slides                      optional: {"pdf": "deck.pdf"}
  levels                      [{key, title, html, kind: "page"|"doc", sub, pdf, mins, done, units, scroll_charts, phone_zoom, source}]
  doors                       optional {"from>to": {"<unit index>": <h2 index> | "h2:<i>" | "h3:<heading start>"}}
  ledger                      optional ledger.md: doors from data-claims elements (used for a pair that "doors" does not name)
  files_note                  optional line under the downloads
A door goes from unit n of a level (the n-th element matching that level's "units" selector; "h2" means the
door closes that section) to a heading of the next level down.
Needs pdftoppm, pdfinfo, pdftotext; Pillow (WebP slides); pikepdf (lossless PDF repack; without it the PDFs go in as they are).
"""
import base64
import html
import io
import json
import os
import re
import subprocess
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pack_parts import deck_slides, doll, rings, slides_body, watch_media  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.join(HERE, '..', 'assets', 'pack')
WPM = 230
COUNT = {2: 'Two', 3: 'Three', 4: 'Four', 5: 'Five', 6: 'Six', 7: 'Seven'}
SANS = '-apple-system,BlinkMacSystemFont,"SF Pro Text",Inter,"Segoe UI",Roboto,Arial,sans-serif'
E = html.escape


def b64(b):
    return base64.b64encode(b).decode()


def body_of(s):
    m = re.search(r'<body[^>]*>(.*)</body>', s, re.S)
    if not m:
        raise SystemExit('no <body> in a level document')
    return m.group(1)


def css_of(s):
    return '\n'.join(re.findall(r'<style[^>]*>(.*?)</style>', s, re.S))


def strip_dark(css):
    """Remove @media (prefers-color-scheme:dark){...} blocks (the pack is light only)."""
    out, i = [], 0
    while True:
        j = css.find('@media (prefers-color-scheme:dark)', i)
        if j < 0:
            out.append(css[i:])
            break
        out.append(css[i:j])
        k = css.index('{', j) + 1
        d = 1
        while d:
            d += {'{': 1, '}': -1}.get(css[k], 0)
            k += 1
        i = k
    return ''.join(out)


def scope_doc_css(css):
    """Document CSS -> shadow root CSS: html/:root -> :host, body -> .mx-body."""
    css = strip_dark(css)
    css = re.sub(r'@page[^{]*\{[^}]*\}', '', css)
    css = re.sub(r'(?<![\w.#-]):root(?![\w-])', ':host', css)
    css = re.sub(r'(?<![\w.#:-])html(?=\s*[,{])', ':host', css)
    css = re.sub(r'(?<![\w.#:-])body(?=\s*[,{])', '.mx-body', css)
    return css


DOOR_CSS = """
h1,h2,h3,section,figure,.mx-anchor{scroll-margin-top:86px}
[tabindex="-1"]:focus{outline:none}
.mx-door{display:flex;align-items:center;gap:12px;width:100%;margin:18px 0 6px;padding:11px 14px;min-height:50px;
 background:#F2F1EE;border:0;border-radius:14px;color:#16161A;font:600 13px/1.35 """ + SANS + """;
 text-align:left;cursor:pointer;-webkit-tap-highlight-color:transparent;transition:background .15s}
.mx-door:hover{background:#E4E2DD}.mx-door:focus-visible{outline:3px solid #02167D;outline-offset:2px}
.mx-door small{display:block;font-weight:400;color:#6B6964;font-size:11.5px;margin-top:2px}
.mx-door svg{flex:0 0 24px;width:24px;height:24px}
.mx-door .mx-go{margin-left:auto;flex:0 0 auto;font-size:15px;color:#B23D00}
.mx-flash{animation:mxflash 1.6s ease-out 1}
@keyframes mxflash{0%{box-shadow:0 0 0 6px rgba(255,90,0,.35)}100%{box-shadow:0 0 0 6px rgba(255,90,0,0)}}
@media (prefers-reduced-motion:reduce){.mx-flash{animation:none}.mx-door{transition:none}}
.mx-scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
.mx-swipe{display:none}
@media print{.mx-door{display:none}}
"""
PAGE_EXTRA = (":host{display:block;background:#fff;overflow-x:clip}.mx-body{max-width:980px;margin:0 auto;background:#fff}"
              "main{margin:0 auto;padding-top:4px}header.mark>svg{display:none}header.mark{justify-content:flex-start}")
DOC_EXTRA = """:host{display:block;background:#fff;overflow-x:clip}
.mx-body{zoom:1.25;max-width:784px;margin:0 auto;padding:4px 16px 20px;background:#fff}
.your-workspace-head img{display:none}
@media (max-width:760px){.mx-body{zoom:1.18;padding:4px 6px 14px}
 [style*="grid-template-columns"]{grid-template-columns:1fr 1fr!important}
 .mx-scroll>svg.svg{min-width:560px}
 .mx-swipe{display:block;font-size:8.4pt;color:#6B6964;margin:0 0 8px}
 table{display:block;overflow-x:auto;-webkit-overflow-scrolling:touch}}
"""


def page_level(s):
    """The explainer page (tldr kit): drop its skip link and its own full-document link and card."""
    b = body_of(s)
    b = re.sub(r'<a class="skip".*?</a>', '', b, flags=re.S)
    b = re.sub(r'<!-- tldr:full-doc-link -->.*?<!-- /tldr:full-doc-link -->', '', b, flags=re.S)
    b = re.sub(r'<!-- tldr:full-doc -->.*?<!-- /tldr:full-doc -->', '', b, flags=re.S)
    if '<script' in b or 'fd-download' in b:
        raise SystemExit('the short version still carries a script or the embedded full document: build it on the tldr kit without one')
    return f'<style>{scope_doc_css(css_of(s))}{PAGE_EXTRA}{DOOR_CSS}</style><div class="mx-body">{b}</div>'


def doc_level(s, L):
    """A document level: wide charts scroll sideways on a phone instead of shrinking."""
    b = body_of(s)
    if '<script' in b:
        raise SystemExit(f'level {L["key"]} carries a script')
    if L.get('scroll_charts', True):
        b = re.sub(r'(<svg [^>]*class="svg(?: [^"]*)?"[^>]*>.*?</svg>)',
                   lambda m: m.group(1) if 'class="svg sm"' in m.group(1)
                   else '<div class="mx-scroll">' + m.group(1) + '</div><p class="mx-swipe">Swipe the chart sideways to see all of it.</p>', b, flags=re.S)
    extra = DOC_EXTRA + (f'@media (max-width:760px){{.mx-body{{zoom:{L["phone_zoom"]}}}}}' if L.get('phone_zoom') else '')
    return f'<style>{scope_doc_css(css_of(s))}{extra}{DOOR_CSS}</style><div class="mx-body">{b}</div>'


def text_of(s):
    s = re.sub(r'(?is)<(script|style|template)[^>]*>.*?</\1>', ' ', s)
    return html.unescape(re.sub(r'<[^>]+>', ' ', s))


def norm(t):
    t = t.replace('­', '').replace(' ', ' ').replace('’', "'").replace('ﬁ', 'fi').replace('ﬂ', 'fl')
    return re.sub(r'\s+', ' ', t).strip()


def pdf_text(f):
    return subprocess.run(['pdftotext', '-enc', 'UTF-8', f, '-'], capture_output=True, text=True, check=True).stdout


def pdf_pages(f):
    m = re.search(r'Pages:\s+(\d+)', subprocess.run(['pdfinfo', f], capture_output=True, text=True, check=True).stdout)
    if not m:
        raise SystemExit(f'pdfinfo gave no page count for {f}')
    return int(m.group(1))


def pdf_bytes(f):
    """The PDF, losslessly repacked (object streams, recompressed streams) when pikepdf is there."""
    try:
        import pikepdf  # type: ignore
    except ImportError:
        print('warning: pikepdf missing, PDFs go in unrepacked (run under uv --with pikepdf)', file=sys.stderr)
        return open(f, 'rb').read()
    buf = io.BytesIO()  # in memory: no shared cache that a second PDF of the same name could hit
    with pikepdf.open(f) as pdf:
        pdf.save(buf, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate, recompress_flate=True)
    return buf.getvalue()


# ---------- headings, ledger and doors ----------
def headings(s):
    """[(tag, index within tag, text, label)] of h2 and h3 in document order; label = "<n>. <text>" for numbered headings."""
    out, n = [], {'h2': 0, 'h3': 0}
    for m in re.finditer(r'<(h[23])\b[^>]*>(.*?)</\1>', body_of(s), re.S):
        t, inner = m.group(1), re.sub(r'(?is)<small\b.*?</small>', '', m.group(2))
        num = re.search(r'<span class="n"[^>]*>(.*?)</span>', inner, re.S)
        txt = norm(text_of(inner))
        label = f'{norm(text_of(num.group(1)))}. {norm(text_of(inner.replace(num.group(0), "")))}' if num else txt
        out.append((t, n[t], txt, label))
        n[t] += 1
    return out


def read_ledger(path):
    """id -> (source, locator) from the ledger table."""
    rows = {}
    for line in open(path, encoding='utf-8'):
        c = [x.strip() for x in line.strip().strip('|').split('|')]
        if len(c) >= 5 and re.fullmatch(r'[A-Z0-9-]*C\d+', c[0]):
            rows[c[0]] = (c[3], c[4])
    return rows


def resolve(locator, hs):
    """First locator token that names a heading: §n (numbered heading, else the n-th h2) or §Name."""
    for tok in re.findall(r'§\s*([^;,]+)', locator):
        tok = tok.strip()
        num = re.match(r'(\d+)\b', tok)
        if num:
            n = num.group(1)
            hit = next((h for h in hs if h[0] == 'h2' and re.match(n + r'(?!\d)', h[2])), None)
            if not hit:
                h2 = [h for h in hs if h[0] == 'h2']
                hit = h2[int(n) - 1] if 0 < int(n) <= len(h2) else None
        else:
            hit = next((h for h in hs if h[2].lower().startswith(tok.lower())), None)
        if hit:
            return hit
    return None


def spec_heading(spec, hs):
    """Explicit door target: 3 or "h2:3" -> the 4th h2; "h3:Food" -> the first h3 that starts with "Food"."""
    if isinstance(spec, int) or re.fullmatch(r'h2:\d+', str(spec)):
        i = spec if isinstance(spec, int) else int(spec[3:])
        return next((h for h in hs if h[0] == 'h2' and h[1] == i), None)
    if str(spec).startswith('h3:'):
        return next((h for h in hs if h[0] == 'h3' and h[2].startswith(spec[3:])), None)
    return None


def door(frm, unit, T, h):
    tag, idx, _, label = h
    return dict(frm=frm, unit=unit, to=T['key'], tag=tag, idx=idx, label=('Part: ' if tag == 'h3' else 'Section ') + label)


def door_map(docs, explicit, ledger):
    """Doors between consecutive document levels: the explicit map in pack.json first, else the ledger's data-claims."""
    doors, misses = [], []
    for A, B in zip(docs, docs[1:]):
        pair = explicit.get(f'{A["key"]}>{B["key"]}')
        if pair is not None:
            for unit, spec in sorted(pair.items(), key=lambda x: int(x[0])):
                h = spec_heading(spec, B['heads'])
                if h:
                    doors.append(door(A['key'], int(unit), B, h))
                else:
                    misses.append(f'{A["key"]}[{unit}] -> {spec}')
            continue
        if not ledger or B.get('source') is None:
            continue
        for i, m in enumerate(re.finditer(r'data-claims="([^"]+)"', A['raw'])):
            h = None
            for cid in m.group(1).split():
                src, loc = ledger.get(cid, (None, ''))
                if src == B['source'] and (h := resolve(loc, B['heads'])):
                    break
            if h:
                doors.append(door(A['key'], i, B, h))
            else:
                misses.append(f'{A["key"]}[{i}] {m.group(1)}')
    return doors, misses


def mins(n):
    return f'{max(1, round(n))} min'


def collect_levels(cfg, P, no_video):
    """Levels in depth order, each optional: Watch, Slides, then the documents."""
    levels: list[dict[str, Any]] = []
    media = None
    if cfg.get('video') and not no_video:
        media = watch_media(P(cfg['video']))
        levels.append(dict(key='story', short='Watch', title='The video', name='the video', mins=mins(media[2]['duration'] / 60)))
    slides = []
    if cfg.get('slides'):
        pdf = P(cfg['slides']['pdf'])
        slides = deck_slides(pdf)
        levels.append(dict(key='slides', short='Slides', title='The slides', name=f'the {len(slides)} slides', mins=f'{len(slides)} slides',
                           pdf=pdf, dl_name='slides', sub=cfg['slides'].get('sub', f'The same story on {len(slides)} slides, to flick through or to present.'),
                           done='Those are the slides.'))
    docs = cfg.get('levels', [])
    for j, D in enumerate(docs):
        raw = open(P(D['html']), encoding='utf-8').read()
        levels.append(dict(D, raw=raw, heads=headings(raw), pdf=P(D['pdf']) if D.get('pdf') else None,
                           short=D.get('short') or ('Full' if j == len(docs) - 1 else D['key'].capitalize()),
                           name=D.get('name') or D['title'][0].lower() + D['title'][1:], dl_name=(D.get('name') or D['title']).removeprefix('The ').removeprefix('the '),
                           mins=D.get('mins') or mins(len(text_of(body_of(raw)).split()) / WPM)))
    if len(levels) < 2:
        raise SystemExit(f'a matrioska needs at least two levels; this pack has {len(levels)} ({[L["short"] for L in levels]})')
    for n, L in enumerate(levels, 1):
        L['n'], L['id'] = n, f'mx-l{n}'
    return levels, media, slides


def check_governing(gov, levels):
    """The governing sentence, word for word, in every text layer: each document level, the slides PDF and each level PDF."""
    want, missing = norm(gov), []
    for L in levels:
        if 'raw' in L and want not in norm(text_of(body_of(L['raw']))):
            missing.append(L['html'])
        if L.get('pdf') and want not in norm(pdf_text(L['pdf'])):
            missing.append(os.path.basename(L['pdf']))
    if missing:
        raise SystemExit(f'the governing sentence is not word for word in: {missing}')
    return len(levels)


def downloads_block(cfg, levels, media):
    """The downloads list: one losslessly repacked PDF per level that has one; none when no level has a PDF."""
    mark = cfg.get('mark', '')
    pdfs = [L for L in levels if L.get('pdf')]
    stem = cfg.get('file_stem', cfg['title'])
    dl_items = ''
    for L in pdfs:
        pb = pdf_bytes(L['pdf'])
        dl_items += (f'<li><a class="mx-dl" id="mx-dl-{L["key"]}" download="{E(stem)} - {E(L["dl_name"])}.pdf" href="data:application/pdf;base64,{b64(pb)}">'
                     f'<span class="mx-dl__i" aria-hidden="true">PDF</span><span><b>{E(L["title"])}</b><small>{pdf_pages(L["pdf"])} pages · {len(pb) // 1024} KB</small></span>'
                     '<span class="mx-dl__a" aria-hidden="true">↓</span></a></li>')
    files_note = cfg.get('files_note', 'The video plays inside this file.' if media else '')
    return ('<section class="mx-downloads" id="mx-downloads" aria-label="Downloads"><p class="mx-kick">Take it with you</p>'
                 f'<h2 class="mx-anchor" tabindex="-1">Downloads</h2><ul class="mx-dls">{dl_items}</ul>'
                 '<p class="mx-dl__hint" id="mx-dl-hint" hidden>This preview cannot save files. Every level above holds the same text as its PDF.</p>'
                 + (f'<p class="mx-files">{E(files_note)}</p>' if files_note else '')
                 + f'<p class="mx-foot__mark">{E(cfg.get("eyebrow", ""))} · {E(mark)}</p></section>') if pdfs else ''


def load_cfg(cfg_path):
    try:
        with open(cfg_path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise SystemExit(f'pack.json: cannot read {cfg_path}: {e}')


def build(cfg_path, out, no_video=False):
    base = os.path.dirname(os.path.abspath(cfg_path))

    def P(p):
        return os.path.join(base, p)

    cfg = load_cfg(cfg_path)
    op = cfg['opening']
    levels, media, slides = collect_levels(cfg, P, no_video)
    N = len(levels)
    numw = COUNT.get(N, str(N))
    check_governing(op['governing'], levels)
    docs = [L for L in levels if 'raw' in L]
    doors, misses = door_map(docs, cfg.get('doors', {}), read_ledger(P(cfg['ledger'])) if cfg.get('ledger') else {})
    mark = cfg.get('mark', '')

    def dolls(n):
        return '<span class="mx-dolls">' + ''.join(
            f'<a href="#{L["id"]}" data-go="{L["id"]}" aria-label="Level {L["n"]}: {E(L["short"])}">{doll(L["n"], L["n"] == n)}</a>' for L in levels) + '</span>'

    def head(L):
        dl = f'<a class="mx-pdf" href="#mx-downloads" data-dl="{L["key"]}"><span aria-hidden="true">↓</span> Download as PDF</a>' if L.get('pdf') else ''
        return (f'<header class="mx-head">{rings(L["n"], N)}<div class="mx-head__t">'
                f'<p class="mx-kick">Level {L["n"]} of {N} · {L["mins"]}</p><h2 class="mx-anchor" tabindex="-1">{E(L["title"])}</h2>'
                f'<p class="mx-head__sub">{E(L.get("sub", ""))}</p></div>{dl}</header>')

    def foot(L):
        n = L['n']
        done = f'{numw} levels, each one opens the next.' if n == 1 else ('This is the innermost level.' if n == N else L.get('done') or f'That is {L["name"]}.')
        left = f'<div class="mx-foot__l">{dolls(n)}<p class="mx-foot__t"><b>{E(done)}</b><br>You are on level {n} of {N}.'
        if n == N:
            return (f'<footer class="mx-foot">{left} There is nothing deeper than this.</p></div>'
                    '<a class="mx-btn mx-btn--ghost" href="#mx-l1" data-go="mx-l1">Back to the top <span class="mx-btn__a" aria-hidden="true">↑</span></a></footer>')
        nx = levels[n]
        return (f'<footer class="mx-foot">{left} Every level is complete on its own.</p></div>'
                f'<a class="mx-btn" href="#{nx["id"]}" data-go="{nx["id"]}">Go one level deeper: {E(nx["name"])} <span class="mx-btn__a" aria-hidden="true">→</span></a></footer>')

    def body(L):
        if L['key'] == 'slides':
            return slides_body(slides)
        inner = page_level(L['raw']) if L.get('kind', 'doc') == 'page' else doc_level(L['raw'], L)
        derived = ' data-derived="1"' if L.get('kind', 'doc') == 'page' else ''  # written from the ledger: pack_lint checks its numbers
        return f'<div class="mx-doc" id="mx-doc-{L["key"]}" data-doc="{L["key"]}"{derived}><template shadowrootmode="open">{inner}</template></div>'

    tiles = ''.join(f'<div class="mx-tile"><h3><i style="background:{c}"></i>{t}</h3><p>{E(op[k])}</p></div>'
                    for k, t, c in (('why', 'Why it matters', '#FF5A00'), ('different', 'What is different', '#02167D'), ('ask', 'What we ask', '#02911A')))
    proposal = (f'<p class="mx-eyebrow"><span>{E(cfg.get("eyebrow", ""))}</span><span class="mx-eyebrow__mark">{E(mark)}</span></p>'
                f'<p class="mx-pill">Our proposal</p><h1 class="mx-anchor" tabindex="-1">{E(op["title"])}</h1><p class="mx-gov">{E(op["governing"])}</p>')
    secs = []
    for L in levels:
        cls = 'mx-level' + (' mx-level--first' if L['n'] == 1 else '') + (' mx-level--last' if L['n'] == N else '')
        lab = f'Level {L["n"]}: ' + ('our proposal and ' if L['n'] == 1 else '') + L['name']
        s = f'<section class="{cls}" id="{L["id"]}" data-level="{L["n"]}" aria-label="{E(lab)}">'
        if L['n'] == 1 and media:
            s += (f'<div class="mx-top"><div>{proposal}</div><div class="mx-vidbox" id="mx-watch">{media[0]}'
                  f'<div class="mx-vmeta"><span class="mx-tag">{L["mins"]}</span><span class="mx-tag mx-tag--x">The story in one video</span>{media[1]}</div>'
                  f'<p class="mx-help mx-help--box" id="mx-help" hidden></p></div></div><div class="mx-tiles">{tiles}</div>')
        elif L['n'] == 1:
            s += f'<div class="mx-top mx-top--solo"><div>{proposal}</div></div><div class="mx-tiles">{tiles}</div><div class="mx-l1-body">{head(L)}{body(L)}</div>'
        else:
            s += head(L) + body(L)
        secs.append(s + foot(L) + '</section>')

    downloads = downloads_block(cfg, levels, media)

    logo = ''
    if cfg.get('logo'):
        lp = P(cfg['logo'])
        mime = 'image/svg+xml' if lp.endswith('.svg') else 'image/png'
        logo = f'<img class="mx-bar__logo" src="data:{mime};base64,{b64(open(lp, "rb").read())}" alt="{E(cfg.get("logo_alt", ""))}">'
    nav = ''.join(f'<a class="mx-step" href="#{L["id"]}" data-go="{L["id"]}" data-level="{L["n"]}">{E(L["short"])}<i>{L["mins"]}</i></a>' for L in levels)
    jscfg = dict(names={L['key']: L['name'] for L in levels}, lvl={L['key']: L['n'] for L in levels}, docs=[L['key'] for L in docs],
                 units={L['key']: L.get('units', '[data-claims]') for L in docs}, doors=doors)
    css = open(os.path.join(KIT, 'shell.css'), encoding='utf-8').read()
    js = open(os.path.join(KIT, 'shell.js'), encoding='utf-8').read().replace('/*CFG*/{}', json.dumps(jscfg, ensure_ascii=False).replace('</', '<\\/'))
    doc = (f'<!DOCTYPE html>\n<html lang="{E(cfg.get("lang", "en"))}"><head><meta charset="utf-8">\n'
           '<meta name="viewport" content="width=device-width, initial-scale=1">\n<meta name="color-scheme" content="light">\n'
           f'<title>{E(cfg["title"])}</title>\n<style>{css}</style></head>\n<body>\n'
           '<a class="mx-skip" href="#mx-l1" data-go="mx-l1">Skip to the proposal</a>\n'
           f'<nav class="mx-bar" id="mx-bar" aria-label="{numw} levels, each one deeper"><div class="mx-bar__in">{logo}<div class="mx-seg">{nav}</div>'
           f'<span class="mx-bar__mark">{E(mark)}</span></div></nav>\n<main id="mx-main">\n' + '\n'.join(secs) + '\n' + downloads + '\n</main>\n'
           '<button class="mx-return" id="mx-return" type="button" hidden><span aria-hidden="true">↩</span><span id="mx-return-t">Back to where you were</span></button>\n'
           f'<script>{js}</script>\n</body></html>')
    vids = re.findall(r'<video[^>]*>.*?</video>', doc, re.S)
    assert len(vids) == (1 if media else 0) and all('<track' not in v for v in vids), 'one video at most, and no <track> in its markup (iPhone preview)'
    assert doc.count(f'<p class="mx-gov">{E(op["governing"])}</p>') == 1, 'the governing sentence heads level 1 once'
    open(out, 'w', encoding='utf-8').write(doc)  # single-writer: the one output file of this build run
    print(json.dumps(dict(out=out, mb=round(len(doc.encode()) / 1e6, 2), levels=[L['short'] for L in levels], video=bool(media),
                          slides=len(slides), doors=len(doors), doors_unresolved=misses, governing_checked_in=len(docs) + sum(1 for L in levels if L.get('pdf'))), ensure_ascii=False))


if __name__ == '__main__':
    a = sys.argv[1:]
    pos = [x for x in a if not x.startswith('--')]
    if len(pos) != 2:
        raise SystemExit(__doc__)
    build(pos[0], pos[1], no_video='--no-video' in a)
