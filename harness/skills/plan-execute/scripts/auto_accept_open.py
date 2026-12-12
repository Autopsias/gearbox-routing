"""Rail 5 default action under --auto (rn-02): accept a stalled review gate's small open findings.

WHY: 8 of 34 owner answers after PR #451 were the same card after a rework,
"accept with 2 small open findings, or one more rework with a method change?", and the owner
took the recommended pick all 8 times. Under --auto the runner now takes it: after the round-2
consolidation (the method-changing rework), a stagnation or rework-cap trip ACCEPTS the failing
LLM review gate when `auto_policy.accept_open_eligibility` says every open finding is MEDIUM or
LOW and none touches Rails 1-4. The gate gets status `accepted`; the remaining gates still run.
Everything else halts as before. Without --auto this module is never reached.
"""

from __future__ import annotations

from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import auto_policy as ap
from auto_rework_findings import _gate_review_opts
import llm_review_ledger as lrl
import run_state_io as rsi
import safe_json as sj
from verify_pass import gate_by_name
from verify_paths import GATE_FAILED

ACCEPT_KINDS = frozenset({"stagnation_halt", "rework_exhausted"})
_FOLLOWUP = Path(__file__).resolve().parents[3] / "scripts" / "followup.py"


def _gate_ledger(plan_dir: str | Path, session_id: str, name: str, gates: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The exact gate's full findings ledger, or None (not an LLM review gate, or no history)."""
    g = gate_by_name(gates, name)
    if g is None or g.get("kind") != "argv" or not any("llm_review_gate.py" in str(a) for a in g.get("argv") or []):
        return None
    level, reviewer, _floor, _rule = _gate_review_opts(name, g, "")
    if not level:
        return None
    key = f"{session_id}.{level}.{reviewer}"
    return (lrl.load(plan_dir, key) or None) if lrl.ledger_path(plan_dir, key).exists() else None


def ledger_attempt(plan_dir: str | Path, session_id: str, name: str, gates: list[dict[str, Any]] | None) -> int | None:
    """The newest attempt number in the gate's ledger (None: not an LLM review gate or no ledger).
    auto_rework stores it per failed run, so an accept can prove THIS run wrote the ledger."""
    recs = _gate_ledger(plan_dir, session_id, name, gates) if gates else None
    if not recs:
        return None
    n = lrl.last_attempt(recs)
    # The surface record is an attempt's LAST row: without it the reviewer died mid-append, so the
    # attempt may be missing findings (a HIGH among them) and must never count as a finished run.
    return n if any(r.get("kind") == "surface" and r.get("attempt") == n for r in recs) else None


def _ran_this_pass(state: dict[str, Any], name: str) -> bool:
    """True when the gate's latest failed run added a ledger attempt. A reviewer that crashed
    (exit 1, no ledger rows) leaves the older ledger in place, and that must never be accepted."""
    hist = [h.get("ledger_attempt") for h in (state.get("findings_by_gate") or {}).get(name) or [] if isinstance(h, dict)]
    if not hist or not isinstance(hist[-1], int):
        return False
    return all(not isinstance(x, int) or x < hist[-1] for x in hist[:-1])


def _gate_rule(recs: list[dict[str, Any]]) -> str | None:
    """The blocking rule this gate's attempts were reviewed under, read from its own surface
    records ('' = none), not the manifest: a gate argv may carry its own --blocking-rule.
    None when the attempts disagree, so a rule number cannot be read against one rule."""
    rules = {str(r.get("rule") or "").strip() for r in recs if r.get("kind") == "surface"}
    return (rules.pop() if rules else "") if len(rules) <= 1 else None


def _line(f: dict[str, Any]) -> str:
    rc = f" (rule condition {f['rule_condition']})" if f.get("rule_condition") else ""
    return f"{f['fid']} [{f['severity']}] {f.get('file')}:{f.get('line')} {f.get('summary')}{rc} — gate {f['gate']}"


def book_accept_followup(plan_dir: str | Path, lines: list[str]) -> str | None:
    """Book (or find) the ONE open keyed follow-up of this plan; its id, or None when booking failed."""
    pdir = Path(plan_dir).resolve()
    slug = pdir.name
    key = f"{slug}-{hashlib.sha256(str(pdir).encode()).hexdigest()[:8]}:accepted-open"   # same-named plans in two repos differ
    repo = pdir.parents[1] if pdir.parent.name == "_plans" else pdir
    check = (
        f"Read-only digest, NOT proof of a fix. Print every breaker_accept_open record of plan {slug}: "
        f"grep -l 'kind: \"breaker_accept_open\"' {pdir}/_decisions/*.md | xargs cat — list each finding "
        "(id, severity, file:line, text). Close with --needs-you \"A1 make a fix plan; A2 keep as debt\". "
        "First booking listed: " + "; ".join(lines)[:1500])
    try:
        out = subprocess.run(
            [sys.executable, str(_FOLLOWUP), "add", "--key", key,
             "--title", f"{slug}: findings accepted under --auto",
             "--due", (date.today() + timedelta(days=7)).isoformat(), "--check", check, "--repo", str(repo)],
            capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    words = out.stdout.split()
    return words[1].rstrip(":") if out.returncode == 0 and len(words) > 1 else None


def _ledger_file(plan_dir: str | Path, session_id: str, name: str, gates: list[dict[str, Any]]) -> Path:
    level, reviewer, _f, _r = _gate_review_opts(name, gate_by_name(gates, name), "")
    return lrl.ledger_path(plan_dir, f"{session_id}.{level}.{reviewer}")


def _relabel(plan_dir: str | Path, session_id: str, findings: list[dict[str, Any]], gates: list[dict[str, Any]],
             before: dict[str, dict[str, Any]]) -> None:
    """Append a `noted` / `policy: followup` record per accepted finding to its gate's ledger,
    built in memory and appended in ONE write per ledger. `before` holds each gate's latest rows."""
    for name in sorted(before):
        text = "".join(json.dumps({**before[name][f["fid"]], "status": "noted", "policy": "followup",
                                   "evidence": "accepted under --auto (breaker_accept_open); booked as a follow-up"}) + "\n"
                       for f in findings if f["gate"] == name)
        sj.close_torn_line(_ledger_file(plan_dir, session_id, name, gates))
        with open(_ledger_file(plan_dir, session_id, name, gates), "a", encoding="utf-8") as fh:  # single-writer: this session's verify step
            fh.write(text)


def _load_closeout(plan_dir: str | Path, session_id: str) -> tuple[Path, dict[str, Any] | None]:
    """The closeout path and its record, or None when it is missing or unparseable."""
    path = sj.resolve_inside(Path(plan_dir) / "_closeouts", f"{session_id}.json")
    try:
        return path, sj.load_dict(path.read_text())
    except OSError:
        return path, None


def _note_closeout(path: Path, rec: dict[str, Any], lines: list[str]) -> None:
    """List the accepted findings in the closeout notes: `_persisted_at` and `_closeout_digest`
    stay as written (same rule as verifier_park.set_closeout_checkpoint). Atomic replace, so a
    full disk never leaves torn JSON. Raises OSError on a failed write; the caller halts."""
    notes = rec.get("notes")
    rec["notes"] = {**(notes if isinstance(notes, dict) else {}), "auto_accepted_open": "Accepted under --auto (Rail 5), booked as a follow-up:\n"
                    + "\n".join(f"- {ln}" for ln in lines)}
    rsi._atomic_write(path, json.dumps(rec, indent=2, ensure_ascii=False))  # single-writer: this session's verify step


def try_accept_open(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gates: list[dict[str, Any]] | None, trip: str,
) -> tuple[dict[str, Any] | None, str]:
    """(accept info, '') when every failed gate of this pass is acceptable, else (None, why not)."""
    if not state.get("consolidation_done"):   # no method-changing rework yet: halt exactly as before
        return None, ""
    if not gates:
        return None, "no gate attribution"
    failed = [n for n in state.get("gates") or [] if state.get("gate_status", {}).get(n) == GATE_FAILED]
    if stale := [n for n in failed if not _ran_this_pass(state, n)]:
        return None, f"gate {stale[0]} wrote no complete ledger attempt in its latest run (reviewer crashed or not an LLM review gate)"
    ledgers = {n: _gate_ledger(plan_dir, session_id, n, gates) for n in failed}
    files = sorted({str(r.get("file")) for recs in ledgers.values() for r in recs or [] if r.get("kind") == "finding"})
    hits = ap.find_restricted_or_secret_paths(files, plan_dir) if files else []
    findings: list[dict[str, Any]] = []
    for n in failed:   # each gate's findings are judged by the rule ITS attempts ran under
        rule = _gate_rule(ledgers[n] or [])
        if rule is None:
            return None, f"gate {n}: its review attempts ran under different blocking rules"
        verdict = ap.accept_open_eligibility({n: ledgers[n]}, rule, None if hits is None else set(hits))
        if not verdict["eligible"]:
            return None, verdict["reason"]
        findings += verdict["findings"]
    lines = [_line(f) for f in findings]
    co_path, co_rec = _load_closeout(plan_dir, session_id)
    if co_rec is None:   # fail closed: an accept must list its open findings in the closeout notes
        return None, "the closeout is missing or unparseable, so its notes cannot list the accepted findings"
    original = co_path.read_text()
    decisions = Path(plan_dir) / "_decisions"
    prior = set(decisions.glob(f"{session_id}.auto-*.md"))
    before = {n: lrl.latest_by_id(ledgers[n] or []) for n in sorted({f["gate"] for f in findings})}
    fu, step = None, "the closeout notes"
    try:   # all or nothing: any failure below puts every write back (the keyed follow-up stays: the next accept reuses it)
        _note_closeout(co_path, co_rec, lines)
        step = "the keyed follow-up"
        fu = book_accept_followup(plan_dir, lines)
        if not fu:
            raise OSError("followup.py add failed")
        rail = ap.SafetyDecision(True, None, f"rail 5 default action after consolidation: {len(findings)} open medium/low finding(s), none touching Rails 1-4")
        step = "the accept decision record"
        dec = ap.record_auto_decision(
            plan_dir, session_id, "breaker_accept_open", "accept_open", ("accept_open", "halt"), rail,
            f"Breaker tripped ({trip}) after the round-2 consolidation. Accepted the open findings of "
            f"{', '.join(f'`{n}`' for n in failed)} and booked follow-up {fu}:\n" + "\n".join(f"- {ln}" for ln in lines))
        step = "the ledger relabel"   # the ledger writes come last, so little can fail after them
        _relabel(plan_dir, session_id, findings, gates, before)
        step = "the auto_accept_open event"
        rsi.log_event(plan_dir, "auto_accept_open", session_ids=[session_id], gates=failed, followup=fu,
                      findings=[f["fid"] for f in findings], trip=trip)
    except Exception as exc:  # noqa: BLE001 -- fail closed: whatever broke, the accept is undone and the run halts
        return None, _undo(plan_dir, session_id, gates, co_path, original, prior, before, f"{step} could not be written ({exc.__class__.__name__}); the accept was undone")
    acc = state.setdefault("accepted_open", {})
    for n in failed:
        acc[n] = {"decision_file": f"_decisions/{Path(dec).name}", "followup": fu, "findings": [ln for ln, f in zip(lines, findings) if f["gate"] == n]}
    return {"gates": failed, "followup": fu, "findings": lines, "decision_file": acc[failed[0]]["decision_file"]}, ""


def _undo(plan_dir: str | Path, session_id: str, gates: list[dict[str, Any]], co_path: Path, original: str,
          prior: set[Path], before: dict[str, dict[str, Any]], why: str) -> str:
    """Put back the closeout, remove this accept's decision file, and re-append the old latest row
    of every finding the relabel changed (append only: a cut could drop another writer's rows).
    Returns `why`, plus any part that could not be undone."""
    left = []
    try:
        if co_path.read_text() != original:   # an untouched closeout (its write failed first) needs no restore
            rsi._atomic_write(co_path, original)  # single-writer: this session's verify step, restoring its own write
    except OSError:
        left.append("the closeout note")
    for p in set(Path(plan_dir, "_decisions").glob(f"{session_id}.auto-*.md")) - prior:
        try:
            if 'kind: "breaker_accept_open"' in p.read_text():
                p.unlink()
        except OSError:
            left.append(p.name)
    for name, old in before.items():
        try:
            now = lrl.latest_by_id(_gate_ledger(plan_dir, session_id, name, gates) or [])
            back = [{**r, "accept_undone": True} for fid, r in old.items() if now.get(fid) != r]
            sj.close_torn_line(_ledger_file(plan_dir, session_id, name, gates))   # even when `back` is empty: a torn row must not swallow the next one
            if back:
                with open(_ledger_file(plan_dir, session_id, name, gates), "a", encoding="utf-8") as fh:  # single-writer: this session's verify step
                    fh.write("".join(json.dumps(r) + "\n" for r in back))
        except OSError:
            left.append(f"the {name} ledger")
    try:
        rsi.log_event(plan_dir, "auto_accept_open_undone", session_ids=[session_id], reason=why, not_undone=left)
    except OSError:
        pass
    return why + (f"; could not undo: {', '.join(left)}" if left else "")
