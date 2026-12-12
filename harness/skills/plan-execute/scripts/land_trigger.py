#!/usr/bin/env python3
"""land_trigger.py — the strict workflow trigger reader land_lane uses (plan-isolation-contract.md §19.1).

`read_trigger` accepts only plain shapes and raises `Unsupported` on anything else;
`trigger_verdict` applies GitHub's rules to what it accepted. It also loads the merge
helper, unchanged, for the glob match here and for land_lane's cross-check.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path


def _load_merge_helper():
    """`scripts/merge_when_green.py` at the root of this checkout (or of the deployed ~/.claude)."""
    path = Path(__file__).resolve().parents[3] / "scripts" / "merge_when_green.py"
    spec = importlib.util.spec_from_file_location("_merge_when_green_for_land_lane", path)
    if spec is None or spec.loader is None:  # pragma: no cover - a broken install
        raise ImportError(f"land_lane: cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_MWG = _load_merge_helper()


class Unsupported(Exception):
    """A trigger shape the strict reader cannot read with certainty; `classify` parks on it."""


_TOP_ON_RX = re.compile(r"""^(?:on|'on'|"on")\s*:(.*)$""")
_EVENT_RX = re.compile(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$")
_FILTER_RX = re.compile(r"^(paths|paths-ignore|branches|branches-ignore|types)\s*:\s*(.*)$")
_LIST_RX = re.compile(r"^\[([^\[\]]*)\]$")
_ITEM_RX = re.compile(r"^-\s+(.+)$")
_WORDS_RX = re.compile(r"^\[\s*[\w-]+(?:\s*,\s*[\w-]+)*\s*\]$")
_PATH_RX = re.compile(r"^!?[A-Za-z0-9._/*-]+$")
_NAME_RX = re.compile(r"^[A-Za-z0-9._/-]+$")
# A line that surely leaves nothing open: a plain or one-line-quoted key, and a value that is empty,
# plain, wholly quoted, or a one-line list without quotes. No escape in a key, no block scalar.
_CLOSED_RX = re.compile(r"""^(?:---\s*$|\s*(?:-\s+)?(?:(?:[\w.-]+|"[\w.-]+"|'[\w.-]+')\s*:(?=\s|$)|(?<=-\s))"""
                        r"""\s*(?:[^\s"'\[\]{}&*!|>?%@`#,][^#]*?|"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|\[[^\[\]{}"']*\]|\{\})?"""
                        r"""\s*(?:(?<=\s)#.*)?$)""")
NEEDED_TYPES = frozenset({"opened", "synchronize"})  # the land opens a pull request, a repair pushes to it


def _indent(ln):
    body = ln.lstrip(" ")
    if body[:1].isspace():
        raise Unsupported("tab or odd whitespace in indentation")
    return len(ln) - len(body)


def _item(raw, path):
    """One `- value` of a block list: plain, or wholly inside one pair of quotes with none inside."""
    v = raw.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1]
        if "'" in v or '"' in v or "\\" in v:
            raise Unsupported(f"quoted value: {raw.strip()}")
    elif v.startswith(("*", "!")):
        raise Unsupported(f"unquoted value starting with * or !: {raw.strip()}")
    if path:
        body = v[1:] if v.startswith("!") else v
        ok = bool(body) and _PATH_RX.match(v) and not body.startswith("/") and not body.endswith("/")
    else:
        ok = _NAME_RX.match(v)
    if not ok:
        raise Unsupported(f"pattern not read: {raw.strip()}")
    return v


def _filters(body):
    """{filter key: [values]} under `pull_request:`; block lists, or a one-line plain-name list of branches/types."""
    if not body:
        return {}
    key_at, out, key = _indent(body[0]), {}, None
    item_at = None
    for ln in body:
        at, text = _indent(ln), ln.strip()
        if at == key_at:
            m = _FILTER_RX.match(text)
            if not m or m.group(1) in out:
                raise Unsupported(f"filter line not read: {text}")
            key, item_at = m.group(1), None
            out[key] = []
            if m.group(2):
                flow = _LIST_RX.match(m.group(2))
                if not flow or key not in ("branches", "branches-ignore", "types"):
                    raise Unsupported(f"filter line not read: {text}")
                out[key] = [_item(v, False) for v in flow.group(1).split(",")]
                key = None  # the list is closed: an item line under it is not read
            continue
        m = _ITEM_RX.match(text)
        if at < key_at or key is None or not m or (item_at is not None and at != item_at):
            raise Unsupported(f"filter line not read: {text}")
        item_at = at
        val = _item(m.group(1), key.startswith("paths"))
        if key == "paths-ignore" and val.startswith("!"):
            raise Unsupported(f"negated pattern in paths-ignore: {text}")
        out[key].append(val)
    if any(not v for v in out.values()) or {"paths", "paths-ignore"} <= out.keys() \
            or {"branches", "branches-ignore"} <= out.keys():
        raise Unsupported("empty or conflicting filter lists")
    if "paths" in out and not any(not p.startswith("!") for p in out["paths"]):
        raise Unsupported("paths filter has only negated patterns")
    return out


def _on_value(text):
    """(inline value, block lines) of the one top-level `on:` key; None when no pull_request
    event can be there. Raises Unsupported when there is no single such key."""
    lines_ = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    starts = [i for i, ln in enumerate(lines_) if _TOP_ON_RX.match(ln)]
    if len(starts) != 1:
        if not starts and "pull_request" not in text:
            return None
        raise Unsupported("no single top-level on: key")
    i = starts[0]
    # An open quote or bracket, or an escaped key, above the line could make it a nested line
    # and not the root `on:` key GitHub reads.
    if not all(_CLOSED_RX.match(ln) for ln in lines_[:i]) and ("pull_request" in text or "\\" in text):
        raise Unsupported("cannot tell that on: is a root key")
    end = next((j for j in range(i + 1, len(lines_)) if not lines_[j][0].isspace()), len(lines_))
    inline, block = lines_[i].split(":", 1)[1].strip(), lines_[i + 1:end]  # no colon fits in the key
    whole = inline + "\n" + "\n".join(block)
    if "pull_request" not in whole and "*" not in whole and "\\" not in whole:
        return None  # no event of that name can hide in it (no alias, no escape)
    return inline, block


def _inline_events(inline, block):
    """The event names of a one-line `on:` value: a plain word or a one-line list of words."""
    if block or "#" in inline:
        raise Unsupported("inline on: value with more lines")
    if re.fullmatch(r"[\w-]+", inline):
        return [inline]
    if _WORDS_RX.match(inline):
        return [w.strip() for w in inline[1:-1].split(",")]
    raise Unsupported(f"on: value not read: {inline}")


def _pull_request_body(block):
    """The lines under `pull_request:` in a block-mapping `on:`; None when it is not a key there."""
    event_at, found, current, body = _indent(block[0]), False, None, []
    for ln in block:
        at = _indent(ln)
        if at > event_at:
            if current == "pull_request":
                body.append(ln)
            continue
        m = _EVENT_RX.match(ln.strip())
        if at < event_at or not m:
            raise Unsupported(f"on: line not read: {ln.strip()}")
        current = m.group(1)
        if current == "pull_request":
            if found or m.group(2):
                raise Unsupported(f"pull_request line not read: {ln.strip()}")
            found = True
    return body if found else None


def read_trigger(text):
    """None when the workflow has no pull_request trigger, else its filters ({} for none).
    Strict: only plain shapes are read; anything else raises Unsupported, never a guess."""
    value = _on_value(text)
    if value is None:
        return None
    inline, block = value
    if inline:
        return {} if "pull_request" in _inline_events(inline, block) else None
    body = _pull_request_body(block)
    return None if body is None else _filters(body)


def trigger_verdict(filters, changed, target):
    """'runs' or 'skips' for a pull request into `target` with these changed files (GitHub's
    rules for the plain shapes read_trigger accepts); raises Unsupported when it cannot tell."""
    types = filters.get("types")
    if types is not None and not NEEDED_TYPES <= set(types):
        raise Unsupported(f"types without opened and synchronize: {types}")
    if ("branches" in filters or "branches-ignore" in filters) and target is None:
        raise Unsupported("target-branch-unknown")
    if "branches" in filters and target not in filters["branches"]:
        return "skips"
    if target in filters.get("branches-ignore", []):
        return "skips"
    if ("paths" in filters or "paths-ignore" in filters) and not changed:
        raise Unsupported("path filter and no changed files")
    if "paths" in filters:
        return "runs" if _MWG._paths_match(filters["paths"], changed) else "skips"
    if "paths-ignore" in filters:
        left = [f for f in changed if not any(_MWG._glob_match(p, f) for p in filters["paths-ignore"])]
        return "runs" if left else "skips"
    return "runs"
