"""`mark-done`: record a session the orchestrator ran BY HAND as DONE (or WONTFIX).

Before this command the only route was calling `article_block.apply_mutation` from a
Python REPL (DOING first, then DONE), which skipped every gate. This does the same
two writes, but it refuses when a gate is still owed:

  * an open on-box verifier park, or a verify gate that has not passed;
  * a human checkpoint: the session is parked at AWAITS_REVIEW, or its manifest
    entry asks for one and it has not run.

`--force` with `--reason` goes past those refusals. The reason and the commit are
written onto the session card, and into run.ndjson as a `mark_done` event, so the
bypass is never silent.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import article_block as ab
import auto_rework as arw
import done_commit as dc
import llm_review_accept as lra
import manifest_io as mio
import rework
import run_state_io as rsi
import structural_gate as sg
import verifier_park as vpk

TARGETS = ("DONE", "WONTFIX")
# Statuses a hand-run session may be moved from. DONE/WONTFIX are handled apart
# (idempotent no-op / refusal); AWAITS_REVIEW is a checkpoint and is refused.
_OPEN = ("TODO", "DOING", "PARTIAL", "BLOCKED", "DEFERRED")
_SHA = re.compile(r"^[0-9a-f]{7,40}$")


def _owed(plan_dir, session_id, session, status):
    """Gates still owed, as a list of plain sentences. Empty means none."""
    owed = []
    parked = vpk.pending_park(plan_dir, session_id)
    if parked:
        owed.append(f"its verify gate `{parked['gate']}` is parked for on-box review")
    gate = vpk.pending_gate(plan_dir, session_id)
    if gate:
        owed.append(f"its verify gate `{gate}` has not passed")
    if status == "AWAITS_REVIEW":
        owed.append("it is parked at AWAITS_REVIEW (a human checkpoint is open)")
    elif status == "TODO" and (session.get("dispatch") or {}).get("requires_human_checkpoint"):
        owed.append("its manifest entry requires a human checkpoint before it runs")
    return owed


def _force_accepts(plan_dir, session_id, reason):
    """(entries written, not recorded): the open findings of every review gate forced past,
    written as exact owner accepts (r-01). Only gates whose LATEST gate_status
    is "failed" -- the engine can hold two at once -- so a parked or never-run gate, a
    checkpoint or a non-review gate writes nothing, even with an old ledger on disk."""
    status = vpk._verify_state(plan_dir, session_id).get("gate_status")
    failed = [g for g, s in status.items() if s == "failed"] if isinstance(status, dict) else []
    if not failed or not vpk.pending_gate(plan_dir, session_id):
        return [], []
    import auto_accept_open as aao  # noqa: PLC0415 -- heavy, and only a forced DONE needs it
    import land_pr_carry as lpc  # noqa: PLC0415
    import shipping as shp  # noqa: PLC0415
    import verify as vfy  # noqa: PLC0415
    try:
        gates = vfy.compute_gates(plan_dir, mio.load_manifest(plan_dir), session_id)
    except shp.StepResolveError as e:
        return [], [{"gate": g, "why": f"gate not resolvable, no accept written: {e}"} for g in failed]
    entries, missing = [], []
    for gate in failed:
        g = aao.gate_by_name(gates, gate) or {}
        # Only a gate whose argv RUNS llm_review_gate.py as its script: a py_compile of it is no review.
        if g.get("kind") != "argv" or not lpc._is_llm_review_argv(g.get("argv")):
            continue
        # A canary gate names its level inside a shell string, where _gate_ledger cannot read it. Hand it
        # the flag HERE only: teaching the shared lookup would also widen what --auto may accept.
        argv = [str(a) for a in g["argv"]]
        level = re.search(r"--level[ =](low|medium|high)\b", " ".join(argv))
        ledger = aao._gate_ledger(plan_dir, session_id, gate,
                                  [{**g, "argv": [*argv, "--level", level[1]]}] if level else gates)
        if ledger is None:
            missing.append({"gate": gate, "why": "no review ledger found, no accept written"})
        # the LATEST wording a reviewer gave each finding is what the owner forced past (r-02)
        rows = [{**r, "summary": r.get("reported_summary") or r.get("summary"),
                 "severity": r.get("reported_severity") or r.get("severity")}
                for r in ledger or []]
        got, miss = lra.forced_entries(rows, reason)
        entries += got
        missing += miss
    return lra.merge_accepts(plan_dir, session_id, entries), missing


def _commit_problem(plan_dir, sha):
    """Why `sha` is not usable, or None. A plan dir outside a git repo skips the lookup."""
    if not _SHA.match(sha or ""):
        return f"--commit {sha!r} is not a hex commit id (7 to 40 characters)"
    cwd = str(Path(plan_dir).resolve())
    try:
        inside = subprocess.run(["git", "-C", cwd, "rev-parse", "--is-inside-work-tree"],
                                capture_output=True, text=True, timeout=30)
        if inside.returncode != 0:
            return None
        found = subprocess.run(["git", "-C", cwd, "cat-file", "-e", f"{sha}^{{commit}}"],
                               capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return None if found.returncode == 0 else f"commit {sha} does not exist in this repository"


def build_note(sha, note, status, forced_past, force_reason):
    parts = [f"hand-run by the orchestrator; marked {status}; commit {sha}"]
    if note:
        parts.append(note.strip())
    if forced_past:
        parts.append(f"FORCED past: {'; '.join(forced_past)}. Reason: {force_reason}")
    return ". ".join(parts)


def mark_done(plan_dir, session_id, sha, note=None, status="DONE", force=False, reason=None):
    """Write DOING then `status` to PLAN.html. Returns the result dict, or raises SystemExit
    when a refusal applies. The caller runs the structural gate and logs the event."""
    html = Path(plan_dir) / "PLAN.html"
    if status not in TARGETS:
        raise SystemExit(f"refusing to mark {session_id}: --status must be DONE or WONTFIX")
    if force and not (reason or "").strip():
        raise SystemExit("refusing: --force needs --reason TEXT (it is written onto the session card)")
    if reason and not force:
        raise SystemExit("refusing: --reason only goes with --force")
    session = mio.session_by_id(mio.load_manifest(plan_dir)).get(session_id)
    if session is None:
        raise SystemExit(f"unknown session {session_id!r}")
    problem = _commit_problem(plan_dir, sha)
    if problem:
        raise SystemExit(f"refusing to mark {session_id}: {problem}")

    current = ab.read_all_statuses(html.read_text()).get(session_id, "TODO")
    if current == status:
        return {"marked": False, "session": session_id, "status": status, "already": True,
                "message": f"{session_id} is already {status}: nothing to do"}
    if current in TARGETS:
        raise SystemExit(
            f"refusing to mark {session_id} {status}: it is already {current}. To re-run it use "
            "`redispatch --reason ...`; to change a finished session use `retire-session`.")
    if current not in _OPEN and current != "AWAITS_REVIEW":
        raise SystemExit(f"refusing to mark {session_id}: unexpected status {current}")

    owed = _owed(plan_dir, session_id, session, current)
    if owed and not force:
        raise SystemExit(
            f"refusing to mark {session_id} {status}: " + "; ".join(owed) + ". A hand-run session "
            "does not skip a gate. Finish the gate (`verify-begin --resume`, or `ack-checkpoint` "
            "for a finished session at a checkpoint), or go past it on purpose with "
            "`--force --reason TEXT`.")
    forced_past = owed if force else []
    final_note = build_note(sha, note, status, forced_past, reason)
    # BEFORE the status writes: a failed accept write leaves the session open to re-run.
    written, not_recorded = (_force_accepts(plan_dir, session_id, reason)
                             if forced_past and status == "DONE" else ([], []))
    if current != "DOING":
        ab.apply_mutation(html, session_id, status="DOING", note=f"hand-run by the orchestrator; commit {sha}")
    ab.apply_mutation(html, session_id, status=status, note=final_note)
    arw.pause_clock(plan_dir, session_id)
    rsi.release_lock_if_batch_settled(plan_dir, ab.read_all_statuses(html.read_text()))
    settled = rework.settle_empty_surface(plan_dir, session_id, reason) if force else False
    return {"marked": True, "session": session_id, "status": status, "from": current,
            "commit": sha, "forced_past": forced_past, "note": final_note,
            **({"accepted_written": written, "not_recorded": not_recorded} if force else {}),
            **({"settled_empty_surface": True} if settled else {})}


def run_cmd(plan_dir, args, plan_url=None):
    """The CLI entry: halt guard, the two writes, the event, the structural gate, the commit sweep."""
    if rsi.is_halted(plan_dir):
        halt = rsi.load_state(plan_dir).get("halt", {})
        raise SystemExit(f"refusing to mark {args.session} {args.status}: this plan is HALTED: "
                         f"{halt.get('reason') or '(no reason recorded)'}. "
                         f"Fix the cause, then run.py clear-halt {plan_dir}")
    result = mark_done(plan_dir, args.session, args.commit, args.note, args.status, args.force, args.reason)
    halted = False
    if result["marked"]:
        rsi.log_event(plan_dir, "mark_done", session_ids=[args.session], status=args.status,
                      commit=args.commit, forced_past=result["forced_past"], reason=args.reason,
                      accepted_written=len(result.get("accepted_written") or []))
        result["structural_gate"] = sg.run_gate(plan_dir, {args.session: args.status})
        if result["structural_gate"]["status"] == "failed":
            rsi.set_halt(plan_dir, f"{args.session}: mark-done structural gate failed", args.session)
            result["halted"] = halted = True
        elif args.status == "DONE":
            result = dc.attach(plan_dir, result)
    if plan_url:
        result = {**result, "plan_url": plan_url(plan_dir)}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if halted:
        sys.exit(1)
