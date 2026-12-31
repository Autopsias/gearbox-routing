"""Read the latest morning briefing of your chief-of-staff agent (COS) for the Today page.

Reads the newest `_briefing_morning_*.html` of the folder that `morning_brief` in fleet.config.json names (read-only).
Without that key, Today shows no briefing.
Extracts a clean summary for Today (date, status, counts, top owner decisions) and serves
the full briefing HTML safely inside Run Board's in-page slide-over drawer.
"""
import html as html_lib
import json
import re
import time
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "fleet" / "fleet.config.json"


def folder_of(config=CONFIG):
    """The folder of the briefings, or None when the config names none or cannot be read."""
    try:
        name = json.loads(Path(config).read_text(encoding="utf-8")).get("morning_brief")
    except (OSError, ValueError, AttributeError):
        return None
    return Path(name).expanduser() if isinstance(name, str) and name else None


COS_OPS = folder_of()
MAX_AGE_S = 7 * 86400                    # older than a week is stale history, not a morning brief
BRIEF_GLOB = "_briefing_morning_*.html"
TAG_RE = re.compile(r"<[^>]+>")
COUNT_PATTERNS = {
    "need_you": re.compile(r"(\d+)\s+thread\(s\)\s+need\s+you", re.I),
    "worth_eyes": re.compile(r"(\d+)\s+worth\s+your\s+eyes", re.I),
    "would_archive": re.compile(r"(\d+)\s+would\s+archive", re.I),
    "staged": re.compile(r"(\d+)\s+candidate\(s\)\s+staged", re.I),
    "drafts": re.compile(r"(\d+)\s+reply\s+draft\(s\)\s+written", re.I),
}
INJECT_STYLE = """<style>
:root{color-scheme:light dark;--g:#F5F7F6;--s:#FFF;--k:#101916;--k2:#43524D;--l:#DCE2DF;--a:#0F766E;--c:#C53030}
@media(prefers-color-scheme:dark){:root{--g:#0C1110;--s:#141B19;--k:#EDF3F1;--k2:#AAB8B3;--l:#283430;--a:#2DD4BF;--c:#F87171}}
body{background:var(--s);color:var(--k);font:400 15px/1.6 Figtree,ui-sans-serif,system-ui,-apple-system,sans-serif;margin:0;padding:24px 28px 48px;max-width:none}
h1{font:700 24px/1.2 "Bricolage Grotesque",ui-sans-serif,system-ui,sans-serif;margin:0 0 12px;letter-spacing:-.02em}
h2{font:700 13px/1.3 Figtree,ui-sans-serif,system-ui,sans-serif;text-transform:uppercase;letter-spacing:.08em;color:var(--a);border-bottom:1px solid var(--l);padding-bottom:6px;margin:24px 0 10px}
h3{font:600 14px/1.3 Figtree,sans-serif;color:var(--k2);margin:14px 0 6px}
p,li{color:var(--k);max-width:78ch}
ul{padding-left:20px;margin:6px 0}
li{margin:6px 0}
.q{color:var(--k2);font-size:13.5px;display:block;margin-top:3px}
</style>"""


def _plain(fragment):
    return " ".join(html_lib.unescape(TAG_RE.sub(" ", fragment)).split())


def latest_file(folder=COS_OPS):
    """Newest `_briefing_morning_*.html` file in `folder`, or None."""
    if folder is None or not Path(folder).is_dir():
        return None
    root = Path(folder)
    files = sorted(root.glob(BRIEF_GLOB), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def parse(path):
    """Extract a concise structured summary from one COS morning briefing HTML file."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    mtime = path.stat().st_mtime
    m_run = re.search(r"(\d{4}-\d{2}-\d{2})(?:-run(\d+))?", path.stem)
    date_str = m_run.group(1) if m_run else time.strftime("%Y-%m-%d", time.localtime(mtime))
    run_id = ("run " + m_run.group(2)) if m_run and m_run.group(2) else ""
    banner_m = re.search(r"<h2>\s*Banner\s*</h2>(.*?)(?:<h2>|$)", raw, re.S | re.I)
    banner = _plain(banner_m.group(1)) if banner_m else ""
    status = "pass" if "PASS" in banner else "warn" if banner else ""
    tldr_m = re.search(r"<h2>\s*TL;DR\s*</h2>(.*?)(?:<h2>|$)", raw, re.S | re.I)
    tldr_html = tldr_m.group(1) if tldr_m else ""
    tldr = [_plain(li) for li in re.findall(r"<li>(.*?)</li>", tldr_html, re.S | re.I) if _plain(li)]
    counts = {}
    tldr_text = " ".join(tldr)
    for key, pat in COUNT_PATTERNS.items():
        if hit := pat.search(tldr_text):
            counts[key] = int(hit.group(1))
    needs_m = re.search(r"<h2>\s*NEEDS YOU\s*</h2>(.*?)(?:<h2>|$)", raw, re.S | re.I)
    highlights = []
    if needs_m:
        for li in re.findall(r"<li>(.*?)</li>", needs_m.group(1), re.S | re.I):
            text = _plain(li)
            if text.startswith("owner-decision"):
                clean = re.sub(r"^owner-decision\s*·\s*P\d+\s*·\s*", "", text).strip()
                if clean and clean not in highlights:
                    highlights.append(clean)
    return {
        "date": date_str,
        "run": run_id,
        "at": mtime,
        "status": status,
        "counts": counts,
        "tldr": tldr[:3],
        "highlights": highlights[:3],
        "title": "COS Morning Brief · %s" % date_str,
    }


def summary(folder=COS_OPS, now=None):
    """Summary dict for today.json, or None when no recent morning brief exists."""
    path = latest_file(folder)
    if not path:
        return None
    at = now if now is not None else time.time()
    if at - path.stat().st_mtime > MAX_AGE_S:
        return None
    try:
        return parse(path)
    except OSError:
        return None


def view_html(folder=COS_OPS):
    """Styled HTML bytes for the in-page drawer, or None when unavailable."""
    path = latest_file(folder)
    if not path:
        return None
    raw = path.read_text(encoding="utf-8", errors="replace")
    # Strip the brief's own CSP meta tag since Run Board sends its own strict HTTP CSP header.
    raw = re.sub(r'<meta\s+http-equiv="Content-Security-Policy"[^>]*>', "", raw, flags=re.I)
    if "</head>" in raw:
        raw = raw.replace("</head>", INJECT_STYLE + "</head>", 1)
    else:
        raw = INJECT_STYLE + raw
    return raw.encode("utf-8")
