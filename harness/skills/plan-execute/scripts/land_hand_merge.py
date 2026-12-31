"""`land-verify` for a pull request merged by hand before the plan's own gates vouched for it:
no local run finished on the head, or commits came after the last checked one (issue 892).
The owner's note plus green GitHub checks on that head let the plan close.

Also the owner's "merge anyway" for a parked run with a failed review, before any merge."""
from __future__ import annotations

import land_answer as la
import land_gate as lgt
import land_gate_parallel as lgp
import land_pr_merged as lpm
import land_start as lsg
import land_state as lst
import run_state_io as rsi
import safe_json as sj

_OK = ("SUCCESS", "SKIPPED", "NEUTRAL")


RED_REVIEW_PARKS = ("gate-failed", "repair-exhausted", "repair-same-failures", "repair-stagnated")


def _repair_not_started(plan_dir, st):
    """Is the land waiting for a repair session that never ran?"""
    rounds = sj.get_list(sj.get_dict(st, "repair", {}), "rounds", [])
    if st.get("state") != "repairing" or not rounds:
        return False
    sid = sj.get_dict(sj.get_dict(rounds[-1], "directive", {}), "add_session", {}).get("sid")
    return bool(sid) and lsg._status(plan_dir, sid) in (None, "TODO")


def red_reviews(st, plan_dir=None):
    """(failed review gates, gate_key) of a run parked on them, or None. The owner may accept a
    failed review; a failed test stays red. The answer is bound to the tree the review read.
    With `plan_dir`, a repair session that never started counts as parked too."""
    waiting = plan_dir is not None and _repair_not_started(plan_dir, st)
    if not waiting and (st.get("state") != "parked"
                        or sj.get_dict(st, "park", {}).get("kind") not in RED_REVIEW_PARKS):
        return None
    key = sj.get_dict(st, "pr_gated", {}).get("gate_key") if st.get("lane") == "pr" else st.get("gate_key")
    if not key or st.get("gates_key") != key:     # the results are of an older tree: never accept them
        return None
    failed = None if waiting else sj.get_list(st["park"], "failed", [])
    red = [r["gate_id"] for r in sj.get_list(st, "gates", [])
           if (failed is None or r["gate_id"] in failed) and la.effective_gate_outcome(r) == "fail"
           and lgp.is_review(r["gate_id"], {"skill": r["gate_id"]})]
    return (red, key) if red else None


def answer(plan_dir, ctx, st, decision, note):
    """The `land-verify` answer for such a plan; None leaves the other parks to `land_verify`."""
    if st.get("state") != "parked" or (st.get("park") or {}).get("kind") != "pr-merged-unexpected":
        return None
    url = sj.get_str(st, "pr_url")
    try:
        pr = lpm.gh_object(["pr", "view", url, "--json", "state,headRefOid,baseRefName,statusCheckRollup"], ctx["root"])
    except lpm.GhFailed as e:
        return {"action": "error", "message": f"cannot read {url}: {e}"}
    head = sj.get_str(pr, "headRefOid")
    if head == (st.get("pr_head") or st.get("reviewed_sha")) and lpm.merged_red_gates(st):
        return None   # the red-gate answer in `land_verify`
    outcomes = [str(sj.as_dict(r).get("conclusion") or sj.as_dict(r).get("state") or "PENDING")
                for r in sj.get_list(pr, "statusCheckRollup", [])]
    if pr.get("state") != "MERGED" or pr.get("baseRefName") != ctx["default"] or not head:
        why = f"{url} is not merged into {ctx['default']}"
    elif "SUCCESS" not in outcomes or set(outcomes) - set(_OK):
        why = f"the GitHub checks on {head} are not all green ({', '.join(sorted(set(outcomes))) or 'none'})"
    elif decision != lgt.VERIFIED_ON_BOX:
        why = "nothing to record: the merge already happened, so revert it or repair the default branch"
    elif not (note or "").strip():
        why = "say what you checked on the merged main (--note)"
    else:
        st["hand_merge"] = {"head": head, "note": note, "recorded_at": lst.now()}
        lst.save(plan_dir, ctx, st)
        rsi.log_event(plan_dir, "plan_land_verified", session_ids=[], slug=ctx["slug"],
                      decision=decision, head=head, note=note)
        return {"action": "land-verified", "decision": decision, "head": head, "note": note,
                "next": f"run.py land {plan_dir}"}
    return {"action": "error", "message": why}
