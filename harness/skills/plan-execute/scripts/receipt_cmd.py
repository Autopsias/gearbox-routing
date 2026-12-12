"""`record-receipt`: bind a finished dispatch to its Agent ID, kept out of run.py (file-size ratchet).

`--route` also records HOW a member was dispatched (one `dispatch_route` run-log event per call) so the
closeout-schema rollout can be measured: see `cohort_attempts`."""
import re
import sys
from datetime import UTC, datetime, timedelta

import attestation
import escalation as esca
from apply_guards import inline_fix_refusal
import outcomes as outc
import run_state_io as rsi
import transcript_find

ROUTES = ("workflow-start", "workflow", "workflow-no-result", "task")
NO_AGENT_ROUTES = ("workflow-start", "workflow-no-result")  # may carry `--agent-id none`: no agent exists yet or ever
COHORT_WINDOW = timedelta(hours=24)


def attempt_id(plan_dir, session_id):
    """Which dispatch this is: session + escalation generation + dispatch ordinal, read NOW."""
    generation = esca.session_state(plan_dir, session_id)["generation"]
    return f"{session_id}.g{generation}.n{outc._dispatch_ordinal(plan_dir, session_id)}"  # noqa: SLF001


def halt_attempt_id(plan_dir, session_id):
    """`attempt_id` for a `halt_set` event: a halt must never fail on telemetry, so an unreadable state gives None."""
    try:
        return attempt_id(plan_dir, session_id)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _route_sha(plan_dir, session_id, route, aid):
    """The closeout schema hash this attempt ran under. Written once, on workflow-start: the latest
    `dispatch_started` naming the session, if it carried a schema for this session (else None, so a later
    unmarked `begin` never inherits an older hash). Every later route call copies it by attempt_id."""
    if route == "workflow-start":
        started = outc._events(plan_dir, "dispatch_started", session_id)  # noqa: SLF001
        marked = (started[-1].get("closeout_schema") or {}) if started else {}
        return marked.get("sha256") if session_id in (marked.get("session_ids") or []) else None
    for ev in outc._events(plan_dir, "dispatch_route", session_id):  # noqa: SLF001
        if ev.get("route") == "workflow-start" and ev.get("attempt_id") == aid:
            return ev.get("closeout_schema_sha256")
    return None


def _log_route(plan_dir, session_id, route, aid):
    m = re.search(r"\.g(\d+)\.n(\d+)$", aid)
    rsi.log_event(plan_dir, "dispatch_route", session_ids=[session_id], session=session_id,
                  generation=int(m[1]) if m else None, attempt=int(m[2]) if m else None,
                  attempt_id=aid, route=route, closeout_schema_sha256=_route_sha(plan_dir, session_id, route, aid))


def _ts(rec):
    return datetime.fromisoformat(rec["ts"])


def cohort_attempts(events, now=None):
    """The measured cohort of the closeout-schema rollout: one attempt per `workflow-start` route event that
    carries a schema hash, in log order. `events` are the parsed run.ndjson records, `now` the clock.

    The outcome is the CLOSEOUT, never the route: the first `batch_completed` or `halt_set` with the same
    attempt_id, logged after the start and within 24 h of it. A `workflow-no-result` event is NO RESULT at once
    (the Task recovery is not an attempt). A later `begin` of the session ends the attempt as NO RESULT
    `re-dispatch`; a closeout of the newer attempt carries the newer attempt_id, so it never counts here.
    Otherwise silence past 24 h is NO RESULT `timeout`, and inside 24 h the attempt is `pending`.
    Returns dicts: session, attempt_id, start, sha256, result (applied|halt|no_result|pending), reason."""
    now = datetime.fromisoformat(now) if isinstance(now, str) else (now or datetime.now(UTC))
    out = []
    for i, ev in enumerate(events):
        if not (ev.get("event") == "dispatch_route" and ev.get("route") == "workflow-start"
                and ev.get("closeout_schema_sha256")):
            continue
        aid, sid, start, later = ev["attempt_id"], ev["session"], _ts(ev), events[i + 1:]
        closeout = next((e for e in later if e.get("event") in ("batch_completed", "halt_set")
                         and e.get("attempt_id") == aid), None)
        if any(e.get("event") == "dispatch_route" and e.get("route") == "workflow-no-result"
               and e.get("attempt_id") == aid for e in later):
            result, reason = "no_result", "workflow-no-result"
        elif closeout is not None and _ts(closeout) - start <= COHORT_WINDOW:
            result, reason = ("halt" if closeout["event"] == "halt_set" else "applied"), None
        elif closeout is None and any(e.get("event") == "dispatch_started"
                                      and sid in (e.get("session_ids") or []) for e in later):
            result, reason = "no_result", "re-dispatch"
        elif closeout is not None or now - start > COHORT_WINDOW:
            result, reason = "no_result", "timeout"
        else:
            result, reason = "pending", None
        out.append({"session": sid, "attempt_id": aid, "start": ev["ts"],
                    "sha256": ev["closeout_schema_sha256"], "result": result, "reason": reason})
    return out


def _recover_omitted_transcript(plan_dir, session_id, agent_id, base):
    """Auto-resolve an omitted Claude transcript by exact agent_id with window validation."""
    path = transcript_find.by_agent(agent_id)
    if path is None:
        return None, None, None
    try:
        window = transcript_find._window(plan_dir, session_id)  # noqa: SLF001 — same module family
    except OSError:
        return None, None, None
    attested, usage = attestation.recover_subagent_transcript(path, window, base=base)
    if not (attested and usage):
        return None, None, None
    resolved = str(path) if attestation.is_complete_usage(usage) else None
    return attested, usage, resolved


def _persist_enriched(plan_dir, session_id, receipt, transcript_path, attested, usage, base):
    updated = dict(receipt)
    if transcript_path:
        updated["transcript"] = transcript_path
    if attested is not None:
        updated["attested"] = attested
    if usage is not None:
        updated["usage"] = usage
    if base is not None:
        updated["usage_base"] = base
    if updated == receipt:
        return receipt
    try:
        state = rsi.load_state(plan_dir)
        receipts = state.setdefault("dispatch_receipts", {})
        cur = receipts.get(session_id)
        if (isinstance(cur, dict)
                and cur.get("generation") == receipt.get("generation")
                and cur.get("attempt") == receipt.get("attempt")
                and cur.get("agent_id") == receipt.get("agent_id")):
            receipts[session_id] = updated
            rsi.save_state(plan_dir, state)  # single-writer: plan orchestrator owns run_state.json per plan
    except OSError:
        pass
    return updated


def enrich_fresh_receipt(plan_dir, session_id, receipt, generation, dispatch_ordinal):
    """Retry incomplete attestation/usage on a fresh non-inline Claude receipt.

    Retries the explicit transcript path first when present; if that path points
    outside `projects_root()`, never scans `projects_root()`. Otherwise retries
    the exact `agent_id` via `transcript_find.by_agent` with single-read window
    validation. Never substitutes another agent via dispatch-window search.
    Persists any improvement back to `run_state.json`. Never raises."""
    if not isinstance(receipt, dict) or receipt.get("inline_fix") or attestation.is_complete_receipt(receipt):
        return receipt
    if receipt.get("backend") not in (None, "claude"):
        return receipt
    agent_id = (receipt.get("agent_id") or "").strip()
    if not agent_id or agent_id.lower() == "none":
        return receipt

    explicit = (receipt.get("transcript") or "").strip() or None
    base = attestation.usage_base(receipt, agent_id, generation, dispatch_ordinal)
    attested, usage, resolved_path = None, None, explicit

    if explicit:
        attested, usage = attestation.read_transcript("claude", explicit)
        if not (attested and attestation.is_complete_usage(usage)):
            if not transcript_find.under_projects_root(explicit):
                if attested or usage:
                    return _persist_enriched(plan_dir, session_id, receipt, explicit, attested, usage, base)
                return receipt
            attested, usage = None, None

    if not (attested and attestation.is_complete_usage(usage)):
        rec_attested, rec_usage, rec_path = _recover_omitted_transcript(plan_dir, session_id, agent_id, base)
        if rec_attested and rec_usage:
            attested, usage = rec_attested, rec_usage
            resolved_path = rec_path or explicit

    if not (attested or usage):
        return receipt
    return _persist_enriched(plan_dir, session_id, receipt, resolved_path, attested, usage, base)


def record_receipt(plan_dir, session_id, agent_id, transcript, backend, inline_fix, out, route=None, attempt=None):
    """TEL-01 — the served-model attestation HANDOFF. The orchestrator calls this
    exactly once per dispatch, AFTER the Agent tool call returns and BEFORE
    apply/verify resolution — the earliest point an Agent ID exists at all, so
    it cannot run any earlier (`begin` precedes the Agent call). The receipt is
    what lets `outcomes.py` write `model_ran_source="attested"` instead of
    downgrading every real outcome to `"unknown"`; see outcomes.py's module
    docstring for the full per-backend rule.

    TEL-01 finding 1 — stamps the receipt with the (generation, dispatch
    ordinal) it belongs to, so a resolution recorded later can tell whether
    this receipt is actually ABOUT it — see `outcomes._fresh_receipt`.

    `route` (see ROUTES) also appends a `dispatch_route` event. `workflow-start` and `workflow-no-result`
    take `--agent-id none` and store no receipt. A route call whose `attempt` is older than the session's current
    attempt only appends its event: the stored receipt is left for the current attempt."""
    no_agent = (agent_id or "").strip().lower() == "none"
    if route and no_agent and route not in NO_AGENT_ROUTES:
        raise SystemExit(f"--agent-id none is only valid with --route {' or '.join(NO_AGENT_ROUTES)}; for "
                         f"--route {route}, pass the member's agentId (a Workflow member's is in <transcriptDir>/journal.jsonl)")
    if route:
        current = attempt_id(plan_dir, session_id)
        aid = current if route == "workflow-start" else (attempt or current)
        if aid != current or (no_agent and route in NO_AGENT_ROUTES):
            _log_route(plan_dir, session_id, route, aid)
            out({"recorded": aid == current, "session": session_id, "route": route, "attempt_id": aid,
                 **({} if aid == current else {"stale_attempt": True, "current_attempt_id": current})},
                plan_dir=plan_dir)
            return
    if not (agent_id or "").strip():
        raise SystemExit("refusing to record a receipt without --agent-id: the receipt IS the "
                          "correlation between this dispatch and an Agent ID — an empty one "
                          "proves nothing.")
    inline_fix = (inline_fix or "").strip() or None
    transcript = (transcript or "").strip() or None
    refusal = None if inline_fix else inline_fix_refusal(plan_dir, session_id, agent_id, transcript, backend)
    if refusal:
        rsi.log_event(plan_dir, "receipt_refused", session_ids=[session_id], agent_id=agent_id, reason=refusal)
        out({"recorded": False, "failure": "inline-fix-unlabelled", "reason": refusal}, plan_dir=plan_dir)
        sys.exit(1)
    generation = esca.session_state(plan_dir, session_id)["generation"]
    dispatch_ordinal = outc._dispatch_ordinal(plan_dir, session_id)  # noqa: SLF001 — same module family
    base = attestation.usage_base(rsi.get_receipt(plan_dir, session_id), agent_id, generation, dispatch_ordinal)
    if transcript:
        attested, usage = attestation.read_transcript(backend, transcript)
    elif backend == "claude" and not inline_fix and not no_agent:
        attested, usage, transcript = _recover_omitted_transcript(plan_dir, session_id, agent_id, base)
    else:
        attested, usage = None, None
    rec = rsi.record_receipt(plan_dir, session_id, agent_id=agent_id, transcript=transcript,
                             backend=backend, attested=attested,
                             generation=generation, attempt=dispatch_ordinal, usage=usage, inline_fix=inline_fix,
                             usage_base=base, route=route, attempt_id=aid if route else None)
    if route:
        _log_route(plan_dir, session_id, route, aid)
    out(
        {
            "recorded": True, "session": session_id, "backend": backend,
            "attested": bool(attested),
            "model_ran_source": outc.SOURCE_ATTESTED if attested else outc.SOURCE_REQUESTED,
            "receipt": rec,
            **({"route": route, "attempt_id": aid} if route else {}),
        },
        plan_dir=plan_dir,
    )
