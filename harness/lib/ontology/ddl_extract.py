"""Stdlib-only SQL and Python-AST DDL extractor for domain-contract discovery."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_SQL_KEYWORDS = frozenset({
    "constraint", "primary", "foreign", "unique", "check", "index", "key",
    "default", "not", "null", "references", "on", "delete", "update", "collate",
    "generated", "as", "autoincrement", "conflict",
})
_SCRATCH_SUFFIXES = ("_new", "_backup")
_CREATE_VIRTUAL_RE = re.compile(
    r"\bCREATE\s+(?:TEMP(?:ORARY)?\s+)?VIRTUAL\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"([`\"'\[\]\w.]+)\s+USING\s+(\w+)\s*\(",
    re.IGNORECASE,
)
_CREATE_TABLE_RE = re.compile(
    r"\bCREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"([`\"'\[\]\w.]+)\s*\(",
    re.IGNORECASE,
)
_ALTER_ADD_RE = re.compile(
    r"\bALTER\s+TABLE\s+([`\"'\[\]\w.]+)\s+ADD\s+(?:COLUMN\s+)?([^;]+)",
    re.IGNORECASE,
)
_ALTER_RENAME_RE = re.compile(
    r"\bALTER\s+TABLE\s+([`\"'\[\]\w.]+)\s+RENAME\s+TO\s+([`\"'\[\]\w.]+)",
    re.IGNORECASE,
)
_CHECK_IN_RE = re.compile(
    r"\bCHECK\s*\(\s*[`\"'\[\]]?(\w+)[`\"'\[\]]?\s+IN\s*\(([^)]+)\)",
    re.IGNORECASE,
)
_REF_RE = re.compile(
    r"\bREFERENCES\s+([`\"'\[\]\w.]+)(?:\s*\(\s*([`\"'\[\]\w]+)\s*\))?",
    re.IGNORECASE,
)
_FK_RE = re.compile(
    r"^(?:CONSTRAINT\s+[`\"'\[\]\w]+\s+)?FOREIGN\s+KEY\s*\(\s*([`\"'\[\]\w]+)\s*\)\s*"
    r"REFERENCES\s+([`\"'\[\]\w.]+)(?:\s*\(\s*([`\"'\[\]\w]+)\s*\))?",
    re.IGNORECASE,
)
_PK_TABLE_RE = re.compile(
    r"^(?:CONSTRAINT\s+[`\"'\[\]\w]+\s+)?PRIMARY\s+KEY\s*\(([^)]+)\)",
    re.IGNORECASE,
)
_QUOTED_STR_RE = re.compile(r"'((?:''|[^'])*)'")
_TYPE_MAP = {
    "INT": "integer", "INTEGER": "integer", "BIGINT": "integer", "SMALLINT": "integer",
    "TINYINT": "integer", "MEDIUMINT": "integer", "SERIAL": "integer",
    "REAL": "number", "FLOAT": "number", "DOUBLE": "number", "NUMERIC": "number", "DECIMAL": "number",
    "BOOL": "boolean", "BOOLEAN": "boolean",
    "DATE": "date", "DATETIME": "datetime", "TIMESTAMP": "datetime",
    "JSON": "object", "JSONB": "object",
}


@dataclass
class _TableState:
    name: str
    canonical_source: str
    required_fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    optional_fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    primary_keys: list[str] = field(default_factory=list)


@dataclass
class _RelationDraft:
    source: str
    target: str
    source_field: str
    nullable: bool
    canonical_source: str


def _clean_ident(raw: str) -> str:
    cleaned = raw.strip().strip("`\"'[]")
    return cleaned.rsplit(".", 1)[-1].strip("`\"'[]") if "." in cleaned else cleaned


def _strip_sql_comments(text: str) -> str:
    """Remove -- and /* */ comments while preserving newline counts."""
    out: list[str] = []
    i, n, quote = 0, len(text), None
    while i < n:
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == quote and i + 1 < n and text[i + 1] == quote:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
        elif ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
        elif ch == "-" and i + 1 < n and text[i + 1] == "-":
            i = text.find("\n", i)
            i = n if i == -1 else i
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            chunk = text[i + 2 : n if end == -1 else end]
            out.append("\n" * chunk.count("\n"))
            i = n if end == -1 else end + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _extract_balanced_parens(text: str, open_idx: int) -> tuple[str, int] | None:
    """Return (inner_content, end_index) for balanced parens starting at open_idx."""
    depth, i, n, quote = 0, open_idx, len(text), None
    while i < n:
        ch = text[i]
        if quote:
            if ch == quote and i + 1 < n and text[i + 1] == quote:
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i], i + 1
        i += 1
    return None


def _split_top_level_commas(body: str) -> list[str]:
    """Split a SQL parenthesized body on top-level commas."""
    parts, buf, depth, quote = [], [], 0, None
    for ch in body:
        if quote:
            buf.append(ch)
            quote = None if ch == quote else quote
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in ("(", "["):
            depth += 1
            buf.append(ch)
        elif ch in (")", "]"):
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if tail := "".join(buf).strip():
        parts.append(tail)
    return parts


def _sql_type_to_schema(raw_type: str) -> tuple[str, str | None]:
    stripped = raw_type.strip()
    if not stripped:
        return "string", None
    if "[" in stripped and "]" in stripped:
        return "array", stripped
    base = re.split(r"[\s(]", stripped.upper(), maxsplit=1)[0]
    return _TYPE_MAP.get(base, "string"), None


def _render_joined_str(node: ast.JoinedStr) -> str:
    return "".join(
        val.value if isinstance(val, ast.Constant) and isinstance(val.value, str) else "unresolved"
        for val in node.values
    )


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.body and isinstance(node.body[0], ast.Expr):
                val = node.body[0].value
                if isinstance(val, (ast.Constant, ast.JoinedStr)):
                    ids.add(id(val))
    return ids


def _looks_like_ddl(text: str) -> bool:
    upper = text.upper()
    return "TABLE" in upper and ("CREATE" in upper or "ALTER" in upper)


def _collect_py_sql_snippets(relpath: str, source: str) -> list[tuple[str, int, str]]:
    """Extract candidate SQL string/f-string literals from a Python file via AST."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    doc_ids = _docstring_nodes(tree)
    snippets: list[tuple[str, int, str]] = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("self_test"):
            return
        if id(node) in doc_ids:
            return
        if isinstance(node, ast.JoinedStr):
            text = _render_joined_str(node)
            if _looks_like_ddl(text):
                snippets.append((relpath, getattr(node, "lineno", 1), text))
            return
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _looks_like_ddl(node.value):
                snippets.append((relpath, getattr(node, "lineno", 1), node.value))
            return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return snippets


def _parse_check_enum(
    table: str, clause: str, source: str, enums: dict[tuple[str, str], dict[str, Any]]
) -> str | None:
    match = _CHECK_IN_RE.search(clause)
    if not match:
        return None
    col = _clean_ident(match.group(1))
    values = [v.replace("''", "'") for v in _QUOTED_STR_RE.findall(match.group(2))]
    deduped = list(dict.fromkeys(v for v in values if v))
    if not deduped or not col or col == "unresolved":
        return None
    enums[(table, col)] = {"values": deduped, "canonical_source": source, "status": "draft"}
    return col


def _parse_column_clause(
    table: str,
    clause: str,
    source: str,
    state: _TableState,
    enums: dict[tuple[str, str], dict[str, Any]],
    relations: list[_RelationDraft],
) -> None:
    tokens = clause.split()
    if not tokens:
        return
    col = _clean_ident(tokens[0])
    if not col or col.lower() in _SQL_KEYWORDS or col == "unresolved":
        return
    rest = clause[len(tokens[0]) :].strip()
    tm = re.match(r"^([A-Za-z_]\w*(?:\s*(?:\([^)]*\)|\[[^\]]*\]))?)", rest)
    raw_type = tm.group(1) if tm and tm.group(1).lower() not in _SQL_KEYWORDS else ""
    ftype, desc = _sql_type_to_schema(raw_type)
    fspec: dict[str, Any] = {"type": ftype, **({"description": desc} if desc else {})}
    upper = rest.upper()
    is_pk = "PRIMARY KEY" in upper
    is_not_null = "NOT NULL" in upper or is_pk
    if is_pk and col not in state.primary_keys:
        state.primary_keys.append(col)
    _parse_check_enum(table, rest, source, enums)
    if ref_match := _REF_RE.search(rest):
        target = _clean_ident(ref_match.group(1))
        if target and target != "unresolved":
            relations.append(_RelationDraft(table, target, col, not is_not_null, source))
    if is_not_null:
        state.required_fields[col] = fspec
        state.optional_fields.pop(col, None)
    elif col not in state.required_fields:
        state.optional_fields[col] = fspec


def _parse_table_body(
    table: str,
    body: str,
    source: str,
    state: _TableState,
    enums: dict[tuple[str, str], dict[str, Any]],
    relations: list[_RelationDraft],
) -> None:
    for clause in _split_top_level_commas(body):
        if not clause:
            continue
        if pk_m := _PK_TABLE_RE.match(clause):
            cols = [_clean_ident(c.split()[0]) for c in _split_top_level_commas(pk_m.group(1)) if c.strip()]
            state.primary_keys = [c for c in cols if c and c != "unresolved"]
        elif fk_m := _FK_RE.match(clause):
            src_col, target = _clean_ident(fk_m.group(1)), _clean_ident(fk_m.group(2))
            if src_col and target and target != "unresolved":
                relations.append(_RelationDraft(table, target, src_col, src_col not in state.required_fields, source))
        elif re.match(r"^(?:CONSTRAINT\s+\w+\s+)?CHECK\b", clause, re.IGNORECASE):
            _parse_check_enum(table, clause, source, enums)
        elif not re.match(r"^(?:CONSTRAINT\s+\w+\s+)?(?:UNIQUE|INDEX|KEY)\b", clause, re.IGNORECASE):
            _parse_column_clause(table, clause, source, state, enums, relations)


def _parse_virtual_table_body(body: str, state: _TableState) -> None:
    for arg in _split_top_level_commas(body):
        if not arg or "=" in arg:
            continue
        tokens = arg.split()
        col = _clean_ident(tokens[0])
        if not col or col.lower() in _SQL_KEYWORDS or col == "unresolved":
            continue
        ftype, desc = _sql_type_to_schema(" ".join(tokens[1:]) if len(tokens) > 1 else "")
        state.optional_fields.setdefault(col, {"type": ftype, **({"description": desc} if desc else {})})


def _merge_table_state(base: _TableState, scratch: _TableState) -> None:
    for col, fspec in scratch.required_fields.items():
        base.required_fields[col] = fspec
        base.optional_fields.pop(col, None)
    for col, fspec in scratch.optional_fields.items():
        base.optional_fields.setdefault(col, fspec) if col not in base.required_fields else None
    if scratch.primary_keys:
        base.primary_keys = list(scratch.primary_keys)


def _apply_rename(
    old_name: str,
    new_name: str,
    tables: dict[str, _TableState],
    enums: dict[tuple[str, str], dict[str, Any]],
    relations: list[_RelationDraft],
) -> None:
    scratch = tables.pop(old_name, None)
    if scratch is None:
        return
    if new_name in tables:
        _merge_table_state(tables[new_name], scratch)
    else:
        scratch.name = new_name
        tables[new_name] = scratch
    for rel in relations:
        rel.source = new_name if rel.source == old_name else rel.source
        rel.target = new_name if rel.target == old_name else rel.target
    for tname, col in [k for k in enums if k[0] == old_name]:
        enums[(new_name, col)] = enums.pop((tname, col))


def _apply_ddl_event(
    kind: str,
    match: re.Match[str],
    cleaned: str,
    source: str,
    tables: dict[str, _TableState],
    pending_alters: dict[str, list[tuple[str, str]]],
    enums: dict[tuple[str, str], dict[str, Any]],
    relations: list[_RelationDraft],
) -> None:
    if kind in ("virtual", "create"):
        tname = _clean_ident(match.group(1))
        parsed = _extract_balanced_parens(cleaned, match.end() - 1)
        if not tname or tname == "unresolved" or parsed is None:
            return
        state = tables.setdefault(tname, _TableState(tname, source))
        if kind == "virtual":
            _parse_virtual_table_body(parsed[0], state)
        else:
            _parse_table_body(tname, parsed[0], source, state, enums, relations)
            for col_clause, alt_src in pending_alters.pop(tname, []):
                _parse_column_clause(tname, col_clause, alt_src, state, enums, relations)
    elif kind == "add":
        tname, col_clause = _clean_ident(match.group(1)), match.group(2).strip()
        if tname in tables:
            _parse_column_clause(tname, col_clause, source, tables[tname], enums, relations)
        elif tname and tname != "unresolved":
            pending_alters.setdefault(tname, []).append((col_clause, source))
    elif kind == "rename":
        old_t, new_t = _clean_ident(match.group(1)), _clean_ident(match.group(2))
        if old_t and new_t and old_t != new_t:
            _apply_rename(old_t, new_t, tables, enums, relations)


def _process_snippet(
    relpath: str,
    base_line: int,
    raw_sql: str,
    tables: dict[str, _TableState],
    pending_alters: dict[str, list[tuple[str, str]]],
    enums: dict[tuple[str, str], dict[str, Any]],
    relations: list[_RelationDraft],
) -> None:
    cleaned = _strip_sql_comments(raw_sql)
    events = [
        (m.start(), kind, m)
        for kind, regex in (
            ("virtual", _CREATE_VIRTUAL_RE),
            ("create", _CREATE_TABLE_RE),
            ("rename", _ALTER_RENAME_RE),
            ("add", _ALTER_ADD_RE),
        )
        for m in regex.finditer(cleaned)
    ]
    for pos, kind, match in sorted(events, key=lambda item: item[0]):
        source = f"{relpath}:{base_line + cleaned[:pos].count(chr(10))}"
        _apply_ddl_event(kind, match, cleaned, source, tables, pending_alters, enums, relations)


def _table_to_entity(tname: str, state: _TableState) -> dict[str, Any]:
    ent: dict[str, Any] = {
        "sql_table": {"table": tname},
        "canonical_source": state.canonical_source,
        "status": "draft",
    }
    all_fields = set(state.required_fields) | set(state.optional_fields)
    valid_pks = [pk for pk in state.primary_keys if pk in all_fields]
    if len(valid_pks) == 1:
        ent["identity_field"] = valid_pks[0]
    elif len(valid_pks) >= 2:
        ent["identity_fields"] = valid_pks
    if state.required_fields:
        ent["required_fields"] = state.required_fields
    if state.optional_fields:
        ent["optional_fields"] = state.optional_fields
    return ent


def _resolve_sql_enums(
    tables: dict[str, _TableState],
    kept_names: set[str],
    enums: dict[tuple[str, str], dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    kept_enums: dict[str, dict[str, Any]] = {}
    for (tname, col), spec in sorted(enums.items()):
        if tname not in kept_names:
            continue
        ename = base = f"{tname}_{col}"
        suffix = 2
        while ename in kept_enums:
            ename, suffix = f"{base}_{suffix}", suffix + 1
        kept_enums[ename] = spec
        state = tables[tname]
        for bucket in (state.required_fields, state.optional_fields):
            if col in bucket:
                bucket[col]["enum"] = ename
    return kept_enums


def _build_sql_outputs(
    tables: dict[str, _TableState],
    enums: dict[tuple[str, str], dict[str, Any]],
    relations: list[_RelationDraft],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    kept_names = {tname for tname in tables if not tname.endswith(_SCRATCH_SUFFIXES)}
    kept_enums = _resolve_sql_enums(tables, kept_names, enums)
    entities = {tname: _table_to_entity(tname, tables[tname]) for tname in sorted(kept_names)}
    seen_rel: set[tuple[str, str, str]] = set()
    used_ids: set[str] = set()
    out_rels: list[dict[str, Any]] = []
    for rel in relations:
        key = (rel.source, rel.target, rel.source_field)
        if rel.source not in entities or rel.target not in entities or key in seen_rel:
            continue
        seen_rel.add(key)
        rid = base_id = f"{rel.source}.{rel.source_field}_to_{rel.target}"
        suffix = 2
        while rid in used_ids:
            rid, suffix = f"{base_id}_{suffix}", suffix + 1
        used_ids.add(rid)
        out_rels.append({
            "id": rid, "source": rel.source, "target": rel.target, "source_field": rel.source_field,
            "direction": "directed", "multiplicity": "1:N", "referential_integrity": True,
            "nullable": rel.nullable, "canonical_source": rel.canonical_source, "status": "draft",
        })
    return entities, kept_enums, out_rels


def extract_sql_ontology(
    repo_root: Path, relpaths: list[str]
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Extract SQL table entities, CHECK enums, and REFERENCES relations from .sql and .py files."""
    tables: dict[str, _TableState] = {}
    pending_alters: dict[str, list[tuple[str, str]]] = {}
    enums: dict[tuple[str, str], dict[str, Any]] = {}
    relations: list[_RelationDraft] = []
    for relpath in sorted(relpaths):
        fpath = repo_root / relpath
        if not fpath.is_file():
            continue
        try:
            text = fpath.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if relpath.endswith(".sql"):
            _process_snippet(relpath, 1, text, tables, pending_alters, enums, relations)
        elif relpath.endswith(".py") and _looks_like_ddl(text):
            for sp_path, sp_line, sp_text in _collect_py_sql_snippets(relpath, text):
                _process_snippet(sp_path, sp_line, sp_text, tables, pending_alters, enums, relations)
    return _build_sql_outputs(tables, enums, relations)
