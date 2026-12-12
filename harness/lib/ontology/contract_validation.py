"""Contract schema v1 validator for Gearbox domain-contract.json."""
from __future__ import annotations

import math
import re
from collections.abc import Iterator
from typing import Any

from lib.ontology.engine import (
    VALID_APPLICABILITY_KEYS,
    VALID_DIRECTIONS,
    VALID_GUARD_FORMATS,
    VALID_INVARIANT_OPS,
    VALID_MULTIPLICITIES,
    VALID_NOTE_KINDS,
    VALID_NOTE_SCOPES,
    VALID_POLICY_EFFECTS,
    VALID_POLICY_LIFECYCLES,
    VALID_STATUSES,
    _TYPE_CHECKS,
    _check_no_nul,
    _f,
    _identity_keys,
    resolve_entity,
)


def _check_status(rec: dict[str, Any], path: str, out: list[dict[str, Any]]) -> str | None:
    status = rec.get("status")
    if not isinstance(status, str) or status not in VALID_STATUSES:
        out.append(_f("invalid_status", path, f"{path}: status must be one of {sorted(VALID_STATUSES)}"))
        return None
    return status


def _check_target_status(
    src_status: str | None,
    target_name: str,
    targets: dict[str, Any],
    path: str,
    out: list[dict[str, Any]],
    kind: str = "entity",
) -> bool:
    if src_status == "rejected":
        return True
    target = targets.get(target_name)
    if not isinstance(target, dict):
        out.append(_f(f"unknown_{kind}", path, f"{path}: unknown target {kind} '{target_name}'"))
        return False
    t_status = target.get("status")
    if t_status == "rejected":
        out.append(_f("rejected_target", path, f"{path}: cannot reference rejected {kind} '{target_name}'"))
        return False
    if src_status == "certified" and t_status == "draft":
        out.append(_f("draft_target", path, f"{path}: certified record cannot reference draft {kind} '{target_name}'"))
        return False
    return True


def _iter_list(
    contract: dict[str, Any], key: str, out: list[dict[str, Any]], *, require_id: bool = False
) -> Iterator[tuple[str, dict[str, Any]]]:
    items = contract.get(key)
    if items is None:
        return
    if not isinstance(items, list):
        out.append(_f("invalid_section", key, f"{key} must be a list"))
        return
    seen_ids: set[str] = set()
    for idx, item in enumerate(items):
        path = f"{key}[{idx}]"
        if not isinstance(item, dict):
            out.append(_f("invalid_record", path, f"{key} entry must be an object"))
            continue
        if require_id:
            rid = item.get("id")
            if not isinstance(rid, str) or not rid or rid in seen_ids:
                out.append(_f("invalid_id", path, f"{key} requires a unique non-empty id"))
            else:
                seen_ids.add(rid)
        yield path, item


def _section_map(contract: dict[str, Any], key: str) -> dict[str, Any]:
    return raw if isinstance(raw := contract.get(key), dict) else {}


def _validate_sql_table(
    ent_path: str, sql_table: Any, resolved_fields: set[str], id_keys: list[str], out: list[dict[str, Any]]
) -> None:
    if isinstance(sql_table, str):
        if not sql_table.strip():
            out.append(_f("invalid_sql_table", f"{ent_path}.sql_table", "sql_table must be non-empty"))
        return
    if not isinstance(sql_table, dict) or not isinstance(sql_table.get("table"), str) or not sql_table["table"].strip():
        out.append(_f("invalid_sql_table", f"{ent_path}.sql_table", "sql_table must be a non-empty string or object with 'table'"))
        return
    col_map = sql_table.get("column_map", {})
    if col_map is not None and not isinstance(col_map, dict):
        out.append(_f("invalid_sql_table", f"{ent_path}.sql_table.column_map", "column_map must be an object"))
        return
    col_map, id_set, physical = col_map or {}, set(id_keys), {}
    for fname in sorted(resolved_fields | set(col_map)):
        mapped = col_map.get(fname, fname)
        if fname in id_set and mapped is None:
            out.append(_f("null_identity_column", f"{ent_path}.sql_table.column_map.{fname}", f"identity field '{fname}' cannot map to null"))
        elif mapped is None:
            continue
        elif not isinstance(mapped, str) or not mapped.strip():
            out.append(_f("invalid_column_map", f"{ent_path}.sql_table.column_map.{fname}", "mapped column must be non-empty string or null"))
        elif mapped in physical:
            out.append(_f("duplicate_physical_column", f"{ent_path}.sql_table.column_map.{fname}", f"duplicate physical column '{mapped}'"))
        else:
            physical[mapped] = fname


def _validate_entity_identity(path: str, spec: dict[str, Any], all_fields: set[str], out: list[dict[str, Any]]) -> None:
    if "identity_field" in spec and (not isinstance(spec["identity_field"], str) or spec["identity_field"] not in all_fields):
        out.append(_f("invalid_identity", f"{path}.identity_field", f"identity_field '{spec['identity_field']}' is not a resolved field"))
    if "identity_fields" in spec:
        idfs = spec["identity_fields"]
        if (
            not isinstance(idfs, list)
            or len(idfs) < 2
            or any(not isinstance(fld, str) for fld in idfs)
            or len(set(idfs)) != len(idfs)
        ):
            out.append(_f("invalid_identity", f"{path}.identity_fields", "identity_fields must list >=2 distinct fields"))
            return
        for fld in idfs:
            if fld not in all_fields:
                out.append(_f("invalid_identity", f"{path}.identity_fields", f"identity_fields member '{fld}' is not a resolved field"))


def _validate_field_constraints(fpath: str, fspec: dict[str, Any], out: list[dict[str, Any]]) -> None:
    if "regex" in fspec:
        pat = fspec["regex"]
        if not isinstance(pat, str):
            out.append(_f("invalid_regex", f"{fpath}.regex", "field regex must be a string"))
        else:
            try:
                re.compile(pat)
            except (re.error, OverflowError) as exc:
                out.append(_f("invalid_regex", f"{fpath}.regex", f"invalid field regex '{pat}': {exc}"))
    lo_val: int | float | None = None
    hi_val: int | float | None = None
    for bound_name in ("minimum", "maximum"):
        if bound_name in fspec and fspec[bound_name] is not None:
            bval = fspec[bound_name]
            is_fin = not isinstance(bval, bool) and (isinstance(bval, int) or (isinstance(bval, float) and math.isfinite(bval)))
            if not is_fin:
                out.append(_f("invalid_bound", f"{fpath}.{bound_name}", f"field {bound_name} must be a finite number"))
            elif bound_name == "minimum":
                lo_val = bval
            else:
                hi_val = bval
    if lo_val is not None and hi_val is not None and lo_val > hi_val:
        out.append(_f("invalid_bound", f"{fpath}.minimum", f"field minimum ({lo_val}) exceeds maximum ({hi_val})"))


def _validate_field_spec(
    fpath: str,
    fspec: Any,
    status: str | None,
    enums: dict[str, Any],
    lifecycles: dict[str, Any],
    out: list[dict[str, Any]],
) -> None:
    if not isinstance(fspec, dict):
        out.append(_f("invalid_field", fpath, "field spec must be an object"))
        return
    if "type" in fspec and (not isinstance(fspec["type"], str) or fspec["type"] not in _TYPE_CHECKS):
        out.append(_f("invalid_field_type", f"{fpath}.type", f"unknown field type '{fspec['type']}'"))
    _validate_field_constraints(fpath, fspec, out)
    if status == "rejected":
        return
    if "enum" in fspec:
        eref = fspec["enum"]
        if isinstance(eref, list):
            if not eref or any(not isinstance(v, str) or not v for v in eref):
                out.append(_f("invalid_enum", f"{fpath}.enum", "inline enum must be a non-empty list of strings"))
        elif isinstance(eref, str) and eref:
            _check_target_status(status, eref, enums, f"{fpath}.enum", out, kind="enum")
        else:
            out.append(_f("invalid_enum", f"{fpath}.enum", "enum reference must be a non-empty string or list of strings"))
    if "lifecycle" in fspec:
        lref = fspec["lifecycle"]
        if isinstance(lref, str) and lref:
            _check_target_status(status, lref, lifecycles, f"{fpath}.lifecycle", out, kind="lifecycle")
        else:
            out.append(_f("invalid_lifecycle", f"{fpath}.lifecycle", "lifecycle reference must be a non-empty string"))


def _validate_entity_fields(
    path: str, spec: dict[str, Any], status: str | None, enums: dict[str, Any], lifecycles: dict[str, Any], out: list[dict[str, Any]]
) -> None:
    for bucket_name in ("required_fields", "optional_fields"):
        bucket = spec.get(bucket_name)
        if bucket is None:
            continue
        if not isinstance(bucket, dict):
            out.append(_f("invalid_fields", f"{path}.{bucket_name}", f"{bucket_name} must be an object"))
            continue
        for fname, fspec in bucket.items():
            _validate_field_spec(f"{path}.{bucket_name}.{fname}", fspec, status, enums, lifecycles, out)


def _validate_entities(contract: dict[str, Any], out: list[dict[str, Any]]) -> None:
    entities = contract.get("entities")
    if entities is None:
        return
    if not isinstance(entities, dict):
        out.append(_f("invalid_section", "entities", "entities must be an object"))
        return
    enums, lifecycles = _section_map(contract, "enums"), _section_map(contract, "lifecycles")
    for name, spec in entities.items():
        path = f"entities.{name}"
        if not isinstance(spec, dict):
            out.append(_f("invalid_record", path, "entity must be an object"))
            continue
        status = _check_status(spec, path, out)
        _check_no_nul(spec, path, "metadata", out)
        _validate_entity_fields(path, spec, status, enums, lifecycles, out)
        if spec.get("inherits") is not None:
            _check_target_status(status, str(spec["inherits"]), entities, f"{path}.inherits", out)
        if "identity_field" in spec and "identity_fields" in spec:
            out.append(_f("mutually_exclusive_identity", path, "identity_field and identity_fields are mutually exclusive"))
        try:
            resolved = resolve_entity(contract, name)
        except ValueError as exc:
            out.append(_f("inheritance_error", path, str(exc)))
            continue
        all_fields = set(resolved["all_fields"])
        _validate_entity_identity(path, spec, all_fields, out)
        if "sql_table" in spec:
            _validate_sql_table(path, spec["sql_table"], all_fields, _identity_keys(resolved), out)


def _validate_relations(contract: dict[str, Any], out: list[dict[str, Any]]) -> None:
    entities = _section_map(contract, "entities")
    for path, rel in _iter_list(contract, "relations", out, require_id=True):
        status = _check_status(rel, path, out)
        _check_no_nul(rel, path, "metadata", out)
        mult = rel.get("multiplicity")
        if not isinstance(mult, str) or mult not in VALID_MULTIPLICITIES:
            out.append(_f("invalid_multiplicity", f"{path}.multiplicity", "invalid multiplicity"))
        direction = rel.get("direction", "directed")
        if not isinstance(direction, str) or direction not in VALID_DIRECTIONS:
            out.append(_f("invalid_direction", f"{path}.direction", "invalid direction"))
        _check_target_status(status, str(rel.get("source", "")), entities, f"{path}.source", out)
        _check_target_status(status, str(rel.get("target", "")), entities, f"{path}.target", out)


def _validate_note_target(
    contract: dict[str, Any],
    note: dict[str, Any],
    status: str | None,
    entities: dict[str, Any],
    repo_name: Any,
    path: str,
    out: list[dict[str, Any]],
) -> None:
    scope, target = note.get("scope"), note.get("target")
    if not isinstance(scope, str) or scope not in VALID_NOTE_SCOPES or not isinstance(target, str) or not target:
        out.append(_f("invalid_note_target", f"{path}.target", "invalid scope or empty target"))
        return
    if status == "rejected":
        return
    if scope == "repo":
        allowed = {"*"} | ({repo_name} if isinstance(repo_name, str) and repo_name else set())
        if target not in allowed:
            out.append(_f("invalid_note_target", f"{path}.target", f"repo target must be '*' or '{repo_name}'"))
    elif scope == "entity":
        _check_target_status(status, target, entities, f"{path}.target", out)
    elif scope == "field":
        parts = target.split(".")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            out.append(_f("invalid_note_target", f"{path}.target", "field target must be '<entity>.<field>'"))
            return
        if _check_target_status(status, parts[0], entities, f"{path}.target", out):
            try:
                resolved = resolve_entity(contract, parts[0])
            except ValueError:
                return
            if parts[1] not in resolved["all_fields"]:
                out.append(_f("unknown_field", f"{path}.target", f"field '{parts[1]}' not found on entity '{parts[0]}'"))


def _validate_data_notes(contract: dict[str, Any], out: list[dict[str, Any]]) -> None:
    entities = _section_map(contract, "entities")
    repo_name = (contract.get("meta") or {}).get("repo") if isinstance(contract.get("meta"), dict) else None
    for path, note in _iter_list(contract, "data_notes", out, require_id=True):
        status = _check_status(note, path, out)
        for fk in ("id", "scope", "target", "kind", "content", "canonical_source"):
            if fk in note:
                _check_no_nul(note[fk], path, fk, out)
        kind = note.get("kind")
        if not isinstance(kind, str) or kind not in VALID_NOTE_KINDS:
            out.append(_f("invalid_note_kind", f"{path}.kind", f"invalid data_note kind '{kind}'"))
        if not isinstance(note.get("content"), str) or not note["content"].strip():
            out.append(_f("invalid_note_content", f"{path}.content", "data_note content must be non-empty"))
        _validate_note_target(contract, note, status, entities, repo_name, path, out)


def _validate_exclude_patterns(path: str, pats: Any, out: list[dict[str, Any]]) -> None:
    if not isinstance(pats, list):
        out.append(_f("invalid_bare_word", f"{path}.exclude_patterns", "exclude_patterns must be a list of non-empty regex strings"))
        return
    for pidx, pat in enumerate(pats):
        if not isinstance(pat, str) or not pat:
            out.append(_f("invalid_bare_word", f"{path}.exclude_patterns[{pidx}]", "exclude_pattern must be a non-empty regex string"))
            continue
        try:
            re.compile(pat)
        except (re.error, OverflowError) as exc:
            out.append(_f("invalid_bare_word", f"{path}.exclude_patterns[{pidx}]", f"invalid exclude_pattern regex '{pat}': {exc}"))


def _validate_misc_sections(contract: dict[str, Any], out: list[dict[str, Any]]) -> None:
    enums = contract.get("enums")
    if enums is not None and not isinstance(enums, dict):
        out.append(_f("invalid_section", "enums", "enums must be an object"))
    elif isinstance(enums, dict):
        for name, spec in enums.items():
            path = f"enums.{name}"
            if not isinstance(spec, dict):
                out.append(_f("invalid_record", path, "enum must be an object"))
                continue
            _check_status(spec, path, out)
            vals = spec.get("values")
            if not isinstance(vals, list) or not vals or any(not isinstance(v, str) or not v for v in vals):
                out.append(_f("invalid_enum", f"{path}.values", "enum values must be a non-empty list of strings"))
    for path, item in _iter_list(contract, "forbidden_bare_words", out):
        _check_status(item, path, out)
        if not isinstance(item.get("term"), str) or not item["term"]:
            out.append(_f("invalid_bare_word", path, "term must be non-empty"))
        if (pats := item.get("exclude_patterns")) is not None:
            _validate_exclude_patterns(path, pats, out)
    for path, item in _iter_list(contract, "measures", out, require_id=True):
        _check_status(item, path, out)
        _check_no_nul(item, path, "metadata", out)
        for rk in ("unit", "time_grain", "zero_or_null_behavior", "expression"):
            if not isinstance(item.get(rk), str) or not item[rk]:
                out.append(_f("invalid_measure", f"{path}.{rk}", f"measure missing '{rk}'"))


def _validate_lifecycle_body(path: str, lc: dict[str, Any], out: list[dict[str, Any]]) -> None:
    raw_states = lc.get("states")
    if not isinstance(raw_states, list) or not raw_states or any(not isinstance(s, str) or not s for s in raw_states):
        out.append(_f("invalid_lifecycle", path, "lifecycle states must be a non-empty list of strings"))
        return
    states = set(raw_states)
    raw_transitions = lc.get("transitions")
    if raw_transitions is None:
        return
    if not isinstance(raw_transitions, dict):
        out.append(_f("invalid_lifecycle", path, "lifecycle transitions must be an object"))
        return
    for src, targets in raw_transitions.items():
        if not isinstance(src, str) or src not in states or not isinstance(targets, list):
            out.append(_f("invalid_lifecycle", path, "lifecycle states or transitions invalid"))
            return
        if any(not isinstance(t, str) or t not in states for t in targets):
            out.append(_f("invalid_lifecycle", path, "lifecycle states or transitions invalid"))
            return


def _validate_lifecycles_and_rules(contract: dict[str, Any], out: list[dict[str, Any]]) -> None:
    lifecycles = contract.get("lifecycles")
    if lifecycles is not None and not isinstance(lifecycles, dict):
        out.append(_f("invalid_section", "lifecycles", "lifecycles must be an object"))
    elif isinstance(lifecycles, dict):
        for name, lc in lifecycles.items():
            path = f"lifecycles.{name}"
            if not isinstance(lc, dict):
                out.append(_f("invalid_record", path, "lifecycle must be an object"))
                continue
            _check_status(lc, path, out)
            _validate_lifecycle_body(path, lc, out)
    for path, pol in _iter_list(contract, "policies", out, require_id=True):
        _check_status(pol, path, out)
        eff, pol_lc = pol.get("effect"), pol.get("lifecycle")
        if not isinstance(eff, str) or eff not in VALID_POLICY_EFFECTS or not isinstance(pol_lc, str) or pol_lc not in VALID_POLICY_LIFECYCLES:
            out.append(_f("invalid_policy", path, "invalid policy effect or lifecycle"))
        app = pol.get("applicability")
        if not isinstance(app, dict) or not set(app).issubset(VALID_APPLICABILITY_KEYS):
            out.append(_f("invalid_policy", f"{path}.applicability", "applicability may only use kind, target_entity, context"))


def _validate_invariants_and_guards(contract: dict[str, Any], out: list[dict[str, Any]]) -> None:
    entities = _section_map(contract, "entities")
    for path, inv in _iter_list(contract, "invariants", out, require_id=True):
        _check_status(inv, path, out)
        rule = inv.get("pass_rule")
        op = rule.get("op") if isinstance(rule, dict) else None
        if not isinstance(rule, dict) or not isinstance(op, str) or op not in VALID_INVARIANT_OPS or "metric" not in rule or "value" not in rule:
            out.append(_f("invalid_invariant", f"{path}.pass_rule", "invalid pass_rule"))
    for path, guard in _iter_list(contract, "runtime_guards", out):
        status = _check_status(guard, path, out)
        glob_str = guard.get("path_glob")
        if not isinstance(glob_str, str) or not glob_str or glob_str.startswith("/"):
            out.append(_f("invalid_guard", f"{path}.path_glob", "path_glob must be a non-empty repo-relative glob"))
        fmt = guard.get("format")
        if not isinstance(fmt, str) or fmt not in VALID_GUARD_FORMATS:
            out.append(_f("invalid_guard", f"{path}.format", "format must be frontmatter or json"))
        _check_target_status(status, str(guard.get("entity", "")), entities, f"{path}.entity", out)


def validate_contract(contract: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate a domain-contract.json object against schema v1 rules."""
    if not isinstance(contract, dict):
        return [_f("invalid_root", "$", "contract must be a JSON object")]
    out: list[dict[str, Any]] = []
    meta = contract.get("meta")
    if meta is not None and (not isinstance(meta, dict) or meta.get("schema_version") != 1):
        out.append(_f("invalid_meta", "meta.schema_version", "meta.schema_version must be 1"))
    for fn in (_validate_entities, _validate_relations, _validate_data_notes, _validate_misc_sections, _validate_lifecycles_and_rules, _validate_invariants_and_guards):
        fn(contract, out)
    return out
