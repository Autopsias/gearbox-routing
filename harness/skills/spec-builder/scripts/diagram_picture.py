"""Draw the diagrams of the Layer 2 page as inline SVG pictures.

layout_diagram.cjs (Node, vendored dagre) gives the positions; this file measures the text and draws.
Without Node there is no picture: the page keeps the list form of the diagram and stderr says so.
"""
from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

LAYOUT = Path(__file__).resolve().parent / "layout_diagram.cjs"
PAGE_WIDTH = 1160  # the room inside a diagram card on a 1366 px screen
SIZE, LINE, DASH = 13, 17, "5 4"
INK, MUTED = "var(--bp-ink)", "var(--bp-ink-muted)"
Line = tuple[str, bool]  # text, bold


def _width(text: str, bold: bool = False) -> float:
    """Width in Verdana, a little too wide on purpose so that text stays inside its box."""
    ems = sum(0.8 if c.isupper() or c in "mw%@&" else 0.44 if c in " .,:;()'-/iljtfrI|" else 0.66 for c in text)
    return ems * SIZE * (1.1 if bold else 1)


def _wrap(text: str, limit: float, bold: bool = False) -> list[Line]:
    lines: list[str] = []
    for part in re.split(r"\n|<br ?/?>", text):
        start = len(lines)
        for word in part.split():
            if len(lines) > start and _width(f"{lines[-1]} {word}", bold) <= limit:
                lines[-1] += f" {word}"
            else:
                lines.append(word)
    return [(ln, bold) for ln in lines]


def _size(lines: list[Line]) -> tuple[float, float]:
    return max((_width(t, b) for t, b in lines), default=0), LINE * len(lines)


def _text(lines: list[Line], x: float, y: float, color: str = INK) -> str:
    """The lines, centred on (x, y)."""
    top = y - LINE * len(lines) / 2 + SIZE
    return "".join(
        f'<text x="{x:.1f}" y="{top + i * LINE:.1f}" font-size="{SIZE}" text-anchor="middle"'
        f' font-weight="{700 if bold else 400}" fill="{color}">{html.escape(t)}</text>'
        for i, (t, bold) in enumerate(lines)
    )


def _svg(prefix: str, title: str, width: float, height: float, body: str) -> str:
    return (
        '<div class="diagram-picture" data-structural="true" tabindex="0">'
        f'<svg viewBox="0 0 {width:.0f} {height:.0f}" width="{width:.0f}" height="{height:.0f}" role="img" '
        f'aria-label="{html.escape(title, quote=True)}" xmlns="http://www.w3.org/2000/svg">'
        f'<defs><marker id="{prefix}pic-arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" '
        f'orient="auto"><path d="M 0 1 L 10 5 L 0 9 z" fill="{MUTED}"/></marker></defs>{body}</svg></div>'
    )


def _shape(kind: str, x: float, y: float, w: float, h: float) -> str:
    left, top = x - w / 2, y - h / 2
    style = 'fill="var(--bp-bg-2)" stroke="var(--bp-border)" stroke-width="1.2"'
    if kind == "decision":
        pts = [(left + 16, top), (left + w - 16, top), (left + w, y), (left + w - 16, top + h), (left + 16, top + h), (left, y)]
        return f'<polygon points="{" ".join(f"{a:.1f},{b:.1f}" for a, b in pts)}" fill="var(--bp-accent-soft)" stroke="var(--bp-accent-border)" stroke-width="1.2"/>'
    if kind == "store":
        r = w / 2
        return (
            f'<path d="M {left:.1f} {top + 7:.1f} a {r:.1f} 7 0 0 1 {w:.1f} 0 v {h - 14:.1f} a {r:.1f} 7 0 0 1 {-w:.1f} 0 z" {style}/>'
            f'<path d="M {left:.1f} {top + 7:.1f} a {r:.1f} 7 0 0 0 {w:.1f} 0" fill="none" stroke="var(--bp-border)" stroke-width="1.2"/>'
        )
    return f'<rect x="{left:.1f}" y="{top:.1f}" width="{w:.1f}" height="{h:.1f}" rx="8" {style}/>'


def _curve(line: dict, direction: str) -> str:
    """A line that is parallel to the direction of the graph at each of its points."""
    xy = list(dict.fromkeys((p["x"], p["y"]) for p in line["points"]))
    d = f"M {xy[0][0]:.1f} {xy[0][1]:.1f}"
    if line.get("loop"):
        return d + f" C {xy[1][0]:.1f} {xy[1][1]:.1f} {xy[-2][0]:.1f} {xy[-2][1]:.1f} {xy[-1][0]:.1f} {xy[-1][1]:.1f}"
    for (ax, ay), (bx, by) in zip(xy, xy[1:]):
        mx, my = (ax + bx) / 2, (ay + by) / 2
        bend = f"{mx:.1f} {ay:.1f} {mx:.1f} {by:.1f}" if direction == "LR" else f"{ax:.1f} {my:.1f} {bx:.1f} {my:.1f}"
        d += f" C {bend} {bx:.1f} {by:.1f}"
    return d


def _group_titles(at: dict, titles: list[str]) -> list[list[Line]]:
    """Put a strip for the title at the top of each group, and move all that is below it down."""
    out = []
    for box, title in zip(at["groups"], titles):
        lines = _wrap(title, box["w"] - 24, bold=True)
        top, room = box["y"] - box["h"] / 2, LINE * len(lines) + 4
        edge_parts = [p for e in at["edges"] for p in (e, *e["points"]) if "y" in p]
        for part in (*at["nodes"].values(), *edge_parts):
            part["y"] += room if part["y"] > top else 0
        for other in at["groups"]:
            first, last = other["y"] - other["h"] / 2, other["y"] + other["h"] / 2
            first, last = first + (room if first > top else 0), last + (room if last > top else 0)
            other["y"], other["h"] = (first + last) / 2, last - first
        at["height"] += room
        out.append(lines)
    return out


def draw_graph(
    prefix: str,
    title: str,
    nodes: dict[str, tuple[str, str]],
    groups: list[tuple[str, list[str]]],
    edges: list[tuple[str, str, str, bool]],
    direction: str = "TB",
) -> str:
    """Boxes and arrows. `nodes` maps an id to (label, shape); an edge is (from, to, label, dashed)."""
    node = shutil.which("node")
    if not nodes or not node:
        if nodes:
            print(f"warning: Node is not installed, so {title!r} is a list and not a picture", file=sys.stderr)
        return ""
    labels: dict[str, list[Line]] = {}
    boxes = []
    for nid, (label, kind) in nodes.items():
        name, _, detail = label.partition(" - ")
        labels[nid] = _wrap(name, 190, bold=True) + _wrap(detail, 190)
        w, h = _size(labels[nid])
        boxes.append({"id": nid, "w": w + (56 if kind == "decision" else 28), "h": h + (30 if kind == "store" else 18), "tip": kind == "decision"})
    texts = [_wrap(label, 150) for _, _, label, _ in edges]
    sizes = [_size(t) if t else (0, 0) for t in texts]
    graph = {
        "nodes": boxes,
        "groups": [[n for n in ids if n in nodes] for _, ids in groups],
        "edges": [{"from": s, "to": t, "w": w + 16 if w else 0, "h": h + 6 if h else 0} for (s, t, _, _), (w, h) in zip(edges, sizes)],
        "direction": direction,
        "maxWidth": PAGE_WIDTH,
    }
    run = subprocess.run([node, str(LAYOUT)], input=json.dumps(graph), capture_output=True, text=True, timeout=60)
    if run.returncode:
        print(f"warning: {title!r} is a list and not a picture: {run.stderr.strip()[-300:]}", file=sys.stderr)
        return ""
    at = json.loads(run.stdout)
    parts, titles = [], []
    for lines, box in zip(_group_titles(at, [label for label, _ in groups]), at["groups"]):
        x, y, w, h = box["x"] - box["w"] / 2, box["y"] - box["h"] / 2, box["w"], box["h"]
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="10" '
            f'fill="var(--bp-bg-1)" stroke="var(--bp-accent-border)" stroke-dasharray="5 4"/>'
        )
        wide, high = _size(lines)
        left = x + w - wide - 12 if at["direction"] == "LR" else x + 12  # the side where fewer arrows come in
        titles.append(
            f'<rect x="{left - 8:.1f}" y="{y + 5:.1f}" width="{wide + 16:.1f}" height="{high:.1f}" fill="var(--bp-bg-1)"/>'
            + _text(lines, left + wide / 2, y + 5 + high / 2, "var(--bp-accent-text)")
        )
    parts += [
        f'<path d="{_curve(e, at["direction"])}" fill="none" stroke="{MUTED}" stroke-width="1.5"'
        f' stroke-dasharray="{DASH if dashed else "none"}" marker-end="url(#{prefix}pic-arr)"/>'
        for (_, _, _, dashed), e in zip(edges, at["edges"])
    ]
    parts += titles
    for nid, (_, kind) in nodes.items():
        b = at["nodes"][nid]
        parts.append(_shape(kind, b["x"], b["y"], b["w"], b["h"]) + _text(labels[nid], b["x"], b["y"] + (4 if kind == "store" else 0)))
    for lines, (w, h), e in zip(texts, sizes, at["edges"]):
        if lines:
            parts.append(
                f'<rect x="{e["x"] - w / 2 - 8:.1f}" y="{e["y"] - h / 2 - 3:.1f}" width="{w + 16:.1f}" height="{h + 6:.1f}" rx="4" '
                f'fill="var(--bp-bg-0)"/>' + _text(lines, e["x"], e["y"], MUTED)
            )
    return _svg(prefix, title, at["width"], at["height"], "".join(parts))


def draw_sequence(prefix: str, title: str, actors: dict[str, str], msgs: list[tuple[str, str, str, bool]]) -> str:
    """One column for each part, one numbered arrow for each message, from top to bottom."""
    if not actors:
        return ""
    order = {k: i for i, k in enumerate(actors)}
    for limit in (200, 160, 130, 110):  # shorter lines until the picture fits on the page
        heads = [_wrap(label.replace(" - ", " "), min(limit, 130), bold=True) for label in actors.values()]
        widths = [_size(h)[0] + 24 for h in heads]
        gaps = [(a + b) / 2 + 16 for a, b in zip(widths, widths[1:])]
        texts = [_wrap(f"{i}. {text}", limit) for i, (_, _, text, _) in enumerate(msgs, 1)]
        for (s, t, _, _), lines in zip(msgs, texts):
            lo, hi = sorted((order[s], order[t]))
            need = _size(lines)[0] + 28 - sum(gaps[lo:hi])
            if hi > lo and need > 0:
                gaps[lo:hi] = [g + need / (hi - lo) for g in gaps[lo:hi]]
        if sum(gaps) + (widths[0] + widths[-1]) / 2 + 28 <= PAGE_WIDTH:
            break
    spans = [sum(gaps[slice(*sorted((order[s], order[t])))]) - 28 for s, t, _, _ in msgs]
    texts = [_wrap(f"{i}. {m[2]}", max(limit, min(span, 260))) for i, (m, span) in enumerate(zip(msgs, spans), 1)]
    xs = [widths[0] / 2 + 14]
    for g in gaps:
        xs.append(xs[-1] + g)
    head_h = max(_size(h)[1] for h in heads) + 18
    right = xs[-1] + widths[-1] / 2 + 14
    y, rows = 14 + head_h + 10, []
    for (s, t, _, dashed), lines in zip(msgs, texts):
        w, h = _size(lines)
        a, b = xs[order[s]], xs[order[t]]
        mid = (a + b) / 2 if a != b else a + 40 + w / 2
        y += h + 16
        path = f"M {a:.1f} {y:.1f} L {b:.1f} {y:.1f}" if a != b else f"M {a:.1f} {y - 12:.1f} h 30 v 12 h -30"
        rows.append(
            f'<rect x="{mid - w / 2 - 8:.1f}" y="{y - h - 6:.1f}" width="{w + 16:.1f}" height="{h + 2:.1f}" fill="var(--bp-bg-0)"/>'
            + _text(lines, mid, y - h / 2 - 6)
            + f'<path d="{path}" fill="none" stroke="{MUTED}" stroke-width="1.5"'
            f' stroke-dasharray="{DASH if dashed else "none"}" marker-end="url(#{prefix}pic-arr)"/>'
        )
        right = max(right, mid + w / 2 + 14)
    bottom = y + 24
    parts = []
    for x, w, lines in zip(xs, widths, heads):
        parts.append(f'<line x1="{x:.1f}" y1="{14 + head_h:.1f}" x2="{x:.1f}" y2="{bottom:.1f}" stroke="var(--bp-border)" stroke-width="1.5"/>')
        parts.append(_shape("box", x, 14 + head_h / 2, w, head_h) + _text(lines, x, 14 + head_h / 2))
    return _svg(prefix, title, right, bottom + 14, "".join(parts + rows))
