"""Script rules checked without a browser: narration pace, numbers said or shown per scene, a number said twice, the hold of an infographic,
and the fact-check claim table (claims.json) that render needs. lint reports the first four; render refuses to start on a fact-check FAIL."""

import html as html_mod
import json
import re
from pathlib import Path

from lv_voice import CUE, PAUSE

PACE = (130, 145)  # words per minute over the whole video, pauses included
MAX_NUMBERS = 3  # numbers said in one scene
HOLD_BASE, HOLD_PER_NUMBER = 3.0, 1.0  # seconds a fully built infographic stays unchanged: 3 s plus 1 s per number
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
SCALE_TOL = 0.02  # a plotted point or bar may sit at most 2% of the axis from where its value belongs
VERDICTS = {"supported", "derived"}  # anything else (unsupported, unclear, empty) blocks the render


def norm(n):
    """'1,200' and '1200' are one number; '5.5' stays 5.5 (a comma with three digits after it is a thousands mark)."""
    n = re.sub(r",(?=\d{3}\b)", "", n)
    return n.replace(",", ".").rstrip(".")


def numbers_in(text):
    return [norm(m.group(0)) for m in NUMBER.finditer(text or "")]


def said(sc, S):
    """The narration as the captions show it: no cues or pauses, caption_replace applied (longest phrase first, as lv_voice does)."""
    t = PAUSE.sub(" ", CUE.sub("", sc.get("narration", "")))
    for a in sorted(S.get("caption_replace", {}), key=len, reverse=True):
        t = t.replace(str(a), str(S["caption_replace"][a]))
    return t


# shortcut: a number spelled out with no caption_replace entry ("forty percent") is not seen; the script rules say to map every one.
def said_numbers(S):
    return {sc["id"]: numbers_in(said(sc, S)) for sc in S.get("scenes", [])}


def pace_issues(S, T):
    issues = []
    words = sum(s["words"] for s in T["scenes"])
    if T.get("duration") and words:
        wpm = round(words / T["duration"] * 60)
        if not PACE[0] <= wpm <= PACE[1]:
            issues.append({"kind": "pace", "level": "FAIL", "detail": f"narration runs {wpm} wpm overall; keep it {PACE[0]}-{PACE[1]} (change text or speed)"})
    for s in T["scenes"][1:-1]:  # opening and closing scenes may breathe
        if s["wpm"] and not PACE[0] <= s["wpm"] <= PACE[1]:
            issues.append({"kind": "pace", "level": "WARN", "scene": s["id"], "detail": f"{s['wpm']} wpm (aim {PACE[0]}-{PACE[1]} including pauses)"})
        if s["end"] - s["start"] > 22:
            issues.append({"kind": "pace", "level": "WARN", "scene": s["id"], "detail": f"scene runs {s['end'] - s['start']:.0f}s; split it (max ~20s)"})
    return issues


def number_issues(S):
    issues, first = [], {}
    for sid, nums in said_numbers(S).items():
        if len(nums) > MAX_NUMBERS:
            issues.append({"kind": "numbers", "level": "FAIL", "scene": sid, "detail": f"{len(nums)} numbers said ({', '.join(nums)}); at most {MAX_NUMBERS} per scene: move the rest to their own scene"})
        for n in nums:
            if n in first:
                where = "earlier in this scene" if first[n] == sid else f"in scene {first[n]}"
                issues.append({"kind": "number-twice", "level": "FAIL", "scene": sid, "detail": f"{n} is said again (first {where}); say each number once"})
            else:
                first[n] = sid
    return issues


def hold_issues(S, T, built):
    """built: {scene id: time the last element of the scene finished appearing}. A scene that says a number is an infographic:
    once fully built it holds 3 s plus 1 s per number before the scene ends."""
    issues, nums = [], said_numbers(S)
    for s in T["scenes"]:
        n = len(nums.get(s["id"], []))
        if not n or s["id"] not in built:
            continue
        need, hold = HOLD_BASE + HOLD_PER_NUMBER * n, s["end"] - built[s["id"]]
        if hold < need - 0.05:
            issues.append({"kind": "hold", "level": "FAIL", "scene": s["id"], "detail": f"fully built at {built[s['id']]:.1f}s, holds {hold:.1f}s; {n} number(s) need {need:.0f}s (add tail or reveal earlier)"})
    return issues


def plot_issues(plots):
    """plots: LV.plots() of the page. Every chart mark must be drawn where its value belongs on the chart's scale, within SCALE_TOL."""
    issues = []
    for p in plots:
        at = {"scene": p["scene"], "el": p.get("el", p["chart"])}
        if p.get("problem"):
            issues.append({"kind": "chart-scale", "level": "FAIL", **at, "detail": f"{p['problem']} (MODERN.md, charts)"})
            continue
        lo, hi = p["min"], p["max"]
        for v, pos in zip(p["v"], p["pos"]):
            want = (v - lo) / (hi - lo)
            if abs(pos - want) > SCALE_TOL:
                issues.append({"kind": "off-scale", "level": "FAIL", **at, "detail": f"{v:g} is drawn at {pos:.1%} of the axis; on a {lo:g}-{hi:g} scale it belongs at {want:.1%}"})
    return issues


MAX_STEP_NUMBERS = 2  # new values one reveal step of a data-steps chart may add
RANGE = re.compile(r"(\d+(?:[.,]\d+)*)\s*%?\s*(?:[-\u2013\u2014]|to)\s*\d+(?:[.,]\d+)*")
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


def values_in(text):
    """Data values in text: a range ('55-64%', '10% to 20%') is one value."""
    return numbers_in(RANGE.sub(lambda m: m.group(1), text or ""))


def shown_values(section):
    """(values counted against the scene, {reveal step: values} of data-steps charts) of one scene section. The scene marks what
    is not data: text inside data-num="axis" (ticks, scale ends, timeline years) or data-num="label" (a context label such as
    'share in 2032') is not counted. Inside a data-steps element each value counts on the step of its nearest data-in."""
    from html.parser import HTMLParser

    total, steps, stack = [], {}, []

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag not in VOID:
                stack.append((tag, dict(attrs)))

        def handle_endtag(self, tag):
            while stack and stack.pop()[0] != tag:
                pass

        def handle_data(self, data):
            at = [a for _, a in stack]
            if any(t in ("script", "style") for t, _ in stack) or any(a.get("data-num") in ("axis", "label") for a in at):
                return
            vals = values_in(data)
            if vals and any("data-steps" in a for a in at):
                step = next((a["data-in"] for a in reversed(at) if "data-in" in a), "")
                steps.setdefault(step, []).extend(vals)
            else:
                total.extend(vals)

    P(convert_charrefs=True).feed(section)
    return total, steps


def screen_number_issues(d):
    """Pacing: a scene that shows more than MAX_NUMBERS distinct data values FAILs, like one that says them; one reveal step of a
    data-steps chart may add at most MAX_STEP_NUMBERS new values (and those do not count against the scene)."""
    from lv_render_seg import split_scenes

    p = Path(d) / "scenes.html"
    if not p.exists():
        return []
    out = []
    for sid, sec in split_scenes(p.read_text())[0].items():
        total, steps = shown_values(sec)
        if len(u := list(dict.fromkeys(total))) > MAX_NUMBERS:
            out.append({"kind": "numbers", "level": "FAIL", "scene": sid, "detail": f"{len(u)} values on screen ({', '.join(u)}); at most {MAX_NUMBERS} per scene: move the rest to their own scene or mark axis and label text (data-num)"})
        seen = set()  # shortcut: steps are taken in document order, not reveal time; fine while a chart lists its points left to right
        for step, vals in steps.items():
            new = [v for v in dict.fromkeys(vals) if v not in seen]
            seen.update(new)
            if len(new) > MAX_STEP_NUMBERS:
                out.append({"kind": "numbers", "level": "FAIL", "scene": sid, "detail": f"reveal step {step or 'start'} adds {len(new)} values ({', '.join(new)}); at most {MAX_STEP_NUMBERS} per step"})
    return out


def script_issues(S, T, built):
    return pace_issues(S, T) + number_issues(S) + hold_issues(S, T, built)


# ---------------------------------------------------------------- fact-check
def screen_numbers(d):
    """{scene id: numbers in the visible text of its section in scenes.html} (scripts, styles and attributes are not text)."""
    from lv_render_seg import split_scenes

    p = Path(d) / "scenes.html"
    if not p.exists():
        return {}
    out = {}
    for sid, sec in split_scenes(p.read_text())[0].items():
        txt = re.sub(r"<(script|style)\b[\s\S]*?</\1>", " ", sec, flags=re.I)
        out[sid] = numbers_in(html_mod.unescape(re.sub(r"<[^>]+>", " ", txt)))
    return out


def factcheck_issues(d, S):
    """The claim table must exist, every claim must name its source and passage with a passing verdict, and every number said
    or shown in a scene must sit in a claim of that scene."""
    p = Path(d) / "claims.json"
    if not p.exists():
        return [{"kind": "factcheck", "level": "FAIL", "detail": "claims.json is missing: write the claim table (HAND.md, step 5b; the short route writes it from facts) before render"}]
    try:
        claims = json.loads(p.read_text())["claims"]
    except (ValueError, KeyError, TypeError) as e:
        return [{"kind": "factcheck", "level": "FAIL", "detail": f"claims.json cannot be read ({e}); it holds {{\"claims\": [...]}}"}]
    ids = {sc["id"] for sc in S.get("scenes", [])}
    issues, covered = [], {}
    for i, c in enumerate(claims, 1):
        cid = c.get("id") or f"#{i}"
        if c.get("scene") not in ids:
            issues.append({"kind": "factcheck", "level": "FAIL", "detail": f"claim {cid}: scene {c.get('scene')!r} is not in script.json"})
        if not (c.get("source") or "").strip() or not (c.get("passage") or "").strip():
            issues.append({"kind": "factcheck", "level": "FAIL", "scene": c.get("scene"), "detail": f"claim {cid}: no source document or passage"})
        if c.get("verdict") not in VERDICTS:
            issues.append({"kind": "factcheck", "level": "FAIL", "scene": c.get("scene"), "detail": f"claim {cid}: verdict {c.get('verdict')!r}; only supported or derived may render"})
        elif c["verdict"] == "derived" and not (c.get("note") or "").strip():
            issues.append({"kind": "factcheck", "level": "FAIL", "scene": c.get("scene"), "detail": f"claim {cid}: derived needs the arithmetic in note"})
        covered.setdefault(c.get("scene"), set()).update(numbers_in(f"{c.get('said', '')} {c.get('on_screen', '')}"))
    shown = screen_numbers(d)
    for sid in ids:
        for where, nums in (("said", said_numbers(S).get(sid, [])), ("on screen", shown.get(sid, []))):
            for n in dict.fromkeys(nums):
                if n not in covered.get(sid, set()):
                    issues.append({"kind": "factcheck", "level": "FAIL", "scene": sid, "detail": f"{n} ({where}) is in no claim of this scene"})
    return issues


def write_claims_md(d, claims, issues):
    def cell(c, *keys):
        return " / ".join(str(c.get(k) or "") for k in keys if c.get(k)).replace("|", "\\|").replace("\n", " ")

    rows = [f"| {cell(c, 'id')} | {cell(c, 'scene')} | {cell(c, 'said', 'on_screen')} | {cell(c, 'source')} | {cell(c, 'passage')} | {cell(c, 'verdict')} |" for c in claims]
    body = "\n".join(["# Fact-check", "", "| Claim | Scene | Said or shown | Source | Passage | Verdict |", "|---|---|---|---|---|---|", *rows, ""])
    body += "\n" + ("\n".join(f"- FAIL {i.get('scene', '')} {i['detail']}" for i in issues) or "Result: PASS, every claim supported.") + "\n"
    (Path(d) / "claims.md").write_text(body)  # single-writer: report of this one factcheck run


def cmd_factcheck(d, S, quiet=False):
    """Checks claims.json, writes claims.md, prints each FAIL. Returns the issues (empty = may render)."""
    issues = factcheck_issues(d, S)
    p = Path(d) / "claims.json"
    try:
        claims = json.loads(p.read_text()).get("claims", []) if p.exists() else []
    except ValueError:
        claims = []
    write_claims_md(d, claims, issues)
    if not quiet:
        for i in issues:
            print(f"FAIL {i.get('scene', '')} factcheck: {i['detail']}")
        print(f"factcheck: {len(claims)} claim(s), {len(issues)} FAIL" + (" (render blocked)" if issues else ""))
    return issues
