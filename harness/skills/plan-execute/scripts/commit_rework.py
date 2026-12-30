"""Bounded commit preflight and rework for isolated members and shared sessions."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Any

import article_block as ab
import auto_policy as ap
import auto_rework as arw
import closeout_pipeline as cp
import commit_preflight as cpf
import manifest_io as mio
import outcomes as outc
import plan_scope as pscope
import rework as rwk
import run_state_io as rsi
import session_recovery as recovery
import ship_state_io as ssio
import stuck_protocol as sp
import untrusted_block as ub
import verify_pass as vp
import worktree as wt
from verify_paths import _feedback_path, _html, _now, _save_state, verify_state_path


def unstage_cleanly(
    repo_path: str | Path | None, paths: list[str] | tuple[str, ...] | None = None, *, isolated: bool = False,
) -> bool:
    """Unstage explicit paths (or full index only in isolated worktrees), preserving disk edits."""
    if not repo_path:
        return False
    p = Path(repo_path)
    if not p.is_dir() or not (p / ".git").exists():
        return False
    explicit = [str(x) for x in (paths or ()) if str(x)]
    if not explicit and not isolated:
        return False
    rc_h, _, _ = wt.git(["rev-parse", "--verify", "--quiet", "HEAD"], p)
    if explicit:
        cmd = (["--literal-pathspecs", "reset", "-q", "--", *explicit] if rc_h == 0
               else ["--literal-pathspecs", "rm", "--cached", "-q", "--ignore-unmatch", "--", *explicit])
    else:
        cmd = ["reset", "-q"] if rc_h == 0 else ["rm", "--cached", "-q", "-r", "--ignore-unmatch", "."]
    rc, _, _ = wt.git(cmd, p)
    return rc == 0


def _load_or_init_state(
    plan_dir: str | Path, manifest: dict[str, Any], session_id: str,
    co: dict[str, Any] | None, vb: dict[str, Any] | None,
) -> dict[str, Any]:
    import verify as vfy  # noqa: PLC0415 — lazy to avoid circular import

    state = ssio.read_json_with_bak(verify_state_path(plan_dir, session_id))
    if isinstance(state, dict):
        if co:
            state["closeout_digest"] = co.get("_closeout_digest")
            state["closeout_persisted_at"] = co.get("_persisted_at")
            state["human_checkpoint_reason"] = co.get("human_checkpoint_reason")
        state["updated_at"] = _now()
        return state
    gates = vfy.compute_gates(plan_dir, manifest, session_id) if vb else []
    return {
        "session_id": session_id, "manifest_digest": mio.manifest_digest(plan_dir),
        "closeout_digest": co.get("_closeout_digest") if co else None,
        "closeout_persisted_at": co.get("_persisted_at") if co else None,
        "gates": [g["name"] for g in gates], "on_fail": (vb or {}).get("on_fail", "rework"),
        "max_rework": int((vb or {}).get("max_rework", 1)), "rework_count": 0,
        "human_checkpoint_reason": co.get("human_checkpoint_reason") if co else None,
        "require_evidence": bool((vb or {}).get("require_evidence")),
        "gate_status": {g["name"]: "pending" for g in gates}, "outcome": None,
        "started_at": _now(), "updated_at": _now(), "failures": {},
    }


def _revert_done_items(
    plan_dir: str | Path, manifest: dict[str, Any], session_id: str, *, target_status: str = "PARTIAL",
) -> None:
    """Keep items in scope non-DONE when commit preflight reworks or halts."""
    html_path = _html(plan_dir)
    if not html_path.is_file():
        return
    statuses = ab.read_all_statuses(html_path.read_text())
    items = (mio.session_by_id(manifest).get(session_id) or {}).get("items") or []
    for iid in items:
        if statuses.get(iid) == "DONE":
            ab.apply_mutation(html_path, iid, status=target_status,
                              note=f"commit preflight {target_status.lower()}: kept non-DONE")


def _write_feedback(
    plan_dir: str | Path, session_id: str, attempt: int, check_id: str,
    redacted_excerpt: str, source: str, stuck: dict[str, Any],
) -> Path:
    fb = _feedback_path(plan_dir, session_id)
    fb.parent.mkdir(parents=True, exist_ok=True)
    halt_tag = f"[{check_id}] {redacted_excerpt}"
    fb.write_text(  # single-writer: per-session verify feedback file
        f"# Verification feedback — {session_id} (attempt {attempt})\n\n"
        f"Commit preflight `[{check_id}]` FAILED ({source}). Fix the cause, then "
        f"this session re-runs and re-verifies.\n\n"
        f"## Commit preflight output (redacted)\n\n{ub.gate_block(halt_tag)}\n"
        + (sp.research_prompt(stuck) if stuck.get("triggered") else "")
    )
    if stuck.get("triggered"):
        rsi.log_event(plan_dir, "stuck_protocol_armed", session_ids=[session_id],
                      gate=f"commit-preflight:{check_id}", signature=stuck["sig"],
                      error_class=stuck["class"], consecutive=stuck["consecutive"])
    return fb


def _resolve_rework_budget(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], *, args: Any = None,
) -> tuple[bool, int, str, dict[str, Any] | None]:
    """Resolve effective rework cap via manual manifest max_rework or --auto breaker."""
    if state.get("on_fail", "rework") != "rework":
        return False, int(state.get("max_rework", 1)), f"on_fail={state.get('on_fail')}", None
    if ap.get_auto_mode(plan_dir, args):
        arw.sync_auto_overrides(plan_dir, args)
        cfg = arw.build_breaker_config(plan_dir, args, session_id=session_id)
        elapsed = ap.clock_elapsed(plan_dir, session_id)
        counts = ap.get_auto_action_counts(plan_dir, session_id)
        state["session_active_elapsed_s"] = elapsed["session_active_elapsed_s"]
        arw.note_session_clock(plan_dir, session_id, elapsed, cfg)
        dec = ap.evaluate_breaker({**elapsed, **counts, "rework_round": state.get("rework_count", 0)}, cfg)
        return dec["action"] != "halt", cfg.max_rework, str(dec["reason"]), dec
    max_rw, cur = int(state.get("max_rework", 1)), int(state.get("rework_count", 0))
    return (False, max_rw, f"rework {cur}/{max_rw} exhausted", None) if cur >= max_rw else (True, max_rw, f"rework {cur + 1}/{max_rw}", None)


def is_clean_nothing_to_commit(repo_path: str | Path, out: str, err: str) -> bool:
    """Return True ONLY when output classifies clean AND the git index is actually empty."""
    if "nothing to commit" not in f"{out}\n{err}".lower():
        return False
    cls = cpf.classify_commit_failure(out, err)
    if cls["hard_stops"] or cls["repairable_checks"] or cls["unrecognized_blocking_lines"]:
        return False
    rc, staged, _ = wt.git(["diff", "--cached", "--name-only"], Path(repo_path))
    return rc == 0 and not staged.strip()


def halted_commit_refusal(session_id: str, state: dict[str, Any] | None) -> dict[str, Any] | None:
    """Reject verification of a halted commit failure until a fresh apply succeeds."""
    if not isinstance(state, dict):
        return None
    failures = state.get("failures") or {}
    if not state.get("commit_preflight_halted") and not (
        state.get("outcome") == "halted" and any(str(k).startswith("commit-preflight:") for k in failures)
    ):
        return None
    return {"action": "halted", "session": session_id, "halted": True,
            "reason": "commit preflight halted; fresh apply with passing preflight and commit required"}


def _resolve_repo_for_preflight(plan_dir: str | Path, cwd: str | Path) -> tuple[Path | None, str | None]:
    """Resolve repo root preserving git errors; only genuine non-git directories return (None, None)."""
    cwd_path = Path(cwd)
    rc, out, err = wt.git(["rev-parse", "--show-toplevel"], cwd_path)
    if rc == 0 and out:
        return Path(out), None
    resolved = cwd_path.resolve()
    has_git_marker = any((p / ".git").exists() for p in (resolved, *resolved.parents))
    err_l = err.lower()
    non_git_msg = ("not a git repository (or any of the parent directories)" in err_l
                   or "not a git repository (or any parent up to mount point " in err_l)
    if not pscope.plan_worktree(plan_dir) and not has_git_marker and rc == 128 and non_git_msg:
        return None, None
    detail = (err or out or f"git rev-parse --show-toplevel exited {rc}").strip()
    return None, detail


def _halt_commit(
    plan_dir: str | Path, manifest: dict[str, Any], session_id: str, state: dict[str, Any],
    *, check_id: str, repairable: bool, gate_name: str, redacted_excerpt: str,
    fb: Path, stuck: dict[str, Any], source: str, reason: str,
    auto_dec: dict[str, Any] | None = None, args: Any = None, isolated: bool = False,
) -> dict[str, Any]:
    state["outcome"] = "halted"
    state["commit_preflight_halted"] = True
    state["halted_closeout_persisted_at"] = state.get("closeout_persisted_at")
    state.pop("preflight_passed", None)
    state.pop("preflight_digest", None)
    state.setdefault("failures", {})[gate_name] = f"[{check_id}] {redacted_excerpt}"
    _save_state(plan_dir, session_id, state)
    _revert_done_items(plan_dir, manifest, session_id, target_status="PARTIAL")
    ab.apply_mutation(_html(plan_dir), session_id, status="BLOCKED", note=reason)
    # A shared dirty checkout could contaminate another session. Leave it stopped.
    info = {**auto_dec, "reason": reason} if auto_dec and isolated and repairable else None
    directive = recovery.verification_stop(plan_dir, session_id, info)
    local = directive.get("next") == "continue_independent"
    if ap.get_auto_mode(plan_dir, args):
        rail_id = (auto_dec or {}).get("rail") or (ap.RAIL_CIRCUIT_BREAKER if repairable else ap.RAIL_UNKNOWN_FAIL_CLOSED)
        rail = ap.SafetyDecision(False, rail_id, reason)
        ap.record_auto_decision(plan_dir, session_id, "circuit_breaker", "halt", arw._BREAKER_OPTS, rail, reason)
        ap.log_auto_halt(plan_dir, session_id, rail.rail, str((auto_dec or {}).get("kind") or check_id), reason)
        arw.pause_clock(plan_dir, session_id if local else None)
    if not local:
        kind = "verification_limit" if directive.get("next") == "report_blocker" else None
        rsi.set_halt(plan_dir, f"{session_id}: {reason}", session_id, kind=kind)
    rsi.release_lock(plan_dir)
    rsi.log_event(plan_dir, "worktree_commit_halted", session_ids=[session_id], check_id=check_id, recovery=directive,
                  gate=gate_name, repairable=repairable, source=source, reason=reason[:200], excerpt=redacted_excerpt[:200])
    outc.write(plan_dir, session_id, resolution=f"commit_halt:{check_id}", result="exhausted", verified=False,
               attempt=int(state.get("rework_count", 0)) + 1, rework_count=int(state.get("rework_count", 0)),
               gates_failed=[gate_name], stuck_armed=bool(stuck.get("triggered")))
    return {"action": "blocked" if local else "halted", "applied": False, "halted": not local, "session": session_id,
            "gate": gate_name, **({"recovery": directive} if directive else {}),
            "check_id": check_id, "repairable": repairable, "reason": reason, "feedback_file": str(fb),
            **({"stuck_protocol": stuck} if stuck.get("triggered") else {})}


def _rework_commit(
    plan_dir: str | Path, manifest: dict[str, Any], session_id: str, state: dict[str, Any],
    *, check_id: str, gate_name: str, redacted_excerpt: str, fb: Path,
    stuck: dict[str, Any], source: str, effective_max: int,
    auto_dec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if auto_dec is not None:
        ap.charge_auto_action(plan_dir, session_id, "rework")
        rail = ap.classify_safety_rail("rework", {})
        ap.record_auto_decision(plan_dir, session_id, "circuit_breaker", "rework", arw._BREAKER_OPTS, rail, str(auto_dec["reason"]))
    state["rework_count"] = int(state.get("rework_count", 0)) + 1
    state["outcome"] = "rework"
    state["commit_preflight_halted"] = False
    state.pop("halted_closeout_persisted_at", None)
    state.pop("preflight_passed", None)
    state.pop("preflight_digest", None)
    state.setdefault("failures", {})[gate_name] = f"[{check_id}] {redacted_excerpt}"
    _save_state(plan_dir, session_id, state)
    _revert_done_items(plan_dir, manifest, session_id, target_status="PARTIAL")
    ab.apply_mutation(_html(plan_dir), session_id, status="PARTIAL",
                      note=f"commit rework {state['rework_count']}/{effective_max}: [{check_id}] failed")
    rsi.release_lock(plan_dir)
    rsi.log_event(plan_dir, "worktree_commit_rework", session_ids=[session_id], check_id=check_id,
                  gate=gate_name, source=source, attempt=state["rework_count"],
                  max_rework=effective_max, excerpt=redacted_excerpt[:200])
    outc.write(plan_dir, session_id, resolution=f"commit_rework:{check_id}", result="rework", verified=False,
               attempt=state["rework_count"], rework_count=state["rework_count"],
               gates_failed=[gate_name], stuck_armed=bool(stuck.get("triggered")))
    try:
        nxt = rwk._escalation_next(plan_dir, session_id)
    except Exception as exc:  # noqa: BLE001 — diagnostics must never break rework
        print(f"escalation: could not derive next rung for {session_id} ({exc})", file=sys.stderr)
        nxt = None
    if nxt:
        fb.write_text(fb.read_text() + (  # single-writer: per-session verify feedback file
            f"\n## Escalation — this attempt runs ABOVE the authored tier\n\n"
            f"{rwk._authored_sentence(nxt)} Next attempt runs at "
            f"`{nxt['ran']['model']}@{nxt['ran']['reasoning'] or 'unset'}` (rung {nxt['rung']}).\n"
        ))
    return {"action": "rework", "applied": False, "rework": True, "session": session_id, "gate": gate_name,
            "check_id": check_id, "repairable": True, "attempt": state["rework_count"], "max_rework": effective_max,
            "feedback_file": str(fb), "reason": f"[{check_id}] {redacted_excerpt}",
            **({"escalation_next": nxt} if nxt else {}),
            **({"stuck_protocol": stuck} if stuck.get("triggered") else {})}


def transition_commit_failure(
    plan_dir: str | Path, manifest: dict[str, Any], session_id: str, *, check_id: str, repairable: bool,
    excerpt: str, worktree_path: str | Path | None = None, source: str = "commit_preflight", args: Any = None,
    unstage_paths: list[str] | tuple[str, ...] | None = None, isolated: bool = False,
) -> dict[str, Any]:
    """Single persistent pre-verification rework-or-halt transition for commit failures."""
    import verify as vfy  # noqa: PLC0415

    cid = str(check_id or "unknown")
    redacted = cpf._bounded_excerpt(excerpt or "commit preflight failed")
    is_repairable = bool(repairable) and cid in cpf.REPAIRABLE_CHECKS and cid not in cpf.HARD_STOP_SET
    if (isolated or any(str(x) for x in (unstage_paths or ()))) and not unstage_cleanly(worktree_path, unstage_paths, isolated=isolated):
        if is_repairable:
            is_repairable, cid = False, "unknown"
            redacted = cpf._bounded_excerpt(f"unstage_cleanly failed after [{check_id or 'unknown'}]: {redacted}")
    gate_name = f"commit-preflight:{cid}"
    co = cp.load_closeout(plan_dir, session_id)
    vb = vfy._resolved_verify(manifest, session_id, plan_dir)
    state = _load_or_init_state(plan_dir, manifest, session_id, co, vb)
    attempt = int(state.get("rework_count", 0)) + 1
    stuck = sp.record_failure(plan_dir, session_id, f"[{cid}] {redacted}")
    fb = _write_feedback(plan_dir, session_id, attempt, cid, redacted, source, stuck)
    if not is_repairable:
        return _halt_commit(plan_dir, manifest, session_id, state, check_id=cid, repairable=False,
                            gate_name=gate_name, redacted_excerpt=redacted, fb=fb, stuck=stuck,
                            source=source, reason=f"commit preflight hard stop [{cid}]: {redacted}", args=args)
    allowed, effective_max, budget_reason, auto_dec = _resolve_rework_budget(plan_dir, session_id, state, args=args)
    if not allowed:
        return _halt_commit(plan_dir, manifest, session_id, state, check_id=cid, repairable=True, isolated=isolated,
                            gate_name=gate_name, redacted_excerpt=redacted, fb=fb, stuck=stuck, source=source,
                            reason=f"commit preflight [{cid}] failed; {budget_reason}", auto_dec=auto_dec, args=args)
    return _rework_commit(plan_dir, manifest, session_id, state, check_id=cid, gate_name=gate_name,
                          redacted_excerpt=redacted, fb=fb, stuck=stuck, source=source,
                          effective_max=effective_max, auto_dec=auto_dec)


def _clear_commit_halt(
    plan_dir: str | Path, manifest: dict[str, Any], session_id: str, st: dict[str, Any],
) -> None:
    import verify as vfy  # noqa: PLC0415

    has_verify = bool(vfy._resolved_verify(manifest, session_id, plan_dir))
    st["commit_preflight_halted"] = False
    st.pop("halted_closeout_persisted_at", None)
    st["failures"] = {k: v for k, v in (st.get("failures") or {}).items() if not str(k).startswith("commit-preflight:")}
    st["outcome"] = "rework" if has_verify else "passed"
    if has_verify:
        st["closeout_persisted_at"] = None
    st["updated_at"] = _now()
    _save_state(plan_dir, session_id, st)


def _settle_member_commit_success(
    plan_dir: str | Path, manifest: dict[str, Any], session_id: str, *, committed: bool,
) -> None:
    import verify as vfy  # noqa: PLC0415

    st = ssio.read_json_with_bak(verify_state_path(plan_dir, session_id))
    if not isinstance(st, dict):
        return
    if halted_commit_refusal(session_id, st):
        if committed:
            _clear_commit_halt(plan_dir, manifest, session_id, st)
        return
    if not vfy._resolved_verify(manifest, session_id, plan_dir) and st.get("outcome") == "rework":
        st["outcome"] = "passed"
        st["updated_at"] = _now()
        _save_state(plan_dir, session_id, st)


def _recover_non_isolated_halt(
    plan_dir: str | Path, manifest: dict[str, Any], session_id: str,
    res: str, items_completed: list[str] | tuple[str, ...] | None, args: Any,
) -> dict[str, Any]:
    if res not in ("DONE", "PARTIAL") and not items_completed:
        return {"status": "noop", "commit": None}
    st = ssio.read_json_with_bak(verify_state_path(plan_dir, session_id))
    if not halted_commit_refusal(session_id, st):
        return {"status": "noop", "commit": None}
    pf = non_isolated_preflight(plan_dir, manifest, session_id, st, args=args, allow_halt_recovery=True)
    return {"status": pf["action"], "payload": pf} if pf is not None else {"status": "noop", "commit": None}


def member_preflight_and_commit(
    plan_dir: str | Path, manifest: dict[str, Any], session: dict[str, Any],
    session_id: str, res: str, *, items_completed: list[str] | tuple[str, ...] | None = None,
    args: Any = None,
) -> dict[str, Any]:
    """Run staged preflight BEFORE commit_member for isolated members; classify full output."""
    if not wt.is_isolated_member(session):
        return _recover_non_isolated_halt(plan_dir, manifest, session_id, res, items_completed, args)
    if res not in ("DONE", "PARTIAL") and not items_completed:
        return {"status": "noop", "commit": None}
    prior_state = ssio.read_json_with_bak(verify_state_path(plan_dir, session_id))
    if isinstance(prior_state, dict) and (refusal := _check_halt_recovery(plan_dir, session_id, prior_state, True, reject_stale_rework=True)[1]):
        return {"status": refusal["action"], "payload": refusal}
    group = wt.group_of(session)
    entry = (wt.load_state(plan_dir, group) or {}).get("members", {}).get(session_id)
    path = Path(entry["path"]) if entry else None
    def _fail(check_id: str, repairable: bool, excerpt: str, wt_path: Path | None, source: str,
              u_paths: list[str] | None = None) -> dict[str, Any]:
        payload = transition_commit_failure(
            plan_dir, manifest, session_id, check_id=check_id, repairable=repairable, excerpt=excerpt,
            worktree_path=wt_path, source=source, args=args, unstage_paths=u_paths, isolated=True)
        return {"status": payload["action"], "payload": payload}

    if not entry or path is None or not path.is_dir():
        return _fail("missing_worktree", False, f"worktree for {session_id} in group {group} is missing or gone ({path})", None, "member_preflight")
    paths, path_err = cpf._discover_changed_paths(path)
    if paths is None:
        cls = cpf.classify_commit_failure("", path_err)
        return _fail(cls["check_id"], False, cls["excerpt"], path, "member_preflight")
    if not paths and items_completed:
        return _fail("missing_evidence", False,
                     f"isolated member {session_id} claimed completed items with no changed paths to commit", path, "member_preflight")
    if paths and not (pf := cpf.run_staged_preflight(path, paths))["ok"]:
        return _fail(pf["check_id"], bool(pf["repairable"]), pf["excerpt"], path, "member_preflight", paths)
    try:
        sha = wt.commit_member(plan_dir, manifest, session_id, f"chore(plan-{group}): {session_id} — {res.lower()}")
    except wt.WorktreeError as exc:
        out, err = getattr(exc, "stdout", ""), getattr(exc, "stderr", "")
        cls = cpf.classify_commit_failure(out, err or ("" if out else str(exc)))
        return _fail(cls["check_id"], bool(cls["repairable"]), cls["excerpt"], path, "commit_member")
    committed = bool(sha)
    if items_completed and not committed:
        return _fail("missing_evidence", False,
                     f"isolated member {session_id} claimed completed items without producing a commit", path, "commit_member")
    if (refusal := halted_commit_refusal(session_id, prior_state)) and not committed:
        return {"status": "halted", "payload": refusal}
    _settle_member_commit_success(plan_dir, manifest, session_id, committed=committed)
    return {"status": "committed" if sha else "noop", "commit": sha}


def _working_tree_digest(repo: Path) -> str | None:
    """Quick sha256 digest of non-_plans working-tree status + binary diff + untracked bytes/links."""
    rc_s, st_out, _ = wt.git(["--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=all", "--no-renames", "-z"], repo, strip=False)
    if rc_s != 0:
        return None
    entries = sorted(e for e in st_out.split("\0") if len(e) >= 4 and not e[3:].startswith("_plans/"))
    rc_d, diff_out, _ = wt.git(["--no-optional-locks", "diff", "--binary", "HEAD", "--", ".", ":(exclude)_plans"], repo, strip=False)
    if rc_d != 0:
        rc1, d1, _ = wt.git(["--no-optional-locks", "diff", "--binary", "--", ".", ":(exclude)_plans"], repo, strip=False)
        rc2, d2, _ = wt.git(["--no-optional-locks", "diff", "--binary", "--cached", "--", ".", ":(exclude)_plans"], repo, strip=False)
        if rc1 != 0 or rc2 != 0:
            return None
        diff_out = f"{d1}\0{d2}"
    h = hashlib.sha256("\0".join(entries).encode("utf-8", errors="replace"))
    h.update(b"\0" + diff_out.encode("utf-8", errors="replace"))
    for e in entries:
        if not e.startswith("?? "):
            continue
        p = repo / e[3:]
        try:
            if os.path.islink(p):
                h.update(b"\0L\0" + e[3:].encode("utf-8", errors="replace") + b"\0" + os.fsencode(os.readlink(p)))
            elif p.is_file():
                h.update(b"\0F\0" + e[3:].encode("utf-8", errors="replace") + b"\0" + p.read_bytes())
            else:
                return None
        except OSError:
            return None
    return h.hexdigest()


def _check_halt_recovery(
    plan_dir: str | Path, session_id: str, state: dict[str, Any], allow_halt_recovery: bool,
    *, reject_stale_rework: bool = False,
) -> tuple[bool, dict[str, Any] | None]:
    refusal = halted_commit_refusal(session_id, state)
    outcome = state.get("outcome")
    if not refusal and not (reject_stale_rework and outcome in ("rework", "halted")):
        return False, None
    if refusal and not allow_halt_recovery:
        return False, refusal
    try:
        co = cp.load_closeout(plan_dir, session_id)
    except (OSError, ValueError):
        co = None
    cur_ts = co.get("_persisted_at") if isinstance(co, dict) else None
    seen_ts = (state.get("halted_closeout_persisted_at") if refusal or outcome == "halted" else None) or state.get("closeout_persisted_at")
    if not cur_ts or (seen_ts is not None and cur_ts == seen_ts):
        if refusal:
            return False, refusal
        if outcome == "rework":
            return False, {**(vp.stale_closeout(session_id, state, co, strict=True) or {}), "applied": False}
        return False, {"action": "halted", "applied": False, "session": session_id, "halted": True,
                       "reason": "session halted; fresh closeout required before retry"}
    return bool(refusal), None


def non_isolated_preflight(
    plan_dir: str | Path, manifest: dict[str, Any], session_id: str,
    state: dict[str, Any], *, dry_run: bool = False, args: Any = None,
    allow_halt_recovery: bool = False,
) -> dict[str, Any] | None:
    """Run staged preflight ahead of reviews and argv gates for non-isolated sessions."""
    recovering, refusal = _check_halt_recovery(plan_dir, session_id, state, allow_halt_recovery)
    if refusal is not None:
        return refusal
    if not recovering and dry_run:
        return None
    sess = mio.session_by_id(manifest).get(session_id) or {}
    if wt.is_isolated_member(sess):
        return None
    cl = pscope.claim(plan_dir)
    if cl.get("path") and not Path(cl["path"]).is_dir():
        return transition_commit_failure(
            plan_dir, manifest, session_id, check_id="missing_worktree", repairable=False,
            excerpt=f"plan worktree {cl['path']} is missing", worktree_path=None, source="verify_preflight", args=args)
    cwd = pscope.plan_worktree(plan_dir) or str(pscope.project_root(plan_dir))
    repo, repo_err = _resolve_repo_for_preflight(plan_dir, cwd)
    if repo_err is not None:
        cls = cpf.classify_commit_failure("", repo_err)
        return transition_commit_failure(
            plan_dir, manifest, session_id, check_id=cls["check_id"], repairable=False,
            excerpt=cls["excerpt"], worktree_path=None, source="verify_preflight", args=args)
    if not repo:
        return halted_commit_refusal(session_id, state) if recovering else None
    digest = _working_tree_digest(repo)
    if not recovering and state.get("preflight_passed") and digest and state.get("preflight_digest") == digest:
        return None
    pf = cpf.run_staged_preflight(repo)
    if pf["ok"]:
        if recovering:
            if not pf.get("checked_paths"):
                return halted_commit_refusal(session_id, state)
            _clear_commit_halt(plan_dir, manifest, session_id, state)
        elif pf.get("checked_paths") and digest:
            state["preflight_passed"] = True
            state["preflight_digest"] = digest
            _save_state(plan_dir, session_id, state)
        return None
    return transition_commit_failure(
        plan_dir, manifest, session_id, check_id=pf["check_id"], repairable=bool(pf["repairable"]),
        excerpt=pf["excerpt"], worktree_path=None, source="verify_preflight", args=args)
