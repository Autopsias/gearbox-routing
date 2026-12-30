"""Single-source-of-truth vocabulary and lossless label parser for `gate:adversarial-review` (RV-01).

Shared by `adversarial_parser_json.py`, `adversarial_scan.py`, and `adversarial_parser.py`
so JSON and Markdown halt keys, key normalization, allowlisted verdicts, and parenthetical
label parsing cannot drift apart.
"""

from __future__ import annotations

import re
from typing import NamedTuple

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
MD_FMT_RE = re.compile(r"[*`~]+")
_MD_EMPH_UNDER_RE = re.compile(r"(?<!\w)_+|_+(?!\w)")
_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])")
_KEY_SEP_RE = re.compile(r"[\s_-]+")
_QUOTE_PREFIX_RE = re.compile(r"^(?:>+\s*)+")
_UL_PREFIX_RE = re.compile(r"^[-*•]\s+")
_OL_PREFIX_RE = re.compile(r"^\d+[.)]\s+")
_LABEL_HEAD_RE = re.compile(r"^([A-Za-z][A-Za-z0-9\s_-]{0,64}?)(?=\s*[:—–(\[]|\s+-\s+|\.?$)(.*)$")
_SEP_AFTER_RE = re.compile(r"^(?:\s*[:—–]\s*|\s+-\s+)(.*)$")

HALT_KEY_EXACT = frozenset({
    "unresolved", "action_required", "blocker", "blockers", "owner_call", "owner_calls", "conflict", "conflicts",
    "disagreement", "disagreements", "blocking_finding", "blocking_findings",
    "blocking_issue", "blocking_issues", "blocking_item", "blocking_items",
    "open_conflict", "open_conflicts", "open_owner_call", "open_owner_calls",
    "owner_gated_open_question", "owner_gated_open_questions",
    "owner_gated_question", "owner_gated_questions", "owner_gated_item", "owner_gated_items",
    "unresolved_conflict", "unresolved_conflicts", "unresolved_owner_call", "unresolved_owner_calls",
    "unresolved_disagreement", "unresolved_disagreements", "unresolved_question", "unresolved_questions",
})
HALT_KEY_PREFIXES = (
    "owner_call", "owner_gated", "conflict", "disagreement", "unresolved", "blocker",
    "blocking_finding", "blocking_issue", "blocking_item", "open_conflict", "open_owner_call",
)
VERDICT_LABEL_KEYS = frozenset({"verdict", "overall_verdict", "final_verdict", "unified_verdict"})
STANDALONE_LABELS = HALT_KEY_EXACT | VERDICT_LABEL_KEYS

CLEAN_VERDICTS = frozenset({"approve", "approved", "pass", "passed", "clean", "no material findings"})
NONBLOCKING_FINDINGS_VERDICTS = frozenset({
    "needs attention", "findings", "material findings", "minor findings",
    "material findings only", "minor findings only", "material and minor findings",
    "non blocking findings", "non blocking", "no blocking findings", "no blocking",
    "changes requested", "revise", "fail", "failed", "reject", "rejected",
})
BLOCKING_VERDICTS = frozenset({"blocking", "blocking findings", "blocking findings exist"})
ALLOWED_VERDICTS = CLEAN_VERDICTS | NONBLOCKING_FINDINGS_VERDICTS | BLOCKING_VERDICTS

EMPTY_SECTION_TOKENS = frozenset({
    "", "none", "none.", "(none)", "n/a", "na", "-", "[]", "{}", "null", "~",
    "no conflicts", "no conflicts.", "no owner calls", "no owner calls.",
    "no disagreements", "no disagreements.", "no blocking findings", "no blocking findings.",
    "no owner-gated open questions", "no owner-gated open questions.",
    "no owner gated open questions", "no owner gated open questions.",
})
EMPTY_PAREN_TOKENS = frozenset({"", "none", "0", "if any"})
TEMPLATE_PLACEHOLDERS = frozenset({
    "[if any -- both perspectives without resolution]",
    "[if any — both perspectives without resolution]",
    "[both models independently identified -- highest confidence]",
    "[both models independently identified — highest confidence]",
    "[only when the brief states a blocking rule: findings you think should block that do not meet it, each prefixed `owner call:`]",
    "[only when the brief states a blocking rule: findings you think should block that do not meet it, each prefixed owner call:]",
    "[only when the brief states a blocking rule: every other finding that does not meet it, with severity, source model and location]",
})


class LabeledLine(NamedTuple):
    unquoted: str
    heading_level: int | None
    plain: str
    key: str
    paren: str
    inline_val: str
    has_sep: bool
    bullet_kind: str


def strip_md_fmt(raw: str) -> str:
    """Strip Markdown emphasis/code markers while preserving interior underscores (`owner_calls`)."""
    return _MD_EMPH_UNDER_RE.sub("", MD_FMT_RE.sub("", raw))


def norm_key(raw: str) -> str:
    """Canonical snake_case key normalizer (spaces, hyphens, repeated underscores, camelCase)."""
    return _KEY_SEP_RE.sub("_", _CAMEL_RE.sub(r"\1_\2", str(raw or "").strip()).lower()).strip("_")


def is_halt_key(key: str, *, allow_prefix: bool = False) -> bool:
    """Single source of truth for halt/escalation keys across JSON and Markdown."""
    return bool(key) and (key in HALT_KEY_EXACT or (allow_prefix and key.startswith(HALT_KEY_PREFIXES)))


def norm_heading(raw: str) -> str:
    cleaned = strip_md_fmt(raw).strip().rstrip(":.-—– ").strip().lower()
    return re.sub(r"\s+", " ", cleaned)


def norm_verdict_str(raw: str) -> str:
    return re.sub(r"[\s_-]+", " ", (raw or "").strip().rstrip(".").strip()).lower()


def _strip_bullet(text: str) -> tuple[str, str]:
    if m := _UL_PREFIX_RE.match(text):
        return "ul", text[m.end():].strip()
    if m := _OL_PREFIX_RE.match(text):
        return "ol", text[m.end():].strip()
    return "", text


def norm_verdict(raw: str) -> str:
    _bk, cleaned = _strip_bullet(_QUOTE_PREFIX_RE.sub("", raw.strip()).strip())
    return norm_verdict_str(strip_md_fmt(cleaned))


def is_blocking_verdict(verdict: str) -> bool:
    return norm_verdict_str(verdict) in BLOCKING_VERDICTS


def is_empty_token(raw: str) -> bool:
    _bk, unbullet = _strip_bullet(_QUOTE_PREFIX_RE.sub("", raw.strip()).strip())
    low = strip_md_fmt(unbullet).strip().lower()
    return low in EMPTY_SECTION_TOKENS or low in TEMPLATE_PLACEHOLDERS


def is_empty_paren(paren: str) -> bool:
    return re.sub(r"\s+", " ", strip_md_fmt(paren).strip().lower()) in EMPTY_PAREN_TOKENS


def _extract_paren_prefix(rest: str) -> tuple[str, str]:
    closer = ")" if rest[0] == "(" else "]"
    depth = 0
    for idx, ch in enumerate(rest):
        depth += 1 if ch == rest[0] else (-1 if ch == closer else 0)
        if depth == 0:
            return rest[1:idx].strip(), rest[idx + 1:]
    return rest.strip(), ""


def _split_labeled(plain: str) -> tuple[str, str, str, bool]:
    m = _LABEL_HEAD_RE.match(plain)
    if not m:
        return norm_key(plain.rstrip(".:-—– ")), "", "", False
    base, tail = norm_key(m.group(1)), m.group(2)
    if m_sep := _SEP_AFTER_RE.match(tail):
        return base, "", m_sep.group(1).strip(), True
    lstripped = tail.lstrip()
    if lstripped.startswith(("(", "[")):
        paren, after = _extract_paren_prefix(lstripped)
        if m_sep := _SEP_AFTER_RE.match(after):
            return base, paren, m_sep.group(1).strip(), True
        tail_s = after.strip()
        if tail_s in ("", ".", ":", "-", "—", "–"):
            return base, paren, "", tail_s in (":", "—", "–")
        return base, lstripped.strip(), "", False
    tail_s = tail.strip()
    if tail_s in ("", ".", "-", "—", "–"):
        return base, "", "", tail_s in ("—", "–")
    return norm_key(plain.rstrip(".:-—– ")), "", "", False


def parse_labeled_line(stripped: str) -> LabeledLine:
    """Parse one stripped line across heading, bullet, blockquote, and plain forms without discarding parens."""
    unquoted = _QUOTE_PREFIX_RE.sub("", stripped).strip()
    heading_level: int | None = None
    bullet_kind = ""
    if m_h := HEADING_RE.match(unquoted):
        heading_level, rest = len(m_h.group(1)), m_h.group(2).strip()
    else:
        bullet_kind, rest = _strip_bullet(unquoted)
    plain = strip_md_fmt(rest).strip()
    cand, paren, inline_val, has_sep = _split_labeled(plain)
    key = cand if (has_sep or heading_level is not None or cand in STANDALONE_LABELS) else ""
    return LabeledLine(unquoted, heading_level, plain, key, paren if key else "", inline_val, has_sep, bullet_kind)
