"""Small helpers for the land re-gate, kept out of land_gate.py (500-LOC ratchet)."""

from worktree import git
import verifier_park as vpk
from land_state import park

#: govrun's own words for "waited for a free test slot, ran nothing" (scripts/govrun_locks.py).
QUEUE_TIMEOUT = "queue timeout, not a test failure"


def base_excludes(cwd, base):
    """`.review-exclude` path prefixes (one a line, `#` comments) AS THE BASE HOLDS
    THEM -- never the plan's copy, so a plan cannot drop its own code from its
    land review by editing the list. For data such as stored defect samples."""
    rc, out, _ = git(["show", f"{base}:.review-exclude"], cwd)
    if rc != 0:
        return []
    return [x.strip() for x in out.splitlines() if x.strip() and not x.lstrip().startswith("#")]


def queue_line(out):
    """govrun's queue-timeout line, which names the slot holder; None when there is none."""
    return next((ln.strip() for ln in out.splitlines() if QUEUE_TIMEOUT in ln), None)


def queue_note(results):
    """The brief's lines naming who held the test slot when a gate's queue wait ran out."""
    lines = [f"  {r['gate_id']}: {r['queue_line']}" for r in results if r.get("queue_line")]
    return ("A govrun queue timeout is not a test failure: the gate waited for a free test "
            "slot and ran no test. Slot holder, as govrun reported it:\n" + "\n".join(lines) + "\n\n") if lines else ""


def decision_of(rec, *, skill=False):
    """Classify a settled gate record as reused, carried, cached, or executed."""
    if rec.get("reused_from"):
        return "reused"
    if rec.get("carried_from"):
        return "carried"
    return "executed" if skill else "cached"


def run_with_decisions(lgp, gates, *, skill_handler, cached_lookup, run_one, bare):
    """Run ``lgp.run_gates`` while recording each gate's reuse/carry/cache/execute decision."""
    decisions = {}

    def _skill(gid, g):
        rec, directive = skill_handler(gid, g)
        if directive is None and rec is not None:
            decisions[gid] = decision_of(rec, skill=True)
        return rec, directive

    def _cached(gid):
        rec = cached_lookup(gid)
        if rec is not None:
            decisions[gid] = decision_of(rec)
        return rec

    results, ran, early_out = lgp.run_gates(
        gates, skill_handler=_skill, cached_lookup=_cached, run_one=run_one, bare=bare)
    if early_out is None:
        for r in results:
            decisions.setdefault(r["gate_id"], "executed")
    return results, ran, early_out, decisions


def park_on_box(plan_dir, ctx, st, gates, results, excerpt, *, on_box_park, verified_on_box, blocked):
    """§5.1b at LAND scope — no model may review this merged tree, so a human must."""
    per_gate = {r["gate_id"]: r.get("cause") for r in results if r["outcome"] == "on-box"}
    causes = sorted({c for c in per_gate.values() if c})
    return park(
        plan_dir, ctx, st, on_box_park,
        f"LAND PARKED — NO MODEL MAY REVIEW THIS MERGED TREE: {gates}.\n\n"
        + "\n".join(f"  {c}: {vpk.reason_for(c)}" for c in causes)
        + "\n\nThat is a POLICY answer, not a timeout: it is decided before the tree is "
        "read and it is identical on every retry, so re-running `land` cannot clear it "
        "and this is deliberately NOT the `gate-indeterminate` park. Nothing was pushed "
        "and nothing is claimed about the tree.\n\nReview it yourself — the merged "
        "candidate is already checked out:\n\n"
        f"  cd {st.get('land_path')}\n"
        f"  git diff {st.get('expected')}..HEAD\n\n"
        "Then record what you found — one of exactly two:\n\n"
        f"  run.py land-verify {plan_dir} --decision {verified_on_box} --note '<what you checked>'\n"
        f"  run.py land {plan_dir}\n"
        "    You reviewed the merged tree and it is sound. The gate is recorded "
        f"`{verified_on_box}` — its OWN outcome, never `pass` — and the land goes on to "
        "ask for your ack.\n\n"
        f"  run.py land-verify {plan_dir} --decision {blocked} --note '<why>'\n"
        "    It is not sound, or you will not review it. The land parks and nothing "
        "ships.\n\nEither answer is bound to THIS candidate (plan head, merge, gate set). "
        "Move any of them and you are asked again — you will never land a tree you did "
        f"not see.\n\n{excerpt}",
        on_box=gates, causes=causes, on_box_causes=per_gate)
