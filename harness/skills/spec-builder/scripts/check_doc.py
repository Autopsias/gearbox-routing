#!/usr/bin/env python3
"""Structural check of a spec-builder document, template, log and mode table.

One parse step (check_doc_parse.py) reads a file once and yields typed lines (contract sections 2 to 4).
Each rule is one function that reads parsed lines only; no rule re-scans raw text.
It never judges language.

  check_doc.py DOC [--template T] [--log LOG] [--log-base OLDLOG]
  check_doc.py [DOC] --transcript T [--log LOG] [--log-base OLDLOG]   (contract 9, plus I7 and the log quotes)
  check_doc.py --template-lint TEMPLATE
  check_doc.py --all [--root SKILLDIR]
  check_doc.py --trace SPEC LOG   (each requirement id of SPEC.md with the log entry it cites; fails when one has none)

Exit 0 only when every rule holds. A failure prints "FAIL <rule>: <detail>".
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from check_doc_rules2 import check_transcript, trace
from check_doc_parse import (FREE_HEADS, NO_STATEMENT, Log, find_log, frontmatter, frontmatter_errors, git_base,
                             heads2, markers, parse, parse_log, sources_rows, statements,
                             fm_str, visible)
from check_doc_v2 import (COMPILER_SENTINEL, ID_STRIP_V2, OQ_ASKS_V2, OQ_CLOSED_V2, OQ_LINE_V2, VALID_PATHS,
                          _ver_tuple, check_compiler_mode, check_template_stem, mermaid_filled_sections,
                          resolve_template, rule_forbid_id_prefixes)
from _check_doc_plan_a import (canonical_template_id, check_final_open_questions, rule_length_advisory,
                               suggest_template)

SKILL = Path(__file__).resolve().parent.parent
FM_KEYS = ["template", "template_version", "title", "status", "path", "created", "updated", "log"]
TPL_KEYS = ["template", "version", "purpose", "not_for", "stance", "inputs", "order", "length", "done_when"]
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ID_STRIP = ID_STRIP_V2  # contract I3, explicit prefix allowlist
OQ_LINE = OQ_LINE_V2  # loose on spacing, so an odd one is still read
OQ_ASKS = OQ_ASKS_V2  # an open question asks, or is closed
BLOCKING = re.compile(r"—\s*blocking$")
CLAIM_LIKE = re.compile(r"^[-*+]\s*C\d+\s*:")
CLAIM = re.compile(r"^- C\d+: (.+) — (verified|unverified|disputed)$")
TPL_COMMENT = re.compile(r"^\s*<!--\s*(stance|done when|optional):")
TPL_NOTE = re.compile(r"^\s*(stance|done when|optional):")  # the text of a template comment


# ---------------------------------------------------------------- the document under check

@dataclass
class Doc:
    fm: dict
    lines: list
    theads: list  # the template's "##" ids in reading order
    torder: list  # the template's order ids, "?" kept
    log: Log
    base: str | None  # older log text from --log-base
    notes: list
    tfm: dict | None = None  # template frontmatter (for I12 length advisory)

    @property
    def headless(self):
        return fm_str(self.fm, "path") == "headless"


# ---------------------------------------------------------------- document rules, one per function

def rule_frontmatter(d):
    fm, errs = d.fm, []
    errs += [f"S-frontmatter: key {k} missing" for k in FM_KEYS if k not in fm]
    if fm_str(fm, "status") not in ("draft", "final"):
        errs.append("S-frontmatter: status must be draft or final")
    if fm_str(fm, "path") not in VALID_PATHS:
        errs.append("S-frontmatter: path must be freeform, coaching, fast or headless")
    errs += [f"S-frontmatter: {k} is not YYYY-MM-DD" for k in ("created", "updated") if k in fm and not DATE.match(fm_str(fm, k))]
    return errs


def rule_template_match(d, tfm):
    errs = []
    doc_tpl = fm_str(d.fm, "template")
    tpl_id = fm_str(tfm, "template")
    if canonical_template_id(doc_tpl) != canonical_template_id(tpl_id):
        errs.append(f"S-frontmatter: template {doc_tpl!r} is not {tpl_id!r}")
    if fm_str(d.fm, "template_version") != fm_str(tfm, "version"):
        errs.append(f"S-frontmatter: template_version {fm_str(d.fm, 'template_version')!r} is not the template version {fm_str(tfm, 'version')!r}")
    return errs


def rule_title(d):
    first = next((ln for ln in d.lines if ln.kind not in ("blank", "comment")), None)
    if not first or first.kind != "heading" or first.level != 1:
        return ["S-section: body does not start with a '# <title>' line"]
    return []


def rule_sections(d):
    heads = heads2(d.lines)
    ids = [h.section for h in heads]
    errs = [f"S-section: section {r!r} is missing (an optional one keeps its heading)"
            for r in (o.rstrip("?") for o in d.torder) if r not in ids]
    errs += [f"S-section: section {h!r} appears more than once" for h in sorted({h for h in ids if ids.count(h) > 1})]
    errs += [f"S-section: line {h.n}: section {h.section!r} is not in the template"
             for h in heads if h.section not in set(d.theads) | NO_STATEMENT]
    pos = [d.theads.index(h) for h in ids if h in d.theads]
    if pos != sorted(pos):
        errs.append("S-section: sections are not in template order")
    return errs


def rule_filled(d):
    """Each section holds content, a non-empty mermaid diagram, or one [OPEN] line."""
    filled = {ln.section for ln in d.lines if ln.kind in ("text", "list", "table_row")} | mermaid_filled_sections(d.lines)
    return [f"S-section: line {h.n}: section {h.section!r} is empty (content or one [OPEN] line)"
            for h in heads2(d.lines) if h.section not in FREE_HEADS and h.section not in filled]


def rule_no_template_comments(d):
    """No template comment anywhere, also one that follows text on its line."""
    if any(TPL_NOTE.match(c) for ln in d.lines for c in ln.comments):
        return ["S-section: template comments left in the document"]
    return []


def rule_markers(d):
    errs = []
    for ln in statements(d.lines):
        L, S, A = markers(ln.text)
        if not (L or S or A or OQ_ASKS.match(ln.text)):
            errs.append(f"I1/I2: line {ln.n}: statement carries no [L<n>], [S<n>] or [ASSUMPTION]")
    return errs


def rule_open_once(d):
    """A section holds one [OPEN] line at most (contract 2)."""
    seen, errs = set(), []
    for ln in d.lines:
        if ln.kind == "text" and ln.text == "[OPEN]":
            if ln.section in seen:
                errs.append(f"S-section: line {ln.n}: section {ln.section!r} holds more than one [OPEN] line")
            seen.add(ln.section)
    return errs


def rule_headless_log_markers(d):
    """A headless document writes no [L<n>] on any line a reader sees (contract 4.2)."""
    if not d.headless:
        return []
    return [f"I1: line {ln.n}: headless document holds a log marker" for ln in visible(d.lines) if markers(ln.text)[0]]


def rule_log_citations(d):
    """Each L<n> on a line a reader sees is in the log, is not superseded, and is not an idea the skill had."""
    if d.headless:
        return []
    errs = []
    for ln in visible(d.lines):
        L = markers(ln.text)[0]
        for x in sorted(L):
            if x not in d.log.ids:
                errs.append(f"I1: line {ln.n}: L{x} is not in the log")
            elif x in d.log.superseded:
                errs.append(f"I1: line {ln.n}: L{x} is superseded by L{d.log.superseded[x]}; cite the newest")
        if L and L <= d.log.skill_ideas:
            errs.append(f"I1: line {ln.n}: cites only ideas by the skill; the owner's accept entry is the statement")
    return errs


def rule_figures(d):
    errs = []
    for ln in statements(d.lines):
        L, S, A = markers(ln.text)
        if A and not L and not S and re.search(r"\d", ID_STRIP.sub("", ln.text.replace("[ASSUMPTION]", ""))):
            errs.append(f"I3: line {ln.n}: an [ASSUMPTION]-only line holds a digit")
    return errs


def rule_source_rows(d):
    """Each [S<n>] on a line a reader sees has a Sources row that names the source and its location."""
    rows, errs = sources_rows(d.lines), []
    for ln in visible(d.lines):
        for s in markers(ln.text)[1]:
            row = rows.get(f"S{s}")
            if row is None:
                errs.append(f"I4: line {ln.n}: S{s} has no row in Sources")
            elif not (row.get("source") and row.get("location")):
                errs.append(f"I4: line {ln.n}: the Sources row of S{s} names no source or no location")
    return errs


def rule_claims(d):
    rows, errs = sources_rows(d.lines), []
    for ln in statements(d.lines):
        if not CLAIM_LIKE.match(ln.text):
            continue
        m = CLAIM.match(ln.text)
        S = markers(ln.text)[1]
        if not m:
            errs.append(f"I4: line {ln.n}: claim line is not '- C<n>: <sentence> [S<m>] — verified|unverified|disputed'")
        elif m.group(2) == "disputed" and not S:
            errs.append(f"I4: line {ln.n}: disputed claim cites no [S<m>]")
        elif m.group(2) == "verified" and not any(
                rows.get(f"S{s}", {}).get("location") and DATE.match(rows[f"S{s}"].get("date", "")) for s in S):
            errs.append(f"I4: line {ln.n}: verified claim cites no S<n> whose Sources row has a location and a date")
    return errs


def rule_closed_questions(d):
    """'- OQ<n>: closed by L<m>' (or E0X-OQ-N) names an entry of the log; a headless document has no log to name."""
    errs = []
    for ln in d.lines:
        m = OQ_CLOSED_V2.match(ln.text) if ln.kind == "list" else None
        if m and d.headless:
            errs.append(f"I1: line {ln.n}: headless document closes a question by a log entry")
        elif m and int(m.group(1)) not in d.log.ids:
            errs.append(f"I1: line {ln.n}: closed by L{m.group(1)}, which is not in the log")
    return errs


def rule_final(d):
    if fm_str(d.fm, "status") != "final":
        return []
    errs = [f"I11: line {ln.n}: status final but an [OPEN] line is left"
            for ln in d.lines if ln.kind == "text" and ln.text == "[OPEN]"]
    errs += check_final_open_questions(d.lines, d.fm, OQ_LINE, OQ_CLOSED_V2, _ver_tuple)
    if d.headless:
        errs.append("I11: a headless document is never final (engine close step 3)")
    return errs


def rule_log(d):
    if d.headless:
        return []
    if d.log.text is None:
        return [f"I7: log file not found: {d.log.path or 'no log is declared, or the document is not under <E>/docs/spec/ (give --log)'}"]
    return list(d.log.errs)


def rule_log_prefix(d):
    if d.headless or d.log.text is None:
        return []
    b = d.base if d.base is not None else git_base(d.log.path)
    if b is None:
        d.notes.append("prefix check: skipped")
        return []
    if not d.log.text.startswith(b):
        return ["I7: the older log is not a prefix of the log (an entry was edited or removed)"]
    return []


DOC_RULES = [rule_frontmatter, rule_title, rule_sections, rule_filled, rule_no_template_comments,
             rule_markers, rule_open_once, rule_headless_log_markers, rule_log_citations, rule_figures, rule_source_rows, rule_claims,
             rule_closed_questions, rule_final, rule_log, rule_log_prefix, rule_length_advisory]


def load_template(path):
    tfm, tl = parse(Path(path).read_text())
    order = (tfm or {}).get("order", [])
    order = [order] if isinstance(order, str) and order else order
    return tfm, [h.section for h in heads2(tl)], (order or []), tl


def check_doc(doc, tpl, log, base, notes):
    text = Path(doc).read_text()
    fm, lines = parse(text)
    if fm is None:
        return ["S-frontmatter: no frontmatter block"]
    tfm, theads, torder, _ = load_template(tpl)
    d = Doc(fm, lines, theads, torder, parse_log(Path(log) if log else None), base, notes, tfm=tfm or {})
    errs = frontmatter_errors(text) + rule_template_match(d, tfm or {}) + rule_forbid_id_prefixes(lines, tfm)
    for rule in DOC_RULES:
        errs += rule(d)
    return errs


# ---------------------------------------------------------------- template rules

def trule_frontmatter(p, tfm, heads, order, tl):
    errs = [f"T-frontmatter: key {k} missing or empty" for k in TPL_KEYS if not tfm.get(k)]
    errs += check_template_stem(p, tfm)
    if not re.match(r"^\d+\.\d+$", fm_str(tfm, "version")):
        errs.append("T-frontmatter: version is not <major>.<minor>")
    return errs


def trule_order(p, tfm, heads, order, tl):
    """Order and headings name the same sections, each once. Reading order may differ (contract 2)."""
    oids = [o.rstrip("?") for o in order]
    errs = [f"T-order: id {o!r} appears more than once in order" for o in sorted({o for o in oids if oids.count(o) > 1})]
    errs += [f"T-order: heading {h!r} appears more than once" for h in sorted({h for h in heads if heads.count(h) > 1})]
    if set(oids) != set(heads) - FREE_HEADS:
        errs.append(f"T-order: order ids {oids} do not match the ## headings {heads} (Open questions and Sources excepted)")
    return errs


def trule_body(p, tfm, heads, order, tl):
    """'# {title}', then per "##" heading its comment lines and nothing else (contract 2)."""
    items = [ln for ln in tl if ln.kind != "blank"]
    if not items or items[0].raw.strip() != "# {title}":
        return ["T-body: body does not start with the line '# {title}'"]
    errs, want = [], None
    for ln in items[1:]:
        if ln.kind == "heading" and ln.level == 2:
            errs += _comment_errors(want)
            want = (ln, _want_comments(ln.section, order), [])
        elif ln.kind == "comment" and want:
            m = TPL_COMMENT.match(ln.raw)
            want[2].append(m.group(1) if m else "?")
        else:
            errs.append(f"T-body: line {ln.n}: text outside the section skeleton")
    return errs + _comment_errors(want)


def _want_comments(sid, order):
    if sid in FREE_HEADS:
        return None
    return ["stance", "done when"] + (["optional"] if sid + "?" in order else [])


def _comment_errors(want):
    if not want or want[1] is None or want[1] == want[2]:
        return []
    h, w, got = want
    return [f"T-body: line {h.n}: section {h.section!r} comment lines are {got}, want {w}"]


TPL_RULES = [trule_frontmatter, trule_order, trule_body]


def lint_template(path):
    p = Path(path)
    tfm, heads, order, tl = load_template(p)
    if tfm is None:
        return ["T-frontmatter: no frontmatter block"]
    return frontmatter_errors(p.read_text()) + [e for rule in TPL_RULES for e in rule(p, tfm, heads, order, tl)]


# ---------------------------------------------------------------- the mode table

def all_modes(root):
    """Every mode row of contract section 1 has its mode file, its fixture and its templates."""
    root = Path(root)
    _, lines = parse((root / "references" / "contract.md").read_text())
    rows = [ln.cells for ln in lines if ln.section == "1-the-mode-table" and ln.kind == "table_row"]
    errs = []
    for cells in rows:
        mode = re.fullmatch(r"\x60([a-z-]+)\x60", cells[0]) if cells else None
        if not mode or len(cells) < 2:
            errs.append(f"M-all: mode row {cells!r} does not name a mode and its templates")
            continue
        if cells[1].strip() == COMPILER_SENTINEL:
            errs += check_compiler_mode(root, mode.group(1), cells)
            continue
        tpls = re.findall(r"\x60([a-z-]+)\x60", cells[1])
        if not tpls:
            errs.append(f"M-all: mode {mode.group(1)}: the template cell {cells[1]!r} names no template")
        for rel in [f"references/mode-{mode.group(1)}.md", f"fixtures/{mode.group(1)}.md"] + [f"templates/{t}.md" for t in tpls]:
            if not (root / rel).exists():
                errs.append(f"M-all: mode {mode.group(1)}: {rel} is missing")
    return errs or ([] if rows else ["M-all: no mode rows found in contract.md"])


# ---------------------------------------------------------------- command line

def _check_one(a):
    fm, _ = frontmatter(Path(a.doc).read_text())
    tid = a.template or fm_str(fm, "template")
    if not tid:
        log = a.log or find_log(a.doc, fm_str(fm, "log"))
        if Path(a.doc).name == "SPEC.md" and log:  # SPEC.md has no template: its check is the trace
            notes, errs = trace(a.doc, log)
            return errs, notes
        return [f"S-template: {a.doc} names no template. Add `template: <id>` to its frontmatter or pass --template <id>. "
                "SPEC.md has no template: give its log with --log <log>"], []
    tpl = Path(tid) if tid.endswith(".md") else resolve_template(a.root, tid, fm_str(fm, "template_version"))
    if not tpl.is_file():
        hint = suggest_template(a.root, tid) if not tid.endswith(".md") else None
        suffix = f" (did you mean {hint!r}?)" if hint else ""
        return [f"S-template: template file {tpl} not found{suffix}"], []
    notes = []
    if not tid.endswith(".md"):
        canon = canonical_template_id(tid)
        if canon != tid:
            notes.append(f"template alias: {tid!r} -> {canon!r}")
    log = a.log or find_log(a.doc, fm_str(fm, "log"))
    base = Path(a.log_base).read_text() if a.log_base else None
    return check_doc(a.doc, tpl, log, base, notes), notes


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("doc", nargs="?")
    ap.add_argument("--template")
    ap.add_argument("--log")
    ap.add_argument("--log-base")
    ap.add_argument("--transcript")
    ap.add_argument("--template-lint", metavar="FILE")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--trace", nargs=2, metavar=("SPEC", "LOG"))
    ap.add_argument("--root", default=str(SKILL))
    a = ap.parse_args(argv)
    notes = []
    if a.template_lint:
        errs = lint_template(a.template_lint)
    elif a.all:
        errs = all_modes(a.root)
    elif a.trace:
        notes, errs = trace(*a.trace)
    elif a.transcript:
        fm, lines = parse(Path(a.doc).read_text()) if a.doc else (None, [])
        log = a.log or (find_log(a.doc, fm_str(fm, "log")) if a.doc else None)
        base = Path(a.log_base).read_text() if a.log_base else None
        errs = check_transcript(a.transcript, log, base, lines)
    elif a.doc:
        errs, notes = _check_one(a)
    else:
        ap.error("give a document, --template-lint FILE or --all")
    for n in notes:
        print(n)
    for e in errs:
        print("FAIL " + e)
    if not errs:
        print("OK")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
