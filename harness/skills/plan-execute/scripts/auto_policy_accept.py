"""Per-finding rules of `auto_policy.accept_open_eligibility` (rn-02), split out for size.

Pure: no I/O. A finding is acceptable under --auto only when its whole ledger history is
MEDIUM or LOW, it names no security/secret/egress/auth subject or restricted path, and any
blocking-rule condition any of its rows cites names no Rails 1-4 subject.
"""

from __future__ import annotations

import re
from typing import Any

ACCEPT_SEVERITIES = frozenset({"medium", "low"})  # owner pick C1, 2026-12-09: HIGH and above never
_ACCEPT_RESOLVED = frozenset({"fixed", "noted", "accepted", "retired"})
# shortcut: a keyword check cannot catch every wording (see auto-safety-contract.md); the
# reviewer's own MEDIUM/LOW rating is the other half of the guard. Do not grow it per one-off.
_SECURITY_WORDS = r"secur\w*|secrets?|egress|auth\w*|credentials?|passwords?|tokens?|api[ _-]?keys?|private[ _-]?keys?"
_ACCEPT_SECURITY_RE = re.compile(rf"\b({_SECURITY_WORDS})\b", re.I)
# A blocking-rule condition naming a Rails 1-4 subject keeps its findings from auto-accept.
_RAIL_RULE_RE = re.compile(
    rf"\b({_SECURITY_WORDS}|waiv\w*|irreversibl\w*|external\w*|deploy\w*"
    r"|releas\w*|checkpoints?|scope\w*|removed?|cuts?)\b", re.I)
_RULE_COND_RE = re.compile(r"(?:^|\s)(\d+)\.\s+")


def _rule_conditions(rule_text: Any) -> dict[int, str]:
    parts = _RULE_COND_RE.split(rule_text if isinstance(rule_text, str) else "")
    return {int(parts[i]): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}


def _finding_text(rec: dict[str, Any]) -> str:
    tags = rec.get("tags")
    tag_text = " ".join(map(str, tags)) if isinstance(tags, (list, tuple)) else str(tags or "")
    return " ".join(str(rec.get(k) or "") for k in ("file", "summary", "evidence", "category")) + " " + tag_text


def _accept_one(fid: str, hist: list[dict[str, Any]], conds: dict[int, str], restricted: Any) -> tuple[str | None, dict[str, Any]]:
    """(why-not, finding row) for one unresolved finding id and its full history."""
    last = hist[-1]
    row = {"fid": fid, "file": last.get("file"), "line": last.get("line"), "summary": last.get("summary")}
    if last.get("status") == "unverifiable":
        return f"{fid} is unverifiable (outside the reviewed surface)", row
    # Every severity on record: the stored one AND the one the reviewer gave when it re-raised the id.
    sevs = [str(r.get(k) or "").strip().lower() for r in hist for k in ("severity", "reported_severity")
            if k == "severity" or r.get(k)]
    bad = [s for s in sevs if s not in ACCEPT_SEVERITIES]
    if bad:
        return f"{fid} severity {bad[0] or 'missing'!r} in its ledger history (only medium/low accepted)", row
    row["severity"] = "medium" if "medium" in sevs else "low"   # the highest the ledger ever gave it
    if _ACCEPT_SECURITY_RE.search(" ".join(_finding_text(r) for r in hist)):
        return f"{fid} names a security/secret/egress/auth subject", row
    f = last.get("file")
    if not isinstance(f, str) or not f.strip() or f in restricted:
        return f"{fid} names a restricted or unreadable path ({f!r})", row
    # EVERY row, not only the latest: a finding once tied to a Rails 1-4 condition stays tied to it
    # after a re-tag to a harmless one.
    for r in hist:
        if "rule" not in r or str(r["rule"] or "").strip().lower() == "none":
            continue
        try:
            num = int(str(r["rule"]).strip())
        except ValueError:
            return f"{fid} carries an unreadable rule number {r['rule']!r}", row
        cond = conds.get(num)
        if not cond:
            return f"{fid} cites rule condition {num}, which the blocking rule does not state", row
        if _RAIL_RULE_RE.search(cond):
            return f"{fid} cites rule condition {num}, which names a Rails 1-4 subject", row
        row["rule_condition"] = num
    return None, row
