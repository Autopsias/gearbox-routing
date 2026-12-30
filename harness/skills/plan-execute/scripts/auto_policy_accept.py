"""Per-finding rules of `auto_policy.accept_open_eligibility` (rn-02), split out for size.

Pure: no I/O. A finding is acceptable under --auto only when its whole ledger history is
MEDIUM or LOW, it names no security/secret/egress/auth subject or restricted path, and any
blocking-rule condition any of its rows cites names no Rails 1-4 subject.
"""

from __future__ import annotations

import re
from typing import Any

ACCEPT_SEVERITIES = frozenset({"medium", "low"})  # owner pick C1, 2026-12-09: single-reviewer HIGH and above never
# One-sided cross-family dissent (when the sibling Claude review passed with 0 blocking findings):
# still blocks CRITICAL/BLOCKER, security/secret/egress/auth, restricted paths, and Rails 1-4 rules.
CROSS_FAMILY_DISSENT_SEVERITIES = frozenset({"high", "medium", "low"})
# Known non-critical severities allowed on advisory `noted` rows; missing, unknown, and
# CRITICAL/BLOCKER severities fail closed regardless of gate type or follow-up markers.
NOTED_SAFE_SEVERITIES = frozenset({"high", "medium", "low", "info", "minor", "nit", "trivial"})
_ACCEPT_RESOLVED = frozenset({"fixed", "noted", "accepted", "retired"})
# shortcut: a keyword check cannot catch every wording (see auto-safety-contract.md); the
# reviewer's own MEDIUM/LOW rating is the other half of the guard. Do not grow it per one-off.
_SECURITY_WORDS = r"secur\w*|secrets?|egress|(?:o|un|re|pre)?auth\w*|credentials?|passwords?|tokens?|api[ _-]?keys?|private[ _-]?keys?"
_ACCEPT_SECURITY_RE = re.compile(rf"\b({_SECURITY_WORDS})\b", re.I)
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_REDACTED_MARKER = "***REDACTED***"
# A blocking-rule condition naming a Rails 1-4 subject keeps its findings from auto-accept.
_RAIL_RULE_RE = re.compile(
    rf"\b({_SECURITY_WORDS}|redacted|waiv\w*|irreversibl\w*|external\w*|deploy\w*"
    r"|releas\w*|checkpoints?|scope\w*|removed?|cuts?)\b", re.I)
_RULE_COND_RE = re.compile(r"(?:^|\s)(\d+)\.\s+")


def _norm_ident(text: str) -> str:
    plain = text.replace("_", " ")
    split = _CAMEL_SPLIT_RE.sub(r"\1 \2", text).replace("_", " ")
    return f"{plain} {split}" if split != plain else plain


def _rule_conditions(rule_text: Any) -> dict[int, str] | None:
    parts = _RULE_COND_RE.split(rule_text if isinstance(rule_text, str) else "")
    out: dict[int, str] = {}
    for i in range(1, len(parts) - 1, 2):
        num = int(parts[i])
        if num in out:
            return None
        out[num] = parts[i + 1].strip()
    return out


def _finding_text(rec: dict[str, Any]) -> str:
    tags = rec.get("tags")
    tag_text = " ".join(map(str, tags)) if isinstance(tags, (list, tuple)) else str(tags or "")
    return _norm_ident(" ".join(str(rec.get(k) or "") for k in ("file", "location", "summary", "evidence", "category")) + " " + tag_text)


def _has_redacted_credential(hist: list[dict[str, Any]], joined_text: str) -> bool:
    return any(bool(r.get("credential_redacted")) for r in hist) or _REDACTED_MARKER in joined_text


def _check_rule_refs(
    fid: str, hist: list[dict[str, Any]], conds: dict[int, str] | None,
) -> tuple[str | None, int | None]:
    """Validate every numbered `rule` citation in `hist` against `conds` (fails closed on Rails 1-4 or missing rules)."""
    last_num: int | None = None
    for r in hist:
        if "rule" not in r or str(r["rule"] or "").strip().lower() == "none":
            continue
        if conds is None:
            return f"{fid} cites a rule condition, but the blocking rule is missing or inconsistent", None
        try:
            num = int(str(r["rule"]).strip())
        except ValueError:
            return f"{fid} carries an unreadable rule number {r['rule']!r}", None
        cond = conds.get(num)
        if not cond:
            return f"{fid} cites rule condition {num}, which the blocking rule does not state", None
        if _RAIL_RULE_RE.search(_norm_ident(cond)):
            return f"{fid} cites rule condition {num}, which names a Rails 1-4 subject", None
        last_num = num
    return None, last_num


def check_noted_safety(
    fid: str, hist: list[dict[str, Any]], restricted: Any, *, conds: dict[int, str] | None = None,
) -> str | None:
    """Every `noted` finding blocks auto-accept/delta on CRITICAL/BLOCKER/unknown severity, security, restricted path, or Rails 1-4 rule."""
    for r in hist:
        for k in ("severity", "reported_severity"):
            if k == "reported_severity" and not r.get(k):
                continue
            sev = str(r.get(k) or "").strip().lower()
            if sev not in NOTED_SAFE_SEVERITIES:
                return f"{fid} severity {sev or 'missing'!r} in its ledger history"
    joined = " ".join(_finding_text(r) for r in hist)
    if _has_redacted_credential(hist, joined):
        return f"{fid} names a security/secret/egress/auth subject (redacted credential)"
    if _ACCEPT_SECURITY_RE.search(joined):
        return f"{fid} names a security/secret/egress/auth subject"
    for r in hist:
        f = r.get("file")
        if restricted is None or not isinstance(f, str) or not f.strip() or f in restricted:
            return f"{fid} names a restricted or unreadable path ({f!r})"
    why_rule, _ = _check_rule_refs(fid, hist, conds)
    return why_rule


def check_noted_safety_map(
    by_id: dict[str, list[dict[str, Any]]], restricted: Any, *, conds: dict[int, str] | None = None,
) -> str | None:
    """Return the first safety error on any finding whose latest status is `noted`, else None."""
    for fid, hist in by_id.items():
        if str(hist[-1].get("status", "open")).strip().lower() == "noted":
            if why := check_noted_safety(fid, hist, restricted, conds=conds):
                return why
    return None


def eval_gate_accept(
    gate: str, recs: list[dict[str, Any]] | None, conds: dict[int, str], restricted: Any, *, allow_high: bool = False,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Evaluate one failed gate's full ledger for `accept_open_eligibility`."""
    if recs is None:
        return f"gate {gate} is not an LLM review gate with a findings ledger", []
    rows = sorted((r for r in recs if isinstance(r, dict) and r.get("kind") == "finding"),
                  key=lambda r: r.get("attempt", 0) if isinstance(r.get("attempt"), int) else 0)
    if not rows or any(not r.get("fid") for r in rows):
        return f"gate {gate} has no usable ledger history", []
    by_id: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_id.setdefault(str(r["fid"]), []).append(r)
    if why_noted := check_noted_safety_map(by_id, restricted, conds=conds):
        return f"gate {gate}: {why_noted}", []
    unresolved = {fid: h for fid, h in by_id.items() if h[-1].get("status", "open") not in _ACCEPT_RESOLVED}
    if not unresolved:
        return f"gate {gate} failed with zero open findings in its ledger", []
    out: list[dict[str, Any]] = []
    for fid, hist in unresolved.items():
        why, row = _accept_one(fid, hist, conds, restricted, allow_high=allow_high)
        if why:
            return f"gate {gate}: {why}", []
        out.append({**row, "gate": gate})
    return None, out


def _accept_one(
    fid: str, hist: list[dict[str, Any]], conds: dict[int, str], restricted: Any, *, allow_high: bool = False,
) -> tuple[str | None, dict[str, Any]]:
    """(why-not, finding row) for one unresolved finding id and its full history."""
    last = hist[-1]
    row = {"fid": fid, "file": last.get("file"), "line": last.get("line"), "summary": last.get("summary")}
    if last.get("status") == "unverifiable":
        return f"{fid} is unverifiable (outside the reviewed surface)", row
    # Every severity on record: the stored one AND the one the reviewer gave when it re-raised the id.
    sevs = [str(r.get(k) or "").strip().lower() for r in hist for k in ("severity", "reported_severity")
            if k == "severity" or r.get(k)]
    allowed = CROSS_FAMILY_DISSENT_SEVERITIES if allow_high else ACCEPT_SEVERITIES
    bad = [s for s in sevs if s not in allowed]
    if bad:
        label = "high/medium/low" if allow_high else "medium/low"
        return f"{fid} severity {bad[0] or 'missing'!r} in its ledger history (only {label} accepted)", row
    row["severity"] = "high" if "high" in sevs else ("medium" if "medium" in sevs else "low")
    joined = " ".join(_finding_text(r) for r in hist)
    if _has_redacted_credential(hist, joined):
        return f"{fid} names a security/secret/egress/auth subject (redacted credential)", row
    if _ACCEPT_SECURITY_RE.search(joined):
        return f"{fid} names a security/secret/egress/auth subject", row
    for r in hist:
        f = r.get("file")
        if not isinstance(f, str) or not f.strip() or f in restricted:
            return f"{fid} names a restricted or unreadable path ({f!r})", row
    # EVERY row, not only the latest: a finding once tied to a Rails 1-4 condition stays tied to it
    # after a re-tag to a harmless one.
    why_rule, last_num = _check_rule_refs(fid, hist, conds)
    if why_rule:
        return why_rule, row
    if last_num is not None:
        row["rule_condition"] = last_num
    return None, row
