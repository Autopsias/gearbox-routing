"""Stdlib-only /spec-builder extractor, symlink-safe I/O, and locked contract writer."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from lib.ontology.locator import (
    ContractConflictError, _atomic_write_text, _is_inside_dir,
    _read_nofollow_bytes, contract_file_lock, validate_external_io_path,
)

_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HEADING_RE = re.compile(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_GFM_DELIM_CELL_RE = re.compile(r"^:?-{2,}:?$")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.+)$")
_BOLD_DEF_RE = re.compile(r"^\*\*([A-Za-z][^*\n]{1,60})\*\*\s*(?:—|--|:)\s+(.+)$")
_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
_CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1")
_EMPHASIS_PATTERNS = (
    re.compile(r"\*\*([^\s*](?:.*?[^\s*])?)\*\*"),
    re.compile(r"(?<!\w)__([^\s_](?:.*?[^\s_])?)__(?!\w|\.\w)"),
    re.compile(r"(?<!\*)\*([^\s*](?:[^*]*[^\s*])?)\*(?!\*)"),
    re.compile(r"(?<!\w)_([^\s_](?:[^_]*[^\s_])?)_(?!\w|\.\w)"),
)
_SPEC_SKIP_DIRS = frozenset({"_evidence", "fixtures", "vendor"})
_NOUN_HINTS = ("noun", "entity", "entities", "glossary", "domain", "object", "model", "concept", "term")
_NOUN_COL0 = frozenset({"noun", "entity", "term", "object", "concept", "name", "shared noun"})
_NOUN_COL1 = frozenset({"definition", "description", "meaning", "purpose", "role", "owner", "summary"})
_CAVEAT_HINTS = ("failure", "risk", "boundar", "non-goal", "out of scope", "seam", "caveat", "guardrail", "limit")
_RULE_HINTS = ("invariant", "decision", "convention", "constraint", "rule", "success", "problem", "requirement")
_ENTITY_STOPWORDS = frozenset({"id", "name", "type", "status", "notes", "note", "tbd", "none", "n_a", "item", "value"})
_PLACEHOLDER_PREFIXES = ("not offered", "tbd", "n/a", "none confirmed")


def _to_snake(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)).lower()).strip("_")


def is_contained_regular_file(repo_root: Path, relpath: str) -> Path | None:
    """Return path if repo_root/relpath is a non-symlink regular file strictly inside repo_root."""
    if not relpath or "\x00" in relpath or (rel := Path(relpath)).is_absolute() or ".." in rel.parts:
        return None
    cur = repo_root
    for part in rel.parts:
        if (cur := cur / part).is_symlink():
            return None
    try:
        is_reg = stat.S_ISREG(os.lstat(cur).st_mode)
    except OSError:
        return None
    return cur if is_reg and _is_inside_dir(Path(os.path.realpath(cur)), Path(os.path.realpath(repo_root))) else None


def read_contained_text(repo_root: Path, relpath: str) -> str | None:
    """Read UTF-8 text from repo_root/relpath only if it is a contained non-symlink regular file."""
    if (target := is_contained_regular_file(repo_root, relpath)) is None:
        return None
    fd = -1
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "r", encoding="utf-8", errors="ignore") as fh:
            fd = -1
            return fh.read()
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def is_spec_doc_path(relpath: str) -> bool:
    """Return True for SPEC.md, **/SPEC.md, **/docs/spec(s)/**/*.md, and **/_specs/**/*.md."""
    parts = PurePosixPath(relpath).parts
    p = parts[:-1]
    return bool(parts and parts[-1].endswith(".md")) and not any(d in _SPEC_SKIP_DIRS for d in p) and (
        parts[-1] == "SPEC.md" or "_specs" in p or any(p[i] == "docs" and p[i + 1] in ("spec", "specs") for i in range(len(p) - 1))
    )


def is_discoverable_doc_path(relpath: str) -> bool:
    """Return True for untracked non-ignored doc/spec/CONTEXT/ADR/template Markdown files only."""
    parts = PurePosixPath(relpath).parts
    p = parts[:-1]
    return bool(parts and parts[-1].endswith(".md")) and (
        is_spec_doc_path(relpath) or parts[-1] in ("CONTEXT.md", "CONTEXT-MAP.md") or "templates" in p
        or any(p[i] == "docs" and p[i + 1] == "adr" for i in range(len(p) - 1))
    )


def _split_gfm_row(line: str) -> list[str] | None:
    """Split a GFM table row on unmasked pipes, honoring backtick code spans and \\| escapes."""
    cells, buf, i, n, tick_len, saw_pipe = [], [], 0, len(line), 0, False
    while i < n:
        ch = line[i]
        if ch == "`":
            j = i
            while j < n and line[j] == "`":
                j += 1
            tick_len = (j - i) if tick_len == 0 else (0 if (j - i) == tick_len else tick_len)
            buf.append(line[i:j])
            i = j
        elif ch == "\\" and i + 1 < n and line[i + 1] == "|":
            buf.append("|")
            i += 2
        elif tick_len == 0 and ch == "|":
            saw_pipe = True
            cells.append("".join(buf).strip())
            buf, i = [], i + 1
        else:
            buf.append(ch)
            i += 1
    if not saw_pipe:
        return None
    cells.append("".join(buf).strip())
    cells = cells[1:] if cells and cells[0] == "" else cells
    return cells[:-1] if cells and cells[-1] == "" else cells


def _consume_gfm_table(lines: list[str], start: int) -> tuple[list[str], list[tuple[int, list[str]]], int] | None:
    hdr = _split_gfm_row(lines[start])
    delim = _split_gfm_row(lines[start + 1]) if hdr and len(hdr) >= 2 and start + 1 < len(lines) else None
    if not hdr or not delim or len(delim) != len(hdr) or not all(_GFM_DELIM_CELL_RE.match(c) for c in delim):
        return None
    rows, idx = [], start + 2
    while idx < len(lines) and lines[idx].strip() and not _HEADING_RE.match(lines[idx]) and not _FENCE_OPEN_RE.match(lines[idx]):
        if (row := _split_gfm_row(lines[idx])) is None:
            break
        rows.append((idx + 1, row))
        idx += 1
    return hdr, rows, idx


def _open_fence(line: str) -> tuple[str, int] | None:
    fm = _FENCE_OPEN_RE.match(line)
    return (fm.group(1)[0], len(fm.group(1))) if fm and not (fm.group(1)[0] == "`" and "`" in fm.group(2)) else None


def _scan_markdown_blocks(text: str) -> tuple[list[tuple[str, list[str], list[tuple[int, list[str]]]]], list[tuple[str, int, str]]]:
    """Stateful CommonMark block scanner skipping fences, 4-space code, and HTML comments."""
    lines = text.splitlines()
    idx = next((i + 1 for i in range(1, len(lines)) if lines[i].strip() in ("---", "...")), 0) if lines and lines[0].strip() == "---" else 0
    heading, fence, in_comment, in_indented, prev_blank = "", ("", 0), False, False, True
    tables, bullets = [], []
    while idx < len(lines):
        line, stripped = lines[idx], lines[idx].strip()
        if fence[0]:
            fence = ("", 0) if re.match(rf"^ {{0,3}}{re.escape(fence[0])}{{{fence[1]},}}\s*$", line) else fence
            idx += 1
            continue
        if in_comment:
            in_comment, idx = "-->" not in line, idx + 1
            continue
        if not stripped:
            in_indented, prev_blank, idx = False, True, idx + 1
            continue
        if (prev_blank or in_indented) and line.startswith(("    ", "\t")):
            in_indented, prev_blank, idx = True, False, idx + 1
            continue
        in_indented = False
        if stripped.startswith("<!--"):
            in_comment, idx = "-->" not in stripped, idx + 1
            continue
        if opened := _open_fence(line):
            fence, prev_blank, idx = opened, False, idx + 1
            continue
        if hm := _HEADING_RE.match(line):
            heading, prev_blank, idx = hm.group(1).strip().lower(), True, idx + 1
            continue
        if tbl := _consume_gfm_table(lines, idx):
            tables.append((heading, tbl[0], tbl[1]))
            prev_blank, idx = False, tbl[2]
            continue
        if bm := _BULLET_RE.match(line):
            bullets.append((heading, idx + 1, bm.group(1).strip()))
        prev_blank, idx = False, idx + 1
    return tables, bullets


def _strip_emphasis(text: str) -> str:
    for pat in _EMPHASIS_PATTERNS:
        text = pat.sub(r"\1", text)
    return text


def _clean_md_cell(raw: str) -> str:
    cleaned = raw.replace("\x00", "")
    parts, pos = [], 0
    for m in _CODE_SPAN_RE.finditer(cleaned):
        parts.extend((_strip_emphasis(cleaned[pos : m.start()]), m.group(2)))
        pos = m.end()
    parts.append(_strip_emphasis(cleaned[pos:]))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _record_spec_entity(
    raw_term: str, desc: str, relpath: str, lineno: int, entities: dict[str, dict[str, Any]], glossary: list[dict[str, str]]
) -> None:
    term, clean_desc = _clean_md_cell(raw_term), _clean_md_cell(desc)
    if term and len(term) <= 60:
        glossary.append({"term": term, "canonical_source": f"{relpath}:{lineno}"})
        if _IDENT_RE.match(ename := _to_snake(term)) and ename not in _ENTITY_STOPWORDS:
            entities.setdefault(ename, {**({"description": clean_desc[:240]} if clean_desc else {}), "canonical_source": f"{relpath}:{lineno}", "status": "draft"})


def _note_kind(heading: str) -> str | None:
    return "source_caveat" if any(h in heading for h in _CAVEAT_HINTS) else ("business_definition" if any(h in heading for h in _RULE_HINTS) else None)


def _append_spec_note(notes: list[dict[str, Any]], seen: set[str], relpath: str, lineno: int, kind: str, content: str) -> None:
    if len(clean := _clean_md_cell(content)) >= 12 and not clean.lower().startswith(_PLACEHOLDER_PREFIXES):
        body = clean[:300]
        nid = f"spec:{relpath}:{hashlib.sha256(f'{relpath}\0{kind}\0{body}'.encode()).hexdigest()[:12]}"
        if nid not in seen:
            seen.add(nid)
            notes.append({"id": nid, "scope": "repo", "target": "*", "kind": kind, "content": body, "canonical_source": f"{relpath}:{lineno}", "status": "draft"})


def extract_spec_ontology(repo_root: Path, relpaths: list[str]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], list[dict[str, str]]]:
    """Mine /spec-builder docs into draft entities, repo-scoped data_notes, and glossary terms."""
    entities, notes, glossary, seen_notes = {}, [], [], set()
    for relpath in sorted(relpaths):
        if not is_spec_doc_path(relpath) or (text := read_contained_text(repo_root, relpath)) is None:
            continue
        tables, bullets = _scan_markdown_blocks(text)
        for heading, hdr, rows in tables:
            col0, col1 = _clean_md_cell(hdr[0]).lower(), (_clean_md_cell(hdr[1]).lower() if len(hdr) > 1 else "")
            is_noun = (col0 in _NOUN_COL0 and col1 in _NOUN_COL1) or (any(h in heading for h in _NOUN_HINTS) and col0 in _NOUN_COL0)
            note_kind = _note_kind(heading)
            for lineno, row in rows:
                if is_noun and row:
                    _record_spec_entity(row[0], row[1] if len(row) > 1 else "", relpath, lineno, entities, glossary)
                elif note_kind and row:
                    _append_spec_note(notes, seen_notes, relpath, lineno, note_kind, " — ".join(c for c in row if c.strip()))
        for heading, lineno, item in bullets:
            if any(h in heading for h in _NOUN_HINTS) and (bm := _BOLD_DEF_RE.match(item)):
                _record_spec_entity(bm.group(1), bm.group(2), relpath, lineno, entities, glossary)
            elif kind := _note_kind(heading):
                _append_spec_note(notes, seen_notes, relpath, lineno, kind, item)
    return entities, notes, glossary


_STRUCTURAL_ENTITY_KEYS = frozenset({"required_fields", "optional_fields", "fields", "inherits", "identity_field", "identity_fields"})
_DISCOVERY_ENTITY_KEYS = _STRUCTURAL_ENTITY_KEYS | frozenset({"sql_table", "canonical_source", "status", "description"})


def _is_spec_stub_entity(disc: dict[str, Any]) -> bool:
    """Return True if disc is a Markdown spec stub with no structural schema fields."""
    src = disc.get("canonical_source")
    is_md = isinstance(src, str) and src.split(":", 1)[0].lower().endswith(".md")
    return is_md and not any(disc.get(k) for k in _STRUCTURAL_ENTITY_KEYS)


def merge_draft_entity(cur: dict[str, Any], disc: dict[str, Any]) -> dict[str, Any]:
    """Merge a discovered draft entity into an existing draft.

    Markdown spec stubs preserve existing hand-authored schema fields; code/SQL
    models refresh structural schema authoritatively while keeping hand-authored
    metadata (synonyms, custom keys, and description when omitted by discovery).
    """
    if _is_spec_stub_entity(disc):
        out = copy.deepcopy(cur)
        for key in ("description", "canonical_source"):
            if out.get(key) in (None, "") and disc.get(key) not in (None, ""):
                out[key] = copy.deepcopy(disc[key])
        return out
    out = copy.deepcopy(disc)
    if out.get("description") in (None, "") and cur.get("description") not in (None, ""):
        out["description"] = copy.deepcopy(cur["description"])
    for key, val in cur.items():
        if key not in _DISCOVERY_ENTITY_KEYS and out.get(key) in (None, "", [], {}) and val not in (None, "", [], {}):
            out[key] = copy.deepcopy(val)
    return out


def merge_data_notes(existing_notes: list[Any], discovered_notes: list[Any], report: dict[str, Any]) -> list[Any]:
    """Merge discovered data_notes into existing list, preserving certified and rejected notes."""
    merged = copy.deepcopy(existing_notes)
    index = {str(item.get("id", "")): idx for idx, item in enumerate(merged) if isinstance(item, dict)}
    for disc in discovered_notes:
        nid = str(disc.get("id", ""))
        if nid not in index:
            merged.append(copy.deepcopy(disc))
            index[nid] = len(merged) - 1
            continue
        cur, status = merged[index[nid]], merged[index[nid]].get("status")
        if status == "certified":
            if cur.get("content") != disc.get("content") or cur.get("canonical_source") != disc.get("canonical_source"):
                report["source_changes"].append({"section": "data_notes", "key": nid, "certified_source": cur.get("canonical_source"), "discovered_source": disc.get("canonical_source")})
        elif status == "rejected":
            report["skipped_rejected"].append({"section": "data_notes", "key": nid})
        else:
            merged[index[nid]] = copy.deepcopy(disc)
    return merged


def sanitize_rejected_data_notes(merged: dict[str, Any], report: dict[str, Any]) -> None:
    """Strip draft data_notes targeting rejected entities so validate_contract() stays clean."""
    if "data_notes" not in merged:
        return
    rejected = {k for k, v in (merged.get("entities") or {}).items() if isinstance(v, dict) and v.get("status") == "rejected"}
    unresolved, kept = report.setdefault("unresolved_dependencies", []), []
    for note in merged.get("data_notes") or []:
        if isinstance(note, dict) and note.get("status") not in ("certified", "rejected"):
            scope, tgt = note.get("scope"), note.get("target")
            ref_ent = tgt if scope == "entity" else (tgt.split(".", 1)[0] if scope == "field" and isinstance(tgt, str) and "." in tgt else None)
            if isinstance(ref_ent, str) and ref_ent in rejected:
                unresolved.append({"section": "data_notes", "key": str(note.get("id", "")), "referenced_section": "entities", "referenced_key": ref_ent, "reason": "rejected"})
                continue
        kept.append(note)
    merged["data_notes"] = kept


def write_contract_locked(path: Path | str, payload_text: str, expected_sha256: str | None = None, *, repo_root: Path | None = None) -> str:
    """Write payload_text under parent-directory flock with optional compare-and-swap SHA-256 check."""
    out_path = validate_external_io_path(path, repo_root=repo_root)
    with contract_file_lock(out_path):
        if out_path.is_symlink():
            raise ValueError(f"Refusing symlink output path: {out_path}")
        existing = _read_nofollow_bytes(out_path)
        if expected_sha256 == "" and existing is not None:
            raise ContractConflictError(f"Contract already exists at {out_path}")
        if expected_sha256 and (hashlib.sha256(existing).hexdigest() if existing is not None else None) != expected_sha256:
            raise ContractConflictError(f"Stale contract hash for {out_path}: expected {expected_sha256}")
        _atomic_write_text(out_path, payload_text)
        return hashlib.sha256(payload_text.encode("utf-8")).hexdigest()


def _looks_like_contract(raw: bytes | None) -> bool:
    try:
        data = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and "scanned_files" not in data and (
        "schema_version" in data or (isinstance(data.get("meta"), dict) and "schema_version" in data["meta"])
    )


def write_report_locked(path: Path | str, payload_text: str, *, repo_root: Path | None = None, force: bool = False, protected: tuple[Path | str | None, ...] = ()) -> None:
    """Write a discovery report under parent-directory flock, refusing to overwrite contracts without --force."""
    out_path = validate_external_io_path(path, repo_root=repo_root)
    prot = [validate_external_io_path(p, repo_root=repo_root) for p in protected if p]
    with contract_file_lock(out_path):
        if out_path.is_symlink():
            raise ValueError(f"Refusing symlink output path: {out_path}")
        if not force:
            same = any(out_path == p or (out_path.exists() and p.exists() and os.path.samefile(out_path, p)) for p in prot)
            if same or _looks_like_contract(_read_nofollow_bytes(out_path)):
                raise ContractConflictError(f"Refusing --report overwrite of existing contract without --force: {out_path}")
        _atomic_write_text(out_path, payload_text)


def write_discovery_output(
    *, output_path: Path | str, merge_path: Path | str | None, discovered: dict[str, Any], repo_root: Path,
    report: dict[str, Any], force: bool, load_fn: Callable[[Path], dict[str, Any]],
    merge_fn: Callable[[dict[str, Any], dict[str, Any], Path, dict[str, Any]], dict[str, Any]],
    validate_fn: Callable[[dict[str, Any]], list[dict[str, Any]]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run read -> merge -> sanitize -> validate -> atomic replace under parent-directory flock."""
    out_path = validate_external_io_path(output_path, repo_root=repo_root)
    m_path = validate_external_io_path(merge_path, repo_root=repo_root) if merge_path else None
    with contract_file_lock(out_path):
        if m_path is None and not force and out_path.exists():
            raise ContractConflictError(f"Refusing to overwrite existing output without --merge or --force: {out_path}")
        contract = merge_fn(load_fn(m_path), discovered, repo_root, report) if m_path is not None else discovered
        findings = validate_fn(contract)
        if not findings:
            _atomic_write_text(out_path, json.dumps(contract, indent=2) + "\n")
        return contract, findings
