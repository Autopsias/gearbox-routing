#!/usr/bin/env python3
"""Rule helpers for check_view_fidelity.py and check_view_fidelity_parse.py (U33 / U46)."""
from __future__ import annotations

import re
from typing import Callable

from _check_doc_plan_a import (
    extract_frontmatter_template,
    is_target_blocking_current,
    parse_oq_meta,
    resolve_doc_template,
)
from _view_fidelity_waivers import (
    WAIVE_MARKER_RE,
    LogEntry,
    ViewHTMLParser,
    apply_waivers,
    extract_line_waivers,
    parse_log_entries,
    validate_html_waivers,
    validate_waiver,
)

__all__ = [
    "COMPOUND_MOD_RE",
    "LogEntry",
    "WAIVE_MARKER_RE",
    "ViewHTMLParser",
    "apply_waivers",
    "extract_frontmatter_template",
    "extract_line_waivers",
    "filter_prose_compounds",
    "is_inline_target_position",
    "is_u46_blocking_target",
    "join_pdf_wrapped_lines",
    "non_goal_is_negated",
    "normalize_target_hyphens",
    "normalize_unit",
    "parse_blocking_oq_line",
    "parse_log_entries",
    "resolve_doc_template",
    "strip_copyright_footers",
    "validate_html_waivers",
    "validate_waiver",
    "view_oq_is_downgraded",
]

_PERCENT_POINTS_RE = re.compile(r"^(?:percent(?:age)?\s+points?|pp)\b", re.I)
_PERCENT_PHRASE_RE = re.compile(r"^(?:%(?:\s|$|\()|(?:percent|percentage|pct)(?:\s|$))", re.I)

COMPOUND_MOD_RE = re.compile(r"(?<![\w.])(?P<num>\d+(?:\.\d+)?)-(?P<word>[A-Za-z][A-Za-z0-9-]*)(?!\w)")
_TARGET_PRE_RE = re.compile(
    r"\b(?:today|passable|good|excellent|targets?|goals?|bands?|sla|thresholds?|limits?|caps?|"
    r"reaches?|hits?|under|over|below|above|at\s+least|at\s+most|within)\b.{0,24}$|"
    r"(?:<=|>=|[<>≤≥:=→])\s*(?:(?:the|a|an|at)\s+)?$",
    re.I,
)
_TARGET_POST_RE = re.compile(r"^\s+(?:target|targets|goal|goals|band|bands|sla|threshold|limit|cap|floor|ceiling)\b", re.I)
_METRIC_UNITS = frozenset("% $ € £ minutes hours seconds ms days weeks months years pp bps mw gw kwh mwh gwh kt mt km ha x".split())
_QUANTITY_COMPOUND_WORDS = frozenset(
    "percent pct usd eur gbp dollar dollars euro euros pound pounds "
    "min mins minute minutes hr hrs hour hours h sec secs second seconds s ms "
    "day days week weeks month months year years doc docs seat seats fte ftes "
    "site sites region regions node nodes team teams user users error errors alert alerts "
    "count pp bps mw gw kwh mwh gwh kt mt km ha".split()
)
_PROSE_MODIFIER_WORDS = frozenset(
    "page pages slide slides line lines layer layers step steps phase phases "
    "tier tiers level levels part parts section sections chapter chapters "
    "pillar pillars stage stages wave waves way fold bit".split()
)
_COPYRIGHT_RE = re.compile(
    r"(?P<prefix>(?:©|\(c\)|copyright(?:\s*(?:©|\(c\)))?)\s*)"
    r"(?P<y1>(?:19|20)\d{2})"
    r"(?:(?P<dash>[-–])(?P<y2>(?:19|20)\d{2})(?!\d))?",
    re.I,
)
_COPYRIGHT_FOLLOW_WORD_RE = re.compile(r"^\s+([A-Za-z%]+)")

_PDF_NEW_BLOCK_RE = re.compile(
    r"^(?:[-*•·]\s+|\d+[.)]\s+|#{1,6}\s+|\||"
    r"(?:ASK|OKR|INV|UJ|DA|EM)-\d+\s*:|(?:E\d+-)?OQ-?\d+\s*:|"
    r"(?:E\d+-FR-\d+|FR-\d+|NFR-?\d+|[RPDC]\d+)\s*:|"
    r"(?:©|\(c\)|copyright\b))",
    re.I,
)
_PDF_NO_JOIN_PREV_RE = re.compile(r"^(?:#{1,6}\s+|\|)")
_PDF_CONT_START_RE = re.compile(r"^(?:[a-z(\[—–]|--)")
_PDF_KEEP_HYPHEN_RE = re.compile(
    r"(?:\bblocks\s*:\s*[A-Za-z0-9-]+-$|\b(?:gate|plan|phase|post|next|later|this|current|non|intent|business|research|prototype|agent)-$)",
    re.I,
)
_PDF_COMPLETE_BLOCKS_RE = re.compile(r"\bblocks\s*:\s*[^—;,()\[\].:|\n]+$", re.I)

_POS_SCOPE_INCLUDE_RE = re.compile(
    r"(?<!\bnot\s)(?<!\bnever\s)\b(?:(?:is|are|will\s+be|being|remains?)\s+"
    r"(?:(?!not\b|never\b|no\b|neither\b|nor\b|barely\b|hardly\b|scarcely\b|rarely\b)[a-z]+\s+){0,2}"
    r"(?:included|in\s+scope|supported|delivered|enabled|part\s+of\s+scope)"
    r"|(?:we\s+(?:will\s+)?(?:(?!not\b|never\b)[a-z]+\s+)?(?:include|support|deliver|ship))\b)",
    re.I,
)
_SUBJECT_NEG_START_RE = re.compile(
    r"^\s*(?:no\b|none\b|nothing\b(?!\s+(?:prevents?|blocks?|stops?))|never\b|neither\b|out\s+of\s+scope\b|non-?goals?\b|excluded\b)",
    re.I,
)
_TRAILING_UNRELATED_NEG_RE = re.compile(r"\b(?:with\s+(?:nothing|no|zero)\b[^.;]*|nothing\s+(?:prevents?|blocks?|stops?)\b)", re.I)
_TRAILING_CITE_RE = re.compile(r"(?:\s*(?:\[[A-Za-z]\d+\]|\([A-Za-z]\d+\)))*\s*$")
_OQ_LINE_RE = re.compile(r"^-\s+((?:E\d+-)?OQ-?\d+):\s*(.+)$", re.I)
_OQ_META_SPLIT_RE = re.compile(r"\s*(?:—\s*(?:owner|blocks)\s*:|\(\s*blocks\s*:|\bblocks\s*:)", re.I)


def normalize_unit(raw: str, unit_map: dict[str, str]) -> str:
    """Normalize unit strings, collapsing percent unit phrases to '%' (while keeping 'pp' distinct)."""
    s = raw.strip().lower()
    if s in unit_map:
        return unit_map[s]
    if _PERCENT_POINTS_RE.match(s):
        return "pp"
    if _PERCENT_PHRASE_RE.match(s):
        return "%"
    return s


def normalize_target_hyphens(text: str) -> str:
    """Turn target-bound hyphenated units like '45-minute' into '45 minute' for token extraction."""
    return COMPOUND_MOD_RE.sub(lambda m: f"{m.group('num')} {m.group('word')}", text)


def filter_prose_compounds(text: str) -> str:
    """Strip only allowlisted non-quantity prose modifiers (e.g. '100-page'); keep all other hyphenated numbers."""
    def _repl(m: re.Match[str]) -> str:
        word = m.group("word")
        if word.lower() in _PROSE_MODIFIER_WORDS:
            pre = text[max(0, m.start() - 36):m.start()]
            post = text[m.end():m.end() + 24]
            if not (_TARGET_PRE_RE.search(pre) or _TARGET_POST_RE.match(post)):
                return " "
        return f"{m.group('num')} {word}"

    return COMPOUND_MOD_RE.sub(_repl, text)


def is_inline_target_position(text: str, start: int, end: int, unit: str, allowed_units: set[str]) -> bool:
    """Return True when a number occurrence on an inline OKR line is bound to a target/unit/level."""
    if unit and (unit in allowed_units or unit in _METRIC_UNITS):
        return True
    pre = text[max(0, start - 36):start]
    post = text[end:end + 24]
    return bool(_TARGET_PRE_RE.search(pre) or _TARGET_POST_RE.match(post))


def strip_copyright_footers(text: str) -> str:
    """Remove copyright year markers (e.g. '©2026', 'Copyright 2024-2026') without consuming adjacent counts."""
    def _repl(m: re.Match[str]) -> str:
        y1, dash, y2 = m.group("y1"), m.group("dash"), m.group("y2")
        if not y2:
            return " "
        nxt = _COPYRIGHT_FOLLOW_WORD_RE.match(text[m.end():])
        nxt_word = nxt.group(1).lower() if nxt else ""
        if int(y2) < int(y1) or nxt_word in _QUANTITY_COMPOUND_WORDS or nxt_word in _METRIC_UNITS:
            return f" {dash}{y2}"
        return " "

    return _COPYRIGHT_RE.sub(_repl, text)


def join_pdf_wrapped_lines(raw: str) -> str:
    """Join hard-wrapped and hyphenated PDF-extracted lines while preserving paragraphs and structure."""
    norm = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n\n")
    out: list[str] = []
    for raw_ln in norm.split("\n"):
        cur = raw_ln.strip()
        if not cur:
            if out and out[-1] != "":
                out.append("")
            continue
        if not out or out[-1] == "":
            out.append(cur)
            continue
        prev = out[-1]
        if _PDF_NO_JOIN_PREV_RE.match(prev) or _PDF_NEW_BLOCK_RE.match(cur):
            out.append(cur)
            continue
        if re.search(r"[A-Za-z0-9]-$", prev):
            keep_hyphen = bool(_PDF_KEEP_HYPHEN_RE.search(prev)) or bool(re.match(r"^[0-9A-Z]", cur))
            if keep_hyphen or re.match(r"^[a-z]", cur):
                out[-1] = (prev + cur) if keep_hyphen else (prev[:-1] + cur)
                continue
        if _PDF_COMPLETE_BLOCKS_RE.search(prev) and re.match(r"^[A-Z]", cur):
            out.append(cur)
            continue
        if not prev.endswith((".", "!", "?")) or _PDF_CONT_START_RE.match(cur):
            out[-1] = f"{prev} {cur}"
        else:
            out.append(cur)
    return "\n".join(out)


def non_goal_is_negated(clause: str, has_negation_fn: Callable[[str], bool]) -> bool:
    """Return True when a non-goal clause genuinely negates the item rather than reversing scope."""
    if _POS_SCOPE_INCLUDE_RE.search(clause) and not _SUBJECT_NEG_START_RE.match(clause):
        return False
    return has_negation_fn(_TRAILING_UNRELATED_NEG_RE.sub(" ", clause))


def is_u46_blocking_target(target: str, doc_stem: str = "") -> bool:
    """Return True when a U46 blocks: target blocks the current doc (fail-closed per contract.md §4.3)."""
    head = re.split(r"[(\[,;—.:|]", target, maxsplit=1)[0]
    cleaned = _TRAILING_CITE_RE.sub("", head).strip().rstrip(".,;)]}").strip()
    return is_target_blocking_current(cleaned, doc_stem or None)


def parse_blocking_oq_line(line: str, doc_stem: str = "", template: str = "") -> tuple[str, str] | None:
    """Parse legacy '— blocking' or U46 'blocks: <target>' blocking OQ lines; return (oq_id, question) or None."""
    m = _OQ_LINE_RE.match(line.strip())
    if not m:
        return None
    oq_id, rest = m.group(1), _TRAILING_CITE_RE.sub("", m.group(2)).strip()
    if re.match(r"^closed\s+by\s+L\d+$", rest, re.I):
        return None
    meta = parse_oq_meta(rest)
    if meta["legacy_blocking"]:
        q = re.split(r"\s*—\s*blocking\b", rest, maxsplit=1, flags=re.I)[0].strip()
        return oq_id, q
    cur_tpl = resolve_doc_template(doc_stem, template)
    if meta["has_any_blocks"] and any(is_target_blocking_current(t, cur_tpl) for t in meta["blocks_targets"]):
        question = _OQ_META_SPLIT_RE.split(rest, maxsplit=1)[0].strip()
        return oq_id, question
    return None


def parse_non_blocking_oq_line(line: str) -> tuple[str, str] | None:
    """Return (oq_id, rest) for any OQ bullet line (used to track other-doc colliding OQs)."""
    m = _OQ_LINE_RE.match(line.strip())
    if not m:
        return None
    rest = _TRAILING_CITE_RE.sub("", m.group(2)).strip()
    if re.match(r"^closed\s+by\s+L\d+$", rest, re.I):
        return m.group(1), rest
    return m.group(1), _OQ_META_SPLIT_RE.split(rest, maxsplit=1)[0].strip()


def view_oq_is_downgraded(status_text: str, oq_closed_re: re.Pattern[str], doc_stem: str = "") -> bool:
    """Return True if view OQ status text marks it closed OR downgrades blocks: to a non-blocking target."""
    if oq_closed_re.search(status_text):
        return True
    probe = status_text if ("?" in status_text or "—" in status_text) else f"— {status_text}"
    meta = parse_oq_meta(probe)
    if meta["has_any_blocks"] and not any(is_u46_blocking_target(t, doc_stem) for t in meta["blocks_targets"]):
        return True
    return False
