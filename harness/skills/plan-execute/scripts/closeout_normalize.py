"""Zero-cost closeout normalization and 1-shot schema-repair marking (SH-01).

Split out of `closeout_pipeline.py` to keep that module under the 500 LOC bound
and keep `parse_and_validate_schema` within the complexity limit.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
import re
from typing import Any

import auto_policy as _ap
import safe_json as sj

DEFAULT_NOT_RUN_REASON = "not run (no reason provided)"

_VERIFY_SKILL_RESULT_SYNONYMS: dict[str, str] = {
    "passed": "pass", "ok": "pass",
    "failed": "fail", "error": "fail", "skipped": "not_run",
}

_REPAIRABLE_SEMANTIC_PREFIXES: tuple[str, ...] = (
    "DONE requires verify_skill for ",
    "'verify_skill' must be an object",
    "'verify_skill.result' must be one of",
    "'verify_skill.reason' must be",
    "verify_skill.reason must explain why the dispatched project check did not run",
    "result=DONE but items not all accounted for; uncovered:",
    "items_completed has duplicate item ",
    "items_blocked has duplicate item ",
    "'decision_brief'",
    "'decision_brief.",
    "every entry in 'decision_brief.",
    "result=BLOCKED requires a 'decision_brief'",
)

_HARMLESS_TAIL_RE = re.compile(r'^(?:[\s"\'}\],;.:`\\/-]+|(?:</[A-Za-z0-9_-]+>\s*)+)$')
_CLOSEOUT_FIELDS = frozenset({
    "result", "session", "items_completed", "items_blocked", "notes",
    "human_checkpoint_reason", "decision_brief", "plan_impact", "evidence",
    "dispatch_next", "review_base", "verify_skill",
})


def _contains_closeout_key(obj: Any) -> bool:
    if isinstance(obj, dict):
        return any(k in _CLOSEOUT_FIELDS or _contains_closeout_key(v) for k, v in obj.items())
    if isinstance(obj, list):
        return any(_contains_closeout_key(v) for v in obj)
    return False


def is_harmless_trailing_debris(tail: str) -> bool:
    """True when trailing text after a single closeout block is non-substantive debris."""
    if _HARMLESS_TAIL_RE.fullmatch(tail):
        return True
    if not tail.startswith('"'):
        return False
    cand = '{"_": "' + tail
    for _ in range(4):
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return not _contains_closeout_key(parsed)
        except json.JSONDecodeError:
            if not cand.endswith(("}", "]")):
                break
            cand = cand[:-1].rstrip()
    return False


def try_strip_tail(blocks: list[Any], inner: str, tail: str) -> dict[str, Any] | None:
    """Recover a single valid closeout block followed only by harmless trailing debris."""
    if len(blocks) != 1 or not is_harmless_trailing_debris(tail):
        return None
    if not isinstance(sj.load_dict(inner), dict):
        return None
    return {
        "status": "ok",
        "json_text": inner,
        "warnings": [f"closeout_normalized: stripped harmless trailing debris ({len(tail)} chars)"],
    }


def normalize_schema_fields(data: dict[str, Any]) -> list[str]:
    """Supply default non-empty `verify_skill.reason` when `result` is `not_run`."""
    warnings: list[str] = []
    vs = data.get("verify_skill")
    if isinstance(vs, dict) and vs.get("result") == "not_run":
        reason = vs.get("reason")
        if reason is None or (isinstance(reason, str) and not reason.strip()):
            vs["reason"] = DEFAULT_NOT_RUN_REASON
            warnings.append("closeout_normalized: defaulted empty verify_skill.reason for not_run")
    return warnings


def _normalize_notes(
    data: dict[str, Any], scope: set[str], by_fold: dict[str, list[str]],
) -> list[str]:
    """Case-fold matching item keys in notes without overwriting an existing canonical key."""
    notes = data.get("notes")
    if not isinstance(notes, dict):
        return []
    warnings: list[str] = []
    rebuilt: dict[str, Any] = {}
    for k, v in notes.items():
        if isinstance(k, str) and k not in scope:
            matches = by_fold.get(k.casefold(), [])
            if len(matches) == 1 and matches[0] not in notes and matches[0] not in rebuilt:
                rebuilt[matches[0]] = v
                warnings.append(f"closeout_normalized: notes {k!r} -> {matches[0]!r}")
                continue
        rebuilt[k] = v
    data["notes"] = rebuilt
    return warnings


def normalize_item_ids(
    data: dict[str, Any], session_items: list[str] | set[str],
) -> tuple[list[str], list[str]]:
    """Case-fold item IDs in items_completed/items_blocked/notes on unique scope match.

    Returns ``(warnings, violations)``; any duplicate produced by case-folding is
    reported as a semantic violation instead of silently double-counting.
    """
    scope = set(session_items)
    by_fold: dict[str, list[str]] = {}
    for item in session_items:
        by_fold.setdefault(item.casefold(), []).append(item)
    warnings: list[str] = []
    violations: list[str] = []
    for key in ("items_completed", "items_blocked"):
        normalized: list[str] = []
        sources_by_target: dict[str, list[str]] = {}
        for item in data[key]:
            matches = by_fold.get(item.casefold(), []) if item not in scope else []
            target = matches[0] if len(matches) == 1 else item
            if target != item:
                warnings.append(f"closeout_normalized: {key} {item!r} -> {target!r}")
            normalized.append(target)
            sources_by_target.setdefault(target, []).append(item)
        for target, raws in sources_by_target.items():
            if len(raws) > 1 and any(r != target for r in raws):
                violations.append(
                    f"{key} has duplicate item {target!r} after case-folding {raws!r}"
                )
        data[key] = normalized
    warnings.extend(_normalize_notes(data, scope, by_fold))
    return warnings, violations


def normalize_auto_fields(
    data: dict[str, Any], plan_dir: Any, *, args: Any = None,
) -> list[str]:
    """Normalize unambiguous `verify_skill.result` synonyms strictly under `--auto`."""
    if plan_dir is None:
        return []
    import auto_policy as ap  # noqa: PLC0415

    if not ap.get_auto_mode(plan_dir, args):
        return []
    vs = data.get("verify_skill")
    if not isinstance(vs, dict):
        return []
    raw_result = vs.get("result")
    if not isinstance(raw_result, str):
        return []
    low = raw_result.strip().lower()
    mapped = _VERIFY_SKILL_RESULT_SYNONYMS.get(low)
    if not mapped and low in ("waiver", "waived") and isinstance(vs.get("waiver"), str) and vs["waiver"].strip():
        mapped = "fail"
    if not mapped:
        return []
    vs["result"] = mapped
    warnings = [f"closeout_normalized: verify_skill.result {raw_result!r} -> {mapped!r}"]
    if mapped == "not_run":
        warnings.extend(normalize_schema_fields(data))
    return warnings


_SAFETY_BOOL_FLAGS: tuple[str, ...] = (
    _ap._RAIL1_FLAGS + _ap._RAIL2_FLAGS + _ap._RAIL3_FLAGS + _ap._RAIL4_FLAGS + _ap._RAIL5_FLAGS
)
_SAFETY_VALUE_KEYS = ("deploy_target", "owner_call", "breaker_action", "breaker")
_SAFETY_PATH_KEYS = ("paths", "changed_paths", "touched_paths", "evidence")
_INSPECT_FIELDS = (
    _CLOSEOUT_FIELDS | frozenset(_SAFETY_BOOL_FLAGS)
    | frozenset(_SAFETY_VALUE_KEYS) | frozenset(_SAFETY_PATH_KEYS)
)
_RAW_SESSION_RE = re.compile(r'"session"\s*:\s*"([^"]+)"')
_RAW_RESULT_DONE_RE = re.compile(r'"result"\s*:\s*"DONE"')
# No structure and no waiver: in text that did not decode, any later failed result refuses repair.
_RAW_VERIFY_FAIL_RE = re.compile(r'"verify_skill".*?"result"\s*:\s*"\s*(?:fail|failed|error)\s*"',
                                 re.IGNORECASE | re.DOTALL)
_RAW_HCR_RE = re.compile(r'"human_checkpoint_reason"\s*:\s*"([^"]+)"')
_RAW_VALUE_FIELD_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (key, re.compile(rf'"{key}"\s*:\s*"([^"]+)"', re.IGNORECASE))
    for key in ("deploy_target", "owner_call", "breaker_action")
)
_RAW_SAFETY_FLAG_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (flag, re.compile(rf'"{flag}"\s*:\s*(?!false\b|null\b)[^\s,}}\]]+', re.IGNORECASE))
    for flag in _SAFETY_BOOL_FLAGS
)
_RAW_INCOMPLETE_SAFETY_KEY_RE = re.compile(
    r'"(?:' + "|".join(_SAFETY_VALUE_KEYS + _SAFETY_PATH_KEYS) + r')"\s*:\s*(?!null\b|false\b|\[\s*\]|\{\s*\}|"")[^\s,}\]]+',
    re.IGNORECASE,
)


def _collect_closeout_dicts(obj: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(obj, dict):
        if any(k in _INSPECT_FIELDS for k in obj):
            out.append(obj)
        for k, v in obj.items():
            if k == "verify_skill" and isinstance(v, dict):
                import repo_verify  # noqa: PLC0415 — repo_verify imports this module
                v = repo_verify.without_text_evidence(v)
            if isinstance(v, (dict, list)):
                _collect_closeout_dicts(v, out)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _collect_closeout_dicts(item, out)


def _decode_json_preserve_duplicates(
    text: str, start: int,
) -> tuple[Any, list[dict[str, Any]], bool, int] | None:
    """Decode one JSON object at `start`, preserving every overwritten duplicate-key value."""
    extras: list[dict[str, Any]] = []
    saw_dup = False

    def _hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal saw_dup
        out: dict[str, Any] = {}
        overwritten: list[tuple[str, Any]] = []
        for k, v in pairs:
            if k in out:
                saw_dup = True
                overwritten.append((k, out[k]))
            out[k] = v
        for k, old_val in overwritten:
            extras.append({**out, k: old_val} if k in ("verify_skill", "result", "session") else {k: old_val})
        return out

    try:
        obj, end = json.JSONDecoder(object_pairs_hook=_hook).raw_decode(text, start)
    except (json.JSONDecodeError, RecursionError):
        return None
    return obj, extras, saw_dup, end


def _scan_json_closeout_dicts_with_residual(text: str, *, closeouts_only=False) -> tuple[list[dict[str, Any]], str]:
    """Return `(found, residual_text)`; ``closeouts_only`` blanks just whole closeouts, keeping decoded fragments."""
    found: list[dict[str, Any]] = []
    parts: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        brace = text.find("{", pos)
        if brace == -1:
            parts.append(text[pos:])
            break
        parts.append(text[pos:brace])
        decoded = _decode_json_preserve_duplicates(text, brace)
        if decoded is None:
            parts.append("{")
            pos = brace + 1
            continue
        obj, extras, saw_dup, end = decoded
        _collect_closeout_dicts(obj, found)
        for ex in extras:
            _collect_closeout_dicts(ex, found)
        keep = saw_dup or (closeouts_only and not ("session" in obj and isinstance(obj.get("verify_skill"), dict)))
        parts.append(text[brace:end] if keep else "__JSON__")
        pos = max(end, brace + 1)
    return found, "".join(parts)


def _scan_json_closeout_dicts(text: str) -> list[dict[str, Any]]:
    """Structurally decode every JSON object in `text` that carries closeout fields."""
    return _scan_json_closeout_dicts_with_residual(text)[0]


def _resolve_parsed_payloads(step: dict[str, Any], raw: str | None = None) -> list[dict[str, Any]]:
    """Return parsed closeout/safety dict(s) from BOTH `step['parsed']` and any JSON objects in `raw`."""
    found: list[dict[str, Any]] = []
    parsed = step.get("parsed")
    if isinstance(parsed, (dict, list)):
        _collect_closeout_dicts(parsed, found)
        if isinstance(parsed, dict) and parsed not in found:
            found.insert(0, parsed)
    if isinstance(raw, str) and raw:
        for text in _raw_variants(raw):
            found.extend(_scan_json_closeout_dicts(text))
    return found


def _raw_variants(raw: str) -> tuple[str, ...]:
    unescaped = html.unescape(raw)
    return (raw, unescaped) if unescaped != raw else (raw,)


def _raw_has_excluded_failure(raw: str, session_id: str) -> bool:
    for text in _raw_variants(raw):
        if any(m.group(1) != session_id for m in _RAW_SESSION_RE.finditer(text)):
            return True
        if _RAW_RESULT_DONE_RE.search(text) and _RAW_VERIFY_FAIL_RE.search(
                _scan_json_closeout_dicts_with_residual(text, closeouts_only=True)[1]):
            return True
    return False


def _apply_raw_json_safety_signals(raw: str, ctx: dict[str, Any], ap: Any) -> None:
    """Scan unparseable/truncated residual JSON fragments for safety signals; fail closed on unclassified safety keys."""
    for text in _raw_variants(raw):
        _, residual = _scan_json_closeout_dicts_with_residual(text)
        for flag, pat in _RAW_SAFETY_FLAG_RES:
            if pat.search(residual):
                ctx[flag] = True
        for key, pat in _RAW_VALUE_FIELD_RES:
            for m in pat.finditer(residual):
                _merge_safety_value(ctx, key, m.group(1).strip(), ap)
        for m in _RAW_HCR_RE.finditer(residual):
            if m.group(1).strip().lower() not in ("null", "none"):
                ctx["requires_human_checkpoint"] = True
        if _RAW_INCOMPLETE_SAFETY_KEY_RE.search(residual):
            ctx["requires_human_checkpoint"] = True


def _is_excluded_payload(parsed: dict[str, Any], session_id: str) -> bool:
    if "session" in parsed and parsed.get("session") != session_id:
        return True
    vs = parsed.get("verify_skill")
    return (
        isinstance(vs, dict)
        and isinstance(vs.get("result"), str)
        and vs["result"].strip().lower() in ("fail", "failed", "error")
        and parsed.get("result") == "DONE"
        and not (isinstance(vs.get("waiver"), str) and vs["waiver"].strip())
    )


def _has_excluded_closeout_failure(
    step: dict[str, Any], session_id: str, raw: str | None = None,
) -> bool:
    """True when any closeout payload has a session mismatch or unwaived failed verify_skill on DONE."""
    if any(_is_excluded_payload(p, session_id) for p in _resolve_parsed_payloads(step, raw)):
        return True
    return isinstance(raw, str) and bool(raw) and _raw_has_excluded_failure(raw, session_id)


def _is_repairable_semantic_error(step: dict[str, Any], session_id: str) -> bool:
    """True only when every semantic violation is explicitly allowlisted and none is excluded."""
    import repo_verify  # noqa: PLC0415
    violations = step.get("violations")
    if not isinstance(violations, list) or not violations:
        return False
    if _has_excluded_closeout_failure(step, session_id):
        return False
    return all(
        isinstance(msg, str)
        and not msg.startswith(("verify_skill.result is 'fail' with result=DONE", "closeout session "))
        and msg.startswith(_REPAIRABLE_SEMANTIC_PREFIXES + repo_verify.COVERAGE_REPAIRABLE_PREFIXES)
        for msg in violations
    )


def _merge_safety_value(ctx: dict[str, Any], key: str, val: Any, ap: Any) -> None:
    """Blocking-wins merge: any value that trips a safety rail overwrites a safe value, never vice versa."""
    if not ap.classify_safety_rail("closeout_repair", {key: val}).allowed_auto:
        ctx[key] = val
    elif key not in ctx:
        ctx[key] = val


def _copy_safety_fields(source: dict[str, Any], ctx: dict[str, Any], ap: Any) -> None:
    for key in _SAFETY_BOOL_FLAGS:
        if key in source and ap._parse_strict_bool(source.get(key)) is not False:
            ctx[key] = True
    for key in _SAFETY_VALUE_KEYS:
        if key in source and source[key] is not None:
            _merge_safety_value(ctx, key, source[key], ap)
    for key in _SAFETY_PATH_KEYS:
        if key in source and source[key] is not None:
            val = source[key]
            target = "paths" if key == "evidence" else key
            if not isinstance(val, list):
                ctx[target] = val
            elif target not in ctx or isinstance(ctx.get(target), list):
                acc = list(ctx.get(target) or [])
                acc.extend(val)
                ctx[target] = acc


def _build_repair_rail_context(
    plan_dir: Any, session_id: str, step: dict[str, Any], raw: str | None,
) -> dict[str, Any]:
    """Build Rails 1-4 context from manifest, parsed closeout fields, and raw output text."""
    import auto_policy as ap  # noqa: PLC0415
    import auto_triage as at  # noqa: PLC0415
    import manifest_io as mio  # noqa: PLC0415

    ctx: dict[str, Any] = {"session_id": session_id, "plan_dir": str(plan_dir), "tree": at._session_tree(plan_dir, session_id)}
    manifest_path = Path(plan_dir) / "manifest.json"
    try:
        manifest = mio.load_manifest(plan_dir)
    except FileNotFoundError:
        manifest = None
    except Exception:  # noqa: BLE001 — unreadable manifest fails closed
        manifest = None
        if manifest_path.exists():
            ctx["requires_human_checkpoint"] = True
    if isinstance(manifest, dict):
        sess = mio.session_by_id(manifest).get(session_id, {})
        if "dispatch" in sess and sess["dispatch"] is not None:
            ctx["dispatch"] = sess["dispatch"]
        ctx.update({k: v for k, v in at._manifest_flags(manifest, session_id).items() if v})
        _copy_safety_fields(sess, ctx, ap)
    for parsed in _resolve_parsed_payloads(step, raw):
        prose_ctx, _ = at._extract_prose_signals(parsed)
        for k, v in prose_ctx.items():
            _merge_safety_value(ctx, k, v, ap)
        _copy_safety_fields(parsed, ctx, ap)
        hcr = parsed.get("human_checkpoint_reason")
        if isinstance(hcr, str) and hcr.strip():
            ctx["requires_human_checkpoint"] = True
    if isinstance(raw, str) and raw:
        for flag, pat in at._PROSE_RAIL_PATTERNS:
            if pat.search(raw):
                ctx[flag] = True
        _apply_raw_json_safety_signals(raw, ctx, ap)
    return ctx


def _repair_detail(step: dict[str, Any]) -> str:
    violations = step.get("violations")
    if isinstance(violations, list) and violations:
        return "; ".join(str(v) for v in violations)
    return str(step.get("error") or step.get("status") or "closeout_error")


def mark_retryable_schema(
    step: dict[str, Any], session_id: str, plan_dir: Any, schema_repair_attempts: int,
    *, args: Any = None, raw: str | None = None,
) -> dict[str, Any]:
    """Mark first retryable closeout error after rail/breaker checks under --auto."""
    status = step.get("status")
    if status not in ("schema_error", "missing", "semantic_error"):
        return step
    import auto_policy as ap  # noqa: PLC0415
    import auto_rework as arw  # noqa: PLC0415

    if plan_dir is None or not ap.get_auto_mode(plan_dir, args):
        if status == "schema_error":
            step["retryable_schema_error"] = False
        return step
    if status == "missing" and not step.get("error"):
        step["error"] = (
            f"missing <plan-execute-closeout> block for {session_id}; "
            "return the closeout JSON block at the end of your message"
        )
    if (
        schema_repair_attempts >= 1
        or _has_excluded_closeout_failure(step, session_id, raw=raw)
        or (status == "semantic_error" and not _is_repairable_semantic_error(step, session_id))
    ):
        step["retryable_schema_error"] = False
        return step
    ctx = _build_repair_rail_context(plan_dir, session_id, step, raw)
    rail = ap.classify_safety_rail("closeout_repair", ctx)
    if not rail.allowed_auto:
        step["retryable_schema_error"] = False
        step["auto_rail_blocked"] = rail.to_dict()
        return step
    counts = ap.get_auto_action_counts(plan_dir, session_id)
    elapsed = ap.clock_elapsed(plan_dir, session_id)
    verdict = ap.evaluate_breaker(
        {
            **counts,
            "session_active_elapsed_s": elapsed["session_active_elapsed_s"],
            "plan_active_elapsed_s": elapsed["plan_active_elapsed_s"],
        },
        arw.build_breaker_config(plan_dir, args),
    )
    if verdict["action"] == "halt":
        step["retryable_schema_error"] = False
        step["auto_breaker_halted"] = verdict
        return step
    step["auto_action_charge"] = ap.charge_auto_action(plan_dir, session_id, "repair")
    ap.record_auto_decision(
        plan_dir, session_id, "closeout_repair", "retry_schema_repair",
        ("retry_schema_repair", "halt"), rail,
        f"1-shot closeout repair retry ({status}) for {session_id}: {_repair_detail(step)}",
    )
    step["retryable_schema_error"] = True
    return step
