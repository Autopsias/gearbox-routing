"""One verify PASS: which gate is next, and whether a pass may open at all.

ONE closeout, ONE verdict. After a `rework` verdict the next pass needs a
closeout that `apply` persisted AFTER that verdict; the one that failed is not
re-verified. Measured on an isolation plan: the
orchestrator re-ran the gates on the closeout that had just failed, 20 times
over 17 hours, never re-dispatching — so the stuck protocol armed five times
and the escalation ladder, computed only in `begin`, never got a dispatch to
climb on.
"""

GATE_PASSED = "passed"


def gate_by_name(gates, name):
    for g in gates:
        if g["name"] == name:
            return g
    return None


def canonical_gate_name(gates, name):
    """`name`, or `gate:<name>` when the bare name matches no gate and the prefixed one
    does. 2026-12-03: an orchestrator passed `code-review-gate` and was refused; a name
    that matches nothing either way is still refused by the caller."""
    if gate_by_name(gates, name) is None and gate_by_name(gates, f"gate:{name}") is not None:
        return f"gate:{name}"
    return name


GATE_DEFERRED = "deferred"
# A review gate --auto accepted with its small open findings booked as a follow-up (rn-02,
# auto_accept_open). The pass moves on to the next gate; finalize honours it only with its record.
GATE_ACCEPTED = "accepted"
# A gate `land_covered_by` another gate of the session (verify_cover): not run, and never "passed".
GATE_COVERED = "covered"


def cover_holds(state, name):
    """True only while the gate that covers `name` is passed, on the code the cover was granted for."""
    rec = (state.get("covered") or {}).get(name) or {}
    by, ran_on = rec.get("by"), rec.get("revision")
    return (state["gate_status"].get(name) == GATE_COVERED and state["gate_status"].get(by) == GATE_PASSED
            and bool(ran_on) and (state.get("gate_revision") or {}).get(by) == ran_on)


def next_to_run(state):
    """The next gate to RUN: `first_pending`, minus a review gate whose failure is held
    until the pass's other review gates have run (`verify._fail_or_defer`), and minus an
    `accepted` review gate. Never use it to decide that a pass is green: a deferred gate
    is a failure on hold."""
    for name in state["gates"]:
        if state["gate_status"].get(name) not in (GATE_PASSED, GATE_DEFERRED, GATE_ACCEPTED) and not cover_holds(state, name):
            return name
    return None


def accept_is_recorded(plan_dir, state, name):
    """True only when `name` is an `accepted` gate whose breaker_accept_open decision record
    is on disk and names it (auto_accept_open writes one only for an LLM review gate).
    Anything else (a hand-written status, a missing or foreign record) is not done."""
    from pathlib import Path
    if state["gate_status"].get(name) != GATE_ACCEPTED:
        return False
    rel = ((state.get("accepted_open") or {}).get(name) or {}).get("decision_file")
    if not isinstance(rel, str) or not rel.startswith("_decisions/") or "/" in rel[len("_decisions/"):]:
        return False
    try:
        text = (Path(plan_dir) / rel).read_text()
    except OSError:
        return False
    return 'kind: "breaker_accept_open"' in text and f"`{name}`" in text


def first_unsettled(plan_dir, state):
    """`first_pending`, except an `accepted` gate with its decision record, or a gate whose cover holds."""
    for name in state["gates"]:
        if (state["gate_status"].get(name) != GATE_PASSED and not accept_is_recorded(plan_dir, state, name)
                and not cover_holds(state, name)):
            return name
    return None


def first_pending(state):
    for name in state["gates"]:
        if state["gate_status"].get(name) != GATE_PASSED:
            return name
    return None


def requires_resume(session_id, state):
    """RT-04 — re-entering EXISTING, still-open verify state (outcome neither
    GATE_PASSED nor a fresh post-rework pass — the caller already handles those
    two) with no rework in between means this call is RESUMING something: a
    crash mid-pass, or a retry after a gate came back `indeterminate`
    (rework.py's `_indeterminate` leaves the gate pending, rework_count
    untouched, and says "verify-begin --resume re-runs it"). SKILL.md
    documents `--resume` for both; before this fix the flag was accepted and
    never read, so a blind re-call silently re-ran a gate that had just hung
    or timed out with no acknowledgment anything was done about it. Refuse —
    never halt the plan over this, it is a missing flag, not a broken one."""
    return {"action": "requires-resume", "session": session_id,
            "reason": (
                f"session {session_id} has an open verify pass (outcome="
                f"{state.get('outcome')!r}) from an earlier verify-begin call — this "
                "looks like a crash-interrupted pass, or a retry after a gate came back "
                "`indeterminate`. Pass --resume to continue it deliberately (fix the "
                "cause named in the gate's feedback_file first, if one was written).")}


def stale_closeout(session_id, state, co, *, strict=False):
    """ONE closeout, ONE verdict. After a `rework` verdict the next pass needs a
    closeout `apply` persisted AFTER that verdict; the one that failed is not
    re-verified. Returns the refusal payload, or None when the pass may open.
    `strict` is the `verify-run` door: a rework verdict closes the pass outright —
    only `verify-begin` (on a fresh closeout) opens the next one."""
    if state.get("outcome") != "rework":
        return None
    seen = state.get("closeout_persisted_at")
    now = (co or {}).get("_persisted_at")
    if strict or (seen is not None and now == seen):
        return {"action": "stale-closeout", "session": session_id,
                "rework_count": state.get("rework_count"),
                "reason": (f"session {session_id}'s closeout on disk is the one that already "
                           f"failed (rework {state.get('rework_count')}); its gates do not run "
                           "again. Re-dispatch through `begin --sessions "
                           f"{session_id}` (it computes the escalation rung), `apply` the new "
                           "closeout, then `verify-begin`.")}
    return None


def hand_pass_refusal(session_id, state, gates, gate):
    """Why `verify-record` may not hand-pass `gate`, or None. A rework verdict
    closed the pass (stale closeout); an argv gate is run by `verify-run-argv`,
    never reported by hand; an unknown name is an error, not a pass."""
    if state.get("outcome") == "rework":
        return stale_closeout(session_id, state, None, strict=True)
    g = gate_by_name(gates, gate)
    if g is None or g["kind"] == "argv":
        return {"action": "error", "message": f"{session_id} {gate!r} " + (
            "is an argv gate; a script must run it" if g else "names no gate")}
    return None


def is_review_gate(g):
    """A gate that asks a reviewer: skill-kind, or an argv gate that runs
    llm_review_gate.py (llm-review-*, cross-family-review-*)."""
    return g["kind"] == "skill" or any("llm_review_gate.py" in a for a in g.get("argv") or [])


def reviews_first(gates):
    """Fix rounds: run review gates before the test gates. A review
    finding sends the session back for another round, so a test run spent before
    it is wasted (on one session: over an hour of passing tests before a
    review failed). Stable inside each group; first-pass order is untouched."""
    return sorted(gates, key=lambda g: not is_review_gate(g))


def adversarial_first(manifest, session_id, state, gates):
    """True on the FIRST fix round of a security_sensitive session whose failed review named a
    "Class:". Then the declared adversarial-review gate runs before the next medium round: on
    a-correctness-goal-for-repo-health s01 it ran only after 4 medium rounds and
    found a HIGH that round 1 could have carried. Once only (rework_count == 1)."""
    import manifest_io as mio
    sess = mio.session_by_id(manifest).get(session_id) or {}
    if "security_sensitive" not in (sess.get("peer_triggers") or []) or state.get("rework_count") != 1:
        return False
    return any("Class:" in (text or "") for name, text in (state.get("failures") or {}).items()
               if (g := gate_by_name(gates, name)) and is_review_gate(g))


def fix_round_order(gates, manifest, session_id, state):
    """The gate order of a rework pass: reviews first, and the adversarial gate ahead of the
    other reviews on the one round adversarial_first picks. Stable inside each group."""
    adv = adversarial_first(manifest, session_id, state, gates)
    return sorted(reviews_first(gates), key=lambda g: not (adv and g["name"].endswith("adversarial-review")))


def run_argv(plan_dir, session_id, g, dry_run):
    """Run argv gate `g` for `verify` and return its result dict. A dry run returns
    the gate's `fixture_fake` (or a plain pass) and runs nothing. A real run is
    timed and logged as a `gate_run` event, as land logs its gates."""
    fake = g.get("fixture_fake")
    if dry_run and fake:
        return {"returncode": fake.get("returncode", 0), "stdout": fake.get("stdout", ""),
                "stderr": fake.get("stderr", "")}
    if dry_run:
        return {"returncode": 0, "stdout": "(dry-run pass)", "stderr": ""}
    import gate_timing as gt
    import land_env as lev
    import locked_checks as lc
    import plan_scope as pscope
    import review_context as rvs
    import ship_state_io as ssio

    cwd = pscope.gate_cwd(plan_dir, session_id, g)
    problem = lev.gate_problem(cwd, g["argv"])
    if problem:   # returncode None = indeterminate: never charged as a rework
        return {"returncode": None, "stdout": "", "stderr": problem}
    try:
        locked = lc.is_locked(plan_dir, session_id)
    except lc.LockRefused as e:   # the host's uv folder, not the worker's work: indeterminate
        return {"returncode": None, "stdout": "", "stderr": str(e), "error": "lock-refused"}
    env = rvs.declared_env(g, plan_dir, session_id, cwd)
    allow = g.get("env_allowlist") or []   # a registry may declare null
    if locked:   # `uv run --active` follows VIRTUAL_ENV in-tree
        allow = [k for k in allow if k != "VIRTUAL_ENV"]
    # A locked session's uv preparation and locks: only for a LOCAL run (remote_gate picks the lane)
    local_env = (lambda: lc.local_gate(plan_dir, session_id, cwd=cwd, locked=True)) if locked else None
    t0 = gt.now()
    import remote_gate as rg   # a gate with `remote` runs on AWS; session verify runs before any commit, so check untracked files
    try:
        res = rg.execute({**g, "env_allowlist": allow}, cwd, g.get("timeout", 1200), env, plan_dir, "verify",
                         session_id, untracked_check=True, local_env=local_env)
    except lc.LockRefused as e:   # a busy lock, a tombstone or an untrusted uv folder: indeterminate
        return {"returncode": None, "stdout": "", "stderr": str(e), "error": "lock-refused"}
    gt.log_run(plan_dir, "verify", session_id, g["name"], gt.ms_since(t0) / 1000,
               ssio.argv_outcome(res, g.get("indeterminate_exit")), res.get("stdout") or "", res)
    return res
