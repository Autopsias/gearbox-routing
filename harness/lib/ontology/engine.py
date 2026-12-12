"""Core stdlib-only ontology engine for Gearbox domain-contract.json v1."""
from __future__ import annotations

import difflib
import json
import math
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

VALID_STATUSES = frozenset({"draft", "certified", "rejected"})
VALID_MULTIPLICITIES = frozenset({"1:1", "1:N", "M:N"})
VALID_DIRECTIONS = frozenset({"directed", "bidirectional"})
VALID_NOTE_SCOPES = frozenset({"repo", "entity", "field"})
VALID_NOTE_KINDS = frozenset({"grain_warning", "unit_rule", "time_policy", "source_caveat", "join_warning", "business_definition"})
VALID_POLICY_EFFECTS = frozenset({"allow", "deny", "escalate"})
VALID_POLICY_LIFECYCLES = frozenset({"active", "retired", "superseded"})
VALID_INVARIANT_OPS = frozenset({"==", "!=", ">=", "<=", ">", "<"})
VALID_GUARD_FORMATS = frozenset({"frontmatter", "json"})
VALID_FIELD_TYPES = frozenset({"string", "integer", "number", "boolean", "array", "object", "date", "datetime"})
VALID_APPLICABILITY_KEYS = frozenset({"kind", "target_entity", "context"})
FALLBACK_LIST_LIMIT = 20

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")
def _is_finite_number(val: Any) -> bool:
    return not isinstance(val, bool) and (isinstance(val, int) or (isinstance(val, float) and math.isfinite(val)))


_TYPE_CHECKS: dict[str, Any] = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": _is_finite_number,
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "date": lambda v: isinstance(v, str) and bool(_DATE_RE.match(v)),
    "datetime": lambda v: isinstance(v, str) and bool(_DATETIME_RE.match(v)),
}


def suggest_closest(value: str, allowed: Sequence[str], *, n: int = 3, cutoff: float = 0.6) -> list[str]:
    """Return close matches, or every allowed value when <=20 and none pass cutoff."""
    allowed_list = [str(item) for item in allowed]
    matches = difflib.get_close_matches(str(value), allowed_list, n=n, cutoff=cutoff)
    if matches:
        return matches
    return list(allowed_list) if len(allowed_list) <= FALLBACK_LIST_LIMIT else []


def load_contract(path: str | Path) -> dict[str, Any]:
    """Load a domain-contract.json file as a dict."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("domain-contract.json root must be a JSON object")
    return raw


def _f(code: str, path: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "path": path, "message": message, **extra}


def _check_no_nul(value: Any, record_ref: str, field_name: str, out: list[dict[str, Any]]) -> None:
    if isinstance(value, str) and "\x00" in value:
        out.append(_f("nul_byte", f"{record_ref}.{field_name}", f"{record_ref}.{field_name} contains embedded NUL"))
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _check_no_nul(item, record_ref, f"{field_name}[{idx}]", out)
    elif isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and "\x00" in k:
                out.append(_f("nul_byte", f"{record_ref}.{field_name}", f"{record_ref}.{field_name} key contains embedded NUL"))
            _check_no_nul(v, record_ref, f"{field_name}.{k}", out)


def _merge_field_bucket(
    bucket: Any, target: dict[str, dict[str, Any]], other: dict[str, dict[str, Any]], *, label: str
) -> None:
    if bucket is None:
        return
    if not isinstance(bucket, dict):
        raise ValueError(f"{label} must be an object")
    for fname, fspec in bucket.items():
        if not isinstance(fname, str) or not isinstance(fspec, dict):
            raise ValueError(f"{label}.{fname} must be an object")
        target[fname] = dict(fspec)
        other.pop(fname, None)


def resolve_entity(contract: dict[str, Any], entity_name: str) -> dict[str, Any]:
    """Flatten single inheritance for entity_name, raising ValueError on cycles or missing entity."""
    entities = contract.get("entities", {})
    if not isinstance(entities, dict) or entity_name not in entities:
        raise ValueError(f"Unknown entity: {entity_name}")
    chain, seen, cur = [], set(), entity_name
    while cur is not None:
        if cur in seen:
            raise ValueError(f"Inheritance cycle detected: {' -> '.join([*chain, cur])}")
        if cur not in entities or not isinstance(entities[cur], dict):
            raise ValueError(f"Unknown parent entity: {cur}")
        seen.add(cur)
        chain.append(cur)
        parent = entities[cur].get("inherits")
        cur = parent if isinstance(parent, str) and parent else None
    lineage = list(reversed(chain))
    req: dict[str, dict[str, Any]] = {}
    opt: dict[str, dict[str, Any]] = {}
    resolved: dict[str, Any] = {"name": entity_name, "lineage": lineage}
    for name in lineage:
        spec = entities[name]
        _merge_field_bucket(spec.get("required_fields"), req, opt, label=f"entities.{name}.required_fields")
        _merge_field_bucket(spec.get("optional_fields"), opt, req, label=f"entities.{name}.optional_fields")
        for key in ("description", "row_filter", "identity_field", "identity_fields", "sql_table", "status"):
            if key in spec:
                resolved[key] = spec[key]
    resolved.update(required_fields=req, optional_fields=opt, all_fields={**opt, **req})
    return resolved


def _identity_keys(spec: dict[str, Any]) -> list[str]:
    if isinstance(spec.get("identity_fields"), list):
        return [str(x) for x in spec["identity_fields"]]
    return [spec["identity_field"]] if isinstance(spec.get("identity_field"), str) and spec["identity_field"] else []


def _resolve_enum_values(contract: dict[str, Any], enum_ref: Any) -> list[str] | None:
    if isinstance(enum_ref, list):
        return [str(v) for v in enum_ref]
    enums = contract.get("enums")
    if isinstance(enum_ref, str) and isinstance(enums, dict):
        spec = enums.get(enum_ref)
        return [str(v) for v in spec["values"]] if isinstance(spec, dict) and isinstance(spec.get("values"), list) else None
    return None


def _check_field_value(
    contract: dict[str, Any], fname: str, value: Any, fspec: dict[str, Any], out: list[dict[str, Any]]
) -> None:
    ftype = fspec.get("type")
    if isinstance(ftype, str) and ftype in _TYPE_CHECKS and not _TYPE_CHECKS[ftype](value):
        out.append(_f("invalid_type", fname, f"Field '{fname}' expected type '{ftype}'"))
        return
    if _is_finite_number(value):
        lo, hi = fspec.get("minimum"), fspec.get("maximum")
        if _is_finite_number(lo) and value < lo:
            out.append(_f("below_minimum", fname, f"Field '{fname}' value {value} is below minimum {lo}"))
        if _is_finite_number(hi) and value > hi:
            out.append(_f("above_maximum", fname, f"Field '{fname}' value {value} exceeds maximum {hi}"))
    if "enum" in fspec and (allowed := _resolve_enum_values(contract, fspec["enum"])) is not None and str(value) not in allowed:
        hints = suggest_closest(str(value), allowed)
        out.append(_f("invalid_enum_value", fname, f"Invalid value '{value}' for '{fname}'; suggestions: {hints}", suggestions=hints))
    lcs, lref = contract.get("lifecycles"), fspec.get("lifecycle")
    if isinstance(lref, str) and isinstance(lcs, dict) and isinstance(lc := lcs.get(lref), dict):
        lc_states = lc.get("states") if isinstance(lc.get("states"), list) else []
        if str(value) not in lc_states:
            hints = suggest_closest(str(value), lc_states)
            out.append(_f("invalid_lifecycle_state", fname, f"Invalid state '{value}' for '{fname}'; suggestions: {hints}", suggestions=hints))
    if "regex" in fspec and isinstance(value, str) and isinstance(fspec["regex"], str):
        try:
            matched = bool(re.search(fspec["regex"], value))
        except (re.error, OverflowError) as exc:
            out.append(_f("invalid_regex", fname, f"Field '{fname}' has invalid pattern '{fspec['regex']}': {exc}"))
        else:
            if not matched:
                out.append(_f("regex_mismatch", fname, f"Field '{fname}' value '{value}' failed pattern '{fspec['regex']}'"))


def validate_record(contract: dict[str, Any], entity_name: str, record: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate a single record against an entity with inherited fields resolved."""
    resolved = resolve_entity(contract, entity_name)
    out = [_f("missing_required_field", fn, f"Missing required field '{fn}' on '{entity_name}'") for fn in resolved["required_fields"] if record.get(fn) is None]
    for fname, value in record.items():
        if value is not None and fname in resolved["all_fields"]:
            _check_field_value(contract, fname, value, resolved["all_fields"][fname], out)
    return out


def validate_transition(contract: dict[str, Any], lifecycle_name: str, from_state: str, to_state: str) -> list[dict[str, Any]]:
    """Validate a state transition against a named lifecycle."""
    lc = (contract.get("lifecycles") or {}).get(lifecycle_name)
    if not isinstance(lc, dict):
        return [_f("unknown_lifecycle", lifecycle_name, f"Unknown lifecycle '{lifecycle_name}'")]
    states = list(lc.get("states") or [])
    if from_state not in states:
        return [_f("unknown_state", lifecycle_name, f"Unknown state '{from_state}'", suggestions=suggest_closest(from_state, states))]
    allowed_next = list((lc.get("transitions") or {}).get(from_state, []))
    if to_state not in allowed_next:
        return [_f("illegal_transition", lifecycle_name, f"Illegal transition '{from_state}' -> '{to_state}'", suggestions=suggest_closest(to_state, allowed_next))]
    return []


def _record_key(contract: dict[str, Any], entity_name: str, rec: dict[str, Any]) -> Any:
    keys = _identity_keys(resolve_entity(contract, entity_name))
    return rec.get("id") if not keys else (rec.get(keys[0]) if len(keys) == 1 else tuple(rec.get(k) for k in keys))


def _detect_cycle(edges: dict[Any, list[Any]]) -> list[Any] | None:
    state: dict[Any, int] = {}
    stack: list[Any] = []

    def dfs(node: Any) -> list[Any] | None:
        state[node] = 1
        stack.append(node)
        for nxt in edges.get(node, []):
            if state.get(nxt) == 1:
                return [*stack[stack.index(nxt) :], nxt]
            if state.get(nxt, 0) == 0 and (found := dfs(nxt)) is not None:
                return found
        stack.pop()
        state[node] = 2
        return None

    return next((c for s in list(edges) if state.get(s, 0) == 0 and (c := dfs(s)) is not None), None)


def _check_relation(contract: dict[str, Any], rel: dict[str, Any], records_by_entity: dict[str, list[dict[str, Any]]], out: list[dict[str, Any]]) -> None:
    rid, src_field = rel["id"], rel.get("source_field") or rel["id"]
    entities = contract.get("entities") or {}
    sub = lambda base: {e for e in entities if base in resolve_entity(contract, e)["lineage"]}  # noqa: E731
    target_keys = {_record_key(contract, c, r) for c in sub(rel["target"]) for r in records_by_entity.get(c, [])}
    seen_targets: dict[Any, Any] = {}
    edges: dict[Any, list[Any]] = {}
    for cls in sub(rel["source"]):
        for rec in records_by_entity.get(cls, []):
            skey, raw_ref = _record_key(contract, cls, rec), rec.get(src_field)
            if raw_ref is None:
                if rel.get("nullable") is False:
                    out.append(_f("null_relation", rid, f"Non-nullable relation '{rid}' missing on {cls}:{skey}"))
                continue
            refs = raw_ref if isinstance(raw_ref, list) else [raw_ref]
            if rel.get("multiplicity") == "1:1" and len(refs) > 1:
                out.append(_f("cardinality_violation", rid, f"1:1 relation '{rid}' has multiple targets on {cls}:{skey}"))
            for ref in refs:
                if rel.get("referential_integrity") and ref not in target_keys:
                    out.append(_f("broken_reference", rid, f"Relation '{rid}' on {cls}:{skey} references missing target '{ref}'"))
                if rel.get("multiplicity") == "1:1":
                    if ref in seen_targets:
                        out.append(_f("cardinality_violation", rid, f"1:1 relation '{rid}' duplicate target '{ref}'"))
                    else:
                        seen_targets[ref] = skey
                edges.setdefault(skey, []).append(ref)
    if rel.get("acyclic") and (cycle := _detect_cycle(edges)) is not None:
        out.append(_f("relation_cycle", rid, f"Acyclic relation '{rid}' contains cycle: {' -> '.join(map(str, cycle))}"))


def validate_records(contract: dict[str, Any], records_by_entity: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Validate records individually and enforce cross-record relational constraints."""
    out = [{**f, "entity": e, "index": i} for e, rs in records_by_entity.items() for i, r in enumerate(rs) for f in validate_record(contract, e, r)]
    for rel in contract.get("relations") or []:
        if isinstance(rel, dict) and rel.get("status") != "rejected":
            _check_relation(contract, rel, records_by_entity, out)
    return out


def check_coverage(contract: dict[str, Any], terms: Iterable[str]) -> dict[str, Any]:
    """Grade how many requested terms are covered by non-rejected contract definitions."""
    known_set: set[str] = set()
    for name, spec in (contract.get("entities") or {}).items():
        if isinstance(spec, dict) and spec.get("status") != "rejected":
            known_set.update((name, *(str(s) for s in spec.get("synonyms") or [])))
            for f in (spec.get("required_fields") or {}) | (spec.get("optional_fields") or {}):
                known_set.update((f, f"{name}.{f}"))
    for name, spec in (contract.get("enums") or {}).items():
        if isinstance(spec, dict) and spec.get("status") != "rejected":
            known_set.update((name, *(str(v) for v in spec.get("values") or [])))
    for sec in ("relations", "measures", "policies", "invariants"):
        known_set.update(i["id"] for i in contract.get(sec) or [] if isinstance(i, dict) and i.get("status") != "rejected" and isinstance(i.get("id"), str))
    for name, lc in (contract.get("lifecycles") or {}).items():
        if isinstance(lc, dict) and lc.get("status") != "rejected":
            known_set.update((name, *(str(s) for s in lc.get("states") or [])))
    known = sorted(known_set)
    known_lower, term_list = {t.lower() for t in known}, [str(t) for t in terms]
    covered = [t for t in term_list if t.lower() in known_lower]
    uncovered = [t for t in term_list if t.lower() not in known_lower]
    return {"score": 1.0 if not term_list else len(covered) / len(term_list), "covered": covered, "uncovered": uncovered, "suggestions": {t: suggest_closest(t, known) for t in uncovered}}


from lib.ontology.contract_validation import validate_contract  # noqa: E402, F401
from lib.ontology.guards import glob_match, normalize_relpath, scan_repo  # noqa: E402, F401
