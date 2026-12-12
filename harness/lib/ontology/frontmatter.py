"""Minimal stdlib-only YAML frontmatter parser for Gearbox runtime guards."""
from __future__ import annotations

import re
from typing import Any

_KEY_LINE_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(.*)$")
_INT_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d+$")


def _f(code: str, path: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "path": path, "message": message, **extra}


def _strip_yaml_comment(raw: str) -> str:
    """Strip a trailing YAML '# comment' outside single or double quotes."""
    quote: str | None = None
    i, n = 0, len(raw)
    while i < n:
        ch = raw[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if quote == "'" and ch == "'" and i + 1 < n and raw[i + 1] == "'":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ('"', "'"):
            quote = ch
        elif ch == "#" and (i == 0 or raw[i - 1].isspace()):
            return raw[:i].rstrip()
        i += 1
    return raw.rstrip()


def _parse_scalar(raw: str) -> tuple[Any, str | None]:
    val = raw.strip()
    if not val:
        return "", None
    if val[0] in ("|", ">", "&", "*", "{") or val.startswith("!!"):
        return None, f"unsupported frontmatter scalar construct: {val}"
    if val[0] in ('"', "'"):
        if len(val) >= 2 and val[-1] == val[0]:
            return val[1:-1], None
        return None, f"unsupported frontmatter unclosed quote: {val}"
    low = val.lower()
    if low in ("null", "~", "true", "false"):
        return (None, None) if low in ("null", "~") else (low == "true", None)
    if _INT_RE.match(val):
        return int(val), None
    if _FLOAT_RE.match(val):
        return float(val), None
    return val, None


def _parse_inline_list(raw: str) -> tuple[list[Any] | None, str | None]:
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return [], None
    items: list[Any] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in inner:
        if quote:
            buf.append(ch)
            quote = None if ch == quote else quote
        elif ch in ('"', "'"):
            quote = ch
            buf.append(ch)
        elif ch in ("[", "{"):
            return None, f"unsupported frontmatter nested inline collection: {raw}"
        elif ch == ",":
            parsed, err = _parse_scalar("".join(buf))
            if err:
                return None, err
            items.append(parsed)
            buf = []
        else:
            buf.append(ch)
    if quote is not None:
        return None, f"unsupported frontmatter unclosed quote in list: {raw}"
    parsed, err = _parse_scalar("".join(buf))
    return (None, err) if err else ([*items, parsed], None)


def _extract_frontmatter_lines(text: str) -> tuple[list[str] | None, list[dict[str, Any]]]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, [_f("missing_frontmatter", "$", "Missing opening '---' frontmatter delimiter")]
    end = next((i for i in range(1, len(lines)) if lines[i].strip() in ("---", "...")), None)
    if end is None:
        return None, [_f("unsupported_frontmatter", "$", "Unsupported frontmatter: unclosed '---' block")]
    return lines[1:end], []


def _parse_fm_key_line(raw_line: str, line_no: int, data: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    match = _KEY_LINE_RE.match(raw_line)
    if not match:
        return None, _f("unsupported_frontmatter", f"line:{line_no}", f"Unsupported frontmatter syntax at line {line_no}")
    key = match.group(1)
    rest = _strip_yaml_comment(match.group(2)).strip()
    if not rest:
        data[key] = None
        return key, None
    if rest.startswith("["):
        if not rest.endswith("]"):
            return None, _f("unsupported_frontmatter", key, "Unsupported frontmatter multiline inline list")
        parsed_list, err = _parse_inline_list(rest)
        if err or parsed_list is None:
            return None, _f("unsupported_frontmatter", key, err or "Unsupported frontmatter inline list")
        data[key] = parsed_list
        return None, None
    val, err = _parse_scalar(rest)
    if err:
        return None, _f("unsupported_frontmatter", key, err)
    data[key] = val
    return None, None


def _parse_block_list_item(stripped: str, line_no: int, key: str, data: dict[str, Any]) -> dict[str, Any] | None:
    raw_item = _strip_yaml_comment(stripped[2:] if stripped.startswith("- ") else "").strip()
    if not raw_item:
        item_val: Any = None
    else:
        item_val, err = _parse_scalar(raw_item)
        if err:
            return _f("unsupported_frontmatter", f"line:{line_no}", err)
    if data.get(key) is None:
        data[key] = []
    data[key].append(item_val)
    return None


def parse_frontmatter(text: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Parse minimal YAML frontmatter (scalars, inline [a, b] lists, indented/unindented block - lists)."""
    fm_lines, errs = _extract_frontmatter_lines(text)
    if errs or fm_lines is None:
        return None, errs
    data: dict[str, Any] = {}
    current_list_key: str | None = None
    for line_no, raw_line in enumerate(fm_lines, 2):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        is_list_item = stripped == "-" or stripped.startswith("- ")
        if is_list_item:
            if current_list_key is None:
                return None, [_f("unsupported_frontmatter", f"line:{line_no}", f"Unsupported frontmatter list item without key at line {line_no}")]
            err_finding = _parse_block_list_item(stripped, line_no, current_list_key, data)
            if err_finding is not None:
                return None, [err_finding]
            continue
        if raw_line.startswith((" ", "\t")):
            return None, [_f("unsupported_frontmatter", f"line:{line_no}", f"Unsupported frontmatter nested or indented construct at line {line_no}")]
        current_list_key, err_finding = _parse_fm_key_line(raw_line, line_no, data)
        if err_finding is not None:
            return None, [err_finding]
    return data, []
