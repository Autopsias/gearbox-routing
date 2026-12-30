"""The parse step of check_doc.py: Markdown lines, frontmatter, logs, transcripts, and statements."""
from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
from _doc_frontmatter import (  # noqa: E402, F401
    KEY_LINE,
    _bad_value,
    _strip_yaml_comment,
    _unquote,
    _value,
    fm_str,
    frontmatter,
    frontmatter_errors,
)

FREE_HEADS = {"open-questions", "sources"}  # contract 2: any document may have these two
NO_STATEMENT = FREE_HEADS | {"table-of-contents"}  # contract 4.3: lines in these are not statements
LOG_HEAD = re.compile(r"^## L(\d+) · (\d{4}-\d{2}-\d{2}) · ([a-z0-9-]+) · ([a-z0-9-]+|-) · (answer|accept|correct|import|idea)$")
LOG_LINES = {"answer": ["Q", "A"], "accept": ["P", "A"], "correct": ["Supersedes", "Q", "A"], "import": ["From", "A"], "idea": ["By", "A"]}
LOG_LABEL = re.compile(r"^(Q|A|P|Click|Supersedes|From|By): (\S.*)$")
FENCE_OPEN = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)(?:\s+#+)?\s*$")
SEP = re.compile(r"^\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?$")
LIST = re.compile(r"^([-*+]|\d+[.)])\s")
PIPE = re.compile(r"(?<!\\)\|")
CODE_SPAN = re.compile(r"(?<!\x60)(\x60+)(?!\x60).+?(?<!\x60)\1(?!\x60)")
STATUS_LINE = re.compile(r"^STATUS: (complete|partial|blocked)$")


@dataclass
class Line:
    n: int  # 1-based line number in the file
    raw: str
    kind: str  # blank comment fence heading table_head table_sep table_row list text
    text: str = ""  # the visible text: comments removed, stripped
    level: int = 0  # heading level
    section: str | None = None  # id of the enclosing "##" section; None before the first
    cells: list = field(default_factory=list)
    comments: list = field(default_factory=list)  # text of each HTML comment that opens on this line


def sec_id(h):
    return re.sub(r"\s+", "-", re.sub(r"[^\w\s-]", "", h.strip().lower()))


def _comment_open(ln, i):
    """Index of the next '<!--' at or after i outside a code span, or -1."""
    spans = [m.span() for m in CODE_SPAN.finditer(ln)]
    j = ln.find("<!--", i)
    while j >= 0 and (any(a <= j < b for a, b in spans) or _escaped(ln, j)):
        j = ln.find("<!--", j + 1)
    return j


def _escaped(ln, j):
    """True when an odd run of backslashes precedes index j: the opener is literal text in a render."""
    k = j
    while k > 0 and ln[k - 1] == "\\":
        k -= 1
    return (j - k) % 2 == 1


def _uncomment(ln, incomment):
    """(visible text, still inside a comment, the line touched a comment, comments opened here)."""
    out, notes, i, touched = [], [], 0, incomment
    if incomment:
        j = ln.find("-->")
        if j < 0:
            return "", True, True, notes
        i = j + 3
    while i < len(ln):
        j = _comment_open(ln, i)
        if j < 0:
            out.append(ln[i:])
            break
        out.append(ln[i:j])
        k = ln.find("-->", j + 2)  # from j + 2: "<!-->" is an empty comment, as a browser reads it
        notes.append(ln[j + 4:k] if k >= 0 else ln[j + 4:])
        touched = True
        if k < 0:
            return "".join(out), True, True, notes
        i = k + 3
    return "".join(out), False, touched, notes


def _fence_open(ln):
    m = FENCE_OPEN.match(ln)
    if not m or (m.group(1)[0] == "\x60" and "\x60" in m.group(2)):
        return None
    return m.group(1)[0], len(m.group(1))


def _fence_closes(ln, fence):
    ch, size = fence
    return re.match(r"^ {0,3}" + re.escape(ch) + "{" + str(size) + r",}\s*$", ln) is not None


def _cells(s):
    return [c.strip() for c in re.split(r"(?<!\\)\|", s.strip().strip("|"))]


def _table_head(s, nxt):
    """A table head: it holds a pipe, and the next line is a separator row with a pipe and as many cells."""
    n = nxt.strip()
    return bool(PIPE.search(s) and PIPE.search(n) and SEP.match(n)) and len(_cells(s)) == len(_cells(n))


def _kind(ln, s, touched, nxt, table):
    """Kind of one visible, non-fenced line."""
    if not s:
        return "comment" if touched else "blank"
    if re.match(r"^ {0,3}#", ln) and HEADING.match(s):  # four spaces of indent make code, not a heading
        return "heading"
    listy = bool(LIST.match(s))  # a list item is never a table head (a render reads it as a list)
    if table == "head":
        return "table_sep"
    if table and not (LIST.match(s) or s.startswith(">")):
        return "table_row"
    if not listy and not s.startswith(">") and _table_head(s, nxt):
        return "table_head"
    return "list" if listy else "text"


def _section(line, section):
    """The "##" section after this line; sets the heading level."""
    if line.kind != "heading":
        return section
    m = HEADING.match(line.text)
    if m is None:
        return section
    line.level = len(m.group(1))
    if line.level == 2:
        return sec_id(m.group(2))
    return None if line.level == 1 else section


TABLE_NEXT = {"table_head": "head", "table_sep": "body", "table_row": "body"}


def parse(text, comments=True):
    """(frontmatter, [Line]) for the body of a Markdown file; comments=False keeps '<!--' verbatim."""
    fm, start = frontmatter(text)
    raw = text.split("\n")
    out, fence, incomment, table, section = [], None, False, None, None
    for i in range(start, len(raw)):
        ln, nxt = raw[i], raw[i + 1] if i + 1 < len(raw) else ""
        if fence or (not incomment and _fence_open(ln)):
            fence = None if fence and _fence_closes(ln, fence) else (fence or _fence_open(ln))
            out.append(Line(i + 1, ln, "fence", section=section))
            table = None
            continue
        vis, incomment, touched, notes = _uncomment(ln, incomment) if comments else (ln, False, False, [])
        s = vis.strip()
        line = Line(i + 1, ln, _kind(ln, s, touched, nxt, table), s, section=section, comments=notes)
        section = line.section = _section(line, section)
        if line.kind.startswith("table"):
            line.cells = _cells(s)
        table = TABLE_NEXT.get(line.kind)
        out.append(line)
    return fm, out


def visible(lines):
    """Every line a reader sees: not blank, not a comment, not fenced code."""
    return [ln for ln in lines if ln.kind not in ("blank", "comment", "fence")]


def heads2(lines):
    return [ln for ln in lines if ln.kind == "heading" and ln.level == 2]


# ---------------------------------------------------------------- log

@dataclass
class Log:
    path: Path | None
    text: str | None = None
    ids: set = field(default_factory=set)
    superseded: dict = field(default_factory=dict)  # L<m> -> L<n> that supersedes it
    skill_ideas: set = field(default_factory=set)
    entries: dict = field(default_factory=dict)  # L<n> -> (kind, {label: text}), the A: text still in quotes
    card_latest: dict = field(default_factory=dict)  # q<k> -> latest active L<n>
    entry_card: dict = field(default_factory=dict)  # L<n> -> q<k>
    errs: list = field(default_factory=list)


def _entries(lines):
    """[(heading Line, [visible body Lines])] for every "##" heading of the log."""
    out = []
    for ln in lines:
        if ln.kind == "heading" and ln.level == 2:
            out.append((ln, []))
        elif out and ln.kind not in ("blank", "comment", "fence"):
            out[-1][1].append(ln)
    return out


def _update_card_supersession(n, kind, vals, log, sup):
    if kind == "correct" and sup:
        target = int(sup.group(1))
        log.superseded[target] = n
        cid = log.entry_card.get(target)
        if cid:
            log.card_latest[cid] = n
            log.entry_card[n] = cid
    cm = re.match(r"^answer (q\d+) accept #\d+:", vals.get("Click", "")) if kind == "accept" else None
    if cm:
        cid = cm.group(1)
        if cid in log.card_latest:
            log.superseded[log.card_latest[cid]] = n
        log.card_latest[cid] = n
        log.entry_card[n] = cid


def _entry_errors(head, m, body, log):
    n, kind = int(m.group(1)), m.group(5)
    labels = [LOG_LABEL.match(b.text) for b in body]
    got = [x.group(1) if x else "?" for x in labels]
    ok_lines = got == LOG_LINES[kind] or (kind == "accept" and got == ["P", "Click", "A"])
    if not ok_lines:
        return [f"L-entry: log line {head.n}: entry L{n} ({kind}) has lines {got}, want {LOG_LINES[kind]}"]
    vals = {x.group(1): x.group(2) for x in labels if x}
    log.entries[n] = (kind, vals)
    errs = []
    if not re.match(r"^[\"“].*[\"”]$", vals["A"]):
        errs.append(f"L-entry: log line {head.n}: entry L{n}: the A: line is not the owner's words in quotes")
    sup = re.match(r"^L(\d+)$", vals.get("Supersedes", "L0"))
    if kind == "correct" and (not sup or not 0 < int(sup.group(1)) < n):
        errs.append(f"L-entry: log line {head.n}: entry L{n}: Supersedes must name an earlier L<m>")
        sup = None
    _update_card_supersession(n, kind, vals, log, sup)
    if kind == "idea" and vals["By"] not in ("owner", "skill"):
        errs.append(f"L-entry: log line {head.n}: entry L{n}: By: must be owner or skill")
    if kind == "idea" and vals["By"] == "skill":
        log.skill_ideas.add(n)
    return errs


def _log_head_errors(text, lines):
    raw = text.split("\n")
    errs = []
    if not re.match(r"^# Log — \S", raw[0]) or (len(raw) > 1 and raw[1].strip()):
        errs.append("L-head: the log does not open with '# Log — <endeavour title>' and one blank line")
    for ln in lines:
        if ln.kind == "heading" and ln.level == 2:
            break
        if ln.n > 1 and ln.kind not in ("blank", "comment"):
            errs.append(f"L-head: log line {ln.n}: text before the first entry")
    return errs


def parse_log(path):
    log = Log(path)
    if path is None or not path.is_file():
        return log
    return parse_log_text(log, path.read_text())


def parse_log_text(log, text):
    log.text = text
    _, lines = parse(log.text, comments=False)
    log.errs += _log_head_errors(log.text, lines)
    for k, (head, body) in enumerate(_entries(lines), 1):
        m = LOG_HEAD.match(head.text)
        if not m:
            log.errs.append(f"I7: log line {head.n}: heading does not match section 4.2: {head.text!r}")
            continue
        n = int(m.group(1))
        if n != k or n in log.ids:
            log.errs.append(f"I7: log line {head.n}: id L{n} where L{k} is next (no gap, no repeat)")
        log.ids.add(n)
        log.errs += _entry_errors(head, m, body, log)
    return log


def git_base(log):
    """Committed text of the log; "" when never committed; None when not a git repository."""
    d = log.parent
    r = subprocess.run(["git", "-C", str(d), "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    r = subprocess.run(["git", "-C", str(d), "show", f"HEAD:./{log.name}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def _endeavour_root(doc_res: Path) -> Path:
    """Return <E> holding docs/spec/ when doc is under it, otherwise doc's parent directory."""
    for a in doc_res.parents:
        if a.name == "spec" and a.parent.name == "docs":
            return a.parent.parent
    return doc_res.parent


def find_log(doc, declared):
    """Resolve declared log path relative to <E> (holding docs/spec/) or doc.parent (inside <E>), rejecting .. escapes above <E>."""
    if not declared:
        return None
    p = Path(declared)
    if p.is_absolute():
        return p
    doc_res = Path(doc).resolve()
    root = _endeavour_root(doc_res).resolve()
    doc_rel = (doc_res.parent / p).resolve()
    doc_ok = doc_rel.is_relative_to(root)
    cand = (root / p).resolve()
    root_rel = cand if cand.is_relative_to(root) else None
    if root_rel is not None and root_rel.is_file():
        return root_rel
    if doc_ok and doc_rel.is_file():
        return doc_rel
    if root_rel is not None:
        return root_rel
    return doc_rel if doc_ok else None


# ---------------------------------------------------------------- transcript (contract 9)

ASK = re.compile(r"^\*\*Question(?: (\d+) of (\d+))?:\*\*")
TURN = re.compile(r"^### T(\d+) · (owner|skill)$")
RESUME = "<!-- resume -->"
PATH_SWITCH = re.compile(r"^<!-- path:(.*)-->$")


def _fence_step(fence, ln):
    """Next fence state: None outside a fence, else (char, size)."""
    return (None if _fence_closes(ln, fence) else fence) if fence else _fence_open(ln)


def asks_in(text):
    """Ask markers of a reply outside fenced blocks: (k, m) each, (None, None) for the unnumbered form."""
    fence, out = None, []
    for ln in text.split("\n"):
        m = None if fence else ASK.match(ln)
        if m:
            out.append((None, None) if m.group(1) is None else (int(m.group(1)), int(m.group(2))))
        fence = _fence_step(fence, ln)
    return out


# ---------------------------------------------------------------- statements and sources

def statements(lines):
    """Statement lines (contract 4.3): visible text, list and table data rows outside the free sections."""
    vis = visible(lines)
    last = vis[-1] if vis else None
    for ln in vis:
        if ln.kind not in ("text", "list", "table_row") or ln.section in NO_STATEMENT or ln.text == "[OPEN]":
            continue
        if ln is last and STATUS_LINE.match(ln.text):
            continue  # the headless reply's closing line, when the reply was saved as the document
        yield ln


def markers(s):
    return {int(x) for x in re.findall(r"\[L(\d+)\]", s)}, re.findall(r"\[S(\d+)\]", s), "[ASSUMPTION]" in s


def sources_rows(lines):
    """Rows of the table in "## Sources", keyed by id; a row must sit under the table's header."""
    rows, header = {}, None
    for ln in lines:
        if ln.section != "sources" or not ln.kind.startswith("table"):
            header = None
        elif ln.kind == "table_head":
            header = [c.lower() for c in ln.cells]
        elif ln.kind == "table_row" and header:
            row = dict(zip(header, ln.cells))
            if re.match(r"^S\d+$", row.get("id", "")):
                rows[row["id"]] = row
    return rows
