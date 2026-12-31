"""A plan page as the board shows it: the facts of the page on disk, with the present style and the fonts of this Mac.

A PLAN.html keeps the style of the day when it was built, and it waits for fonts from the internet. The board changes neither
in the file: it swaps both on the way to the window, so an old plan looks like a new one and opens at once.
"""
import re
from functools import lru_cache
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[2] / "skills" / "plan-builder" / "assets" / "base-template.html"
STYLE = re.compile(r"<style>.*?</style>", re.S)
WEB_FONT = re.compile(r'<link\b[^>]*\bhref="https://fonts\.(?:googleapis|gstatic)\.com[^>]*>\s*')
FONTS = "".join('@font-face{font-family:"%s";font-weight:%s;font-display:swap;src:url(/fonts/%s.woff2) format("woff2")}' % f for f in
                (("Bricolage Grotesque", "500 700", "bricolage-grotesque"), ("Figtree", "400 700", "figtree"), ("JetBrains Mono", "400 700", "jetbrains-mono")))


@lru_cache(maxsize=1)
def present_style(changed):
    """The style of the template, or None: then a page keeps its own. `changed` is the time of the file, so an update is read once."""
    found = STYLE.search(TEMPLATE.read_text(encoding="utf-8")) if changed else None
    return found[0].replace("<style>", "<style>" + FONTS, 1) if found else None


def page(path):
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    style = present_style(TEMPLATE.stat().st_mtime if TEMPLATE.is_file() else 0)
    if style:
        text = STYLE.sub(lambda old: old[0] + style, text, count=1)       # the old rules stay below: an old page has parts that the template lost
    return WEB_FONT.sub("", text).encode()
