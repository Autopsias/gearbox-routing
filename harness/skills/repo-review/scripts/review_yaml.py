#!/usr/bin/env python3
"""review_yaml.py — strict, fail-closed stdlib YAML subset parser.

Supports block/flow mappings, block/flow sequences (including multiline flow
collections), block scalars, comments, blank lines, and single-document
`---`/`...` markers. Raises YamlParseError on unsupported or malformed syntax
(unbalanced/mismatched brackets, unclosed quotes, tab indentation, duplicate
keys, anchors/aliases/tags, merge keys, stray lines, multiple documents, or
unconsumed tokens) so policy exclusions can never be silently discarded.
"""
from __future__ import annotations

import re
from typing import Any

_BLOCK_SCALAR_RX = re.compile(r"^[|>][+-]?[1-9]?$")
_MATCHING_CLOSE: dict[str, str] = {"[": "]", "{": "}"}
_UNSUPPORTED_PREFIXES: tuple[str, ...] = ("&", "*", "!")
_DOUBLE_ESCAPES: dict[str, str] = {
    "0": "\x00", "a": "\x07", "b": "\x08", "t": "\t", "\t": "\t",
    "n": "\n", "v": "\x0b", "f": "\x0c", "r": "\r", "e": "\x1b",
    " ": " ", '"': '"', "/": "/", "\\": "\\",
    "N": "\x85", "_": "\xa0", "L": "\u2028", "P": "\u2029",
}
_HEX_ESCAPE_WIDTH: dict[str, int] = {"x": 2, "u": 4, "U": 8}
_HEX_DIGITS: frozenset[str] = frozenset("0123456789abcdefABCDEF")
MAX_NESTING_DEPTH = 64


class YamlParseError(ValueError):
    """Raised when YAML input is malformed or uses unsupported syntax."""


def _decode_hex_escape(s: str, start: int, width: int) -> str:
    hex_part = s[start : start + width]
    if len(hex_part) != width or any(ch not in _HEX_DIGITS for ch in hex_part):
        raise YamlParseError("invalid hex escape in double-quoted scalar")
    cp = int(hex_part, 16)
    if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
        raise YamlParseError("invalid Unicode escape in double-quoted scalar")
    return chr(cp)


def _decode_double_quoted(s: str) -> str:
    out: list[str] = []
    idx, length = 1, len(s)
    while idx < length:
        ch = s[idx]
        if ch == '"':
            if idx + 1 != length:
                raise YamlParseError("trailing content after double-quoted scalar")
            return "".join(out)
        if ch != "\\":
            out.append(ch)
            idx += 1
            continue
        if idx + 1 >= length:
            raise YamlParseError("unclosed quoted scalar")
        esc = s[idx + 1]
        if esc in _DOUBLE_ESCAPES:
            out.append(_DOUBLE_ESCAPES[esc])
            idx += 2
        elif esc in _HEX_ESCAPE_WIDTH:
            width = _HEX_ESCAPE_WIDTH[esc]
            out.append(_decode_hex_escape(s, idx + 2, width))
            idx += 2 + width
        else:
            raise YamlParseError("unsupported escape in double-quoted scalar")
    raise YamlParseError("unclosed quoted scalar")


def _decode_single_quoted(s: str) -> str:
    out: list[str] = []
    idx, length = 1, len(s)
    while idx < length:
        ch = s[idx]
        if ch != "'":
            out.append(ch)
            idx += 1
        elif idx + 1 < length and s[idx + 1] == "'":
            out.append("'")
            idx += 2
        elif idx + 1 == length:
            return "".join(out)
        else:
            raise YamlParseError("trailing content after single-quoted scalar")
    raise YamlParseError("unclosed quoted scalar")


def _unquote(value: str) -> tuple[str, bool]:
    s = value.strip()
    if s.startswith('"'):
        return _decode_double_quoted(s), True
    if s.startswith("'"):
        return _decode_single_quoted(s), True
    return s, False


def _advance_quote(
    text: str, idx: int, in_single: bool, in_double: bool, escaped: bool
) -> tuple[bool, bool, bool, bool]:
    ch = text[idx]
    if escaped:
        return in_single, in_double, False, True
    if ch == "\\" and in_double:
        return in_single, in_double, True, True
    if ch == "'" and not in_double:
        if in_single:
            if idx + 1 < len(text) and text[idx + 1] == "'":
                return True, False, True, True
            return False, False, False, True
        if idx == 0 or text[idx - 1].isspace() or text[idx - 1] in "[{,:":
            return True, False, False, True
        return False, False, False, False
    if ch == '"' and not in_single:
        if in_double:
            return False, False, False, True
        if idx == 0 or text[idx - 1].isspace() or text[idx - 1] in "[{,:":
            return False, True, False, True
        return False, False, False, False
    return in_single, in_double, False, (in_single or in_double)


def _strip_comment_checked(line: str, line_no: int) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        in_single, in_double, escaped, inside = _advance_quote(
            line, idx, in_single, in_double, escaped
        )
        if not inside and ch == "#" and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx]
    if in_single or in_double or escaped:
        raise YamlParseError(f"unclosed quote on line {line_no}")
    return line


def _update_bracket_stack(text: str, stack: list[str], line_no: int) -> None:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(text):
        in_single, in_double, escaped, inside = _advance_quote(
            text, idx, in_single, in_double, escaped
        )
        if inside:
            continue
        if ch in _MATCHING_CLOSE:
            stack.append(_MATCHING_CLOSE[ch])
        elif ch in ("]", "}"):
            if not stack or stack[-1] != ch:
                raise YamlParseError(f"unexpected '{ch}' on line {line_no}")
            stack.pop()


def _find_matching_close(text: str) -> int:
    expected = _MATCHING_CLOSE[text[0]]
    stack = [expected]
    in_single = False
    in_double = False
    escaped = False
    for idx in range(1, len(text)):
        ch = text[idx]
        in_single, in_double, escaped, inside = _advance_quote(
            text, idx, in_single, in_double, escaped
        )
        if inside:
            continue
        if ch in _MATCHING_CLOSE:
            stack.append(_MATCHING_CLOSE[ch])
        elif ch in ("]", "}"):
            if not stack or stack[-1] != ch:
                raise YamlParseError(f"mismatched '{ch}' in flow collection")
            stack.pop()
            if not stack:
                return idx
    raise YamlParseError("unclosed flow collection")


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(text):
        in_single, in_double, escaped, inside = _advance_quote(
            text, idx, in_single, in_double, escaped
        )
        if inside:
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            if depth == 0:
                raise YamlParseError(f"unexpected '{ch}' in flow collection")
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:idx])
            start = idx + 1
    if in_single or in_double or depth != 0:
        raise YamlParseError("unclosed flow collection")
    tail = text[start:]
    if tail.strip():
        parts.append(tail)
    return parts


def _find_key_sep(text: str, *, allow_quoted_tight: bool = False) -> int:
    depth = 0
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(text):
        in_single, in_double, escaped, inside = _advance_quote(
            text, idx, in_single, in_double, escaped
        )
        if inside:
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]" and depth > 0:
            depth -= 1
        elif ch == ":" and depth == 0:
            if idx + 1 == len(text) or text[idx + 1].isspace():
                return idx
            if allow_quoted_tight and idx > 0 and text[idx - 1] in ("'", '"'):
                return idx
    return -1


def _parse_key(raw_key: str) -> str:
    key, quoted = _unquote(raw_key)
    if not key and not quoted:
        raise YamlParseError("empty mapping key")
    if not quoted and key == "<<":
        raise YamlParseError("YAML merge keys are not supported")
    if not quoted and key.startswith(_UNSUPPORTED_PREFIXES):
        raise YamlParseError("YAML anchors, aliases, and tags are not supported")
    return key


def _parse_flow_map(inner: str, depth: int = 0) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in _split_top_level(inner, ","):
        if not item.strip():
            raise YamlParseError("empty entry in flow mapping")
        sep = _find_key_sep(item, allow_quoted_tight=True)
        if sep < 0:
            raise YamlParseError("missing ':' in flow mapping entry")
        k = _parse_key(item[:sep])
        if k in out:
            raise YamlParseError(f"duplicate key '{k}' in flow mapping")
        out[k] = _parse_flow_value(item[sep + 1 :], depth + 1)
    return out


def _parse_flow_seq(inner: str, depth: int = 0) -> list[Any]:
    out: list[Any] = []
    for item in _split_top_level(inner, ","):
        if not item.strip():
            raise YamlParseError("empty entry in flow sequence")
        out.append(_parse_flow_value(item, depth + 1))
    return out


def _parse_flow_value(raw: str, depth: int = 0) -> Any:
    if depth > MAX_NESTING_DEPTH:
        raise YamlParseError("YAML nesting depth limit exceeded")
    s = raw.strip()
    if not s:
        return None
    if s[0] in ("{", "["):
        close_idx = _find_matching_close(s)
        if close_idx != len(s) - 1:
            raise YamlParseError("trailing content after flow collection")
        inner = s[1:close_idx]
        return _parse_flow_map(inner, depth + 1) if s[0] == "{" else _parse_flow_seq(inner, depth + 1)
    val, quoted = _unquote(s)
    if not quoted:
        if val in ("null", "~"):
            return None
        if val.startswith(_UNSUPPORTED_PREFIXES):
            raise YamlParseError("YAML anchors, aliases, and tags are not supported")
        if val[0] in ("]", "}"):
            raise YamlParseError(f"unexpected '{val[0]}' scalar")
    return val


def _is_seq_line(text: str) -> bool:
    return text == "-" or text.startswith("- ")


def _consume_block_scalar(
    raw_lines: list[str], start_idx: int, parent_indent: int, header: str
) -> tuple[str, int]:
    collected: list[str] = []
    block_indent: int | None = None
    idx = start_idx
    while idx < len(raw_lines):
        raw = raw_lines[idx].rstrip("\r\n")
        if not raw.strip():
            collected.append("")
            idx += 1
            continue
        lead = raw[: len(raw) - len(raw.lstrip(" \t"))]
        if "\t" in lead:
            raise YamlParseError(f"tab indentation on line {idx + 1}")
        indent = len(lead)
        if indent <= parent_indent:
            break
        if block_indent is None:
            block_indent = indent
        collected.append(raw[min(indent, block_indent) :])
        idx += 1
    while collected and collected[-1] == "":
        collected.pop()
    joiner = " " if header.startswith(">") else "\n"
    return joiner.join(collected), idx


def _join_flow_continuation(
    raw_lines: list[str], idx: int, first: str, line_no: int
) -> tuple[str, int]:
    stack: list[str] = []
    _update_bracket_stack(first, stack, line_no)
    parts = [first]
    while stack:
        if idx >= len(raw_lines):
            raise YamlParseError(f"unclosed flow collection started on line {line_no}")
        cont_no = idx + 1
        cont_raw = raw_lines[idx].rstrip("\r\n")
        idx += 1
        cont_clean = _strip_comment_checked(cont_raw, cont_no).strip()
        if not cont_clean:
            continue
        _update_bracket_stack(cont_clean, stack, cont_no)
        parts.append(cont_clean)
    return " ".join(parts), idx


def _maybe_block_scalar(
    raw_lines: list[str], idx: int, indent: int, joined: str
) -> tuple[str | None, int]:
    if _is_seq_line(joined):
        return None, idx
    sep = _find_key_sep(joined)
    if sep >= 0:
        rhs = joined[sep + 1 :].strip()
        if _BLOCK_SCALAR_RX.match(rhs):
            return _consume_block_scalar(raw_lines, idx, indent, rhs)
    return None, idx


def _tokenize_yaml_lines(text: str) -> list[tuple[int, str, str | None, int]]:
    """Return list of (indent, content, block_scalar_value, line_no)."""
    raw_lines = text.removeprefix("\ufeff").splitlines()
    tokens: list[tuple[int, str, str | None, int]] = []
    saw_doc_end = False
    idx = 0
    while idx < len(raw_lines):
        line_no = idx + 1
        raw = raw_lines[idx].rstrip("\r\n")
        idx += 1
        lead = raw[: len(raw) - len(raw.lstrip(" \t"))]
        if "\t" in lead:
            raise YamlParseError(f"tab indentation on line {line_no}")
        cleaned = _strip_comment_checked(raw, line_no).rstrip()
        stripped = cleaned.lstrip(" ")
        if not stripped:
            continue
        indent = len(cleaned) - len(stripped)
        if indent == 0 and stripped in ("---", "..."):
            if stripped == "---" and (tokens or saw_doc_end):
                raise YamlParseError("multiple YAML documents are not supported")
            saw_doc_end = saw_doc_end or (stripped == "...")
            continue
        if indent == 0 and stripped.startswith(("--- ", "---\t", "... ", "...\t")):
            raise YamlParseError("inline content on YAML document marker is not supported")
        if saw_doc_end:
            raise YamlParseError("content after YAML document end marker")
        joined, idx = _join_flow_continuation(raw_lines, idx, stripped, line_no)
        scalar_val, idx = _maybe_block_scalar(raw_lines, idx, indent, joined)
        tokens.append((indent, joined, scalar_val, line_no))
    return tokens


Token = tuple[int, str, str | None, int]


def _parse_block_seq(
    tokens: list[Token], idx: int, base_indent: int, depth: int = 0
) -> tuple[list[Any], int]:
    if depth > MAX_NESTING_DEPTH:
        raise YamlParseError("YAML nesting depth limit exceeded")
    items: list[Any] = []
    while idx < len(tokens) and tokens[idx][0] == base_indent and _is_seq_line(tokens[idx][1]):
        rest = tokens[idx][1][1:].strip()
        line_no = tokens[idx][3]
        idx += 1
        if rest:
            sep = _find_key_sep(rest)
            if sep >= 0 and not rest.startswith(("{", "[")):
                k = _parse_key(rest[:sep])
                v_str = rest[sep + 1 :].strip()
                row: dict[str, Any] = {k: _parse_flow_value(v_str, depth + 1) if v_str else None}
                if idx < len(tokens) and tokens[idx][0] > base_indent:
                    extra, idx = _parse_block_map(tokens, idx, tokens[idx][0], depth + 1)
                    for ek, ev in extra.items():
                        if ek in row:
                            raise YamlParseError(f"duplicate key '{ek}' near line {line_no}")
                        row[ek] = ev
                items.append(row)
            else:
                items.append(_parse_flow_value(rest, depth + 1))
        elif idx < len(tokens) and tokens[idx][0] > base_indent:
            child, idx = _parse_block(tokens, idx, tokens[idx][0], depth + 1)
            items.append(child)
        else:
            items.append(None)
    return items, idx


def _parse_block_map(
    tokens: list[Token], idx: int, base_indent: int, depth: int = 0
) -> tuple[dict[str, Any], int]:
    if depth > MAX_NESTING_DEPTH:
        raise YamlParseError("YAML nesting depth limit exceeded")
    mapping: dict[str, Any] = {}
    while idx < len(tokens) and tokens[idx][0] == base_indent:
        _, cur, scalar_val, line_no = tokens[idx]
        if _is_seq_line(cur):
            break
        sep = _find_key_sep(cur)
        if sep < 0:
            raise YamlParseError(f"expected mapping entry on line {line_no}")
        key = _parse_key(cur[:sep])
        if key in mapping:
            raise YamlParseError(f"duplicate key '{key}' on line {line_no}")
        val_str = cur[sep + 1 :].strip()
        idx += 1
        if scalar_val is not None:
            mapping[key] = scalar_val
            continue
        if val_str:
            mapping[key] = _parse_flow_value(val_str, depth + 1)
            continue
        if idx < len(tokens):
            nxt_indent, nxt_text, _, _ = tokens[idx]
            if nxt_indent > base_indent:
                mapping[key], idx = _parse_block(tokens, idx, nxt_indent, depth + 1)
                continue
            if nxt_indent == base_indent and _is_seq_line(nxt_text):
                mapping[key], idx = _parse_block_seq(tokens, idx, nxt_indent, depth + 1)
                continue
        mapping[key] = None
    return mapping, idx


def _parse_block(tokens: list[Token], idx: int, base_indent: int, depth: int = 0) -> tuple[Any, int]:
    if depth > MAX_NESTING_DEPTH:
        raise YamlParseError("YAML nesting depth limit exceeded")
    if idx >= len(tokens):
        return None, idx
    if _is_seq_line(tokens[idx][1]):
        return _parse_block_seq(tokens, idx, base_indent, depth + 1)
    return _parse_block_map(tokens, idx, base_indent, depth + 1)


def parse_yaml_subset(text: str) -> dict[str, Any]:
    """Parse a YAML mapping strictly; raise YamlParseError on malformed input."""
    tokens = _tokenize_yaml_lines(text)
    if not tokens:
        return {}
    if tokens[0][0] != 0:
        raise YamlParseError("unexpected indentation on first YAML entry")
    root, end_idx = _parse_block(tokens, 0, 0)
    if end_idx != len(tokens):
        raise YamlParseError(f"unconsumed YAML token on line {tokens[end_idx][3]}")
    if not isinstance(root, dict):
        raise YamlParseError("YAML root must be a mapping")
    return root
