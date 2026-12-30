"""The PR Lane's land telemetry (plan-isolation-contract.md §19.5): one `plan_land_start` per
attempt with its restart reason, one `plan_land_complete` per invocation. Split out of
`land_pr.py`, which re-exports both names for its callers (`land_route`, `land_pr_merged`).
"""
from __future__ import annotations

import hashlib
import re

import land_gate_aux as lga
import land_state as lst
import run_state_io as rsi
import safe_json as sj
from worktree import git

_OUTCOMES = {"landed": "landed", "pr-ready": "pr-ready", "pr-queued": "pr-queued",
             "land-parked": "parked", "invoke-skill": "parked", "land-repair": "repair"}
PUBLISH_SLOT_RE = re.compile(r"merge-when-green:\s*publish-slot\s+waited=(\d+(?:\.\d+)?)s\s+ticket=(\S+)")


def tree_id(ctx, stop_cls):
    """The plan branch's content without its own record. Each land commits the record again (its
    log grows), so a verdict keyed on the commit could never be used by the land after it."""
    rc, out, err = git(["ls-tree", "-r", "-z", "--full-tree", "HEAD"], ctx["plan_tree"], strip=False)
    if rc:
        raise stop_cls("head-unreadable", f"git ls-tree HEAD failed: {err[:500]}")
    if names := lst.hidden(ctx["plan_tree"]):
        raise stop_cls("hidden-edit", f"git hides {len(names)} file(s) of {ctx['plan_tree']} from `git status`, so a gate "
                       f"could pass on text that is not committed: {names[:5]}. Run `git update-index --no-skip-worktree "
                       "--no-assume-unchanged -- <file>` there, commit or drop the edit, and land again.")
    own = f"\t_plans/{ctx['slug']}/"
    rows = [r for r in out.split("\0") if own not in r]
    return hashlib.sha256("\0".join(rows).encode()).hexdigest()


def excludes(ctx, base):
    """What no review reads: the plan's record and the base's `.review-exclude` paths."""
    return [f"_plans/{ctx['slug']}", *lga.base_excludes(ctx["plan_tree"], base)]


def record_carry(st, carry_res):
    """Accumulate carried review gates across restarts; never populates `executed` from planned `rerun`."""
    if not isinstance(carry_res, dict):
        return
    if carry_res.get("decision") != "noop":
        st["carry_reason"] = carry_res.get("reason")
        carried = [g for g in (carry_res.get("carried") or []) if isinstance(g, str)]
        if carried:
            st.setdefault("carried_reviews", []).extend(carried)


def record_executed(st, gid):
    """Record a gate that actually executed (never called for planned-only reruns or carried passes)."""
    if isinstance(gid, str) and gid:
        st.setdefault("executed", []).append(gid)


def add_publish_wait(st, waited_s):
    """Accumulate publish-queue wait seconds across restarts."""
    st["publish_queue_wait_s"] = round(float(st.get("publish_queue_wait_s") or 0.0) + max(0.0, float(waited_s)), 3)


def record_publish_output(plan_dir, ctx, st, text):
    """Parse `merge-when-green: publish-slot` lines into `run.ndjson` (`land_publish_queue`) and `st`."""
    found = False
    for waited_str, ticket_id in PUBLISH_SLOT_RE.findall(text or ""):
        waited_s = float(waited_str)
        add_publish_wait(st, waited_s)
        rsi.log_event(plan_dir, "land_publish_queue", phase="acquired", plan=ctx["slug"],
                      ticket_id=ticket_id, waited_s=waited_s)
        found = True
    return found


_RESULT_LINE_RE = re.compile(r"^(?:merge-when-green:\s*)?(?:NO MERGE\b|MERGE REFUSED\b)")


def _terminal_result_line(said):
    """Return the final terminal helper result line (never PR title/body or checking lines)."""
    matches = [ln.strip() for ln in (said or "").splitlines() if _RESULT_LINE_RE.match(ln.strip())]
    return matches[-1] if matches else ""


def check_merge_exit(ctx, st, url, reviewed, rc, said, merge, stop_cls, base_moved_cls):
    """Map helper exit codes and exact terminal refusal lines to Stop/BaseMoved (G7, W8)."""
    if rc == 5:
        raise stop_cls("merge-uncertain", f"merge outcome of {url} is uncertain (GitHub state unreadable). "
                       f"Check GitHub before landing again:\n{said}", helper_exit=rc)
    if rc == 0:
        return
    term = _terminal_result_line(said)
    if "head commit moved" in term:
        raise stop_cls("head-moved", f"{url} no longer has {reviewed[:12]} as its head:\n{said}", helper_exit=rc)
    if (
        "base commit moved" in term
        or (rc == 3 and "Base branch was modified" in term and "merge call refused:" in term)
    ):
        raise base_moved_cls("base-moved", f"{ctx['default']} moved after the local gates ran on "
                             f"{st['base_sha'][:12]}. Nothing was merged. Land again:\n{said}", helper_exit=rc)
    if "base branch moved" in term:
        raise stop_cls("pr-unusable", f"{url} no longer merges into {ctx['default']}. Retarget it and land again:\n"
                       f"{said}", helper_exit=rc)
    if "deadline expired" in term and "merge not confirmed, needs a person" not in term:
        raise stop_cls("auto-clock-expired", f"plan active wall-clock expired before merge of {url}:\n{said}",
                       rail="circuit_breaker", helper_exit=rc)


def track_restart(restarts, carry, ctx, base, gates, lpc, max_uncarried, base_moved_cls):
    """Update carried/uncarried base-restart counters once per restart iteration (G8)."""
    if restarts is None:
        return
    restarts["can_carry"] = lpc.mode() == "on" and any(lpc.is_carryable_review_gate(gid, g) for gid, g in gates)
    if restarts["total"] > restarts["counted"]:
        restarts["counted"] = restarts["total"]
        restarts["carried" if carry.get("carried") else "uncarried"] += 1
        if restarts["uncarried"] > max_uncarried:
            raise base_moved_cls("base-moved", f"{ctx['default']} moved after the local gates ran on {base[:12]} "
                                 f"({restarts['uncarried']} uncarried / {restarts['total']} total restarts). "
                                 "Nothing was merged. Land again.")


def _start(plan_dir, ctx, st, lane, base, reviewed, auto, again=False):
    """`again`: the same invocation re-synced after the helper said the base moved (no new start event)."""
    previous = st.get("reviewed_sha")
    if previous and previous != reviewed:
        st["restarts"] = int(st.get("restarts", 0)) + 1
        rounds = sj.get_list(sj.get_dict(st, "repair"), "rounds", [])
        repaired = bool(rounds) and st.get("head_moved") and not rounds[-1].get("restarted")
        if repaired:
            rounds[-1]["restarted"] = True    # the first land that sees new commits after a round
        st["restart_reason"] = ("repair-round" if repaired else "base-moved" if again or st.get("base_sha") != base
                                else "head-moved" if st.get("head_moved") else "resumed")
    if st.get("gates_sha") != reviewed:
        st.pop("gates", None)
        st.pop("gates_sha", None)
    if again:
        st["base_sha"] = base
        lst.save(plan_dir, ctx, st)
        return
    st["attempt"] = int(st.get("attempt", 0)) + 1
    st.setdefault("started_at", lst.now())
    st["base_sha"] = base
    st["auto"] = auto                     # an owner's answer continues the land the same way
    if auto:
        st.pop("no_auto_land", None)
    lst.save(plan_dir, ctx, st)
    rsi.log_event(plan_dir, "plan_land_start", plan=ctx["slug"], lane=lane["lane"], reason=lane["reason"],
                  attempt=st["attempt"], auto=auto, base_sha=base)


def _complete(plan_dir, ctx, st, started, out, lane="pr"):
    """One `plan_land_complete` per invocation; with no start it is a park before any lane."""
    action = (out or {}).get("action")
    outcome = _OUTCOMES.get(action, "error")
    first = sj.parse_iso_aware(st.get("started_at")) if started else None
    wall = (sj.parse_iso_aware(lst.now()) - first).total_seconds() if first else 0
    park = ((out or {}).get("kind") or action) if outcome == "parked" else None
    rsi.log_event(plan_dir, "plan_land_complete", plan=ctx["slug"], lane=lane if started else "park",
                  wall_s=wall, restarts=st.get("restarts", 0) if started else 0,
                  restart_reason=st.get("restart_reason") if started else None, outcome=outcome,
                  reviewed_sha=st.get("reviewed_sha") if started else None,
                  landed_sha=st.get("landed_sha") if started else None,
                  pr_url=st.get("pr_url") if started else None, park_reason=park, load1=lst.load1(),
                  carried_reviews=list(st.get("carried_reviews") or []) if started else [],
                  carry_reason=st.get("carry_reason") if started else None,
                  executed=list(st.get("executed") or []) if started else [],
                  publish_queue_wait_s=round(float(st.get("publish_queue_wait_s") or 0.0), 3) if started else 0.0)
