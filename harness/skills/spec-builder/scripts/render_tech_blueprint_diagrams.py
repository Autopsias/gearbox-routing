#!/usr/bin/env python3
"""Markdown parsing and HTML-over-SVG Mermaid diagram rendering for Layer 2 blueprints."""

from __future__ import annotations

import html
import re
import sys

from diagram_picture import draw_graph, draw_sequence

FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)
FENCE_RE = re.compile(r"```mermaid\s*\n(.*?)```", re.S)
MARKER_RE = re.compile(r"\s*(?:\[(?:L\d+|S\d+|ASSUMPTION)\])+")
ID_LINE_RE = re.compile(
    r"^-\s+((?:E\d+-)?(?:FR|UJ|OQ)-?\d+|R\d+|FR-?\d+|NFR-?\d+|OKR-\d+|INV-\d+|UJ-\d+|ASK-\d+|D\d+|P\d+|OQ\d+):\s*(.+)$"
)
KNOWN_REF_RE = re.compile(
    r"\b((?:E\d+-)?(?:FR|UJ|OQ)-?\d+|R\d+|FR-\d+|NFR\d+|OKR-\d+|INV-\d+|UJ-\d+|ASK-\d+|D\d+|P\d+|OQ\d+)\b"
)
CODE_RE = re.compile(r"`([^`<>]+)`")
FLOW_NODE_RE = re.compile(
    r'([A-Za-z0-9_]+)\s*(?:\[\("([^"]+)"\)\]|\[\(([^)]+)\)\]|\["([^"]+)"\]|\[([^\]]+)\]|\{"([^"]+)"\}|\{([^}]+)\}|\("([^"]+)"\)|\(([^)]+)\))'
)
FLOW_EDGE_RE = re.compile(
    r'([A-Za-z0-9_]+)(?:\s*(?:\[[^\]]*\]|\{[^}]*\}|\([^)]*\)))?\s*(?:(-{2,}>|-\.+->|={2,}>)(?:\|"?([^"|]+)"?\|)?|--\s+(.+?)\s+-{2,}>)\s*([A-Za-z0-9_]+)'
)
SEQ_PART_RE = re.compile(r"^participant\s+([A-Za-z0-9_]+)(?:\s+as\s+(.+))?$")
SEQ_MSG_RE = re.compile(r"^([A-Za-z0-9_]+)\s*(-->>|->>|-->|->)\s*([A-Za-z0-9_]+)\s*:\s*(.+)$")
STATE_EDGE_RE = re.compile(r"^(\[\*\]|[A-Za-z0-9_]+)\s*-->\s*(\[\*\]|[A-Za-z0-9_]+)(?:\s*:\s*(.+))?$")
ER_EDGE_RE = re.compile(r"^([A-Za-z0-9_-]+)\s+([|o}{]+--[|o}{]+)\s+([A-Za-z0-9_-]+)\s*:\s*(.+)$")

ER_COUNT = {"||": "one", "|o": "0 or 1", "o|": "0 or 1", "}o": "many", "o{": "many", "}|": "1 or more", "|{": "1 or more"}


def esc(text: str) -> str:
    return html.escape(text.strip(), quote=True)


def strip_markers(text: str) -> str:
    return MARKER_RE.sub("", text).strip()


def slugify_heading(title: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s-]", "", title.lower())
    return re.sub(r"\s+", "-", cleaned.strip())


def parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    m = FM_RE.match(raw)
    if not m:
        return {}, raw
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, raw[m.end() :]


def parse_sections(body: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {"_preamble": []}
    current = "_preamble"
    in_fence = False
    for line in body.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            current = slugify_heading(line[3:])
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]
    return [c.strip().replace(r"\|", "|") for c in re.split(r"(?<!\\)\|", stripped)]


def parse_tables(section_text: str) -> list[tuple[list[str], list[list[str]]]]:
    tables: list[tuple[list[str], list[list[str]]]] = []
    lines = section_text.splitlines()
    i = 0
    while i + 1 < len(lines):
        if "|" in lines[i] and re.match(r"^\s*\|?[\s:-]+\|", lines[i + 1]):
            hdr = _split_table_row(lines[i])
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_split_table_row(lines[i]))
                i += 1
            tables.append((hdr, rows))
        else:
            i += 1
    return tables


def parse_bullets(section_text: str) -> list[str]:
    out: list[str] = []
    in_fence = False
    for line in section_text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence and line.lstrip().startswith("- "):
            out.append(line.lstrip())
    return out


def parse_grouped_bullets(section_text: str) -> list[tuple[str, list[str]]]:
    """Parse bullets grouped by ### subheadings, preserving heading order."""
    groups: list[tuple[str, list[str]]] = []
    cur_heading = ""
    cur_items: list[str] = []
    in_fence = False
    for line in section_text.splitlines():
        s = line.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if s.startswith("### "):
            if cur_items:
                groups.append((cur_heading, cur_items))
                cur_items = []
            cur_heading = s[4:].strip()
        elif line.lstrip().startswith("- "):
            cur_items.append(strip_markers(line.lstrip()[2:]))
    if cur_items:
        groups.append((cur_heading, cur_items))
    return groups


def parse_plain_lines(section_text: str) -> list[str]:
    out: list[str] = []
    in_fence = False
    for line in section_text.splitlines():
        s = line.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not s or s.startswith(("|", "<!--", "#", "- ")) or s == "[OPEN]":
            continue
        out.append(strip_markers(s))
    return out


def extract_id_items(lines: list[str]) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for line in lines:
        m = ID_LINE_RE.match(line)
        if m:
            items.append((m.group(1), strip_markers(m.group(2))))
    return items


def linkify_ids(text: str, defined_ids: set[str], skip_id: str = "") -> str:
    escaped = esc(text)

    def _sub(m: re.Match[str]) -> str:
        tok = m.group(1)
        if tok in defined_ids and tok != skip_id:
            return f'<a class="id-tag" href="#id-{esc(tok)}">{esc(tok)}</a>'
        return tok

    return CODE_RE.sub(r"<code>\1</code>", KNOWN_REF_RE.sub(_sub, escaped))


def svg_arrow(prefix: str, idx: int, dashed: bool = False) -> str:
    mid = f"{prefix}arr-{idx}"
    dash_attr = ' stroke-dasharray="4 3"' if dashed else ""
    return (
        f'<span class="edge-arrow" aria-hidden="true">'
        f'<svg viewBox="0 0 44 14" xmlns="http://www.w3.org/2000/svg">'
        f'<defs><marker id="{mid}" viewBox="0 0 10 10" refX="8" refY="5" '
        f'markerWidth="6" markerHeight="6" orient="auto">'
        f'<path d="M 0 1 L 10 5 L 0 9 z" fill="var(--bp-arrow)"/></marker></defs>'
        f'<line x1="2" y1="7" x2="38" y2="7" stroke="var(--bp-arrow)" '
        f'stroke-width="1.8"{dash_attr} marker-end="url(#{mid})"/>'
        f"</svg></span>"
    )


def _not_drawn(line: str) -> None:
    """Say it when a line of a diagram is lost, so that nobody trusts an incomplete picture."""
    if line and not re.match(r"%%|end$|title |direction |classDef |class |style |linkStyle |dateFormat |axisFormat |autonumber", line):
        print(f"warning: a diagram line is not on the page: {line}", file=sys.stderr)


def _wrap_diagram(title: str, kind: str, prefix: str, inner: str, picture: str = "") -> str:
    if picture:
        inner = f'{picture}<details class="diagram-list"><summary data-structural="true">The same as a list</summary>{inner}</details>'
    return (
        f'<div class="diagram-card" id="{prefix}card" role="region" aria-label="{esc(title)}">'
        f'<div class="diagram-header" data-structural="true">'
        f'<p class="diagram-title">{esc(title)}</p><span class="diagram-kind">{esc(kind)}</span></div>'
        f"{inner}</div>"
    )


def _flow_node_html(prefix: str, nid: str, label: str, shape: str) -> str:
    return (
        f'<div class="flow-node shape-{shape}" id="{prefix}n-{esc(nid)}">'
        f'<span class="flow-node-id" data-structural="true">{esc(nid)}</span>'
        f'<span class="flow-node-title">{esc(label)}</span></div>'
    )


def _parse_flowchart(
    code: str,
) -> tuple[dict[str, tuple[str, str]], list[tuple[str, list[str]]], list[tuple[str, str, str, bool]]]:
    nodes: dict[str, tuple[str, str]] = {}
    groups: list[tuple[str, list[str]]] = []
    cur_group: list[str] | None = None
    edges: list[tuple[str, str, str, bool]] = []
    for raw_line in code.splitlines()[1:]:
        line = raw_line.strip()
        if not line or line.startswith("%%"):
            continue
        if line.startswith("subgraph "):
            glabel = re.sub(r'^subgraph\s+[A-Za-z0-9_]*\s*(?:\["?([^"\]]+)"?\])?', r"\1", line).strip() or line[9:]
            cur_group = []
            groups.append((glabel, cur_group))
            continue
        if line == "end":
            cur_group = None
            continue
        _collect_flow_nodes(line, nodes, cur_group)
        known = len(edges)
        pos = 0
        while pos < len(line):
            em = FLOW_EDGE_RE.match(line, pos)
            if not em:
                break
            src, arrow_tok, lbl1, lbl2, dst = em.groups()
            nodes.setdefault(src, (src, "box"))
            nodes.setdefault(dst, (dst, "box"))
            edges.append((src, dst, (lbl1 or lbl2 or "").strip(), (arrow_tok or "").startswith("-.")))
            pos = em.start(5)
        if len(edges) == known and (re.search(r"--|==|-\.", line) or not FLOW_NODE_RE.search(line)):
            _not_drawn(line)
    return nodes, groups, edges


def _collect_flow_nodes(line: str, nodes: dict[str, tuple[str, str]], cur_group: list[str] | None) -> None:
    for nm in FLOW_NODE_RE.finditer(line):
        nid = nm.group(1)
        lbl = next((g for g in nm.groups()[1:] if g is not None), nid)
        shape = "store" if "[(" in nm.group(0) else ("decision" if "{" in nm.group(0) else "box")
        if nodes.get(nid, (nid, "box")) == (nid, "box"):  # an arrow can use a box before the line that names it
            nodes[nid] = (lbl, shape)
        if cur_group is not None and nid not in cur_group:
            cur_group.append(nid)


def render_flowchart(code: str, diag_num: int, title: str) -> str:
    prefix = f"diag-{diag_num}-"
    nodes, groups, edges = _parse_flowchart(code)
    grouped_ids = {nid for _, ids in groups for nid in ids}
    ungrouped = [nid for nid in nodes if nid not in grouped_ids]
    parts: list[str] = []
    if ungrouped:
        parts.append('<div class="flow-nodes">' + "".join(_flow_node_html(prefix, n, *nodes[n]) for n in ungrouped) + "</div>")
    for glabel, gids in groups:
        inner = "".join(_flow_node_html(prefix, n, *nodes[n]) for n in gids if n in nodes)
        parts.append(f'<div class="diag-group"><p class="diag-group-title">{esc(glabel)}</p><div class="flow-nodes">{inner}</div></div>')
    edge_rows = [
        f'<div class="edge-row"><span class="edge-end">{esc(nodes[s][0])}</span>'
        f'<span class="edge-mid">{svg_arrow(prefix, idx, d)}'
        f'{f"<span class=edge-label>{esc(lbl)}</span>" if lbl else ""}</span>'
        f'<span class="edge-end">{esc(nodes[t][0])}</span></div>'
        for idx, (s, t, lbl, d) in enumerate(edges, 1)
    ]
    edges_html = f'<div class="edge-list">{"".join(edge_rows)}</div>' if edge_rows else ""
    direction = "LR" if re.match(r"\s*(?:flowchart|graph)\s+(?:LR|RL)\b", code) else "TB"
    return _wrap_diagram(title, "Flowchart", prefix, "".join(parts) + edges_html, draw_graph(prefix, title, nodes, groups, edges, direction))


def render_sequence(code: str, diag_num: int, title: str) -> str:
    prefix = f"diag-{diag_num}-"
    actors: dict[str, str] = {}
    msgs: list[tuple[str, str, str, bool]] = []
    for raw_line in code.splitlines()[1:]:
        line = raw_line.strip()
        pm = SEQ_PART_RE.match(line)
        if pm:
            actors[pm.group(1)] = (pm.group(2) or pm.group(1)).strip()
            continue
        mm = SEQ_MSG_RE.match(line)
        if mm:
            src, arrow, dst, text = mm.groups()
            actors.setdefault(src, src)
            actors.setdefault(dst, dst)
            msgs.append((src, dst, text.strip(), arrow.startswith("--")))
        else:
            _not_drawn(line)
    actor_html = "".join(f'<span class="seq-actor" id="{prefix}a-{esc(k)}">{esc(v)}</span>' for k, v in actors.items())
    rows = [
        f'<div class="edge-row"><span class="edge-end"><span class="seq-step" data-structural="true">{idx}.</span>{esc(actors[s])}</span>'
        f'<span class="edge-mid">{svg_arrow(prefix, idx, d)}<span class="edge-label">{esc(txt)}</span></span>'
        f'<span class="edge-end">{esc(actors[t])}</span></div>'
        for idx, (s, t, txt, d) in enumerate(msgs, 1)
    ]
    return _wrap_diagram(title, "Sequence", prefix, f'<div class="seq-actors">{actor_html}</div><div class="edge-list">{"".join(rows)}</div>', draw_sequence(prefix, title, actors, msgs))


def render_state(code: str, diag_num: int, title: str) -> str:
    prefix = f"diag-{diag_num}-"
    states: list[str] = []
    edges: list[tuple[str, str, str]] = []
    for raw_line in code.splitlines()[1:]:
        sm = STATE_EDGE_RE.match(raw_line.strip())
        if sm:
            s, t, lbl = sm.groups()
            s_lbl, t_lbl = ("Start" if s == "[*]" else s), ("End" if t == "[*]" else t)
            for st in (s_lbl, t_lbl):
                if st not in states:
                    states.append(st)
            edges.append((s_lbl, t_lbl, (lbl or "").strip()))
        else:
            _not_drawn(raw_line.strip())
    pills = "".join(f'<span class="seq-actor" id="{prefix}st-{i}">{esc(st)}</span>' for i, st in enumerate(states, 1))
    rows = [
        f'<div class="edge-row"><span class="edge-end">{esc(s)}</span>'
        f'<span class="edge-mid">{svg_arrow(prefix, idx, False)}'
        f'{f"<span class=edge-label>{esc(lbl)}</span>" if lbl else ""}</span>'
        f'<span class="edge-end">{esc(t)}</span></div>'
        for idx, (s, t, lbl) in enumerate(edges, 1)
    ]
    picture = draw_graph(prefix, title, {st: (st, "box") for st in states}, [], [(s, t, lbl, False) for s, t, lbl in edges])
    return _wrap_diagram(title, "State Lifecycle", prefix, f'<div class="seq-actors">{pills}</div><div class="edge-list">{"".join(rows)}</div>', picture)


def render_er(code: str, diag_num: int, title: str) -> str:
    prefix = f"diag-{diag_num}-"
    entities: list[str] = []
    rels: list[tuple[str, str, str, str]] = []
    for raw_line in code.splitlines()[1:]:
        em = ER_EDGE_RE.match(raw_line.strip())
        if em:
            a, card, b, rel = em.groups()
            for ent in (a, b):
                if ent not in entities:
                    entities.append(ent)
            rels.append((a, card, b, rel.strip()))
        else:
            _not_drawn(raw_line.strip())
    pills = "".join(f'<span class="seq-actor" id="{prefix}ent-{i}">{esc(e)}</span>' for i, e in enumerate(entities, 1))
    rows = [
        f'<div class="edge-row"><span class="edge-end">{esc(a)}</span>'
        f'<span class="edge-mid">{svg_arrow(prefix, idx, False)}<span class="edge-label">{esc(rel)} ({esc(card)})</span></span>'
        f'<span class="edge-end">{esc(b)}</span></div>'
        for idx, (a, card, b, rel) in enumerate(rels, 1)
    ]
    picture = draw_graph(
        prefix, title, {e: (e, "box") for e in entities}, [],
        [(a, b, f"{rel.replace('_', ' ')}\n({ER_COUNT.get(card[:2], card[:2])} to {ER_COUNT.get(card[-2:], card[-2:])})", False) for a, card, b, rel in rels],
    )
    return _wrap_diagram(title, "Entity Model", prefix, f'<div class="seq-actors">{pills}</div><div class="edge-list">{"".join(rows)}</div>', picture)


def render_gantt(code: str, diag_num: int, title: str) -> str:
    prefix = f"diag-{diag_num}-"
    rows: list[str] = []
    cur_sec = ""
    for raw_line in code.splitlines()[1:]:
        line = raw_line.strip()
        if not line or line.startswith(("title ", "dateFormat ", "axisFormat ")):
            continue
        if line.startswith("section "):
            cur_sec = line[8:].strip()
        elif ":" in line:
            task, meta = line.split(":", 1)
            sec_tag = f"{cur_sec} · " if cur_sec else ""
            rows.append(f'<div class="gantt-row"><span class="gantt-task">{esc(sec_tag + task.strip())}</span><span class="gantt-meta">{esc(meta.strip())}</span></div>')
    return _wrap_diagram(title, "Timeline", prefix, f'<div class="gantt-list">{"".join(rows)}</div>')


def render_mermaid_block(code: str, diag_num: int, title: str) -> str:
    first = next((ln.strip() for ln in code.splitlines() if ln.strip()), "")
    if first.startswith(("flowchart", "graph")):
        return render_flowchart(code, diag_num, title)
    if first.startswith("sequenceDiagram"):
        return render_sequence(code, diag_num, title)
    if first.startswith("stateDiagram"):
        return render_state(code, diag_num, title)
    if first.startswith("erDiagram"):
        return render_er(code, diag_num, title)
    if first.startswith("gantt"):
        return render_gantt(code, diag_num, title)
    return _wrap_diagram(title, "Diagram", f"diag-{diag_num}-", f'<pre class="diagram-fallback"><code>{esc(code)}</code></pre>')
