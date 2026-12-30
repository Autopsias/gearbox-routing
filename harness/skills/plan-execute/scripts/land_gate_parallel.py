"""Concurrent runner for disjoint ``argv`` land gates.

Skill gates still settle via ``invoke-skill`` round trips (preserving any argv
gates that precede an unsettled skill gate in ``gates`` order). Once a batch of
pending ``argv`` gates is ready, it is partitioned into disjoint resource lanes:

* ``remote``: gates with ``bool(g.get("remote"))`` (e.g. ``ci-check`` on AWS).
* ``review``: LLM review gates (``llm-review-*``, ``cross-family-review-*``, or
  ``llm_review_gate.py`` in ``argv``) that take no local ``govrun`` slot.
* ``local``: all other ``argv`` gates (e.g. ``full-suite-gate``).

``remote`` and ``review`` gates run concurrently with each other and with
``local``; gates within ``local`` run strictly sequentially so two local test
gates never contend on the Mac. All mutations to ``st``, ``save()`` and
``lease_guard.renew_or_park()`` are serialized through a shared lock, and
results are assembled in deterministic ``gates`` order.
"""

from concurrent.futures import ThreadPoolExecutor
import threading

import gate_files
import land_broker as lbk
import land_round as lrd
import land_state as lst
import review_surface_guard as rsg
import run_state_io as rsi
import untrusted_block as ub
from land_state import park, save


def _prior_plan_head(rec, key):
    """Return prior round's plan_head from ``rec['gate_key']`` when it differs from ``key``."""
    prior_key = (rec or {}).get("gate_key") or ""
    p_parts, c_parts = prior_key.split(":"), (key or "").split(":")
    if len(p_parts) >= 2 and p_parts[1] and (len(c_parts) < 2 or p_parts[1] != c_parts[1]):
        return p_parts[1]
    return None


def park_skill_gate_failed(plan_dir, ctx, st, gid, rec):
    """Park the land immediately on a failed ``adversarial-review`` skill gate."""
    rec = rec or {}
    extra = {"gate": gid, "result_file": rec.get("result_file")}
    review_id = (rec.get("review_id") or (st.get("review_ids") or {}).get(gid)
                 or st.get("last_review_id"))
    if review_id:
        extra["review_id"] = review_id
    return park(plan_dir, ctx, st, "skill-gate-failed",
                lrd.skill_fail_brief(plan_dir, gid, rec), **extra)


def _uncovered_data_files(ctx, st, surface=None, base_excludes=None):
    """Build the ``uncovered_data_files`` warning payload without mutating the surface."""
    cwd, base = st.get("land_path"), st.get("expected")
    if surface is None:
        if not cwd or not base:
            return rsg.directive_payload([])
        files = gate_files.changed_files(cwd, base)
        if files is None:
            return rsg.directive_payload([])
        slug = (ctx or {}).get("slug")
        if slug:
            pathspec = f"{lst.ps.PLANS_DIR}/{slug}"
            surface = [f for f in files if f != pathspec and not f.startswith(pathspec + "/")]
        else:
            surface = files
    if base_excludes is None:
        base_excludes = rsg.base_excludes(cwd, base) if cwd and base else []
    return rsg.directive_payload(rsg.uncovered(surface, base_excludes))


BLOCKING_RULE_NOTE = (
    "Blocking rule: only a finding that breaks the plan's stated goal or one of its "
    "invariants blocks; every other finding goes to the follow-up list "
    "(verify-gates.md §Land review stop rules). Write the plan's goal and invariants "
    "word for word into the brief, or the owner's own rule replaces this line."
)


def skill_directive(plan_dir, ctx, st, gid, g, key, files_examined, *, surface=None, base_excludes=None):
    """Return ``(rec, None)`` when skill gate ``gid`` is settled for ``key``,
    ``(None, park_directive)`` when ``adversarial-review`` is settled as failed,
    else save ``gate_key`` and return ``(None, invoke-skill directive)``."""
    lrd.note_round_start(plan_dir, ctx, st, key)
    rec = (st.get("skill_gates") or {}).get(gid)
    if not rec or rec.get("gate_key") != key:
        review_id = lrd.new_review_id()
        st["gate_key"] = key
        st.setdefault("review_ids", {})[gid] = review_id
        st["last_review_id"] = review_id
        save(plan_dir, ctx, st)
        # Every round, not only a re-review: an unscoped review fails round after round on new edge cases.
        args = f"{g.get('args', '')}\n\n{BLOCKING_RULE_NOTE}".strip()
        prior = _prior_plan_head(rec, key)
        if prior:
            delta_note = (
                f"Re-review ONLY the fix delta (git diff {prior}..HEAD) under "
                "verify-gates.md §Land review stop rules (Blocking rule: only "
                "goal/invariant breaks block; other findings go to follow-ups)."
            )
            args = f"{args}\n\n{delta_note}".strip()
        directive = {"action": "invoke-skill", "skill": g["skill"], "args": args,
                     "gate": gid, "cwd": st["land_path"], "stage": "land-regate",
                     "gate_key": key, "review_id": review_id, "files_examined": files_examined,
                     "uncovered_data_files": _uncovered_data_files(ctx, st, surface=surface,
                                                                   base_excludes=base_excludes),
                     "stale_cwd_pids": lbk.stale_cwd_pids(st["land_path"]),
                     "record_with": f"run.py land-record {plan_dir} --gate {gid} --status passed|failed"}
        if prior:
            directive["prior_plan_head"] = prior
        lrd.stamp(st, directive)
        rsi.log_event(plan_dir, "plan_land_review_requested", session_ids=[],
                      slug=(ctx or {}).get("slug"), gate=gid, gate_key=key,
                      round=lrd.round_number(st), review_id=review_id)
        return None, directive
    if gid == lrd.STOP_ON_FAIL_SKILL and rec.get("outcome") == "fail":
        return None, park_skill_gate_failed(plan_dir, ctx, st, gid, rec)
    return rec, None


#: Runs first and alone: a failed one stops the land before any model is asked to review.
FIRST_GATE = "acceptance-closeout"


def closeout_brief(plan_dir, rec):
    """The park brief for a failed `FIRST_GATE`, both lanes."""
    import start_merge as sm  # noqa: PLC0415 -- only a stopped merge needs it
    return (f"the {FIRST_GATE} gate FAILED, so no model review was requested. Nothing was merged.\n"
            "Fix: get new command output that changes the verdict; or, when the owner accepts a gap (under --auto, a "
            "result that is only better than its goal needs no card: autonomous-mode.md, 'Do not ask'), "
            f"record their words with `run.py land-waive {plan_dir} --criterion <N> --words-file <F>`. "
            f"Then run `run.py land {plan_dir}` again.{sm.criteria_said(plan_dir)}\n\n{ub.gate_block(rec.get('excerpt', ''))}")


def lane_for(gid, g):
    """Classify one ``argv`` gate into ``remote``, ``review``, or ``local``."""
    if g.get("remote"):
        return "remote"
    argv = g.get("argv") or []
    if (gid.startswith(("llm-review-", "cross-family-review-"))
            or any("llm_review_gate.py" in a for a in argv)):
        return "review"
    return "local"


def is_review(gid, g):
    """A review command or a review skill (`review`, `adversarial-review`), not a test or deploy skill."""
    return lane_for(gid, g) == "review" or str(g.get("skill") or "").endswith("review")


def _run_local_lane(items, run_one, lock):
    out = []
    for gid, g in items:
        rec = run_one(gid, g, lock)
        out.append((gid, rec))
        if "action" in rec:
            break
    return out


def run_argv_batch(pending, run_one):
    """Run ``pending`` ``[(gid, g), ...]`` across disjoint lanes.

    Returns ``(outcomes, park_directive)`` where ``outcomes`` maps ``gid`` to
    its record and ``park_directive`` is the first park dict in ``pending``
    order (or ``None`` when no gate parked).
    """
    if not pending:
        return {}, None
    lock = threading.Lock()
    local_items = [(gid, g) for gid, g in pending if lane_for(gid, g) == "local"]
    concurrent_items = [(gid, g) for gid, g in pending if lane_for(gid, g) != "local"]

    tasks = []
    for gid, g in concurrent_items:
        tasks.append((lambda gid=gid, g=g: [(gid, run_one(gid, g, lock))]))
    if local_items:
        tasks.append((lambda: _run_local_lane(local_items, run_one, lock)))

    outcomes = {}
    if len(tasks) == 1:
        for gid, rec in tasks[0]():
            outcomes[gid] = rec
    else:
        with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            futs = [pool.submit(fn) for fn in tasks]
            for fut in futs:
                for gid, rec in fut.result():
                    outcomes[gid] = rec

    for gid, _ in pending:
        rec = outcomes.get(gid)
        if rec is not None and "action" in rec:
            return outcomes, rec
    return outcomes, None


def run_gates(gates, *, skill_handler, cached_lookup, run_one, bare):
    """Execute ``gates`` in deterministic order, parallelizing each contiguous
    batch of pending ``argv`` gates between skill checkpoints.

    Returns ``(results, ran, directive)`` where ``directive`` is an
    ``invoke-skill`` or park dict when execution must stop early, else ``None``.
    """
    results, ran, i = [], 0, 0
    gates = sorted(gates, key=lambda kv: kv[0] != FIRST_GATE)
    while i < len(gates):
        gid, g = gates[i]
        if g["kind"] == "skill":
            rec, directive = skill_handler(gid, g)
            if directive is not None:
                return results, ran, directive
            results.append({"gate_id": gid, "wall_s": None, **bare(rec)})
            i += 1
            continue

        batch = []
        while i < len(gates) and gates[i][1]["kind"] != "skill":
            batch.append(gates[i])
            i += 1
            if batch[-1][0] == FIRST_GATE:
                break

        cached, pending = {}, []
        for bgid, bg in batch:
            rec = cached_lookup(bgid)
            if rec is not None:
                cached[bgid] = rec
            else:
                pending.append((bgid, bg))

        outcomes, park_dir = run_argv_batch(pending, run_one)
        if park_dir is not None:
            return results, ran, park_dir
        ran += len(pending)
        for bgid, _ in batch:
            rec = cached.get(bgid) or outcomes[bgid]
            results.append({"wall_s": None, **bare(rec)})

    return results, ran, None
