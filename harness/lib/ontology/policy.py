"""Deterministic policy evaluator, scenario certifier, invariant checker, and JSON Schema exporter."""
from __future__ import annotations

import math
from typing import Any

from lib.ontology.engine import (
    _resolve_enum_values,
    check_coverage,
    resolve_entity,
    suggest_closest,
    validate_record,
    validate_records,
    validate_transition,
)

_JSON_SCHEMA_TYPES: dict[str, dict[str, Any]] = {
    "string": {"type": "string"},
    "integer": {"type": "integer"},
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "array": {"type": "array"},
    "object": {"type": "object"},
    "date": {"type": "string", "format": "date"},
    "datetime": {"type": "string", "format": "date-time"},
}


def _strict_eq(left: Any, right: Any) -> bool:
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return bool(left == right)


def _value_matches(actual: Any, expected: Any) -> bool:
    if isinstance(expected, list):
        return any(_strict_eq(actual, item) for item in expected)
    return _strict_eq(actual, expected)


def _values_overlap(v1: Any, v2: Any) -> bool:
    l1 = v1 if isinstance(v1, list) else [v1]
    l2 = v2 if isinstance(v2, list) else [v2]
    return any(_strict_eq(a, b) for a in l1 for b in l2)


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _active_policies(contract: dict[str, Any]) -> list[dict[str, Any]]:
    policies = contract.get("policies") or []
    return [p for p in policies if isinstance(p, dict) and p.get("lifecycle") == "active" and p.get("status") != "rejected"]


def _unreadable(pol: Any, action: dict[str, Any]) -> str | None:
    """Why ``pol`` may be a deny rule for ``action`` that nobody can read, or None."""
    if not isinstance(pol, dict):
        return "is not an object"
    app, lifecycle = pol.get("applicability"), pol.get("lifecycle")
    if pol.get("status") == "rejected" or lifecycle in ("retired", "superseded"):
        return None
    if not isinstance(app, dict):
        return "has no readable applicability"
    return f"has unreadable lifecycle {lifecycle!r}" if lifecycle != "active" and _applicability_matches(app, action) else None


def _applicability_matches(app: dict[str, Any], action: dict[str, Any]) -> bool:
    if "kind" in app and not _value_matches(action.get("kind"), app["kind"]):
        return False
    if "target_entity" in app and not _value_matches(action.get("target_entity"), app["target_entity"]):
        return False
    ctx_req = app.get("context")
    if isinstance(ctx_req, dict):
        act_ctx = action.get("context")
        if not isinstance(act_ctx, dict):
            return False
        for key, expected in ctx_req.items():
            if key not in act_ctx or not _value_matches(act_ctx[key], expected):
                return False
    return True


def _applicabilities_overlap(a1: dict[str, Any], a2: dict[str, Any]) -> bool:
    for key in ("kind", "target_entity"):
        if key in a1 and key in a2 and not _values_overlap(a1[key], a2[key]):
            return False
    c1: dict[str, Any] = r1 if isinstance(r1 := a1.get("context"), dict) else {}
    c2: dict[str, Any] = r2 if isinstance(r2 := a2.get("context"), dict) else {}
    for key in set(c1) & set(c2):
        if not _values_overlap(c1[key], c2[key]):
            return False
    return True


def _action_terms(action: dict[str, Any]) -> list[str]:
    terms: list[str] = []
    target = action.get("target_entity")
    if isinstance(target, str) and target:
        terms.append(target)
    fields = action.get("fields")
    if isinstance(fields, dict):
        terms.extend(str(k) for k in fields)
    extra = action.get("terms")
    if isinstance(extra, list):
        terms.extend(str(t) for t in extra if isinstance(t, str) and t)
    return _dedupe(terms)


def _verdict(
    verdict: str,
    rule_id: str | None,
    reason: str,
    suggestions: list[str] | None = None,
    uncovered_terms: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "rule_id": rule_id,
        "reason": reason,
        "suggestions": _dedupe(suggestions or []),
        "uncovered_terms": list(uncovered_terms or []),
    }


def _check_explicit_policy(
    contract: dict[str, Any], policy_id: str, active_ids: list[str]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    found = next(
        (
            p
            for p in (contract.get("policies") or [])
            if isinstance(p, dict) and p.get("id") == policy_id and p.get("status") != "rejected"
        ),
        None,
    )
    if found is None:
        return None, _verdict(
            "DENY",
            policy_id,
            f"Policy '{policy_id}' does not exist or is rejected",
            suggestions=suggest_closest(policy_id, active_ids),
        )
    lifecycle = found.get("lifecycle")
    if lifecycle in ("retired", "superseded"):
        sup = found.get("superseded_by")
        sup_msg = f"; superseded_by '{sup}'" if isinstance(sup, str) and sup else ""
        hints = [sup] if isinstance(sup, str) and sup else suggest_closest(policy_id, active_ids)
        return None, _verdict(
            "DENY",
            policy_id,
            f"Policy '{policy_id}' is {lifecycle}{sup_msg}",
            suggestions=hints,
        )
    if lifecycle != "active":
        return None, _verdict(
            "DENY",
            policy_id,
            f"Policy '{policy_id}' has lifecycle {lifecycle!r}, not 'active'",
            suggestions=suggest_closest(policy_id, active_ids),
        )
    return found, None


_MATCHER_KEYS = frozenset({"prefix_in", "finite", "gt", "ge", "lt", "le"})
_NUMERIC_MATCHER_KEYS = ("finite", "gt", "ge", "lt", "le")


def _prefix_probe(val: str, prefixes: list[str]) -> str:
    seps = {p[-1] for p in prefixes if p and not p[-1].isalnum()}
    if len(seps) == 1:
        sep = next(iter(seps))
        if sep in val:
            return val.split(sep, 1)[0] + sep
    return val


def _numeric_hint(spec: dict[str, Any]) -> str:
    parts: list[str] = []
    if spec.get("finite") is True:
        parts.append("finite")
    for key, op in (("gt", ">"), ("ge", ">="), ("lt", "<"), ("le", "<=")):
        if key in spec:
            parts.append(f"{op} {spec[key]}")
    return "number (" + ", ".join(parts) + ")" if parts else "number"


def _check_structured_matcher(val: Any, spec: dict[str, Any]) -> tuple[bool, list[str]]:
    if not spec or not set(spec).issubset(_MATCHER_KEYS):
        return False, []
    if "prefix_in" in spec:
        raw_prefixes = spec["prefix_in"]
        if not isinstance(raw_prefixes, list) or not raw_prefixes:
            return False, []
        prefixes = [str(p) for p in raw_prefixes]
        if not isinstance(val, str) or not any(val.startswith(p) for p in prefixes):
            probe = _prefix_probe(val, prefixes) if isinstance(val, str) else str(val)
            return False, suggest_closest(probe, prefixes)
    if any(k in spec for k in _NUMERIC_MATCHER_KEYS):
        hint = _numeric_hint(spec)
        if not isinstance(val, (int, float)) or isinstance(val, bool):
            return False, [hint]
        if spec.get("finite") is True and not math.isfinite(val):
            return False, [hint]
        if "gt" in spec and not (val > spec["gt"]):
            return False, [hint]
        if "ge" in spec and not (val >= spec["ge"]):
            return False, [hint]
        if "lt" in spec and not (val < spec["lt"]):
            return False, [hint]
        if "le" in spec and not (val <= spec["le"]):
            return False, [hint]
    return True, []


def _check_permitted_value(fname: str, val: Any, permitted: Any) -> tuple[bool, list[str]]:
    no_rule = False, [f"add permitted_changes.{fname} to the policy"]  # constrained, but nobody said to what
    if isinstance(permitted, dict):
        if fname not in permitted:
            return no_rule
        allowed = permitted[fname]
    elif isinstance(permitted, list):
        allowed = permitted
    else:
        return no_rule
    if isinstance(allowed, list):
        if any(_strict_eq(val, item) for item in allowed):
            return True, []
        return False, suggest_closest(str(val), [str(x) for x in allowed])
    if isinstance(allowed, dict):
        return _check_structured_matcher(val, allowed)
    if _strict_eq(val, allowed):
        return True, []
    return False, [str(allowed)]


def _evaluate_policy_constraints(pol: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
    effect = pol.get("effect")
    if pol.get("id") in (None, ""):  # a rule nobody can name cannot be audited: deny, whatever its effect
        return _verdict("DENY", None, f"A matched policy has no id (effect {effect!r}); give it an id")
    pid = str(pol["id"])
    if effect == "deny":
        return _verdict("DENY", pid, f"Denied by policy '{pid}'")
    if effect == "escalate":
        return _verdict("ESCALATE", pid, f"Escalated by policy '{pid}'")
    if effect != "allow":
        return _verdict("DENY", pid, f"Policy '{pid}' has unknown effect {effect!r} (allow, deny or escalate)")
    req_ids = [str(x) for x in (pol.get("required_identities") or [])]
    actor_ids = [str(x) for x in (action.get("actor_identities") or [])]
    missing = [rid for rid in req_ids if rid not in actor_ids]
    if missing:
        return _verdict(
            "DENY",
            pid,
            f"Policy '{pid}' requires identities: {', '.join(missing)}",
            suggestions=missing,
        )
    fields: dict[str, Any] = raw_f if isinstance(raw_f := action.get("fields"), dict) else {}
    req_fields = [str(f) for f in (pol.get("required_fields") or [])]
    missing_fields = [fname for fname in req_fields if fname not in fields or fields[fname] is None]
    if missing_fields:
        return _verdict(
            "DENY",
            pid,
            f"Policy '{pid}' requires fields: {', '.join(missing_fields)}",
            suggestions=missing_fields,
        )
    permitted = pol.get("permitted_changes")
    for fname in [str(f) for f in (pol.get("constrained_fields") or [])]:
        if fname in fields:
            ok, hints = _check_permitted_value(fname, fields[fname], permitted)
            if not ok:
                return _verdict(
                    "DENY",
                    pid,
                    f"Field '{fname}' value '{fields[fname]}' violates policy '{pid}'",
                    suggestions=hints,
                )
    return _verdict("ALLOW", pid, f"Allowed by policy '{pid}'")


def evaluate_action(contract: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
    """Evaluate a proposed action record against active non-rejected policies."""
    active = _active_policies(contract)
    active_ids = [str(p["id"]) for p in active if isinstance(p.get("id"), str)]
    explicit_pol: dict[str, Any] | None = None
    policy_id = action.get("policy_id")
    if isinstance(policy_id, str) and policy_id:
        explicit_pol, early_denial = _check_explicit_policy(contract, policy_id, active_ids)
        if early_denial is not None:
            return early_denial
    terms = _action_terms(action)
    if terms:
        cov = check_coverage(contract, terms)
        if cov["score"] < 1.0:
            hints = [s for t in cov["uncovered"] for s in cov["suggestions"].get(t, [])]
            return _verdict(
                "ESCALATE",
                None,
                f"Uncovered action terms: {', '.join(cov['uncovered'])}",
                suggestions=hints,
                uncovered_terms=cov["uncovered"],
            )
    for i, p in enumerate(contract.get("policies") or []):
        if why := _unreadable(p, action):
            pid = str(p.get("id")) if isinstance(p, dict) else f"#{i}"
            return _verdict("DENY", pid, f"Policy '{pid}' {why}")
    matched = [p for p in active if _applicability_matches(p["applicability"], action)]
    if explicit_pol is not None:  # a name picks an allow rule; it neither makes it apply nor switches off a deny or escalate rule
        if explicit_pol.get("effect") == "allow" and not any(p is explicit_pol for p in matched):
            return _verdict("DENY", str(policy_id), f"Policy '{policy_id}' does not apply to this action")
        matched = [explicit_pol, *(p for p in matched if p is not explicit_pol and p.get("effect") != "allow")]
    if not matched:
        return _verdict("ESCALATE", None, "No active policy matches action")
    priority = {"deny": 0, "escalate": 1, "allow": 2}  # an unknown effect ranks with deny: it denies
    matched.sort(key=lambda p: (priority.get(str(p.get("effect")), 0), str(p.get("id", ""))))
    return _evaluate_policy_constraints(matched[0], action)


def detect_policy_contradictions(contract: dict[str, Any]) -> list[dict[str, Any]]:
    """Flag every active non-rejected policy pair with overlapping applicability and opposite allow/deny effects."""
    active = _active_policies(contract)
    out: list[dict[str, Any]] = []
    for i, p1 in enumerate(active):
        e1, a1 = p1.get("effect"), p1.get("applicability")
        if e1 not in ("allow", "deny") or not isinstance(a1, dict):
            continue
        for p2 in active[i + 1 :]:
            e2, a2 = p2.get("effect"), p2.get("applicability")
            if e2 not in ("allow", "deny") or e1 == e2 or not isinstance(a2, dict):
                continue
            if _applicabilities_overlap(a1, a2):
                id1, id2 = str(p1.get("id", "(no id)")), str(p2.get("id", "(no id)"))
                out.append(
                    {
                        "code": "policy_contradiction",
                        "policy_ids": [id1, id2],
                        "effects": [e1, e2],
                        "message": f"Contradicting active policies '{id1}' ({e1}) and '{id2}' ({e2}) have overlapping applicability",
                    }
                )
    return out


def _check_validation_expectation(findings: list[dict[str, Any]], expect: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    if "valid" in expect and (len(findings) == 0) != bool(expect["valid"]):
        errs.append(f"expected valid={expect['valid']}, got {len(findings)} findings")
    expected_codes = expect.get("error_codes") or expect.get("codes")
    if isinstance(expected_codes, list):
        actual_codes = {str(f.get("code")) for f in findings}
        missing = [str(c) for c in expected_codes if str(c) not in actual_codes]
        if missing:
            errs.append(f"missing expected finding codes {missing}; got {sorted(actual_codes)}")
    return errs


def _run_one_scenario(contract: dict[str, Any], scn: dict[str, Any]) -> dict[str, Any]:
    sid = str(scn.get("id", "<unnamed>"))
    mode = str(scn.get("mode") or ("action" if "action" in scn else "record" if "record" in scn else "records"))
    expect: dict[str, Any] = raw_e if isinstance(raw_e := scn.get("expect"), dict) else {}
    errs: list[str] = []
    actual: Any = None
    if mode == "action":
        actual = evaluate_action(contract, scn.get("action") or {})
        if "verdict" in expect and str(actual["verdict"]).upper() != str(expect["verdict"]).upper():
            errs.append(f"expected verdict={expect['verdict']}, got {actual['verdict']}")
        if "rule_id" in expect and actual["rule_id"] != expect["rule_id"]:
            errs.append(f"expected rule_id={expect['rule_id']}, got {actual['rule_id']}")
        if "uncovered_terms" in expect and sorted(actual["uncovered_terms"]) != sorted(expect["uncovered_terms"]):
            errs.append(f"expected uncovered_terms={expect['uncovered_terms']}, got {actual['uncovered_terms']}")
    elif mode == "record":
        actual = validate_record(contract, str(scn.get("entity", "")), scn.get("record") or {})
        errs = _check_validation_expectation(actual, expect)
    elif mode in ("records", "relational"):
        actual = validate_records(contract, scn.get("records_by_entity") or scn.get("records") or {})
        errs = _check_validation_expectation(actual, expect)
    elif mode == "transition":
        actual = validate_transition(contract, str(scn.get("lifecycle", "")), str(scn.get("from_state", "")), str(scn.get("to_state", "")))
        errs = _check_validation_expectation(actual, expect)
    else:
        errs.append(f"unsupported scenario mode '{mode}'")
    return {"id": sid, "kind": scn.get("kind"), "mode": mode, "passed": not errs, "errors": errs, "actual": actual}


def run_scenarios(contract: dict[str, Any]) -> dict[str, Any]:
    """Run all positive and counterexample certification scenarios and check counterexample coverage."""
    scenarios = [s for s in (contract.get("scenarios") or []) if isinstance(s, dict)]
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    rule_kinds: dict[str, set[str]] = {}
    for scn in scenarios:
        res = _run_one_scenario(contract, scn)
        results.append(res)
        if not res["passed"]:
            failures.append({"code": "scenario_mismatch", "scenario_id": res["id"], "message": "; ".join(res["errors"])})
        rule_ref = scn.get("policy_id") or scn.get("rule_id")
        if isinstance(rule_ref, str) and rule_ref:
            rule_kinds.setdefault(rule_ref, set()).add(str(scn.get("kind") or ""))
    for rule_ref, kinds in sorted(rule_kinds.items()):
        if "positive" in kinds and "counterexample" not in kinds:
            failures.append(
                {
                    "code": "missing_counterexample",
                    "rule_id": rule_ref,
                    "message": f"Rule '{rule_ref}' has positive scenario(s) but no counterexample scenario",
                }
            )
    return {
        "passed": len(failures) == 0,
        "total": len(results),
        "passed_count": sum(1 for r in results if r["passed"]),
        "failed_count": len(failures),
        "results": results,
        "failures": failures,
    }


def _apply_op(actual: Any, op: str, expected: Any) -> bool:
    if op == "==":
        return _strict_eq(actual, expected)
    if op == "!=":
        return not _strict_eq(actual, expected)
    if op == ">=":
        return bool(actual >= expected)
    if op == "<=":
        return bool(actual <= expected)
    if op == ">":
        return bool(actual > expected)
    if op == "<":
        return bool(actual < expected)
    raise ValueError(f"Unsupported invariant operator: {op}")


def check_invariants(contract: dict[str, Any], rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Evaluate non-rejected invariants against a pre-fetched rows mapping without DB connections."""
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for inv in contract.get("invariants") or []:
        if not isinstance(inv, dict) or inv.get("status") == "rejected":
            continue
        inv_id = str(inv.get("id", ""))
        rule: dict[str, Any] = raw_r if isinstance(raw_r := inv.get("pass_rule"), dict) else {}
        metric, op, expected = str(rule.get("metric", "")), str(rule.get("op", "")), rule.get("value")
        row = rows.get(inv_id)
        if not isinstance(row, dict) or metric not in row:
            entry = {"id": inv_id, "passed": False, "message": f"Missing metric '{metric}' for invariant '{inv_id}'"}
            results.append(entry)
            failures.append(entry)
            continue
        actual = row[metric]
        try:
            ok = _apply_op(actual, op, expected)
            msg = f"{metric}={actual!r} {op} {expected!r}"
        except (TypeError, ValueError) as exc:
            ok = False
            msg = str(exc)
        entry = {"id": inv_id, "passed": ok, "metric": metric, "actual": actual, "op": op, "expected": expected, "message": msg}
        results.append(entry)
        if not ok:
            failures.append(entry)
    return {"passed": len(failures) == 0, "checked": len(results), "failures": failures, "results": results}


def export_json_schema(contract: dict[str, Any], entity_name: str) -> dict[str, Any]:
    """Compile an entity with inherited fields resolved into a strict JSON Schema."""
    resolved = resolve_entity(contract, entity_name)
    properties: dict[str, Any] = {}
    for fname in sorted(resolved["all_fields"]):
        fspec = resolved["all_fields"][fname]
        prop: dict[str, Any] = dict(_JSON_SCHEMA_TYPES.get(str(fspec.get("type", "")), {}))
        if isinstance(fspec.get("description"), str) and fspec["description"]:
            prop["description"] = fspec["description"]
        if "enum" in fspec:
            allowed = _resolve_enum_values(contract, fspec["enum"])
            if allowed is not None:
                prop["enum"] = allowed
        elif "lifecycle" in fspec:
            lc = (contract.get("lifecycles") or {}).get(fspec["lifecycle"])
            if isinstance(lc, dict) and isinstance(lc.get("states"), list):
                prop["enum"] = [str(s) for s in lc["states"]]
        if isinstance(fspec.get("regex"), str) and fspec["regex"]:
            prop["pattern"] = fspec["regex"]
        for bound_key in ("minimum", "maximum"):
            bval = fspec.get(bound_key)
            if isinstance(bval, (int, float)) and not isinstance(bval, bool):
                prop[bound_key] = bval
        properties[fname] = prop
    schema: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": entity_name,
        "type": "object",
        "properties": properties,
        "required": sorted(resolved["required_fields"]),
        "additionalProperties": False,
    }
    if isinstance(resolved.get("description"), str) and resolved["description"]:
        schema["description"] = resolved["description"]
    return schema
