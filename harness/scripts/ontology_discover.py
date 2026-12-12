#!/usr/bin/env python3
"""Bottom-up stdlib-only repository ontology discoverer with certified-edit preservation."""
from __future__ import annotations

import argparse
import ast
import copy
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from lib.ontology import load_contract, parse_frontmatter, validate_contract  # noqa: E402
from lib.ontology import spec_extract as _spec  # noqa: E402
from lib.ontology.context_docs import _main_checkout_name, _scan_context_and_adrs  # noqa: E402
from lib.ontology.ddl_extract import extract_sql_ontology  # noqa: E402
from lib.ontology.locator import _clean_git_env  # noqa: E402

_ENUM_BASES = frozenset({"Enum", "StrEnum", "IntEnum", "Flag", "IntFlag"})
_MODEL_BASES = frozenset({"BaseModel", "TypedDict"})
_CONST_ENUM_EXACT = frozenset({"TIERS", "EDGE_TYPES", "CLASSIFICATIONS"})
_CONST_ENUM_PREFIXES = ("VALID_", "ALLOWED_")
_CONST_ENUM_SUFFIXES = ("_TYPES", "_TIERS", "_STATUSES", "_STATES", "_KINDS", "_PREFIXES")
_SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules", ".venv", ".venv-ci", ".tox", ".mypy_cache"})
_SKIP_PATH_DIRS = _SKIP_DIRS | frozenset({"tests", "eval", "evals", "_plans", "_evidence", "vendor", "archive", "fixtures"})
_DATE_VAL_RE = re.compile(r"^(?:\{\{date\}\}|\d{4}-\d{2}-\d{2})$")
_PY_TYPE_MAP = {
    "str": "string", "int": "integer", "float": "number", "bool": "boolean",
    "list": "array", "dict": "object", "date": "date", "datetime": "datetime",
}
_SEQ_ANN_BASES = frozenset({"list", "List", "Sequence", "Iterable", "set", "Set", "frozenset", "tuple", "Tuple"})


def _to_snake(name: str) -> str:
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    return re.sub(r"[^a-z0-9]+", "_", s2.lower()).strip("_")


def _is_skipped_path(relpath: str) -> bool:
    parts = Path(relpath).parts
    fname = parts[-1] if parts else ""
    return any(p in _SKIP_PATH_DIRS for p in parts[:-1]) or (
        fname.endswith(".py") and (fname.startswith(("test_", "conftest")) or fname.endswith("_test.py"))
    )


def list_tracked_files(repo_root: Path) -> list[str]:
    """List tracked non-test/eval files plus untracked non-ignored doc/spec/CONTEXT/ADR/template files."""
    base_cmd = ["git", "-C", str(repo_root), "-c", "core.fsmonitor=false", "ls-files", "-z"]
    git_env = _clean_git_env()
    proc = subprocess.run(base_cmd, capture_output=True, check=False, env=git_env)
    if proc.returncode == 0:
        tracked = {p for p in proc.stdout.decode("utf-8", errors="surrogateescape").split("\0") if p and not _is_skipped_path(p)}
        extra = subprocess.run([*base_cmd, "--others", "--exclude-standard"], capture_output=True, check=False, env=git_env)
        if extra.returncode == 0:
            tracked.update(p for p in extra.stdout.decode("utf-8", errors="surrogateescape").split("\0") if p and not _is_skipped_path(p) and _spec.is_discoverable_doc_path(p))
        return sorted(tracked)
    return sorted(p.relative_to(repo_root).as_posix() for p in repo_root.rglob("*") if p.is_file() and not p.is_symlink() and not _is_skipped_path(p.relative_to(repo_root).as_posix()))


def _attr_name(node: ast.AST) -> str:
    return node.id if isinstance(node, ast.Name) else (node.attr if isinstance(node, ast.Attribute) else "")


def _extract_str_seq(node: ast.AST) -> list[str] | None:
    if isinstance(node, ast.Call) and _attr_name(node.func) in ("frozenset", "set", "tuple", "list"):
        return _extract_str_seq(node.args[0]) if len(node.args) == 1 else None
    if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return None
    vals = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value]
    deduped = list(dict.fromkeys(vals))
    return deduped if len(vals) == len(node.elts) and len(deduped) >= 2 else None


def _extract_literal_values(node: ast.AST) -> list[str] | None:
    if not isinstance(node, ast.Subscript) or _attr_name(node.value) != "Literal":
        return None
    elts = list(node.slice.elts) if isinstance(node.slice, ast.Tuple) else [node.slice]
    vals = [e.value for e in elts if isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value]
    deduped = list(dict.fromkeys(vals))
    return deduped if len(deduped) == len(elts) and deduped else None


def _is_const_enum_name(name: str) -> bool:
    return name.isupper() and not name.startswith("_") and (
        name in _CONST_ENUM_EXACT or name.startswith(_CONST_ENUM_PREFIXES) or name.endswith(_CONST_ENUM_SUFFIXES)
    )


def _annotation_to_field(ann: ast.AST) -> tuple[dict[str, Any], bool]:
    if lit_vals := _extract_literal_values(ann):
        return {"type": "string", "enum": lit_vals}, False
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        non_none = [s for s in (ann.left, ann.right) if not (isinstance(s, ast.Constant) and s.value is None)]
        if len(non_none) == 1:
            return _annotation_to_field(non_none[0])[0], True
    if isinstance(ann, ast.Subscript):
        base = _attr_name(ann.value)
        if base == "Optional":
            return _annotation_to_field(ann.slice)[0], True
        if base in _SEQ_ANN_BASES or base in ("dict", "Dict", "Mapping"):
            return {"type": "array" if base in _SEQ_ANN_BASES else "object"}, False
    return {"type": _PY_TYPE_MAP.get(_attr_name(ann), "string")}, False


def _has_dataclass_decorator(cls: ast.ClassDef) -> bool:
    return any(_attr_name(d.func if isinstance(d, ast.Call) else d) == "dataclass" for d in cls.decorator_list)


def _extract_class_fields(cls: ast.ClassDef) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    req, opt = {}, {}
    for stmt in cls.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and not stmt.target.id.startswith("_"):
            fspec, is_opt = _annotation_to_field(stmt.annotation)
            (opt if is_opt or stmt.value is not None else req)[stmt.target.id] = fspec
    return req, opt


def _record_py_class(node: ast.ClassDef, relpath: str, enums: dict[str, dict[str, Any]], raw_classes: dict[str, dict[str, Any]]) -> None:
    bases = [_attr_name(b) for b in node.bases if _attr_name(b)]
    if any(b in _ENUM_BASES for b in bases):
        vals = [s.value.value for s in node.body if isinstance(s, (ast.Assign, ast.AnnAssign)) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str) and s.value.value]
        if deduped := list(dict.fromkeys(vals)):
            enums.setdefault(_to_snake(node.name), {"values": deduped, "canonical_source": f"{relpath}:{node.lineno}", "status": "draft"})
    else:
        is_model = _has_dataclass_decorator(node) or any(b in _MODEL_BASES for b in bases)
        if node.name not in raw_classes or (is_model and not raw_classes[node.name]["is_model"]):
            req, opt = _extract_class_fields(node)
            raw_classes[node.name] = {"bases": bases, "is_model": is_model, "required_fields": req, "optional_fields": opt, "canonical_source": f"{relpath}:{node.lineno}"}


def _record_py_assign(target_name: str, value: ast.AST, lineno: int, relpath: str, enums: dict[str, dict[str, Any]]) -> None:
    vals = _extract_literal_values(value) or (_extract_str_seq(value) if _is_const_enum_name(target_name) else None)
    if vals:
        enums.setdefault(_to_snake(target_name), {"values": vals, "canonical_source": f"{relpath}:{lineno}", "status": "draft"})


def _scan_python_file(relpath: str, source: str, enums: dict[str, dict[str, Any]], raw_classes: dict[str, dict[str, Any]]) -> None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            _record_py_class(node, relpath, enums, raw_classes)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            _record_py_assign(node.targets[0].id, node.value, node.lineno, relpath, enums)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            _record_py_assign(node.target.id, node.value, node.lineno, relpath, enums)


def _resolve_model_classes(raw_classes: dict[str, dict[str, Any]]) -> set[str]:
    resolved = {name for name, info in raw_classes.items() if info["is_model"]}
    while added := {n for n, info in raw_classes.items() if n not in resolved and any(b in resolved for b in info["bases"])}:
        resolved |= added
    return resolved


def _creates_cycle(entities: dict[str, dict[str, Any]], child: str, parent: str) -> bool:
    cur: str | None = parent
    seen = {child}
    while cur:
        if cur in seen:
            return True
        seen.add(cur)
        spec = entities.get(cur)
        cur = spec.get("inherits") if isinstance(spec, dict) else None
    return False


def _finalize_python_entities(raw_classes: dict[str, dict[str, Any]], entities: dict[str, dict[str, Any]]) -> None:
    model_names = _resolve_model_classes(raw_classes)
    name_map = {cls_name: _to_snake(cls_name) for cls_name in model_names}
    for cls_name in sorted(model_names):
        info, ename = raw_classes[cls_name], name_map[cls_name]
        if not ename or ename in entities:
            continue
        ent: dict[str, Any] = {"canonical_source": info["canonical_source"], "status": "draft"}
        for base in info["bases"]:
            parent = name_map.get(base, "")
            if parent and parent != ename and not _creates_cycle(entities, ename, parent):
                ent["inherits"] = parent
                break
        ent.update({k: info[k] for k in ("required_fields", "optional_fields") if info[k]})
        entities[ename] = ent


def _frontmatter_field_spec(val: Any) -> tuple[dict[str, Any], bool]:
    if isinstance(val, list):
        return {"type": "array"}, True
    for py_t, schema_t in ((bool, "boolean"), (int, "integer"), (float, "number")):
        if isinstance(val, py_t):
            return {"type": schema_t}, False
    if isinstance(val, str) and val.strip():
        return {"type": "date" if _DATE_VAL_RE.match(val.strip()) else "string"}, False
    return {"type": "string"}, True


def _scan_template_frontmatter(repo_root: Path, relpaths: list[str], entities: dict[str, dict[str, Any]]) -> None:
    for relpath in relpaths:
        if not relpath.endswith(".md") or "templates" not in Path(relpath).parts[:-1]:
            continue
        if (text := _spec.read_contained_text(repo_root, relpath)) is None:
            continue
        fm, _errs = parse_frontmatter(text)
        ename = f"template_{_to_snake(Path(relpath).stem)}"
        if not fm or ename in entities:
            continue
        req, opt = {}, {}
        for k, v in fm.items():
            fspec, is_opt = _frontmatter_field_spec(v)
            (opt if is_opt else req)[k] = fspec
        entities[ename] = {
            "canonical_source": f"{relpath}:1", "status": "draft",
            **({"required_fields": req} if req else {}), **({"optional_fields": opt} if opt else {}),
        }


def discover_repo(repo_root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Scan repo_root read-only and return (draft_contract, run_report)."""
    relpaths = [p for p in list_tracked_files(repo_root) if _spec.is_contained_regular_file(repo_root, p) is not None]
    sql_entities, sql_enums, sql_relations = extract_sql_ontology(repo_root, relpaths)
    enums, entities, raw_classes = dict(sql_enums), dict(sql_entities), {}
    for relpath in relpaths:
        if relpath.endswith(".py") and (src := _spec.read_contained_text(repo_root, relpath)) is not None:
            _scan_python_file(relpath, src, enums, raw_classes)
    _finalize_python_entities(raw_classes, entities)
    _scan_template_frontmatter(repo_root, relpaths, entities)
    bare_words, glossary_terms, adr_titles, glossary_path = _scan_context_and_adrs(repo_root, relpaths)
    spec_entities, spec_notes, spec_glossary = _spec.extract_spec_ontology(repo_root, relpaths)
    for ename, spec_ent in spec_entities.items():
        entities.setdefault(ename, spec_ent)
    glossary_terms.extend(spec_glossary)
    meta: dict[str, Any] = {"schema_version": 1, "repo": _main_checkout_name(repo_root), **({"glossary_path": glossary_path} if glossary_path else {})}
    contract: dict[str, Any] = {
        "meta": meta,
        **({"enums": dict(sorted(enums.items()))} if enums else {}),
        **({"forbidden_bare_words": bare_words} if bare_words else {}),
        **({"entities": dict(sorted(entities.items()))} if entities else {}),
        **({"relations": sql_relations} if sql_relations else {}),
        **({"data_notes": spec_notes} if spec_notes else {}),
    }
    report: dict[str, Any] = {
        "repo": str(repo_root), "scanned_files": len(relpaths),
        "discovered_counts": {"enums": len(enums), "forbidden_bare_words": len(bare_words), "entities": len(entities), "sql_tables": len(sql_entities), "relations": len(sql_relations), "data_notes": len(spec_notes)},
        "glossary_terms": glossary_terms, "adr_titles": adr_titles,
        "source_changes": [], "unmapped_sources": [], "skipped_rejected": [], "unresolved_dependencies": [],
    }
    return contract, report


def _record_differs(section: str, cur: dict[str, Any], disc: dict[str, Any]) -> bool:
    if section == "enums":
        return cur.get("values") != disc.get("values")
    if section == "entities":
        return any((cur.get(k) or {}) != (disc.get(k) or {}) for k in ("required_fields", "optional_fields")) or any(
            cur.get(k) != disc.get(k) for k in ("sql_table", "identity_field", "identity_fields")
        )
    return cur.get("canonical_source") != disc.get("canonical_source")


def _certified_entity_refs(contract: dict[str, Any], refs: dict[str, set[str]]) -> None:
    for spec in (contract.get("entities") or {}).values():
        if not isinstance(spec, dict) or spec.get("status") != "certified":
            continue
        if isinstance(parent := spec.get("inherits"), str) and parent:
            refs["entities"].add(parent)
        for bucket in (spec.get("required_fields"), spec.get("optional_fields")):
            if isinstance(bucket, dict):
                refs["enums"].update(f["enum"] for f in bucket.values() if isinstance(f, dict) and isinstance(f.get("enum"), str) and f["enum"])


def _certified_referenced_keys(contract: dict[str, Any]) -> dict[str, set[str]]:
    refs: dict[str, set[str]] = {"enums": set(), "entities": set()}
    _certified_entity_refs(contract, refs)
    for rel in contract.get("relations") or []:
        if isinstance(rel, dict) and rel.get("status") == "certified":
            refs["entities"].update(v for k in ("source", "target") if isinstance(v := rel.get(k), str) and v)
    for rec in (contract.get("runtime_guards") or []) + (contract.get("policies") or []):
        if isinstance(rec, dict) and rec.get("status") == "certified":
            ent = rec.get("entity") or (rec.get("applicability") or {}).get("target_entity")
            if isinstance(ent, str) and ent:
                refs["entities"].add(ent)
    for note in contract.get("data_notes") or []:
        if isinstance(note, dict) and note.get("status") == "certified" and note.get("scope") in ("entity", "field"):
            if isinstance(tgt := note.get("target"), str) and tgt:
                refs["entities"].add(tgt.split(".", 1)[0])
    return refs


def _merge_dict_section(
    section: str, existing_map: dict[str, Any], discovered_map: dict[str, Any], report: dict[str, Any], protected: set[str] | None = None
) -> dict[str, Any]:
    merged, protected_keys = copy.deepcopy(existing_map), protected or set()
    for key, disc_rec in discovered_map.items():
        if key not in merged:
            merged[key] = copy.deepcopy(disc_rec)
            continue
        cur = merged[key]
        status = cur.get("status") if isinstance(cur, dict) else None
        if status == "certified" or (status == "draft" and key in protected_keys):
            if _record_differs(section, cur, disc_rec):
                report["source_changes"].append({"section": section, "key": key, "certified_source": cur.get("canonical_source"), "discovered_source": disc_rec.get("canonical_source")})
        elif status == "rejected":
            report["skipped_rejected"].append({"section": section, "key": key})
        elif section == "entities" and isinstance(cur, dict) and isinstance(disc_rec, dict):
            merged[key] = _spec.merge_draft_entity(cur, disc_rec)
        else:
            merged[key] = copy.deepcopy(disc_rec)
    return merged


def _merge_list_section(
    section: str, key_fn: Any, existing_list: list[Any], discovered_list: list[Any], report: dict[str, Any]
) -> list[Any]:
    merged = copy.deepcopy(existing_list)
    index = {key_fn(item): idx for idx, item in enumerate(merged) if isinstance(item, dict)}
    for disc_rec in discovered_list:
        k = key_fn(disc_rec)
        if k not in index:
            merged.append(copy.deepcopy(disc_rec))
            index[k] = len(merged) - 1
            continue
        cur = merged[index[k]]
        status = cur.get("status")
        if status == "certified":
            if _record_differs(section, cur, disc_rec):
                report["source_changes"].append({"section": section, "key": k, "certified_source": cur.get("canonical_source"), "discovered_source": disc_rec.get("canonical_source")})
        elif status == "rejected":
            report["skipped_rejected"].append({"section": section, "key": k})
        else:
            merged[index[k]] = copy.deepcopy(disc_rec)
    return merged


def _check_unmapped_sources(contract: dict[str, Any], repo_root: Path, report: dict[str, Any]) -> None:
    items: list[tuple[str, str, dict[str, Any]]] = [
        (sec, key, rec) for sec in ("enums", "entities") for key, rec in (contract.get(sec) or {}).items() if isinstance(rec, dict)
    ] + [
        (sec, str(rec.get(kf, "")), rec) for sec, kf in (("forbidden_bare_words", "term"), ("relations", "id"), ("data_notes", "id")) for rec in (contract.get(sec) or []) if isinstance(rec, dict)
    ]
    for sec, key, rec in items:
        src = rec.get("canonical_source")
        if rec.get("status") == "certified" and isinstance(src, str) and src and not (repo_root / src.split(":", 1)[0]).exists():
            report["unmapped_sources"].append({"section": sec, "key": key, "canonical_source": src})


def _filter_rejected_draft_relations(
    relations: list[Any], rejected_entities: set[str], unresolved: list[dict[str, Any]]
) -> list[Any]:
    kept: list[Any] = []
    for rel in relations:
        if isinstance(rel, dict) and rel.get("status") not in ("certified", "rejected"):
            bad_refs = list(dict.fromkeys(rel[k] for k in ("source", "target") if rel.get(k) in rejected_entities))
            if bad_refs:
                for ref in bad_refs:
                    unresolved.append({"section": "relations", "key": str(rel.get("id", "")), "referenced_section": "entities", "referenced_key": ref, "reason": "rejected"})
                continue
        kept.append(rel)
    return kept


def _sanitize_draft_rejected_refs(merged: dict[str, Any], report: dict[str, Any]) -> None:
    rejected_entities = {k for k, v in (merged.get("entities") or {}).items() if isinstance(v, dict) and v.get("status") == "rejected"}
    rejected_enums = {k for k, v in (merged.get("enums") or {}).items() if isinstance(v, dict) and v.get("status") == "rejected"}
    unresolved = report.setdefault("unresolved_dependencies", [])
    for ename, ent in (merged.get("entities") or {}).items():
        if not isinstance(ent, dict) or ent.get("status") != "draft":
            continue
        if ent.get("inherits") in rejected_entities:
            ent.pop("inherits", None)
        for bucket in ("required_fields", "optional_fields"):
            for fname, fspec in (ent.get(bucket) or {}).items():
                if isinstance(fspec, dict) and isinstance(fspec.get("enum"), str) and fspec["enum"] in rejected_enums:
                    unresolved.append({"section": "entities", "key": f"{ename}.{fname}", "referenced_section": "enums", "referenced_key": fspec.pop("enum"), "reason": "rejected"})
    if "relations" in merged:
        merged["relations"] = _filter_rejected_draft_relations(merged.get("relations") or [], rejected_entities, unresolved)


def merge_contracts(existing: dict[str, Any], discovered: dict[str, Any], repo_root: Path, report: dict[str, Any]) -> dict[str, Any]:
    """Merge discovered drafts into existing contract, preserving certified, rejected, and human sections."""
    merged = copy.deepcopy(existing)
    protected = _certified_referenced_keys(merged)
    if "meta" not in merged and "meta" in discovered:
        merged["meta"] = copy.deepcopy(discovered["meta"])
    for sec in ("enums", "entities"):
        if discovered.get(sec) or sec in merged:
            merged[sec] = _merge_dict_section(sec, merged.get(sec) or {}, discovered.get(sec) or {}, report, protected[sec])
    for sec, kf in (("forbidden_bare_words", lambda r: str(r.get("term", "")).lower()), ("relations", lambda r: str(r.get("id", "")))):
        if discovered.get(sec) or sec in merged:
            merged[sec] = _merge_list_section(sec, kf, merged.get(sec) or [], discovered.get(sec) or [], report)
    if discovered.get("data_notes") or "data_notes" in merged:
        merged["data_notes"] = _spec.merge_data_notes(merged.get("data_notes") or [], discovered.get("data_notes") or [], report)
    _sanitize_draft_rejected_refs(merged, report)
    _spec.sanitize_rejected_data_notes(merged, report)
    _check_unmapped_sources(merged, repo_root, report)
    return merged


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Discover draft domain-contract.json from a repository.")
    p.add_argument("--repo", default=".", help="Target repository path (read-only).")
    p.add_argument("--output", help="Output path for emitted domain-contract.json.")
    p.add_argument("--merge", help="Existing domain-contract.json to merge into (preserving certified entries).")
    p.add_argument("--report", help="Optional path to write the discovery run report JSON.")
    p.add_argument("--force", action="store_true", help="Allow overwriting an existing --output file without --merge.")
    p.add_argument("--json", action="store_true", help="Print discovery summary JSON to stdout.")
    args = p.parse_args(argv)
    repo_root = Path(args.repo).expanduser().resolve()
    contract, report = discover_repo(repo_root)
    try:
        if args.output:
            contract, findings = _spec.write_discovery_output(
                output_path=args.output, merge_path=args.merge, discovered=contract, repo_root=repo_root,
                report=report, force=args.force, load_fn=load_contract, merge_fn=merge_contracts, validate_fn=validate_contract,
            )
        else:
            if args.merge:
                contract = merge_contracts(load_contract(_spec.validate_external_io_path(args.merge, repo_root=repo_root)), contract, repo_root, report)
            findings = validate_contract(contract)
        report["valid"], report["validation_findings"] = len(findings) == 0, findings
        if findings and args.output and not args.json:
            print(json.dumps(findings, indent=2), file=sys.stderr)
        if args.report:
            _spec.write_report_locked(args.report, json.dumps(report, indent=2) + "\n", repo_root=repo_root, force=args.force, protected=(args.output, args.merge))
    except (ValueError, _spec.ContractConflictError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json or not args.output:
        print(json.dumps(report if args.output else contract, indent=2))
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
