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
from typing import Any, TypeGuard

import adversarial_ledger as advl
import auto_policy as ap
import llm_review_ledger as lrl
import run_state_io as rsi
import safe_json as sj
from verify_pass import gate_by_name
from verify_paths import GATE_FAILED

ACCEPT_KINDS = frozenset({"stagnation_halt", "rework_exhausted"})
# A night run waited 6 h on a card that the owner's rule already answers.
OBVIOUS_PICK = (". BEFORE A CARD: run the other gates, then read autonomous-mode.md 'Do not ask when the pick is obvious': if its "
                 "three conditions hold, list these faults as follow-ups, close with mark-done --force and go on")
ARGV_DIGEST_KEY = "_argv_ledger_sha"
_FOLLOWUP = Path(__file__).resolve().parents[3] / "scripts" / "followup.py"


def _is_pos_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _norm_status(row: dict[str, Any]) -> str:
    return str(row.get("status", "open")).strip().lower()


def _valid_policy_row(row: dict[str, Any], prev_by_fid: dict[str, dict[str, Any]]) -> bool:
    fid = row.get("fid")
    if not isinstance(fid, str) or fid not in prev_by_fid:
        return False
    orig = prev_by_fid[fid]
    if any(row.get(k) != orig.get(k) for k in advl._IMMUTABLE_POLICY_KEYS):
        return False
    is_relabel = row.get("policy") == "followup" and _norm_status(row) == "noted" and _norm_status(orig) == "open"
    is_undo = row.get("accept_undone") is True and row.get("status") == orig.get("status")
    return is_relabel or is_undo


def _verify_surface_rows(surface: dict[str, Any], att_rows: list[dict[str, Any]]) -> bool:
    if "finding_count" in surface:
        cnt = surface["finding_count"]
        if not isinstance(cnt, int) or isinstance(cnt, bool) or len(att_rows) != cnt:
            return False
    if "rows_sha256" in surface:
        exp = surface["rows_sha256"]
        if not isinstance(exp, str) or not exp or advl._canonical_rows_sha256(att_rows) != exp:
            return False
    return True


def _check_ledger_segment(
    seg: list[dict[str, Any]], prev_att: int, att: int,
    prev_by_fid: dict[str, dict[str, Any]], surface: dict[str, Any],
) -> dict[str, dict[str, Any]] | None:
    att_rows: list[dict[str, Any]] = []
    in_att = False
    for r in seg:
        r_att = r.get("attempt")
        if not in_att and prev_att > 0 and r_att == prev_att and _valid_policy_row(r, prev_by_fid):
            continue
        if r_att != att:
            return None
        in_att = True
        att_rows.append(r)
    fids = [r.get("fid") for r in att_rows]
    if any(not isinstance(f, str) or not f for f in fids) or len(set(fids)) != len(fids):
        return None
    if not _verify_surface_rows(surface, att_rows):
        return None
    return {str(r["fid"]): r for r in att_rows}


def _extract_core_records(recs: list[dict[str, Any]], allow_meta: bool) -> tuple[list[dict[str, Any]], set[int]] | None:
    core: list[dict[str, Any]] = []
    size_atts: set[int] = set()
    for r in recs:
        kind = r.get("kind")
        if kind == "reviewer" and allow_meta:
            if "attempt" in r:
                return None
            continue
        if kind == "size_accepted" and allow_meta:
            if not _is_pos_int(r.get("attempt")):
                return None
            size_atts.add(r["attempt"])
            continue
        if kind not in ("finding", "surface") or not _is_pos_int(r.get("attempt")):
            return None
        core.append(r)
    return core, size_atts


def _ledger_attempts_intact(recs: list[dict[str, Any]], *, allow_meta: bool = True) -> bool:
    """Validate record kinds, monotonic surface attempts, unique fids, policy-only tails, and surface row digests."""
    extracted = _extract_core_records(recs, allow_meta)
    if extracted is None:
        return False
    core, size_atts = extracted
    surf_indices = [i for i, r in enumerate(core) if r.get("kind") == "surface"]
    if not surf_indices:
        return False
    seg_start, prev_att, prev_by_fid = 0, 0, {}
    surface_atts: set[int] = set()
    for s_idx in surf_indices:
        surf = core[s_idx]
        att = surf["attempt"]
        if att <= prev_att:
            return False
        checked = _check_ledger_segment(core[seg_start:s_idx], prev_att, att, prev_by_fid, surf)
        if checked is None:
            return False
        prev_att, prev_by_fid, seg_start = att, checked, s_idx + 1
        surface_atts.add(att)
    if not size_atts.issubset(surface_atts):
        return False
    return all(r["attempt"] == prev_att and _valid_policy_row(r, prev_by_fid) for r in core[seg_start:])


def _gate_ledger(plan_dir: str | Path, session_id: str, name: str, gates: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The exact gate's full findings ledger, or None (not a supported review gate, missing, or damaged)."""
    g_spec = gate_by_name(gates, name)
    key = advl.resolve_ledger_key(session_id, name, g_spec)
    if not key:
        return None
    path = lrl.ledger_path(plan_dir, key)
    if not path.exists():
        return None
    recs, _raw = advl._read_strict_records(path)
    if not recs or not _ledger_attempts_intact(recs, allow_meta=not advl.is_adversarial_skill_gate(name, g_spec)):
        return None
    return recs


def _new_argv_attempt(
    state: dict[str, Any], gate: str, recs: list[dict[str, Any]], raw: bytes,
) -> bool:
    """Check the exact previous bytes, including any reviewer stamps or policy rows."""
    if recs[-1].get("kind") != "surface" or not raw.endswith(b"\n"):
        return False
    current = recs[-1]["attempt"]
    first = len(recs) - 1
    # A reviewer stamp deliberately has no attempt number. The first run may
    # start with a numbered size approval before its reviewer stamp.
    while first and (recs[first - 1].get("attempt") == current or recs[first - 1]["kind"] == "reviewer"):
        first -= 1
    saved = state.get(ARGV_DIGEST_KEY, {})
    sizes = state.get("_argv_ledger_bytes", {})
    if not isinstance(saved, dict) or not isinstance(sizes, dict):
        return False
    if not first:
        return current == 1 and gate not in saved and gate not in sizes
    if recs[first - 1].get("attempt") != current - 1 or gate not in saved:
        return False
    # Older states stored only the digest. Derive their boundary at the prior row.
    lines = [ln for ln in raw.split(b"\n") if ln.strip()]
    if len(lines) != raw.count(b"\n"):
        return False
    offset = sum(len(ln) + 1 for ln in lines[:first])
    return sizes.get(gate, offset) == offset and hashlib.sha256(raw[:offset]).hexdigest() == saved[gate]


def _save_argv_digest(state: dict[str, Any], gate: str, raw: bytes) -> str:
    digest = hashlib.sha256(raw).hexdigest()
    state.setdefault(ARGV_DIGEST_KEY, {})[gate] = digest
    state.setdefault("_argv_ledger_bytes", {})[gate] = len(raw)
    return digest


def record_argv_ledger_digest(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gate: str, gates: list[dict[str, Any]] | None,
) -> None:
    """Refresh the saved prefix after a passing gate run."""
    record_argv_ledger_binding(plan_dir, session_id, state, gate, gates)


def record_argv_ledger_binding(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gate: str, gates: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Bind the gate to the same snapshot used to validate the append."""
    spec = gate_by_name(gates, gate) if gates else None
    if not spec or advl.is_adversarial_skill_gate(gate, spec):
        return {}
    path = advl.resolve_ledger_path(plan_dir, session_id, gate, spec)
    if path is None:
        return {}
    recs, raw = advl._read_strict_records(path)
    if not raw or not recs or not _ledger_attempts_intact(recs) or not _new_argv_attempt(state, gate, recs, raw):
        return {}
    return {"ledger_attempt": recs[-1]["attempt"], "ledger_sha256": _save_argv_digest(state, gate, raw)}


def _policy_prefix_ok(state: dict[str, Any], gate: str, recs: list[dict[str, Any]], raw: bytes) -> bool:
    """Only policy rows can follow the exact digest we trusted before this write."""
    digest = (sj.get_dict(state, ARGV_DIGEST_KEY) or {}).get(gate)
    size = (sj.get_dict(state, "_argv_ledger_bytes") or {}).get(gate)
    if not digest or not raw.endswith(b"\n") or len(recs) != raw.count(b"\n"):
        return False
    boundary = len(raw)
    for row in reversed(recs):
        if size in (None, boundary) and hashlib.sha256(raw[:boundary]).hexdigest() == digest:
            return True
        if row["kind"] != "finding" or not (row.get("policy") == "followup" or row.get("accept_undone") is True):
            return False
        boundary = raw.rfind(b"\n", 0, boundary - 1) + 1
    return False


def record_argv_policy_digests(
    state: dict[str, Any], gate_names: list[str], lpaths: dict[str, Path | None],
) -> bool:
    """Refresh the saved prefix after a trusted policy relabel or undo."""
    for name in gate_names:
        path = lpaths.get(name)
        if path is not None and not path.name.endswith(".adversarial.skill.findings.ndjson"):
            recs, raw = advl._read_strict_records(path)
            if not raw or not recs or not _ledger_attempts_intact(recs) or not _policy_prefix_ok(state, name, recs, raw):
                return False
            _save_argv_digest(state, name, raw)
    return True


def _ran_this_pass(
    state: dict[str, Any], name: str, gates: list[dict[str, Any]] | None = None,
    recs: list[dict[str, Any]] | None = None, *, ledger_path: Path | None = None,
) -> bool:
    """True when the gate's latest failed run added a complete ledger attempt. A reviewer that crashed
    (exit 1, no ledger rows) leaves the older ledger in place, and that must never be accepted."""
    entries = [h for h in (state.get("findings_by_gate") or {}).get(name) or [] if isinstance(h, dict)]
    hist = [h.get("ledger_attempt") for h in entries]
    if not hist or not isinstance(hist[-1], int) or isinstance(hist[-1], bool):
        return False
    if not all(not isinstance(x, int) or isinstance(x, bool) or x < hist[-1] for x in hist[:-1]):
        return False
    if gates and advl.is_adversarial_skill_gate(name, gate_by_name(gates, name)):
        return advl.surface_matches_binding(
            recs, hist[-1], entries[-1].get("result_sha256"),
            ledger_path=ledger_path, ledger_sha256=entries[-1].get("ledger_sha256"),
        )
    if not recs:
        return False
    if ledger_path is not None:
        digests = sj.get_dict(state, ARGV_DIGEST_KEY) or {}
        exp_sha = entries[-1].get("ledger_sha256") if "ledger_sha256" in entries[-1] else digests.get(name)
        if not isinstance(exp_sha, str) or not exp_sha or advl._file_sha256(ledger_path) != exp_sha:
            return False
    return (
        lrl.last_attempt(recs) == hist[-1]
        and any(r.get("kind") == "surface" and r.get("attempt") == hist[-1] for r in recs)
    )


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
             "--due", (date.today() + timedelta(days=7)).isoformat(), "--check", check, "--repo", str(repo),
             "--waits-for", "the rest of the plan: later sessions can add findings to this list"],
            capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    words = out.stdout.split()
    return words[1].rstrip(":") if out.returncode == 0 and len(words) > 1 else None


def _ledger_file(plan_dir: str | Path, session_id: str, name: str, gates: list[dict[str, Any]]) -> Path:
    path = advl.resolve_ledger_path(plan_dir, session_id, name, gate_by_name(gates, name))
    if path is None:
        raise OSError(f"no ledger path for gate {name}")
    return path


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


def _sibling_claude_passed(state: dict[str, Any], gate_name: str) -> bool:
    """True when `gate_name` is a cross-family-review gate and a sibling llm-review gate passed."""
    bare = gate_name.removeprefix("gate:")
    if state.get("delta_closeout_done") or not bare.startswith("cross-family-review-"):
        return False
    gstatus = state.get("gate_status") or {}
    return any(
        k.removeprefix("gate:").startswith("llm-review-") and v == "passed"
        for k, v in gstatus.items()
    )


def try_accept_open(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gates: list[dict[str, Any]] | None, trip: str,
) -> tuple[dict[str, Any] | None, str]:
    """(accept info, '') when every failed gate of this pass is acceptable, else (None, why not)."""
    if not state.get("consolidation_done"):   # no method-changing rework yet: halt exactly as before
        return None, ""
    if not gates:
        return None, "no gate attribution"
    failed = [n for n in state.get("gates") or [] if state.get("gate_status", {}).get(n) == GATE_FAILED]
    ledgers = {n: _gate_ledger(plan_dir, session_id, n, gates) for n in failed}
    lpaths = {n: advl.resolve_ledger_path(plan_dir, session_id, n, gate_by_name(gates, n)) for n in failed}
    if stale := [n for n in failed if not _ran_this_pass(state, n, gates, ledgers[n], ledger_path=lpaths[n])]:
        return None, f"gate {stale[0]} wrote no complete ledger attempt in its latest run (reviewer crashed or not an LLM review gate)"
    files = sorted({str(r.get("file")) for recs in ledgers.values() for r in recs or [] if r.get("kind") == "finding"})
    from auto_triage import _session_tree  # noqa: PLC0415 — lazy to avoid circular import
    hits = ap.find_restricted_or_secret_paths(files, plan_dir, tree=_session_tree(plan_dir, session_id)) if files else []
    findings: list[dict[str, Any]] = []
    for n in failed:   # each gate's findings are judged by the rule ITS attempts ran under
        rule = _gate_rule(ledgers[n] or [])
        if rule is None:
            return None, f"gate {n}: its review attempts ran under different blocking rules"
        high_ok = {n} if _sibling_claude_passed(state, n) else frozenset()
        verdict = ap.accept_open_eligibility(
            {n: ledgers[n]}, rule, None if hits is None else set(hits), allow_high_gates=high_ok,
        )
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
        advl.record_policy_ledger_digest(state, failed, lpaths)
        if not record_argv_policy_digests(state, failed, lpaths):
            raise OSError("the review ledger changed during policy relabel")
        step = "the auto_accept_open event"
        rsi.log_event(plan_dir, "auto_accept_open", session_ids=[session_id], gates=failed, followup=fu,
                      findings=[f["fid"] for f in findings], trip=trip)
    except Exception as exc:  # noqa: BLE001 -- fail closed: whatever broke, the accept is undone and the run halts
        why = _undo(plan_dir, session_id, gates, co_path, original, prior, before, f"{step} could not be written ({exc.__class__.__name__}); the accept was undone")
        advl.record_policy_ledger_digest(state, list(before), lpaths)
        record_argv_policy_digests(state, list(before), lpaths)
        return None, why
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
