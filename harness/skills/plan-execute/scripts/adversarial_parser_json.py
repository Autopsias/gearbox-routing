"""Strict JSON, location, severity, and finding-row primitives for `adversarial_parser.py` (RV-01).

All JSON decoding rejects duplicate keys anywhere in the tree. All alias pairs
(`severity`/`impact`, `summary`/`title`, `fid`/`prior_id`, `status`/`prior`/`resolved`,
`blocking_rule`/`rule`) fail closed on type mismatch or disagreement.
"""

from __future__ import annotations

import json
import re
from typing import Any

from adversarial_vocab import (  # noqa: F401 — public re-exports
    ALLOWED_VERDICTS, BLOCKING_VERDICTS, CLEAN_VERDICTS, HALT_KEY_EXACT, HALT_KEY_PREFIXES,
    VERDICT_LABEL_KEYS, is_blocking_verdict, is_halt_key, norm_key, norm_verdict_str,
)
import llm_review_ledger as lrl

_PAREN_LINE_RE = re.compile(r"\s*\(\s*lines?\s+(\d+)(?:\s*[-–]\s*\d+)?\s*\)\s*$", re.I)
_SYM_QUAL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)*$")
_LINE_SUFFIX_RE = re.compile(r"^(.*?)(?::L?|#L)(\d+)(?::\d+)?(?:\s*[-–]\s*L?\d+(?::\d+)?)?$", re.I)
_SPLIT_LOC_RE = re.compile(r"(?:\s*[,;&+]\s*|\s+and\s+)", re.I)
_RULE_COND_RE = re.compile(r"(?:^|\s)(\d+)\.\s+")
_PATH_EXT_RE = re.compile(r"^[A-Za-z0-9_.-]+\.[A-Za-z0-9]+$")
_DOTFILE_RE = re.compile(r"^\.[A-Za-z0-9_.-]+$")

_CLAUDE_SEV_MAP = {"blocker": "blocker", "critical": "critical", "high": "high", "medium": "medium", "low": "low"}
_CODEX_IMPACT_MAP = {"blocking": "high", "material": "medium", "minor": "low"}
_RESOLVED_STATUSES = frozenset({"fixed", "resolved", "closed"})
_EXTENSIONLESS_REPO_FILES = frozenset({
    "Makefile", "GNUmakefile", "Dockerfile", "Containerfile", "Justfile", "Procfile", "Gemfile", "Rakefile", "Brewfile",
    "Vagrantfile", "Jenkinsfile", "CODEOWNERS", "README", "LICENSE", "NOTICE", "CHANGELOG", "AUTHORS", "COPYING",
    "INSTALL", "NEWS", "TODO", "Tiltfile", "Earthfile", "Caddyfile", "Taskfile", "BUILD", "WORKSPACE",
})
_JSON_FINDING_SIGNAL_KEYS = frozenset({
    "severity", "impact", "reported_severity", "blocking_rule", "resolved_fids", "fixed_fids", "prior_id", "fid",
}) | VERDICT_LABEL_KEYS
_JSON_CLEAN_VERDICTS = CLEAN_VERDICTS
_KNOWN_JSON_KEYS = frozenset({
    "fid", "prior_id", "status", "prior", "resolved", "severity", "impact", "reported_severity", "summary", "title",
    "file", "files", "scope", "location", "line", "evidence", "category", "tags", "rule",
})
_BAD_PATH_CHARS = "*?,;()[]<>`'\":#&+|\\"


def _no_dup_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key: {key!r}")
        out[key] = val
    return out


def load_json_dict_strict(raw: str) -> dict[str, Any] | None:
    """Parse a JSON object rejecting duplicate keys anywhere in the tree."""
    try:
        val = json.loads(raw, object_pairs_hook=_no_dup_pairs)
    except (TypeError, ValueError, RecursionError):
        return None
    return val if isinstance(val, dict) else None


def load_json_strict(raw: str) -> tuple[bool, Any]:
    """Decode any JSON value rejecting duplicate keys anywhere in the tree -> (ok, value)."""
    try:
        return True, json.loads(raw, object_pairs_hook=_no_dup_pairs)
    except (TypeError, ValueError, RecursionError):
        return False, None


def load_json_value(raw: str) -> Any:
    """Parse a JSON object or array rejecting duplicate keys anywhere in the tree."""
    ok, val = load_json_strict(raw)
    return val if (ok and isinstance(val, (dict, list))) else None


def normalize_rule_header(raw: Any) -> str:
    text = str(raw or "").strip().strip("`").strip()
    return "" if (not text or text.lower() == "none" or text.lower().startswith("default:")) else text


def has_duplicate_rule_numbers(rule_text: str) -> bool:
    """True when a blocking rule repeats any numbered condition (e.g. `1. ... 1. ...`)."""
    nums = [int(m.group(1)) for m in _RULE_COND_RE.finditer(rule_text or "")]
    return len(nums) != len(set(nums))


def _norm_dict(d: dict[str, Any]) -> dict[str, Any] | None:
    out: dict[str, Any] = {}
    for k, v in d.items():
        if not isinstance(k, str):
            return None
        nk = norm_key(k)
        if nk in out:
            return None
        out[nk] = v
    return out


def _is_nonempty_halt_val(val: Any) -> bool:
    if val is None or val is False:
        return False
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, (list, tuple, dict)):
        return len(val) > 0
    return val != 0 if isinstance(val, (int, float)) else True


def has_nonempty_halt_key(val: Any) -> bool:
    """Recursively detect any non-empty halt field (`owner_calls`, `conflicts`, etc.) anywhere in a JSON tree."""
    if isinstance(val, dict):
        return any(
            (isinstance(k, str) and is_halt_key(norm_key(k), allow_prefix=True) and _is_nonempty_halt_val(v))
            or has_nonempty_halt_key(v) for k, v in val.items()
        )
    return any(has_nonempty_halt_key(x) for x in val) if isinstance(val, (list, tuple)) else False


def _is_review_or_halt_dict(d: dict[str, Any]) -> bool:
    norm_keys = {norm_key(k) for k in d if isinstance(k, str)}
    if "findings" in norm_keys or any(is_halt_key(k, allow_prefix=True) for k in norm_keys) or (norm_keys & _JSON_FINDING_SIGNAL_KEYS):
        return True
    return bool(norm_keys & {"summary", "title"}) and bool(norm_keys & {"file", "files", "scope", "location"})


def is_review_or_halt_json(val: Any) -> bool:
    """Recursively True when any object in `val` carries findings, halt keys, or finding-structure fields."""
    if isinstance(val, dict):
        return _is_review_or_halt_dict(val) or any(is_review_or_halt_json(v) for v in val.values())
    if isinstance(val, (list, tuple)):
        return any(is_review_or_halt_json(x) for x in val)
    return False


def is_json_findings_container(val: Any, *, inside_md_finding: bool) -> bool:
    """True for a standalone top-level JSON findings container (never an evidence sample inside Markdown)."""
    if inside_md_finding:
        return False
    return any(isinstance(k, str) and norm_key(k) == "findings" for k in val) if isinstance(val, dict) else isinstance(val, list)


def is_json_halt_or_finding_obj(val: Any) -> bool:
    return is_review_or_halt_json(val)


def has_unfenced_review_or_halt_json(text: str) -> bool:
    """True when unfenced text contains any JSON object/array with review/halt structure or duplicate keys."""
    dec, idx, n = json.JSONDecoder(), 0, len(text)
    while idx < n:
        pos_obj, pos_arr = text.find("{", idx), text.find("[", idx)
        if pos_obj == -1 and pos_arr == -1:
            break
        pos = pos_obj if pos_arr == -1 else (pos_arr if pos_obj == -1 else min(pos_obj, pos_arr))
        try:
            _raw_val, end = dec.raw_decode(text, pos)
        except ValueError:
            idx = pos + 1
            continue
        except RecursionError:
            return True
        strict_val = load_json_value(text[pos:end])
        if strict_val is None or is_review_or_halt_json(strict_val):
            return True
        idx = end
    return False


def _parse_single_location(token: str) -> tuple[str, int | None, str] | None:
    s = token.strip().lstrip("-• ").strip().strip("`'\" ").rstrip(".,:")
    if not s:
        return None
    orig, line = s, None
    if m_paren := _PAREN_LINE_RE.search(s):
        line, s = int(m_paren.group(1)), s[:m_paren.start()].strip().strip("`'\"")
    if "::" in s:
        path_part, sym_part = s.split("::", 1)
        if not _SYM_QUAL_RE.match(sym_part.strip()):
            return None
        s = path_part.strip().strip("`'\"")
    if (m_line := _LINE_SUFFIX_RE.match(s)) and m_line.group(1):
        suffix_line = int(m_line.group(2))
        if line is not None and line != suffix_line:
            return None
        s, line = m_line.group(1).strip().strip("`'\""), suffix_line
    s = s.rstrip(".,:")
    if (not s or any(c.isspace() for c in s) or any(ch in s for ch in _BAD_PATH_CHARS)
            or s.startswith(("http://", "https://")) or s in {"/", ".", ".."}):
        return None
    if "/" in s or _DOTFILE_RE.match(s) or _PATH_EXT_RE.match(s) or s in _EXTENSIONLESS_REPO_FILES:
        return (s, line, orig)
    return None


def parse_locations_with_raw(raw: Any) -> list[tuple[str, int | None, str]]:
    """Parse explicit file[:line] references keeping the original token for safety checks; [] fails closed."""
    if isinstance(raw, (list, tuple)):
        if any(not isinstance(e, str) or not e.strip() for e in raw):
            return []
        raw_items = [p for e in raw for p in _SPLIT_LOC_RE.split(e.strip())]
    elif isinstance(raw, str) and raw.strip():
        raw_items = _SPLIT_LOC_RE.split(raw.strip())
    else:
        return []
    out, seen = [], set()
    for part in raw_items:
        if (parsed := _parse_single_location(part)) is None:
            return []
        if parsed not in seen:
            seen.add(parsed)
            out.append(parsed)
    return out


def parse_locations(raw: Any) -> list[tuple[str, int | None]]:
    return [(p, ln) for p, ln, _ in parse_locations_with_raw(raw)]


def map_severity(raw: Any, *, codex_only: bool = False) -> tuple[str, str] | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip().lower()
    if val in _CODEX_IMPACT_MAP:
        return _CODEX_IMPACT_MAP[val], val
    return (_CLAUDE_SEV_MAP[val], val) if (not codex_only and val in _CLAUDE_SEV_MAP) else None


def parse_tags_strict(raw: Any) -> list[str] | None:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [t.strip() for t in re.split(r"[,;\s]+", raw.strip()) if t.strip()]
    if isinstance(raw, (list, tuple)):
        out: list[str] = []
        for entry in raw:
            if not isinstance(entry, str):
                return None
            if entry.strip():
                out.append(entry.strip())
        return out
    return None


def build_finding_rows(
    *, summary: str, sev_pair: tuple[str, str], locs: list[tuple[Any, ...]],
    evidence: str = "", category: str = "", tags: list[str] | None = None,
    status: str = "open", fid: str = "", rule: Any = None, has_rule: bool = False,
    explicit_line: int | None = None, reported_severity: str | None = None,
) -> list[dict[str, Any]]:
    severity, raw_label = sev_pair
    rep_sev = reported_severity if reported_severity is not None else severity
    base_fids = [fid if fid else lrl.fingerprint({"file": loc[0], "summary": summary}) for loc in locs]
    counts: dict[str, int] = {}
    for bf in base_fids:
        counts[bf] = counts.get(bf, 0) + 1
    occ: dict[str, int] = {}
    rows: list[dict[str, Any]] = []
    for idx, loc in enumerate(locs):
        path, parsed_line = loc[0], loc[1]
        raw_loc = str(loc[2]) if len(loc) > 2 else ""
        bf = base_fids[idx]
        occ[bf] = occ.get(bf, 0) + 1
        row_fid = f"{bf}:{occ[bf]}" if counts[bf] > 1 else bf
        rows.append({
            "kind": "finding", "fid": row_fid, "_explicit_fid": bool(fid),
            "severity": severity, "reported_severity": rep_sev,
            "file": path, "line": parsed_line if parsed_line is not None else explicit_line,
            **({"location": raw_loc} if raw_loc and raw_loc != path else {}),
            "summary": summary, "evidence": evidence, "category": category, "tags": list(tags or []), "status": status,
            **({"impact": raw_label} if raw_label in _CODEX_IMPACT_MAP else {}),
            **({"rule": rule} if has_rule else {}),
        })
    return rows


def finalize_fids(rows: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Reject duplicate explicit fids; deterministically disambiguate auto-fingerprinted collisions."""
    fid_counts: dict[str, int] = {}
    explicit_fids: set[str] = set()
    for r in rows:
        fid = str(r["fid"])
        if r.get("_explicit_fid"):
            if fid in explicit_fids:
                return None
            explicit_fids.add(fid)
        fid_counts[fid] = fid_counts.get(fid, 0) + 1
    if any(fid_counts[fid] > 1 for fid in explicit_fids):
        return None
    occ: dict[str, int] = {}
    out: list[dict[str, Any]] = []
    for r in rows:
        clean = {k: v for k, v in r.items() if k != "_explicit_fid"}
        fid = str(clean["fid"])
        if fid_counts[fid] > 1:
            occ[fid] = occ.get(fid, 0) + 1
            clean["fid"] = f"{fid}:{occ[fid]}"
        out.append(clean)
    return out


def _strict_str_alias(item: dict[str, Any], k1: str, k2: str) -> tuple[bool, str]:
    vals: list[str] = []
    for k in (k1, k2):
        if k not in item or item[k] is None:
            continue
        if not isinstance(item[k], str) or not item[k].strip():
            return False, ""
        vals.append(item[k].strip())
    if len(vals) == 2 and vals[0] != vals[1]:
        return False, ""
    return True, (vals[0] if vals else "")


def _resolve_json_severity(item: dict[str, Any]) -> tuple[str, str] | None:
    pairs: list[tuple[str, str]] = []
    for k in ("severity", "impact"):
        if k not in item or item[k] is None:
            continue
        mapped = map_severity(item[k])
        if mapped is None:
            return None
        pairs.append(mapped)
    if not pairs or (len(pairs) == 2 and pairs[0][0] != pairs[1][0]):
        return None
    return pairs[1] if (len(pairs) == 2 and pairs[1][1] in _CODEX_IMPACT_MAP) else pairs[0]


def _resolve_json_status(item: dict[str, Any]) -> tuple[bool, str]:
    ok, raw_st = _strict_str_alias(item, "status", "prior")
    if not ok:
        return False, ""
    st = raw_st.lower()
    res = item.get("resolved")
    if res is not None and not isinstance(res, bool):
        return False, ""
    if res is True:
        return (False, "") if (st and st not in _RESOLVED_STATUSES) else (True, "fixed")
    if res is False and st in _RESOLVED_STATUSES:
        return False, ""
    return True, (st or "open")


def _collect_json_locations(item: dict[str, Any]) -> list[tuple[str, int | None, str]]:
    parts: list[str] = []
    for key in ("files", "file", "scope", "location"):
        val = item.get(key)
        if val is None:
            continue
        if isinstance(val, (list, tuple)):
            if not val or not all(isinstance(x, str) and x.strip() for x in val):
                return []
            parts.extend(val)
        elif isinstance(val, str) and val.strip():
            parts.append(val)
        else:
            return []
    return parse_locations_with_raw(parts) if parts else []


def _extra_json_evidence(item: dict[str, Any]) -> str:
    extras: list[str] = []
    for key in sorted(k for k in item if k not in _KNOWN_JSON_KEYS):
        val = item[key]
        if val is None or val == "":
            continue
        rendered = val.strip() if isinstance(val, str) else json.dumps(val, sort_keys=True, ensure_ascii=False)
        if rendered:
            extras.append(f"{key}: {rendered}")
    return " | ".join(extras)


def _normalize_json_item(item: Any) -> tuple[list[dict[str, Any]], set[str]] | None:
    if not isinstance(item, dict) or has_nonempty_halt_key(item):
        return None
    norm_item = _norm_dict(item)
    if norm_item is None:
        return None
    item = norm_item
    ok_st, status_raw = _resolve_json_status(item)
    ok_fid, fid = _strict_str_alias(item, "fid", "prior_id")
    if not ok_st or not ok_fid:
        return None
    if status_raw in _RESOLVED_STATUSES:
        return ([], {fid}) if fid else None
    if status_raw != "open":
        return None
    ok_sum, summary = _strict_str_alias(item, "summary", "title")
    tags = parse_tags_strict(item.get("tags"))
    sev_pair = _resolve_json_severity(item)
    locs = _collect_json_locations(item)
    if not ok_sum or not summary or tags is None or sev_pair is None or not locs:
        return None
    rep_raw, raw_line = item.get("reported_severity"), item.get("line")
    rep_pair = map_severity(rep_raw) if rep_raw is not None else None
    if (rep_raw is not None and rep_pair is None) or (raw_line is not None and (not isinstance(raw_line, int) or isinstance(raw_line, bool))):
        return None
    for str_key in ("evidence", "category"):
        if item.get(str_key) is not None and not isinstance(item.get(str_key), str):
            return None
    evidence = " | ".join(p for p in (str(item.get("evidence") or "").strip(), _extra_json_evidence(item)) if p)
    return build_finding_rows(
        summary=summary, sev_pair=sev_pair, locs=locs, evidence=evidence,
        category=str(item.get("category") or "").strip(), tags=tags, status="open", fid=fid,
        rule=item.get("rule"), has_rule=("rule" in item and item["rule"] is not None),
        explicit_line=raw_line, reported_severity=rep_pair[0] if rep_pair else None,
    ), set()


def _resolve_json_verdict(parsed: dict[str, Any], default_verdict: str) -> tuple[bool, str]:
    vals: set[str] = set()
    for vk in VERDICT_LABEL_KEYS:
        if vk in parsed and parsed[vk] is not None:
            if not isinstance(parsed[vk], str) or not parsed[vk].strip():
                return False, ""
            nv = norm_verdict_str(parsed[vk])
            if nv not in ALLOWED_VERDICTS:
                return False, ""
            vals.add(nv)
    if d_verdict := norm_verdict_str(default_verdict):
        if d_verdict not in ALLOWED_VERDICTS:
            return False, ""
        vals.add(d_verdict)
    if len(vals) > 1:
        if not (vals <= CLEAN_VERDICTS):
            return False, ""
        return True, ("approve" if "approve" in vals else sorted(vals)[0])
    return True, (next(iter(vals)) if vals else "")


def _parse_json_object_header(
    parsed: dict[str, Any], default_rule: str, default_verdict: str = "",
) -> tuple[list[Any], set[str], str, str] | None:
    if has_nonempty_halt_key(parsed) or (normed := _norm_dict(parsed)) is None or not isinstance(normed.get("findings"), list):
        return None
    parsed = normed
    ok_v, eff_verdict = _resolve_json_verdict(parsed, default_verdict)
    if not ok_v:
        return None
    rules: list[str] = []
    for rk in ("blocking_rule", "rule"):
        if rk in parsed and parsed[rk] is not None:
            if not isinstance(parsed[rk], str):
                return None
            rules.append(normalize_rule_header(parsed[rk]))
    if len(rules) == 2 and rules[0] != rules[1]:
        return None
    if rules and default_rule and rules[0] != default_rule:
        return None
    rule_text = rules[0] if rules else default_rule
    resolved: set[str] = set()
    for key in ("resolved_fids", "fixed_fids", "fixed", "resolved"):
        if key not in parsed or parsed[key] is None:
            continue
        vals = parsed[key]
        if not isinstance(vals, list) or any(not isinstance(v, str) or not v.strip() for v in vals):
            return None
        resolved.update(v.strip() for v in vals)
    return parsed["findings"], resolved, rule_text, eff_verdict


def parse_json_payload(
    parsed: Any, default_rule: str = "", default_verdict: str = "",
) -> tuple[list[dict[str, Any]], set[str], str, bool] | None:
    """Validate and normalize a decoded JSON findings array or object -> (findings, resolved, rule, explicit_clean)."""
    if isinstance(parsed, dict):
        hdr = _parse_json_object_header(parsed, default_rule, default_verdict)
        if hdr is None:
            return None
        raw_items, resolved, rule_text, eff_verdict = hdr
    elif isinstance(parsed, list):
        raw_items, resolved, rule_text, eff_verdict = parsed, set(), default_rule, norm_verdict_str(default_verdict)
        if eff_verdict and eff_verdict not in ALLOWED_VERDICTS:
            return None
    else:
        return None
    if has_duplicate_rule_numbers(rule_text):
        return None
    findings: list[dict[str, Any]] = []
    for item in raw_items:
        norm = _normalize_json_item(item)
        if norm is None:
            return None
        findings.extend(norm[0])
        resolved.update(norm[1])
    final = finalize_fids(findings)
    if final is None or ({str(r["fid"]) for r in final} & resolved):
        return None
    if not final and eff_verdict and eff_verdict not in CLEAN_VERDICTS:
        return None
    if is_blocking_verdict(eff_verdict) and not any(r.get("severity") in ("high", "critical", "blocker") for r in final):
        return None
    clean_ok = eff_verdict in CLEAN_VERDICTS and all(
        r.get("severity") in ("low", "medium")
        and r.get("reported_severity") not in ("high", "critical", "blocker")
        for r in final
    )
    return final, resolved, rule_text, clean_ok
