"""Workflow trigger and path-filter YAML reader for merge_when_green.py.

Fails closed: any trigger path filter that cannot be read as a plain string glob
(flow lists, multiline block scalars, mapping-in-list, negation-only lists) returns
an empty filter list so is_expected() keeps the workflow expected.
"""
from __future__ import annotations

import re

_BLOCK_SCALAR_RE = re.compile(r"^[|>][1-9]?[+-]?$|^[|>][+-]?[1-9]?$")


def _strip_line_comment(raw: str) -> str:
    quote: str | None = None
    escaped = False
    for i, ch in enumerate(raw):
        if quote is not None:
            if quote == '"' and ch == "\\" and not escaped:
                escaped = True
                continue
            if ch == quote and not escaped:
                quote = None
            escaped = False
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (i == 0 or raw[i - 1].isspace()):
            return raw[:i].rstrip()
    return raw


def _strip_comments(text: str) -> str:
    out: list[str] = []
    for ln in text.splitlines():
        if ln.lstrip().startswith("#"):
            continue
        out.append(_strip_line_comment(ln))
    return "\n".join(out)


def _on_block(text: str) -> str:
    """The text of the top-level `on:` key, comments removed ('' when absent)."""
    out, inside = [], False
    for ln in _strip_comments(text).splitlines():
        if re.match(r'^["\']?on["\']?\s*:', ln):
            inside = True
        elif inside and ln.strip() and not ln[0].isspace():
            break
        if inside:
            out.append(ln)
    return "\n".join(out)


def _parse_path_item(raw: str) -> str | None:
    """Return a glob string for one `- ...` item, or None to fail closed."""
    val = raw.strip()
    if not val or _BLOCK_SCALAR_RE.match(val):
        return None
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    if val[0] in ("'", '"', "[", "{") or ": " in val or val.endswith(":"):
        return None
    return val


def _path_filters(block: str) -> list[str]:
    """Glob list under the pull_request trigger's `paths:` key; [] when none or unreadable."""
    lines_ = block.splitlines()
    for i, ln in enumerate(lines_):
        m = re.match(r"^(\s*)pull_request\s*:\s*$", ln)
        if not m:
            continue
        pats, in_paths = [], False
        for sub in lines_[i + 1 :]:
            if sub.strip() and len(sub) - len(sub.lstrip()) <= len(m.group(1)):
                break
            if re.match(r"^\s*paths\s*:\s*$", sub):
                in_paths = True
            elif re.match(r"^\s*[\w-]+\s*:", sub):
                in_paths = False
            elif in_paths and sub.strip().startswith("-"):
                item = _parse_path_item(sub.strip()[1:])
                if item is None:
                    return []
                pats.append(item)
        return pats if any(not p.startswith("!") for p in pats) else []
    return []


def _glob_match(pat: str, path: str) -> bool:
    rx = (
        re.escape(pat)
        .replace(r"\*\*/", "\x01")
        .replace(r"\*\*", "\x00")
        .replace(r"\*", "[^/]*")
        .replace("\x01", "(?:.*/)?")
        .replace("\x00", ".*")
    )
    return re.fullmatch(rx, path) is not None


def _paths_match(pats: list[str], changed: list[str]) -> bool:
    """Evaluate GitHub `paths:` patterns in order (including leading `!` negations)."""
    for path in changed:
        matched = False
        for pat in pats:
            if pat.startswith("!"):
                if matched and _glob_match(pat[1:], path):
                    matched = False
            elif not matched and _glob_match(pat, path):
                matched = True
        if matched:
            return True
    return False


def is_expected(text: str, changed: list[str]) -> bool:
    """True when a pull_request run can start for this workflow text and these changed files.
    Fails closed: a path filter that cannot be read, or an empty changed list, keeps it expected."""
    block = _on_block(text)
    if not re.search(r"\bpull_request\b", block):
        return False
    pats = _path_filters(block)
    return not pats or not changed or _paths_match(pats, changed)
