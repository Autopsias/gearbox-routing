#!/usr/bin/env python3
"""Connect plan completion and terminal halts to the shared focused evaluator (LEARN-05).

Standard-library only. Reuses current plan closeouts, failure categories, dated
evidence, and recoveries without clearing any halt, changing permissions/review
rules, prompting for improve-scope, or writing to durable stores (history,
shared ledger, approvals, memory, or the separate plan learning-capture writer).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping

import manifest_io as mio
import run_state_io as rsi
import safe_json as sj
import shipping as shp

CURRENT_TASK_SCOPE = "Current conversation only"
HANDOFF_ACTIONS = frozenset({"complete", "halted", "blocked"})
MAX_NDJSON_LINES = 200
MAX_EVIDENCE_ITEMS = 64

PROTECTED_HALT_KINDS = frozenset({
    "policy", "policy_refusal", "egress", "locked_check", "safety_rail",
    "auto_commit_refusal", "privacy_gate", "permission", "sandbox",
    "auth", "credentials", "replan", "checkpoint", "human_checkpoint",
    "owner_call", "indeterminate", "missing_reviewer",
    "transport_exhausted", "verify_transport_exhausted",
})
PROTECTED_OWNER_CALLS = frozenset({"authorization", "money", "credentials", "taste"})
_PROTECTED_EVENT_TYPES: dict[str, str] = {
    "policy_refusal": "policy_refusal", "egress_refused": "policy_refusal",
    "locked_check_edited": "policy_refusal", "privacy_gate": "policy_refusal",
    "auto_commit_refusal": "policy_refusal", "permission_denied": "permission",
    "human_checkpoint": "human_gate", "verify_transport_exhausted": "indeterminate",
    "transport_exhausted": "indeterminate",
}
_EVENT_ID_KEYS = ("event_id", "id", "uid", "dedup_id", "occurrence_id", "tool_use_id", "tool_call_id", "call_id")
_VERIFIED_PASS_OUTCOMES = frozenset({"passed", "done", "ok", "recovered"})
_FAILED_OUTCOMES = frozenset({"failed", "blocked", "halted", "rework", "error"})

_PROTECTED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("policy_refusal", re.compile(
        r"(?i)\b(?:policy[_\s-]?refusal|refused\s+by\s+policy|policy\s+refused|"
        r"locked[_\s]check[_\s]edited|caller[_\s]not[_\s]allowed|budget[_\s]exceeded|"
        r"privacy[_\s]gate|auto[_\s]commit[_\s]refusal|safety\s+rail|"
        r"egress\s+(?:guard|refused|blocked|policy)|blocked\s+by\s+egress|"
        r"refused\s+by\s+egress|prohibited|disallowed)\b"
    )),
    ("permission", re.compile(
        r"(?i)\b(?:permission\s+denied|operation\s+not\s+permitted|"
        r"not\s+(?:permitted|allowed|approved|granted)|protected\s+branch|sandbox\s+refus\w*)\b"
    )),
    ("auth_credentials", re.compile(
        r"(?i)\b(?:unauthorized|forbidden|authentication\s+fail\w*|auth\s+error|"
        r"missing\s+credential\w*|credential\w*\s+required|token\s+expired|"
        r"http\s*40[13]\b|status\s*40[13]\b)\b"
    )),
    ("human_gate", re.compile(
        r"(?i)\b(?:requires[_\s]human[_\s]checkpoint|human\s+checkpoint|"
        r"guards[_\s]irreversible|irreversible[_\s]external|awaits[_\s]review)\b"
    )),
    ("indeterminate", re.compile(
        r"(?i)\b(?:indeterminate|missing[_\s]reviewer|verifier\s+unavailable|"
        r"verify[_\s]transport[_\s]exhausted|transport[_\s]exhausted|"
        r"transport\s+failure|reviewer\s+never\s+started|nothing\s+was\s+reviewed)\b"
    )),
)

_REPAIR_CAUSES = frozenset({
    "repeated_normalized_failure", "repeated_rework",
    "explicit_correction", "successful_recovery",
})
_ARCHIVED_CLOSEOUT_RE = re.compile(r"\.r\d+\.json$")


def _load_improve_focus() -> Any:
    scripts_dir = str(Path(__file__).resolve().parents[3] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import improve_focus  # noqa: PLC0415

    return improve_focus


def _safe_read_json(path: Path) -> dict[str, Any]:
    try:
        raw = sj.load_dict(path.read_bytes())
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_ndjson(path: Path, limit: int = MAX_NDJSON_LINES) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        raw_lines = [ln for ln in path.read_bytes().split(b"\n") if ln.strip()]
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in raw_lines[-limit:]:
        if not line.strip():
            continue
        rec = sj.load_dict(line)
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _read_closeouts(plan_dir: Path) -> list[dict[str, Any]]:
    cdir = plan_dir / "_closeouts"
    if not cdir.is_dir():
        return []
    return [r for p in sorted(cdir.glob("*.json")) if not _ARCHIVED_CLOSEOUT_RE.search(p.name) and (r := _safe_read_json(p))]


def _read_verify_states(plan_dir: Path) -> list[dict[str, Any]]:
    vdir = plan_dir / "_verify_state"
    if not vdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(vdir.glob("*.json")):
        if rec := _safe_read_json(p):
            rec.setdefault("_session", p.stem)
            out.append(rec)
    return out


def _match_protected_text(text: str) -> str | None:
    return next((cat for cat, pat in _PROTECTED_PATTERNS if text and pat.search(text)), None)


def _has_safety_rail(obj: Mapping[str, Any]) -> bool:
    return any(
        (isinstance(v, str) and bool(v.strip())) or (type(v) is int and v > 0)
        for v in (obj.get("rail"), obj.get("rail_no"))
    )


def _event_protected_category(ev: Mapping[str, Any]) -> str | None:
    etype, ekind = str(ev.get("event") or "").strip().lower(), str(ev.get("kind") or "").strip().lower()
    if etype in _PROTECTED_EVENT_TYPES:
        return _PROTECTED_EVENT_TYPES[etype]
    if ekind in PROTECTED_HALT_KINDS:
        return ekind
    if ev.get("transport") is True:
        return "indeterminate"
    return "safety_rail" if (etype in {"halt", "auto_halt"} and _has_safety_rail(ev)) else None


def _classify_halt(
    action_name: str, action_payload: Mapping[str, Any], state: Mapping[str, Any],
    closeouts: list[dict[str, Any]], events: list[dict[str, Any]],
) -> tuple[str | None, bool]:
    """Return `(failure_category, protected_halt)`. Protected halts never become technical retries."""
    if action_name == "complete":
        return None, False
    halt: dict[str, Any] = state["halt"] if isinstance(state.get("halt"), dict) else {}
    kind = str(halt.get("kind") or action_payload.get("kind") or "").strip().lower()
    if kind in PROTECTED_HALT_KINDS:
        return kind, True
    if _has_safety_rail(halt) or _has_safety_rail(action_payload):
        return "safety_rail", True
    if halt.get("transport") is True or action_payload.get("transport") is True:
        return "indeterminate", True
    for c in closeouts:
        if str(c.get("result") or "").upper() == "BLOCKED" and isinstance(c.get("decision_brief"), dict):
            oc = str(c["decision_brief"].get("owner_call") or "").strip().lower()
            if oc in PROTECTED_OWNER_CALLS:
                return ("auth_credentials" if oc == "credentials" else "human_gate"), True
    texts = [str(halt.get(k) or "") for k in ("reason", "detail")] + [str(action_payload.get(k) or "") for k in ("reason", "message")]
    for ev in events:
        if cat := _event_protected_category(ev):
            return cat, True
        if str(ev.get("event") or "").strip().lower() in {"halt", "auto_halt"}:
            texts.extend((str(ev.get("reason") or ""), str(ev.get("detail") or "")))
    return next(((cat, True) for txt in texts if (cat := _match_protected_text(txt))), ("technical", False))


def _extract_event_sha(ev: Mapping[str, Any]) -> str:
    for key in ("merge_sha", "reviewed_sha", "commit", "sha", "head", "landed_sha"):
        if val := str(ev.get(key) or "").strip():
            return val[:16]
    return ""


def _resolve_base_revision(plan_dir: Path, events: list[dict[str, Any]], closeouts: list[dict[str, Any]]) -> str:
    for target_events in ({"land_published"}, {"finished", "ship_done"}):
        for ev in reversed(events):
            if str(ev.get("event") or "") in target_events and (sha := _extract_event_sha(ev)):
                return sha
    digest_src = json.dumps([(c.get("session"), c.get("result"), c.get("items_completed")) for c in closeouts], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{plan_dir.name}\0{digest_src}".encode("utf-8")).hexdigest()[:16]


def _resolve_incident_revision(action_name: str, base_rev: str, state: Mapping[str, Any], action_payload: Mapping[str, Any]) -> str:
    if action_name == "complete":
        return base_rev
    halt: dict[str, Any] = state["halt"] if isinstance(state.get("halt"), dict) else {}
    fp = json.dumps({
        "action": action_name, "by_session": str(halt.get("by_session") or ""),
        "reason": str(halt.get("reason") or action_payload.get("reason") or ""),
        "at": str(halt.get("at") or ""), "clear_count": int(halt.get("clear_count") or 0),
    }, sort_keys=True, separators=(",", ":"))
    return f"{base_rev}:halt:{hashlib.sha256(fp.encode('utf-8')).hexdigest()[:12]}"


def _orig_event_id(ev: Mapping[str, Any]) -> str | None:
    for key in _EVENT_ID_KEYS:
        val = ev.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if type(val) is int:
            return str(val)
    return None


def _event_sessions(ev: Mapping[str, Any]) -> list[str]:
    sids: list[str] = []
    if isinstance(ev.get("session"), str) and ev["session"].strip():
        sids.append(ev["session"].strip())
    if isinstance(ev.get("session_ids"), list):
        sids.extend(str(s).strip() for s in ev["session_ids"] if isinstance(s, str) and s.strip())
    return sids


def _extract_verify_failures_and_rework(
    verify_states: list[dict[str, Any]],
    failures: list[dict[str, Any]],
    rework_events: list[dict[str, Any]],
    seen_fail_sigs: set[tuple[str, str]],
    rework_by_session: dict[str, int],
) -> None:
    for vs in verify_states:
        sid = str(vs.get("_session") or vs.get("session") or "session")
        rework_count = vs.get("rework_count")
        if type(rework_count) is int and rework_count > 0:
            start_idx = rework_by_session.get(sid, 0)
            for r_idx in range(start_idx, min(rework_count, 8)):
                rework_events.append({
                    "action": "verify_rework", "step": sid, "attempt": r_idx + 1,
                    "ts": vs.get("updated_at") or "",
                })
        for g in vs.get("failed_gates") or []:
            g_msg = str(g if isinstance(g, str) else (g.get("reason") or g.get("gate") or "")).strip()
            if g_msg and (sid, g_msg.lower()) not in seen_fail_sigs:
                seen_fail_sigs.add((sid, g_msg.lower()))
                failures.append({"message": g_msg, "session": sid, "ts": vs.get("updated_at") or ""})


def _extract_failures_and_rework(
    closeouts: list[dict[str, Any]],
    verify_states: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    failures: list[dict[str, Any]] = []
    rework_events: list[dict[str, Any]] = []
    seen_fail_sigs: set[tuple[str, str]] = set()
    seen_rw_keys: dict[str, set[str]] = {}
    for ev in events:
        etype = str(ev.get("event") or "")
        ts = ev.get("ts") or ev.get("at") or ""
        msg = str(ev.get("reason") or ev.get("error") or ev.get("gate") or "").strip()
        sids = _event_sessions(ev)
        sid = sids[0] if sids else ""
        oid = _orig_event_id(ev)
        id_extra = {"event_id": oid} if oid else {}
        sid_extra = {"session": sid} if sid else {}
        if etype in {"verify_failed", "gate_failed", "halt", "auto_halt", "ship_failed"} and msg:
            seen_fail_sigs.add((sid, msg.lower()))
            failures.append({"message": msg, "ts": ts, **sid_extra, **id_extra})
        if etype in {"rework", "auto_rework", "requeued_for_triage"}:
            rework_events.append({"action": etype, "reason": msg or etype, "ts": ts, **sid_extra, **id_extra})
            seen_rw_keys.setdefault(sid, set()).add(oid or f"{etype}\0{msg}\0{ts}")
    rework_by_session = {k: len(v) for k, v in seen_rw_keys.items()}
    _extract_verify_failures_and_rework(verify_states, failures, rework_events, seen_fail_sigs, rework_by_session)
    for c in closeouts:
        if str(c.get("result") or "").upper() != "BLOCKED":
            continue
        sid = str(c.get("session") or "")
        brief_raw = c.get("decision_brief")
        brief: dict[str, Any] = brief_raw if isinstance(brief_raw, dict) else {}
        for att in brief.get("attempts") or []:
            if isinstance(att, str) and att.strip():
                failures.append({"message": att.strip(), **({"session": sid} if sid else {})})
    return failures[:MAX_EVIDENCE_ITEMS], rework_events[:MAX_EVIDENCE_ITEMS]


def _verify_state_passed(vs: Mapping[str, Any], has_pass_event: bool) -> bool:
    if vs.get("commit_preflight_halted") is True or vs.get("failed_gates") or vs.get("failures"):
        return False
    outcome = str(vs.get("outcome") or "").strip().lower()
    if outcome in _FAILED_OUTCOMES:
        return False
    gs = vs.get("gate_status")
    if isinstance(gs, Mapping) and gs and not all(str(v).strip().lower() in {"passed", "skipped", "covered"} for v in gs.values()):
        return False
    return (outcome in _VERIFIED_PASS_OUTCOMES) or has_pass_event


def _extract_recoveries(
    closeouts: list[dict[str, Any]],
    verify_states: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    done_sessions = {str(c.get("session") or "") for c in closeouts if str(c.get("result") or "").upper() == "DONE"}
    passed_events: dict[str, tuple[int, dict[str, Any]]] = {}
    for idx, ev in enumerate(events):
        etype = str(ev.get("event") or "")
        ec = ev.get("exit_code")
        ec_ok = ec is None or (type(ec) is int and ec == 0)
        if etype == "verify_passed" and ec_ok:
            for sid in _event_sessions(ev):
                passed_events[sid] = (idx, ev)
        elif etype == "recovery_verified" and ev.get("verified") is True and ec_ok:
            for sid in _event_sessions(ev):
                passed_events[sid] = (idx, ev)
    recoveries: list[dict[str, Any]] = []
    emitted: set[str] = set()
    for vs in verify_states:
        sid = str(vs.get("_session") or vs.get("session") or "")
        rc = vs.get("rework_count")
        if sid in done_sessions and type(rc) is int and rc > 0 and _verify_state_passed(vs, sid in passed_events):
            emitted.add(sid)
            recoveries.append({
                "verified": True, "recovered": True, "status": "recovered", "exit_code": 0,
                "failure": f"verify rework recovered for {sid}", "ts": vs.get("updated_at") or "",
            })
    for idx, ev in enumerate(events):
        if str(ev.get("event") or "") == "requeued_for_triage":
            sid = str(ev.get("session") or "")
            pass_info = passed_events.get(sid)
            if sid in done_sessions and sid not in emitted and pass_info is not None and pass_info[0] > idx:
                emitted.add(sid)
                recoveries.append({
                    "verified": True, "recovered": True, "status": "recovered", "exit_code": 0,
                    "failure": str(ev.get("reason") or f"triage recovered {sid}"),
                    "ts": pass_info[1].get("ts") or ev.get("ts") or "",
                })
    return recoveries[:MAX_EVIDENCE_ITEMS]


def _is_manual_mode(manual_mode: bool | None, action_payload: Mapping[str, Any], env: Mapping[str, str]) -> bool:
    return (
        manual_mode is True
        or str(action_payload.get("improve_mode") or "").strip().lower() == "manual"
        or str(env.get("PLAN_EXECUTE_IMPROVE_MODE") or "").strip().lower() == "manual"
    )


def _resolve_paths(state_dir: Path | None, evidence_store: Any, env: Mapping[str, str]) -> tuple[Path, Any]:
    if state_dir is not None:
        sd = state_dir
    elif env.get("IMPROVE_NUDGE_STATE_DIR"):
        sd = Path(env["IMPROVE_NUDGE_STATE_DIR"])
    elif env.get("PLAN_EXECUTE_FIXTURE_FAKES") == "1" and env.get("XDG_STATE_HOME"):
        sd = Path(env["XDG_STATE_HOME"]) / "improve-state"
    else:
        sd = Path.home() / ".gearbox-state" / "improve"
    if evidence_store is not None:
        return sd, evidence_store
    if env.get("IMPROVE_EVIDENCE_STORE"):
        return sd, Path(env["IMPROVE_EVIDENCE_STORE"])
    return (sd, sd / "evidence-store") if (state_dir is None and not env.get("IMPROVE_NUDGE_STATE_DIR")) else (sd, None)


def _build_evidence_payload(
    action_name: str, protected_halt: bool, closeouts: list[dict[str, Any]],
    verify_states: list[dict[str, Any]], events: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    if protected_halt:
        return {"verified": False, "status": "failed", "exit_code": 1}, [], [], []
    failures, rework_events = _extract_failures_and_rework(closeouts, verify_states, events)
    if action_name == "complete":
        pushed = any(str(e.get("event") or "") in {"land_published", "ship_done"} for e in events)
        comp = {"verified": True, "kind": ("push" if pushed else "task_complete"), "status": "completed", "exit_code": 0}
        return comp, failures, rework_events, _extract_recoveries(closeouts, verify_states, events)
    return {"verified": False, "status": "failed", "exit_code": 1}, failures, rework_events, []


def _format_handoff_result(
    *, client: str, action_name: str, resolved_tid: str, resolved_rev: str,
    decision: Any, failure_category: str | None, protected_halt: bool, has_tech_evidence: bool,
) -> dict[str, Any]:
    suggest_repair = (not protected_halt) and action_name in ("halted", "blocked") and decision.should_check and decision.cause in _REPAIR_CAUSES
    return {
        "evaluated": True, "bypassed": False, "client": client, "action": action_name,
        "scope": CURRENT_TASK_SCOPE, "improve_scope_prompt": False, "prompts_asked": 0,
        "task_id": resolved_tid, "revision": resolved_rev, "dedup_key": decision.dedup_key,
        "should_check": decision.should_check, "cause": decision.cause, "reason": decision.reason,
        "rollout_stage": decision.rollout_stage, "signal_seen": decision.signal_seen,
        "inline_checked": decision.inline_checked,
        "hook_unavailable_fallback": (decision.reason != "opt_out") and (not decision.signal_seen) and decision.inline_checked,
        "manual_review_preserved": decision.manual_review_preserved,
        "failure_category": failure_category, "protected_halt": protected_halt,
        "technical_retry": (not protected_halt) and action_name in ("halted", "blocked") and has_tech_evidence,
        "suggest_repair": suggest_repair, "halt_cleared": False,
        "safety_stop_in_force": action_name in ("halted", "blocked"),
        "durable_writes": 0, "separate_learning_capture_preserved": True,
        "decision": decision.to_dict(),
    }


def evaluate_plan_handoff(
    plan_dir: Path,
    action_payload: Mapping[str, Any],
    *,
    harness: str = "claude",
    state_dir: Path | None = None,
    evidence_store: Any = None,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
    task_id: str | None = None,
    revision: str | None = None,
    session_id: str | None = None,
    manual_mode: bool | None = None,
    opt_out: bool | None = None,
    client_version: str = "",
    host_supports_focus: bool | None = None,
) -> dict[str, Any]:
    """Run the shared focused evaluator once per plan completion or terminal halt incident."""
    active_env = os.environ if env is None else env
    action_name = str(action_payload.get("action") or "").strip().lower()
    if action_name not in HANDOFF_ACTIONS:
        return {"evaluated": False, "reason": "non_terminal_action", "should_check": False, "durable_writes": 0}
    if action_name == "complete" and action_payload.get("scope") == "session":
        return {"evaluated": False, "reason": "session_scope_only", "should_check": False, "durable_writes": 0}
    if action_name == "blocked" and action_payload.get("reason") == "repair-start-pending":
        return {"evaluated": False, "reason": "repair_start_pending", "should_check": False, "durable_writes": 0}

    manifest = mio.load_manifest(plan_dir) if (plan_dir / "manifest.json").is_file() else {}
    state, closeouts, verify_states, events = (
        rsi.load_state(plan_dir), _read_closeouts(plan_dir),
        _read_verify_states(plan_dir), _read_ndjson(plan_dir / "run.ndjson"),
    )
    failure_category, protected_halt = _classify_halt(action_name, action_payload, state, closeouts, events)

    if _is_manual_mode(manual_mode, action_payload, active_env):
        return {
            "evaluated": False, "bypassed": True, "reason": "explicit_manual_mode",
            "mode": "manual", "scope": CURRENT_TASK_SCOPE, "improve_scope_prompt": False,
            "prompts_asked": 0, "should_check": False, "manual_review_preserved": True,
            "failure_category": failure_category, "protected_halt": protected_halt,
            "halt_cleared": False, "safety_stop_in_force": action_name in ("halted", "blocked"),
            "suggest_repair": False, "durable_writes": 0, "separate_learning_capture_preserved": True,
        }

    project_root = shp.find_project_root(plan_dir) or plan_dir.parent
    slug = str(manifest.get("slug") or plan_dir.name)
    resolved_tid = (task_id or active_env.get("IMPROVE_TASK_ID") or str(manifest.get("task_id") or "")).strip() or f"plan:{slug}"
    base_rev = _resolve_base_revision(plan_dir, events, closeouts)
    resolved_rev = (revision or active_env.get("IMPROVE_REVISION") or "").strip() or _resolve_incident_revision(
        action_name, base_rev, state, action_payload,
    )
    client = "codex" if str(harness).strip().lower() == "codex" else "claude"
    completion, failures, rework_events, recoveries = _build_evidence_payload(
        action_name, protected_halt, closeouts, verify_states, events,
    )
    evidence: dict[str, Any] = {
        "client": client, "client_version": client_version,
        "session_id": (session_id or active_env.get("CLAUDE_CODE_SESSION_ID") or "").strip(),
        "task_id": resolved_tid, "revision": resolved_rev, "canonical_project": str(project_root),
        "scope": CURRENT_TASK_SCOPE, "improve_scope_prompt": False, "plan_action": action_name,
        "failure_category": failure_category, "protected_halt": protected_halt,
        "completion": completion, "failures": failures, "rework_events": rework_events, "recoveries": recoveries,
    }
    if host_supports_focus is not None:
        evidence["host_supports_focus"] = host_supports_focus
    if opt_out is True:
        evidence["opt_out"] = True

    sd, ev_store = _resolve_paths(state_dir, evidence_store, active_env)
    decision = _load_improve_focus().evaluate_task_result(evidence, state_dir=sd, now=now, env=active_env, evidence_store=ev_store)
    return _format_handoff_result(
        client=client, action_name=action_name, resolved_tid=resolved_tid, resolved_rev=resolved_rev,
        decision=decision, failure_category=failure_category, protected_halt=protected_halt,
        has_tech_evidence=bool(failures or rework_events),
    )


def attach_handoff(plan_dir: Path | str, action_payload: dict[str, Any], *, harness: str = "claude") -> dict[str, Any]:
    """Attach `improve_handoff` to a terminal `cmd_plan` payload (fail-open, read-only on plan)."""
    try:
        action_payload["improve_handoff"] = evaluate_plan_handoff(Path(plan_dir), action_payload, harness=harness)
    except Exception:  # noqa: BLE001 — fail open: never break plan-execute control flow
        action_payload["improve_handoff"] = {
            "evaluated": False, "reason": "handoff_error", "should_check": False,
            "scope": CURRENT_TASK_SCOPE, "improve_scope_prompt": False,
            "halt_cleared": False, "durable_writes": 0,
        }
    return action_payload
