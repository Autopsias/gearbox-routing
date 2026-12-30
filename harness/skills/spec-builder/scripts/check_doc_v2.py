"""v2 structural rules for check_doc.py: freeform path, mid-run mode switching,
version-aware template archive lookup, compiler modes, Mermaid content, and v2 IDs.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from check_doc_parse import (
    ASK,
    PATH_SWITCH,
    RESUME,
    TURN,
    _fence_step,
    _strip_yaml_comment,
    _uncomment,
    _unquote,
    fm_str,
    frontmatter,
    visible,
)

from _check_doc_plan_a import canonical_template_id

VALID_PATHS = ("freeform", "coaching", "fast", "headless")

# Explicit prefix allowlist for I3 (contract §3 I3): excludes arbitrary words like MP3.
ID_STRIP_V2 = re.compile(
    r"\[L\d+\]|\[S\d+\]"
    r"|\bE\d+-(?:FR|OQ|UJ)-\d+\b"
    r"|\b(?:E\d+-)?OQ-?\d+\b"
    r"|\b(?:OKR|INV|UJ|ASK)-\d+\b"
    r"|\b(?:R|P|D|C)\d+\b"
    r"|\bE\d+\b"
    r"|\bFR-\d+\b"
    r"|\bNFR-?\d+\b"
)

OQ_ID = r"(?:E\d+-)?OQ-?\d+"
OQ_LINE_V2 = re.compile(rf"^[-*+]\s+{OQ_ID}\s*:")
_OQ_OWNER_CLAUSE = r"\s*—\s*owner\s*:\s*\S[^—\n]*"
_OQ_BLOCKS_CLAUSE = r"\s*—\s*blocks\s*:\s*\S[^—\n]*"
OQ_META_TAIL_V2 = (
    rf"(?i:\s*—\s*blocking|(?:{_OQ_OWNER_CLAUSE}|{_OQ_BLOCKS_CLAUSE})+)"
)
OQ_ASKS_V2 = re.compile(
    rf"^[-*+]\s+{OQ_ID}\s*:\s*(?:[^.!?]*\?(?:{OQ_META_TAIL_V2})?$|closed by L\d+$)"
)
OQ_CLOSED_V2 = re.compile(rf"^[-*+]\s+{OQ_ID}\s*:\s*closed by L(\d+)$")

# Generic multi-hyphen requirement ID regex scoped strictly to --trace (contract §6.3).
REQ_LINE_V2 = re.compile(r"^- ([A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-?\d+): (.*)$")

MERMAID_OPEN = re.compile(r"^ {0,3}(\x60{3,}|~{3,})\s*mermaid(?:\s.*)?$", re.I)
FENCE_OPEN_RE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
COMPILER_SENTINEL = "none (compiler)"
SCRIPT_REF = re.compile(r"\x60(scripts/[A-Za-z0-9_.-]+\.py)\x60")
PAGE_ROUND = re.compile(r"^\*\*Page round:\*\* (\d+) cards?$")
SEND_ANSWER = re.compile(r"^answer (q\d+) \((accept|option|text)\):(.*)$")
SEND_CARD = re.compile(r"^(thread|defer|reopen|explore) (q\d+):(.*)$")
SEND_PAGE = re.compile(r"^page (visualize|visual-feedback|finish):(.*)$")


def _split_ascii_lines(text: str) -> list[str]:
    """Split strictly on ASCII LF/CRLF so Unicode separators (U+2028/U+2029/U+0085) cannot forge actions."""
    return text.replace("\r\n", "\n").split("\n")


def _unescape_send(s: str) -> str:
    return re.sub(r"\\([\\n])", lambda m: "\n" if m.group(1) == "n" else "\\", s)


def _match_send_action(ln: str) -> dict[str, str] | None:
    m = SEND_ANSWER.match(ln)
    if m:
        return {"type": "answer", "q": m.group(1), "kind": m.group(2), "text": _unescape_send(m.group(3).lstrip(" "))}
    m = SEND_CARD.match(ln)
    if m:
        return {"type": m.group(1), "q": m.group(2), "kind": "", "text": _unescape_send(m.group(3).lstrip(" "))}
    m = SEND_PAGE.match(ln)
    if m:
        return {"type": m.group(1), "q": "", "kind": "", "text": _unescape_send(m.group(2).lstrip(" "))}
    return None


def _comment_step(ln: str, incomment: bool, has_close_ahead: bool) -> bool:
    """Advance HTML-comment state without letting Send payloads or unclosed '<!--' hide later turns."""
    if not incomment and _match_send_action(ln.strip(" \t")) is not None:
        return False
    _, nxt, _, _ = _uncomment(ln, incomment)
    return False if (nxt and not incomment and not has_close_ahead) else nxt


def parse_send_actions(text: str) -> list[dict[str, str]]:
    """Parse question-page Send lines outside fenced code blocks and HTML comments."""
    raw_lines = _split_ascii_lines(text)
    last_close = max((idx for idx, r in enumerate(raw_lines) if "-->" in r), default=-1)
    fence, incomment = None, False
    actions: list[dict[str, str]] = []
    for idx, raw in enumerate(raw_lines):
        if fence or not incomment:
            nxt_fence = _fence_step(fence, raw)
            if fence or nxt_fence:
                fence = nxt_fence
                continue
        if incomment:
            incomment = _comment_step(raw, incomment, idx < last_close)
            continue
        ln = raw.strip(" \t")
        if not ln:
            continue
        act = _match_send_action(ln)
        if act is not None:
            actions.append(act)
        else:
            incomment = _comment_step(raw, incomment, idx < last_close)
    return actions


@dataclass
class Block:
    n: int
    role: str
    line: int
    first: str = ""
    text: str = ""
    asks: list = field(default_factory=list)
    qs: list = field(default_factory=list)


@dataclass
class Transcript:
    header: dict
    blocks: list
    resumes: int
    resume_at: list = field(default_factory=list)
    path_switches: list = field(default_factory=list)


def _match_path_switch(ln: str, fence, incomment: bool, cur: Block | None) -> str | None:
    sw = None if (fence or incomment or ln != ln.lstrip() or (cur and cur.role == "owner")) else PATH_SWITCH.match(ln.rstrip())
    if not sw:
        return None
    val = sw.group(1)
    return val[1:-1] if val.startswith(" ") and val.endswith(" ") else val


def _next_turn_expected(cur: Block | None) -> tuple[int, str]:
    if cur is None:
        return (1, "owner")
    return (cur.n, "skill") if cur.role == "owner" else (cur.n + 1, "owner")


def _turn_last_pos(raw: list[str], last_close: int) -> dict[tuple[int, str], int]:
    """Last line number of each TURN heading outside fences and HTML comments."""
    pos: dict[tuple[int, str], int] = {}
    fence, incomment = None, False
    for i, ln in enumerate(raw[1:], 2):
        t = TURN.match(ln) if not (fence or incomment) else None
        if t:
            pos[(int(t.group(1)), t.group(2))] = i
            incomment = False
            continue
        if fence or not incomment:
            fence = _fence_step(fence, ln)
        if not fence:
            incomment = _comment_step(ln, incomment, i < last_close)
    return pos


def parse_transcript(text: str) -> Transcript:
    """Blocks of a guided-run transcript. Markers inside fences or HTML comments are ignored."""
    raw = text.split("\n")
    head = re.match(r"^<!-- transcript · (.*) -->$", raw[0].strip()) if raw else None
    header = dict(p.split(": ", 1) for p in head.group(1).split(" · ") if ": " in p) if head else {}
    last_close = max((idx for idx, r in enumerate(raw[1:], 2) if "-->" in r), default=-1)
    turn_pos = _turn_last_pos(raw, last_close)
    blocks: list[Block] = []
    fence, incomment, cur, resume_at, switches = None, False, None, [], []
    for i, ln in enumerate(raw[1:], 2):
        t = TURN.match(ln) if not (fence or incomment) else None
        if t:
            cand = (int(t.group(1)), t.group(2))
            exp = _next_turn_expected(cur)
            if cur is None or turn_pos.get(exp, -1) <= i:
                cur, incomment = Block(cand[0], cand[1], i), False
                blocks.append(cur)
                continue
        if not (fence or incomment) and ln.strip() == RESUME:
            resume_at.append(len(blocks))
            continue
        sw = _match_path_switch(ln, fence, incomment, cur)
        if sw is not None:
            switches.append((len(blocks), sw, i))
            continue
        if fence or not incomment:
            fence = _fence_step(fence, ln)
        if not fence:
            incomment = _comment_step(ln, incomment, i < last_close)
        if cur is None:
            continue
        cur.text += ln + "\n"
        if not cur.first and ln.strip():
            cur.first = ln.strip()
        m = None if fence else ASK.match(ln)
        if m:
            cur.asks.append((None, None) if m.group(1) is None else (int(m.group(1)), int(m.group(2))))
            cur.qs.append(ln[m.end():].strip())
    return Transcript(header, blocks, len(resume_at), resume_at, switches)


def _fence_closes(raw: str, ch: str, size: int) -> bool:
    return re.match(r"^ {0,3}" + re.escape(ch) + "{" + str(size) + r",}\s*$", raw) is not None


def mermaid_filled_sections(lines: list) -> set:
    """Sections that hold at least one non-empty ```mermaid fenced diagram."""
    filled: set = set()
    fence: tuple[str, int, bool] | None = None
    has_body = False
    for ln in lines:
        if ln.kind != "fence":
            fence, has_body = None, False
            continue
        if fence is None:
            m = FENCE_OPEN_RE.match(ln.raw)
            if m:
                is_mermaid = bool(MERMAID_OPEN.match(ln.raw))
                fence, has_body = (m.group(1)[0], len(m.group(1)), is_mermaid), False
            continue
        ch, size, is_mermaid = fence
        if _fence_closes(ln.raw, ch, size):
            if is_mermaid and has_body:
                filled.add(ln.section)
            fence, has_body = None, False
        elif is_mermaid and ln.raw.strip():
            has_body = True
    return filled


def _parse_forbid_prefixes(raw) -> list[str]:
    if isinstance(raw, str):
        v = _strip_yaml_comment(raw)
        if v.startswith("[") and v.endswith("]"):
            items = [_unquote(x) for x in v[1:-1].split(",") if x.strip()]
        else:
            items = [_unquote(v)] if v else []
    else:
        items = [_unquote(str(p)) for p in raw]
    return [p for p in items if p]


def rule_forbid_id_prefixes(lines: list, tfm: dict | None) -> list[str]:
    """Enforce optional template frontmatter forbid_id_prefixes on visible non-fenced text.

    Fenced code blocks are already excluded by visible(); inline code spans are NOT masked.
    """
    raw = (tfm or {}).get("forbid_id_prefixes")
    if not raw:
        return []
    prefixes = _parse_forbid_prefixes(raw)
    compiled = [
        (
            p,
            re.compile(
                rf"(?<![A-Za-z0-9_-]){re.escape(p)}\d+\b"
                if p.endswith("-")
                else rf"(?<![A-Za-z0-9_-]){re.escape(p)}-?\d+\b"
            ),
        )
        for p in prefixes
    ]
    errs: list[str] = []
    for ln in visible(lines):
        if ln.section == "sources":
            continue
        for pref, pat in compiled:
            m = pat.search(ln.text)
            if m:
                errs.append(f"V2-forbid-id: line {ln.n}: forbidden ID prefix {pref!r} ({m.group(0)})")
    return errs


def _ver_tuple(ver: str) -> tuple[int, ...] | None:
    if not re.match(r"^\d+\.\d+$", ver or ""):
        return None
    return tuple(int(x) for x in ver.split("."))


def resolve_template(root: str | Path, tid: str, doc_ver: str) -> Path:
    """Resolve active templates/<tid>.md (applying shared aliases), falling back to
    templates/archive/<tid>-v<ver>.md when the document declares an older template_version."""
    root_p = Path(root)
    canon = canonical_template_id(tid)
    active = root_p / "templates" / f"{canon}.md"
    if active.is_file() and doc_ver:
        active_fm, _ = frontmatter(active.read_text())
        active_ver = fm_str(active_fm, "version")
        dv, av = _ver_tuple(doc_ver), _ver_tuple(active_ver)
        if dv is not None and av is not None and dv < av:
            archived = root_p / "templates" / "archive" / f"{canon}-v{doc_ver}.md"
            if archived.is_file():
                return archived
    return active


def check_template_stem(p: Path, tfm: dict) -> list[str]:
    """Active templates require <stem> == <template>; archived templates under
    templates/archive/ require <stem> == <template>-v<version>."""
    rp = Path(p).resolve()
    if rp.parent.name == "archive" and rp.parent.parent.name == "templates":
        want = f"{fm_str(tfm, 'template')}-v{fm_str(tfm, 'version')}"
        if p.stem != want:
            return [f"T-frontmatter: archived template file name {p.stem!r} is not {want!r} (<template>-v<version>)"]
        return []
    if fm_str(tfm, "template") != p.stem:
        return ["T-frontmatter: template id is not the file name"]
    return []


def check_compiler_mode(root: Path, mode_name: str, cells: list[str]) -> list[str]:
    """Validate a 'none (compiler)' mode row in contract.md §1 (strict 5-column table)."""
    errs: list[str] = []
    ref = f"references/{mode_name}-compiler.md"
    if not (root / ref).is_file():
        errs.append(f"M-all: mode {mode_name}: {ref} is missing")
    if len(cells) != 5:
        errs.append(f"M-all: mode {mode_name}: compiler mode row has {len(cells)} cells, want 5 (Mode | Template(s) | Reads | Writes | Notes)")
        return errs
    scripts = SCRIPT_REF.findall(cells[4])
    if not scripts:
        errs.append(f"M-all: mode {mode_name}: compiler mode Notes cell names no scripts/<name>.py")
    for rel in scripts:
        if not (root / rel).is_file():
            errs.append(f"M-all: mode {mode_name}: {rel} is missing")
    return errs


def page_rounds_in(text: str) -> list[int]:
    """Return card counts for **Page round:** N cards markers outside fenced code blocks and HTML comments."""
    fence, incomment = None, False
    out: list[int] = []
    for ln in _split_ascii_lines(text):
        if fence or not incomment:
            nxt_fence = _fence_step(fence, ln)
            if fence or nxt_fence:
                fence = nxt_fence
                continue
        vis, incomment, _, _ = _uncomment(ln, incomment)
        m_pr = PAGE_ROUND.match(vis.strip())
        if m_pr:
            out.append(int(m_pr.group(1)))
    return out
