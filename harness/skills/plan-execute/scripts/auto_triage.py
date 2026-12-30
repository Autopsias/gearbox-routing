"""Autonomous blocker triage engine (DR-01): attempt-bound telemetry, safety rails, caps, and Opus directive."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

import auto_dispatch as ad
import auto_hygiene_git as ahg
import auto_policy as ap
import auto_policy_state as aps
import auto_rework as arw
from auto_test_noise import drop_test_noise
from auto_triage_requeue import requeue_blocked_for_triage_impl  # noqa: F401
import closeout_pipeline as cp
import land_state as lst
import manifest_io as mio
import plan_worktree as pwt
import run_state_io as rsi
import safe_json as sj
import untrusted_block as ub
import verifier_park_state as vpks
import worktree as wt

UTC = timezone.utc
MAX_SESSION_TRIAGES = 1
MAX_PLAN_TRIAGES = 3
VERIFY_STATE_DIR = "_verify_state"
PRE_TRIAGE_SUFFIX = ".pre_triage.json"

_PROSE_RAIL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("prod_deploy", re.compile(r"\b(prod(?:uction)?\s+deploy|deploy\s+to\s+prod|force[- ]push|git\s+push\s+--force|drop\s+table|destructive\s+(?:db|database|migration)|send\s+external\s+email)\b", re.I)),
    ("gitleaks", re.compile(r"\b(gitleaks|secret\s+leak|leaked\s+secret|secret\s+detected|egress\s+violation|unapproved\s+egress|settings_widening|permission_widening|waive\s+security)\b", re.I)),
    ("auth_required", re.compile(r"\b(expired\s+token|token\s+expired|mfa\s+required|missing\s+(?:api\s+)?key|missing\s+credentials|credentials?\s+required|401\s+unauthorized|authentication\s+required|billing\s+required|paid\s+account|login\s+required)\b", re.I)),
    ("scope_cut", re.compile(r"\b(core\s+spec\s+cut|cut\s+core\s+scope|requires?\s+human\s+(?:checkpoint|approval|decision)|irreversible\s+action)\b", re.I)),
)


def _verify_state_path(plan_dir: str | Path, session_id: str) -> Path:
    return sj.resolve_inside(Path(plan_dir) / VERIFY_STATE_DIR, f"{session_id}.json")


def _pre_triage_path(plan_dir: str | Path, session_id: str) -> Path:
    return sj.resolve_inside(Path(plan_dir) / VERIFY_STATE_DIR, f"{session_id}{PRE_TRIAGE_SUFFIX}")


def _session_tree(plan_dir: str | Path, session_id: str) -> Path | None:
    member = wt.member_path(plan_dir, session_id)
    if member and Path(member).is_dir():
        return Path(member)
    pw_state = pwt.load_state(plan_dir)
    if pw_state and pw_state.get("path") and Path(pw_state["path"]).is_dir():
        return Path(pw_state["path"])
    root = wt.repo_root(plan_dir)
    return Path(root) if root and Path(root).is_dir() else None


def _collect_dirty_paths(plan_dir: str | Path, session_id: str, parsed: dict[str, Any]) -> tuple[list[str], str | None]:
    paths: list[str] = []
    collection_error: str | None = None
    tree = _session_tree(plan_dir, session_id)
    if tree is None:
        collection_error = f"unable to locate git working tree for {session_id}"
    else:
        try:
            _t, _u, all_checked, _p = ahg.parse_porcelain_z(tree)
            paths.extend(all_checked)
        except Exception as exc:  # noqa: BLE001 — fail closed on git status error
            collection_error = f"git status failed in {tree}: {exc}"
    for ev in parsed.get("evidence") or []:
        if isinstance(ev, str) and ev.strip():
            paths.append(ev.strip())
    return sorted(set(paths)), collection_error


def _manifest_flags(manifest: dict[str, Any] | None, session_id: str) -> dict[str, bool]:
    sess: dict[str, Any] = mio.session_by_id(manifest).get(session_id, {}) if isinstance(manifest, dict) else {}
    raw_disp = sess.get("dispatch")
    disp: dict[str, Any] = raw_disp if isinstance(raw_disp, dict) else {}
    flags: dict[str, bool] = {}
    for key in ("requires_human_checkpoint", "guards_irreversible", "irreversible"):
        val = disp.get(key) if key in disp else sess.get(key, False)
        flags[key] = ap._parse_strict_bool(val) is not False
    return flags


def manifest_rail_context(plan_dir: str | Path, session_id: str) -> tuple[str | None, dict[str, Any]]:
    """Load session + dispatch safety flags from `manifest.json` when present; fail closed if unreadable."""
    if not (Path(plan_dir) / "manifest.json").exists():
        return None, {}
    try:
        manifest = mio.load_manifest(plan_dir)
    except Exception as exc:  # noqa: BLE001 — fail closed on unreadable manifest
        return f"cannot read manifest.json for safety check: {exc}", {}
    if not isinstance(manifest, dict):
        return "malformed manifest.json for safety check", {}
    import closeout_normalize as cn  # noqa: PLC0415

    sess = mio.session_by_id(manifest).get(session_id, {})
    ctx: dict[str, Any] = {k: v for k, v in _manifest_flags(manifest, session_id).items() if v}
    if "dispatch" in sess and sess["dispatch"] is not None:
        ctx["dispatch"] = sess["dispatch"]
    cn._copy_safety_fields(sess, ctx, ap)
    if isinstance(sess.get("dispatch"), dict):
        cn._copy_safety_fields(sess["dispatch"], ctx, ap)
    return None, ctx


def _active_land_on_box_hold(plan_dir: str | Path) -> list[str]:
    try:
        ctx = lst.context(str(plan_dir))
        st = (lst.load(str(plan_dir), ctx) or {}) if ctx else {}
        if st.get("state") == "landed":
            return []
        return [str(g) for g in (st.get("on_box_hold") or [])]
    except Exception:  # noqa: BLE001 — land state optional
        return []


def write_pre_triage_telemetry(
    plan_dir: str | Path, session_id: str, parsed: dict[str, Any], manifest: dict[str, Any] | None = None,
) -> Path:
    """Write attempt-bound `_verify_state/<sid>.pre_triage.json` before invoking triage."""
    if manifest is None:
        try:
            manifest = mio.load_manifest(plan_dir)
        except Exception:  # noqa: BLE001
            manifest = {}
    paths, collection_error = _collect_dirty_paths(plan_dir, session_id, parsed)
    rec = {
        "schema_version": 1, "session_id": session_id, "closeout_digest": cp.closeout_digest(parsed),
        "gate_ran": False, "paths": paths, "collection_error": collection_error,
        "restricted_or_secret_hit": bool(
            paths and ap.is_restricted_or_secret_path(paths, plan_dir, tree=_session_tree(plan_dir, session_id))),
        "manifest_flags": _manifest_flags(manifest, session_id),
        "on_box_hold": _active_land_on_box_hold(plan_dir), "on_box_review": None,
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    target = _pre_triage_path(plan_dir, session_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    rsi._atomic_write(target, json.dumps(rec, indent=2) + "\n")  # single-writer: per-session pre-triage telemetry
    return target


def _load_verify_stop(vpath: Path) -> tuple[str, dict[str, Any] | None, str | None]:
    """Extract only corrupt/unreadable state, on_box_review, or sticky Rail-2 stops from verify state."""
    try:
        vdata = sj.load_dict(vpath.read_bytes())
    except OSError as exc:
        return "err", None, f"unreadable verify state {vpath.name}: {exc}"
    if vdata is None:
        return "err", None, f"corrupt verify state {vpath.name}"
    if vpks.is_active_park(vdata):
        sv = {"allowed_auto": False, "rail": ap.RAIL_SECURITY_EGRESS_WAIVER, "reason": "on_box_review active"}
        return "stop", {"source": "verify_state", "gate_ran": True, "on_box_review": vdata["on_box_review"], "safety_verdict": sv}, None
    if (r2 := ad.find_rail2_in_verify_state(vdata)) is not None:
        return "stop", {"source": "verify_state", "gate_ran": True, "exit_code": 1, "safety_verdict": r2, "on_box_review": None}, None
    return "none", None, None


def _load_trusted_telemetry(
    plan_dir: str | Path, session_id: str, parsed: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    cur_digest = cp.closeout_digest(parsed) if parsed else None
    vpath = _verify_state_path(plan_dir, session_id)
    if vpath.exists() or vpath.is_symlink():
        kind, vtel, verr = _load_verify_stop(vpath)
        if kind != "none":
            return vtel, verr
    ppath = _pre_triage_path(plan_dir, session_id)
    if not ppath.exists() and not ppath.is_symlink():
        return None, f"missing trusted pre-triage telemetry ({ppath.name})"
    try:
        pdata = sj.load_dict(ppath.read_bytes())
    except OSError as exc:
        return None, f"unreadable pre-triage telemetry {ppath.name}: {exc}"
    if pdata is None or pdata.get("session_id") != session_id or not isinstance(pdata.get("gate_ran"), bool):
        return None, f"corrupt pre-triage telemetry {ppath.name}"
    if not isinstance(pdata.get("manifest_flags"), dict) or not isinstance(pdata.get("paths"), list):
        return None, f"incomplete pre-triage telemetry {ppath.name}"
    if cur_digest is not None and pdata.get("closeout_digest") != cur_digest:
        return None, f"stale pre-triage telemetry digest mismatch for {session_id}"
    if pdata.get("collection_error"):
        return None, f"pre-triage path collection failed for {session_id}: {pdata['collection_error']}"
    return {"source": "pre_triage", **pdata}, None


def _extract_prose_signals(parsed: dict[str, Any] | None) -> tuple[dict[str, Any], str]:
    if not isinstance(parsed, dict):
        return {}, ""
    chunks: list[str] = []
    brief = parsed.get("decision_brief")
    if isinstance(brief, dict):
        chunks.extend(str(brief[k]) for k in ("summary", "reason", "decision", "recommendation", "owner_call") if brief.get(k))
        chunks.extend(str(opt) for opt in (brief.get("options") or []))
    elif brief:
        chunks.append(str(brief))
    chunks.extend(str(parsed[k]) for k in ("owner_call", "human_checkpoint_reason", "reason") if parsed.get(k))
    if isinstance(parsed.get("notes"), dict):
        chunks.extend(str(v) for v in parsed["notes"].values() if v)
    blob, ctx = "\n".join(chunks), {}
    owner = parsed.get("owner_call") or (brief.get("owner_call") if isinstance(brief, dict) else None)
    if owner:
        ctx["owner_call"] = str(owner)
    scan = drop_test_noise(blob)
    for flag, pat in _PROSE_RAIL_PATTERNS:
        if pat.search(scan):
            ctx[flag] = True
    return ctx, blob


def classify_blocked_closeout(
    plan_dir: str | Path, session_id: str, parsed: dict[str, Any] | None, manifest: dict[str, Any] | None = None,
) -> tuple[ap.SafetyDecision, dict[str, Any] | None]:
    """Cross-check BLOCKED prose AND trusted attempt-bound telemetry through the 5 safety rails."""
    tel, err = _load_trusted_telemetry(plan_dir, session_id, parsed)
    if tel is None:
        return ap.SafetyDecision(False, ap.RAIL_UNKNOWN_FAIL_CLOSED, err or "missing telemetry"), None
    ctx, _ = _extract_prose_signals(parsed)
    ctx["plan_dir"], ctx["tree"] = str(plan_dir), _session_tree(plan_dir, session_id)
    if manifest is not None:
        ctx.update({k: v for k, v in _manifest_flags(manifest, session_id).items() if v})
    if tel["source"] == "verify_state":
        sv = tel["safety_verdict"]
        if not sv["allowed_auto"]:
            return ap.SafetyDecision(False, sv.get("rail") or ap.RAIL_UNKNOWN_FAIL_CLOSED, f"verify telemetry override: {sv.get('reason') or 'rail blocked'}"), tel
        if tel.get("on_box_review"):
            ctx["waive_security_finding"] = True
    else:
        ctx["paths"] = tel["paths"]
        if tel.get("restricted_or_secret_hit"):
            ctx["secret_detected"] = True
        if tel.get("on_box_hold") or tel.get("on_box_review"):
            ctx["waive_security_finding"] = True
        ctx.update({k: v for k, v in tel["manifest_flags"].items() if ap._parse_strict_bool(v) is not False})
    return ap.classify_safety_rail("auto_triage", ctx), tel


def _triage_state(plan_dir: str | Path) -> dict[str, Any]:
    st = aps._load_run_state_strict(plan_dir)
    tb = sj.get_dict(st, "auto_triage") or {}
    return {"plan_count": int(tb.get("plan_count", 0)), "sessions": dict(sj.get_dict(tb, "sessions") or {})}


def _bump_triage_count(plan_dir: str | Path, session_id: str) -> tuple[int, int]:
    with aps.state_lock(plan_dir, "run_state.json"):
        st = aps._load_run_state_strict(plan_dir)
        tb = st.setdefault("auto_triage", {"plan_count": 0, "sessions": {}})
        sess = tb.setdefault("sessions", {}).setdefault(session_id, {"count": 0, "depth": 0})
        sess["count"] = int(sess.get("count", 0)) + 1
        sess["active_dispatch"], sess["last_verdict"] = True, "auto-triage"
        tb["plan_count"] = int(tb.get("plan_count", 0)) + 1
        rsi.save_state(plan_dir, st)
        return int(sess["count"]), int(tb["plan_count"])


def _record_local_block(plan_dir: str | Path, session_id: str, reason: str, rail: str | None, *, kind: str | None = None) -> None:
    with aps.state_lock(plan_dir, "run_state.json"):
        st = aps._load_run_state_strict(plan_dir)
        st.setdefault("local_blocks", {})[session_id] = {"reason": reason, "rail": rail, "at": datetime.now(UTC).isoformat(), **({"kind": kind} if kind else {})}
        rsi.save_state(plan_dir, st)


def _halt_verdict(session_id: str, reason: str, rail: str | None, *, plan_wide_stop: bool = False) -> dict[str, Any]:
    return {"action": "halt", "session": session_id, "rail": rail, "reason": reason, "plan_wide_stop": plan_wide_stop}


def _check_triage_eligibility(
    plan_dir: str | Path, session_id: str, manifest: dict[str, Any] | None, *, args: Any = None,
) -> dict[str, Any] | None:
    sess = mio.session_by_id(manifest).get(session_id, {}) if isinstance(manifest, dict) else {}
    if sess.get("triage_eligible") is False or sess.get("origin_triage_for"):
        return _halt_verdict(session_id, f"{session_id} is permanently triage-ineligible (remediation session)", ap.RAIL_CIRCUIT_BREAKER)
    tb = _triage_state(plan_dir)
    s_rec = tb["sessions"].get(session_id) or {}
    if int(sess.get("triage_depth", 0) or 0) >= 1 or int(s_rec.get("count", 0)) >= MAX_SESSION_TRIAGES or int(s_rec.get("depth", 0)) >= 1:
        return _halt_verdict(session_id, f"{session_id} reached per-session triage cap ({MAX_SESSION_TRIAGES})", ap.RAIL_CIRCUIT_BREAKER)
    if tb["plan_count"] >= MAX_PLAN_TRIAGES:
        return _halt_verdict(session_id, f"plan triage cap reached ({tb['plan_count']}/{MAX_PLAN_TRIAGES})", ap.RAIL_CIRCUIT_BREAKER)
    counts, elapsed, cfg = ap.get_auto_action_counts(plan_dir, session_id), ap.clock_elapsed(plan_dir, session_id), arw.build_breaker_config(plan_dir, args)
    arw.note_session_clock(plan_dir, session_id, elapsed, cfg)
    verdict = ap.evaluate_breaker({**counts, "session_active_elapsed_s": elapsed["session_active_elapsed_s"], "plan_active_elapsed_s": elapsed["plan_active_elapsed_s"]}, cfg)
    if verdict["action"] == "halt":
        pw = counts["plan_auto_actions"] >= cfg.max_plan_auto_actions or elapsed["plan_active_elapsed_s"] >= cfg.plan_stop_s
        return _halt_verdict(session_id, str(verdict["reason"]), ap.RAIL_CIRCUIT_BREAKER, plan_wide_stop=pw)
    return None


def evaluate_blocked_triage(
    plan_dir: str | Path, session_id: str, parsed: dict[str, Any] | None,
    manifest: dict[str, Any] | None = None, *, args: Any = None,
) -> dict[str, Any]:
    """Return `auto-triage` directive (1 bounded Opus pass) or fail-closed `halt` verdict."""
    if manifest is None:
        try:
            manifest = mio.load_manifest(plan_dir)
        except Exception:  # noqa: BLE001
            manifest = {}
    rail, _tel = classify_blocked_closeout(plan_dir, session_id, parsed, manifest)
    if not rail.allowed_auto:
        pw = rail.rail in (ap.RAIL_SECURITY_EGRESS_WAIVER, ap.RAIL_UNKNOWN_FAIL_CLOSED)
        return _halt_verdict(session_id, rail.reason, rail.rail, plan_wide_stop=pw)
    if (inel := _check_triage_eligibility(plan_dir, session_id, manifest, args=args)) is not None:
        return inel
    ap.charge_auto_action(plan_dir, session_id, "triage")
    s_cnt, p_cnt = _bump_triage_count(plan_dir, session_id)
    dec_path = ap.record_auto_decision(
        plan_dir, session_id, "auto_triage", "dispatch_auto_triage",
        ["dispatch_auto_triage", "halt_blocked_session"], rail,
        f"Local technical blocker on {session_id}; dispatching bounded Opus triage ({s_cnt}/{MAX_SESSION_TRIAGES} session, {p_cnt}/{MAX_PLAN_TRIAGES} plan).",
    )
    rsi.log_event(plan_dir, "auto_triage_dispatched", session_ids=[session_id], triage_count=s_cnt, plan_triage_count=p_cnt, decision_file=str(dec_path))
    _, raw_prose = _extract_prose_signals(parsed)
    prompt = (
        f"# Autonomous Blocker Triage — {session_id}\n\n"
        f"Diagnose the local technical blocker and unblock via `run.py requeue-blocked-for-triage {plan_dir} --session {session_id} --mode amend-session` "
        "(or `--mode add-session --remediation-json ...` for one prerequisite).\n"
        "Do NOT bypass safety rails or cut core scope.\n\n"
        f"{ub.untrusted_block(raw_prose or '(none)', label='CLOSEOUT PROSE', source=f'_closeouts/{session_id}.json', max_chars=2000)}\n"
    )
    return {
        "action": "auto-triage", "session": session_id, "task_class": "deep_reasoning", "model": "Opus",
        "requeue_command": "requeue-blocked-for-triage", "allowed_mutations": ["amend-session", "add-session"],
        "decision_file": str(dec_path), "triage_count": s_cnt, "plan_triage_count": p_cnt, "prompt": prompt,
    }


def handle_apply_blocked(
    plan_dir: str | Path, session_id: str, parsed: dict[str, Any],
    manifest: dict[str, Any] | None = None, *, args: Any = None,
) -> dict[str, Any] | None:
    """Always write fresh attempt-bound pre-triage telemetry on BLOCKED; classify local vs global halt."""
    write_pre_triage_telemetry(plan_dir, session_id, parsed, manifest)
    if not rsi.get_auto_mode(plan_dir, args):
        rsi.set_halt(plan_dir, f"{session_id}: subagent reported BLOCKED", session_id, detail=cp.format_decision_brief(parsed.get("decision_brief")))
        return None
    triage = evaluate_blocked_triage(plan_dir, session_id, parsed, manifest, args=args)
    if triage["action"] == "auto-triage":
        _record_local_block(plan_dir, session_id, "triage_dispatched", None)
        return triage
    if triage.get("plan_wide_stop"):   # a local block does not stop the plan: the dispatcher logs its consolidated stop
        ap.log_auto_halt(plan_dir, session_id, triage.get("rail"), "blocked_closeout", triage.get("reason", ""))
        rsi.set_halt(plan_dir, f"{session_id}: {triage['reason']}", session_id, detail=cp.format_decision_brief(parsed.get("decision_brief")))
        return triage
    _record_local_block(plan_dir, session_id, triage["reason"], triage.get("rail"))
    return triage


def schema_repair_attempts(plan_dir: str | Path, session_id: str) -> int:
    try:
        st = aps._load_run_state_strict(plan_dir)
        return int((sj.get_dict(st, "schema_repair_attempts") or {}).get(session_id, 0))
    except Exception:  # noqa: BLE001
        return 0


def record_schema_repair_attempt(plan_dir: str | Path, session_id: str) -> int:
    with aps.state_lock(plan_dir, "run_state.json"):
        st = aps._load_run_state_strict(plan_dir)
        mp = st.setdefault("schema_repair_attempts", {})
        mp[session_id] = int(mp.get(session_id, 0)) + 1
        rsi.save_state(plan_dir, st)
        return int(mp[session_id])
