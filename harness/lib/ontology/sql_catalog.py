"""Stdlib-only SQL catalog exporter and SQLite loader for Gearbox domain contracts."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from lib.ontology.engine import _identity_keys, resolve_entity

_PROVIDER_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_VALID_DIALECTS = frozenset({"sqlite", "ansi"})

CATALOG_SCHEMA: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "agents_root": (("provider", "key", "content"), ("provider", "key")),
    "agents_tables": (
        ("provider", "database_name", "table_name", "description", "primary_key", "row_filter"),
        ("provider", "database_name", "table_name"),
    ),
    "agents_columns": (
        ("provider", "database_name", "table_name", "column_name", "data_type", "description"),
        ("provider", "database_name", "table_name", "column_name"),
    ),
    "agents_joins": (
        ("provider", "join_name", "from_database", "from_table", "to_database", "to_table", "multiplicity", "description"),
        ("provider", "join_name"),
    ),
    "agents_notes": (
        ("provider", "note_id", "scope", "target", "kind", "content", "canonical_source"),
        ("provider", "note_id"),
    ),
}

_TABLE_ORDER: tuple[str, ...] = (
    "agents_root",
    "agents_tables",
    "agents_columns",
    "agents_joins",
    "agents_notes",
)

_ANSI_CONTRACT_COMMENT = (
    "-- ANSI SQL execution contract: run on a dedicated connection with no open prior transaction\n"
    "-- (avoiding implicit commits on START TRANSACTION) and halt + issue ROLLBACK on the first\n"
    "-- statement error (e.g. ON_ERROR_STOP=1 or DB-API except: conn.rollback(); raise)."
)


def _check_no_nul(value: str, field_name: str) -> str:
    if "\x00" in value:
        raise ValueError(f"Embedded NUL byte rejected in field '{field_name}'")
    return value


def _sql_str(value: str, field_name: str) -> str:
    clean = _check_no_nul(value, field_name)
    return "'" + clean.replace("'", "''") + "'"


def _validate_provider(provider: str) -> str:
    if not isinstance(provider, str):
        raise ValueError("provider must be a string")
    _check_no_nul(provider, "provider")
    if not _PROVIDER_RE.match(provider):
        raise ValueError(f"Invalid provider '{provider}': must match ^[A-Za-z0-9_.-]+$")
    return provider


def _parse_sql_table_spec(entity_name: str, sql_table: Any) -> tuple[str, str, dict[str, Any]]:
    if isinstance(sql_table, str):
        if not sql_table.strip():
            raise ValueError(f"entities.{entity_name}.sql_table must be non-empty")
        return "", sql_table, {}
    if isinstance(sql_table, dict) and isinstance(sql_table.get("table"), str) and sql_table["table"].strip():
        db_name = str(sql_table.get("database") or "")
        col_map = sql_table.get("column_map") or {}
        if not isinstance(col_map, dict):
            raise ValueError(f"entities.{entity_name}.sql_table.column_map must be an object")
        return db_name, sql_table["table"], col_map
    raise ValueError(f"entities.{entity_name}.sql_table must be a non-empty string or object with 'table'")


def _resolve_primary_key(entity_name: str, resolved: dict[str, Any], col_map: dict[str, Any]) -> str:
    id_keys = _identity_keys(resolved)
    mapped_keys: list[str] = []
    for key in id_keys:
        if key in col_map and col_map[key] is None:
            raise ValueError(f"entities.{entity_name}.sql_table.column_map.{key}: identity field cannot map to null")
        mapped = col_map.get(key, key)
        if not isinstance(mapped, str) or not mapped.strip():
            raise ValueError(f"entities.{entity_name}.sql_table.column_map.{key}: mapped column must be non-empty string")
        mapped_keys.append(mapped)
    return ",".join(mapped_keys)


def _merge_text(existing: str, incoming: str) -> str:
    if not incoming or incoming in existing.split("; "):
        return existing
    return f"{existing}; {incoming}" if existing else incoming


def _merge_row_filter(existing: str, incoming: str) -> str:
    if not existing or not incoming:
        return ""
    if existing == incoming:
        return existing
    return f"({existing}) OR ({incoming})"


def _collect_sql_entities(
    contract: dict[str, Any], provider: str, allowed_statuses: frozenset[str]
) -> tuple[set[str], dict[str, tuple[str, str]], list[tuple[str, ...]], list[tuple[str, ...]]]:
    entities: dict[str, Any] = raw_e if isinstance(raw_e := contract.get("entities"), dict) else {}
    selected_entities: set[str] = set()
    sql_entity_map: dict[str, tuple[str, str]] = {}
    tables_by_key: dict[tuple[str, str], tuple[str, str, str]] = {}
    cols_by_key: dict[tuple[str, str, str], tuple[str, str]] = {}

    for ename in sorted(entities):
        spec = entities[ename]
        if not isinstance(spec, dict) or spec.get("status") not in allowed_statuses:
            continue
        selected_entities.add(ename)
        if "sql_table" not in spec or spec["sql_table"] is None:
            continue
        resolved = resolve_entity(contract, ename)
        db_name, tbl_name, col_map = _parse_sql_table_spec(ename, spec["sql_table"])
        pk = _resolve_primary_key(ename, resolved, col_map)
        desc = str(resolved.get("description") or "")
        row_filter = str(resolved.get("row_filter") or "")
        for val, fld in (
            (db_name, f"entities.{ename}.sql_table.database"),
            (tbl_name, f"entities.{ename}.sql_table.table"),
            (desc, f"entities.{ename}.description"),
            (pk, f"entities.{ename}.primary_key"),
            (row_filter, f"entities.{ename}.row_filter"),
        ):
            _check_no_nul(val, fld)
        tkey = (db_name, tbl_name)
        sql_entity_map[ename] = tkey
        if tkey in tables_by_key:
            prev_desc, prev_pk, prev_rf = tables_by_key[tkey]
            tables_by_key[tkey] = (_merge_text(prev_desc, desc), prev_pk or pk, _merge_row_filter(prev_rf, row_filter))
        else:
            tables_by_key[tkey] = (desc, pk, row_filter)
        for fname in sorted(resolved["all_fields"]):
            if fname in col_map and col_map[fname] is None:
                continue
            col_name = str(col_map.get(fname, fname))
            fspec = resolved["all_fields"][fname]
            dtype = str(fspec.get("type") or "")
            fdesc = str(fspec.get("description") or "")
            _check_no_nul(col_name, f"entities.{ename}.fields.{fname}.column_name")
            _check_no_nul(dtype, f"entities.{ename}.fields.{fname}.type")
            _check_no_nul(fdesc, f"entities.{ename}.fields.{fname}.description")
            ckey = (db_name, tbl_name, col_name)
            if ckey in cols_by_key:
                prev_dt, prev_fd = cols_by_key[ckey]
                cols_by_key[ckey] = (prev_dt or dtype, _merge_text(prev_fd, fdesc))
            else:
                cols_by_key[ckey] = (dtype, fdesc)

    table_rows: list[tuple[str, ...]] = [(provider, db, tbl, desc, pk, rf) for (db, tbl), (desc, pk, rf) in sorted(tables_by_key.items())]
    column_rows: list[tuple[str, ...]] = [(provider, db, tbl, col, dt, fd) for (db, tbl, col), (dt, fd) in sorted(cols_by_key.items())]
    return selected_entities, sql_entity_map, table_rows, column_rows


def _collect_joins(
    contract: dict[str, Any], provider: str, allowed_statuses: frozenset[str], sql_entity_map: dict[str, tuple[str, str]]
) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    for rel in contract.get("relations") or []:
        if not isinstance(rel, dict) or rel.get("status") not in allowed_statuses:
            continue
        src, dst = str(rel.get("source") or ""), str(rel.get("target") or "")
        if src not in sql_entity_map or dst not in sql_entity_map:
            continue
        rid = str(rel.get("id") or "")
        mult = str(rel.get("multiplicity") or "")
        desc = str(rel.get("description") or "")
        _check_no_nul(rid, f"relations.{rid}.id")
        _check_no_nul(mult, f"relations.{rid}.multiplicity")
        _check_no_nul(desc, f"relations.{rid}.description")
        src_db, src_tbl = sql_entity_map[src]
        dst_db, dst_tbl = sql_entity_map[dst]
        rows.append((provider, rid, src_db, src_tbl, dst_db, dst_tbl, mult, desc))
    rows.sort(key=lambda r: (r[0], r[1]))
    return rows


def _collect_notes(
    contract: dict[str, Any], provider: str, allowed_statuses: frozenset[str], selected_entities: set[str]
) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    for note in contract.get("data_notes") or []:
        if not isinstance(note, dict) or note.get("status") not in allowed_statuses:
            continue
        scope = str(note.get("scope") or "")
        target = str(note.get("target") or "")
        if scope == "entity" and target not in selected_entities:
            continue
        if scope == "field":
            ent_name = target.split(".", 1)[0]
            if ent_name not in selected_entities:
                continue
        nid = str(note.get("id") or "")
        kind = str(note.get("kind") or "")
        content = str(note.get("content") or "")
        source = str(note.get("canonical_source") or "")
        for val, fld in (
            (nid, f"data_notes.{nid}.id"),
            (scope, f"data_notes.{nid}.scope"),
            (target, f"data_notes.{nid}.target"),
            (kind, f"data_notes.{nid}.kind"),
            (content, f"data_notes.{nid}.content"),
            (source, f"data_notes.{nid}.canonical_source"),
        ):
            _check_no_nul(val, fld)
        rows.append((provider, nid, scope, target, kind, content, source))
    rows.sort(key=lambda r: (r[0], r[1]))
    return rows


def _build_root_rows(
    contract: dict[str, Any],
    provider: str,
    allowed_statuses: frozenset[str],
    table_rows: list[tuple[str, ...]],
    note_rows: list[tuple[str, ...]],
) -> list[tuple[str, ...]]:
    meta: dict[str, Any] = raw_m if isinstance(raw_m := contract.get("meta"), dict) else {}
    repo_name = str(meta.get("repo") or provider)
    _check_no_nul(repo_name, "meta.repo")
    tables_md = ", ".join(f"{r[1]}.{r[2]}" if r[1] else r[2] for r in table_rows) or "(none)"
    measures = sorted(
        (str(m.get("id") or ""), str(m.get("expression") or ""))
        for m in (contract.get("measures") or [])
        if isinstance(m, dict) and m.get("status") in allowed_statuses
    )
    for mid, expr in measures:
        _check_no_nul(mid, f"measures.{mid}.id")
        _check_no_nul(expr, f"measures.{mid}.expression")
    measures_md = ", ".join(f"{mid} ({expr})" for mid, expr in measures) or "(none)"
    note_kinds = sorted({r[4] for r in note_rows})
    kinds_md = ", ".join(note_kinds) or "(none)"
    summary = (
        f"# Domain Contract Catalog: {repo_name}\n"
        f"- SQL Tables: {tables_md}\n"
        f"- Measures: {measures_md}\n"
        f"- Note Kinds: {kinds_md}"
    )
    return [(provider, "summary", summary)]


def _create_table_sql(table_name: str, dialect: str) -> str:
    cols, pk = CATALOG_SCHEMA[table_name]
    col_defs = ", ".join(f"{c} TEXT NOT NULL" for c in cols)
    pk_def = f"PRIMARY KEY ({', '.join(pk)})"
    clause = "CREATE TABLE IF NOT EXISTS" if dialect == "sqlite" else "CREATE TABLE"
    return f"{clause} {table_name} ({col_defs}, {pk_def});"


def _insert_sql(table_name: str, row: tuple[str, ...]) -> str:
    cols = CATALOG_SCHEMA[table_name][0]
    vals = ", ".join(_sql_str(v, f"{table_name}.{c}") for c, v in zip(cols, row, strict=True))
    return f"INSERT INTO {table_name} ({', '.join(cols)}) VALUES ({vals});"


def export_sql_catalog(
    contract: dict[str, Any],
    *,
    dialect: str = "sqlite",
    provider: str = "domain_contract",
    include_draft: bool = False,
    refresh_only: bool = False,
) -> str:
    """Export a deterministic, provider-scoped 5-table SQL catalog for sqlite or ansi dialects."""
    if dialect not in _VALID_DIALECTS:
        raise ValueError(f"Unsupported dialect '{dialect}'; expected one of {sorted(_VALID_DIALECTS)}")
    prov = _validate_provider(provider)
    allowed_statuses = frozenset({"certified", "draft"} if include_draft else {"certified"})

    selected_entities, sql_entity_map, table_rows, column_rows = _collect_sql_entities(contract, prov, allowed_statuses)
    join_rows = _collect_joins(contract, prov, allowed_statuses, sql_entity_map)
    note_rows = _collect_notes(contract, prov, allowed_statuses, selected_entities)
    root_rows = _build_root_rows(contract, prov, allowed_statuses, table_rows, note_rows)

    rows_by_table: dict[str, list[tuple[str, ...]]] = {
        "agents_root": root_rows,
        "agents_tables": table_rows,
        "agents_columns": column_rows,
        "agents_joins": join_rows,
        "agents_notes": note_rows,
    }

    lines: list[str] = []
    if dialect == "ansi":
        lines.append(_ANSI_CONTRACT_COMMENT)
        lines.append("START TRANSACTION;")
    else:
        lines.append("BEGIN TRANSACTION;")

    if not refresh_only:
        for tname in _TABLE_ORDER:
            lines.append(_create_table_sql(tname, dialect))

    prov_lit = _sql_str(prov, "provider")
    for tname in _TABLE_ORDER:
        lines.append(f"DELETE FROM {tname} WHERE provider = {prov_lit};")

    for tname in _TABLE_ORDER:
        for row in rows_by_table[tname]:
            lines.append(_insert_sql(tname, row))

    lines.append("COMMIT;")
    return "\n".join(lines) + "\n"


def _check_sqlite_table_collisions(conn: sqlite3.Connection) -> None:
    cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('agents_root', 'agents_tables', 'agents_columns', 'agents_joins', 'agents_notes')"
    )
    existing = [str(row[0]) for row in cur.fetchall()]
    for tname in existing:
        info = conn.execute(f"PRAGMA table_info({tname})").fetchall()
        actual_cols = [str(row[1]) for row in info]
        expected_cols = list(CATALOG_SCHEMA[tname][0])
        if actual_cols != expected_cols:
            raise ValueError(
                f"Schema collision on existing table '{tname}': expected columns {expected_cols}, found {actual_cols}"
            )


def _split_sql_statements(sql_text: str) -> list[str]:
    stmts: list[str] = []
    buf: list[str] = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not buf and (not stripped or stripped.startswith("--")):
            continue
        buf.append(line)
        candidate = "\n".join(buf)
        if sqlite3.complete_statement(candidate):
            stmt = candidate.strip()
            if stmt:
                stmts.append(stmt)
            buf = []
    rem = "\n".join(buf).strip()
    if rem:
        stmts.append(rem)
    return stmts


def _is_tx_control(stmt: str) -> bool:
    norm = " ".join(stmt.rstrip(";").strip().upper().split())
    return norm in ("BEGIN", "BEGIN TRANSACTION", "START TRANSACTION", "COMMIT", "END", "END TRANSACTION")


def load_sql_catalog_sqlite(conn_or_path: sqlite3.Connection | str | Path, sql_text: str) -> None:
    """Validate existing catalog tables for schema collisions and execute sql_text atomically in SQLite."""
    owns_conn = not isinstance(conn_or_path, sqlite3.Connection)
    conn = sqlite3.connect(str(conn_or_path)) if owns_conn else conn_or_path
    try:
        _check_sqlite_table_collisions(conn)
        stmts = [s for s in _split_sql_statements(sql_text) if not _is_tx_control(s)]
        sp = "_ontology_catalog_load"
        conn.execute(f"SAVEPOINT {sp}")
        try:
            for stmt in stmts:
                conn.execute(stmt)
        except Exception:
            conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
            conn.execute(f"RELEASE SAVEPOINT {sp}")
            raise
        conn.execute(f"RELEASE SAVEPOINT {sp}")
        if owns_conn:
            conn.commit()
    finally:
        if owns_conn:
            conn.close()
