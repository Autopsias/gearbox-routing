#!/usr/bin/env python3
"""What happens when a gate fails: rework, escalate, or halt.

Split out of verify.py, which had grown 71 lines past its size baseline. This is
the decision layer — given a failed gate, work out whether the session climbs a
rung, reworks at the same rung, or stops and asks a human. verify.py keeps the
running of gates; this file keeps the verdict.

The on-disk state helpers come from verify_paths so nothing here imports
verify.py back.
"""
import json
import re
import sys as _sys
from pathlib import Path

import article_block as ab
import auto_rework as arw
import escalation as esca
import halt_clears
import manifest_io as mio
import outcomes as outc
import rework_notes as rwn
import route_at_dispatch as rad
import run_state_io as rsi
import safe_json as sj
import session_recovery as recovery
import stuck_council as sc
import stuck_protocol as sp
import untrusted_block as ub
import verify_hold as vh
from verify_pass import GATE_ACCEPTED, GATE_PASSED
from verify_paths import (GATE_FAILED, _feedback_path, _html, _save_state,
                          verify_state_path)

# --------------------------------------------------------------------------
# Fail → rework or halt
# --------------------------------------------------------------------------
def _escalation_descriptor(plan_dir, session_id, steps=None):
    """The rung `begin` would compute for this session RIGHT NOW, or None.

    `steps` overrides the derived climb — used by the halt path, which must name
    the rung the attempt that JUST FAILED ran on, not the one a further attempt
    would have used."""
    import run as _run  # noqa: PLC0415 — lazy: run.py imports verify.py

    manifest = mio.load_manifest(plan_dir)
    session = mio.session_by_id(manifest).get(session_id)
    if not session:
        return None
    session = rad.effective_session(plan_dir, manifest, session)  # v8: the frozen cell
    # The LANE, not the run-level dial: verify has no `--harness` flag, so it
    # recovers the lane from the session's own dispatch history plus the same
    # pre-pass rules `begin` applies. The event read is the LAST
    # `dispatch_started` (see `_dispatch_lane`, run.py) — deliberately NOT
    # `codex_dispatch`: run.py:1017 records that keying off the mere PRESENCE of
    # a `codex_dispatch` event is what pinned the lane to codex forever, so a
    # later edit "aligning" this code to the old wording would reintroduce it.
    provider, ssot_text = _run._load_routing()
    lane = _run._dispatch_lane(session, provider or "anthropic", ssot_text,
                               plan_dir=plan_dir)
    # THE CELL THE CLIMB STARTS FROM is lane-specific (ESC-03): on the codex lane
    # it is the RESOLVED (codex_model, codex_effort) pair, because the manifest's
    # own `model` may be a Claude token translation turned into a gpt-5.6 model —
    # and the openai ladder cannot be walked from `sonnet`. Resolved through the
    # SAME single translation surface `begin` uses, so the rung announced here and
    # the rung dispatched there are the same rung. A session that no longer
    # resolves simply gets no announcement (the dispatcher will block it loudly,
    # which is the right place for that error to appear).
    if lane == "codex":
        try:
            model, reasoning = _run._resolve_codex_dispatch(
                session.get("model"), session.get("reasoning"), ssot_text,
                task_class=(session.get("task_class") or "").strip().lower() or None,
            )
        except _run.UnroutableCodexSession:
            return None
    else:
        esc_provider = rad.escalation_provider(plan_dir, manifest, session_id, lane)
        raw_model = (session.get("model") or "").strip() or None
        model = raw_model if esc_provider == "google" else _run._normalize_model(raw_model)
        reasoning = _run._reasoning_tier(session.get("reasoning"))
    return _run._escalation_descriptor(
        plan_dir, manifest, session, model, reasoning, steps=steps, lane=lane,
    )


def _escalation_next(plan_dir, session_id):
    """`{authored, ran, rung}` for the next dispatch when it will run ABOVE the
    authored cell, else None.

    Whether the climb will actually BIND is decided by the same
    `run._escalation_descriptor` the dispatcher calls, which flattens a
    non-binding climb to rung 0 — a session pinned to a functional Claude agent
    therefore yields None here and is never told it escalated when it did not. A
    codex-lane session DOES climb since ESC-03, and is announced with the rung it
    will actually run (its gpt-5.6 cell, not its manifest token)."""
    desc = _escalation_descriptor(plan_dir, session_id)
    if not desc or desc["rung"] == 0:
        return None
    # `authored` is the ladder's BASE RUNG — the cell this session resolves to on
    # its own lane. On the Claude lane that equals the manifest token, so the two
    # were used interchangeably. On the codex lane they are NOT the same: a
    # session the manifest authors as `Opus`@`high` resolves to a gpt-5.6 cell,
    # and calling that "what the plan authored" tells the subagent it was
    # authored as a model no human ever wrote down. Carry the manifest's own
    # declaration alongside, so the note can say both without inventing either.
    session = mio.session_by_id(mio.load_manifest(plan_dir)).get(session_id) or {}
    return {"authored": desc["authored"], "ran": desc["ran"], "rung": desc["rung"],
            "model_ran_source": desc["model_ran_source"],
            "declared": {"model": session.get("model"),
                         "reasoning": session.get("reasoning")}}


def _authored_sentence(nxt):
    """The opening sentence of the escalation note, true on BOTH lanes.

    The base rung and the manifest's own token coincide on the Claude lane and
    diverge on the codex lane (see `_escalation_next`). When they diverge, say
    both rather than picking one — claiming the plan authored a gpt-5.6 cell is
    false, and hiding the base rung leaves the raise unexplained.
    """
    base = f"`{nxt['authored']['model']}@{nxt['authored']['reasoning'] or 'unset'}`"
    dm, dr = nxt.get("declared", {}).get("model"), nxt.get("declared", {}).get("reasoning")
    declared = f"`{dm}@{dr or 'unset'}`" if dm else None
    if not declared:
        return f"The plan named no model; its class default is {base}."
    if declared.lower() == base.lower():
        return f"The plan authored this session as {base}."
    return (f"The plan authored this session as {declared}, which resolves on this "
            f"session's lane to {base} — the base rung of the ladder below.")


def _escalation_status(plan_dir, session_id):
    """One line naming the rung this session ACTUALLY REACHED and the rungs above
    it that the exhausted rework budget never bought. "" when the session never
    escalated at all (pre-v6 manifest, opt-out, unpinned model, or a budget that
    ran out before the climb ever armed).

    The position comes from `escalation.last_climb` — what `begin` RECORDED at
    dispatch, not a re-derivation. Re-deriving it here answered a different
    question: by halt time the failure counters have moved past the attempt that
    just failed, and when that final failure carried a DIFFERENT signature from
    the streak that drove the climb, the streak has already reset — so the brief
    named a lower rung than the one that ran and listed rungs that WERE tried as
    untried.

    `last_climb`, not `last_rung`, so a REFUSED rung is still described. Feeding
    the climb back through `escalation.compute` re-applies the refusal step-down,
    which lands the reported rung back on what actually ran AND populates
    `refused_skipped` — so the brief can say "every escalated rung was refused"
    where that is the truth, instead of falling silent because the refusal had
    pushed the recorded rung back to 0."""
    return esca.brief_line(
        _escalation_descriptor(plan_dir, session_id,
                               steps=esca.last_climb(plan_dir, session_id))
    )


_CONVERGENCE = re.compile(
    r"convergence: attempt=(?P<attempt>\d+) prior_fixed=\d+ prior_open=(?P<open>\d+) "
    r"new_in_delta=(?P<delta>\d+) new_outside=(?P<outside>\d+)")


def _indeterminate(plan_dir, session_id, state, gate, excerpt):
    """The gate COULD NOT DECIDE. Leave it pending and charge nobody.

    A review gate that times out or returns no parseable block exits its declared
    `indeterminate_exit` (2). That is neither a pass nor a finding: nothing was
    reviewed. Recording it as a failed rework charged the AGENT's budget for the
    harness's own timeout -- measured on s13: the reviewer exceeded
    600s twice on a 21-file surface, the session halted at 2/2 "exhausted", and
    not one finding had been raised. The feedback file carries the reason so the
    operator can raise the timeout FROM A MEASUREMENT or run the reviewer by
    hand; `verify-begin --resume` then re-runs this gate with the budget intact.
    """
    fb = _feedback_path(plan_dir, session_id)
    fb.parent.mkdir(parents=True, exist_ok=True)
    fb.write_text(
        f"# Verification INDETERMINATE — {session_id}\n\n"
        f"Gate `{gate}` could not decide (its declared indeterminate exit). This is NOT a "
        f"finding and was NOT charged as a rework attempt "
        f"(rework {state['rework_count']}/{state['max_rework']} unchanged). The gate stays "
        f"pending: fix the cause below, then `verify-begin --resume` re-runs it.\n\n"
        f"## Gate output (redacted, tail)\n\n{ub.gate_block(excerpt)}\n"
    )
    # STILL a failure for the STUCK protocol, just not for the BUDGET. Charging
    # nothing was right; recording nothing was not -- `sp.record_failure` has one
    # caller (`_gate_failed`), so routing every declared indeterminate here made
    # `_indeterminate_signature` unreachable in production and a gate that times
    # out forever could never arm. Measured on s04: two 900s timeouts
    # on a 5,543-line surface, nothing armed, nothing suggested splitting it.
    stuck = sp.record_failure(plan_dir, session_id, excerpt)
    if stuck["triggered"]:
        # ARMED but SILENT is the same defect as not arming at all. `_gate_failed`
        # appends the research pass to the feedback the re-dispatch reads and logs
        # `stuck_protocol_armed`; discarding this return here meant a gate that
        # could not decide twice armed nothing an operator or a re-dispatch could
        # see -- while SKILL.md and verify-gates.md promised the opposite.
        fb.write_text(fb.read_text() + sp.research_prompt(stuck))
        rsi.log_event(plan_dir, "stuck_protocol_armed", session_ids=[session_id],
                      gate=gate, signature=stuck["sig"], error_class=stuck["class"],
                      consecutive=stuck["consecutive"])
    _save_state(plan_dir, session_id, state)          # gate_status[gate] stays pending
    ab.apply_mutation(_html(plan_dir), session_id, status="PARTIAL",
                      note=f"verify gate {gate} INDETERMINATE — not charged; re-run verify")
    rsi.log_event(plan_dir, "verify_indeterminate", session_ids=[session_id], gate=gate,
                  rework_count=state["rework_count"], max_rework=state["max_rework"])
    return {"action": "indeterminate", "session": session_id, "gate": gate,
            "rework_count": state["rework_count"], "max_rework": state["max_rework"],
            "feedback_file": str(fb),
            **({"stuck_protocol": stuck} if stuck["triggered"] else {}),
            "hint": ("the gate could not decide (timeout / no parseable answer); budget not "
                     "charged. Raise the gate's timeout from a measured run, or run the "
                     "reviewer by hand, then `verify-begin --session %s --resume`." % session_id)}


_CLASS_LINE = re.compile(r"\bClass:", re.I)


def _root_cause_first(excerpt):
    """The "Root cause first" section of the feedback, or "" when no finding names a class.

    A reviewer finding whose summary starts "Class:" names a whole family of defects. A
    fix-only brief patches one instance and the next round finds the next one: 4 medium
    rounds on a-correctness-goal-for-repo-health s01, where round 1 had already
    named the cause (the sandbox profile started from allow-default). So the builder is asked
    to name and change the design choice first. No "Class:" in the output, no section.
    """
    if not _CLASS_LINE.search(excerpt or ""):
        return ""
    return (
        "\n## Root cause first\n\n"
        "Before you patch any instance, do this for every finding above whose summary "
        "starts \"Class:\":\n"
        "1. Name the one design choice that lets the whole class happen (not the line the "
        "reviewer pointed at).\n"
        "2. Change that design choice, so the class cannot recur.\n"
        "3. Only then fix the instances the change does not already remove.\n"
        "Say in your closeout notes which design choice you changed for each class.\n")


def _gate_failed(plan_dir, session_id, state, gate, excerpt, *, gates=None, args=None, telemetry_recorded=False):
    """Record a failed gate, then route to accept_open, consolidate, rework, or halt."""
    if not telemetry_recorded:
        arw.record_gate_telemetry(plan_dir, session_id, state, gate, excerpt, 1, passed=False)
    state["gate_status"][gate] = GATE_FAILED
    state["failures"][gate] = excerpt
    fb = _feedback_path(plan_dir, session_id)
    fb.parent.mkdir(parents=True, exist_ok=True)
    attempt = state["rework_count"] + 1
    stuck = sp.record_failure(plan_dir, session_id, excerpt)
    root_first = _root_cause_first(excerpt)
    fb.write_text(  # single-writer: per-session verify feedback file
        f"# Verification feedback — {session_id} (attempt {attempt})\n\n"
        f"Gate `{gate}` FAILED. Fix the cause, then this session re-runs and "
        f"re-verifies. Patch only the named findings in-place; avoid speculative "
        f"refactors or extracting new helper modules unless a quality ratchet fails.\n\n"
        f"## Gate output (redacted, tail)\n\n{ub.gate_block(excerpt)}\n"
        + root_first
        + (sp.research_prompt(stuck) if stuck["triggered"] else "")
    )
    if stuck["triggered"]:
        rsi.log_event(plan_dir, "stuck_protocol_armed", session_ids=[session_id],
                      gate=gate, signature=stuck["sig"], error_class=stuck["class"],
                      consecutive=stuck["consecutive"])

    auto_res = arw.evaluate_auto_failure(
        plan_dir, session_id, state, gate, excerpt, fb, gates=gates, args=args, stuck=stuck,
    )
    if auto_res is not None:
        action, info = auto_res
        if action == "halt":
            return _halted(plan_dir, session_id, state, gate, excerpt, fb, stuck,
                           stop_info=info)
        if action == "accept_open":   # rn-02: mark accepted; the NEXT gate of this pass runs
            import verify as _vfy  # noqa: PLC0415 -- lazy: verify.py imports this module
            state["gate_status"].update(dict.fromkeys(info["gates"], GATE_ACCEPTED))
            _save_state(plan_dir, session_id, state)
            return {**_vfy._advance(plan_dir, session_id, gates, state, dry_run=False, args=args), "accepted_open": info}
        if action != "consolidate" and stuck["triggered"] and stuck.get("class") != "review-findings" and not info.get("council_diagnosis"):
            sc.run_host_diagnosis(plan_dir, session_id, stuck, excerpt, fb)
        return _reworked(plan_dir, session_id, state, gate, fb, stuck,
                         max_rework_override=info["max_rework"],
                         consolidation=(action == "consolidate"))
    if state.get("on_fail", "rework") == "rework" and state["rework_count"] < state["max_rework"]:
        if stuck["triggered"] and stuck.get("class") != "review-findings":
            if vh.unsafe_verdict(state) is None and arw.classify_gate_safety(gate, excerpt, 1, passed=False).get("allowed_auto") is True:
                sc.run_host_diagnosis(plan_dir, session_id, stuck, excerpt, fb)
        return _reworked(plan_dir, session_id, state, gate, fb, stuck)
    return _halted(plan_dir, session_id, state, gate, excerpt, fb, stuck)


def _reworked(plan_dir, session_id, state, gate, fb, stuck, *, max_rework_override=None, consolidation=False):
    """Budget remains: spend one rework, and tell the re-dispatch what changed."""
    state["rework_count"] += 1
    state["outcome"] = "rework"
    note = rwn.append(plan_dir, session_id, state, gate, fb)
    _save_state(plan_dir, session_id, state)
    max_rw = max_rework_override if max_rework_override is not None else state["max_rework"]
    ab.apply_mutation(_html(plan_dir), session_id, status="PARTIAL",
                      note=f"verify rework {state['rework_count']}/{max_rw}: "
                           f"gate {gate} failed")
    rsi.release_lock(plan_dir)
    rsi.log_event(plan_dir, "verify_rework", session_ids=[session_id], gate=gate,
                  attempt=state["rework_count"], max_rework=max_rw,
                  **({"consolidation": True} if consolidation else {}))
    # TEL-01 — one record per resolution moment: a rework is recorded here,
    # not just at the eventual pass/halt, so attempts-per-success is
    # computable from the ledger alone.
    outc.write(plan_dir, session_id, resolution=f"verify_rework:{gate}", result="rework",
              verified=False, attempt=state["rework_count"], rework_count=state["rework_count"],
              gates_failed=sorted(state.get("failures") or {})[:3],
              stuck_armed=stuck["triggered"])
    # ESC-02 — the rung the NEXT dispatch will compute, surfaced here so the
    # orchestrator can announce it. Advisory only: `begin` re-derives it from
    # the same inputs and is the single authority, so a crash between these
    # two points cannot double-climb.
    try:
        nxt = _escalation_next(plan_dir, session_id)
    except Exception as e:  # noqa: BLE001 — never let diagnostics break the rework
        # ...but never SILENTLY either: a swallowed TypeError here would make
        # the climb look declined rather than broken, and the tests would still
        # be green. Say it on stderr and carry on with the rework.
        print(f"escalation: could not derive the next rung for {session_id} ({e})",
              file=_sys.stderr)
        nxt = None
    if nxt:
        # Wording states the RUNG, never a delta. Once a session has climbed it
        # never hands the model back (a different error is progress, and progress
        # does not cost you the bigger model), so a later attempt can HOLD this
        # rung rather than rise to it — and "runs one rung UP" would then be
        # prose that is also false.
        fb.write_text(fb.read_text() + (  # single-writer: per-session verify feedback file
            f"\n## Escalation — this attempt runs ABOVE the authored tier\n\n"
            f"{_authored_sentence(nxt)} Because the same root cause "
            f"has now failed repeatedly, the standing ladder raises it to "
            f"`{nxt['ran']['model']}@{nxt['ran']['reasoning'] or 'unset'}` "
            f"(rung {nxt['rung']}) for this attempt.\n\n"
            "A stronger model is not a licence to retry the same approach harder. The "
            "research pass above rides along with this rung precisely so the diagnosis "
            "changes before the model does.\n"
        ))
    return {"action": "rework", "session": session_id, "gate": gate,
            "attempt": state["rework_count"], "max_rework": max_rw,
            "feedback_file": str(fb), **arw.finding_progress(state, gate), **note,
            **({"consolidation": True} if consolidation else {}),
            **({"escalation_next": nxt} if nxt else {}),
            **({"stuck_protocol": stuck} if stuck["triggered"] else {})}

def _halted(plan_dir, session_id, state, gate, excerpt, fb, stuck, *, stop_info=None):
    """No budget left (or on_fail: halt): stop and say where the climb stopped."""
    state["outcome"] = "halted"
    _save_state(plan_dir, session_id, state)
    reason = (stop_info or {}).get("reason") or (
        f"verify gate {gate} failed; on_fail={state.get('on_fail')}, "
        f"rework {state['rework_count']}/{state['max_rework']} exhausted"
    )
    # The gate prints one `convergence:` line per review (llm_review_ledger). When
    # the LAST attempt's findings were all in code untouched since the previous
    # one, the agent did not regress -- the reviewer sampled. A halt worded as
    # "the session failed" sends the operator to redispatch; this sends them to
    # split, which is the only thing that converges.
    m = _CONVERGENCE.search(excerpt or "")
    if m and int(m.group("open")) == 0 and int(m.group("delta")) == 0 and int(m.group("outside")) > 0:
        reason += (" SURFACE TOO LARGE FOR ONE REVIEW PASS: the final attempt's findings were "
                   "all in code untouched since the previous attempt -- the reviewer's sample, "
                   "not the agent's regression. Split the session; redispatching it re-samples.")
    rounds = halt_clears.rounds_line(plan_dir, session_id)
    if rounds:
        reason += f" [{rounds}]"
    # ESC-02 — when the budget runs out MID-LADDER, say where the climb stopped
    # and which rungs were never tried. Without this the BLOCKED brief reads
    # "we tried and failed" when the truth is "we stopped one rung short", and
    # the operator cannot tell those apart. Silent when no climb ever armed.
    # Best-effort: a missing manifest or resolver must not swallow the halt reason.
    try:
        ladder = _escalation_status(plan_dir, session_id)
    except Exception as e:  # noqa: BLE001 — diagnostics must never mask the halt
        print(f"escalation: could not describe the ladder for {session_id} ({e})",
              file=_sys.stderr)
        ladder = ""
    if ladder:
        reason += f". {ladder}"
    ab.apply_mutation(_html(plan_dir), session_id, status="BLOCKED", note=reason)
    directive = recovery.verification_stop(plan_dir, session_id, stop_info)
    local = directive.get("next") == "continue_independent"
    if not local:
        kind = "verification_limit" if directive.get("next") == "report_blocker" else None
        rsi.set_halt(plan_dir, f"{session_id}: {reason}", session_id, kind=kind)
    rsi.release_lock(plan_dir)
    rsi.log_event(plan_dir, "verify_failed", session_ids=[session_id], gate=gate,
                  excerpt=excerpt[:200], recovery=directive)
    # TEL-01 — rework exhausted (or on_fail: halt fired on the first failure);
    # either way there is no result enum value beyond "exhausted" for a verify
    # halt, so both causes record the same result — the halt reason string
    # (not a ledger field) is where the distinction actually lives.
    outc.write(plan_dir, session_id, resolution=f"verify_halt:{gate}", result="exhausted",
              verified=False, attempt=state["rework_count"] + 1, rework_count=state["rework_count"],
              gates_failed=sorted(state.get("failures") or {})[:3],
              stuck_armed=stuck["triggered"])
    return {"action": "blocked" if local else "halted", "session": session_id, "gate": gate, "reason": reason,
            **({"recovery": directive} if directive else {}),
            "feedback_file": str(fb),
            **({"stuck_protocol": stuck} if stuck["triggered"] else {})}


def settle_blocked_closeout(plan_dir, session_id, closeout):
    """Close the verify cycle that a BLOCKED closeout ends.

    A rework may end with a genuine BLOCKED result. The state still carried
    `outcome=rework` from the cycle that ORDERED the rework, so plan_mutate read
    the session as work in flight (SETTLED_VERIFY = passed|halted) when it had
    already stopped. Leaves rework_count and the failure history intact; a cycle
    that already passed or halted is untouched.
    """
    path = verify_state_path(plan_dir, session_id)
    if not path.exists():
        return False
    state = sj.as_dict(json.loads(path.read_text()))
    if state is None or state.get("outcome") in (GATE_PASSED, "halted"):
        return False
    state["closeout_digest"] = closeout.get("_closeout_digest")
    state["closeout_persisted_at"] = closeout.get("_persisted_at")
    state["outcome"] = "halted"
    _save_state(plan_dir, session_id, state)
    rsi.log_event(plan_dir, "verify_closed_by_blocked_closeout",
                  session_ids=[session_id], rework_count=state.get("rework_count", 0))
    return True


def _last_verify_event(plan_dir, session_id):
    """Newest `verify_*` event name for `session_id` in run.ndjson, or None."""
    import findings_digest as fd  # noqa: PLC0415

    last = None
    for rec in fd._ndjson_objects(Path(plan_dir) / "run.ndjson"):
        ev = str(rec.get("event") or "")
        if ev.startswith("verify_") and session_id in (rec.get("session_ids") or []):
            last = ev
    return last


def _is_empty_surface_unsettled(plan_dir, session_id, state):
    """True ONLY when `state` is an unsettled empty-surface stop with no real finding."""
    if state is None or state.get("outcome") in (GATE_PASSED, "halted"):
        return False
    if (state.get("outcome") == "rework"
            or state.get("failures")
            or any(v not in ("pending", GATE_PASSED)
                   for v in (state.get("gate_status") or {}).values())
            or state.get("transport_indeterminate")
            or state.get("on_box_review")
            or halt_clears.open_unaccepted(plan_dir, session_id)):
        return False
    return bool(state.get("empty_surface")) or (
        state.get("outcome") == "blocked"
        and _last_verify_event(plan_dir, session_id) == "verify_empty_surface"
    )


def settle_empty_surface(plan_dir, session_id, reason):
    """Settle an unsettled empty-surface verify state for `mark-done --force`.

    Only settles a state whose review halted on an empty surface with zero
    findings (never a real finding, rework, transport failure, or on-box park).
    Records the reason in the state file, run.ndjson, and _changelog.ndjson.
    """
    path = verify_state_path(plan_dir, session_id)
    if not path.exists():
        return False
    try:
        state = sj.as_dict(json.loads(path.read_text()))
    except (OSError, ValueError):
        return False
    if not _is_empty_surface_unsettled(plan_dir, session_id, state):
        return False
    clean_reason = (reason or "").strip()
    state["outcome"] = "halted"
    state["empty_surface"] = True
    state["settled_by"] = "mark-done --force"
    state["settled_reason"] = clean_reason
    _save_state(plan_dir, session_id, state)
    rsi.log_event(plan_dir, "verify_settled_empty_surface",
                  session_ids=[session_id], reason=clean_reason,
                  rework_count=state.get("rework_count", 0))
    import plan_mutate as pm  # noqa: PLC0415

    pm.record_change(
        plan_dir,
        op="settle-empty-surface",
        session=session_id,
        summary=f"mark-done --force settled empty-surface verify state: {clean_reason}",
        sessions_touched=[session_id],
    )
    return True
