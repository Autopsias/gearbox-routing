#!/usr/bin/env python3
"""Deterministic cross-layer fidelity gate for spec-builder views (contract.md §11).
CLI: --spec SPEC.md --docs docs/spec --view VIEW --layer 2|3|4 --format html|text|pptx|pdf-text
Exit 0 on 0 findings; exit 1 on drift; exit 2 on bad args. Stdlib only (python-pptx lazy).
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from _view_fidelity_rules import (  # noqa: E402
    WAIVE_MARKER_RE,
    LogEntry,
    ViewHTMLParser,
    apply_waivers,
    extract_line_waivers,
    filter_prose_compounds,
    join_pdf_wrapped_lines,
    non_goal_is_negated,
    normalize_target_hyphens,
    strip_copyright_footers,
    validate_html_waivers,
    view_oq_is_downgraded,
)
from check_view_fidelity_parse import (  # noqa: E402
    LEVEL_PAT,
    NEG_RE,
    OQ_CLOSED_RE,
    OQ_STATUS_RE,
    PLACEHOLDER_RE,
    SRT_TIMING_RE,
    AskRecord,
    CanonicalSpec,
    ParsedView,
    extract_component_versions,
    extract_metric_ops,
    extract_number_tokens,
    has_negation,
    key_tokens,
    load_canonical_spec,
    norm_unit,
    normalize_spelled_numbers,
    significant_stems,
    split_clauses,
    split_sentences,
    stem_overlap,
)

_ASK_NEG_RE = re.compile(
    r"\b(?:do\s+not|don't|does\s+not|doesn't|not\s+to|never|cannot|can't|must\s+not|mustn't|"
    r"will\s+not|won't|reject(?:ed|ing|s)?|defer(?:red|ring|s)?|decline[ds]?|deny|denied|"
    r"withhold|cancel(?:led|ed|s)?)\b",
    re.I,
)
_ASK_OWNER_SEG_RE = re.compile(
    r"\bowner\s*:\s*(.+?)(?=\s*(?:—|--|\||;|\b(?:by|after|before|until|due|deadline|on|from|starting)\s*:|$))",
    re.I,
)
_ASK_BAD_DEADLINE_RE = re.compile(r"\b(?:after|from|starting|beginning|no\s+earlier\s+than)\s*:", re.I)


def _walk_pptx_shapes(shapes, out: list[str]) -> None:
    for shape in shapes:
        if getattr(shape, "has_text_frame", False) and shape.text_frame is not None and shape.text_frame.text.strip():
            out.append(shape.text_frame.text.strip())
        if getattr(shape, "has_table", False) and shape.table is not None:
            for row in shape.table.rows:
                row_txt = " | ".join(c.text.strip() for c in row.cells if c.text.strip())
                if row_txt:
                    out.append(row_txt)
        if hasattr(shape, "shapes"):
            _walk_pptx_shapes(shape.shapes, out)


def load_view(
    view_path: Path, fmt: str, log_waivers: dict[str, LogEntry] | None = None
) -> tuple[ParsedView, list[str]]:
    if fmt == "html":
        p = ViewHTMLParser()
        p.feed(view_path.read_text(encoding="utf-8", errors="replace"))
        p.close()  # end of input: a guarded element still open is refused (UNCLOSED_GUARDED_ELEMENT)
        valid_widxs, html_errs = validate_html_waivers(
            p.waived_spans, log_waivers or {}, normalize_spelled_numbers, significant_stems
        )
        html_errs = p.errors + html_errs
        raw_text, raw_blocks, metric_cells = p.render(valid_widxs)
        text = normalize_spelled_numbers(raw_text)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        norm_blocks = {k: [normalize_spelled_numbers(v) for v in vs] for k, vs in raw_blocks.items()}
        return ParsedView(text, lines, text, lines, norm_blocks, metric_cells, False, tuple(extract_line_waivers(lines))), html_errs
    if fmt == "pptx":
        from pptx import Presentation
        visible_parts: list[str] = []
        notes_parts: list[str] = []
        for slide in Presentation(str(view_path)).slides:
            if (slide._element.get("show") or "").lower() in {"0", "false"}:
                continue
            _walk_pptx_shapes(slide.shapes, visible_parts)
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame and slide.notes_slide.notes_text_frame.text.strip():
                notes_parts.append(slide.notes_slide.notes_text_frame.text.strip())
        vis_text = normalize_spelled_numbers("\n".join(visible_parts))
        vis_lines = [ln.strip() for ln in vis_text.splitlines() if ln.strip()]
        all_text = normalize_spelled_numbers("\n".join(visible_parts + notes_parts))
        all_lines = [ln.strip() for ln in all_text.splitlines() if ln.strip()]
        return ParsedView(all_text, all_lines, vis_text, vis_lines, {}, [], False, tuple(extract_line_waivers(all_lines))), []
    raw = view_path.read_text(encoding="utf-8", errors="replace")
    if fmt == "pdf-text":
        raw = join_pdf_wrapped_lines(raw)
    is_caption = view_path.suffix.lower() in {".srt", ".vtt"}
    cleaned = SRT_TIMING_RE.sub("", raw) if is_caption else raw
    text = normalize_spelled_numbers(cleaned, include_single_words=is_caption)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return ParsedView(text, lines, text, lines, {}, [], is_caption, tuple(extract_line_waivers(lines))), []


def _is_grounded(tok: tuple[str, str, str], canonical: set[tuple[str, str, str]]) -> bool:
    val, scale, unit = tok
    if tok in canonical:
        return True
    if not scale and not unit:
        return any(cv == val and not cs for cv, cs, _ in canonical)
    return (not scale and bool(unit)) and any(cv == val and not cs and cu == unit for cv, cs, cu in canonical)


def _check_numbers(spec: CanonicalSpec, view: ParsedView) -> list[str]:
    cleaned = filter_prose_compounds(strip_copyright_footers(WAIVE_MARKER_RE.sub(" ", view.text)))
    toks = extract_number_tokens(cleaned, include_bare_single=view.is_caption)
    return [
        f"NUMBER_DRIFT: ungrounded or altered figure {v}{s} {u}".strip()
        for v, s, u in sorted(toks)
        if not _is_grounded((v, s, u), spec.numbers)
    ]


def _check_component_versions(spec: CanonicalSpec, view: ParsedView) -> list[str]:
    findings: list[str] = []
    for comp, ver in sorted(extract_component_versions(view.text)):
        allowed = spec.component_versions.get(comp)
        if allowed and ver not in allowed:
            findings.append(f"VERSION_SWAP: {comp} version {ver} does not match Layer 1 ({sorted(allowed)})")
    return findings


def _check_one_metric_cell(
    sid: str, level: str, unit_attr: str, cell_text: str, spec: CanonicalSpec
) -> list[str]:
    expected = spec.okr_targets.get((sid, level))
    if not expected:
        return []
    findings: list[str] = []
    norm_cell = normalize_spelled_numbers(cell_text, include_single_words=True)
    toks = extract_number_tokens(norm_cell, include_bare_single=True)
    if not toks:
        return [f"METRIC_TARGET_SWAP: {sid} ({level}) missing numeric target (got '{cell_text.strip()}')"]
    got_ops = extract_metric_ops(cell_text)
    if got_ops != expected.ops:
        findings.append(f"METRIC_TARGET_SWAP: {sid} ({level}) operator expected {expected.ops}, got {got_ops}")
    got_eff = {(gv, gs, gu or norm_unit(unit_attr)) for gv, gs, gu in toks}
    exp_vals = {ev for ev, _, _ in expected.tokens}
    for gv, gs, eff_unit in sorted(got_eff):
        if gv not in exp_vals:
            findings.append(f"METRIC_TARGET_SWAP: {sid} ({level}) expected {sorted(expected.tokens)}, got {gv}{gs} {eff_unit}".strip())
        elif not any(
            gv == ev and gs == es and not (eff_unit and eu and eff_unit != eu) and not (not eu and eff_unit)
            for ev, es, eu in expected.tokens
        ):
            findings.append(f"METRIC_UNIT_DRIFT: {sid} ({level}) expected {sorted(expected.tokens)}, got {gv}{gs} {eff_unit}".strip())
    missing_vals = sorted(exp_vals - {gv for gv, _, _ in got_eff})
    if missing_vals:
        findings.append(f"METRIC_TARGET_SWAP: {sid} ({level}) missing range/band value(s) {missing_vals}")
    return findings


def _check_bound_metric_cells(spec: CanonicalSpec, view: ParsedView) -> list[str]:
    findings: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()
    for sid, level, unit_attr, cell_text in view.metric_cells:
        seen_pairs.add((sid, level))
        findings.extend(_check_one_metric_cell(sid, level, unit_attr, cell_text, spec))
    if view.metric_cells:
        for sid, level in sorted(spec.okr_targets):
            if (sid, level) not in seen_pairs:
                findings.append(f"METRIC_TARGET_SWAP: {sid} ({level}) missing bound metric cell")
    return findings


def _check_level_patterns(okr_id: str, blk: str, spec: CanonicalSpec) -> list[str]:
    findings: list[str] = []
    for m in LEVEL_PAT.finditer(blk):
        level = m.group(1).lower()
        exp = spec.okr_targets.get((okr_id, level))
        got = extract_number_tokens(normalize_target_hyphens(m.group(2)), include_bare_single=True) if exp else set()
        if not exp or not got:
            continue
        got_ops = extract_metric_ops(m.group(2))
        if got_ops != exp.ops:
            findings.append(f"METRIC_TARGET_SWAP: {okr_id} ({level}) operator expected {exp.ops}, got {got_ops}")
        for gv, gs, gu in sorted(got):
            if not any(gv == ev and gs == es and (not gu or not eu or gu == eu) for ev, es, eu in exp.tokens):
                findings.append(f"METRIC_TARGET_SWAP: {okr_id} ({level}) expected {sorted(exp.tokens)}, got {gv}{gs} {gu}".strip())
        missing_vals = sorted({ev for ev, _, _ in exp.tokens} - {gv for gv, _, _ in got})
        if missing_vals:
            findings.append(f"METRIC_TARGET_SWAP: {okr_id} ({level}) missing range/band value(s) {missing_vals}")
    return findings


def _strip_metric_names(blk: str, names: set[str]) -> str:
    out = blk
    for name in sorted(names, key=len, reverse=True):
        parts = [re.escape(p) for p in name.split()]
        if parts:
            out = re.sub(r"\s+".join(parts), " ", out, flags=re.I)
    return out


def _check_inline_metrics(spec: CanonicalSpec, view: ParsedView) -> list[str]:
    findings: list[str] = []
    for okr_id, allowed in spec.okr_by_id.items():
        pat = re.compile(rf"\b{re.escape(okr_id)}\b")
        bound_set = set(view.spec_blocks.get(okr_id, []))
        raw_blocks = list(view.spec_blocks.get(okr_id, [])) + [ln for ln in view.lines if pat.search(ln)]
        names = spec.okr_names.get(okr_id, set())
        allowed_units = {u for _, _, u in allowed if u}
        for blk in dict.fromkeys(raw_blocks):
            clean_blk = _strip_metric_names(blk, names)
            findings.extend(_check_level_patterns(okr_id, clean_blk, spec))
            filtered = filter_prose_compounds(strip_copyright_footers(clean_blk))
            t_units = None if blk in bound_set else allowed_units
            blk_nums = {t for t in extract_number_tokens(filtered, target_units=t_units) if t[2] not in {"date", "ver"}}
            for gv, gs, gu in sorted(blk_nums):
                matched = any(gv == ev and gs == es and (not gu or not eu or gu == eu) for ev, es, eu in allowed)
                if not matched:
                    findings.append(
                        f"METRIC_TARGET_SWAP: {okr_id} figure {gv}{gs} {gu}".strip()
                        + f" does not match canonical bands {sorted(allowed)}"
                    )
    return findings


def _best_line_match(stems: set[str], lines: list[str]) -> tuple[str, float]:
    return max(((ln, stem_overlap(stems, significant_stems(ln))) for ln in lines), key=lambda x: x[1], default=("", 0.0))


def _check_ask_owner_and_deadline(ask: AskRecord, joined: str, cand_keys: set[str]) -> str | None:
    m_owner = _ASK_OWNER_SEG_RE.search(joined)
    if m_owner and ask.owner_tokens:
        if key_tokens(m_owner.group(1)) != ask.owner_tokens:
            return f"CHANGED_ASK: {ask.ask_id} owner '{m_owner.group(1).strip()}' altered from Layer 1 '{ask.owner}'"
    elif ask.owner_tokens and stem_overlap(ask.owner_tokens, cand_keys) < 1.0:
        return f"CHANGED_ASK: {ask.ask_id} owner '{ask.owner}' altered from Layer 1"
    if ask.by:
        by_pat = re.escape(ask.by)
        if _ASK_BAD_DEADLINE_RE.search(joined) or re.search(
            rf"\b(?:after|from|starting|beginning|no\s+earlier\s+than)\s*:?\s*{by_pat}\b", joined, re.I
        ):
            return f"CHANGED_ASK: {ask.ask_id} deadline preposition altered from 'by: {ask.by}'"
        if ask.by_tokens and stem_overlap(ask.by_tokens, cand_keys) < 1.0:
            return f"CHANGED_ASK: {ask.ask_id} deadline/timing '{ask.by}' altered from Layer 1"
    return None


def _validate_ask_fields(ask: AskRecord, joined: str) -> str | None:
    got_nums = extract_number_tokens(joined, include_bare_single=True)
    missing = [n for n in ask.numbers if not _is_grounded(n, got_nums)]
    extra = [n for n in got_nums if not _is_grounded(n, ask.numbers)]
    if missing or extra:
        return f"CHANGED_ASK: {ask.ask_id} figures altered (missing={missing}, extra={extra})"
    dec_seg = re.split(r"\bowner\s*:", joined, maxsplit=1, flags=re.I)[0]
    if bool(_ASK_NEG_RE.search(dec_seg)) != bool(_ASK_NEG_RE.search(ask.text)):
        return f"CHANGED_ASK: {ask.ask_id} decision polarity inverted from Layer 1"
    cand_stems = significant_stems(joined)
    cand_keys = key_tokens(joined)
    if ask.decision_verb and stem_overlap({ask.decision_verb}, cand_stems) < 1.0:
        return f"CHANGED_ASK: {ask.ask_id} decision action '{ask.decision_verb}' altered from Layer 1"
    if ask.decision_stems and stem_overlap(ask.decision_stems, cand_stems) < 0.80:
        return f"CHANGED_ASK: {ask.ask_id} decision wording drifted from Layer 1"
    owner_err = _check_ask_owner_and_deadline(ask, joined, cand_keys)
    if owner_err:
        return owner_err
    if stem_overlap(ask.stems, cand_stems) < 0.45:
        return f"CHANGED_ASK: {ask.ask_id} decision/owner wording drifted from Layer 1"
    return None


def _check_asks(spec: CanonicalSpec, view: ParsedView) -> list[str]:
    findings: list[str] = []
    for ask in spec.asks:
        id_re = re.compile(rf"\b{re.escape(ask.ask_id)}\b")
        if not id_re.search(view.visible_text):
            findings.append(f"MISSING_ASK: confirmed {ask.ask_id} not found in visible view")
            continue
        blocks = [b for b in view.spec_blocks.get(ask.ask_id, []) if id_re.search(b)] or [
            ln for ln in view.visible_lines if id_re.search(ln)
        ]
        err = _validate_ask_fields(ask, " ".join(blocks))
        if err:
            findings.append(err)
    return findings


def _oq_status_text(block: str, oq_text: str) -> str:
    q_parts = [re.escape(p) for p in oq_text.rstrip("?").split()]
    if q_parts:
        q_pat = re.compile(r"\s+".join(q_parts) + r"\??", re.I)
        if q_pat.search(block):
            return q_pat.sub(" ", block).strip()
    if "?" in block:
        head, tail = block.rsplit("?", 1)
        prefix = head.split(":", 1)[0] if ":" in head else ""
        return f"{prefix} {tail}".strip()
    return block


def _oq_has_blocking_status(texts: list[str], oq_text: str, doc_stem: str) -> bool:
    return any(
        OQ_STATUS_RE.search(_oq_status_text(t, oq_text))
        and not view_oq_is_downgraded(_oq_status_text(t, oq_text), OQ_CLOSED_RE, doc_stem)
        for t in texts
    )


def _block_matches_other_oq(block: str, b_stems: set[str], other_oqs: list[tuple[str, set[str]]]) -> bool:
    for other_text, other_stems in other_oqs:
        m_closed = re.match(r"^closed\s+by\s+(L\d+)$", other_text, re.I)
        if m_closed:
            if re.search(rf"\bclosed\s+by\s+{re.escape(m_closed.group(1))}\b", block, re.I):
                return True
        elif other_stems and stem_overlap(other_stems, b_stems) >= 0.45:
            return True
    return False


def _check_single_oq(
    oq_id: str,
    oq_text: str,
    oq_stems: set[str],
    view: ParsedView,
    sentences: list[str],
    doc_stem: str = "",
    other_oqs: list[tuple[str, set[str]]] | None = None,
) -> str | None:
    id_re = re.compile(rf"\b{re.escape(oq_id)}\b", re.I)
    bound_blocks = view.spec_blocks.get(oq_id) or view.spec_blocks.get(oq_id.upper())
    blocks = bound_blocks or [ln for ln in view.lines if id_re.search(ln)]
    if blocks:
        topic_blocks = [b for b in blocks if stem_overlap(oq_stems, significant_stems(b)) >= 0.45]
        check_blocks = topic_blocks or blocks
        downgrade_blocks = [
            b for b in blocks
            if stem_overlap(oq_stems, (bs := significant_stems(b))) >= 0.45
            or not _block_matches_other_oq(b, bs, other_oqs or [])
        ]
        if any(view_oq_is_downgraded(_oq_status_text(b, oq_text), OQ_CLOSED_RE, doc_stem) for b in downgrade_blocks):
            return f"DROPPED_BLOCKING_OQ: {oq_id} ('{oq_text}') marked closed/non-blocking"
        id_sents = [s for b in check_blocks for s in split_sentences(b) if id_re.search(s)]
        topic_sents = [s for s in id_sents if stem_overlap(oq_stems, significant_stems(s)) >= 0.45]
        if not topic_sents:
            return f"DROPPED_BLOCKING_OQ: {oq_id} ('{oq_text}') mentioned without core question topic"
        has_status = _oq_has_blocking_status(topic_sents, oq_text, doc_stem)
        if not has_status and bound_blocks:
            has_status = _oq_has_blocking_status(topic_blocks or bound_blocks, oq_text, doc_stem)
        if not has_status:
            return f"DROPPED_BLOCKING_OQ: {oq_id} ('{oq_text}') lost blocking status"
        return None
    best, score = _best_line_match(oq_stems, sentences)
    best_status = _oq_status_text(best, oq_text)
    if score < 0.45 or not OQ_STATUS_RE.search(best_status) or view_oq_is_downgraded(best_status, OQ_CLOSED_RE, doc_stem):
        return f"DROPPED_BLOCKING_OQ: {oq_id} ('{oq_text}') missing from view"
    return None


def _check_boundaries_and_oqs(spec: CanonicalSpec, view: ParsedView) -> list[str]:
    findings: list[str] = []
    sentences = [s for ln in view.lines for s in split_sentences(ln)]
    clauses = [c for ln in view.lines for c in split_clauses(ln)]
    for ng in spec.non_goals:
        sent, score = _best_line_match(ng.stems, clauses)
        if score < 0.40:
            findings.append(f"DROPPED_NON_GOAL: '{ng.text}' missing from view")
        elif not non_goal_is_negated(sent, has_negation):
            findings.append(f"POLARITY_FLIP: non-goal '{ng.text}' lost negation in '{sent}'")
    for oq_key, (oq_text, oq_stems) in spec.blocking_oqs.items():
        _, oq_id = oq_key
        oid_up = oq_id.upper()
        other_oqs = [
            val for k, val in spec.blocking_oqs.items() if k != oq_key and k[1].upper() == oid_up
        ] + [
            val for k, val in spec.non_blocking_oqs.items() if k != oq_key and k[1].upper() == oid_up
        ]
        err = _check_single_oq(
            oq_id, oq_text, oq_stems, view, sentences, spec.oq_doc_stems.get(oq_key, ""), other_oqs=other_oqs
        )
        if err:
            findings.append(err)
    return findings


def _check_invariants(spec: CanonicalSpec, view: ParsedView) -> list[str]:
    findings: list[str] = []
    all_clauses = [c for ln in view.lines for c in split_clauses(ln)]
    for inv in spec.invariants:
        blocks = view.spec_blocks.get(inv.item_id) or [
            ln for ln in view.lines if re.search(rf"\b{re.escape(inv.item_id)}\b", ln)
        ]
        if blocks:
            cand_clauses = [c for blk in blocks for c in split_clauses(blk)]
            matched, _ = _best_line_match(inv.stems, cand_clauses)
        else:
            cand, score = _best_line_match(inv.stems, all_clauses)
            matched = cand if score >= 0.45 else ""
        if not matched:
            continue
        if inv.polarity == "NEG" and not has_negation(matched):
            findings.append(f"POLARITY_FLIP: {inv.item_id} dropped negation in '{matched}'")
        elif inv.polarity == "POS_MUST" and NEG_RE.search(matched):
            findings.append(f"POLARITY_FLIP: {inv.item_id} inverted mandatory rule to negative in '{matched}'")
    return findings


def _check_placeholders(spec: CanonicalSpec, view: ParsedView) -> list[str]:
    found = PLACEHOLDER_RE.findall(view.text)
    if not found:
        return []
    if view.metric_cells:
        permitted_tbd = sum(
            1
            for sid, lvl, _, txt in view.metric_cells
            if (sid, lvl) in spec.okr_tbd_cells and re.fullmatch(r"TBD", txt.strip(), re.I)
        )
    else:
        tbd_by_id: dict[str, int] = {}
        for okr_id, _ in spec.okr_tbd_cells:
            tbd_by_id[okr_id] = tbd_by_id.get(okr_id, 0) + 1
        permitted_tbd = sum(
            min(max_cnt, len(re.findall(r"\bTBD\b", ln, re.I)))
            for ln in view.lines
            for okr_id, max_cnt in tbd_by_id.items()
            if re.search(rf"\b{re.escape(okr_id)}\b", ln)
        )
    tbd_total = sum(1 for p in found if p.upper() == "TBD")
    flagged = {p for p in found if p.upper() != "TBD"}
    if tbd_total > permitted_tbd:
        flagged.add(next(p for p in found if p.upper() == "TBD"))
    return [f"PLACEHOLDER: leftover '{p}' in rendered view" for p in sorted(flagged)]


def check_fidelity(spec_path: Path, docs_dir: Path | None, view_path: Path, layer: int, fmt: str) -> list[str]:
    spec = load_canonical_spec(spec_path, docs_dir, view_path=view_path)
    raw_view, html_waiver_errs = load_view(view_path, fmt, log_waivers=spec.log_waivers)
    view, line_waiver_errs = apply_waivers(spec.log_waivers, raw_view, significant_stems)
    waiver_errs = html_waiver_errs + line_waiver_errs
    return (
        waiver_errs
        + _check_numbers(spec, view)
        + _check_component_versions(spec, view)
        + _check_bound_metric_cells(spec, view)
        + _check_inline_metrics(spec, view)
        + _check_asks(spec, view)
        + _check_boundaries_and_oqs(spec, view)
        + _check_invariants(spec, view)
        + _check_placeholders(spec, view)
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Cross-layer fidelity gate for spec-builder views (contract.md §11)")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--docs", required=True)
    ap.add_argument("--view", required=True)
    ap.add_argument("--layer", required=True, type=int, choices=(2, 3, 4))
    ap.add_argument("--format", required=True, choices=("html", "text", "pptx", "pdf-text"))
    args = ap.parse_args(argv)
    spec_path, docs_dir, view_path = Path(args.spec), Path(args.docs), Path(args.view)
    if not spec_path.is_file() or not view_path.is_file() or not docs_dir.is_dir():
        print("ERROR: --spec/--view file or --docs directory not found", file=sys.stderr)
        return 2
    findings = check_fidelity(spec_path, docs_dir, view_path, args.layer, args.format)
    if findings:
        print("\n".join(findings))
    print(f"check_view_fidelity: {len(findings)} finding(s) on layer {args.layer} ({args.format}) {view_path.name}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
