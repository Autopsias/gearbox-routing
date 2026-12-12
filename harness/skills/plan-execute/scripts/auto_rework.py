"""Bounded auto-rework, round-2 consolidation, active-clock hooks, and OR-03 verify wiring."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import article_block as ab
import auto_accept_open as aao
import auto_policy as ap
import auto_policy_state as aps
from auto_rework_findings import extract_blocking_findings  # noqa: F401 — re-exported
import gate_policy as gp
import manifest_io as mio
import run_state_io as rsi
import safe_json as sj
import untrusted_block as ub
from verify_pass import gate_by_name, is_review_gate
from verify_paths import _html, _save_state

_REPORT_EXCERPT_MAX = 4000
_BREAKER_OPTS = ("continue", "consolidate", "halt")
_SECRET_GATE_RE = re.compile(r"\b(gitleaks|secrets?(?:[-_]scan)?|trufflehog|detect[-_](?:secrets|private[-_]key))\b", re.I)
_SAFETY_PATTERNS = (
    ("gitleaks", re.compile(r"(?:\bgitleaks(?:\.{2,}\s*failed|[^\n]{0,40}(?:(?<!\bno\s)leaks?\s+found|secret\s+detected|violation))\b|\b(?:(?<!\bno\s)leaks?\s+found|secret\s+detected|secret_leak)\b|\bsecret\s*=\s*\S+)", re.I)),
    ("settings_widening", re.compile(r"\b(settings_widening|permission_widening)\b", re.I)),
    ("egress_violation", re.compile(r"\b(egress_violation|unapproved_egress)\b", re.I)),
    ("expired_token", re.compile(r"\b(expired_token|token\s+expired|401\s+unauthorized)\b", re.I)),
    ("mfa_required", re.compile(r"\b(mfa_required|mfa\s+required)\b", re.I)),
    ("auth_required", re.compile(r"\b(auth_required|authentication\s+required|invalid_api_key)\b", re.I)),
    ("credentials_required", re.compile(r"\b(credentials_required|missing_key|deploy_auth_stale)\b", re.I)),
    ("billing_required", re.compile(r"\b(billing_required|quota\s+exceeded.*billing)\b", re.I)),
)


def get_auto_overrides(plan_dir: str | Path) -> dict[str, Any]:
    """Read persisted `--auto-*` budget overrides from `run_state.json`."""
    state = aps._load_run_state_strict(plan_dir)
    return dict(sj.get_dict(state, "auto_overrides") or {})


def _parse_auto_overrides(args: Any) -> tuple[dict[str, int | float | bool], bool]:
    updates: dict[str, int | float | bool] = {}
    if (raw_max := _arg(args, "auto_max_rework")) is not None:
        if not 0 <= (val := int(raw_max)) <= ap.MAX_REWORK_CEILING:
            raise ValueError(f"max_rework={val} outside 0..{ap.MAX_REWORK_CEILING}")
        updates["auto_max_rework"] = val
    for key in ("auto_session_budget_min", "auto_plan_budget_min"):
        if (raw := _arg(args, key)) is not None:
            if (fval := float(raw)) <= 0:
                raise ValueError(f"{key}={fval} must be > 0")
            updates[key] = fval
    if _arg(args, "no_auto_land", False) or _arg(args, "no_auto", False):
        return {**updates, "no_auto_land": True}, False
    return updates, bool(_arg(args, "auto", False))


def sync_auto_overrides(plan_dir: str | Path, args: Any) -> dict[str, Any]:
    """Persist `--auto-*` overrides and `--no-auto-land` (cleared by explicit `--auto`) in `run_state.json`."""
    updates, clear_opt_out = ({}, False) if args is None else _parse_auto_overrides(args)
    if not updates and not clear_opt_out:
        return get_auto_overrides(plan_dir)
    with aps.state_lock(plan_dir, "run_state.json"):
        state = aps._load_run_state_strict(plan_dir)
        overrides = dict(sj.get_dict(state, "auto_overrides") or {})
        removed = (overrides.pop("no_auto_land", None) is not None) if clear_opt_out else False
        if not updates and not removed:
            return overrides
        state["auto_overrides"] = {**overrides, **updates}
        rsi.save_state(plan_dir, state)
        return state["auto_overrides"]


def sync_plan_auto_mode(plan_dir: str | Path, args: Any) -> bool:
    """Persist explicit `--auto`/`--no-auto` and budget overrides, returning effective auto_mode."""
    if args is not None:
        sync_auto_overrides(plan_dir, args)
        if getattr(args, "no_auto", False):
            return ap.set_auto_mode(plan_dir, False)
        if getattr(args, "auto", False):
            return ap.set_auto_mode(plan_dir, True)
    return ap.get_auto_mode(plan_dir, args)

def on_begin(plan_dir: str | Path, sessions: list[str], *, resume: bool = False, args: Any = None) -> None:
    """Sync explicit `--auto`/`--no-auto` on `begin` and start active clock only in auto mode."""
    if not sync_plan_auto_mode(plan_dir, args):
        return
    if resume:
        ap.clock_resume(plan_dir)
    for sid in sessions:
        ap.clock_start(plan_dir, sid)

def _plan_statuses(plan_dir: str | Path) -> dict[str, str]:
    html_path = _html(plan_dir)
    if not html_path.exists():
        return {}
    try:
        return ab.read_all_statuses(html_path.read_text(encoding="utf-8"))
    except OSError:
        return {}


def ensure_clock_running(
    plan_dir: str | Path, session_id: str, *, args: Any = None, skip: bool = False,
) -> None:
    """Ensure `session_id` has an open active-clock interval when auto mode is active and unhalted."""
    if skip or not ap.get_auto_mode(plan_dir, args) or rsi.is_halted(plan_dir):
        return
    data = aps._load_clock(plan_dir)
    if data.get("paused"):
        ap.clock_resume(plan_dir, session_id)
    elif not (ivs := data["sessions"].get(session_id, {}).get("intervals", [])) or ivs[-1][1] is not None:
        ap.clock_start(plan_dir, session_id)


def on_resume(plan_dir: str | Path, session_id: str | None = None, *, args: Any = None) -> None:
    """Resume active-clock tracking on `--resume`, reopening only `DOING` session intervals."""
    if not ap.get_auto_mode(plan_dir, args):
        return
    ap.clock_resume(plan_dir, session_id)
    if session_id is not None:
        return
    statuses = _plan_statuses(plan_dir)
    for sid in sorted(sid for sid, st in statuses.items() if st == "DOING"):
        ap.clock_start(plan_dir, sid)

def pause_clock(plan_dir: str | Path, session_id: str | None = None) -> None:
    """Pause one session or the whole plan clock (checkpoints / halts / apply)."""
    if (Path(plan_dir) / "_auto_clock.json").exists() or ap.get_auto_mode(plan_dir):
        ap.clock_pause(plan_dir, session_id)

def _arg(args: Any, key: str, default: Any = None) -> Any:
    return default if args is None else (args.get(key, default) if isinstance(args, dict) else getattr(args, key, default))

def _total_sessions(plan_dir: str | Path) -> int | None:
    try:
        return len(mio.session_by_id(mio.load_manifest(plan_dir)))
    except Exception:  # noqa: BLE001 — fallback to default floor when manifest unavailable
        return None


def build_breaker_config(plan_dir: str | Path, args: Any = None) -> ap.CircuitBreakerConfig:
    """Build `CircuitBreakerConfig` under `--auto` (CLI overrides > persisted > defaults)."""
    persisted = get_auto_overrides(plan_dir)
    raw_max = persisted.get("auto_max_rework") if (v := _arg(args, "auto_max_rework")) is None else v
    raw_s = persisted.get("auto_session_budget_min") if (v := _arg(args, "auto_session_budget_min")) is None else v
    raw_p = persisted.get("auto_plan_budget_min") if (v := _arg(args, "auto_plan_budget_min")) is None else v
    dflt = ap.CircuitBreakerConfig()
    return ap.CircuitBreakerConfig(
        max_rework=dflt.max_rework if raw_max is None else int(raw_max),
        session_wall_min=dflt.session_wall_min if raw_s is None else float(raw_s),
        plan_wall_min=dflt.plan_wall_min if raw_p is None else float(raw_p),
        total_sessions=_total_sessions(plan_dir),
    )


def note_session_clock(plan_dir: str | Path, session_id: str, elapsed: dict[str, Any], cfg: ap.CircuitBreakerConfig) -> bool:
    """Under --auto, record one `session_clock_notice` per threshold crossing; never halts, never charges budget."""
    s_wall, limit_s = float(elapsed.get("session_active_elapsed_s", 0.0)), cfg.session_wall_min * 60.0
    if s_wall < limit_s or not ap.mark_session_clock_notice(plan_dir, session_id, limit_s):
        return False
    reason = f"session active wall-clock passed its notice threshold ({s_wall:.0f}s/{limit_s:.0f}s); continuing"
    ap.record_auto_decision(plan_dir, session_id, "session_clock_notice", "continue", ["continue"], ap.SafetyDecision(True, None, reason), reason)
    rsi.log_event(plan_dir, "session_clock_notice", session_ids=[session_id], elapsed_s=round(s_wall), threshold_s=round(limit_s))
    return True


def _wall_clock_reason(elapsed: dict[str, Any], cfg: ap.CircuitBreakerConfig) -> str | None:
    p_wall = float(elapsed.get("plan_active_elapsed_s", 0.0))
    if p_wall >= cfg.plan_wall_min * 60.0:
        return f"plan active wall-clock cap reached ({p_wall:.0f}s/{cfg.plan_wall_min * 60:.0f}s)"
    return None


def _halt_for_wall_clock(plan_dir: str | Path, session_id: str, reason: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
    rail = ap.SafetyDecision(False, ap.RAIL_CIRCUIT_BREAKER, reason)
    ap.record_auto_decision(plan_dir, session_id, "circuit_breaker", "halt", _BREAKER_OPTS, rail, reason)
    pause_clock(plan_dir)
    if state is not None:
        state["outcome"] = "halted"
        _save_state(plan_dir, session_id, state)
    ab.apply_mutation(_html(plan_dir), session_id, status="BLOCKED", note=reason)
    rsi.set_halt(plan_dir, f"{session_id}: {reason}", session_id)
    rsi.release_lock(plan_dir)
    rsi.log_event(plan_dir, "verify_failed", session_ids=[session_id], gate="wall_clock", reason=reason)
    ap.log_auto_halt(plan_dir, session_id, rail.rail, "plan_ceiling", reason)
    return {"action": "halted", "session": session_id, "gate": "wall_clock", "reason": reason}

def check_wall_clock_expiry(plan_dir: str | Path, session_id: str, state: dict[str, Any] | None = None, *, args: Any = None) -> dict[str, Any] | None:
    """Notice at the session threshold, halt at the plan ceiling, on passing/finalization paths under `--auto`."""
    if not ap.get_auto_mode(plan_dir, args):
        return None
    elapsed = ap.clock_elapsed(plan_dir, session_id)
    if state is not None:
        state["session_active_elapsed_s"] = elapsed["session_active_elapsed_s"]
    cfg = build_breaker_config(plan_dir, args)
    note_session_clock(plan_dir, session_id, elapsed, cfg)
    reason = _wall_clock_reason(elapsed, cfg)
    return None if reason is None else _halt_for_wall_clock(plan_dir, session_id, reason, state)

def on_apply_before_done(plan_dir: str | Path, session_id: str, res: str, verify_pending: bool, *, args: Any = None) -> dict[str, Any] | None:
    """Persist budget overrides; pause active clock on non-verify apply; halt if wall-clock expired."""
    sync_auto_overrides(plan_dir, args)
    if not verify_pending:
        pause_clock(plan_dir, session_id)
    return check_wall_clock_expiry(plan_dir, session_id, None, args=args) if (res == "DONE" and not verify_pending) else None


def classify_gate_safety(gate: str, raw_text: str, exit_code: int | None, passed: bool | None = None) -> dict[str, Any]:
    """Classify pre-redaction gate output against the 5 safety rails (consumed by s09 triage)."""
    is_passed = (exit_code == 0) if passed is None else bool(passed)
    ctx: dict[str, Any] = {"gate": gate, "exit_code": exit_code}
    if not is_passed:
        if _SECRET_GATE_RE.search(gate or ""):
            ctx["gitleaks"] = True
        text = raw_text or ""
        for flag, pat in _SAFETY_PATTERNS:
            if pat.search(text):
                ctx[flag] = True
    return ap.classify_safety_rail("rework", ctx).to_dict()


def record_gate_telemetry(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gate: str | None,
    raw_text: str | None, exit_code: int | None, *, passed: bool | None = None,
) -> dict[str, Any] | None:
    """Persist pre-redaction `exit_code`, `passed`, and `safety_verdict` into verify state."""
    if not gate:
        return None
    attempt = int(state.get("rework_count", 0)) + 1
    is_passed = (exit_code == 0) if passed is None else bool(passed)
    state["session_active_elapsed_s"] = ap.clock_elapsed(plan_dir, session_id)["session_active_elapsed_s"]
    sv = classify_gate_safety(gate, raw_text or "", exit_code, passed=is_passed)
    telemetry = {"gate": gate, "attempt": attempt, "exit_code": exit_code, "passed": is_passed, "safety_verdict": sv}
    state.setdefault("gate_telemetry", {}).setdefault(gate, []).append(telemetry)
    if not is_passed and sv.get("allowed_auto") is False and sv.get("rail") == ap.RAIL_SECURITY_EGRESS_WAIVER:
        state.setdefault("rail2_verdicts", []).append(telemetry)
    state["last_gate_telemetry"] = telemetry
    return telemetry


def _is_gate_review(gate: str, gates: list[dict[str, Any]] | None) -> bool:
    if gates:
        g = gate_by_name(gates, gate)
        if g is not None:
            return is_review_gate(g)
    return "review" in str(gate or "").lower()


def record_gate_attempt(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gate: str | None,
    raw_text: str | None, excerpt: str, exit_code: int | None, *, passed: bool = False,
    gates: list[dict[str, Any]] | None = None,
) -> None:
    """Persist per-gate unmerged report, review-gate finding count/signature, and telemetry."""
    if not gate:
        return
    attempt = int(state.get("rework_count", 0)) + 1
    source = raw_text if raw_text is not None else excerpt
    record_gate_telemetry(plan_dir, session_id, state, gate, source, exit_code, passed=passed)
    fbg = state.setdefault("findings_by_gate", {})
    if passed:
        if gate in fbg:
            fbg[gate].append({"attempt": attempt, "count": 0, "signature": None})
        return
    if _is_gate_review(gate, gates):
        g_spec = gate_by_name(gates, gate) if gates else None
        count, sig, _items = extract_blocking_findings(
            source, plan_dir=plan_dir, session_id=session_id, gate=gate, gate_spec=g_spec,
        )
        led_at = aao.ledger_attempt(plan_dir, session_id, gate, gates)   # proof this run wrote its ledger (rn-02)
        fbg.setdefault(gate, []).append({"attempt": attempt, "count": count, "signature": sig,
                                         **({"ledger_attempt": led_at} if led_at is not None else {})})
    state.setdefault("gate_reports", {}).setdefault(gate, []).append(
        {"attempt": attempt, "excerpt": (excerpt or "")[-_REPORT_EXCERPT_MAX:], "exit_code": exit_code}
    )


def _session_contract_block(plan_dir: str | Path, session_id: str) -> str:
    try:
        sess = mio.session_by_id(mio.load_manifest(plan_dir)).get(session_id) or {}
    except Exception:  # noqa: BLE001 — degrade gracefully when manifest is unavailable
        sess = {}
    lines = [f"- **Session:** `{session_id}` — {sess.get('title') or '(untitled)'}"]
    for label, key in (("Deliverable", "deliverable"), ("Summary", "human_summary")):
        if sess.get(key):
            lines.append(f"- **{label}:** {sess[key]}")
    if sess.get("items"):
        lines.append(f"- **Items in scope:** {', '.join(str(i) for i in sess['items'])}")
    pfile = sess.get("prompt_file")
    if isinstance(pfile, str) and pfile:
        try:
            prompt_text = (Path(plan_dir) / pfile).read_text().strip()
            if prompt_text:
                lines.append(f"\n### Original Session Prompt Excerpt\n\n{prompt_text[:1000]}")
        except OSError:
            pass
    return "\n".join(lines)


def _collect_gate_reports(state: dict[str, Any]) -> list[tuple[str, str]]:
    per_gate: list[tuple[str, str]] = []
    for gname, entries in (state.get("gate_reports") or {}).items():
        if not isinstance(entries, list) or not entries:
            continue
        seen: set[str] = set()
        blocks: list[str] = []
        for entry in entries:
            body = str(entry.get("excerpt", "")).strip()
            norm = " ".join(body.lower().split())
            if body and norm not in seen:
                seen.add(norm)
                blocks.append(f"Attempt {entry.get('attempt', '?')}:\n{body}")
        if blocks:
            per_gate.append((gname, "\n\n".join(blocks)))
    return per_gate


def _extract_sections(text: str, prefixes: tuple[str, ...]) -> list[str]:
    kept, cur, fenced = [], None, False
    for line in text.splitlines(keepends=True):
        if line.startswith(("===BEGIN UNTRUSTED ", "===END UNTRUSTED ")):
            fenced = line.startswith("===BEGIN UNTRUSTED ")
        elif not fenced and line.startswith("## "):
            if cur is not None:
                kept.append("".join(cur).strip())
            cur = [line] if line.startswith(prefixes) else None
            continue
        if cur is not None:
            cur.append(line)
    if cur is not None:
        kept.append("".join(cur).strip())
    return kept


def _preserved_feedback_sections(fb: Path) -> str:
    try:
        text = fb.read_text()
    except OSError:
        return ""
    kept = _extract_sections(text, ("## STUCK PROTOCOL", "## Escalation"))
    return ("\n\n" + "\n\n".join(kept) + "\n") if kept else ""


def build_consolidation_brief(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gate: str, excerpt: str,
) -> str:
    """Emit ONE structured whole-design consolidation brief at round 2 under `--auto`."""
    per_gate = _collect_gate_reports(state)
    if per_gate:
        per_gate_max = max(1500, ub.GATE_EXCERPT_MAX // len(per_gate))
        reports = "\n\n".join(f"### Gate `{g}`\n\n{ub.gate_block(b, max_chars=per_gate_max)}" for g, b in per_gate)
    else:
        reports = f"### Gate `{gate}`\n\n{ub.gate_block(excerpt)}" if excerpt else "(no prior reports captured)"
    return (
        f"# Whole-Design Consolidation Brief — {session_id} (round {state.get('rework_count', 0)})\n\n"
        "Stop issuing fix-only patches. Two review rounds failed on this session. "
        "Step back, redesign the root cause against the original contract, and verify end-to-end.\n\n"
        f"## 1. Original Session Contract & Deliverable\n\n{_session_contract_block(plan_dir, session_id)}\n\n"
        f"## 2. Deduplicated Per-Gate Prior Review Reports\n\n{reports}\n\n"
        "## 3. Root-Cause-First & End-to-End Test-Matrix Directive\n\n"
        "1. **Root cause first:** Identify the single design flaw behind the recurring findings.\n"
        "2. **Consolidate the design:** Refactor the affected path so the entire defect class cannot recur.\n"
        "3. **End-to-end test matrix:** Add and run an end-to-end test matrix covering every prior finding "
        "class, happy-path behavior, and at least one negative/bypass test per finding class.\n"
    )


def _is_failing_review(state: dict[str, Any], gate: str, gates: list[dict[str, Any]] | None) -> bool:
    if not gates:
        return "review" in str(gate).lower()
    g = gate_by_name(gates, gate)
    if g is not None and is_review_gate(g):
        return True
    return any(state.get("gate_status", {}).get(x["name"]) == "failed" and is_review_gate(x) for x in gates)


def _load_esc_state(plan_dir: str | Path, session_id: str, state: dict[str, Any]) -> dict[str, Any] | None:
    import rework as rwk  # noqa: PLC0415 — lazy to avoid circular import

    try:
        desc = rwk._escalation_descriptor(plan_dir, session_id)
    except Exception:  # noqa: BLE001 — fail closed if descriptor unavailable
        desc = None
    if isinstance(desc, dict):
        return desc
    fallback = state.get("esc_state")
    return fallback if isinstance(fallback, dict) else None


def evaluate_auto_failure(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], gate: str, excerpt: str, fb: Path,
    *, gates: list[dict[str, Any]] | None = None, args: Any = None,
) -> tuple[str, dict[str, Any]] | None:
    """Evaluate safety rails and `auto_policy.evaluate_breaker()` under `--auto`; None when auto_mode=False."""
    if not ap.get_auto_mode(plan_dir, args):
        return None
    last = state.get("last_gate_telemetry") or {}
    sv = last.get("safety_verdict") if last.get("gate") == gate else classify_gate_safety(gate, excerpt, 1, passed=False)
    if isinstance(sv, dict) and sv.get("allowed_auto") is False:
        rail = ap.SafetyDecision(False, sv.get("rail") or ap.RAIL_UNKNOWN_FAIL_CLOSED, sv.get("reason") or f"gate {gate} blocked")
        ap.record_auto_decision(plan_dir, session_id, "circuit_breaker", "halt", _BREAKER_OPTS, rail, rail.reason)
        ap.log_auto_halt(plan_dir, session_id, rail.rail, "safety_rail", rail.reason)
        return "halt", {"reason": f"safety rail halted ({gate}, {rail.rail}): {rail.reason}", "max_rework": state.get("max_rework", 1)}
    if state.get("on_fail", "rework") != "rework":
        reason = f"verify gate {gate} failed; on_fail={state.get('on_fail')}"
        rail = ap.SafetyDecision(False, ap.RAIL_CIRCUIT_BREAKER, reason)
        ap.record_auto_decision(plan_dir, session_id, "circuit_breaker", "halt", _BREAKER_OPTS, rail, reason)
        ap.log_auto_halt(plan_dir, session_id, rail.rail, "on_fail_halt", reason)
        return "halt", {"reason": reason, "max_rework": state.get("max_rework", 1)}
    cfg = build_breaker_config(plan_dir, args)
    elapsed, counts = ap.clock_elapsed(plan_dir, session_id), ap.get_auto_action_counts(plan_dir, session_id)
    state["session_active_elapsed_s"] = elapsed["session_active_elapsed_s"]
    note_session_clock(plan_dir, session_id, elapsed, cfg)
    decision = ap.evaluate_breaker(ap.CircuitBreakerState(
        rework_round=int(state.get("rework_count", 0)),
        session_active_elapsed_s=elapsed["session_active_elapsed_s"], plan_active_elapsed_s=elapsed["plan_active_elapsed_s"],
        session_auto_actions=counts["session_auto_actions"], plan_auto_actions=counts["plan_auto_actions"],
        findings_by_gate=state.get("findings_by_gate") or {}, esc_state=_load_esc_state(plan_dir, session_id, state),
        failing_review=_is_failing_review(state, gate, gates), consolidation_done=bool(state.get("consolidation_done", False)),
    ), cfg)
    action, reason = decision["action"], decision["reason"]
    if action == "halt" and decision.get("kind") in aao.ACCEPT_KINDS:
        # rn-02: after the consolidation, a stalled review loop takes the owner's standing pick.
        accepted, why_not = aao.try_accept_open(plan_dir, session_id, state, gates, reason)
        if accepted is not None:
            return "accept_open", {**accepted, "reason": reason, "max_rework": cfg.max_rework}
        reason = f"{reason}; not auto-accepted: {why_not}" if why_not else reason
    if action == "halt":
        rail = ap.SafetyDecision(False, decision.get("rail") or ap.RAIL_CIRCUIT_BREAKER, reason)
        ap.record_auto_decision(plan_dir, session_id, "circuit_breaker", "halt", _BREAKER_OPTS, rail, reason)
        ap.log_auto_halt(plan_dir, session_id, rail.rail, str(decision.get("kind") or "circuit_breaker"), reason)
        return "halt", {"reason": f"circuit breaker halted ({gate}): {reason}", "max_rework": cfg.max_rework}
    ap.charge_auto_action(plan_dir, session_id, "rework")
    rail = ap.classify_safety_rail("consolidate" if action == "consolidate" else "rework", {})
    ap.record_auto_decision(plan_dir, session_id, "circuit_breaker", action, _BREAKER_OPTS, rail, reason)
    if action == "consolidate":
        state["consolidation_done"] = True
        brief = build_consolidation_brief(plan_dir, session_id, state, gate, excerpt) + _preserved_feedback_sections(fb)
        rsi._atomic_write(fb, brief)  # single-writer: per-session verify feedback file
    return action, {"reason": reason, "max_rework": cfg.max_rework}


def resolve_verify_hc_auto_continue(
    plan_dir: str | Path, session_id: str, hc: str | None, args: Any = None,
) -> tuple[bool, bool]:
    """OR-03 verify checkpoint resolution — fail closed on manifest/session error or None dispatch."""
    if not hc:
        return False, False
    try:
        sess = mio.session_by_id(mio.load_manifest(plan_dir)).get(session_id)
    except Exception:  # noqa: BLE001 — fail closed to AWAITS_REVIEW on any read error
        return False, False
    if not isinstance(sess, dict) or not isinstance(sess.get("dispatch"), dict):
        return False, False
    try:
        auto_mode = rsi.get_auto_mode(plan_dir, args)
    except Exception:  # noqa: BLE001 — fail closed on corrupt run_state
        return False, False
    return gp.is_notify_and_continue("session_review_ack", sess["dispatch"], auto_mode=auto_mode, session=sess), auto_mode


def record_or03_continue(plan_dir: str | Path, session_id: str, hc: str | None, auto_mode: bool) -> None:
    """Write atomic audit decision for OR-03 auto-continue when `--auto` is active."""
    if not (hc and auto_mode):
        return
    ap.record_auto_decision(
        plan_dir, session_id, "or03_ack", "notify-and-continue",
        ("notify-and-continue", "block"), ap.classify_safety_rail("session_review_ack", {}),
        f"OR-03 auto-continue on session_review_ack: {hc}",
    )
