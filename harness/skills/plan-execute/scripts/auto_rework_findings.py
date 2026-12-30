"""Review-gate blocking-finding extraction (ledger-first, stable-signature fallback)."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
from typing import Any

import adversarial_ledger as advl
import auto_accept_open as aao
import auto_policy as ap
import llm_review_ledger as lrl
import safe_json as sj
from verify_pass import gate_by_name

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\[.*?\])\s*```", re.S)
_FILE_LINE_RE = re.compile(r"(?m)^\s*(?:[-*]\s+)?(\S+\.\w+:\d+\s*[-–:]\s*.+)$")
_BULLET_RE = re.compile(r"(?m)^\s*(?:(?:[-*]\s+)?(?:CRITICAL|HIGH|MEDIUM|BLOCKING|ERROR|FAILED)\b.*|[-*]\s+\S.+)$")
_OPEN_PRIORS_HDR_RE = re.compile(r"(?:\[llm-review-gate\]\s+open prior findings\s*\(\d+\):|They are still open:)")
_OPEN_PRIOR_LINE_RE = re.compile(r"^\s*-\s+([0-9a-f]{8,16})\s+(\S+?)(?::\d+)?\s+\[([^\]]+)\]\s*(.*)$")
_LEVEL_LINE_RE = re.compile(r"\[llm-review-gate\]\s+level=(low|medium|high)\b")
_NON_BLOCKING_STATUS = frozenset({"accepted", "fixed", "advisory", "noted", "retired", "unverifiable"})
_NON_BLOCKING_SEVERITY = frozenset({"note", "info", "nit", "trivial"})
_LLM_REVIEW_GATE_PREFIXES = ("llm-review-", "cross-family-review-")


def _uses_llm_floor(gate: str | None, gate_spec: dict[str, Any] | None, text: str) -> bool:
    """True when `llm_review_gate`'s high-only severity floor governs this review gate."""
    if gate is None and gate_spec is None:
        return True
    bare = str(gate or "").strip().lower()
    if bare.startswith("gate:"):
        bare = bare[5:]
    if bare.startswith(_LLM_REVIEW_GATE_PREFIXES):
        return True
    if isinstance(gate_spec, dict):
        argv = [str(a) for a in (gate_spec.get("argv") or [])]
        if any("llm_review_gate" in a for a in argv) or _argv_flag(argv, "--blocking-severity") is not None:
            return True
    return "[llm-review-gate]" in (text or "")


def _argv_flag(argv: list[str], flag: str) -> str | None:
    prefix = f"{flag}="
    for idx, tok in enumerate(argv):
        if tok == flag and idx + 1 < len(argv):
            return argv[idx + 1].strip() or None
        if tok.startswith(prefix):
            return tok[len(prefix):].strip() or None
    return None


def _gate_review_opts(
    gate: str | None, gate_spec: dict[str, Any] | None, text: str,
) -> tuple[str | None, str, set[str] | None, bool]:
    argv = [str(a) for a in (gate_spec.get("argv") or [])] if isinstance(gate_spec, dict) else []
    gate_low = str(gate or "").lower()
    level = _argv_flag(argv, "--level")
    if not level:
        m = _LEVEL_LINE_RE.search(text or "")
        if m:
            level = m.group(1)
        else:
            level = next((lvl for lvl in ("low", "medium", "high") if gate_low.endswith(f"-{lvl}")), None)
    reviewer = _argv_flag(argv, "--reviewer") or ("codex" if "cross-family" in gate_low else "claude")
    floor = lrl.parse_floor(_argv_flag(argv, "--blocking-severity") or "")
    rule_on = bool(_argv_flag(argv, "--blocking-rule")) or ("[llm-review-gate] not blocking:" in (text or ""))
    return level, reviewer, floor, rule_on


def _stable_finding_key(item: Any) -> dict[str, str] | str:
    d = sj.as_dict(item)
    if d is None:
        return lrl._norm_summary(str(item))
    fid = sj.get_str(d, "fid", "").strip() or sj.get_str(d, "prior_id", "").strip()
    if fid:
        return {"id": fid}
    return {
        "file": lrl._norm(sj.get_str(d, "file", "")),
        "rule": "" if d.get("rule") is None else str(d.get("rule")).strip().lower(),
        "severity": sj.get_str(d, "severity", "").strip().lower(),
    }


def _extract_from_ledger(
    plan_dir: str | Path | None, session_id: str | None, gate: str | None,
    gate_spec: dict[str, Any] | None, text: str,
) -> tuple[int, str, list[Any]] | None:
    if not plan_dir or not session_id:
        return None
    resolved = advl.resolve_ledger_key(session_id, gate, gate_spec, text)
    candidates: list[str] = [resolved] if resolved else []
    if not resolved:
        level, reviewer, _floor, _rule_on = _gate_review_opts(gate, gate_spec, text)
        if level:
            candidates.append(f"{session_id}.{level}.{reviewer}")
        if str(gate or "").strip().removeprefix("gate:").lower() == "adversarial-review":
            candidates.append(f"{session_id}.adversarial.skill")
    if session_id not in candidates:
        candidates.append(session_id)
    for key in candidates:
        if not lrl.ledger_path(plan_dir, key).exists():
            continue
        records = lrl.load(plan_dir, key)
        if not records:
            continue
        latest_att = lrl.last_attempt(records)
        open_recs = [
            r for r in lrl._latest_findings(records, lambda r: r.get("status") == "open")
            if latest_att == 0 or r.get("attempt") == latest_att
        ]
        if open_recs:
            fids = sorted(str(r["fid"]) for r in open_recs if r.get("fid"))
            keys: list[Any] = fids or [_stable_finding_key(r) for r in open_recs]
            return len(open_recs), ap.canonical_finding_signature(keys), open_recs
    return None


def _is_non_fixed_item(item: Any) -> bool:
    d = sj.as_dict(item)
    if d is None:
        return True
    if sj.get_str(d, "prior", "").strip().lower() == "fixed":
        return False
    return sj.get_str(d, "status", "").strip().lower() not in _NON_BLOCKING_STATUS


def _verified_progress(path: Path, entry: dict[str, Any]) -> dict[str, list[str]] | None:
    """Only explicit fixes in the gate's verified snapshot count. Omission is not a fix."""
    records, raw = advl._read_strict_records(path)
    if not records or not raw or hashlib.sha256(raw).hexdigest() != entry.get("ledger_sha256"):
        return None
    attempt = lrl.last_attempt(records)
    if attempt != entry.get("ledger_attempt") or aao._gate_rule(records) is None:
        return None
    prior = lrl.latest_by_id([r for r in records if r.get("attempt", 0) < attempt])
    latest = lrl.latest_by_id(records)
    pending = {"open", "unverifiable"}
    before = {fid for fid, row in prior.items() if aao._norm_status(row) in pending}
    after = {fid for fid, row in latest.items() if aao._norm_status(row) in pending}
    if len(after) != entry["count"] or ap.canonical_finding_signature(sorted(after)) != entry["signature"]:
        return None
    fixed = {fid for fid in before if latest[fid].get("attempt") == attempt and latest[fid].get("status") == "fixed"}
    return {"new": sorted(after - before), "persistent": sorted(after & before), "resolved": sorted(fixed)}


def review_attempt(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gate: str,
    gates: list[dict[str, Any]] | None, source: str,
) -> dict[str, Any]:
    """Keep fallback counts for unbound reviews, but never infer a fix from a changed report."""
    spec = gate_by_name(gates, gate) if gates else None
    count, signature, _ = extract_blocking_findings(
        source, plan_dir=plan_dir, session_id=session_id, gate=gate, gate_spec=spec,
    )
    binding = advl.pop_verify_binding(state, gate, spec)
    if binding is None:
        binding = aao.record_argv_ledger_binding(plan_dir, session_id, state, gate, gates)
    entry = {"count": count, "signature": signature, **binding}
    if binding and (path := advl.resolve_ledger_path(plan_dir, session_id, gate, spec)):
        if progress := _verified_progress(path, entry):
            entry["progress"] = progress
    return entry


def finding_progress(state: dict[str, Any], gate: str) -> dict[str, Any]:
    """Expose just this retry's verified IDs as structured data, outside the worker prompt."""
    history = (sj.get_dict(state, "findings_by_gate") or {}).get(gate)
    if not isinstance(history, list) or not history or not isinstance(history[-1], dict):
        return {}
    latest = history[-1]
    if latest.get("attempt") != state.get("rework_count") or not latest.get("ledger_sha256"):
        return {}
    progress = sj.get_dict(latest, "progress")
    return {"finding_progress": progress} if progress else {}


def _is_blocking_item(
    item: Any, *, floor: set[str] | None = None, rule_on: bool = False, use_llm_floor: bool = True,
) -> bool:
    d = sj.as_dict(item)
    if d is None:
        return True
    if not _is_non_fixed_item(d):
        return False
    if rule_on or "rule" in d:
        return not lrl.rule_noted(d)
    sev = sj.get_str(d, "severity", "").strip().lower()
    if sev in _NON_BLOCKING_SEVERITY:
        return False
    if floor is not None or use_llm_floor:
        return lrl.blocks(sev, floor)
    return True


def _parse_open_prior_lines(text: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    in_block = False
    for line in (text or "").splitlines():
        if _OPEN_PRIORS_HDR_RE.search(line):
            in_block = True
            continue
        if not in_block:
            continue
        m = _OPEN_PRIOR_LINE_RE.match(line)
        if m:
            found.append({
                "fid": m.group(1),
                "file": m.group(2),
                "severity": m.group(3).strip().lower(),
                "summary": m.group(4).strip(),
            })
        elif line.strip():
            in_block = False
    return found


def _parse_json_findings(
    text: str, *, floor: set[str] | None = None, rule_on: bool = False, use_llm_floor: bool = True,
) -> tuple[list[Any], list[Any]] | None:
    stripped = (text or "").strip()
    candidates = list(reversed(_JSON_FENCE_RE.findall(stripped)))
    if stripped.startswith(("[", "{")):
        candidates.append(stripped)
    for raw in candidates:
        obj = sj.load_dict(raw)
        if obj is not None:
            items = sj.get_list(obj, "findings")
        elif raw.lstrip().startswith("["):
            wrapped = sj.load_dict(f'{{"findings":{raw}}}')
            items = sj.get_list(wrapped, "findings") if wrapped is not None and len(wrapped) == 1 else None
        else:
            items = None
        if items is not None:
            eff_rule = rule_on or any(isinstance(i, dict) and "rule" in i for i in items)
            blocking = [
                item for item in items
                if _is_blocking_item(item, floor=floor, rule_on=eff_rule, use_llm_floor=use_llm_floor)
            ]
            non_fixed = [item for item in items if _is_non_fixed_item(item)]
            return blocking, non_fixed
    return None


def _merge_open_priors_and_json(open_priors: list[dict[str, str]], parsed: list[Any] | None) -> list[Any]:
    combined: list[Any] = list(open_priors)
    seen_fids = {item["fid"] for item in open_priors if item.get("fid")}
    for item in parsed or []:
        d = sj.as_dict(item)
        pid = (sj.get_str(d, "fid", "").strip() or sj.get_str(d, "prior_id", "").strip()) if d else ""
        if pid and pid in seen_fids:
            continue
        if pid:
            seen_fids.add(pid)
        combined.append(item)
    return combined


def extract_blocking_findings(
    text: str, *, plan_dir: str | Path | None = None, session_id: str | None = None,
    gate: str | None = None, gate_spec: dict[str, Any] | None = None,
) -> tuple[int, str, list[Any]]:
    """Extract (count, canonical_signature, items) from review-gate ledger or failure output."""
    from_ledger = _extract_from_ledger(plan_dir, session_id, gate, gate_spec, text)
    if from_ledger is not None:
        return from_ledger
    _level, _rev, floor, rule_on = _gate_review_opts(gate, gate_spec, text)
    use_llm_floor = _uses_llm_floor(gate, gate_spec, text)
    open_priors = _parse_open_prior_lines(text)
    parsed_pair = _parse_json_findings(text, floor=floor, rule_on=rule_on, use_llm_floor=use_llm_floor)
    parsed = parsed_pair[0] if parsed_pair is not None else None
    non_fixed = parsed_pair[1] if parsed_pair is not None else []
    if open_priors or parsed is not None:
        combined = _merge_open_priors_and_json(open_priors, parsed)
        if combined:
            keys = [_stable_finding_key(item) for item in combined]
            return len(combined), ap.canonical_finding_signature(keys), combined
        if non_fixed:
            keys = [_stable_finding_key(item) for item in non_fixed]
            return len(non_fixed), ap.canonical_finding_signature(keys), non_fixed
    for pat, group in ((_FILE_LINE_RE, 1), (_BULLET_RE, 0)):
        hits = [m.group(group).strip() for m in pat.finditer(text or "")]
        if hits:
            norm_hits = [lrl._norm_summary(h) or h for h in hits]
            return len(hits), ap.canonical_finding_signature(norm_hits), hits
    cleaned = (text or "").strip()
    fallback = cleaned[:200] if cleaned else "<empty-failure>"
    return 1, ap.canonical_finding_signature(lrl._norm_summary(cleaned) or fallback), [fallback]
