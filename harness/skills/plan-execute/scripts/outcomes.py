"""TEL-01 — the outcome ledger writer.

One append-only NDJSON line per session-attempt RESOLUTION (verify passed, a
rework recorded, rework exhausted/halted, a terminal DONE/BLOCKED closeout with
no verify block, or a WONTFIX retirement). This is the memory the adaptive
routing loop is meant to learn from — see
``_plans/example-escalation-plan-2026-08-13``.

POSTURE, copied deliberately from ``hooks/dispatch-audit.py``: this is an
OBSERVER, never a gate. :func:`write` never raises — any failure is swallowed
(and printed to stderr) so a broken ledger can never block or crash the dispatch
loop it is only watching. ``PLAN_EXECUTE_NO_OUTCOME_LEDGER=1`` disables it
outright (tests / emergencies); ``PLAN_EXECUTE_OUTCOME_LEDGER=<path>`` overrides
the ledger location (tests only — the allow-listed override).

ATTESTATION. A background Agent-tool dispatch carries no usage telemetry of its
own, so "which model actually served this session" is knowable only through an
explicit correlation step: the orchestrator calls the new ``record-receipt``
subcommand after the Agent call returns and before ``apply``/verify resolution,
and the receipt lands in ``run_state.json["dispatch_receipts"]`` (see
:mod:`run_state_io`). Everything here reads STRICTLY off that receipt for
``model_ran``/``model_ran_source`` — a closeout's own ``escalated_from`` /
``degraded_from`` claims are carried through verbatim as their own nullable
fields (they are honest reports of what the ORCHESTRATOR did), but they are
NEVER treated as proof of what actually served the request. No receipt at all
degrades honestly to ``model_ran_source="unknown"`` / ``model_ran="unknown"`` —
never assumed from the request.
"""

import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import apply_guards
import attestation
import closeout_pipeline as cp
import escalation as esca
import manifest_io as mio
import ran_cell
from ran_cell import SOURCE_ATTESTED, SOURCE_REQUESTED, SOURCE_UNKNOWN  # noqa: F401 (re-exported)
import route_at_dispatch as rad
import run_state_io as rsi
import safe_json as sj
import transcript_find

KILL_SWITCH_ENV = "PLAN_EXECUTE_NO_OUTCOME_LEDGER"
LEDGER_PATH_ENV = "PLAN_EXECUTE_OUTCOME_LEDGER"  # allow-listed test/override var

RESULTS = {"passed", "rework", "exhausted", "blocked", "done_unverified", "wontfix"}

_MAX_RECORD_BYTES = 4000  # hygiene only (PIPE_BUF governs pipes, not regular files)
_GATES_FAILED_MAX = 3


def _now():
    return datetime.now(UTC).isoformat()


# --------------------------------------------------------------------------
# Ledger location
# --------------------------------------------------------------------------
def _default_ledger_path():
    # run.py lives at <root>/skills/plan-execute/scripts/run.py -> parents[3] is
    # the harness root (~/.claude when deployed, the source repo in dev/tests) —
    # same anchor `_routing_ssot_path()` uses for model-routing.yaml.
    return Path(__file__).resolve().parents[3] / "evals" / "routing" / "outcomes.ndjson"


def ledger_path():
    override = os.environ.get(LEDGER_PATH_ENV)
    if override:
        return Path(override)
    # Under pytest (env inherited by subprocesses too) never touch the tracked
    # ledger: a test file outside this folder's conftest wrote fixture rows to it.
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return Path(tempfile.gettempdir()) / "plan-execute-outcomes-pytest.ndjson"
    return _default_ledger_path()


# --------------------------------------------------------------------------
# Identity
# --------------------------------------------------------------------------
def _project_name(plan_dir):
    """Repo basename this plan lives in — the ledger's ``project`` field."""
    try:
        import worktree as wtree  # noqa: PLC0415 — only the ledger needs git

        root = wtree.repo_root(plan_dir)
        if root:
            return Path(root).name
    except Exception:  # noqa: BLE001 — never let identity resolution crash the writer
        pass
    for p in Path(plan_dir).resolve().parents:
        if (p / ".git").exists():
            return p.name
    return Path.cwd().name


def _plan_slug(plan_dir):
    return Path(plan_dir).resolve().name


def record_id(project, plan, session, generation, attempt, resolution):
    """Deterministic id from the resolution's identity, so a replayed resolution
    (e.g. ``verify-finalize`` re-invoked after ``outcome=passed``) collides with
    the record already on disk instead of duplicating it."""
    blob = "|".join(str(x) for x in (project, plan, session, generation, attempt, resolution))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]


# --------------------------------------------------------------------------
# run.ndjson helpers
# --------------------------------------------------------------------------
def _events(plan_dir, event_type, session_id):
    try:
        lines = (Path(plan_dir) / "run.ndjson").read_text().split("\n")
    except OSError:
        return []
    out = []
    for ln in lines:
        rec = sj.load_dict(ln)
        if rec is None:
            continue
        if rec.get("event") == event_type and session_id in sj.get_list(rec, "session_ids", []):
            out.append(rec)
    return out


# --------------------------------------------------------------------------
# Backend / lane + authored cell (lazy `run` import — run.py imports verify.py,
# which will import this module, so a top-level `import run` here would cycle)
# --------------------------------------------------------------------------
def _backend_and_authored(plan_dir, manifest, session, task_class):
    """(backend, model_authored, reasoning_authored) — best-effort, never raises.

    Mirrors the exact lane + cell resolution ``verify.py``'s
    ``_escalation_descriptor`` already applies (the codex lane's authored cell is
    the RESOLVED ``(codex_model, codex_effort)`` pair, never the manifest's raw
    Claude token — walking the openai ladder from a Claude token raises)."""
    import run as _run  # noqa: PLC0415

    if rad.is_v8(manifest) and (rad.frozen_cell(plan_dir, session["id"]) or {}).get("provider") == "google":
        return "agy", session.get("model"), session.get("reasoning")
    try:
        provider, ssot_text = _run._load_routing()
        lane = _run._dispatch_lane(session, provider or "anthropic", ssot_text, plan_dir=plan_dir)
    except Exception:  # noqa: BLE001
        return "claude", _run._normalize_model(session.get("model")), \
            _run._reasoning_tier(session.get("reasoning"))
    if lane == "codex":
        try:
            model, reasoning = _run._resolve_codex_dispatch(
                session.get("model"), session.get("reasoning"), ssot_text, task_class=task_class,
            )
            return "codex", model, reasoning
        except Exception:  # noqa: BLE001 — unroutable: fall back to the raw tokens
            return "codex", session.get("model"), (session.get("reasoning") or None)
    return "claude", _run._normalize_model(session.get("model")), _run._reasoning_tier(session.get("reasoning"))


def _ssot_version_ran():
    """The `version:` stamp of the model-routing.yaml THIS PROCESS read — the
    SSOT the deployed tree was actually running, not a calendar date (source
    edits only take effect after `gearbox deploy`)."""
    import run as _run  # noqa: PLC0415

    try:
        _, ssot_text = _run._load_routing()
        if not ssot_text:
            return None
        m = re.search(r"^version:\s*(\d+)", ssot_text, re.M)
        return int(m.group(1)) if m else None
    except Exception:  # noqa: BLE001
        return None


def _routing_provenance(plan_dir, session, task_class, backend, model_authored, reasoning_authored,
                        manifest=None):
    """default_resolved | pinned_override | experimental — derived at write time.

    `experimental` wins outright (a canary-tagged session is never "just the
    default"). At schema v8 the answer is what the author WROTE
    (`route_at_dispatch.provenance`): no model is `default_resolved`, an override
    is `pinned_override` even when it equals the class default. That path has no
    try/except, so it cannot fall into the silent `pinned_override` below — the
    failure mode that once mislabelled 114 of 114 records (3b2e26fb).

    Below v8 the authored cell is compared against
    `resolve_route.resolve(task_class, EFFECTIVE_PROVIDER)`'s baseline, where the
    effective provider is backend-aware — the SAME mapping `run.py` dispatch
    uses (`anthropic` for the claude lane, `openai` for the codex one). Any
    resolution gap (no task_class, resolver unavailable, no baseline) falls back
    to `pinned_override` rather than guessing "default" — a false "pinned" is a
    missed data point; a false "default" corrupts the class-default calibration
    the aggregator computes from this field."""
    if rad.experiment(plan_dir, manifest, session):
        return "experimental"
    v8 = rad.provenance(manifest, session)
    if v8:
        return v8
    if not task_class or not model_authored:
        return "pinned_override"
    try:
        import provider_lane as pl  # noqa: PLC0415
        import run as _run  # noqa: PLC0415

        effective_provider = pl.escalation_provider(backend)
        rr = _run._import_resolver()
        baseline = rr.resolve(task_class, effective_provider,
                              ssot_path=str(_run._routing_ssot_path()))
        if not isinstance(baseline, dict):
            return "pinned_override"
        matches = (baseline.get("model_id") == model_authored
                   and (baseline.get("native_effort") or None) == (reasoning_authored or None))
        return "default_resolved" if matches else "pinned_override"
    except Exception:  # noqa: BLE001
        return "pinned_override"


def _effort_mechanism(plan_dir, session, session_id):
    """tier_agent | agent_definition | prompt_directive_advisory — HOW the effort
    tier was actually bound for the dispatch this resolution is about.

    READ FROM THE DISPATCH, not re-derived. `cmd_begin` logs `dispatch_effort`
    with the value it computed, and the LAST one is this session's current
    dispatch. The manifest derivation below is only the fallback, for a plan whose
    run predates that event (and for the codex lane, which reports
    `effort_fidelity` instead).

    WHY THE FALLBACK IS NOT ENOUGH ON ITS OWN: an ESCALATED session has no
    `dispatch.subagent_type` in the manifest — the climb resolves a `tier-*` agent
    at dispatch time and binds it — so re-deriving filed every escalated rung as
    `prompt_directive_advisory`. Those are exactly the rungs the whole
    outcome-learning objective wants to ask "did the effort bind?" about, and the
    answer was wrong on all of them (measured, s08 acceptance review).
    """
    evs = _events(plan_dir, "dispatch_effort", session_id)
    if evs:
        recorded = (evs[-1].get("mechanisms") or {}).get(session_id)
        if recorded:
            return recorded
    agent = ((session.get("dispatch") or {}).get("subagent_type") or "").strip()
    if not agent:
        return "prompt_directive_advisory"
    if agent.startswith("tier-"):
        return "tier_agent"
    return "agent_definition"


# --------------------------------------------------------------------------
# Attestation receipt lookup
# --------------------------------------------------------------------------
def _dispatch_ordinal(plan_dir, session_id):
    """How many `begin`s this session has ever had (count of `dispatch_started`
    events naming it) — the correlation key finding 1 needs. Independent of
    both `rework_count` (verify.py's attempt counter) and `_apply_attempt`
    (apply_terminal's), because a receipt is written right after `begin`
    returns, before either of those resolution-specific counters is even
    relevant — this is purely "which BEGIN produced the Agent ID on this
    receipt" vs "which BEGIN is THIS resolution about", compared by the same
    yardstick on both sides."""
    return len(_events(plan_dir, "dispatch_started", session_id))


def _orchestrator_ctx_tokens(plan_dir, session_id):
    """TH-01 — the orchestrator's context size AT DISPATCH, int or None.

    READ OFF THE LAST `dispatch_started`, never re-measured here. This record is
    written at RESOLUTION — minutes to hours after the dispatch, with the whole
    batch's output already in the orchestrator's context — so a fresh reading
    would answer a different question than the one the field names.

    Only the LAST event is consulted. Falling back to an older event's number
    when the newest dispatch could not measure would hand the retro a reading
    taken at some other point in the run and label it as this one's.
    """
    events = _events(plan_dir, "dispatch_started", session_id)
    value = events[-1].get("orchestrator_ctx_tokens") if events else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _fresh_receipt(plan_dir, session_id, generation):
    """This session's receipt only when it was recorded for THE dispatch this
    resolution is about (same generation and dispatch ordinal), else None."""
    receipt = rsi.get_receipt(plan_dir, session_id)
    if receipt and receipt.get("generation") == generation and (
            receipt.get("attempt") == _dispatch_ordinal(plan_dir, session_id)):
        return receipt
    return None


def _receipt(plan_dir, session_id, generation, backend):
    """The fresh receipt (enriched if incomplete), else one read off the transcript
    `transcript_find` locates — the orchestrator's `record-receipt` call is easy to forget."""
    receipt = _fresh_receipt(plan_dir, session_id, generation)
    if receipt:
        if backend == "claude":
            import receipt_cmd  # noqa: PLC0415 — receipt_cmd imports outcomes

            return receipt_cmd.enrich_fresh_receipt(
                plan_dir, session_id, receipt, generation, _dispatch_ordinal(plan_dir, session_id))
        return receipt
    if backend != "claude":
        return None
    path = transcript_find.find(plan_dir, session_id)
    if path is None:
        return None
    attested, usage = attestation.read_transcript(backend, str(path))
    agent_id = path.stem.removeprefix("agent-")
    # shortcut: this receipt is not saved, so a later receipt's base misses this slice; upgrade if it ever matters.
    base = attestation.usage_base(rsi.get_receipt(plan_dir, session_id), agent_id, generation,
                                  _dispatch_ordinal(plan_dir, session_id))
    return {"agent_id": agent_id, "transcript": str(path), "attested": attested, "usage": usage,
            "usage_base": base, "found_by": "transcript_find"}


# --------------------------------------------------------------------------
# Compose
# --------------------------------------------------------------------------
def compose(plan_dir, session_id, *, resolution, result, verified, attempt=1,
           rework_count=0, gates_failed=None, stuck_armed=False, duration_s=None):
    """Build one ledger record dict. Never raises — best-effort field resolution,
    everything defaults to a plainly-absent value rather than crashing."""
    manifest = mio.load_manifest(plan_dir)
    session = mio.session_by_id(manifest).get(session_id) or {"id": session_id}
    task_class = (session.get("task_class") or "").strip().lower() or None

    # v8: an unpinned session's "authored" cell is the class default begin froze.
    backend, model_authored, reasoning_authored = _backend_and_authored(
        plan_dir, manifest, rad.effective_session(plan_dir, manifest, session), task_class,
    )
    tier_authored = esca.rung_key(model_authored, reasoning_authored)

    closeout = cp.load_closeout(plan_dir, session_id) or {}
    degraded_from = closeout.get("degraded_from")
    escalated_from = closeout.get("escalated_from")
    if not escalated_from:
        # Older/rework-path closeouts may not carry it; the dispatch-time event
        # is the fallback source of truth (`_record_escalation`, run.py).
        ev = _events(plan_dir, "escalation_applied", session_id)
        if ev:
            last = ev[-1]
            if last.get("rung", 0) > 0:
                escalated_from = {
                    "authored": last.get("authored"), "ran": last.get("ran"),
                    "rung": last.get("rung"), "generation": last.get("generation"),
                }

    generation = esca.session_state(plan_dir, session_id)["generation"]

    receipt = _receipt(plan_dir, session_id, generation, backend)
    model_ran, reasoning_ran, model_ran_source = ran_cell.ran_cell(
        (receipt or {}).get("attested"),
        model_authored, reasoning_authored, escalated_from, degraded_from,
    )
    tier_ran = esca.rung_key(model_ran, reasoning_ran) if model_ran != "unknown" else "unknown"

    rec = {
        "ts": _now(),
        "project": _project_name(plan_dir),
        "plan": _plan_slug(plan_dir),
        "session": session_id,
        "generation": generation,
        "task_class": task_class,
        "backend": backend,
        "model_authored": model_authored,
        "reasoning_authored": reasoning_authored,
        "tier_authored": tier_authored,
        "model_ran": model_ran,
        "reasoning_ran": reasoning_ran,
        "tier_ran": tier_ran,
        "model_ran_source": model_ran_source,
        "effort_mechanism": _effort_mechanism(plan_dir, session, session_id),
        "orchestrator_ctx_tokens": _orchestrator_ctx_tokens(plan_dir, session_id),
        "usage": attestation.ledger_usage(receipt),
        "inline_fix": (receipt or {}).get("inline_fix"),
        "degraded_from": degraded_from,
        "escalated_from": escalated_from,
        "routing_experiment": rad.experiment(plan_dir, manifest, session),
        "live_split": rad.split_arm(plan_dir, session_id),
        "routing_provenance": _routing_provenance(
            plan_dir, session, task_class, backend, model_authored, reasoning_authored,
            manifest=manifest,
        ),
        "ssot_version_ran": _ssot_version_ran(),
        "attempt": int(attempt or 1),
        "rework_count": int(rework_count or 0),
        "stuck_armed": bool(stuck_armed),
        "gates_failed": list(gates_failed or [])[:_GATES_FAILED_MAX],
        "result": result,
        "verified": bool(verified),
    }
    duration_s = apply_guards.model_seconds(plan_dir, session_id) if duration_s is None else duration_s
    if duration_s is not None:
        rec["duration_s"] = duration_s
    rec["record_id"] = record_id(rec["project"], rec["plan"], rec["session"],
                                 generation, rec["attempt"], resolution)
    return rec


# --------------------------------------------------------------------------
# Atomic append (flock + short-write loop) with record_id dedup
# --------------------------------------------------------------------------
def _write_full(fh, payload):
    """Write `payload` (bytes) to `fh` in full, looping on short writes. A single
    `write()` syscall is not guaranteed to consume the whole buffer even under an
    exclusive flock — the lock guarantees exclusivity, not atomicity of one call."""
    written = 0
    while written < len(payload):
        n = fh.write(payload[written:])
        if not n:  # a 0-return would spin forever on a truly broken fd
            raise OSError("short write returned 0 bytes — file descriptor stalled")
        written += n
    return written


def _append_dedup(path, rec):
    """Append `rec` unless a line with the same record_id already exists.

    Acquires ONE exclusive flock on the stable sibling `<ledger>.lock` BEFORE
    opening the data file, and holds it through dedup, append, flush, and fsync."""
    path = Path(path).resolve()
    parent = path.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    lock_path = Path(str(path) + ".lock")
    if not lock_path.resolve().is_relative_to(parent):
        raise ValueError(f"lock path escapes ledger directory: {lock_path}")
    payload = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
    with open(lock_path, "a+b") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            with open(path, "a+b") as fh:
                fh.seek(0)
                for existing in fh:
                    existing = existing.strip()
                    if not existing:
                        continue
                    # a torn/short line from a crash, or a non-object line, is not this record
                    if sj.get_str(sj.load_dict(existing), "record_id") == rec["record_id"]:
                        return {"written": False, "duplicate": True}
                fh.seek(0, os.SEEK_END)
                _write_full(fh, payload)
                fh.flush()
                os.fsync(fh.fileno())
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
    return {"written": True, "duplicate": False}


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------
def write(plan_dir, session_id, *, resolution, result, verified, attempt=1,
          rework_count=0, gates_failed=None, stuck_armed=False, duration_s=None):
    """Append one outcome record. NEVER RAISES — same posture as
    `hooks/dispatch-audit.py`: a broken ledger must never block or crash the
    dispatch loop it only observes. Returns a dict describing what happened
    (for tests); callers in the loop itself should ignore the return value."""
    if os.environ.get(KILL_SWITCH_ENV):
        return {"written": False, "reason": "kill_switch"}
    if result not in RESULTS:
        # A caller bug (unknown result string) is still swallowed — an
        # observer must not be able to take the loop down — but said loudly.
        print(f"outcomes: refusing unknown result {result!r} for {session_id}",
              file=sys.stderr)
        return {"written": False, "reason": "bad_result"}
    try:
        rec = compose(
            plan_dir, session_id, resolution=resolution, result=result, verified=verified,
            attempt=attempt, rework_count=rework_count, gates_failed=gates_failed,
            stuck_armed=stuck_armed, duration_s=duration_s,
        )
        line_len = len(json.dumps(rec, ensure_ascii=False).encode("utf-8"))
        if line_len > _MAX_RECORD_BYTES:
            # Hygiene, not atomicity (PIPE_BUF governs pipes, not regular
            # files) — a record this large means a field ballooned unexpectedly;
            # trim the one unbounded-ish field rather than drop the record.
            rec["gates_failed"] = rec["gates_failed"][:1]
        out = _append_dedup(ledger_path(), rec)
        out["record_id"] = rec["record_id"]
        return out
    except Exception as e:  # noqa: BLE001 — an observer never fails the caller
        print(f"outcomes: write failed for {session_id} ({resolution}): {e}", file=sys.stderr)
        return {"written": False, "reason": "error", "error": str(e)}


def record_no_closeout(plan_dir, session_id, attempt):
    """A Codex canary run that ends with no valid closeout (OpenAI's safety monitor ends the
    task) is a FAILED attempt: `exhausted`, reason `no_closeout`. Never silence or "skipped"."""
    return write(plan_dir, session_id, resolution="apply_no_closeout", result="exhausted",
                 verified=False, attempt=attempt, gates_failed=["no_closeout"])
