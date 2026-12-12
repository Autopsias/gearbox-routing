"""Independent-branch DAG continuation, plan-wide stop precedence, and begin/land auto guards (DR-02)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import auto_hygiene as ah
import auto_hygiene_git as ahg
import auto_policy as ap
import auto_policy_state as aps
import auto_rework as arw
import closeout_pipeline as cp
import land_state as lst
import plan_scope as pscope
import plan_worktree as pwt
import run_state_io as rsi
import safe_json as sj
import verifier_park_state as vpks
import worktree as wt

DONE_STATES = frozenset({"DONE", "WONTFIX", "DEFERRED"})
TERMINAL_BLOCK = frozenset({"BLOCKED"})
VERIFY_STATE_DIR = "_verify_state"


def find_rail2_in_verify_state(vdata: dict[str, Any]) -> dict[str, Any] | None:
    """Return sticky Rail-2 safety_verdict across all non-passing gate records."""
    candidates: list[Any] = []
    if isinstance(vdata.get("rail2_verdicts"), list):
        candidates.extend(vdata["rail2_verdicts"])
    if isinstance(vdata.get("gate_telemetry"), dict):
        for entries in vdata["gate_telemetry"].values():
            if isinstance(entries, list):
                candidates.extend(entries)
    if isinstance(vdata.get("last_gate_telemetry"), dict):
        candidates.append(vdata["last_gate_telemetry"])
    for tel in candidates:
        if not isinstance(tel, dict):
            continue
        passed = tel.get("passed")
        if passed is True or (passed is None and tel.get("exit_code") == 0):
            continue
        sv = tel.get("safety_verdict")
        if isinstance(sv, dict) and sv.get("allowed_auto") is False and sv.get("rail") == ap.RAIL_SECURITY_EGRESS_WAIVER:
            return sv
    return None


def _scan_verify_stops(plan_dir: Path, manifest: dict[str, Any] | None, statuses: dict[str, str] | None) -> dict[str, Any] | None:
    vdir = plan_dir / VERIFY_STATE_DIR
    if not vdir.is_dir():
        return None
    sids = sorted({s["id"] for s in (manifest or {}).get("sessions", []) if isinstance(s, dict) and s.get("id")})
    if not sids:
        sids = sorted(f.stem for f in vdir.iterdir() if f.is_file() and f.suffix == ".json" and ".r" not in f.stem and not f.name.endswith(".pre_triage.json"))
    for sid in sids:
        if statuses and statuses.get(sid) in DONE_STATES:
            continue
        vp = sj.resolve_inside(vdir, f"{sid}.json")
        if not vp.is_file():
            continue
        vdata = sj.load_dict(vp.read_bytes())
        if vdata is None:
            return {"kind": "corrupt_verify_state", "rail": ap.RAIL_UNKNOWN_FAIL_CLOSED, "session": sid, "reason": f"corrupt verify state for {sid}"}
        if vpks.is_active_park(vdata):
            obr = vdata["on_box_review"]
            why = obr.get("reason") if isinstance(obr, dict) else str(obr)
            return {"kind": "on_box_review", "rail": ap.RAIL_SECURITY_EGRESS_WAIVER, "session": sid, "reason": f"restricted verifier park on {sid}: {why}"}
        if (sv := find_rail2_in_verify_state(vdata)) is not None:
            return {"kind": "rail2_security_egress", "rail": ap.RAIL_SECURITY_EGRESS_WAIVER, "session": sid, "reason": f"Rail 2 security/egress stop on {sid}: {sv.get('reason')}"}
    return None


def _scan_land_on_box_hold(plan_dir: Path) -> dict[str, Any] | None:
    try:
        ctx = lst.context(str(plan_dir))
        st = (lst.load(str(plan_dir), ctx) or {}) if ctx else {}
    except Exception:  # noqa: BLE001 — optional when not isolated
        return None
    holds = st.get("on_box_hold") or []
    if holds:
        return {"kind": "on_box_hold", "rail": ap.RAIL_SECURITY_EGRESS_WAIVER, "session": None, "reason": f"land on_box_hold active: {', '.join(str(g) for g in holds)}"}
    return None


def active_plan_wide_stop(
    plan_dir: str | Path | None, manifest: dict[str, Any] | None = None,
    statuses: dict[str, str] | None = None, *, args: Any = None,
    include_land_on_box_hold: bool = True,
) -> dict[str, Any] | None:
    """Return active plan-wide stop dict (Rail 2, on_box_hold/review, budget, wall-clock, global halt), or None."""
    if plan_dir is None:
        return None
    pdir = Path(plan_dir)
    try:
        state = aps._load_run_state_strict(pdir)
    except (OSError, ValueError, ap.CorruptStateError) as exc:
        return {"kind": "corrupt_state", "rail": ap.RAIL_UNKNOWN_FAIL_CLOSED, "session": None, "reason": f"corrupt run_state.json: {exc}"}
    raw_halt = state.get("halt")
    halt: dict[str, Any] = raw_halt if isinstance(raw_halt, dict) else {}
    if halt.get("set"):
        return {"kind": "global_halt", "rail": ap.RAIL_SECURITY_EGRESS_WAIVER, "session": halt.get("by_session"), "reason": str(halt.get("reason") or "plan halted")}
    if (vstop := _scan_verify_stops(pdir, manifest, statuses)) is not None:
        return vstop
    if include_land_on_box_hold and (lstop := _scan_land_on_box_hold(pdir)) is not None:
        return lstop
    try:
        counts = ap.get_auto_action_counts(pdir)
        elapsed = ap.clock_elapsed(pdir)
        cfg = arw.build_breaker_config(pdir, args)
    except (OSError, ValueError, ap.CorruptStateError) as exc:
        return {"kind": "corrupt_state", "rail": ap.RAIL_UNKNOWN_FAIL_CLOSED, "session": None, "reason": f"corrupt auto policy state: {exc}"}
    if counts["plan_auto_actions"] >= cfg.max_plan_auto_actions:
        return {"kind": "budget_exhausted", "rail": ap.RAIL_CIRCUIT_BREAKER, "session": None, "reason": f"plan auto-action budget exhausted ({counts['plan_auto_actions']}/{cfg.max_plan_auto_actions})"}
    if elapsed["plan_active_elapsed_s"] >= cfg.plan_wall_min * 60.0:
        return {"kind": "wall_clock_expired", "rail": ap.RAIL_CIRCUIT_BREAKER, "session": None, "reason": f"plan active wall-clock cap reached ({elapsed['plan_active_elapsed_s']:.0f}s/{cfg.plan_wall_min * 60:.0f}s)"}
    return None


def compute_blocked_by_upstream(manifest: dict[str, Any], blocked_ids: list[str] | set[str]) -> set[str]:
    """Transitive dependents of `blocked_ids` AND any `integrates_group` whose `parallel_group` has a blocked member."""
    sessions = manifest.get("sessions", [])
    blocked_set = set(blocked_ids)
    affected: set[str] = set()
    changed = True
    while changed:
        changed = False
        all_bad = blocked_set | affected
        bad_groups = {
            (s.get("dispatch") or {}).get("parallel_group")
            for s in sessions if s["id"] in all_bad and (s.get("dispatch") or {}).get("parallel_group")
        }
        for s in sessions:
            sid = s["id"]
            if sid in all_bad:
                continue
            d = s.get("dispatch") or {}
            deps = set(d.get("depends_on") or [])
            ig = d.get("integrates_group")
            if (deps & all_bad) or (ig and ig in bad_groups):
                affected.add(sid)
                changed = True
    return affected


def collect_surviving_worktrees(plan_dir: str | Path | None, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Report surviving sibling member worktrees (path + branch) without deleting any."""
    if plan_dir is None:
        return []
    found: list[dict[str, Any]] = []
    for s in manifest.get("sessions", []):
        sid = s["id"]
        path = wt.member_path(plan_dir, sid)
        if not path or not Path(path).is_dir():
            continue
        grp = (s.get("dispatch") or {}).get("parallel_group")
        branch = pscope.member_branch(plan_dir, grp, sid) if grp else None
        found.append({"session": sid, "group": grp, "path": str(path), "branch": branch})
    return found


def _strict_ready_sessions(
    manifest: dict[str, Any], statuses: dict[str, str], blocked_all: set[str], parked: set[str], *, resume: bool = False,
) -> list[dict[str, Any]]:
    """Independent ready sessions: TODO|PARTIAL (plus unparked AWAITS_REVIEW on resume), ALL deps strictly DONE."""
    eligible = {"TODO", "PARTIAL", "AWAITS_REVIEW"} if resume else {"TODO", "PARTIAL"}
    out: list[dict[str, Any]] = []
    for s in manifest.get("sessions", []):
        sid = s["id"]
        st = statuses.get(sid, "TODO")
        if sid in blocked_all or (st == "AWAITS_REVIEW" and sid in parked) or st not in eligible:
            continue
        deps = (s.get("dispatch") or {}).get("depends_on") or []
        if all(statuses.get(dep) in DONE_STATES for dep in deps):
            out.append(s)
    return out


def _emit_consolidated_blocked_notice(
    plan_dir: str | Path, blocked: list[str], blocked_up: set[str], completed: list[str],
    surviving: list[dict[str, Any]], message: str,
) -> None:
    lines = [
        f"Blocked sessions: {', '.join(blocked)}",
        f"Blocked by upstream: {', '.join(sorted(blocked_up)) or '(none)'}",
        f"Completed sessions: {', '.join(completed) or '(none)'}",
    ]
    if surviving:
        lines.append("Surviving worktrees: " + ", ".join(f"{w['session']} ({w['path']})" for w in surviving))
    rsi._write_halt_notice(plan_dir, message, blocked[0] if blocked else None, detail="\n".join(lines))
    rsi.log_event(
        plan_dir, "auto_consolidated_blocked", session_ids=list(blocked),
        blocked_by_upstream=sorted(blocked_up), completed=completed,
    )


def _log_halt_once(plan_dir: str | Path, session: str | None, rail: Any, kind: str, reason: str) -> None:
    """A plan-wide stop persists across resolves: log its `auto_halt` once, not once per resolve.

    A `global_halt` (run_state `halt.set`) was set by one of many paths; most log their own
    `auto_halt` (auto_rework, auto_triage), some do not (verifier retries, shipping). It is
    logged here, with an unknown rail, only when that session logged none since the last clear."""
    # shortcut: compares with the newest auto_halt only; a same-kind stop re-armed with no other halt between is not re-logged.
    try:
        lines = (Path(plan_dir) / "run.ndjson").read_text().split("\n")
    except OSError:
        lines = []
    for ln in reversed(lines):
        rec = sj.load_dict(ln) or {}
        if kind == "global_halt" and rec.get("event") == "halt_cleared":
            break
        if rec.get("event") == "auto_halt":
            if rec.get("session") == session and (kind == "global_halt" or rec.get("kind") == kind):
                return
            if kind != "global_halt":
                break
    ap.log_auto_halt(plan_dir, session, rail, kind, reason)


def _local_block_rail(plan_dir: str | Path, session: str) -> Any:
    """The rail auto_triage recorded for a local block, so a consolidated stop keeps it."""
    try:
        return ((aps._load_run_state_strict(plan_dir).get("local_blocks") or {}).get(session) or {}).get("rail")
    except (OSError, ValueError, ap.CorruptStateError):
        return None


def resolve_auto_action(
    manifest: dict[str, Any], statuses: dict[str, str], *, plan_dir: str | Path | None = None,
    resume: bool = False, only_session: str | None = None, post_session_parked: Any = (),
    blocked: list[str] = [], ret_fn: Any = None,
) -> dict[str, Any] | None:
    """DAG continuation + plan-wide stop precedence for `dispatch.next_action` under `auto_mode=True`."""
    import dispatch as dsp  # noqa: PLC0415

    wrap = ret_fn or (lambda a: a)
    if (stop := active_plan_wide_stop(plan_dir, manifest, statuses)) is not None:
        sids = list(blocked) or ([stop["session"]] if stop.get("session") else [])
        if plan_dir is not None:   # a global halt's own rail label is a fail-closed default, not its cause
            rail = ap.RAIL_UNKNOWN_FAIL_CLOSED if stop.get("kind") == "global_halt" else stop.get("rail")
            _log_halt_once(plan_dir, stop.get("session"), rail, str(stop.get("kind")), stop["reason"])
        return wrap({"action": "halted", "plan_wide_stop": stop, "reason": stop["reason"], "rail": stop.get("rail"), "sessions": sids})
    if not blocked:
        return None
    blocked_up = compute_blocked_by_upstream(manifest, blocked)
    blocked_all = set(blocked) | blocked_up
    parked: set[str] = {str(x) for x in (post_session_parked or ())}
    ready = _strict_ready_sessions(manifest, statuses, blocked_all, parked, resume=resume)
    if only_session:
        if only_session in blocked_all:
            ready = []
        else:
            ready = [s for s in ready if s["id"] == only_session]
    if ready:
        head = ready[0]
        pg = (head.get("dispatch") or {}).get("parallel_group")
        batch = [s for s in ready if (s.get("dispatch") or {}).get("parallel_group") == pg] if pg else [head]
        res = dsp._dispatch_or_checkpoint(batch, statuses, resume)
        res["continuing_past_local_block"] = list(blocked)
        res["blocked_by_upstream"] = sorted(blocked_up)
        return wrap(res)
    completed = [s["id"] for s in manifest.get("sessions", []) if statuses.get(s["id"]) in DONE_STATES]
    surviving = collect_surviving_worktrees(plan_dir, manifest)
    msg = f"consolidated auto-mode halt: {len(blocked)} blocked, {len(blocked_up)} blocked by upstream, {len(completed)} completed"
    if plan_dir is not None:
        _emit_consolidated_blocked_notice(plan_dir, blocked, blocked_up, completed, surviving, msg)
        _log_halt_once(plan_dir, blocked[0], _local_block_rail(plan_dir, blocked[0]) or ap.RAIL_CIRCUIT_BREAKER,
                       "consolidated_blocked", msg)
    return wrap({
        "action": "blocked", "sessions": list(blocked), "blocked_by_upstream": sorted(blocked_up),
        "completed": completed, "surviving_worktrees": surviving, "message": msg,
    })


def _unmet_dep_refusal(sid: str, by_id: dict[str, Any], statuses: dict[str, str], *, auto_mode: bool) -> str | None:
    sess = by_id.get(sid) or {}
    d = sess.get("dispatch") or {}
    deps = d.get("depends_on") or []
    for dep in deps:
        dep_st = statuses.get(dep, "TODO")
        dep_sess = by_id.get(dep) or {}
        is_remediation = bool(dep_sess.get("origin_triage_for") or dep_sess.get("triage_eligible") is False)
        if is_remediation and dep_st not in DONE_STATES:
            return f"refusing to begin {sid}: remediation prerequisite {dep} is {dep_st}, not DONE"
        if auto_mode and dep_st not in DONE_STATES:
            return f"refusing to begin {sid} under --auto: upstream dependency {dep} is {dep_st}, not DONE"
    return None


def begin_auto_guard(
    plan_dir: str | Path, by_id: dict[str, Any], statuses: dict[str, str], sessions: list[str], *, auto_mode: bool = False,
) -> str | None:
    """Enforce remediation/depends_on prerequisites always, plus plan-wide stops & blocked DAG guards under `--auto`."""
    for sid in sessions:
        if (dep_err := _unmet_dep_refusal(sid, by_id, statuses, auto_mode=auto_mode)) is not None:
            return dep_err
    if not auto_mode:
        return None
    manifest = {"sessions": list(by_id.values())}
    if (stop := active_plan_wide_stop(plan_dir, manifest, statuses)) is not None:
        return f"refusing to begin {', '.join(sessions)}: plan-wide stop ({stop['kind']}): {stop['reason']}"
    blocked = [s_id for s_id in by_id if statuses.get(s_id) in TERMINAL_BLOCK]
    if not blocked:
        return None
    blocked_up = compute_blocked_by_upstream(manifest, blocked)
    for sid in sessions:
        if sid in blocked:
            return f"refusing to begin {sid} under --auto: session is BLOCKED"
        if sid in blocked_up:
            return f"refusing to begin {sid} under --auto: blocked by upstream {blocked}"
    return None


def _shared_tree_for_plan(plan_dir: str | Path) -> Path | None:
    pw_state = pwt.load_state(plan_dir)
    if pw_state and pw_state.get("path") and Path(pw_state["path"]).is_dir():
        return Path(pw_state["path"])
    root = wt.repo_root(plan_dir)
    return Path(root) if root and Path(root).is_dir() else None


def _blocked_attempt_key(plan_dir: Path, bsid: str) -> str:
    try:
        co = cp.load_closeout(plan_dir, bsid)
    except (OSError, ValueError):
        co = None
    if isinstance(co, dict):
        return str(co.get("_closeout_digest") or cp.closeout_digest(co))
    return "blocked"


def record_begin_dirty_snapshot(plan_dir: str | Path, sessions: list[str]) -> None:
    """Record baseline dirty-path hashes for non-worktree sessions under the batch lock."""
    pdir = Path(plan_dir)
    if not ap.get_auto_mode(pdir):
        return
    non_wt = [sid for sid in sessions if not wt.member_path(pdir, sid)]
    tree = _shared_tree_for_plan(pdir) if non_wt else None
    if tree is None:
        return
    try:
        snap = ahg.snapshot_dirty_hashes(tree)
    except (OSError, wt.WorktreeError):
        return
    with aps.state_lock(pdir, "run_state.json"):
        cur = aps._load_run_state_strict(pdir)
        snaps = cur.setdefault("begin_dirty_snapshot", {})
        for sid in non_wt:
            snaps[sid] = snap
        rsi.save_state(pdir, cur)


def quarantine_scoped_blocked_session(pdir: Path, bsid: str, tree: Path) -> tuple[bool, str]:
    """Quarantine only `bsid`'s dirty delta relative to its `begin_dirty_snapshot`; preserve pre-existing edits."""
    snaps = sj.get_dict(aps._load_run_state_strict(pdir), "begin_dirty_snapshot") or {}
    baseline = snaps.get(bsid) if isinstance(snaps.get(bsid), dict) else None
    return ahg.quarantine_scoped_blocked_session(pdir, bsid, tree, baseline, ah.quarantine_blocked_session_edits)


def prepare_begin_auto_hygiene(
    plan_dir: str | Path, manifest: dict[str, Any], statuses: dict[str, str], sessions: list[str], *, auto_mode: bool = False,
) -> None:
    """Quarantine edits from any unquarantined non-worktree BLOCKED session at most once per blocked attempt."""
    if not auto_mode or not sessions:
        return
    pdir = Path(plan_dir)
    blocked = [s["id"] for s in manifest.get("sessions", []) if statuses.get(s["id"]) in TERMINAL_BLOCK]
    non_wt_blocked = [bsid for bsid in blocked if not wt.member_path(pdir, bsid)]
    if not non_wt_blocked:
        return
    qmap = dict(sj.get_dict(aps._load_run_state_strict(pdir), "quarantined_blocked_sessions") or {})
    pending = [(bsid, k) for bsid in non_wt_blocked if qmap.get(bsid) != (k := _blocked_attempt_key(pdir, bsid))]
    tree = _shared_tree_for_plan(pdir) if pending else None
    if tree is None:
        return
    for bsid, _key in pending:
        ok, why = quarantine_scoped_blocked_session(pdir, bsid, tree)
        if not ok:
            raise SystemExit(f"refusing to begin {', '.join(sessions)}: could not quarantine blocked session {bsid} edits ({why})")
    with aps.state_lock(pdir, "run_state.json"):
        cur = aps._load_run_state_strict(pdir)
        qcur = cur.setdefault("quarantined_blocked_sessions", {})
        for bsid, key in pending:
            qcur[bsid] = key
        rsi.save_state(pdir, cur)
