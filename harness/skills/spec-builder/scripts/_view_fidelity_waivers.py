#!/usr/bin/env python3
"""Log supersession, waiver validation, and positional HTML/line waiver stripping (U33)."""
from __future__ import annotations

import html.parser
import re
from typing import Any, Callable, NamedTuple

_VOID_TAGS = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_BLOCK_NEWLINE_TAGS = frozenset(
    "p div li tr section article h1 h2 h3 h4 h5 h6 td th "
    "summary details header footer nav aside main dt dd caption figcaption blockquote pre title text".split()
)

WAIVE_MARKER_RE = re.compile(r"\[waive:\s*(L\d+)\]", re.I)
_LOG_HEAD_RE = re.compile(r"^##\s+(L\d+)\b(.*)$", re.I)
_LOG_FIELD_RE = re.compile(r"^(Q|P|A|Click|By|From|Supersedes)\s*:\s*(.*)$", re.I)
_CLICK_CARD_RE = re.compile(r"^answer\s+(q\d+)\s+accept\s+#\d+:", re.I)
_OWNER_WAIVER_KINDS = frozenset({"answer", "accept", "correct"})
_WAIVER_DENY_RE = re.compile(
    r"^\s*no\b|"
    r"\b(?:not\s+(?:yet\s+)?(?:approved|waived|allowed|permitted|granted|accepted|authori[sz]ed)|"
    r"(?:do\s+not|don't|cannot|can't|must\s+not|mustn't|never|will\s+not|won't)\s+"
    r"(?:waive|approve|allow|permit|round|omit|drop|skip|grant|accept|authori[sz]e)|"
    r"deny|denied|denying|reject(?:ed|ing|s)?|refuse[ds]?|decline[ds]?|"
    r"revok(?:e[ds]?|ing)|disallow(?:ed)?|disapprov(?:e[ds]?|ing)|unauthori[sz]ed|"
    r"no\s+waiver|without\s+waiver|withhold(?:ing|s)?|withheld|"
    r"pending\s+approval|approval\s+(?:is\s+)?pending|hold\s+off)\b",
    re.I,
)
_WAIVER_NEG_RE = re.compile(
    r"\b(?:not|never|no|nobody|none|neither|nor|cannot|\w+n't|"
    r"(?:do|does|did|wo|ca|should|would|could|must|is|are|have|has|had|was|were)nt|"
    r"unwilling|against|oppos(?:e[ds]?|ing)|disagre(?:e[ds]?|ing)|"
    r"defer(?:red|ring|s)?|postpon(?:e[ds]?|ing)|blocked|veto(?:ed|es|ing)?|nay|"
    r"object(?:s|ed|ing)?|refuse[sd]?|declin(?:e[sd]?|ing)|"
    r"reject(?:ed|s|ing)?|den(?:y|ied|ies|ying)|withhold(?:s|ing)?|withheld)\b",
    re.I,
)
_WAIVER_COND_RE = re.compile(
    r"\b(?:only\s+(?:if|after|when|once|with)|pending|subject\s+to|contingent\s+on|"
    r"unless|until|wait(?:ing)?\s+(?:for|until))\b",
    re.I,
)
_WAIVER_BARE_DENY_RE = re.compile(
    r"^\s*(?:no|nope|nah|never|denied|rejected|refused|disapproved|"
    r"(?:absolutely|definitely|certainly)\s+not|not\s+(?:approved|waived))\b[.!]*\s*$",
    re.I,
)
_WAIVER_AFFIRM_RE = re.compile(
    r"^(?:(?:yes|ok(?:ay)?|agreed?|confirmed?|sure|fine)[,.:;\s-]+)?"
    r"(?:(?:i|we|owner|team|vp|cfo|cto|ceo|board|leadership|legal|security|ops)\s+"
    r"(?:(?:hereby|explicitly|formally|fully)\s+)?"
    r"(?:waiv(?:e[ds]?|ing)|approv(?:e[ds]?|ing)|allow(?:ed|s)?|permit(?:ted|s)?|"
    r"accept(?:ed|s)?|grant(?:ed|s)?|authori[sz](?:e[ds]?|ing))\b|"
    r"(?:waiv(?:e[ds]?|ing)|approv(?:e[ds]?|ing)|allow(?:ed|s)?|permit(?:ted|s)?|"
    r"accept(?:ed|s)?|grant(?:ed|s)?|authori[sz](?:e[ds]?|ing)|"
    r"waiver\s+(?:is\s+)?(?:approved|granted))\b|"
    r"(?:the\s+)?(?:waiver|rounding|omission|exception|it|this|that)\s+"
    r"(?:is|was|are)\s+(?:hereby\s+)?(?:approved|waived|allowed|permitted|granted|accepted|authori[sz]ed)\b)",
    re.I,
)
_WAIVER_RESTRICT_RE = re.compile(
    r"\b(?:keep|require[ds]?|requiring|retain(?:ed|ing|s)?|preserve[ds]?|leave|must\s+keep)\b"
    r"[^.;]*\b(?:exact|unchanged|unrounded|as[- ]is|intact)\b",
    re.I,
)
_WAIVER_APPROVE_RE = re.compile(
    r"\b(?:waiv(?:e[ds]?|ing|er)|approv(?:e[ds]?|ing|al)|allow(?:ed|ing|s)?|"
    r"permit(?:ted|ting|s)?|accept(?:ed|ing|s)?|grant(?:ed|ing|s)?|"
    r"authori[sz](?:e[ds]?|ing))\b",
    re.I,
)
_WAIVER_YES_RE = re.compile(r"\b(?:yes|ok(?:ay)?|agreed?|confirmed?)\b", re.I)
_WAIVER_TOPIC_RE = re.compile(r"\b(?:waiv(?:e[ds]?|ing|er)|round(?:ed|ing)?|omit|exception|allow|approve)\b", re.I)
_ENTITY_ID_RE = re.compile(
    r"\b(?:E\d+-(?:FR|OQ|UJ)-\d+|(?:E\d+-)?OQ-?\d+|(?:OKR|INV|UJ|ASK|DA|EM)-\d+|FR-\d+|NFR-?\d+|[RPDC]\d+)\b"
)
_WAIVER_GENERIC_STEMS = frozenset(
    "waiv waivd waiver approv allow permit accept grant authoriz authoris yes okay agre confirm "
    "view execut summar figur line item section text round keep exact".split()
)
_WAIVER_CLAUSE_SPLIT_RE = re.compile(
    r"(?<=[.!?])\s+|\s*;\s*|\n+|,\s*(?:but|however|while|whereas|although|though|except)\s+|"
    r"\s+\b(?:but|however|while|whereas|except)\b\s+|"
    r",?\s+\band\s+(?=(?:explicitly\s+)?(?:keep|require|retain|preserve|leave|must\s+keep|"
    r"do\s+not|don't|cannot|can't|never|not\s+))",
    re.I,
)
_SPAN_CLAUSE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\s*;\s*|\n+|,\s+and\s+", re.I)


class LogEntry(NamedTuple):
    log_id: str
    kind: str
    fields: dict[str, str]
    active: bool
    superseded_by: str | None


def _scan_raw_log_entries(content: str) -> tuple[list[str], list[tuple[str, str, list[str], dict[str, str]]]]:
    preamble: list[str] = []
    raw_entries: list[tuple[str, str, list[str], dict[str, str]]] = []
    for line in content.splitlines():
        s = line.strip()
        m_hdr = _LOG_HEAD_RE.match(s)
        if m_hdr:
            parts = [p.strip() for p in m_hdr.group(2).split("·") if p.strip()]
            kind = parts[-1].lower() if len(parts) >= 4 else ""
            raw_entries.append((m_hdr.group(1).upper(), kind, [line], {}))
        elif raw_entries:
            raw_entries[-1][2].append(line)
            if (m_fld := _LOG_FIELD_RE.match(s)):
                raw_entries[-1][3][m_fld.group(1).lower()] = m_fld.group(2).strip()
        else:
            preamble.append(line)
    return preamble, raw_entries


def _compute_log_supersession(raw_entries: list[tuple[str, str, list[str], dict[str, str]]]) -> dict[str, str]:
    superseded_by: dict[str, str] = {}
    card_latest: dict[str, str] = {}
    entry_card: dict[str, str] = {}
    for lid, kind, _, fields in raw_entries:
        touched_cids: set[str] = set()
        for target in re.findall(r"\bL\d+\b", fields.get("supersedes", ""), re.I):
            t_id = target.upper()
            if t_id == lid or t_id in superseded_by:
                continue
            superseded_by[t_id] = lid
            if (cid := entry_card.get(t_id)) and card_latest.get(cid) == t_id:
                touched_cids.add(cid)
        if kind == "accept" and (cm := _CLICK_CARD_RE.match(fields.get("click", ""))):
            cid = cm.group(1).lower()
            prev = card_latest.get(cid)
            if prev and prev != lid:
                superseded_by[prev] = lid
            touched_cids.add(cid)
        for cid in touched_cids:
            card_latest[cid] = lid
            entry_card[lid] = cid
    return superseded_by


def parse_log_entries(content: str) -> tuple[dict[str, LogEntry], str]:
    """Parse log.md with canonical supersession (Supersedes: L<n> and #2 card re-acceptance)."""
    preamble, raw_entries = _scan_raw_log_entries(content)
    superseded_by = _compute_log_supersession(raw_entries)
    entries: dict[str, LogEntry] = {}
    active_lines = list(preamble)
    for lid, kind, lines, fields in raw_entries:
        sup = superseded_by.get(lid)
        entries[lid] = LogEntry(lid, kind, fields, sup is None, sup)
        if sup is None:
            active_lines.extend(lines)
    return entries, "\n".join(active_lines)


def _stems_overlap_any(a: set[str], b: set[str]) -> bool:
    for x in a:
        if x in b:
            return True
        if len(x) >= 5 and any(len(y) >= 5 and (y.startswith(x[:5]) or x.startswith(y[:5])) for y in b):
            return True
    return False


def _classify_waiver_clauses(decision_txt: str, kind: str, q_txt: str) -> tuple[list[str], list[str]]:
    norm_txt = decision_txt.replace("\u2019", "'").replace("\u2018", "'")
    clauses = [c.strip() for c in _WAIVER_CLAUSE_SPLIT_RE.split(norm_txt) if c.strip()]
    if any(_WAIVER_BARE_DENY_RE.match(c) for c in clauses):
        return [], clauses
    approved: list[str] = []
    denied: list[str] = []
    for c in clauses:
        if c.endswith("?"):
            continue
        if (
            _WAIVER_DENY_RE.search(c)
            or _WAIVER_RESTRICT_RE.search(c)
            or _WAIVER_NEG_RE.search(c)
            or _WAIVER_COND_RE.search(c)
        ):
            denied.append(c)
        elif (
            _WAIVER_AFFIRM_RE.match(c)
            or (kind == "accept" and _WAIVER_TOPIC_RE.search(c))
            or (_WAIVER_YES_RE.match(c) and _WAIVER_TOPIC_RE.search(q_txt))
        ):
            approved.append(c)
    return approved, denied


def _check_waiver_scope(
    waive_id: str,
    span_clean: str,
    scope_txt: str,
    denied_txt: str,
    significant_stems_fn: Callable[[str], set[str]],
) -> str | None:
    span_ids = set(_ENTITY_ID_RE.findall(span_clean))
    entry_ids = set(_ENTITY_ID_RE.findall(scope_txt))
    span_stems = significant_stems_fn(span_clean) - _WAIVER_GENERIC_STEMS
    entry_stems = significant_stems_fn(scope_txt) - _WAIVER_GENERIC_STEMS

    if denied_txt:
        denied_ids = set(_ENTITY_ID_RE.findall(denied_txt))
        denied_stems = significant_stems_fn(denied_txt) - _WAIVER_GENERIC_STEMS
        if (span_ids & denied_ids) or (denied_stems and _stems_overlap_any(span_stems, denied_stems)):
            return f"INVALID_WAIVER: {waive_id} explicitly excludes the waived item"
    if span_ids and entry_ids:
        if not span_ids.issubset(entry_ids):
            return f"INVALID_WAIVER: {waive_id} references {sorted(entry_ids)}, not {sorted(span_ids)}"
    elif not span_stems or not _stems_overlap_any(span_stems, entry_stems):
        return f"INVALID_WAIVER: {waive_id} does not reference the waived item or term"

    span_clauses = [c.strip() for c in _SPAN_CLAUSE_SPLIT_RE.split(span_clean) if c.strip()]
    if len(span_clauses) > 1:
        for cl in span_clauses:
            if not re.search(r"\d", cl) and not _ENTITY_ID_RE.search(cl):
                continue
            cl_ids = set(_ENTITY_ID_RE.findall(cl))
            cl_stems = significant_stems_fn(cl) - _WAIVER_GENERIC_STEMS
            id_ok = bool(cl_ids and entry_ids and cl_ids.issubset(entry_ids))
            stem_ok = bool(cl_stems and _stems_overlap_any(cl_stems, entry_stems))
            if not (id_ok or stem_ok):
                return f"INVALID_WAIVER: {waive_id} does not cover all claims in the waived span"
    return None


def validate_waiver(
    waive_id: str,
    span_text: str,
    log_entries: dict[str, LogEntry],
    significant_stems_fn: Callable[[str], set[str]],
) -> str | None:
    """Validate a [waive: L<n>] / data-waive-log='L<n>' citation; return error string or None."""
    entry = log_entries.get(waive_id)
    if entry is None:
        return f"INVALID_WAIVER: {waive_id} not found in docs/spec/log.md"
    if not entry.active:
        return f"INVALID_WAIVER: {waive_id} is superseded by {entry.superseded_by}"
    if entry.kind not in _OWNER_WAIVER_KINDS:
        return f"INVALID_WAIVER: {waive_id} has non-owner-decision kind '{entry.kind or 'unknown'}'"
    if entry.fields.get("by", "").strip().lower() == "skill":
        return f"INVALID_WAIVER: {waive_id} is authored By: skill"

    a_txt = entry.fields.get("a", "").strip().strip('"“”')
    p_txt = entry.fields.get("p", "").strip().strip('"“”')
    q_txt = entry.fields.get("q", "").strip()
    decision_txt = p_txt if (entry.kind == "accept" and a_txt.lower() == "[click]") else a_txt
    if not decision_txt:
        return f"INVALID_WAIVER: {waive_id} denies or does not approve the waiver"

    approved, denied = _classify_waiver_clauses(decision_txt, entry.kind, q_txt)
    if not approved:
        return f"INVALID_WAIVER: {waive_id} denies or does not approve the waiver"

    scope_txt = " ".join(approved)
    if not denied and not _ENTITY_ID_RE.search(scope_txt) and not (significant_stems_fn(scope_txt) - _WAIVER_GENERIC_STEMS):
        scope_txt = q_txt
    span_clean = WAIVE_MARKER_RE.sub(" ", span_text)
    return _check_waiver_scope(waive_id, span_clean, scope_txt, " ".join(denied), significant_stems_fn)


def _join_waived_chunks(chunks: list[tuple[tuple[int, ...], str]], valid_widxs: set[int]) -> str:
    out: list[str] = []
    skipped_prev = False
    for wids, chunk in chunks:
        if wids and any(w in valid_widxs for w in wids):
            if not skipped_prev:
                out.append(" ")
                skipped_prev = True
        else:
            out.append(chunk)
            skipped_prev = False
    return "".join(out)


class ViewHTMLParser(html.parser.HTMLParser):
    """Strip ONLY <style>, <script>, <svg> attributes, and data-structural='true'; track waived spans positionally."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.visible_chunks: list[tuple[tuple[int, ...], str]] = []
        self._completed_blocks: list[tuple[str, list[tuple[tuple[int, ...], str]]]] = []
        self._completed_levels: list[tuple[tuple[int, ...], str, str, str, list[str]]] = []
        self.waived_spans: list[tuple[int, str, str]] = []
        self._stack: list[tuple[str, bool, str | None, str | None, str | None, int | None, str]] = []
        self._block_bufs: list[tuple[str, list[tuple[tuple[int, ...], str]]]] = []
        self._level_bufs: list[tuple[tuple[int, ...], str, str, str, list[str]]] = []
        self._waive_bufs: list[tuple[int, str, list[str]]] = []
        self._waive_counter = 0
        # a data-structural / data-waive-log element closed by another tag or never closed: the gate
        # refuses the view rather than guess where the browser ends it (a338942595, 5f275d983b)
        self.errors: list[str] = []

    def _active(self, idx: int) -> str:
        return str(next((item[idx] for item in reversed(self._stack) if item[idx]), ""))

    def _active_wids(self) -> tuple[int, ...]:
        return tuple(widx for widx, _, _ in self._waive_bufs)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _VOID_TAGS:
            return
        am = {k.lower(): (v or "") for k, v in attrs}
        skip = t in {"style", "script"} or am.get("data-structural", "").lower() == "true"
        sid, unit, level = am.get("data-spec-id") or None, am.get("data-metric-unit") or None, am.get("data-metric-level") or None
        waive_wid = (am.get("data-waive-log") or "").strip().upper() or None
        waive_idx: int | None = None
        self.skip_depth += int(skip)
        if not self.skip_depth and waive_wid:
            waive_idx = self._waive_counter
            self._waive_counter += 1
            self._waive_bufs.append((waive_idx, waive_wid, []))
        guard = "data-structural" if am.get("data-structural", "").lower() == "true" else ("data-waive-log" if waive_wid else "")
        self._stack.append((t, skip, sid, unit, level, waive_idx, guard))
        if not self.skip_depth:
            if sid:
                self._block_bufs.append((sid, []))
            if level:
                self._level_bufs.append((self._active_wids(), sid or self._active(2), level.strip().lower(), unit or self._active(3), []))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _VOID_TAGS or all(item[0] != t for item in self._stack):
            return  # an end tag with no open match is ignored, as a browser does
        # pop back to the matching tag; a guarded element popped by another end tag refuses the view
        while (entry := self._stack.pop())[0] != t:
            self._refuse_unclosed(entry, f"closed by </{t}>")
            self._close(entry)
        self._close(entry)

    def close(self) -> None:
        super().close()
        while self._stack:
            entry = self._stack.pop()
            self._refuse_unclosed(entry, "still open at end of input")
            self._close(entry)

    def _refuse_unclosed(self, entry: tuple[str, bool, str | None, str | None, str | None, int | None, str], how: str) -> None:
        if entry[6]:
            self.errors.append(f"UNCLOSED_GUARDED_ELEMENT: <{entry[0]} {entry[6]}> {how}; add its end tag </{entry[0]}>")

    def _close(self, entry: tuple[str, bool, str | None, str | None, str | None, int | None, str]) -> None:
        t, skip, sid, _, level, waive_idx, _ = entry
        if skip and self.skip_depth > 0:
            self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if waive_idx is not None and self._waive_bufs:
            widx, wid, buf = self._waive_bufs.pop()
            self.waived_spans.append((widx, wid, "".join(buf).strip()))
        if level and self._level_bufs:
            self._completed_levels.append(self._level_bufs.pop())
        if sid and self._block_bufs:
            self._completed_blocks.append(self._block_bufs.pop())
        if t in _BLOCK_NEWLINE_TAGS:
            wids = self._active_wids()
            self.visible_chunks.append((wids, "\n"))
            for _, bchunks in self._block_bufs:
                bchunks.append((wids, " "))
            for _, _, buf in self._waive_bufs:
                buf.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        wids = self._active_wids()
        self.visible_chunks.append((wids, data))
        for _, bchunks in self._block_bufs:
            bchunks.append((wids, data))
        for _, _, _, _, buf in self._level_bufs:
            buf.append(data)
        for _, _, buf in self._waive_bufs:
            buf.append(data)

    def render(self, valid_widxs: set[int]) -> tuple[str, dict[str, list[str]], list[tuple[str, str, str, str]]]:
        """Render visible text, spec_blocks, and metric_cells skipping only validated waived spans."""
        visible_text = _join_waived_chunks(self.visible_chunks, valid_widxs)
        spec_blocks: dict[str, list[str]] = {}
        for sid, chunks in self._completed_blocks:
            rendered = _join_waived_chunks(chunks, valid_widxs).strip()
            if rendered:
                spec_blocks.setdefault(sid, []).append(rendered)
        metric_cells: list[tuple[str, str, str, str]] = []
        for wids, bsid, blev, bunit, buf in self._completed_levels:
            if not bsid or (wids and any(w in valid_widxs for w in wids)):
                continue
            metric_cells.append((bsid, blev, bunit, " ".join(buf).strip()))
        return visible_text, spec_blocks, metric_cells


def validate_html_waivers(
    waived_spans: list[tuple[int, str, str]],
    log_waivers: dict[str, LogEntry],
    normalize_fn: Callable[[str], str],
    significant_stems_fn: Callable[[str], set[str]],
) -> tuple[set[int], list[str]]:
    """Validate positional HTML data-waive-log spans; return (valid_indices, errors)."""
    valid: set[int] = set()
    errors: list[str] = []
    for widx, wid, raw_span in waived_spans:
        err = validate_waiver(wid, normalize_fn(raw_span), log_waivers, significant_stems_fn)
        if err:
            errors.append(err)
        elif raw_span:
            valid.add(widx)
    return valid, errors


def extract_line_waivers(lines: list[str]) -> list[tuple[str, str]]:
    return [(m.group(1).upper(), ln) for ln in lines for m in WAIVE_MARKER_RE.finditer(ln)]


def _filter_waived_lines(
    raw_text: str,
    log_waivers: dict[str, LogEntry],
    significant_stems_fn: Callable[[str], set[str]],
    seen_errs: set[tuple[str, str]],
    errors: list[str],
) -> str:
    kept: list[str] = []
    for ln in raw_text.splitlines():
        matches = list(WAIVE_MARKER_RE.finditer(ln))
        if not matches:
            kept.append(ln)
            continue
        line_valid = True
        for m in matches:
            wid = m.group(1).upper()
            err = validate_waiver(wid, ln, log_waivers, significant_stems_fn)
            if err:
                line_valid = False
                key = (wid, err)
                if key not in seen_errs:
                    seen_errs.add(key)
                    errors.append(err)
        if not line_valid:
            kept.append(ln)
    return "\n".join(kept)


def apply_waivers(
    log_waivers: dict[str, LogEntry], view: Any, significant_stems_fn: Callable[[str], set[str]]
) -> tuple[Any, list[str]]:
    """Validate and strip ONLY lines carrying valid [waive: L<n>] markers (never unwaived duplicates)."""
    if not view.waived_spans:
        return view, []
    errors: list[str] = []
    seen_errs: set[tuple[str, str]] = set()
    text = _filter_waived_lines(view.text, log_waivers, significant_stems_fn, seen_errs, errors)
    vis_text = (
        text
        if view.visible_text == view.text
        else _filter_waived_lines(view.visible_text, log_waivers, significant_stems_fn, seen_errs, errors)
    )
    spec_blocks: dict[str, list[str]] = {}
    for k, bs in view.spec_blocks.items():
        new_bs = [
            b_clean
            for b in bs
            if (b_clean := _filter_waived_lines(b, log_waivers, significant_stems_fn, seen_errs, errors).strip())
        ]
        if new_bs:
            spec_blocks[k] = new_bs
    return view._replace(
        text=text,
        lines=[ln.strip() for ln in text.splitlines() if ln.strip()],
        visible_text=vis_text,
        visible_lines=[ln.strip() for ln in vis_text.splitlines() if ln.strip()],
        spec_blocks=spec_blocks,
    ), errors
