#!/usr/bin/env python3
"""review_findings_plan_index.py — status classification and `_plans_index.md` parsing.

Stdlib-only. Parses Markdown tables (header-aware column mapping with status
checked strictly on the status column) and bullet entries (strikethrough or
trailing metadata after the plan link) in `_plans_index.md`. Only a structured
`covers`/`issues` column populates `explicit_ids`; prose stays in `index_text`.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Sequence

import review_packet_fs as rpf

MAX_PLAN_FILE_BYTES = 1_048_576
INACTIVE_STATUSES: frozenset[str] = frozenset({
    "complete", "completed", "done", "finished", "archived", "cancelled", "canceled",
    "closed", "superseded", "abandoned", "obsolete", "retired", "dropped",
})
INACTIVE_ITEM_STATUSES: frozenset[str] = INACTIVE_STATUSES | frozenset({
    "skipped", "deferred", "wontfix", "out_of_scope",
})

_STATUS_PREFIX_RE = re.compile(r"^(?:status|state)\s*[:=]\s*", re.IGNORECASE)
_STATUS_HEAD_SPLIT_RE = re.compile(r"[\s(),:;—–|/]+")
_LEADING_NON_ALNUM_RE = re.compile(r"^[^a-zA-Z0-9]+")
_TRAILING_NON_ALNUM_RE = re.compile(r"[^a-zA-Z0-9]+$")
_META_SEG_SPLIT_RE = re.compile(r"[·—–|,;:]|\s+-\s+")
_BRACKET_TAG_RE = re.compile(r"\(([^()]+)\)|\[([^\[\]]+)\]")
_STRICT_ISSUE_ID_RE = re.compile(r"^(?:RR-[0-9a-fA-F]{1,64}|[A-Z][A-Z0-9_]*-[0-9]+)$")
_EMPTY_COVERS_MARKERS: frozenset[str] = frozenset({"", "-", "—", "–", "none", "n/a"})
_HEADING_RE = re.compile(r"^#{1,6}\s+(?P<text>.+?)\s*$")
_BULLET_RE = re.compile(r"^[-*]\s+(?P<body>.+)$")
_CHECKBOX_DONE_RE = re.compile(r"^\[[xX]\]\s+")
_LEADING_BADGE_RE = re.compile(r"^\[([^\]]+)\](?!\()\s+")
_MD_LINK_TITLE_RE = re.compile(r"\[([^\]]+)\]\(_plans/[a-zA-Z0-9._-]+/?[^)]*\)")
_STRIKE_TITLE_RE = re.compile(r"^~~([^~]+)~~")
_SLUG_RE = re.compile(r"_plans/([a-zA-Z0-9._-]+)/?(?:PLAN\.html)?")
_COL_SLUG = frozenset({"slug", "plan", "path", "dir", "directory"})
_COL_TITLE = frozenset({"title", "name", "summary", "description"})
_COL_STATUS = frozenset({"status", "state"})
_COL_COVERS = frozenset({
    "covers", "issues", "issue", "issue_ids", "covers_issues", "covered_issues", "findings", "covers_findings",
})


def is_inactive_status(raw: Any, *, item_level: bool = False) -> bool:
    """Return True when a status field value denotes an inactive plan or item."""
    if not isinstance(raw, str):
        return False
    cleaned = _TRAILING_NON_ALNUM_RE.sub("", _LEADING_NON_ALNUM_RE.sub("", raw.strip())).lower()
    if not cleaned:
        return False
    cleaned = _STATUS_PREFIX_RE.sub("", cleaned, count=1)
    cleaned = _TRAILING_NON_ALNUM_RE.sub("", _LEADING_NON_ALNUM_RE.sub("", cleaned.strip())).lower()
    if not cleaned:
        return False
    target = INACTIVE_ITEM_STATUSES if item_level else INACTIVE_STATUSES
    if cleaned in target:
        return True
    head = _STATUS_HEAD_SPLIT_RE.split(cleaned, maxsplit=1)[0]
    return head in target


def _has_inactive_metadata(text: str) -> bool:
    """Return True when any status metadata segment or bracketed tag starts with an inactive status."""
    if not text.strip():
        return False
    candidates: list[str] = list(_META_SEG_SPLIT_RE.split(text))
    for m in _BRACKET_TAG_RE.finditer(text):
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        candidates.append(inner)
        candidates.extend(_META_SEG_SPLIT_RE.split(inner))
    return any(seg.strip() and is_inactive_status(seg) for seg in candidates)


def extract_str_list(obj: Mapping[str, Any], keys: Sequence[str], *, strip_items: bool = True) -> list[str]:
    """Collect non-whitespace strings from string or list-of-string fields."""
    out: list[str] = []
    for key in keys:
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            out.append(val.strip() if strip_items else val)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    out.append(item.strip() if strip_items else item)
    return out


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_separator_row(cells: Sequence[str]) -> bool:
    return bool(cells) and all(bool(c) and set(c.replace("-", "").replace(":", "").strip()) == set() for c in cells)


def _header_col_map(cells: Sequence[str]) -> dict[str, int]:
    col_map: dict[str, int] = {}
    for idx, cell in enumerate(cells):
        norm = cell.strip().strip("*_`").strip().lower().replace(" ", "_")
        if norm in _COL_SLUG and "slug" not in col_map:
            col_map["slug"] = idx
        elif norm in _COL_TITLE and "title" not in col_map:
            col_map["title"] = idx
        elif norm in _COL_STATUS and "status" not in col_map:
            col_map["status"] = idx
        elif norm in _COL_COVERS and "covers" not in col_map:
            col_map["covers"] = idx
    return col_map


def _parse_covers_cell(cell: str) -> list[str]:
    """Parse a Covers cell only when the entire cell is a comma/semicolon list of strict issue IDs."""
    stripped = cell.strip()
    if stripped.lower() in _EMPTY_COVERS_MARKERS:
        return []
    out: list[str] = []
    for raw_slot in re.split(r"[,;]", stripped):
        slot = raw_slot.strip()
        if not slot:
            continue
        if len(slot) >= 2 and slot[0] == "`" and slot[-1] == "`":
            slot = slot[1:-1]
        if not _STRICT_ISSUE_ID_RE.match(slot):
            return []
        out.append(slot)
    return out


def _cell_at(cells: Sequence[str], idx: int | None) -> str:
    return cells[idx] if idx is not None and 0 <= idx < len(cells) else ""


def _record_index_entry(
    slug: str, title: str, status: str, covers_ids: list[str], raw_line: str,
    wt_root: Path, branch: str | None, known_by_slug: dict[str, dict[str, Any]],
    inactive_slugs: set[str], found: list[dict[str, Any]],
) -> None:
    if not slug or slug in (".", "..") or "/" in slug or slug in inactive_slugs:
        return
    if slug in known_by_slug:
        existing = known_by_slug[slug]
        existing["index_text"] = f"{existing.get('index_text', '')} {raw_line}".strip()
        if covers_ids:
            existing["explicit_ids"] = sorted(set(extract_str_list(existing, ("explicit_ids",)) + covers_ids))
        return
    entry: dict[str, Any] = {
        "slug": slug, "title": title or slug, "status": status or "active",
        "worktree": str(wt_root), "branch": branch, "plan_path": f"_plans/{slug}",
        "touches": [], "items": [], "explicit_ids": sorted(set(covers_ids)),
        "plan_text": f"{slug} {title}".strip(), "index_text": raw_line, "source": "plans_index",
    }
    known_by_slug[slug] = entry
    found.append(entry)


def _parse_table_data_row(
    cells: Sequence[str], col_map: dict[str, int] | None,
) -> tuple[str, str, str, list[str]] | None:
    if len(cells) < (2 if col_map is not None else 3):
        return None
    slug_cell = _cell_at(cells, col_map.get("slug", 0) if col_map is not None else 0)
    title_cell = _cell_at(cells, col_map.get("title", 1) if col_map is not None else 1)
    status_cell = _cell_at(cells, col_map.get("status") if col_map is not None else 2)
    covers_cell = _cell_at(cells, col_map.get("covers") if col_map is not None else None)
    slug_m = _SLUG_RE.search(slug_cell) or _SLUG_RE.search(title_cell)
    slug = slug_m.group(1) if slug_m else slug_cell.strip("`").strip()
    if not slug or slug.lower() in ("plan", "slug", "name"):
        return None
    return slug, title_cell, status_cell, _parse_covers_cell(covers_cell)


def _trailing_after_slug(line: str, slug_m: re.Match[str]) -> str:
    start = slug_m.start()
    end = slug_m.end()
    if start > 0 and line[start - 1] in ("(", "`"):
        open_idx = start - 1
        if line[open_idx] == "`" and open_idx > 0 and line[open_idx - 1] == "(":
            open_idx -= 1
        closer = ")" if line[open_idx] == "(" else "`"
        close_idx = line.find(closer, end)
        end_pos = close_idx + 1 if close_idx != -1 else end
    else:
        end_pos = end
        while end_pos < len(line) and not line[end_pos].isspace():
            end_pos += 1
    return line[end_pos:].lstrip("*_`~ ")


def _parse_bullet_entry(line: str) -> tuple[str, str, bool] | None:
    bm = _BULLET_RE.match(line.strip())
    if not bm:
        return None
    slug_m = _SLUG_RE.search(line)
    if not slug_m:
        return None
    slug = slug_m.group(1)
    body = bm.group("body")
    checkbox_done = bool(_CHECKBOX_DONE_RE.match(body))
    clean_body = _CHECKBOX_DONE_RE.sub("", body, count=1) if checkbox_done else body
    badge_m = _LEADING_BADGE_RE.match(clean_body)
    badge_inactive = bool(badge_m and is_inactive_status(badge_m.group(1)))
    strike_m = _STRIKE_TITLE_RE.match(clean_body)
    link_m = _MD_LINK_TITLE_RE.search(clean_body)
    title = (strike_m.group(1) if strike_m else (link_m.group(1) if link_m else slug)).strip()
    trailing = _trailing_after_slug(line, slug_m)
    return slug, title, bool(checkbox_done or badge_inactive or strike_m or _has_inactive_metadata(trailing))


def scan_plans_index(
    wt_root: Path, branch: str | None, known_by_slug: dict[str, dict[str, Any]], dir_inactive: set[str],
) -> tuple[list[dict[str, Any]], set[str]]:
    """Scan `_plans_index.md` for active entries and slugs marked inactive."""
    raw, err = rpf.read_regular_file_bytes(wt_root / "_plans_index.md", wt_root, max_bytes=MAX_PLAN_FILE_BYTES)
    if err is not None or raw is None:
        return [], set()
    lines = raw.decode("utf-8", errors="replace").splitlines()
    found: list[dict[str, Any]] = []
    index_inactive: set[str] = set()
    in_inactive_section = False
    col_map: dict[str, int] | None = None

    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        hm = _HEADING_RE.match(stripped)
        if hm:
            col_map = None
            in_inactive_section = _has_inactive_metadata(hm.group("text"))
            continue
        if stripped.startswith("|") and "|" in stripped[1:]:
            cells = _split_md_row(stripped)
            if _is_separator_row(cells):
                continue
            nxt = lines[idx + 1].strip() if idx + 1 < len(lines) else ""
            if nxt.startswith("|") and _is_separator_row(_split_md_row(nxt)):
                col_map = _header_col_map(cells)
                continue
            row = _parse_table_data_row(cells, col_map)
            if row is None:
                continue
            slug, title_cell, status_cell, covers_ids = row
            if in_inactive_section or _has_inactive_metadata(status_cell):
                index_inactive.add(slug)
                continue
            _record_index_entry(
                slug, title_cell, status_cell.strip().lower(), covers_ids,
                stripped, wt_root, branch, known_by_slug, dir_inactive | index_inactive, found,
            )
            continue
        col_map = None
        parsed_bullet = _parse_bullet_entry(stripped)
        if parsed_bullet is None:
            continue
        slug, title, bullet_inactive = parsed_bullet
        if in_inactive_section or bullet_inactive:
            index_inactive.add(slug)
            continue
        _record_index_entry(
            slug, title, "active", [], stripped, wt_root, branch, known_by_slug,
            dir_inactive | index_inactive, found,
        )
    return found, index_inactive
