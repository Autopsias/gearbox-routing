"""Plan A helpers for check_doc.py: template aliases, I12 length advisory, and U46 open-question rules."""
from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import TypedDict

from check_doc_parse import fm_str, visible


class OqMeta(TypedDict):
    legacy_blocking: bool
    has_owner_field: bool
    owner: str | None
    has_blocks_field: bool
    has_any_blocks: bool
    blocks_target: str | None
    blocks_targets: list[str]

WORDS_PER_PAGE = 350

TEMPLATE_ALIASES: dict[str, str] = {
    "research": "research-report",
}

_NUM_WORDS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_NUM_TOKEN = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|\d+)"
_PAGE_RANGE_RE = re.compile(rf"\b({_NUM_TOKEN})(?:\s+to\s+({_NUM_TOKEN}))?\s+pages?\b", re.I)
_SEMI_NUM_RE = re.compile(rf";\s*({_NUM_TOKEN})\b", re.I)
_WORDS_RE = re.compile(r"\b(\d+)\s+words?\b", re.I)
_RESEARCH_SIZE_RE = re.compile(r"\b(quick|standard|deep)\b", re.I)
_RESEARCH_SIZE_PAGES: dict[str, int] = {"quick": 1, "standard": 2, "deep": 3}

LEGACY_BLOCKING_RE = re.compile(r"—\s*blocking\b", re.I)
STRUCTURED_OWNER_RE = re.compile(r"—\s*owner\s*:\s*([^—\n]*?)(?=\s*(?:—|$))", re.I)
STRUCTURED_BLOCKS_RE = re.compile(r"—\s*blocks\s*:\s*([^—\n]*?)(?=\s*(?:—|$))", re.I)
INFORMAL_BLOCKS_RE = re.compile(
    r"(?:\(\s*blocks\s*:\s*([^)]*?)\s*\)|(?:^|[\s;,—–-])blocks\s*:\s*([^—\n]*?)(?=\s*(?:—|$)))",
    re.I,
)
_PAREN_BLOCKS_RE = re.compile(r"\(\s*blocks\s*:", re.I)
_TRAILING_CITE_RE = re.compile(r"(?:\s*(?:\[[A-Za-z]\d+\]|\([A-Za-z]\d+\)))*\s*$")

_BLOCKING_CURRENT_TOKENS = frozenset({
    "this-doc",
    "this doc",
    "this",
    "current",
    "current-doc",
    "current doc",
    "final",
    "gate",
    "the gate",
    "blocking",
    "all",
    "everything",
})

_NON_BLOCKING_TOKENS = frozenset({
    "nothing",
    "none",
    "n/a",
    "na",
    "later",
    "build",
    "ship",
    "launch",
    "rollout",
    "release",
    "deploy",
    "deployment",
    "post-launch",
    "implementation",
    "execution",
    "plan-builder",
})

_KNOWN_DOC_SLUGS = frozenset({
    "intent-note",
    "brainstorm",
    "research-report",
    "research",
    "brief",
    "prd",
    "prd-epic",
    "architecture",
    "experience",
    "design",
    "ux",
    "business-case",
    "vision",
    "prototype-plan",
    "experiment",
    "agent-spec",
    "prfaq",
    "views",
    "spec",
    "spec.md",
})

_LATER_TARGET_PATTERNS = (
    re.compile(r"^[pmes]\d+$"),
    re.compile(r"^plan-(?:\d+[a-z0-9-]*|[a-z])$"),
    re.compile(r"^(?:epic|phase|milestone|sprint|session|gate)[-\s]\d+[a-z0-9-]*$"),
    re.compile(r"^gate[-\s](?:alpha|beta|ga)$"),
)


_FM_TEMPLATE_RE = re.compile(r"^template\s*:\s*(.+?)\s*$", re.I)
_MULTI_INSTANCE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("prd-epic-", "prd-epic"),
    ("prototype-plan-", "prototype-plan"),
    ("experiment-", "experiment"),
    ("agent-spec-", "agent-spec"),
    ("prfaq-", "prfaq"),
)


def canonical_template_id(tid: str) -> str:
    """Normalize known template aliases (e.g. 'research' -> 'research-report')."""
    return TEMPLATE_ALIASES.get(tid, tid)


def extract_frontmatter_template(content: str) -> str:
    """Read the frontmatter `template:` value from a markdown document, or '' if absent."""
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    for line in lines[1:]:
        if line.strip() == "---":
            return ""
        if (m := _FM_TEMPLATE_RE.match(line)):
            return m.group(1).strip().strip("\"'")
    return ""


def resolve_doc_template(path_or_stem: str | Path = "", frontmatter_template: str = "") -> str:
    """Resolve canonical template id from frontmatter `template:`, path/prefix conventions, or filename stem."""
    if frontmatter_template and frontmatter_template.strip():
        return canonical_template_id(frontmatter_template.strip().lower())
    raw = str(path_or_stem or "").strip().replace("\\", "/")
    if not raw:
        return ""
    p = Path(raw)
    if p.parent.name.lower() == "research":
        return "research-report"
    stem = p.stem.lower()
    for prefix, tpl in _MULTI_INSTANCE_PREFIXES:
        if stem.startswith(prefix):
            return tpl
    return canonical_template_id(stem)


def suggest_template(root: str | Path, tid: str) -> str | None:
    """Return the nearest known template id for an unknown template name, or None."""
    if not tid:
        return None
    tpl_dir = Path(root) / "templates"
    candidates = {p.stem for p in tpl_dir.glob("*.md")} if tpl_dir.is_dir() else set()
    candidates |= set(TEMPLATE_ALIASES.keys())
    matches = difflib.get_close_matches(tid, sorted(candidates), n=1, cutoff=0.5)
    return canonical_template_id(matches[0]) if matches else None


def _num_val(tok: str) -> int:
    low = tok.lower()
    return _NUM_WORDS[low] if low in _NUM_WORDS else int(low)


def _research_size_pages(lines: list) -> tuple[int, str]:
    """Read ## Size for research-report (quick=1p, standard=2p, deep=3p; default standard=2p)."""
    for ln in lines:
        if ln.section == "size" and ln.kind in ("text", "list", "table_row") and ln.text != "[OPEN]":
            m = _RESEARCH_SIZE_RE.search(ln.text)
            if m:
                size = m.group(1).lower()
                return _RESEARCH_SIZE_PAGES[size], size
    return 2, "standard"


def parse_length_budget_words(tfm: dict | None, lines: list) -> tuple[int, str] | None:
    """Compute (max_words, label) from template frontmatter length: using 350 words/page."""
    if not tfm:
        return None
    tpl_id = canonical_template_id(fm_str(tfm, "template"))
    if tpl_id == "research-report":
        pages, size = _research_size_pages(lines)
        unit = "page" if pages == 1 else "pages"
        return pages * WORDS_PER_PAGE, f"{pages} {unit} ({size})"
    raw = fm_str(tfm, "length")
    if not raw:
        return None
    nums: list[int] = []
    for m in _PAGE_RANGE_RE.finditer(raw):
        nums.append(_num_val(m.group(1)))
        if m.group(2):
            nums.append(_num_val(m.group(2)))
    if "page" in raw.lower():
        for m in _SEMI_NUM_RE.finditer(raw):
            nums.append(_num_val(m.group(1)))
    if nums:
        pages = max(nums)
        unit = "page" if pages == 1 else "pages"
        return pages * WORDS_PER_PAGE, f"{pages} {unit}"
    word_matches = [int(m.group(1)) for m in _WORDS_RE.finditer(raw)]
    if word_matches:
        max_w = max(word_matches)
        return max_w, f"{max_w} words"
    return None


def rule_length_advisory(d) -> list[str]:
    """I12 advisory: warn in notes (never fail) when visible body words exceed template budget."""
    budget = parse_length_budget_words(getattr(d, "tfm", None), d.lines)
    if budget is None:
        return []
    max_words, label = budget
    word_count = sum(len(ln.text.split()) for ln in visible(d.lines))
    if word_count > max_words:
        over = word_count - max_words
        d.notes.append(
            f"I12: body has {word_count} words, over template length budget of "
            f"{max_words} words ({label} at {WORDS_PER_PAGE} words/page) by {over} words"
        )
    return []


_STRICT_META_MARKER_RE = re.compile(
    r"—\s*(?:blocking\b|owner\s*:|blocks\s*:)|\(\s*blocks\s*:",
    re.I,
)
_ANY_META_MARKER_RE = re.compile(
    r"—\s*(?:blocking\b|owner\s*:|blocks\s*:)|\(\s*blocks\s*:|(?:^|[\s;,—–-])blocks\s*:",
    re.I,
)


def _oq_meta_tail(text: str) -> str:
    """Return only the metadata tail after '?' (before metadata markers), or from the first '—' / '(blocks:'."""
    if "?" in text:
        first_q = text.find("?")
        m_meta = _ANY_META_MARKER_RE.search(text, first_q + 1)
        if m_meta is not None:
            q_before = text.rfind("?", 0, m_meta.start())
            return text[q_before + 1 :] if q_before != -1 else text[m_meta.start() :]
        m_strict = _STRICT_META_MARKER_RE.search(text)
        if m_strict is not None and m_strict.start() < first_q:
            return text[m_strict.start() :]
        return text.rsplit("?", 1)[1]
    idx = text.find("—")
    if idx != -1:
        return text[idx:]
    m = _PAREN_BLOCKS_RE.search(text)
    return text[m.start():] if m else ""


def parse_oq_meta(text: str) -> OqMeta:
    """Extract legacy blocking, structured owner/blocks, and all informal Blocks: targets from an OQ line."""
    tail = _oq_meta_tail(text)
    legacy = bool(LEGACY_BLOCKING_RE.search(tail))
    m_owner = STRUCTURED_OWNER_RE.search(tail)
    owner_val = m_owner.group(1).strip() if m_owner else ""
    structured_blocks = [m.group(1).strip() for m in STRUCTURED_BLOCKS_RE.finditer(tail)]
    informal_blocks = [
        (m.group(1) if m.group(1) is not None else m.group(2) or "").strip()
        for m in INFORMAL_BLOCKS_RE.finditer(tail)
    ]
    all_targets = list(structured_blocks)
    for t in informal_blocks:
        if t not in all_targets:
            all_targets.append(t)
    blocks_val = structured_blocks[0] if structured_blocks else (all_targets[0] if all_targets else "")
    return {
        "legacy_blocking": legacy,
        "has_owner_field": bool(m_owner),
        "owner": owner_val or None,
        "has_blocks_field": bool(structured_blocks),
        "has_any_blocks": bool(all_targets),
        "blocks_target": blocks_val or None,
        "blocks_targets": all_targets,
    }


def _own_template_stems(current_template: str | None) -> set[str]:
    if not current_template:
        return set()
    ct = current_template.strip().lower()
    canon = canonical_template_id(ct)
    stems = {ct, canon}
    for alias, target in TEMPLATE_ALIASES.items():
        if target == canon:
            stems.add(alias)
    stems |= {s.replace("-", " ") for s in list(stems)}
    return stems


def is_target_blocking_current(target: str | None, current_template: str | None) -> bool:
    """Fail-closed blocks:<target> grammar per contract §4.3 (Decision 3)."""
    if not target:
        return True
    stripped = _TRAILING_CITE_RE.sub("", target)
    norm = re.sub(r"\s+", " ", stripped.strip().rstrip(".;)").strip().lower())
    if not norm:
        return True
    if norm in _BLOCKING_CURRENT_TOKENS:
        return True
    own_stems = _own_template_stems(current_template)
    if norm in own_stems:
        return True
    if norm in _NON_BLOCKING_TOKENS:
        return False
    if any(pat.fullmatch(norm) for pat in _LATER_TARGET_PATTERNS):
        return False
    if norm in _KNOWN_DOC_SLUGS and norm not in own_stems:
        return False
    return True


def check_final_open_questions(lines: list, fm: dict, oq_line_re, oq_closed_re, ver_tuple_fn) -> list[str]:
    """Validate open questions on status: final (I11 blocking check + U46 owner/blocks requirement)."""
    oq_lines = [
        ln for ln in lines
        if ln.kind == "list" and oq_line_re.match(ln.text) and not oq_closed_re.match(ln.text)
    ]
    if not oq_lines:
        return []
    cur_tpl = fm_str(fm, "template")
    ver = ver_tuple_fn(fm_str(fm, "template_version"))
    is_v2 = ver is not None and ver >= (2, 0)
    parsed = [(ln, parse_oq_meta(ln.text)) for ln in oq_lines]
    uses_u46 = any(m["has_owner_field"] or m["has_blocks_field"] for _, m in parsed)
    require_meta = is_v2 or uses_u46
    errs: list[str] = []
    for ln, meta in parsed:
        blocks_cur = bool(meta["legacy_blocking"]) or (
            bool(meta["has_any_blocks"])
            and any(is_target_blocking_current(t, cur_tpl) for t in meta["blocks_targets"])
        )
        if blocks_cur:
            errs.append(f"I11: line {ln.n}: status final but a blocking open question is left")
        if require_meta:
            if not meta["owner"]:
                errs.append(f"I11: line {ln.n}: open question on status final is missing '— owner: <role>'")
            if not (meta["has_blocks_field"] and meta["blocks_target"]):
                errs.append(f"I11: line {ln.n}: open question on status final is missing '— blocks: <target>'")
    return errs


def check_spec_open_questions(lines: list, oq_line_re, oq_closed_re) -> list[str]:
    """Enforce U46 owner/blocks fields on non-closed OQ lines of SPEC.md via --trace."""
    errs: list[str] = []
    for ln in lines:
        if ln.kind != "list" or not oq_line_re.match(ln.text) or oq_closed_re.match(ln.text):
            continue
        meta = parse_oq_meta(ln.text)
        if not meta["owner"]:
            errs.append(f"TR-oq: line {ln.n}: open question in SPEC.md is missing '— owner: <role>'")
        if not (meta["has_blocks_field"] and meta["blocks_target"]):
            errs.append(f"TR-oq: line {ln.n}: open question in SPEC.md is missing '— blocks: <target>'")
    return errs
