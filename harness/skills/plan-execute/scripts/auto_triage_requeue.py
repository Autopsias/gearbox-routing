"""Audited BLOCKED->TODO recovery helper for `plan_mutate.requeue_blocked_for_triage` (DR-01)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
from typing import Any

import auto_dispatch as ad
import auto_policy_state as aps
import run_state_io as rsi
import safe_json as sj
import worktree as wt

VERIFY_STATE_DIR = "_verify_state"
MAX_SESSION_TRIAGES = 1
MAX_PLAN_TRIAGES = 3
_ARCHIVE_RE = re.compile(r"^r(\d+)\.")


def _next_archive_version(plan_dir: Path, session_id: str) -> int:
    used = [0]
    for d in ("_closeouts", VERIFY_STATE_DIR):
        dp = plan_dir / d
        if not dp.is_dir():
            continue
        for f in dp.iterdir():
            if f.name.startswith(session_id + "."):
                m = _ARCHIVE_RE.match(f.name[len(session_id) + 1:])
                if m:
                    used.append(int(m.group(1)))
    return max(used) + 1


def _archive_for_triage(plan_dir: Path, session_id: str) -> tuple[list[str], list[tuple[Path, Path]]]:
    ver = _next_archive_version(plan_dir, session_id)
    moved: list[str] = []
    pairs: list[tuple[Path, Path]] = []
    for d in ("_closeouts", VERIFY_STATE_DIR):
        dp = plan_dir / d
        if not dp.is_dir():
            continue
        for f in sorted(dp.iterdir()):
            if not f.is_file() or not f.name.startswith(session_id + "."):
                continue
            rest = f.name[len(session_id) + 1:]
            if _ARCHIVE_RE.match(rest):
                continue
            dst = sj.resolve_inside(dp, f"{session_id}.r{ver}.{rest}")
            f.rename(dst)  # single-writer: per-session archive after batch lock release
            moved.append(f"{d}/{dst.name}")
            pairs.append((f, dst))
    return moved, pairs


def _rollback_archive(pairs: list[tuple[Path, Path]]) -> None:
    for src, dst in reversed(pairs):
        if dst.exists() and not src.exists():
            dst.rename(src)  # single-writer: rollback per-session archive after batch lock release


def _clear_local_block(plan_dir: Path, session_id: str, new_depth: int) -> None:
    with aps.state_lock(plan_dir, "run_state.json"):
        st = aps._load_run_state_strict(plan_dir)
        (st.get("local_blocks") or {}).pop(session_id, None)
        (st.get("quarantined_blocked_sessions") or {}).pop(session_id, None)
        (st.get("begin_dirty_snapshot") or {}).pop(session_id, None)
        tb = st.setdefault("auto_triage", {"plan_count": 0, "sessions": {}})
        sess = tb.setdefault("sessions", {}).setdefault(session_id, {"count": 0, "depth": 0})
        sess["depth"] = new_depth
        sess["active_dispatch"] = False
        rsi.save_state(plan_dir, st)


def _assert_no_rail2_verify_stop(pm: Any, plan_dir: Path, sid: str) -> None:
    vpath = sj.resolve_inside(plan_dir / VERIFY_STATE_DIR, f"{sid}.json")
    if not (vpath.exists() or vpath.is_symlink()):
        return
    try:
        vdata = sj.load_dict(vpath.read_bytes())
    except OSError as exc:
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: unreadable verify state for {sid}: {exc}") from exc
    if vdata is None:
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: corrupt verify state for {sid}")
    if vdata.get("on_box_review") or ad.find_rail2_in_verify_state(vdata) is not None:
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: {sid} has an active Rail-2 or on-box verify stop")


def _validate_requeue_safety(pm: Any, pdir: Path, sid: str, orig: dict[str, Any]) -> int:
    st = aps._load_run_state_strict(pdir)
    if (sj.get_dict(st, "halt") or {}).get("set"):
        raise pm.MutationError("refusing requeue_blocked_for_triage: plan is globally halted")
    if orig.get("triage_eligible") is False or orig.get("origin_triage_for"):
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: {sid} is triage-ineligible")
    if int(orig.get("triage_depth", 0) or 0) >= MAX_SESSION_TRIAGES:
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: {sid} exceeded triage_depth cap")
    tb = sj.get_dict(st, "auto_triage") or {}
    s_rec = (sj.get_dict(tb, "sessions") or {}).get(sid) or {}
    if s_rec.get("active_dispatch") is not True or s_rec.get("last_verdict") != "auto-triage":
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: no active auto-triage dispatch for {sid}")
    cur_depth = int(s_rec.get("depth", 0))
    if cur_depth >= MAX_SESSION_TRIAGES or int(s_rec.get("count", 0)) > MAX_SESSION_TRIAGES:
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: {sid} reached per-session triage cap ({MAX_SESSION_TRIAGES})")
    if int(tb.get("plan_count", 0)) > MAX_PLAN_TRIAGES:
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: plan triage cap exceeded ({MAX_PLAN_TRIAGES})")
    _assert_no_rail2_verify_stop(pm, pdir, sid)
    return cur_depth + 1


def _quarantine_non_worktree_edits(pm: Any, pdir: Path, sid: str) -> None:
    """Quarantine dirty/untracked delta of a non-worktree BLOCKED session before requeue."""
    if wt.member_path(pdir, sid):
        return
    st = aps._load_run_state_strict(pdir)
    qmap = sj.get_dict(st, "quarantined_blocked_sessions") or {}
    if qmap.get(sid) == ad._blocked_attempt_key(pdir, sid):
        return
    tree = ad._shared_tree_for_plan(pdir)
    if tree is None:
        return
    try:
        ok, why = ad.quarantine_scoped_blocked_session(pdir, sid, tree)
    except Exception as exc:  # noqa: BLE001 — fail closed on quarantine error
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: quarantine failed for {sid}: {exc}") from exc
    if not ok:
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: could not quarantine blocked session {sid} edits ({why})")


def _apply_amend(orig: dict[str, Any], prompt: str | None, depends_on: list[str] | None, model: str | None, reasoning: str | None) -> None:
    if prompt is not None:
        orig["prompt"] = prompt
    if depends_on is not None:
        orig.setdefault("dispatch", {})["depends_on"] = list(depends_on)
    if model is not None:
        orig["model"] = model
    if reasoning is not None:
        orig["reasoning"] = reasoning


def _attach_remediation(pm: Any, after: dict[str, Any], by_id: dict[str, Any], orig: dict[str, Any], sid: str, remediation: dict[str, Any]) -> tuple[str, dict[str, str]]:
    rem_sid = str(remediation.get("sid") or "")
    if not rem_sid or rem_sid in by_id:
        raise pm.MutationError(f"invalid or duplicate remediation session id: {rem_sid!r}")
    parsed_new = [pm.parse_new_item(n) for n in (remediation.get("new_items") or ())]
    item_ids = pm._validated_item_ids(
        after, sid=rem_sid, items=remediation.get("items") or (),
        parsed_new=parsed_new, depends_on=remediation.get("depends_on") or (),
    )
    tc = remediation.get("task_class") or ("agentic_build" if not remediation.get("model") else None)
    m_val, r_val = pm.sess_help.resolve_model_pair(after, remediation.get("model"), remediation.get("reasoning"), tc)
    rem_sess = pm._new_session(
        sid=rem_sid, title=str(remediation.get("title") or f"Remediate {sid}"), model=m_val,
        item_ids=item_ids, prompt=remediation.get("prompt"), reasoning=r_val,
        human_summary=remediation.get("human_summary"), depends_on=remediation.get("depends_on") or (),
        gates=remediation.get("gates") or (), parallel_group=remediation.get("parallel_group"),
        require_evidence=bool(remediation.get("require_evidence", False)), task_class=tc,
    )
    rem_sess["triage_eligible"] = False
    rem_sess["triage_depth"] = 1
    rem_sess["origin_triage_for"] = sid
    after["items"].extend(parsed_new)
    after["sessions"].append(rem_sess)
    pm.attach_to_infographic(after, [n["id"] for n in parsed_new], remediation.get("infographic_group"), session_id=rem_sid)
    deps = list(orig.setdefault("dispatch", {}).get("depends_on") or [])
    if rem_sid not in deps:
        deps.append(rem_sid)
    orig["dispatch"]["depends_on"] = deps
    return rem_sid, {rem_sid: "TODO", **{n["id"]: "TODO" for n in parsed_new}}


def requeue_blocked_for_triage_impl(
    plan_dir: str | Path, sid: str, *, mode: str = "amend-session",
    prompt: str | None = None, depends_on: list[str] | None = None,
    model: str | None = None, reasoning: str | None = None,
    remediation: dict[str, Any] | None = None, allow_builder_drift: bool = False,
) -> dict[str, Any]:
    """Audited BLOCKED->TODO recovery: archive prior closeout, apply amend or remediation prereq."""
    import plan_mutate as pm  # noqa: PLC0415

    pdir = Path(plan_dir)
    if mode not in ("amend-session", "add-session"):
        raise pm.MutationError(f"unsupported triage requeue mode: {mode!r}")
    if rsi.lock_holder(pdir) is not None:
        raise pm.MutationError("refusing requeue_blocked_for_triage: batch lock is still held")
    if pm._statuses(pdir).get(sid) != "BLOCKED":
        raise pm.MutationError(f"refusing requeue_blocked_for_triage: {sid} is not BLOCKED")
    spec = pm.load_spec(pdir)
    after = copy.deepcopy(spec)
    by_id = {s["id"]: s for s in after["sessions"]}
    if sid not in by_id:
        raise pm.MutationError(f"unknown session {sid!r}")
    orig = by_id[sid]
    new_depth = _validate_requeue_safety(pm, pdir, sid, orig)
    orig["triage_depth"] = new_depth
    touched, rem_sid, expected = [sid], None, {sid: "TODO"}
    if mode == "amend-session":
        _apply_amend(orig, prompt, depends_on, model, reasoning)
    else:
        rem_sid, rem_expected = _attach_remediation(pm, after, by_id, orig, sid, remediation or {})
        touched.append(rem_sid)
        expected.update(rem_expected)
    _quarantine_non_worktree_edits(pm, pdir, sid)
    archived, pairs = _archive_for_triage(pdir, sid)
    try:
        res = pm._run(
            pdir, spec, after, op="requeue-blocked-for-triage", session=sid,
            summary=f"requeued {sid} via {mode}" + (f" (prereq {rem_sid})" if rem_sid else ""),
            touched_sessions=touched, status_ops=[(sid, "TODO", f"requeued after auto-triage (depth {new_depth})")],
            expected=expected, allow_builder_drift=allow_builder_drift,
        )
    except Exception:
        _rollback_archive(pairs)
        raise
    _clear_local_block(pdir, sid, new_depth)
    rsi.log_event(
        pdir, "auto_triage_requeued", session_ids=touched, mode=mode,
        remediation_session=rem_sid, triage_depth=new_depth, archived=archived,
    )
    return {**res, "mode": mode, "remediation_session": rem_sid, "triage_depth": new_depth, "archived": archived}


def run_requeue_cli(plan_dir: str | Path, args: Any) -> dict[str, Any]:
    """CLI adapter for `run.py requeue-blocked-for-triage`."""
    import plan_mutate as pm  # noqa: PLC0415

    deps: list[str] | None = None
    if getattr(args, "depends_on", None) is not None:
        deps = [p.strip() for chunk in args.depends_on for p in chunk.split(",") if p.strip()]
    remediation: dict[str, Any] | None = None
    raw_rem = getattr(args, "remediation_json", None)
    if raw_rem is not None:
        text = Path(raw_rem[1:]).read_text(encoding="utf-8") if raw_rem.startswith("@") else raw_rem
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise pm.MutationError(f"invalid --remediation-json: {exc}") from exc
        if not isinstance(parsed, dict):
            raise pm.MutationError("--remediation-json must be a JSON object")
        remediation = parsed
    return pm.requeue_blocked_for_triage(
        plan_dir, args.session, mode=args.mode, prompt=args.prompt, depends_on=deps,
        model=args.model, reasoning=args.reasoning, remediation=remediation,
        allow_builder_drift=bool(getattr(args, "allow_builder_drift", False)),
    )
