#!/usr/bin/env python3
"""Render Layer 2 Technical / FDE Interactive HTML Blueprint from Layer 1 Markdown.

Implements Direction A (Progressive-Disclosure Architecture Atlas) and conforms
to skills/spec-builder/references/contract.md section 11.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _check_doc_plan_a import resolve_doc_template  # noqa: E402
from _render_tech_blueprint_helpers import (  # noqa: E402
    JS_RUNTIME,
    classify_oq_status,
    render_classification_chip,
    resolve_classification,
    warn_if_data_added_overwrite,
)
from render_tech_blueprint_diagrams import (  # noqa: E402
    FENCE_RE,
    esc,
    extract_id_items,
    linkify_ids,
    parse_bullets,
    parse_frontmatter,
    parse_grouped_bullets,
    parse_plain_lines,
    parse_sections,
    parse_tables,
    render_mermaid_block,
    strip_markers,
)

BRAND_CHOICES = ("auto", "northwind-tech", "neutral")
NORTHWIND_RE = re.compile(r"\bNorthwind\b|northwind\\.example|\bInternal\b")
SOURCE_MARK_RE = re.compile(r"\[(L\d+|S\d+|ASSUMPTION)\]")
_OUT_HEADING_RE = re.compile(r"\b(?:out\s+of\s+scope|non-?goals?|never|excluded|not\s+in\s+scope|won't\s+build)\b", re.I)
_HAS_NEG_CUE_RE = re.compile(r"\b(?:out\s+of\s+scope|never|not|no|non-?goals?|excluded|forbidden|prohibited)\b|^\s*out\s*:", re.I)
_BOUNDARY_SLUGS: tuple[tuple[str, str], ...] = (
    ("boundaries", ""),
    ("scope-and-non-goals", ""),
    ("scope-non-goals", ""),
    ("scope", ""),
    ("non-goals", "Non-goals"),
    ("out-of-scope", "Out of scope"),
)


@dataclass
class Layer1Data:
    spec_meta: dict[str, str]
    spec_sec: dict[str, str]
    prd_sec: dict[str, str]
    arch_sec: dict[str, str]
    epics: list[tuple[str, dict[str, str]]]
    corpus: str
    loaded_docs: list[str]
    has_arch: bool
    doc_metas: list[dict[str, str]] = field(default_factory=list)
    doc_templates: dict[str, str] = field(default_factory=dict)
    epic_sources: list[tuple[str, str]] = field(default_factory=list)
    diag_count: int = 0
    defined_ids: set[str] = field(default_factory=set)

    def next_diagram(self, code: str, title: str) -> str:
        self.diag_count += 1
        return render_mermaid_block(code, self.diag_count, title)


def detect_brand(brand_arg: str, spec_path: Path, docs_dir: Path, corpus: str) -> str:
    if brand_arg in ("northwind-tech", "neutral"):
        return brand_arg
    path_text = f"{spec_path.resolve()} {docs_dir.resolve()}"
    if NORTHWIND_RE.search(path_text) or NORTHWIND_RE.search(corpus):
        return "northwind-tech"
    return "neutral"


def parse_okrs(prd_sections: dict[str, str]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for hdr, rows in parse_tables(prd_sections.get("okrs", "")):
        low = [h.lower() for h in hdr]
        if {"id", "metric", "unit"}.issubset(low):
            for row in rows:
                if len(row) >= 7:
                    out.append({
                        "id": row[0], "metric": row[1], "unit": row[2],
                        "today": row[3], "passable": row[4], "good": row[5], "excellent": row[6],
                    })
    return out


def load_layer1(spec_path: Path, docs_dir: Path) -> Layer1Data:
    spec_raw = spec_path.read_text(encoding="utf-8")
    spec_meta, spec_body = parse_frontmatter(spec_raw)
    spec_sec = parse_sections(spec_body)
    doc_texts = [spec_raw]
    prd_sec: dict[str, str] = {}
    arch_sec: dict[str, str] = {}
    epics: list[tuple[str, dict[str, str]]] = []
    loaded_docs: list[str] = [spec_path.name]
    doc_metas: list[dict[str, str]] = []
    doc_templates: dict[str, str] = {"spec": resolve_doc_template(spec_path, spec_meta.get("template", ""))}
    epic_sources: list[tuple[str, str]] = []
    for name, target in (("prd.md", prd_sec), ("architecture.md", arch_sec)):
        p = docs_dir / name
        if p.is_file():
            raw = p.read_text(encoding="utf-8")
            doc_texts.append(raw)
            loaded_docs.append(name)
            meta, body = parse_frontmatter(raw)
            doc_metas.append(meta)
            doc_templates[p.stem.lower()] = resolve_doc_template(p, meta.get("template", ""))
            target.update(parse_sections(body))
    for ep in sorted(docs_dir.glob("prd-epic-*.md")):
        raw = ep.read_text(encoding="utf-8")
        doc_texts.append(raw)
        loaded_docs.append(ep.name)
        meta, body = parse_frontmatter(raw)
        doc_metas.append(meta)
        epic_sources.append((ep.name, resolve_doc_template(ep, meta.get("template", ""))))
        epics.append((meta.get("title", ep.stem), parse_sections(body)))
    data = Layer1Data(
        spec_meta=spec_meta, spec_sec=spec_sec, prd_sec=prd_sec, arch_sec=arch_sec,
        epics=epics, corpus="\n".join(doc_texts), loaded_docs=loaded_docs, has_arch=bool(arch_sec),
        doc_metas=doc_metas, doc_templates=doc_templates, epic_sources=epic_sources,
    )
    data.defined_ids = collect_defined_ids(data)
    return data


def collect_defined_ids(data: Layer1Data) -> set[str]:
    ids: set[str] = set()
    dec_block = data.arch_sec.get("decisions", "") if data.has_arch else data.spec_sec.get("shared-decisions", "")
    blocks = [
        data.spec_sec.get("asks", ""), data.spec_sec.get("requirements", ""),
        data.spec_sec.get("plans", ""), data.prd_sec.get("invariants", ""), dec_block,
        data.spec_sec.get("open-questions", ""), data.prd_sec.get("open-questions", ""),
        data.arch_sec.get("open-questions", ""),
    ]
    blocks.extend(esec.get("open-questions", "") for _, esec in data.epics)
    for sec in blocks:
        for item_id, _ in extract_id_items(parse_bullets(sec)):
            ids.add(item_id)
    for okr in parse_okrs(data.prd_sec):
        ids.add(okr["id"])
    return ids


def render_table(headers: list[str], rows: list[list[str]], defined: set[str], id_col: int | None = None) -> str:
    th = "".join(f"<th>{esc(h)}</th>" for h in headers)
    trs: list[str] = []
    used_ids: set[str] = set()
    for row in rows:
        row_id = row[id_col].strip() if id_col is not None and id_col < len(row) else ""
        tr_attr = ""
        if row_id:
            anchor, n = f"id-{row_id}", 2
            while anchor in used_ids:
                anchor, n = f"id-{row_id}-{n}", n + 1
            used_ids.add(anchor)
            tr_attr = f' data-spec-id="{esc(row_id)}" id="{esc(anchor)}"'
        tds: list[str] = []
        for idx, h in enumerate(headers):
            cell_text = row[idx] if idx < len(row) else ""
            val = SOURCE_MARK_RE.sub(r"\1", cell_text).strip() if h.lower() == "source" else strip_markers(cell_text)
            cell = f'<span class="id-tag">{esc(row_id)}</span>' if idx == id_col and row_id else linkify_ids(val, defined, skip_id=row_id)
            tds.append(f'<td data-label="{esc(h)}">{cell}</td>')
        trs.append(f"<tr{tr_attr}>{''.join(tds)}</tr>")
    return f'<table class="bp-table"><thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table>'


def render_okr_table(okrs: list[dict[str, str]]) -> str:
    hdrs = ["ID", "Metric", "Unit", "Today", "Passable", "Good", "Excellent"]
    th = "".join(f"<th>{h}</th>" for h in hdrs)
    trs: list[str] = []
    for o in okrs:
        u = esc(o["unit"])
        cells = [
            f'<td data-label="ID"><span class="id-tag">{esc(o["id"])}</span></td>',
            f'<td data-label="Metric">{esc(o["metric"])}</td>',
            f'<td data-label="Unit">{u}</td>',
        ]
        for lvl, label in (("today", "Today"), ("passable", "Passable"), ("good", "Good"), ("excellent", "Excellent")):
            cells.append(
                f'<td data-label="{label}"><span class="metric-val" '
                f'data-metric-unit="{u}" data-metric-level="{lvl}">{esc(o[lvl])}</span></td>'
            )
        trs.append(f'<tr data-spec-id="{esc(o["id"])}" id="id-{esc(o["id"])}">{"".join(cells)}</tr>')
    return f'<table class="bp-table"><thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table>'


def render_kpi_strip(okrs: list[dict[str, str]]) -> str:
    if not okrs:
        return ""
    tiles: list[str] = []
    for o in okrs[:4]:
        # A target, never a result: a level counts only when it holds a figure (not TBD, not an OQ<n>).
        agreed = [k for k in ("good", "passable") if re.match(r"\W*\d", o[k])]
        lvl = agreed[0] if agreed else "good"
        tiles.append(
            f'<div class="kpi-tile" data-spec-id="{esc(o["id"])}">'
            f'<div class="kpi-head"><span class="id-tag">{esc(o["id"])}</span>'
            f'<span class="status-pill status-info" data-structural="true">{f"Target: {lvl}" if agreed else "No level yet"}</span></div>'
            f'<span class="num">'
            f'<span class="metric-val" data-metric-unit="{esc(o["unit"])}" data-metric-level="{lvl}">{esc(o[lvl])}</span>'
            f'<span class="u">{esc(o["unit"])}</span></span>'
            f'<span class="lbl">{esc(o["metric"])}</span></div>'
        )
    return f'<div class="kpi-strip" data-spec-section="okrs">{"".join(tiles)}</div>'


def render_drawer(
    sec_id: str, tab_group: str, title: str, count_label: str, body_html: str, is_open: bool = False
) -> str:
    open_attr = " open" if is_open else ""
    return (
        f'<section class="atlas-panel" data-spec-section="{esc(sec_id)}" data-tab-group="{esc(tab_group)}" id="sec-{esc(sec_id)}">'
        f'<details class="atlas-drawer"{open_attr}>'
        f'<summary><span class="drawer-title"><span class="drawer-caret" data-structural="true">&#9656;</span>{esc(title)}</span>'
        f'<span class="drawer-count" data-structural="true">{esc(count_label)}</span></summary>'
        f'<div class="drawer-body">{body_html}</div></details></section>'
    )


def _id_card_list(items: list[tuple[str, str]], defined: set[str]) -> str:
    rows = [
        f'<li class="item-card" data-spec-id="{esc(iid)}" id="id-{esc(iid)}">'
        f'<span class="id-tag">{esc(iid)}</span> {linkify_ids(txt, defined, iid)}</li>'
        for iid, txt in items
    ]
    return f'<ul class="item-list">{"".join(rows)}</ul>'


def _stack_parts(data: Layer1Data) -> list[str]:
    """The technologies of architecture.md "## Stack", with the reason for each when the document gives one."""
    src = data.arch_sec.get("stack", "")
    body = [render_table(h, r, data.defined_ids) for h, r in parse_tables(src)]
    items = [strip_markers(b[2:]) for b in parse_bullets(src)]
    if items:
        body.append('<ul class="item-list">' + "".join(f'<li class="item-card">{linkify_ids(i, data.defined_ids)}</li>' for i in items) + "</ul>")
    return ['<h3 class="panel-kicker" data-structural="true">Technologies, and why each one is there</h3>', *body] if body else []


def _panel_architecture(data: Layer1Data) -> str:
    parts: list[str] = []
    if data.has_arch:
        parts.extend(f'<p class="section-note">{linkify_ids(ln, data.defined_ids)}</p>' for ln in parse_plain_lines(data.arch_sec.get("design-paradigm", "")))
        for i, code in enumerate(FENCE_RE.findall(data.arch_sec.get("system-diagrams-and-seams", "")), 1):
            parts.append(data.next_diagram(code, f"System Diagram {i} (architecture.md)"))
        dec_items = extract_id_items(parse_bullets(data.arch_sec.get("decisions", "")))
    else:
        parts.append('<p class="section-note" data-structural="true">No docs/spec/architecture.md present — rendering shared decisions from SPEC.md.</p>')
        dec_items = extract_id_items(parse_bullets(data.spec_sec.get("shared-decisions", "")))
    for i, code in enumerate(FENCE_RE.findall(data.prd_sec.get("shared-nouns-and-seams", "")), 1):
        parts.append(data.next_diagram(code, f"Domain Model {i} (prd.md)"))
    for i, code in enumerate(FENCE_RE.findall(data.prd_sec.get("journeys", "")), 1):
        parts.append(data.next_diagram(code, f"User Journey Flow {i} (prd.md)"))
    for i, code in enumerate(FENCE_RE.findall(data.prd_sec.get("deferred-decisions-and-risks", "")), 1):
        parts.append(data.next_diagram(code, f"Milestone Timeline {i} (prd.md)"))
    parts.extend(_stack_parts(data))
    if dec_items:
        parts.append(_id_card_list(dec_items, data.defined_ids))
    return render_drawer("shared-decisions", "arch", "Architecture, Diagrams & Shared Decisions", f"{len(dec_items)} decisions · {data.diag_count} diagrams", "".join(parts), is_open=True)


def _panel_seams(data: Layer1Data) -> str:
    parts: list[str] = []
    for src_sec in (data.arch_sec.get("system-diagrams-and-seams", ""), data.prd_sec.get("shared-nouns-and-seams", "")):
        parts.extend(render_table(h, r, data.defined_ids) for h, r in parse_tables(src_sec))
    for etitle, esec in data.epics:
        stxt = esec.get("seams", "")
        parts.extend(data.next_diagram(c, f"{etitle} — Seams Sequence") for c in FENCE_RE.findall(stxt))
        parts.extend(render_table(h, r, data.defined_ids) for h, r in parse_tables(stxt))
        sbuls = [strip_markers(b[2:]) for b in parse_bullets(stxt)]
        if sbuls:
            parts.append('<ul class="item-list">' + "".join(f'<li class="item-card">{linkify_ids(b, data.defined_ids)}</li>' for b in sbuls) + "</ul>")
    if not parts:
        return ""
    return render_drawer("seams", "seams", "System & Cross-Epic Seams", f"{len(parts)} blocks", "".join(parts))


def _panel_failures_and_ai(data: Layer1Data) -> str:
    parts: list[str] = []
    for etitle, esec in data.epics:
        ftxt = esec.get("failure-modes-rules-and-edge-cases", "")
        parts.extend(data.next_diagram(c, f"{etitle} — Lifecycle State Diagram") for c in FENCE_RE.findall(ftxt))
        parts.extend(render_table(h, r, data.defined_ids) for h, r in parse_tables(ftxt))
        parts.extend(data.next_diagram(c, f"{etitle} — Journey Flowchart") for c in FENCE_RE.findall(esec.get("journeys-and-flows", "")))
        for hdr, rows in parse_tables(esec.get("product-and-ai-specifics", "")):
            parts.append(f'<p class="panel-kicker" data-structural="true">{esc(etitle)} — AI Evaluation Thresholds & Fallbacks</p>' + render_table(hdr, rows, data.defined_ids))
    if not parts:
        return ""
    return render_drawer("failure-modes", "failures", "Failure Modes, Lifecycles & AI Eval Thresholds", f"{len(parts)} blocks", "".join(parts))


def _panel_instrumentation(data: Layer1Data) -> str:
    parts: list[str] = []
    for etitle, esec in data.epics:
        itxt = esec.get("instrumentation", "")
        parts.extend(render_table(h, r, data.defined_ids) for h, r in parse_tables(itxt))
        ibuls = [strip_markers(b[2:]) for b in parse_bullets(itxt)]
        if ibuls:
            parts.append(f'<p class="panel-kicker" data-structural="true">{esc(etitle)}</p><ul class="item-list">' + "".join(f'<li class="item-card">{linkify_ids(b, data.defined_ids)}</li>' for b in ibuls) + "</ul>")
    if not parts:
        return ""
    return render_drawer("instrumentation", "reqs", "Instrumentation & Telemetry", f"{len(parts)} blocks", "".join(parts))


def _panel_boundaries(data: Layer1Data) -> str:
    groups: list[tuple[str, list[str]]] = []
    seen: set[tuple[str, str]] = set()
    for sec_map in (data.spec_sec, data.prd_sec):
        for slug, default_heading in _BOUNDARY_SLUGS:
            src = sec_map.get(slug, "")
            if not src:
                continue
            for heading, items in parse_grouped_bullets(src):
                eff_heading = heading or default_heading
                fresh = [b for b in items if (eff_heading.lower(), b) not in seen]
                seen.update((eff_heading.lower(), b) for b in fresh)
                if fresh:
                    groups.append((eff_heading, fresh))
    if not groups:
        return ""
    parts: list[str] = []
    total = 0
    for heading, items in groups:
        if heading:
            parts.append(f'<h4 class="scope-heading">{esc(heading)}</h4>')
        is_out = bool(heading and _OUT_HEADING_RE.search(heading))
        lis = [
            f'<li class="item-card">{f"<span class=scope-tag>{esc(heading)}:</span> " if (is_out and not _HAS_NEG_CUE_RE.search(b)) else ""}'
            f"{linkify_ids(b, data.defined_ids)}</li>"
            for b in items
        ]
        parts.append(f'<ul class="item-list">{"".join(lis)}</ul>')
        total += len(items)
    return render_drawer("boundaries", "reqs", "Scope Boundaries", f"{total} items", "".join(parts))


def _panel_open_questions(data: Layer1Data) -> str:
    seen: set[tuple[str, str]] = set()
    rows: list[list[str]] = []
    sources: list[tuple[str, str, str]] = [
        ("SPEC.md", data.spec_sec.get("open-questions", ""), data.doc_templates.get("spec", "spec")),
        ("docs/spec/prd.md", data.prd_sec.get("open-questions", ""), data.doc_templates.get("prd", "prd")),
        ("docs/spec/architecture.md", data.arch_sec.get("open-questions", ""), data.doc_templates.get("architecture", "architecture")),
    ]
    for idx, (_, esec) in enumerate(data.epics):
        ename, etpl = data.epic_sources[idx] if idx < len(data.epic_sources) else (f"epic-{idx}", "prd-epic")
        sources.append((ename, esec.get("open-questions", ""), etpl))
    for source_rel, src, doc_stem in sources:
        for oqid, txt in extract_id_items(parse_bullets(src)):
            key = (source_rel, oqid)
            if key not in seen:
                seen.add(key)
                status = classify_oq_status(txt, doc_stem=doc_stem)
                rows.append([oqid, txt, status])
    if not rows:
        return ""
    return render_drawer("open-questions", "oqs", "Open Questions", f"{len(rows)} questions", render_table(["ID", "Question", "Status"], rows, data.defined_ids, id_col=0))


def _build_panels(data: Layer1Data, okrs: list[dict[str, str]]) -> str:
    panels = [_panel_architecture(data)]
    asks = extract_id_items(parse_bullets(data.spec_sec.get("asks", "")))
    if asks:
        ask_html = "".join(f'<div class="ask-card" data-spec-id="{esc(aid)}" id="id-{esc(aid)}"><span class="id-tag">{esc(aid)}</span> {linkify_ids(txt, data.defined_ids, aid)}</div>' for aid, txt in asks)
        panels.append(render_drawer("asks", "overview", "Confirmed Asks", f"{len(asks)} asks", ask_html, is_open=True))
    if okrs:
        notes = "".join(f'<p class="section-note">{linkify_ids(strip_markers(b[2:]), data.defined_ids)}</p>' for b in parse_bullets(data.prd_sec.get("okrs", "")))
        panels.append(render_drawer("okrs", "overview", "Graded OKRs & Counter-Metrics", f"{len(okrs)} OKRs", render_okr_table(okrs) + notes))
    for opt in (_panel_seams(data), _panel_failures_and_ai(data)):
        if opt:
            panels.append(opt)
    invs = extract_id_items(parse_bullets(data.prd_sec.get("invariants", "")))
    if invs:
        panels.append(render_drawer("invariants", "failures", "Pass/Fail Invariants", f"{len(invs)} invariants", _id_card_list(invs, data.defined_ids)))
    reqs = extract_id_items(parse_bullets(data.spec_sec.get("requirements", "")))
    plans = extract_id_items(parse_bullets(data.spec_sec.get("plans", "")))
    if reqs or plans:
        body = render_table(["ID", "Requirement & Verification"], [[r, t] for r, t in reqs], data.defined_ids, id_col=0) if reqs else ""
        if plans:
            body += '<p class="panel-kicker" data-structural="true">Delivery Plans</p>' + _id_card_list(plans, data.defined_ids)
        panels.append(render_drawer("requirements", "reqs", "Requirements & Plans (SPEC.md)", f"{len(reqs)} reqs · {len(plans)} plans", body))
    inst = _panel_instrumentation(data)
    if inst:
        panels.append(inst)
    bnd = _panel_boundaries(data)
    if bnd:
        panels.append(bnd)
    oqs = _panel_open_questions(data)
    if oqs:
        panels.append(oqs)
    return "".join(panels)


def render_blueprint(spec_path: Path, docs_dir: Path, brand_arg: str) -> str:
    data = load_layer1(spec_path, docs_dir)
    brand = detect_brand(brand_arg, spec_path, docs_dir, data.corpus)
    okrs = parse_okrs(data.prd_sec)
    css = (SCRIPT_DIR.parent / "assets" / "tech-blueprint.css").read_text(encoding="utf-8")
    title = data.spec_meta.get("endeavour") or "Technical Specification Blueprint"
    updated = data.spec_meta.get("updated") or "undated"
    classification = resolve_classification(data.spec_meta, data.doc_metas)
    cls_header = render_classification_chip(classification, variant="header")
    cls_footer = render_classification_chip(classification, variant="footer")
    outcome_lines = parse_plain_lines(data.spec_sec.get("outcome", "")) or parse_plain_lines(data.prd_sec.get("problem-and-users", ""))
    outcome_html = "".join(f"<p>{linkify_ids(ln, data.defined_ids)}</p>" for ln in outcome_lines)
    lockup = (
        '<div class="gt-lockup"><span class="gt-brand-mark">Northwind</span><span class="gt-sep"></span><span>tech<i class="gt-cursor"></i></span></div>'
        if brand == "northwind-tech"
        else '<div class="gt-lockup"><span class="gt-brand-mark">SPEC</span><span class="gt-sep"></span><span>blueprint</span></div>'
    )
    return (
        f'<!DOCTYPE html>\n<html lang="en" data-brand="{esc(brand)}">\n<head>\n'
        f'<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(title)} — Technical Blueprint</title>\n<style>\n{css}\n</style>\n</head>\n<body>\n"
        f'<div class="atlas-shell">\n  <header class="atlas-hero">\n'
        f'    <div class="eyebrow-row" data-structural="true">{lockup}\n'
        f'      <div class="meta-chips"><span class="chip accent">Layer 2 · FDE Blueprint</span>'
        f'<span class="chip">Brand: {esc(brand)}</span><span class="chip">Updated: {esc(updated)}</span>'
        f'{cls_header}'
        f'<button type="button" class="print-btn" id="print-btn">Print / PDF</button></div></div>\n'
        f"    <h1>{esc(title)}</h1>\n"
        f'    <div class="outcome-block" data-spec-section="outcome">{outcome_html}</div>\n'
        f"    {render_kpi_strip(okrs)}\n  </header>\n"
        f'  <nav class="atlas-nav" aria-label="Blueprint sections" data-structural="true">\n'
        f'    <div class="atlas-tabs">'
        f'<button type="button" class="tab-btn active" data-tab="all">All Sections</button>'
        f'<button type="button" class="tab-btn" data-tab="arch">Architecture</button>'
        f'<button type="button" class="tab-btn" data-tab="overview">OKRs &amp; Asks</button>'
        f'<button type="button" class="tab-btn" data-tab="seams">Seams</button>'
        f'<button type="button" class="tab-btn" data-tab="failures">Failures &amp; AI Evals</button>'
        f'<button type="button" class="tab-btn" data-tab="reqs">Requirements</button>'
        f'<button type="button" class="tab-btn" data-tab="oqs">Open Qs</button></div>\n'
        f'    <button type="button" class="ctrl-btn" id="toggle-all-btn">Expand all</button>\n  </nav>\n'
        f'  <main class="atlas-main">\n    {_build_panels(data, okrs)}\n  </main>\n'
        f'  <footer class="atlas-footer" data-structural="true">'
        f'<span>Layer 1 sources: {esc(", ".join(data.loaded_docs))}</span>'
        f'<span>Source column: L is an entry of docs/spec/log.md, S is an input document, ASSUMPTION is not confirmed</span>'
        f'{cls_footer}'
        f"<span>Offline standalone HTML · Zero external requests</span></footer>\n"
        f"</div>\n<script>\n{JS_RUNTIME}\n</script>\n</body>\n</html>\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile Layer 1 spec docs into a Layer 2 Technical HTML Blueprint.")
    parser.add_argument("--spec", required=True, help="Path to SPEC.md")
    parser.add_argument("--docs", required=True, help="Path to docs/spec directory")
    parser.add_argument("--out", required=True, help="Output HTML file path")
    parser.add_argument("--brand", default="auto", choices=BRAND_CHOICES, help="Brand theme: auto, northwind-tech, or neutral")
    args = parser.parse_args(argv)
    spec_path, docs_dir = Path(args.spec), Path(args.docs)
    if not spec_path.is_file():
        print(f"error: SPEC file not found: {spec_path}", file=sys.stderr)
        return 1
    if not docs_dir.is_dir():
        print(f"error: docs directory not found: {docs_dir}", file=sys.stderr)
        return 1
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    warn_if_data_added_overwrite(out_path)
    out_path.write_text(render_blueprint(spec_path, docs_dir, args.brand), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
