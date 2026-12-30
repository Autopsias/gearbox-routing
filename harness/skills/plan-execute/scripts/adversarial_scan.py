"""Document-level Markdown scanner for `adversarial_parser.py` (RV-01).

Provides three uniform primitives across all adversarial-review formats:
  1. CommonMark-balanced fence scanning with numeric fence IDs (`0` = outside)
     and normalized info-string language tags.
  2. Lossless label-with-value parsing (`adversarial_vocab.parse_labeled_line`)
     preserving parenthetical qualifiers and sharing one halt-key/verdict vocabulary
     with `adversarial_parser_json.py`.
  3. One fence-scoped `_HaltTracker` requiring explicit empty tokens, matching bullet
     kinds, and top-level section-closer keys to close non-heading halt labels, plus
     structured key-value severity checks and allowlist-only verdict extraction.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from adversarial_parser_json import has_duplicate_rule_numbers, normalize_rule_header
from adversarial_vocab import (  # noqa: F401 — public re-exports
    ALLOWED_VERDICTS,
    CLEAN_VERDICTS,
    EMPTY_SECTION_TOKENS,
    HALT_KEY_EXACT as MD_HALT_FIELD_KEYS,
    HEADING_RE,
    MD_FMT_RE,
    TEMPLATE_PLACEHOLDERS,
    VERDICT_LABEL_KEYS,
    LabeledLine,
    is_empty_paren,
    is_empty_token,
    is_halt_key,
    norm_heading,
    norm_key,
    norm_verdict,
    parse_labeled_line,
    strip_md_fmt,
)

CLAUDE_FINDING_RE = re.compile(r"^\*\*\[(?P<sev>[^\]]+)\]\s*(?:--|—|–)\s*(?P<title>.+?)\*\*(?:\s*\((?P<meta>[^)]*)\))?\s*$")
CODEX_FINDING_RE = re.compile(r"^###\s+\[(?P<impact>[^\]]+)\]\s+(?P<title>.+?)\s*$")
BLOCKING_RULE_RE = re.compile(r"^(?:>+\s*)*(?:\*\*)?Blocking\s+rule(?:\*\*)?:\s*(.*?)\s*$", re.I)

_QUOTE_PREFIX_RE = re.compile(r"^(?:>+\s*)+")
_EQ_KV_RE = re.compile(r"^(?:[-*•]\s+)?([A-Za-z][A-Za-z0-9_.-]{0,40})\s*(?<!=)=(?!=)\s*(.+?)\s*$")
_BLOCKING_SEV_WORD_RE = re.compile(r"\b(?:critical|high|blocker|blocking|severe|p0|p1|sev[ _-]?0|sev[ _-]?1)\b", re.I)
_EXACT_BLOCKING_IMPACT_RE = re.compile(r"^(?:critical|high|blocker|blocking)$", re.I)
_TRUTHY_VAL_RE = re.compile(r"^(?:[\[(\"'`]*\s*)?(?:true|yes|1)\b", re.I)
_INLINE_SEV_KV_RE = re.compile(
    r"\b(?:severity|reported_severity|impact|priority|risk|risk_level|grade|sev)"
    r"\s*(?<!=)[:=](?!=)\s*[\"'`\[]*\s*(?:critical|high|blocker|blocking|severe|p0|p1|sev[ _-]?0|sev[ _-]?1)\b",
    re.I,
)
_INLINE_HALT_KV_RE = re.compile(
    r"\b(?:owner[ _-]?calls?|owner[ _-]?gated[a-z0-9 _-]{0,24}?|unresolved(?:[ _-][a-z0-9]+){0,3}"
    r"|conflicts?|disagreements?|blocking[ _-](?:findings?|issues?|items?))"
    r"\s*(?<!=)[:=](?!=)\s*(?!\s*(?:none\.?|null|false|\"\"|''|\[\s*\]|\{\s*\}|0)\s*(?:[,\]\}]|$))\S",
    re.I,
)
_INLINE_BLK_TAG_RE = re.compile(r"\[(?:critical|high|blocker|blocking)\]", re.I)
_SETEXT_RE = re.compile(r"^(?:={2,}|-{2,})$")
_INFO_SPLIT_RE = re.compile(r"[\s,;:{(\[]")
_META_HEADER_RE = re.compile(r"^\*\*(?:Target|Models|Artifacts|Depth|Date|Reviewer)\*\*\s*:", re.I)
_NUMBERED_COND_RE = re.compile(r"^\d+\.\s+")
_FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_SEV_WORDS = r"(?:CRITICAL|HIGH|MEDIUM|LOW|BLOCKER|BLOCKING|MATERIAL|MINOR)"
_BLOCKING_SEV_WORDS = r"(?:CRITICAL|HIGH|BLOCKER|BLOCKING)"
_LEAD_STRIP_RE = re.compile(r"^(?:>+\s*)*(?:#{1,6}\s+|(?:[-*•]|\d+[.)])\s+)?")


def _build_sev_patterns(words: str) -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    return (
        re.compile(rf"^(?:>+\s*)*#{{1,6}}\s+(?:\*\*|__|`)?\s*[\[(]?\s*{words}\b", re.I),
        re.compile(rf"^(?:>+\s*)*(?:(?:[-*•]|\d+[.)])\s+)?(?:\*\*|__)\s*[\[(]?\s*{words}\b", re.I),
        re.compile(
            rf"^(?:(?:\*\*|__|`)?\s*[\[(]\s*{words}\s*[\])]"
            rf"|(?:\*\*|__|`)?\s*{words}\s*(?:\*\*|__|`)?\s*(?:--|—|–|:|\s+-\s*|-\s+))",
            re.I,
        ),
    )


_HEADING_SEV_RE, _BOLD_SEV_RE, _SEV_LEAD_RE = _build_sev_patterns(_SEV_WORDS)
_BLK_HEAD_RE, _BLK_BOLD_RE, _BLK_LEAD_RE = _build_sev_patterns(_BLOCKING_SEV_WORDS)
_ACTION_REQUIRED_RE = re.compile(r"\baction\s+required\b", re.I)
_BARE_VERDICT_RE = re.compile(
    r"^(?:needs\s+attention|action\s+required|blocking\s+findings(?:\s+exist)?|approve|approved)$",
    re.I,
)

HALT_SECTIONS = frozenset({"owner calls", "conflicts"})
_SEV_FIELD_KEYS = frozenset({"severity", "impact", "reported_severity", "priority", "level", "risk", "risk_level", "grade", "sev"})
_BOOL_BLOCK_KEYS = frozenset({"blocking", "is_blocking", "blocks", "blocks_merge", "action_required"})
_FINDING_FIELD_KEYS = _SEV_FIELD_KEYS | frozenset({"location", "file", "files", "scope", "summary", "title"})
CLEAN_EXTRA_HALT_KEYS = frozenset({"actionable_findings", "evidence_backed_actionable_findings"})
_SECTION_CLOSER_KEYS = frozenset({
    "target", "models", "artifacts", "depth", "date", "reviewer", "blocking_rule", "provenance",
    "artifact", "artifact_identity", "artifact_fingerprint", "version", "version_or_date",
    "as_of", "as_of_date", "review_as_of_date", "evidence_handle", "reproducible_evidence_handle",
    "supported_decision", "supported_decision_and_scope", "findings", "actionable_findings",
    "evidence_backed_actionable_findings", "non_blocking_findings", "open_questions",
    "constraints", "constraints_to_preserve", "preserve", "preserve_constraints",
    "residual_risks", "residual_risks_or_unreviewed_areas", "next_action", "requested_next_action",
    "bounded_task", "checks", "e_checks", "run_integrity", "review_basis", "review_basis_and_assumptions",
    "research_performed", "research_performed_and_limitations",
}) | VERDICT_LABEL_KEYS


def _has_halt_payload(parsed: LabeledLine) -> bool:
    if parsed.paren and not is_empty_paren(parsed.paren):
        return True
    if parsed.key == "owner_call" and parsed.has_sep:
        return strip_md_fmt(parsed.inline_val).strip().lower() not in TEMPLATE_PLACEHOLDERS
    return bool(parsed.inline_val) and not is_empty_token(parsed.inline_val)


def _kv_from_line(stripped: str, parsed: LabeledLine, fence_id: int) -> tuple[str, str]:
    if parsed.has_sep and parsed.key:
        return parsed.key, parsed.inline_val
    if fence_id != 0 and (m := _EQ_KV_RE.match(stripped)):
        return norm_key(m.group(1)), m.group(2)
    return "", ""


def _is_blocking_kv_line(stripped: str, parsed: LabeledLine, *, fence_id: int, in_finding: bool) -> bool:
    key, val = _kv_from_line(stripped, parsed, fence_id)
    if key and not (key == "reported_severity" and fence_id == 0 and in_finding):
        if key in _SEV_FIELD_KEYS:
            if key == "impact" and fence_id == 0 and in_finding:
                return bool(_EXACT_BLOCKING_IMPACT_RE.match(strip_md_fmt(val).strip().strip("\"'`")))
            return (not val.strip() and (fence_id != 0 or not in_finding)) or bool(_BLOCKING_SEV_WORD_RE.search(val))
        if key in _BOOL_BLOCK_KEYS and _TRUTHY_VAL_RE.match(val):
            return True
    if fence_id != 0 and parsed.key != "blocking_rule":
        return bool(_INLINE_SEV_KV_RE.search(stripped) or _INLINE_HALT_KV_RE.search(stripped) or _INLINE_BLK_TAG_RE.search(stripped))
    return False


def _matches_sev(stripped: str, pats: tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]) -> bool:
    head_re, bold_re, lead_re = pats
    if not stripped or BLOCKING_RULE_RE.match(stripped):
        return False
    parsed = parse_labeled_line(stripped)
    if parsed.key in VERDICT_LABEL_KEYS or is_halt_key(parsed.key, allow_prefix=parsed.has_sep or parsed.heading_level is not None):
        return False
    if head_re.match(stripped) or bold_re.match(stripped):
        return True
    return bool(lead_re.match(_LEAD_STRIP_RE.sub("", stripped)))


def is_finding_like_line(stripped: str) -> bool:
    return _matches_sev(stripped, (_HEADING_SEV_RE, _BOLD_SEV_RE, _SEV_LEAD_RE))


def is_blocking_finding_like_line(stripped: str) -> bool:
    return _matches_sev(stripped, (_BLK_HEAD_RE, _BLK_BOLD_RE, _BLK_LEAD_RE))


def is_halt_field_line(stripped: str) -> bool:
    parsed = parse_labeled_line(stripped)
    return is_halt_key(parsed.key, allow_prefix=parsed.has_sep or parsed.heading_level is not None) and _has_halt_payload(parsed)


def is_halt_label_line(stripped: str) -> bool:
    parsed = parse_labeled_line(stripped)
    return is_halt_key(parsed.key, allow_prefix=parsed.has_sep or parsed.heading_level is not None)


def scan_fences(lines: list[str]) -> tuple[list[tuple[int, str, str]], list[tuple[str, str, int, int]], bool]:
    """CommonMark-balanced backtick/tilde fence scan -> (annotated_lines, blocks, unclosed)."""
    annotated: list[tuple[int, str, str]] = []
    blocks: list[tuple[str, str, int, int]] = []
    open_char, open_len, start, lang, buf = "", 0, -1, "", []
    next_id, cur_id = 1, 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if open_char:
            if stripped.startswith(open_char * open_len) and not stripped.strip(open_char):
                blocks.append((lang, "\n".join(buf).strip(), start, idx))
                open_char, open_len, start, cur_id = "", 0, -1, 0
            else:
                buf.append(line)
                annotated.append((cur_id, line, stripped))
            continue
        m = _FENCE_OPEN_RE.match(stripped)
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            open_char, open_len, start = m.group(1)[0], len(m.group(1)), idx
            info = m.group(2).strip().lower()
            lang, buf = (_INFO_SPLIT_RE.split(info, 1)[0] if info else ""), []
            cur_id, next_id = next_id, next_id + 1
        else:
            annotated.append((0, line, stripped))
    return annotated, blocks, bool(open_char)


def non_fenced_text(lines: list[str], blocks: list[tuple[str, str, int, int]]) -> str:
    skip = {i for _l, _b, s_idx, e_idx in blocks for i in range(s_idx, e_idx + 1)}
    return "\n".join("" if idx in skip else line for idx, line in enumerate(lines))


def _line_indent(line: str) -> int:
    rest = _QUOTE_PREFIX_RE.sub("", line.lstrip()) if line.lstrip().startswith(">") else line
    return len(rest) - len(rest.lstrip(" \t"))


@dataclass
class _HaltTracker:
    allow_finding_headings: bool
    extra_halt_keys: frozenset[str] = frozenset()
    reject_fenced_finding_fields: bool = False
    heading_level: int | None = None
    heading_fence: int = 0
    label_open: bool = False
    label_fence: int = 0
    label_indent: int = 0
    label_bullet: str = ""
    label_saw_empty: bool = False
    in_finding: bool = False
    prev_fence: int = 0

    @property
    def is_open(self) -> bool:
        return self.heading_level is not None or self.label_open

    def _is_halt(self, key: str, *, allow_prefix: bool) -> bool:
        return is_halt_key(key, allow_prefix=allow_prefix) or key in self.extra_halt_keys

    def _close_label(self) -> None:
        self.label_open, self.label_fence, self.label_saw_empty = False, 0, False

    def _can_advance_label(self, fence_id: int, line: str, parsed: LabeledLine) -> bool:
        return (
            self.label_saw_empty and fence_id == self.label_fence
            and _line_indent(line) <= self.label_indent and parsed.bullet_kind == self.label_bullet
        )

    def _sync_fence(self, fence_id: int) -> bool:
        if fence_id == self.prev_fence:
            return False
        if self.heading_level is not None and self.heading_fence != 0 and fence_id != self.heading_fence:
            self.heading_level, self.heading_fence = None, 0
        if self.label_open and self.label_fence != 0 and fence_id != self.label_fence:
            if not self.label_saw_empty:
                return True
            self._close_label()
        self.prev_fence = fence_id
        return False

    def finish(self) -> bool:
        return self.label_open and not self.label_saw_empty

    def _outer_active_for(self, fence_id: int) -> bool:
        return fence_id != 0 and (
            (self.heading_level is not None and self.heading_fence == 0)
            or (self.label_open and self.label_fence == 0)
        )

    def _step_heading(self, fence_id: int, stripped: str, parsed: LabeledLine) -> bool:
        lvl = parsed.heading_level or 1
        if self.heading_level is not None:
            if lvl > self.heading_level:
                return True
            self.heading_level, self.heading_fence = None, 0
        if self.label_open:
            if not self.label_saw_empty or fence_id != 0:
                return True
            self._close_label()
        is_codex_f = bool(CODEX_FINDING_RE.match(parsed.unquoted))
        if fence_id == 0:
            self.in_finding = is_codex_f
        if is_codex_f:
            return (not self.allow_finding_headings) or (fence_id != 0 and is_blocking_finding_like_line(stripped))
        if self._is_halt(parsed.key, allow_prefix=True):
            if _has_halt_payload(parsed):
                return True
            self.heading_level, self.heading_fence = lvl, fence_id
            return False
        if _ACTION_REQUIRED_RE.match(parsed.plain) or (not self.allow_finding_headings and is_finding_like_line(stripped)):
            return True
        return fence_id != 0 and is_blocking_finding_like_line(stripped)

    def _step_halt_label(self, fence_id: int, line: str, parsed: LabeledLine) -> bool:
        if _has_halt_payload(parsed):
            return True
        saw_empty = bool(parsed.inline_val) and is_empty_token(parsed.inline_val)
        if self.heading_level is not None:
            return False
        if self.label_open and not self._can_advance_label(fence_id, line, parsed):
            return True
        self.label_open, self.label_fence = True, fence_id
        self.label_indent, self.label_bullet, self.label_saw_empty = _line_indent(line), parsed.bullet_kind, saw_empty
        return False

    def _step_body_finding(self, fence_id: int, stripped: str) -> bool:
        if self.heading_level is not None:
            return True
        if self.label_open:
            if not self.label_saw_empty or fence_id != 0:
                return True
            self._close_label()
        if fence_id == 0:
            self.in_finding = True
        return (not self.allow_finding_headings) or (fence_id != 0 and is_blocking_finding_like_line(stripped))

    def _step_body(self, fence_id: int, line: str, stripped: str, parsed: LabeledLine) -> bool:
        if CLAUDE_FINDING_RE.match(parsed.unquoted) or CODEX_FINDING_RE.match(parsed.unquoted):
            return self._step_body_finding(fence_id, stripped)
        if self._is_halt(parsed.key, allow_prefix=parsed.has_sep):
            return self._step_halt_label(fence_id, line, parsed)
        if self.heading_level is not None:
            return not is_empty_token(parsed.unquoted)
        if self.label_open:
            if is_empty_token(parsed.unquoted):
                self.label_saw_empty = True
                return False
            if self._can_advance_label(fence_id, line, parsed) and parsed.has_sep and not parsed.paren and parsed.key in _SECTION_CLOSER_KEYS:
                self._close_label()
            else:
                return True
        if fence_id == 0 and parsed.key in VERDICT_LABEL_KEYS:
            self.in_finding = False
        if _ACTION_REQUIRED_RE.match(parsed.plain) or (parsed.key == "status" and _ACTION_REQUIRED_RE.match(strip_md_fmt(parsed.inline_val))):
            return True
        if self.reject_fenced_finding_fields and fence_id != 0:
            kv_key, kv_val = _kv_from_line(stripped, parsed, fence_id)
            if kv_key in _FINDING_FIELD_KEYS and not is_empty_token(kv_val):
                return True
        if _is_blocking_kv_line(stripped, parsed, fence_id=fence_id, in_finding=self.in_finding):
            return True
        return (not self.allow_finding_headings and is_finding_like_line(stripped)) or (
            fence_id != 0 and is_blocking_finding_like_line(stripped)
        )

    def step(self, fence_id: int, line: str, stripped: str) -> bool:
        if self._sync_fence(fence_id):
            return True
        if not stripped:
            return False
        if self._outer_active_for(fence_id):
            return True
        parsed = parse_labeled_line(stripped)
        return self._step_heading(fence_id, stripped, parsed) if parsed.heading_level is not None else self._step_body(fence_id, line, stripped, parsed)


def has_markdown_halt_hazards(
    annotated: list[tuple[int, str, str]], *, allow_finding_headings: bool = False,
    extra_halt_keys: frozenset[str] = frozenset(), reject_fenced_finding_fields: bool = False,
) -> bool:
    """Detect halt headings, multiline/parenthetical halt labels, and hidden blocking items across all lines."""
    tracker = _HaltTracker(
        allow_finding_headings=allow_finding_headings,
        extra_halt_keys=extra_halt_keys,
        reject_fenced_finding_fields=reject_fenced_finding_fields,
    )
    return any(tracker.step(fence_id, line, stripped) for fence_id, line, stripped in annotated) or tracker.finish()


def _rule_stops_at(stripped: str) -> bool:
    uq = _QUOTE_PREFIX_RE.sub("", stripped).strip()
    return bool(
        HEADING_RE.match(uq) or CLAUDE_FINDING_RE.match(uq) or CODEX_FINDING_RE.match(uq)
        or BLOCKING_RULE_RE.match(stripped) or _META_HEADER_RE.match(uq)
        or is_finding_like_line(stripped) or is_halt_label_line(stripped)
    )


def extract_rule_from_lines(annotated: list[tuple[int, str, str]]) -> tuple[bool, str]:
    found: list[str] = []
    idx, n = 0, len(annotated)
    while idx < n:
        fence_id, _line, stripped = annotated[idx]
        if fence_id or not (m := BLOCKING_RULE_RE.match(stripped)):
            idx += 1
            continue
        parts = [m.group(1)] if m.group(1) else []
        j = idx + 1
        while j < n:
            nf_in, nf_line, nf_strip = annotated[j]
            if nf_in:
                break
            if not nf_strip:
                k = j + 1
                while k < n and not annotated[k][0] and not annotated[k][2]:
                    k += 1
                if k < n and not annotated[k][0] and _NUMBERED_COND_RE.match(annotated[k][2]) and not is_finding_like_line(annotated[k][2]) and not is_halt_label_line(annotated[k][2]):
                    j = k
                    continue
                break
            if _rule_stops_at(nf_strip):
                break
            parts.append(nf_line.rstrip())
            j += 1
        found.append(normalize_rule_header("\n".join(parts)))
        idx = j
    if len(set(found)) > 1 or any(has_duplicate_rule_numbers(r) for r in found):
        return False, ""
    return True, (found[0] if found else "")


def _next_verdict_value(annotated: list[tuple[int, str, str]], start: int, label_fence: int) -> tuple[int, str]:
    j, n = start + 1, len(annotated)
    while j < n:
        f_id, _ln, st = annotated[j]
        if f_id != label_fence:
            return j, ""
        uq = _QUOTE_PREFIX_RE.sub("", st).strip()
        if not uq or _SETEXT_RE.match(uq):
            j += 1
            continue
        if HEADING_RE.match(uq) or CLAUDE_FINDING_RE.match(uq) or CODEX_FINDING_RE.match(uq) or parse_labeled_line(st).has_sep:
            return j, ""
        return j, norm_verdict(uq)
    return n, ""


def _read_labeled_verdict(
    annotated: list[tuple[int, str, str]], idx: int, f_id: int, parsed: LabeledLine, consumed: set[int],
) -> tuple[int, str]:
    if parsed.paren:
        return idx, ""
    consumed.add(idx)
    if parsed.inline_val:
        return idx, norm_verdict(parsed.inline_val)
    nxt, val = _next_verdict_value(annotated, idx, f_id)
    if nxt < len(annotated) and val:
        consumed.add(nxt)
    return nxt, val


def _finalize_verdicts(verdicts: set[str], has_labeled: bool, consumed: set[int]) -> tuple[bool, str, set[int]]:
    if not verdicts:
        return True, "", consumed
    if len(verdicts) > 1:
        if verdicts <= CLEAN_VERDICTS:
            return (True, "approve" if "approve" in verdicts else sorted(verdicts)[0], consumed) if has_labeled else (True, "", set())
        return False, "", set()
    only = next(iter(verdicts))
    return (True, "", set()) if (not has_labeled and only in CLEAN_VERDICTS) else (True, only, consumed)


def extract_verdict_from_lines(annotated: list[tuple[int, str, str]]) -> tuple[bool, str, set[int]]:
    """Extract uniform allowlisted document-level verdict across all lines; fail closed on unknown or conflicting values."""
    verdicts: set[str] = set()
    consumed: set[int] = set()
    has_labeled, idx, n = False, 0, len(annotated)
    while idx < n:
        f_id, _line, stripped = annotated[idx]
        if stripped:
            parsed = parse_labeled_line(stripped)
            if parsed.key in VERDICT_LABEL_KEYS:
                idx, v = _read_labeled_verdict(annotated, idx, f_id, parsed, consumed)
                if v not in ALLOWED_VERDICTS:
                    return False, "", set()
                verdicts.add(v)
                has_labeled = True
            elif not parsed.has_sep and _BARE_VERDICT_RE.match(bare := norm_verdict(parsed.plain)):
                if bare not in ALLOWED_VERDICTS:
                    return False, "", set()
                verdicts.add(bare)
        idx += 1
    return _finalize_verdicts(verdicts, has_labeled, consumed)


def fence_contexts(lines: list[str], blocks: list[tuple[str, str, int, int]]) -> tuple[dict[int, tuple[bool, bool, str]], bool]:
    """Map each fenced block start line to `(in_halt_section, in_md_finding, section)` and report whether MD findings exist."""
    by_start = {s_idx: e_idx for _lang, _body, s_idx, e_idx in blocks}
    ctx: dict[int, tuple[bool, bool, str]] = {}
    tracker = _HaltTracker(allow_finding_headings=True)
    in_md_finding, has_md_findings, sec, idx, n = False, False, "", 0, len(lines)
    while idx < n:
        if idx in by_start:
            ctx[idx] = (tracker.is_open, in_md_finding, sec)
            idx = by_start[idx] + 1
            continue
        line = lines[idx]
        stripped = line.strip()
        tracker.step(0, line, stripped)
        uq = _QUOTE_PREFIX_RE.sub("", stripped).strip()
        if m_h := HEADING_RE.match(uq):
            sec = norm_heading(m_h.group(2))
            in_md_finding = bool(CODEX_FINDING_RE.match(uq))
            has_md_findings = has_md_findings or in_md_finding
        elif CLAUDE_FINDING_RE.match(uq):
            in_md_finding, has_md_findings = True, True
        elif parse_labeled_line(stripped).key in VERDICT_LABEL_KEYS:
            in_md_finding = False
        idx += 1
    return ctx, has_md_findings
