"""Structured fail-closed findings ledger for skill-kind `gate:adversarial-review` (RV-01).

Provides ONE shared ledger-key/path resolver for `llm_review_gate.py` argv gates
(`<sid>.<level>.<reviewer>`) and skill-kind `adversarial-review` gates (`<sid>.adversarial.skill`),
recursive whole-record credential sanitization, and hash-chained integrity verification
covering finding rows, surface rules, and policy transitions.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from adversarial_parser import (  # noqa: F401 — public re-exports
    load_json_dict_strict, parse_adversarial_result, parse_adversarial_result_detailed, parse_locations,
)
import llm_review_ledger as lrl
import safe_json as sj
import shipping_adapter as adapter
from verify_pass import gate_by_name

_LEVEL_LINE_RE = re.compile(r"\[llm-review-gate\]\s+level=(low|medium|high)\b")
_BINDING_KEY = "_adversarial_ledger_binding"
_DIGEST_KEY = "_adversarial_ledger_sha"
_IMMUTABLE_POLICY_KEYS = ("file", "severity", "reported_severity", "summary", "category", "rule", "tags")


def _argv_flag(argv: list[str], flag: str) -> str | None:
    prefix = f"{flag}="
    for idx, tok in enumerate(argv):
        if tok == flag and idx + 1 < len(argv):
            return argv[idx + 1].strip() or None
        if tok.startswith(prefix):
            return tok[len(prefix):].strip() or None
    return None


def is_adversarial_skill_gate(gate_name: str | None, gate_spec: dict[str, Any] | None) -> bool:
    """True only for skill-kind `adversarial-review` gates."""
    if not isinstance(gate_spec, dict) or gate_spec.get("kind") != "skill":
        return False
    bare = str(gate_name or "").strip().removeprefix("gate:").lower()
    spec_bare = str(gate_spec.get("name") or "").strip().removeprefix("gate:").lower()
    return "adversarial-review" in (bare, spec_bare, str(gate_spec.get("skill") or "").strip().lower())


def resolve_ledger_key(
    session_id: str | None, gate_name: str | None, gate_spec: dict[str, Any] | None, text: str = "",
) -> str | None:
    """ONE shared ledger key resolver for adversarial skill gates and llm_review_gate.py argv gates."""
    if not session_id:
        return None
    if is_adversarial_skill_gate(gate_name, gate_spec):
        return f"{session_id}.adversarial.skill"
    if not isinstance(gate_spec, dict) or gate_spec.get("kind") != "argv":
        return None
    argv = [str(a) for a in (gate_spec.get("argv") or [])]
    if not any("llm_review_gate.py" in a for a in argv):
        return None
    gate_low = str(gate_name or "").lower()
    level = _argv_flag(argv, "--level")
    if not level:
        m = _LEVEL_LINE_RE.search(text or "")
        level = m.group(1) if m else next((lvl for lvl in ("low", "medium", "high") if gate_low.endswith(f"-{lvl}")), None)
    if not level:
        return None
    reviewer = _argv_flag(argv, "--reviewer") or ("codex" if "cross-family" in gate_low else "claude")
    return f"{session_id}.{level}.{reviewer}"


def resolve_ledger_path(
    plan_dir: str | Path, session_id: str | None, gate_name: str | None, gate_spec: dict[str, Any] | None, text: str = "",
) -> Path | None:
    """Resolve the findings ledger path via `resolve_ledger_key`, or None."""
    key = resolve_ledger_key(session_id, gate_name, gate_spec, text)
    return lrl.ledger_path(plan_dir, key) if key else None


def _redact_text(text: str) -> tuple[str, bool]:
    if not text:
        return "", False
    redacted = adapter.redact(text, max_len=max(len(text) + 64, 4096))
    return redacted, redacted != text


def _sanitize_value(val: Any) -> tuple[Any, bool]:
    """Recursively redact every string in a persisted record so no reviewer-controlled field is skipped."""
    if isinstance(val, str):
        return _redact_text(val)
    if isinstance(val, list):
        out_l, changed = [], False
        for item in val:
            red, hit = _sanitize_value(item)
            out_l.append(red)
            changed = changed or hit
        return out_l, changed
    if isinstance(val, dict):
        out_d, changed = {}, False
        for k, v in val.items():
            rk, khit = _redact_text(k) if isinstance(k, str) else (k, False)
            if rk in out_d:
                raise ValueError("sanitized key collision")
            rv, vhit = _sanitize_value(v)
            out_d[rk] = rv
            changed = changed or khit or vhit
        return out_d, changed
    return val, False


def _sanitize_rows_and_rule(rows: list[dict[str, Any]], rule_text: str) -> tuple[list[dict[str, Any]], str, bool] | None:
    """Redact every string in every finding row and surface rule; fail closed if a path changes or fids collide."""
    red_rule, rule_hit = _redact_text(rule_text)
    cleaned: list[dict[str, Any]] = []
    any_hit = rule_hit
    for row in rows:
        _red_file, file_hit = _redact_text(str(row.get("file") or ""))
        if file_hit:
            return None
        try:
            red_row, row_hit = _sanitize_value(row)
        except ValueError:
            return None
        if not isinstance(red_row, dict) or not str(red_row.get("fid") or "").strip():
            return None
        tags = [str(t) for t in (red_row.get("tags") or [])]
        if row_hit and "credential-redacted" not in tags:
            tags.append("credential-redacted")
        red_row["tags"] = tags
        any_hit = any_hit or row_hit
        cleaned.append(red_row)
    fids = [str(r["fid"]) for r in cleaned]
    if len(set(fids)) != len(fids):
        return None
    return cleaned, red_rule, any_hit


def _canonical_rows_sha256(rows: list[dict[str, Any]]) -> str:
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _attempt_digest(
    attempt: int, result_sha256: str, rule_text: str,
    prev_surface_sha: str, prev_policy_sha: str, rows: list[dict[str, Any]],
) -> str:
    payload = json.dumps(
        {
            "attempt": attempt, "result_sha256": result_sha256, "rule": rule_text,
            "prev_surface_sha256": prev_surface_sha, "prev_policy_sha256": prev_policy_sha, "rows": rows,
        },
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _read_strict_records(path: Path) -> tuple[list[dict[str, Any]] | None, bytes | None]:
    """Read raw ledger bytes and parse every non-empty line with duplicate-key rejection."""
    try:
        raw_bytes = path.read_bytes()
        text = raw_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None, None
    recs: list[dict[str, Any]] = []
    for ln in text.split("\n"):
        if not ln.strip():
            continue
        rec = load_json_dict_strict(ln)
        if rec is None:
            return None, None
        recs.append(rec)
    return recs, raw_bytes


def _reconcile_rows(
    prior_recs: list[dict[str, Any]], parsed: list[dict[str, Any]], resolved_fids: set[str], attempt: int,
) -> list[dict[str, Any]]:
    """Fail-closed cross-round reconciliation: omitted prior open findings stay OPEN."""
    prior_open = {fid: r for fid, r in lrl.latest_by_id(prior_recs).items() if r.get("status", "open") in ("open", "unverifiable")}
    prior_fps = {lrl.fingerprint(r) for r in prior_open.values()}
    rows: list[dict[str, Any]] = []
    for f in parsed:
        row = {**f, "kind": "finding", "attempt": attempt}
        if row.get("non_blocking") is True:
            if _matches_prior_open(row, prior_open, prior_fps):
                row.pop("non_blocking", None)
            else:
                row["status"] = "noted"
        rows.append(row)
    seen = {str(f["fid"]) for f in parsed}
    for fid in sorted(resolved_fids):
        if fid in prior_open and fid not in seen:
            seen.add(fid)
            rows.append({**prior_open[fid], "kind": "finding", "attempt": attempt, "status": "fixed", "evidence": "explicitly resolved in structured result"})
    for fid, prior in prior_open.items():
        if fid not in seen:
            rows.append({**prior, "kind": "finding", "attempt": attempt, "status": "open", "evidence": f"omitted in adversarial-review attempt {attempt}; carried forward as OPEN"})
    return rows


def _prev_chain_anchors(path: Path) -> tuple[str, str]:
    if not path.exists():
        return "", ""
    recs, _raw = _read_strict_records(path)
    if not recs:
        return "", ""
    surf_indices = [i for i, r in enumerate(recs) if r.get("kind") == "surface"]
    if not surf_indices:
        return "", ""
    last_idx = surf_indices[-1]
    prev_surf_sha = str(recs[last_idx].get("attempt_sha256") or "")
    tail = recs[last_idx + 1:]
    prev_pol_sha = _canonical_rows_sha256(tail) if tail else ""
    return prev_surf_sha, prev_pol_sha


def _append_attempt(path: Path, rows: list[dict[str, Any]], attempt: int, sha: str, rule_text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    prev_surf_sha, prev_pol_sha = _prev_chain_anchors(path)
    att_sha = _attempt_digest(attempt, sha, rule_text, prev_surf_sha, prev_pol_sha, rows)
    surface = {
        "kind": "surface", "attempt": attempt, "hashes": {}, "result_sha256": sha,
        "finding_count": len(rows), "rows_sha256": _canonical_rows_sha256(rows),
        "attempt_sha256": att_sha, "prev_surface_sha256": prev_surf_sha,
        **({"prev_policy_sha256": prev_pol_sha} if prev_pol_sha else {}),
        **({"rule": rule_text} if rule_text else {}),
    }
    sj.close_torn_line(path)
    with open(path, "a", encoding="utf-8") as fh:  # single-writer: this session's verify-record call
        fh.write("".join(json.dumps(r) + "\n" for r in rows) + json.dumps(surface) + "\n")


def _file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def record_policy_ledger_digest(
    state: dict[str, Any], gate_names: list[str], lpaths: dict[str, Path | None],
) -> None:
    """Update the state-bound ledger digest after a trusted `_relabel` or `_undo` write."""
    digests = state.setdefault(_DIGEST_KEY, {})
    for name in gate_names:
        path = lpaths.get(name)
        if path is not None and path.name.endswith(".adversarial.skill.findings.ndjson") and path.exists():
            if digest := _file_sha256(path):
                digests[name] = digest


def _validate_policy_rows(
    post_rows: list[dict[str, Any]], prev_att: int, prev_by_fid: dict[str, dict[str, Any]],
) -> bool:
    for r in post_rows:
        if r.get("kind") != "finding" or r.get("attempt") != prev_att:
            return False
        fid = r.get("fid")
        if not isinstance(fid, str) or fid not in prev_by_fid:
            return False
        orig = prev_by_fid[fid]
        if any(r.get(k) != orig.get(k) for k in _IMMUTABLE_POLICY_KEYS):
            return False
        is_relabel = r.get("policy") == "followup" and r.get("status") == "noted" and r.get("severity") in ("medium", "low")
        is_undo = r.get("accept_undone") is True and r.get("status") == orig.get("status")
        if not (is_relabel or is_undo):
            return False
    return True


def _split_attempt_segment(
    seg: list[dict[str, Any]], prev_att: int, att: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    post_rows: list[dict[str, Any]] = []
    att_rows: list[dict[str, Any]] = []
    in_att = False
    for r in seg:
        if r.get("kind") != "finding":
            return None
        r_att = r.get("attempt")
        if not in_att and prev_att > 0 and r_att == prev_att:
            post_rows.append(r)
        elif r_att == att:
            in_att = True
            att_rows.append(r)
        else:
            return None
    return post_rows, att_rows


def _verify_one_surface(
    surface: dict[str, Any], seg: list[dict[str, Any]],
    prev_att: int, prev_att_sha: str, prev_by_fid: dict[str, dict[str, Any]],
) -> tuple[int, str, dict[str, dict[str, Any]]] | None:
    att = surface.get("attempt")
    if not isinstance(att, int) or isinstance(att, bool) or att <= prev_att:
        return None
    parts = _split_attempt_segment(seg, prev_att, att)
    if parts is None:
        return None
    post_rows, att_rows = parts
    if post_rows and not _validate_policy_rows(post_rows, prev_att, prev_by_fid):
        return None
    res_sha, exp_cnt = surface.get("result_sha256"), surface.get("finding_count")
    exp_rows_sha, exp_att_sha = surface.get("rows_sha256"), surface.get("attempt_sha256")
    rule_raw = surface.get("rule", "")
    if (not isinstance(res_sha, str) or not res_sha or not isinstance(exp_cnt, int) or isinstance(exp_cnt, bool)
            or not isinstance(exp_rows_sha, str) or not isinstance(exp_att_sha, str) or not isinstance(rule_raw, str)):
        return None
    exp_pol_sha = _canonical_rows_sha256(post_rows) if post_rows else ""
    if surface.get("prev_surface_sha256") != prev_att_sha or surface.get("prev_policy_sha256", "") != exp_pol_sha:
        return None
    if len(att_rows) != exp_cnt or _canonical_rows_sha256(att_rows) != exp_rows_sha:
        return None
    if _attempt_digest(att, res_sha, rule_raw, prev_att_sha, exp_pol_sha, att_rows) != exp_att_sha:
        return None
    fids = [r.get("fid") for r in att_rows]
    if any(not isinstance(f, str) or not f for f in fids) or len(set(fids)) != len(fids):
        return None
    return att, exp_att_sha, {str(r["fid"]): r for r in att_rows}


def _verify_chain(recs: list[dict[str, Any]], *, allow_trailing_policy: bool = False) -> tuple[bool, dict[str, Any] | None]:
    surf_indices = [i for i, r in enumerate(recs) if r.get("kind") == "surface"]
    if not surf_indices:
        return False, None
    seg_start, prev_att, prev_att_sha = 0, 0, ""
    prev_by_fid: dict[str, dict[str, Any]] = {}
    for s_idx in surf_indices:
        checked = _verify_one_surface(recs[s_idx], recs[seg_start:s_idx], prev_att, prev_att_sha, prev_by_fid)
        if checked is None:
            return False, None
        prev_att, prev_att_sha, prev_by_fid = checked
        seg_start = s_idx + 1
    tail = recs[seg_start:]
    if tail and not (allow_trailing_policy and _validate_policy_rows(tail, prev_att, prev_by_fid)):
        return False, None
    return True, recs[surf_indices[-1]]


def verify_prior_ledger(path: Path, state: dict[str, Any], gate: str) -> bool:
    """Verify an existing ledger on disk before appending another attempt (fail closed on tampering)."""
    expected_sha = (state.get(_DIGEST_KEY) or {}).get(gate)
    if not path.exists():
        return expected_sha is None
    recs, raw_bytes = _read_strict_records(path)
    if recs is None or raw_bytes is None:
        return False
    if expected_sha is not None:
        if not isinstance(expected_sha, str) or hashlib.sha256(raw_bytes).hexdigest() != expected_sha:
            return False
        return bool(recs) and _verify_chain(recs, allow_trailing_policy=True)[0]
    if not recs:
        return not raw_bytes.strip()
    return _verify_chain(recs, allow_trailing_policy=False)[0]


def _matches_prior_open(row: dict[str, Any], prior_open: dict[str, dict[str, Any]], prior_fps: set[str]) -> bool:
    fid = str(row.get("fid") or "")
    if fid in prior_open or any(fid.startswith(f"{p}:") or p.startswith(f"{fid}:") for p in prior_open):
        return True
    return lrl.fingerprint(row) in prior_fps


def _record_done_pass(
    session_id: str, gate: str, state: dict[str, Any], led_path: Path, prior_recs: list[dict[str, Any]],
    attempt: int, result_file: str | Path | None, raw_text: str,
) -> dict[str, Any] | None:
    """Validate and record a `status == 'done'` adversarial pass; return refusal dict if invalid."""
    if not verify_prior_ledger(led_path, state, gate):
        return {"action": "error", "message": f"{session_id} {gate}: cannot mark done — existing ledger failed integrity verification"}
    if not result_file or not raw_text or not raw_text.strip():
        return {"action": "error", "message": f"{session_id} {gate}: cannot mark done — result file is missing or empty"}
    parsed = parse_adversarial_result_detailed(raw_text)
    if parsed is None:
        return {"action": "error", "message": (
            f"{session_id} {gate}: cannot mark done — result file is unparseable "
            '(expected JSON {"verdict":"APPROVE","rule":"...","findings":[],"resolved":[]} or structured synthesis)'
        )}
    findings, resolved_fids, rule_text, explicit_clean = parsed
    open_rows = [r for r in findings if r.get("status", "open") == "open"]
    prior_open = {fid: r for fid, r in lrl.latest_by_id(prior_recs).items() if r.get("status", "open") in ("open", "unverifiable")}
    prior_fps = {lrl.fingerprint(r) for r in prior_open.values()}
    blocking_sevs = ("high", "critical", "blocker")
    if open_rows:
        has_blocking = any(
            (not r.get("non_blocking") and (r.get("severity") in blocking_sevs or r.get("reported_severity") in blocking_sevs))
            or _matches_prior_open(r, prior_open, prior_fps)
            for r in open_rows
        )
        if not explicit_clean or has_blocking:
            return {"action": "error", "message": f"{session_id} {gate}: cannot mark done — result file still reports open finding(s)"}
    if prior_open and resolved_fids and not set(prior_open).issubset(resolved_fids):
        return {"action": "error", "message": f"{session_id} {gate}: cannot mark done — prior open finding(s) were not resolved"}
    if prior_open and not resolved_fids and not explicit_clean:
        return {"action": "error", "message": f"{session_id} {gate}: cannot mark done — empty result lacks explicit resolution or APPROVE verdict"}
    sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    fixed = [{**r, "kind": "finding", "attempt": attempt, "status": "fixed",
              "evidence": "verified status=='done' adversarial-review pass"} for r in prior_open.values()]
    noted = [{**r, "kind": "finding", "attempt": attempt, "status": "noted",
              "evidence": f"{r['evidence']} -- non-blocking finding on APPROVE adversarial-review pass"
              if r.get("evidence") else "non-blocking finding on APPROVE adversarial-review pass"} for r in open_rows]
    sanitized = _sanitize_rows_and_rule(fixed + noted, rule_text)
    if sanitized is None or sanitized[2]:
        return {"action": "error", "message": f"{session_id} {gate}: cannot mark done — failed to sanitize ledger rows or rule"}
    try:
        _append_attempt(led_path, sanitized[0], attempt, sha, sanitized[1])
    except OSError as exc:
        return {"action": "error", "message": f"{session_id} {gate}: cannot mark done — ledger write failed ({exc})"}
    if digest := _file_sha256(led_path):
        state.setdefault(_DIGEST_KEY, {})[gate] = digest
    return None


def record_verify_result(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gate: str,
    gates: list[dict[str, Any]], status: str, result_file: str | Path | None, raw_text: str,
) -> dict[str, Any] | None:
    """Write a complete ledger attempt for skill-kind `adversarial-review` BEFORE `_fail_or_defer`."""
    g_spec = gate_by_name(gates, gate)
    key = resolve_ledger_key(session_id, gate, g_spec) if is_adversarial_skill_gate(gate, g_spec) else None
    if not key:
        return None
    led_path, prior_recs = lrl.ledger_path(plan_dir, key), lrl.load(plan_dir, key)
    attempt = lrl.last_attempt(prior_recs) + 1
    if status == "done":
        state.get(_BINDING_KEY, {}).pop(gate, None)
        return _record_done_pass(session_id, gate, state, led_path, prior_recs, attempt, result_file, raw_text)
    bindings = state.setdefault(_BINDING_KEY, {})
    bindings[gate] = {}
    if not verify_prior_ledger(led_path, state, gate):
        return None
    parsed = parse_adversarial_result(raw_text) if (result_file and raw_text and raw_text.strip()) else None
    if parsed is None:
        return None
    sanitized = _sanitize_rows_and_rule(parsed[0], parsed[2])
    if sanitized is None:
        return None
    san_resolved = {_redact_text(fid)[0] for fid in parsed[1]}
    rows = _reconcile_rows(prior_recs, sanitized[0], san_resolved, attempt)
    if not rows:
        return None
    sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    try:
        _append_attempt(led_path, rows, attempt, sha, sanitized[1])
    except OSError:
        return None
    ledger_sha = _file_sha256(led_path)
    if not ledger_sha:
        return None
    state.setdefault(_DIGEST_KEY, {})[gate] = ledger_sha
    bindings[gate] = {"ledger_attempt": attempt, "result_sha256": sha, "ledger_sha256": ledger_sha}
    return None


def pop_verify_binding(state: dict[str, Any], gate: str, gate_spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """Pop binding dict for an adversarial skill gate, or None for other gates."""
    if not is_adversarial_skill_gate(gate, gate_spec):
        return None
    if not isinstance(bindings := state.get(_BINDING_KEY), dict):
        return {}
    val = bindings.pop(gate, {})
    if not bindings:
        state.pop(_BINDING_KEY, None)
    return val if isinstance(val, dict) else {}


def verify_ledger_integrity(
    path: Path | None, attempt: Any, result_sha256: Any, *, ledger_sha256: Any = None,
) -> bool:
    """Verify full-file digest, zero damaged/duplicate-key lines, and unbroken surface+rule chain."""
    if path is None or not path.exists() or not isinstance(attempt, int) or not isinstance(result_sha256, str) or not result_sha256:
        return False
    recs, raw_bytes = _read_strict_records(path)
    if recs is None or raw_bytes is None:
        return False
    if ledger_sha256 is not None:
        if not isinstance(ledger_sha256, str) or hashlib.sha256(raw_bytes).hexdigest() != ledger_sha256:
            return False
    ok, last_surf = _verify_chain(recs, allow_trailing_policy=False)
    return bool(ok and last_surf is not None and last_surf.get("attempt") == attempt and last_surf.get("result_sha256") == result_sha256)


def surface_matches_binding(
    recs: list[dict[str, Any]] | None, attempt: Any, result_sha256: Any, *,
    ledger_path: Path | None = None, ledger_sha256: Any = None,
) -> bool:
    """True only when the ledger is intact and its `surface` chain matches `(attempt, result_sha256, ledger_sha256)`."""
    if not isinstance(attempt, int) or not isinstance(result_sha256, str) or not result_sha256:
        return False
    if ledger_path is not None:
        return verify_ledger_integrity(ledger_path, attempt, result_sha256, ledger_sha256=ledger_sha256)
    ok, last_surf = _verify_chain(recs or [], allow_trailing_policy=False)
    return bool(ok and last_surf is not None and last_surf.get("attempt") == attempt and last_surf.get("result_sha256") == result_sha256)
