"""The flat look of film.json: each kind of picture as a page section (cards, icons, charts), and its fast draft.
Scene, ITEMS and KINDS also serve the studio look: they say what a scene must hold."""

import html
import math
import re
import subprocess
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from lv_browser import open_page
from lv_assets import REAL
from lv_common import W, put
from lv_deps import dep

MARK = re.compile(r"\[(\d)\]\s*")
DRAFT_FPS, DRAFT_SCALE = 10, 0.5

ICONS = {
    "car": '<path d="M3 16v-4l3-5h9l4 5 2 1v3H3z"/><circle cx="7.5" cy="16.5" r="2"/><circle cx="16.5" cy="16.5" r="2"/>',
    "charger": '<path d="M5 21V4h9v17M3 21h13M14 11h3v6a1.5 1.5 0 0 0 3 0V9l-3-3M10 7l-2 4h3l-2 4"/>',
    "cup": '<path d="M6 8h12l-1.5 13h-9zM5 8V5.5h14V8M7 12h10"/>',
    "laptop": '<path d="M5 5h14v10H5zM2.5 19h19"/>',
    "battery": '<path d="M7 6h10v15H7zM10 6V3h4v3M7 13h10"/>',
    "building": '<path d="M9 21V4h9v17M9 10H4v11M3 21h18M12 8h3M12 12h3M12 16h3"/>',
    "person": '<circle cx="12" cy="8" r="4"/><path d="M4.5 20c1-4 4-6 7.5-6s6.5 2 7.5 6"/>',
    "team": '<circle cx="9" cy="8.5" r="3.5"/><path d="M2.5 19c.8-3.5 3.3-5.2 6.5-5.2s5.7 1.7 6.5 5.2"/><path d="M15.5 5.3a3.5 3.5 0 0 1 0 6.4M18 14.5c2 .8 3.1 2.3 3.5 4.5"/>',
    "page": '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4M9 12h6M9 16h6"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3.5 2"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "cross": '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    "flag": '<path d="M5 21V4h11l-2 4 2 4H5"/>',
    "lock": '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    "chart": '<path d="M4 20h16M7 16v-5M12 16V6M17 16v-8"/>',
    "coin": '<circle cx="12" cy="12" r="8.5"/><path d="M15 9a4 4 0 1 0 0 6M7.5 11h5M7.5 13.5h5"/>',
    "shop": '<path d="M4 10v10h16V10M3 10l2-6h14l2 6zM10 20v-5h4v5"/>',
    "plug": '<path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4"/>',
    "tool": '<path d="M14.5 6.5a4 4 0 0 1 5-1l-2.7 2.7 1 2 2 1 2.2-2.7a4.5 4.5 0 0 1-6 5L8 21l-3-3 7.5-8a4.5 4.5 0 0 1 2-3.5z"/>',
    "chip": '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9.5 2.5V6M14.5 2.5V6M9.5 18v3.5M14.5 18v3.5M2.5 9.5H6M2.5 14.5H6M18 9.5h3.5M18 14.5h3.5"/>',
    "chat": '<path d="M4 5h16v11H11l-5 4v-4H4z"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5.5 5.5"/>',
    "idea": '<path d="M9 17h6M10 20.5h4M12 3a6.5 6.5 0 0 0-3.5 12v2h7v-2A6.5 6.5 0 0 0 12 3z"/>',
    "risk": '<path d="M12 4l9 16H3zM12 10v4.5M12 17v.5"/>',
    "world": '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c3 3 3 14 0 17M12 3.5c-3 3-3 14 0 17"/>',
    "gear": '<circle cx="12" cy="12" r="3.5"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M18.7 5.3l-2.1 2.1M7.4 16.6l-2.1 2.1"/>',
}


class FilmError(SystemExit):
    """film.json is wrong: the message names the scene and the fix."""


# ---------------------------------------------------------------- text helpers
def txt(s):
    """Text for the page: *words* take the accent colour."""
    return re.sub(r"\*([^*]+)\*", r'<span class="ds-accent">\1</span>', html.escape(str(s or ""), quote=False))


def icon(name, where):
    if name not in ICONS and name not in REAL:
        raise FilmError(f"{where}: no icon {name!r}; use one of {', '.join(sorted({*ICONS, *REAL}))}")
    lines = ICONS.get(name, '<circle cx="12" cy="12" r="6"/>')  # a photographed object has no line icon: the flat look shows a ring
    return f'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{lines}</svg>'


class Scene:
    """One scene of film.json with the helpers its picture needs."""

    def __init__(self, sc, n):
        self.sc, self.where = sc, f"scene {sc.get('id') or n}"
        for k in ("id", "say", "show"):
            if not sc.get(k):
                raise FilmError(f'{self.where}: "{k}" is missing')
        if sc["show"] not in KINDS:
            raise FilmError(f'{self.where}: no picture kind {sc["show"]!r}; use one of {", ".join(KINDS)}')
        self.marks = [int(x) for x in MARK.findall(sc["say"])]
        if len(set(self.marks)) != len(self.marks):
            raise FilmError(f'{self.where}: a mark such as [1] stands twice in "say"')

    def need(self, *keys):
        for k in keys:
            if self.sc.get(k) in (None, "", []):
                raise FilmError(f'{self.where}: "show": "{self.sc["show"]}" needs "{k}"')
        return [self.sc[k] for k in keys]

    def items(self):
        """The items, each a dict (a list or a plain string is read in the order of ITEMS). Every item needs its mark."""
        lo, hi, keys = ITEMS[self.sc["show"]]
        raw = self.need("items")[0]
        if not lo <= len(raw) <= hi:
            raise FilmError(f'{self.where}: "{self.sc["show"]}" takes {lo} to {hi} items, not {len(raw)}: split the scene')
        if self.sc["show"] in PAGE:  # ["Bread", "10", "12"] is the same as ["Bread", "10 | 12"]
            raw = [[*x[:1], " | ".join(map(str, x[1:]))] if isinstance(x, list) and len(x) > 2 else x for x in raw]
        if long := next((x for x in raw if isinstance(x, list) and len(x) > len(keys)), None):
            raise FilmError(f'{self.where}: the item {long} has {len(long)} parts, "{self.sc["show"]}" shows only {len(keys)}: {", ".join(keys)}')
        out = [x if isinstance(x, dict) else dict(zip(keys, x if isinstance(x, list) else [x])) for x in raw]
        missing = [i for i in range(1, len(out) + 1) if i not in self.marks]
        if missing:
            raise FilmError(f'{self.where}: "say" has no mark [{missing[0]}]: put it before the word that names item {missing[0]}')
        return out

    def at(self, i, plus=0.0):
        """data-in of item i (from 1), or a start shortly after the scene opens when "say" has no such mark."""
        return f"@m{i}{plus:+g}" if i in self.marks and plus else f"@m{i}" if i in self.marks else f"{0.5 + plus:g}"

    def until(self, i):
        """data-out: when the next item arrives (the last one stays)."""
        return f' data-out="@m{i + 1}"' if i + 1 in self.marks else ""


# ---------------------------------------------------------------- the pictures
def k_title(s):
    sub = f'<p class="ds-lead" data-anim="up" data-in="{s.at(1, 0) if 1 in s.marks else "1.1"}">{txt(s.sc["sub"])}</p>' if s.sc.get("sub") else ""
    return f'<div class="fm-mid"><h1 class="ds-display" data-anim="up" data-in="0.2">{txt(s.need("head")[0])}</h1>{sub}</div>'


def k_words(s):
    rows = "".join(f'<span class="ds-line" data-anim="up" data-in="{s.at(i)}">{txt(x["t"])}</span>' for i, x in enumerate(s.items(), 1))
    return f'<div class="fm-mid"><div class="ds-statement">{rows}</div></div>'


def k_number(s):
    v, label = s.need("value", "label")
    m = re.fullmatch(r"(\D*)([\d.,]+)(.*)", str(v))
    if not m:
        raise FilmError(f'{s.where}: "value" needs a number, for example "€100M+"')
    num = m[2].replace(",", "")
    dec = len(num.split(".")[1]) if "." in num else 0
    count = f'<div class="fm-big ds-accent" data-anim="count" data-to="{num}" data-dec="{dec}" data-prefix="{html.escape(m[1])}" data-suffix="{html.escape(m[3])}" data-in="{s.at(1)}">{txt(v)}</div>'
    return f'<div class="ds-plate fm-fill fm-num">{count}<div class="fm-say" data-anim="up" data-in="{s.at(1, 0.5)}">{txt(label)}</div></div>'


def k_share(s):
    v, hot, rest = s.need("value", "label", "rest")
    v = round(float(v))
    grid = "".join(f'<i style="left:{(i % 10) * 10}%;top:{90 - (i // 10) * 10}%"></i>' for i in range(100))
    rows = ""
    for r in range(math.ceil(v / 10)):
        n = min(10, v - r * 10)
        rows += f'<div data-anim="fade" data-dur="0.35" data-in="{s.at(1, 0.12 * r)}">' + "".join(f'<i style="left:{i * 10}%;top:{90 - r * 10}%"></i>' for i in range(n)) + "</div>"
    key = f'<div class="fm-key"><b class="fm-big ds-accent" data-anim="count" data-to="{v}" data-suffix="%" data-in="{s.at(1)}">{v}%</b><span class="fm-say" data-anim="up" data-in="{s.at(1, 0.4)}">{txt(hot)}</span><span class="fm-sub" data-anim="fade" data-in="{s.at(2, 0) if 2 in s.marks else s.at(1, 1.6)}">{txt(rest)}</span></div>'
    return f'<div class="ds-plate fm-fill fm-share"><div class="fm-dots">{grid}<div class="fm-hot">{rows}</div></div>{key}</div>'


def k_bars(s):
    it = s.items()
    top = float(s.sc.get("max") or max(float(x["value"]) for x in it))
    rows = ""
    for i, x in enumerate(it, 1):
        hot = " is-accent" if x.get("hot") else ""
        rows += f'<div class="ds-hbar fm-bar"><div class="ds-label" data-anim="fade" data-in="{s.at(i)}">{txt(x["label"])}</div><div class="ds-track"><div class="ds-fill{hot}" data-v="{x["value"]}" style="width:{float(x["value"]) / top:.3%}" data-anim="wipe" data-in="{s.at(i)}"></div></div><div class="ds-num" data-anim="up" data-in="{s.at(i, 0.4)}">{txt(x.get("text") or x["value"])}</div></div>'
    note = f'<div class="ds-meta fm-note">{txt(s.sc["note"])}</div>' if s.sc.get("note") else ""
    return f'<div class="ds-plate fm-fill fm-col"><div class="ds-hbars" data-scale="0 {top:g}">{rows}</div>{note}</div>'


def k_versus(s):
    it = s.items()
    side = []
    for i, x in enumerate(it, 1):
        pts = "".join(f'<li data-anim="up" data-in="{s.at(i, 0.35 + 0.35 * j)}">{txt(p)}</li>' for j, p in enumerate(x.get("points") or []))
        side.append(f'<div class="ds-panel fm-panel{" is-good" if x.get("good") else ""}" data-anim="up" data-in="{s.at(i)}"><div class="fm-h">{txt(x["title"])}</div><ul>{pts}</ul></div>')
    return f'<div class="ds-vs fm-vs">{side[0]}<div class="ds-arrow" data-anim="fade" data-in="{s.at(2)}">→</div>{side[1]}</div>'


def k_steps(s):
    rows = ""
    for i, x in enumerate(s.items(), 1):
        sub = f'<div class="ds-step-body">{txt(x["sub"])}</div>' if x.get("sub") else ""
        rows += f'<div class="ds-step" data-anim="up" data-in="{s.at(i)}"><span class="fm-n"></span><div><div class="ds-step-title">{txt(x["title"])}</div>{sub}</div></div>'
    return f'<div class="ds-plate fm-fill fm-col"><div class="ds-steps fm-steps" data-focus>{rows}</div></div>'


PAGE = {  # kind: fewest, most items; most characters of a name and of a line; most lines of an item, of all items; what else it needs
    "settings": (2, 5, 14, 34, 1, 5, ("page",)), "choice": (2, 3, 14, 26, 2, 6, ()), "table": (2, 5, 20, 16, 3, 15, ()), "terms": (2, 4, 14, 36, 2, 5, ("page",)),
    "phone": (2, 3, 22, 32, 1, 3, ("page",)), "switch": (2, 4, 9, 26, 1, 4, ("page", "setting")), "chat": (2, 4, 16, 46, 3, 8, ()), "dates": (1, 3, 10, 14, 1, 3, ()),
}


def k_page(s):
    """A real page that the studio look makes by itself (studio/pages.py). The limits keep every word large enough to read on a phone."""
    kind = s.sc["show"]
    _, _, name, line, each, all_, more = PAGE[kind]
    s.need(*more)
    total = 0
    for i, x in enumerate(s.items(), 1):
        parts = [p for p in str(x.get("sub") or "").split(" | ") if p]
        total += len(parts)
        if len(x["title"]) > name or any(len(p) > line for p in parts) or len(parts) > each:
            raise FilmError(f'{s.where}: item {i} is too long for "{kind}": a name of at most {name} characters, then at most {each} line(s) of {line}, with " | " between them')
        if kind == "dates" and not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?", x["title"]):
            raise FilmError(f'{s.where}: item {i} of "dates" begins with a date such as 2026-12-18 or 2027-04, not {x["title"]!r}')
        if kind == "chat" and not parts:
            raise FilmError(f'{s.where}: item {i} of "chat" needs [who, what they write]')
    things = s.sc.get("things") or []
    if things and (kind != "choice" or len(things) != len(s.items()) or any(not isinstance(t, str) or t.split(" ")[0] not in ("", "phone", "badge") for t in things)):
        raise FilmError(f'{s.where}: "things" belongs to "choice" and has one text for each item: "phone", "phone 16:40", "badge Marta" or ""')
    if total > all_:
        raise FilmError(f'{s.where}: {total} lines are too many for "{kind}", at most {all_}: cut words or split the scene')
    return k_steps(s)


def k_cards(s):
    it = s.items()
    cards = ""
    for i, x in enumerate(it, 1):
        sub = f'<div class="ds-card-body">{txt(x["sub"])}</div>' if x.get("sub") else ""
        cards += f'<div class="ds-plate fm-card" data-anim="up" data-in="{s.at(i)}"><div class="fm-ico"><div class="ds-icon">{icon(x["icon"], s.where)}</div><div class="ds-icon is-accent fm-over" data-anim="fade" data-dur="0.3" data-in="{s.at(i)}"{s.until(i)}>{icon(x["icon"], s.where)}</div></div><div class="fm-h">{txt(x["title"])}</div>{sub}</div>'
    return f'<div class="fm-cards" style="--n:{len(it)}">{cards}</div>'


def k_flow(s):
    """One input, one box that decides, two to four ways out; each way lights up when the voice names it."""
    a, hub = s.need("from", "hub")
    it = s.items()
    n, h = len(it), 560
    ys = [h * (i + 0.5) / n for i in range(n)]
    line = "".join(f'<path class="fm-line" d="M 830 {h / 2:g} C 930 {h / 2:g} 930 {y:g} 1030 {y:g}"/>' for y in ys)
    hot = "".join(f'<path class="fm-line hot" d="M 830 {h / 2:g} C 930 {h / 2:g} 930 {y:g} 1030 {y:g}" data-anim="draw" data-dur="0.6" data-in="{s.at(i)}"/>' for i, y in enumerate(ys, 1))
    bh = min(150, h / n - 26)
    out = ""
    for i, (x, y) in enumerate(zip(it, ys), 1):
        sub = f"<small>{txt(x['sub'])}</small>" if x.get("sub") else ""
        out += f'<div class="fm-box fm-way" style="top:{y - bh / 2:g}px;height:{bh:g}px" data-anim="left" data-in="{s.at(i, 0.3)}"><b>{txt(x["title"])}</b>{sub}</div>'
    return (
        f'<div class="fm-flow" style="height:{h}px"><svg viewBox="0 0 1640 {h}"><path class="fm-line" d="M 330 {h / 2:g} H 470"/>{line}{hot}</svg>'
        f'<div class="fm-box fm-in" data-anim="up" data-in="0.3"><b>{txt(a)}</b></div><div class="fm-box fm-hub" data-anim="pop" data-in="0.9"><b>{txt(hub)}</b></div>{out}</div>'
    )


def k_levels(s):
    """Steps of a stair, lowest first; the step the voice names takes the accent colour until the next one."""
    it = s.items()
    n, w = len(it), 1640 / len(it)
    out = ""
    for i, x in enumerate(it, 1):
        top, body = 560 * (1 - (i + 0.6) / (n + 0.6)), f'<b>{txt(x["title"])}</b>' + (f"<small>{txt(x['sub'])}</small>" if x.get("sub") else "")
        out += f'<div class="fm-step" style="left:{(i - 1) * w:g}px;width:{w - 14:g}px;top:{top:g}px" data-anim="up" data-in="{0.3 + 0.12 * i:g}"></div>'
        out += f'<div class="fm-step hot" style="left:{(i - 1) * w:g}px;width:{w - 14:g}px;top:{top:g}px" data-anim="fade" data-dur="0.35" data-in="{s.at(i)}"{s.until(i)}></div>'
        out += f'<div class="fm-step txt" style="left:{(i - 1) * w:g}px;width:{w - 14:g}px;top:{top:g}px" data-anim="fade" data-in="{s.at(i)}">{body}</div>'
    return f'<div class="fm-stair">{out}</div>'


def k_days(s):
    """A row of moments (days, months, phases); the one the voice names takes the accent colour until the next one."""
    out = ""
    it = s.items()
    for i, x in enumerate(it, 1):
        out += f'<div class="fm-day" data-anim="up" data-in="{0.2 + 0.1 * i:g}"><div class="fm-ring" data-anim="fade" data-dur="0.3" data-in="{s.at(i)}"{s.until(i)}></div><div class="fm-h">{txt(x["title"])}</div><div class="ds-card-body" data-anim="up" data-in="{s.at(i)}">{txt(x.get("sub"))}</div></div>'
    return f'<div class="fm-cards" style="--n:{len(it)}">{out}</div>'


def k_quote(s):
    q, who = s.need("quote", "who")
    return f'<div class="fm-mid"><div class="ds-quote" data-anim="up" data-in="{s.at(1)}">“{txt(q)}”</div><div class="ds-cite" data-anim="fade" data-in="{s.at(1, 0.8)}">{txt(who)}</div></div>'


def k_screen(s):
    return '<div class="fm-mid"><div class="ds-statement">' + "".join(f'<span class="ds-line" data-anim="up" data-in="{s.at(i)}">{txt(x["text"])}</span>' for i, x in enumerate(s.items(), 1)) + "</div></div>"


def k_figure(s):
    f, credit = s.need("file", "credit")
    box = ""
    for i, b in enumerate(s.sc.get("focus") or [], 1):
        try:
            x, y, w, h = (float(v) for v in b)
        except (TypeError, ValueError) as e:
            raise FilmError(f'{s.where}: "focus" needs [x, y, w, h] as numbers in %, not {b!r}') from e
        box += f'<div class="ds-focus" style="left:{x:g}%;top:{y:g}%;width:{w:g}%;height:{h:g}%" data-anim="focus" data-in="{s.at(i)}"{s.until(i)}></div>'
    return f'<div class="ds-figure"><div class="ds-frame" style="--fig-h:{int(s.sc.get("height", 560))}px" data-anim="fade" data-in="0.2"><div class="ds-zoom" data-kb="1 1.03"><img src="{html.escape(f)}" alt=""></div>{box}</div><figcaption class="ds-credit">{txt(credit)}</figcaption></div>'


ITEMS = {  # kind: fewest, most, the fields of an item in the order of a list
    "words": (1, 4, ("t",)), "bars": (2, 4, ("label", "value", "text", "hot")), "versus": (2, 2, ("title", "points", "good")), "steps": (2, 5, ("title", "sub")),
    "cards": (2, 4, ("icon", "title", "sub")), "flow": (2, 4, ("title", "sub")), "levels": (2, 4, ("title", "sub")), "days": (2, 5, ("title", "sub")),
    "screen": (1, 4, ("who", "text")), "line": (2, 4, ("title", "sub")), "gate": (2, 2, ("title", "sub")), "balance": (2, 2, ("title", "sub", "heavy")), "team": (3, 3, ("title", "sub")),
    "own": (1, 6, ("title", "sub")), "loop": (2, 4, ("title", "sub")), "road": (2, 5, ("title", "sub")),
} | {k: (*v[:2], ("title", "sub")) for k, v in PAGE.items()}
KINDS = {"title": k_title, "words": k_words, "number": k_number, "share": k_share, "bars": k_bars, "versus": k_versus, "steps": k_steps, "cards": k_cards, "flow": k_flow, "levels": k_levels, "days": k_days, "quote": k_quote, "figure": k_figure}
# the kinds that only the studio look can draw well: the flat look shows them as a row
KINDS |= {"own": k_steps, "screen": k_screen, "line": k_steps, "gate": k_steps, "balance": k_steps, "team": k_steps, "loop": k_days, "road": k_days}
KINDS |= dict.fromkeys(PAGE, k_page)
OWN_HEAD = {"title", "words", "quote"}  # these kinds are their own headline


def section(sc, n):
    s = Scene(sc, n)
    body = KINDS[sc["show"]](s)
    head = "" if sc["show"] in OWN_HEAD else f'<h1 class="ds-h2" data-anim="up" data-in="0.1">{txt(s.need("head")[0])}</h1>'
    dark = " is-dark" if sc.get("dark") else ""
    return f'<section class="ds-scene{dark}{"" if sc["show"] in OWN_HEAD else " is-top"}" data-scene="{html.escape(sc["id"])}">\n{head}{body}\n</section>'


# ---------------------------------------------------------------- draft
def _draft_worker(a):
    d, times, out = a
    with dep("playwright.sync_api").sync_playwright() as p:
        b, pg = open_page(p, d, captions=True)
        ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(DRAFT_FPS), "-c:v", "mjpeg", "-i", "-", "-vf", f"scale={round(W * DRAFT_SCALE)}:-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p", out], stdin=subprocess.PIPE)
        assert ff.stdin is not None  # PIPE above
        for t in times:
            pg.evaluate(f"setT({t})")
            ff.stdin.write(pg.screenshot(type="jpeg", quality=70))
        ff.stdin.close()
        b.close()
        if ff.wait():
            raise RuntimeError("ffmpeg failed on the draft")
    return out


def flat_draft(d, T, out, workers=4):
    n = math.ceil(T["duration"] * DRAFT_FPS)
    size = math.ceil(n / workers)
    parts = [(str(d), [i / DRAFT_FPS for i in range(k, min(n, k + size))], str(out.parent / f"part{j}.mp4")) for j, k in enumerate(range(0, n, size))]
    with ProcessPoolExecutor(len(parts)) as ex:
        files = list(ex.map(_draft_worker, parts))
    put(out.parent, "list.txt", "".join(f"file '{Path(f).name}'\n" for f in files))
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(out.parent / "list.txt"), "-c", "copy", str(out)], check=True)
    for f in [*files, out.parent / "list.txt"]:
        Path(f).unlink()
