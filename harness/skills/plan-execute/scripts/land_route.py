"""land_route.py — the two-lane switch for `run.py land`, `land-resume` and `finish` (§19, s05).

ON BY DEFAULT (owner decision; supersedes 2026-11-29 opt-in). The two-lane router
runs by default unless the operator opts out via `PLAN_EXECUTE_TWO_LANE=0` or `--legacy-land`
on `land` / `land-resume` (`PLAN_EXECUTE_TWO_LANE=1` and `--two-lane` remain accepted). A land
whose `land.json` holds `lane` started two-lane, so it always continues two-lane. A `land.json`
with no `lane` belongs to a land that started on the old path, and the old path keeps it: it
owns its land worktree and reservation.

The router picks the lane with `land_lane.classify_range` on the plan branch, stamps it in
`land.json` and runs `land_pr` (PR Lane) or `land_local` (Local Lane). Each lane classifies
again on the tree it will land (the PR Lane after merging the default branch in), and answers
`lane-not-pr` / `lane-not-local` when the other lane applies: the router then switches once.
"""
from __future__ import annotations

import sys
from pathlib import Path

import auto_land as al
import land_answer as la
import land_lane as ll
import land_state as lst
import run_state_io as rsi

ENV = "PLAN_EXECUTE_TWO_LANE"
OTHER_LANE = ("lane-not-pr", "lane-not-local")
WAITING = ("pr-ready", "pr-queued")
CLEAN = ("landed", *WAITING)          # §19.4: the exit-0 outcomes of `land` and `land-resume`


def _not_isolated():
    return {"action": "not-isolated",
            "message": "this plan has no isolated branch or worktree, so there is nothing to land "
                       "(§6's version gate, or §7.2's non-git target)."}


def _state(plan_dir):
    ctx = lst.context(plan_dir)
    return ctx, ((lst.load(plan_dir, ctx) or {}) if ctx else {})


def enabled(plan_dir, args=None):
    """True when this land runs two-lane: ON by default unless opted out via
    `--legacy-land` or `PLAN_EXECUTE_TWO_LANE=0`. Sticky True once `land.json` holds `lane`."""
    _, st = _state(str(Path(plan_dir).resolve()))
    return al.should_use_two_lane(plan_dir, args, st, env_name=ENV)


def _runner(lane):
    # Imported here: both lanes import `land`, which imports this module.
    if lane == ll.LANE_PR:
        import land_pr  # noqa: PLC0415
        return land_pr._land
    import land_local  # noqa: PLC0415
    return land_local._land


def _park(plan_dir, ctx, kind, brief, **extra):
    """A park before any lane: nothing is saved, so the next run classifies again."""
    import land_pr  # noqa: PLC0415 — the one writer of plan_land_complete
    out = {"action": "land-parked", "kind": kind, "brief": f"LAND PARKED — {brief}", **extra}
    lst.write_notice(plan_dir, out["brief"])
    land_pr._complete(plan_dir, ctx, {}, False, out)
    return out


def _pick(plan_dir, ctx):
    """(lane, None) or (None, the answer to return)."""
    tree = ctx.get("plan_tree")
    if not tree or not Path(tree).is_dir():
        return None, _park(plan_dir, ctx, "plan-worktree-missing",
                           f"the plan worktree {tree} is gone. Re-run `begin`.")
    pick = ll.classify_range(tree, ctx["upstream"], ctx["slug"], target=ctx["default"])
    if pick["lane"] == ll.LANE_SKIP:
        return None, _not_isolated()
    if pick["lane"] == ll.LANE_PARK:
        why = {k: v for k, v in pick.items() if v and k not in ("changed", "lane")}
        return None, _park(plan_dir, ctx, pick["reason"],
                           f"no land lane could be picked ({pick['reason']}): {why}", lane_pick=why)
    return pick["lane"], None


def route(plan_dir, auto=False, legacy=None):
    """Run (or resume) a two-lane land. The caller holds the per-plan run lock. `legacy`
    runs the old path for a land that started there."""
    ctx, st = _state(plan_dir)
    if ctx is None:
        return _not_isolated()
    if st and not st.get("lane") and legacy is not None:
        print(
            f"land_route: ignoring --two-lane — legacy land.json (state={st.get('state')}) "
            f"already exists at {lst.state_path(ctx['root'], ctx['slug'])}; "
            "remove land.json and its __land-* worktree to switch lanes.",
            file=sys.stderr,
        )
        return legacy(plan_dir)           # started before the cutover: the old path owns it
    lane = st.get("lane")
    if lane not in (ll.LANE_PR, ll.LANE_LOCAL):
        lane, answer = _pick(plan_dir, ctx)
        if answer is not None:
            return answer
    for _ in range(2):
        st = lst.load(plan_dir, ctx) or lst.new_state(ctx)
        if st.get("lane") != lane:
            st["lane"] = lane              # a resume continues two-lane without the switch
            lst.save(plan_dir, ctx, st)
        out = _runner(lane)(plan_dir, auto)
        if out.get("action") not in OTHER_LANE:
            return out
        if out.get("lane") == ll.LANE_SKIP:
            return _not_isolated()
        lane = out.get("lane")
        if lane not in (ll.LANE_PR, ll.LANE_LOCAL):
            break
    return _park(plan_dir, ctx, "lane-unsettled",
                 f"the PR Lane and the Local Lane each picked the other ({out}). Land again.")


def cli(plan_dir, args, legacy):
    """The `land` / `land-resume` seam. Switch off: exactly the old call."""
    def old(p):
        return legacy(p, cost_report=getattr(args, "cost_report", None))
    if not enabled(plan_dir, args):
        def run_legacy(p):
            ctx, st = _state(p)
            auto = al.sync_land_auto_mode(p, ctx, st, args)
            if (guard := al.enforce_auto_land_entry(p, auto, args=args)) is not None:
                return guard
            return old(p)
        return la.run_locked(plan_dir, run_legacy)

    def run_routed(p):
        ctx, st = _state(p)
        auto = al.sync_land_auto_mode(p, ctx, st, args)
        if (guard := al.enforce_auto_land_entry(p, auto, args=args)) is not None:
            return guard
        return route(p, auto, old)
    return la.run_locked(plan_dir, run_routed)


def answer(plan_dir, recorded, legacy):
    """`land-verify` / `land-record` after the answer is recorded. A two-lane land (`land.json`
    holds `lane`) continues through `route` with its effective auto mode; with no `lane` the old
    call runs exactly as before. The caller holds the per-plan run lock."""
    if recorded.get("action") == "error":
        return recorded
    st = _state(plan_dir)[1]
    if not st.get("lane"):
        return la.then_land(plan_dir, recorded, legacy)
    return {**route(plan_dir, al.is_auto_active(plan_dir, st)), "recorded": recorded}


def waiting(plan_dir, action, st):
    """`run.py plan` on a PR Lane land that waits for its merge: stop, never loop into `land`."""
    url, state = st.get("pr_url"), st.get("state")
    how = ("A merge was requested; GitHub merges it when the queue does." if state == "pr-queued"
           else f"A person merges it, or `run.py land-resume {plan_dir} --auto` merges it once green.")
    return {**action, "action": state, "lane": ll.LANE_PR, "pr_url": url,
            "hint": f"{url} waits for its merge. {how} Once it is merged, run "
                    f"`run.py finish {plan_dir}`. Do not run `land` again in a loop."}


def _finished(ctx):
    import land_pr_merged as lpm  # noqa: PLC0415 — it imports finish
    return bool(lpm._finish_record(ctx).get("finished_at"))


def finish(plan_dir, ctx):
    """`run.py finish` on a two-lane land, else None (the old finish runs). The lane already
    did the record, the cleanup and the fast-forward when it landed; finish only reconciles a
    pull request merged since (`reconcile_merged_pr`) and reports `landed_sha`."""
    if not ctx.get("isolated"):
        return None
    st = lst.load(plan_dir, ctx) or {}
    if not st.get("lane"):
        return None
    res = None
    if st.get("pr_url"):
        import land_pr_merged as lpm  # noqa: PLC0415 — it imports finish
        res = la.run_locked(str(plan_dir), lambda p: lpm.reconcile_merged_pr(p))
        st = lst.load(plan_dir, ctx) or {}
    out = {"plan": ctx["slug"], "mode": "apply", "lane": st["lane"], "default_branch": ctx["default"],
           "pr_url": st.get("pr_url"), "landed_sha": None, "park_reason": None,
           "checkout": (res or {}).get("checkout")}
    if res and res.get("action") != "landed":
        out.update(action="finish-parked", park_reason=res.get("kind") or res.get("action"),
                   brief=res.get("brief") or res.get("message") or str(res))
    elif st.get("state") == "landed" and st.get("landed_sha") and not _finished(ctx):
        out.update(action="finish-parked", park_reason="not-finalized", landed_sha=st["landed_sha"],
                   brief=f"FINISH PARKED — {st['landed_sha']} is on {ctx['default']}, but the land's last "
                         f"steps did not finish. Run `run.py land-resume {plan_dir}`, then finish again.")
    elif st.get("state") == "landed" and st.get("landed_sha"):
        out.update(action="finished", landed_sha=st["landed_sha"],
                   brief=f"FINISH {ctx['slug']}: landed {st['landed_sha']} on {ctx['default']} "
                         f"through the {st['lane']} lane. " + ((res or {}).get("message") or ""))
    else:
        url = st.get("pr_url")
        wait = (f"{url} is not merged yet. Merge it, or run `run.py land-resume {plan_dir} --auto`"
                if url else f"the land has not landed. Run `run.py land-resume {plan_dir}`")
        out.update(action="finish-parked", park_reason="not-landed",
                   brief=f"FINISH PARKED — {wait}, then run `run.py finish {plan_dir}` again.")
    rsi.log_event(str(plan_dir), "plan_finish" if out["action"] == "finished" else "plan_finish_parked",
                  session_ids=[], slug=ctx["slug"], mode="apply", action=out["action"],
                  lane=out["lane"], landed_sha=out["landed_sha"], park_reason=out["park_reason"])
    return out
