"""Frontmatter parser and top-level YAML hygiene checks for check_doc_parse.py."""
from __future__ import annotations

import re

_FM_KEY = re.compile(r'^(?:"([^"]+)"|\'([^\']+)\'|([A-Za-z0-9_-]+)):\s*(.*)$')
KEY_LINE = re.compile(r"^([A-Za-z0-9_-]+):(?:\s+(.*?))?\s*$")


def _escaped(raw: str, j: int) -> bool:
    k = j
    while k > 0 and raw[k - 1] == "\\":
        k -= 1
    return (j - k) % 2 == 1


def _strip_comment(raw: str) -> str:
    quote: str | None = None
    for i, ch in enumerate(raw):
        if quote:
            if ch == quote and (quote != '"' or not _escaped(raw, i)):
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or raw[i - 1].isspace()):
            return raw[:i]
    return raw


def _strip_yaml_comment(v: str) -> str:
    """Strip an unquoted trailing YAML comment (' #...' or leading '#...')."""
    return _strip_comment(v).strip()


def _unquote(v: str) -> str:
    v = _strip_yaml_comment(v)
    return v[1:-1] if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'" else v


def _split_flow(inner: str) -> list[str]:
    items, buf, quote = [], [], None
    for i, ch in enumerate(inner):
        if quote:
            if ch == quote and (quote != '"' or not _escaped(inner, i)):
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == ",":
            items.append("".join(buf))
            buf.clear()
            continue
        buf.append(ch)
    items.append("".join(buf))
    return [_unquote(x) for x in items if x.strip()]


def _value(v: str) -> str | list[str]:
    v = _strip_yaml_comment(v)
    if v.startswith("[") and v.endswith("]"):
        return _split_flow(v[1:-1])
    return _unquote(v)


def _flow_step(fm: dict, last: str, flow: str, ln: str) -> str | None:
    part = _strip_yaml_comment(ln)
    buf = f"{flow} {part}" if part else flow
    if part.endswith("]"):
        fm[last] = _value(buf)
        return None
    return buf


def _set_fm(fm: dict, last: str, raw_v: str) -> str | None:
    v = _strip_yaml_comment(raw_v)
    is_open = v.startswith("[") and not v.endswith("]")
    fm[last] = [] if is_open else _value(v)
    return v if is_open else None


def frontmatter(text: str) -> tuple[dict | None, int]:
    """(dict or None, index of the first body line). Block and multiline flow lists become Python lists."""
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return None, 0
    fm: dict = {}
    last: str | None = None
    flow: str | None = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return fm, i + 1
        if flow is not None and last is not None:
            flow = _flow_step(fm, last, flow, lines[i])
            continue
        m = _FM_KEY.match(lines[i])
        item = re.match(r"^\s+-\s+(.*)$", lines[i])
        if m:
            last = m.group(1) or m.group(2) or m.group(3)
            flow = _set_fm(fm, last, m.group(4))
        elif item and last:
            prev = fm[last] if isinstance(fm[last], list) else []
            fm[last] = prev + [_unquote(_strip_comment(item.group(1)))]
    return None, 0


def _bad_value(v: str) -> str | None:
    """Why a YAML parser refuses this one-line value, or None. Only the shapes a template could hold (checked with PyYAML)."""
    if not v:
        return None
    if v[0] in "\"'":
        return None if re.match(rf"^{v[0]}.*?{v[0]}(\s+#.*)?$", v) else "an unclosed quote"
    v = re.sub(r"\s+#.*$", "", v)
    if v[0] == "[":
        return None if v.endswith("]") else "an unclosed list"
    if v[0] in "@\x60":
        return "a value that opens with a reserved character; quote it"
    if v[0] in "{|>&*!%#":
        return None
    return "an unquoted ': '; quote the value" if ": " in v or v.endswith(":") else None


def frontmatter_errors(text: str) -> list[str]:
    """Front matter lines a YAML parser refuses (shapes measured with PyYAML): a plain value holding ': ', an unclosed
    quote or flow list, a tab indent, a reserved opening character, or an unclosed '---' block. List items and block
    scalars are accepted unread. A repeated key is not refused: PyYAML reads it."""
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return []
    errs, closed = [], False
    for i in range(1, len(lines)):
        ln = lines[i]
        if ln.strip() == "---":
            closed = True
            break
        key = KEY_LINE.match(ln)
        if ln.startswith("\t") or re.match(r" *\t", ln):
            errs.append(f"S-frontmatter: line {i + 1}: a tab indents the line, which YAML refuses; use spaces")
            continue
        if not key:
            continue
        why, name = _bad_value(key.group(2) or ""), f"value of {key.group(1)}"
        if why and why.startswith("an unclosed") and i + 1 < len(lines) and re.match(r"^\s+\S", lines[i + 1]):
            continue
        if why:
            errs.append(f"S-frontmatter: line {i + 1}: {name} is not valid YAML ({why})")
    if not closed:
        errs.append("S-frontmatter: line 1: frontmatter block is not closed by '---'")
    return errs


def fm_str(fm: dict | None, key: str) -> str:
    v = (fm or {}).get(key, "")
    return v if isinstance(v, str) else ""
