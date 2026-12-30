#!/usr/bin/env python3
"""land_local.py <plan_dir> [--auto] — the Local Lane of a plan land (plan-isolation-contract.md §19.7).

For a repo with no writable remote, or none whose PR workflows run for this diff: pin default,
merge `plan/<slug>` into a detached worktree (`--no-ff`), commit the plan record, run local gates,
then publish via leased fast-forward push or guarded local ref update. Without `--auto` (or when
held), nothing publishes until a person runs the command or `run.py land-ack`.
"""
from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

import auto_land as al
import land_answer as la
import land_brief as lb
import land_env as lev
import land_lane as ll
import land_local_publish as llpub
import land_pr as lp
import land_pr_merged as lpm
import land_pr_repair as lpr
import land_state as lst
import plan_record as prc
import plan_teardown as pt
import publish_auth as pa
import safe_json as sj
import worktree as wt
from land_pr import Stop
from worktree import git

NET_TIMEOUT_S = lp.NET_TIMEOUT_S
LOCAL_PUSH_TIMEOUT_S = 120    # bounded inside the publish window (never NET_TIMEOUT_S=600)
TREE_MARK = "__local-"        # only a temporary worktree this lane made is ever removed
READY_REF = "refs/plan-ready"  # keeps a gated, unpublished merge alive for the person who merges it
_now, _sleep, _mpw = time.time, time.sleep, llpub._mpw


def _push_target(ctx):
    """Writable remote by lane rule (or None), push URLs, lowercase `github_repo`, original `mutex_repo`."""
    try:
        remotes = ll._remotes(ctx["root"], ll.run_git)
    except ll.LaneError as e:
        raise Stop("git-error", str(e)) from e
    name, why = ll.pick_remote(remotes)
    if why == "remote-ambiguous":
        raise Stop(why, "several writable remotes and none is `origin`.")
    urls = remotes.get(name, [])
    ghs = {gh.lower(): gh for u in reversed(urls) if (gh := ll.github_repo(u))}
    raw = next(iter(ghs.values())) if len(ghs) == 1 else None
    return {"remote": name, "push_urls": urls, "github_repo": raw.lower() if raw else None, "mutex_repo": raw}


def _unchanged(plan_dir, ctx, deadline=None, guard=llpub.WINDOW_GUARD_S):
    """Park if push target or default branch changed while gates ran."""
    import land  # noqa: PLC0415 — as in `_land`
    eff = None if deadline is None else float(deadline) - float(guard)
    orig_ll_git, orig_land_git = ll.run_git, land.git
    if eff is not None:
        def _run_bounded(args, cwd, *, check=False, strip=True, timeout=NET_TIMEOUT_S):
            return git(args, cwd, check=check, strip=strip, timeout=lpm._remaining(eff, min(LOCAL_PUSH_TIMEOUT_S, float(timeout)), _now))
        setattr(ll, "run_git", _run_bounded)
        setattr(land, "git", _run_bounded)
    try:
        now = _push_target(ctx)
        if now != {k: ctx[k] for k in now}:
            raise Stop("remote-changed", f"the push target was {ctx['remote']} {ctx['push_urls']} when the gates "
                       f"started and is {now['remote']} {now['push_urls']} now. Nothing was published. Land again.")
        if eff is not None:
            lpm._remaining(eff, LOCAL_PUSH_TIMEOUT_S, _now)
        guard_res = land._preflight(plan_dir, ctx)
    finally:
        if eff is not None:
            setattr(ll, "run_git", orig_ll_git)
            setattr(land, "git", orig_land_git)
    if guard_res:
        raise Stop(guard_res.get("kind", "default-unresolved"), guard_res.get("brief") or guard_res.get("message"))


def _tip(ctx, timeout=NET_TIMEOUT_S, *, deadline=None, guard=llpub.WINDOW_GUARD_S):
    """The default branch as it is now: the remote's after a fetch, else the local one."""
    root, default, remote = ctx["root"], ctx["default"], ctx["remote"]
    eff = None if deadline is None else float(deadline) - float(guard)
    if remote:
        rc, _, err = git(["fetch", remote, default], root, timeout=lpm._remaining(eff, timeout, _now))
        if rc:
            raise Stop("fetch-failed", f"git fetch {remote} {default}: {err[:500]}")
    ref = f"refs/remotes/{remote}/{default}" if remote else f"refs/heads/{default}"
    tip = lpm._rev(lpm._git_bounded(eff, _now), root, ref, eff) if eff is not None else lst.rev(root, ref)
    if tip is None:
        raise Stop("default-unresolved", f"{ref} does not resolve.")
    return tip


def _ancestry(root, sha, ref):
    try:
        rc, _, _ = git(["merge-base", "--is-ancestor", sha, ref], root)
    except subprocess.TimeoutExpired:
        return None
    return True if rc == 0 else (False if rc == 1 else None)


def _published(ctx, sha):
    """True when every destination holds `sha`, False when cleanly absent, else Stop('publish-uncertain')."""
    urls = ctx["push_urls"] if ctx["remote"] else []
    if len(urls) > 1:
        return _all_destinations(ctx, urls, sha)
    if urls:
        fetch_rc, fetch_url, _ = git(["remote", "get-url", ctx["remote"]], ctx["root"])
        if fetch_rc != 0 or fetch_url != urls[0]:
            if (res := _holds(ctx, urls[0], sha)) is None:
                raise Stop("publish-uncertain", f"cannot read push destination {urls[0]} to verify {sha[:12]}; refusing to push again.")
            return res
    try:
        tip = _tip(ctx)
    except (Stop, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, Stop) and exc.kind != "fetch-failed":
            raise
        raise Stop("publish-uncertain", f"cannot read {ctx['default']} to verify {sha[:12]}: {exc}") from exc
    if (res := _ancestry(ctx["root"], sha, tip)) is None:
        raise Stop("publish-uncertain", f"cannot verify ancestry of {sha[:12]} against {ctx['default']}; refusing to push again.")
    return res


def _holds(ctx, url, sha):
    """True when `url` holds `sha`, False when cleanly absent, None when `url` could not be read."""
    try:
        rc, _, _ = git(["fetch", url, ctx["default"]], ctx["root"], timeout=NET_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return None
    return _ancestry(ctx["root"], sha, "FETCH_HEAD") if rc == 0 else None


def _all_destinations(ctx, urls, sha):
    """True if all push URLs hold `sha`, False if none do; Stop('partial-push'|'publish-uncertain') otherwise."""
    states = [(url, _holds(ctx, url, sha)) for url in urls]
    has = [u for u, s in states if s is True]
    unreadable = [u for u, s in states if s is None]
    missing = [u for u, s in states if s is False]
    if has and (missing or unreadable):
        git(["update-ref", f"{READY_REF}/{ctx['slug']}", sha], ctx["root"])     # keep it for the push below
        need = missing + unreadable
        commands = "\n".join("  " + shlex.join(["git", "-C", str(ctx["root"]), "push", url,
                                                f"{sha}:refs/heads/{ctx['default']}"]) for url in need)
        raise Stop("partial-push", f"{sha} reached only some push destinations. It is on: {has}. It is not on "
                   f"(or they cannot be read): {need}. Push it there, then land again:\n{commands}")
    if unreadable:
        raise Stop("publish-uncertain", f"cannot verify whether {sha[:12]} reached push destinations {unreadable}; "
                   "refusing to push again. Check the remote(s) before landing again.")
    return not missing


# --- the merged tree ----------------------------------------------------------------------
def _drop_tree(plan_dir, ctx, st):
    """Remove the temporary worktree an earlier step or run of this lane left."""
    path = sj.get_str(st, "land_path", "")
    if TREE_MARK not in Path(path).name:
        return
    if Path(path).exists():
        wt.teardown_worktree(ctx["root"], Path(path), True)
    git(["worktree", "prune"], ctx["root"])
    st.pop("land_path")
    lst.save(plan_dir, ctx, st)


def _plan_head(ctx, plan_dir=None, auto=False):
    """The plan branch's commit, from a clean plan worktree that has it checked out."""
    tree = ctx["plan_tree"]
    if not tree or not Path(tree).is_dir():
        raise Stop("plan-worktree-missing", f"the plan worktree {tree} is gone. Re-run `begin`.")
    head = git(["symbolic-ref", "--quiet", "--short", "HEAD"], tree)[1]
    if head != ctx["branch"]:
        raise Stop("plan-branch-not-checked-out", f"{tree} is on {head or 'no branch'!r}, not {ctx['branch']}.")
    if lst.porcelain(tree).strip() and not (plan_dir and al.try_auto_hygiene(plan_dir, ctx, tree, auto)):
        raise Stop("plan-worktree-dirty", f"{tree} holds uncommitted content. Commit or discard it.")
    return lst.rev(tree, "HEAD")


def _merge_tree(plan_dir, ctx, st, base, head):
    """A new detached worktree at `base` with the plan merged in and recorded: (path, its commit)."""
    import land_steps  # noqa: PLC0415 — for the `Verified:` line; s06 moves it before deleting that module
    path = str(Path(ctx["root"]) / wt.WORKTREE_DIRNAME / f"{ctx['slug']}{TREE_MARK}{uuid.uuid4().hex[:8]}")
    st["land_path"] = path                       # saved first: a killed run's tree is found again
    lst.save(plan_dir, ctx, st)
    rc, out, err = git(["worktree", "add", "--detach", path, base], ctx["root"], timeout=NET_TIMEOUT_S)
    if rc:
        raise Stop("land-worktree-failed", f"could not create {path}: {(err or out)[:1000]}")
    rc, out, err = git(["merge", "--no-ff", "-m", land_steps._land_message(plan_dir, ctx), head], path,
                       timeout=NET_TIMEOUT_S)
    if rc:
        paths = lst.conflicted(path)
        raise Stop("sync-conflict" if paths else "merge-failed",
                   f"merging {ctx['branch']} into {ctx['default']} at {base[:12]} failed. Conflicted paths: "
                   f"{paths}. Merge {ctx['default']} into {ctx['branch']} in {ctx['plan_tree']}, resolve, "
                   f"commit, and land again.\n{(err or out)[:1000]}", conflicts=paths)
    try:
        prc.record_plan(path, plan_dir, f"plan({ctx['slug']}): record", keep_ignored_local=ctx["remote"] is None)
    except wt.WorktreeError as e:
        raise Stop("record-plan-failed", f"record-plan refused: {e}") from e
    return path, lst.rev(path, "HEAD")


def _sync_for_repair(ctx, base):
    """A repair session works on the plan branch, so it must see what it was tested against."""
    _plan_head(ctx)                               # again: the gates took time, the checkout may have moved
    rc, out, err = git(["merge", "--no-edit", "--no-overwrite-ignore", base], ctx["plan_tree"], timeout=NET_TIMEOUT_S)
    if rc:
        git(["merge", "--abort"], ctx["plan_tree"])
        raise Stop("sync-conflict", f"merging {base[:12]} into {ctx['branch']} for the repair failed: "
                   f"{(err or out)[:1000]}")


# --- publish ------------------------------------------------------------------------------
def _moved(ctx, base, now):
    return Stop("default-moved", f"{ctx['default']} was {base[:12]} when the gates started and is "
                f"{(now or 'gone')[:12]} now. Nothing was published. Land again.")


def _push_argv(ctx, base, merged):
    ref = f"refs/heads/{ctx['default']}"
    return ["push", f"--force-with-lease={ref}:{base}", ctx["remote"], f"{merged}:{ref}"]


def _publish_local_ref(ctx, base, merged, timeout=NET_TIMEOUT_S, *, deadline=None, guard=llpub.WINDOW_GUARD_S):
    """Move a local-only default branch from `base` to `merged` safely."""
    root, ref = ctx["root"], f"refs/heads/{ctx['default']}"
    eff = min(float(deadline) - float(guard), float(_now()) + float(timeout)) if deadline is not None else None
    if eff is not None and eff - float(_now()) <= 0:
        raise TimeoutError("publish window expired before local ref update")
    checkout = lpm.safe_fast_forward(ctx, publish=(base, merged), deadline=eff, now_fn=_now)
    if checkout["status"] == "fast-forwarded":
        return
    if checkout["owner"] is None:
        rc, out, err = git(["update-ref", ref, merged, base], root, timeout=lpm._remaining(eff, timeout, _now))
        if rc == 0:
            return
        blocking = [(err or out).strip()]
    else:
        blocking = checkout.get("blocking")
    try:
        now = lpm._rev(lpm._git_bounded(eff, _now), root, ref, eff) if eff is not None else lst.rev(root, ref)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("publish window expired verifying local ref") from exc
    if now != base:
        raise _moved(ctx, base, now)
    raise Stop("publish-blocked", f"{ctx['default']} could not be moved without risk in "
               f"{checkout['owner'] or root}: {blocking}. Nothing was published. Clear that, then land again.")


def _publish(plan_dir, ctx, base, merged, st=None, deadline=None, auto=False):
    """Move the default branch from `base` to `merged` inside the post-CI publish window, or park."""
    dl = deadline if deadline is not None else float(_now()) + NET_TIMEOUT_S   # as llpub.publish
    # Before the slot: copies an interrupted publish kept go back first, never past the window.
    lpm._restore_saved(ctx, dl - llpub.WINDOW_GUARD_S, _now)
    llpub.publish(sys.modules[__name__], plan_dir, ctx, base, merged, st=st, deadline=deadline, auto=auto)


def _command(ctx, base, merged):
    """Leased shell command a person runs to publish `merged` onto `base`."""
    root, ref = ctx["root"], f"refs/heads/{ctx['default']}"

    def line(where, *argv):
        return shlex.join(["git", "-C", str(where), *argv])
    if ctx["remote"]:
        return line(root, *_push_argv(ctx, base, merged))
    if owner := lb.owner_of_default(git, root, ctx["default"]):
        merge = line(owner, "merge", "--ff-only", "--no-overwrite-ignore", merged)
        return f"{lpm.guarded(owner, ref, base)} && {merge}"
    # `update-ref` must not move a branch that a checkout has taken since (§4.2).
    held = f"{line(root, 'worktree', 'list', '--porcelain')} | grep -qxF {shlex.quote('branch ' + ref)}"
    return f"! {held} && {line(root, 'update-ref', ref, merged, base)}"
def _wait_for_person(ctx, base, merged, why):
    """Keep the gated merge and say how to publish it. Never returns."""
    root = ctx["root"]
    rc, _, err = git(["update-ref", f"{READY_REF}/{ctx['slug']}", merged], root)
    if rc:
        raise Stop("ready-ref-failed", f"could not keep {merged[:12]}: {err}")
    command = _command(ctx, base, merged)
    raise Stop("merge-needs-person", f"local gates passed on {merged}. Nothing was published: {why}.\n"
               f"Publish it yourself, then land again to finish:\n  {command}", merged_sha=merged,
               command=command)


def _finalize(plan_dir, ctx, st):
    """Write durable ref, telemetry, cleanup, checkout fast-forward, and `finished_at` last (idempotent)."""
    sha = st["landed_sha"]
    lpm._restore_saved(ctx)
    ref = f"{lst.PLAN_LANDS_REF}/{ctx['slug']}"
    rc, _, err = git(["update-ref", ref, sha], ctx["root"])
    if rc:                                        # no cleanup until the durable ref exists (§4.8)
        raise Stop("durable-ref-failed", f"{sha} is published but {ref} could not be written: {err}")
    git(["update-ref", "-d", f"{READY_REF}/{ctx['slug']}"], ctx["root"])
    lst.clear_notice(plan_dir)
    if not lpm._logged(plan_dir, sha):
        lp._complete(plan_dir, ctx, st, True, {"action": "landed"}, "local")
    _drop_tree(plan_dir, ctx, st)
    fetched = git(["fetch", ctx["remote"], ctx["default"]], ctx["root"], timeout=NET_TIMEOUT_S) \
        if ctx["remote"] else (0, "", "")
    cleanup = pt.step_cleanup(plan_dir, ctx, st)
    checkout = lpm.safe_fast_forward(ctx, (fetched[2] or fetched[1])[:500] or "no output" if fetched[0] else None)
    note = lpm.saved_note(ctx)
    message = f"Landed {sha} on {ctx['default']}" + ("." if ctx["remote"] else " (locally; nothing was pushed).")
    if checkout["status"] in ("blocked", "ff-failed", "fetch-failed"):
        message += (f"\nThe checkout {checkout['owner']} was left untouched: {checkout['blocking']}. "
                    f"Clear that, then run:\n  {checkout['command']}")
    message += note
    if note or checkout["status"] in ("blocked", "ff-failed", "fetch-failed"):
        lst.write_notice(plan_dir, message)
    lpm._finish_record(ctx, sha)
    return {"action": "landed", "merge_sha": sha, "landed_on": ctx["default"], "durable_ref": ref,
            "cleanup": cleanup, "checkout": checkout, "message": message}


def _landed(plan_dir, ctx, st, sha):
    st.pop("park", None)
    st.update(state="landed", landed_sha=sha, landed_on=ctx["default"])
    pa.record_published(plan_dir, ctx, st, lane="local", merge_sha=sha)
    return _finalize(plan_dir, ctx, st)


def _resume(plan_dir, ctx, st):
    """Finish a merge already on the default branch (a killed run, or a person), else None."""
    if st.get("state") == "landed":
        if lpm._finish_record(ctx).get("finished_at") or st.get("lane") != "local":
            return {"action": "landed", "merge_sha": st.get("landed_sha"), "landed_on": st.get("landed_on"),
                    "message": "already landed — nothing to do"}
        return _finalize(plan_dir, ctx, st)
    sha = sj.get_str(st, "publishing")
    if sha and _published(ctx, sha):
        return _landed(plan_dir, ctx, st, sha)
    return None
# --- the entry point ----------------------------------------------------------------------
def _is_forward_move(ctx, base):
    """True when the default branch moved strictly forward from `base` (never retry a rewind)."""
    ref = f"refs/remotes/{ctx['remote']}/{ctx['default']}" if ctx["remote"] else f"refs/heads/{ctx['default']}"
    tip = lst.rev(ctx["root"], ref)
    return bool(tip and tip != base and git(["merge-base", "--is-ancestor", base, tip], ctx["root"])[0] == 0)


def _check_open_repair(plan_dir, st):
    if repairing := lpr.open_repair(plan_dir, st):
        raise Stop("repair-in-progress", f"repair session {repairing} is still open. Finish it, or retire "
                   f"it with `run.py retire-session {plan_dir} --session {repairing} --reason 'not needed'`, "
                   "then land again.")
def _publish_and_land(plan_dir, ctx, st, auto, base, head, tree, merged, auth_src):
    _check_open_repair(plan_dir, st)
    moved = "head-moved" if _plan_head(ctx) != head else ("ready-ref-moved" if auth_src == "land_ack" and lst.rev(ctx["root"], f"{READY_REF}/{ctx['slug']}") != merged else None)
    if moved:
        if auth_src == "land_ack" and "ack" in st:
            st["invalidated_from"] = st.pop("ack")
            lst.save(plan_dir, ctx, st)
        raise Stop(moved, f"{ctx['branch'] if moved == 'head-moved' else READY_REF} changed before publish. Land again.")
    st.update(publishing=merged, base_sha=base, plan_head=head, reviewed_sha=merged)
    pa.stamp_pre_publish_auth(plan_dir, ctx, st, auth_src)
    al.enforce_pre_publish(plan_dir, ctx, st, base, merged, tree)
    rem_s = al.enforce_plan_clock(plan_dir)
    _publish(plan_dir, ctx, base, merged, st=st, deadline=_now() + rem_s if rem_s is not None else None, auto=auto)
    return _landed(plan_dir, ctx, st, merged)


def _step_once(plan_dir, ctx, st, auto, inv, restarts):
    again = restarts["total"]
    head = _plan_head(ctx, plan_dir, auto)
    base = al.run_with_transient_retry(plan_dir, ctx, st, auto, lambda: _tip(ctx))
    if st.get("state") == "acked" and (st.get("ack") or {}).get("merge_sha"):
        ready = lst.rev(ctx["root"], f"{READY_REF}/{ctx['slug']}")
        cand = {"plan_head": head, "main_head": base, "gate_digest": st.get("gate_digest"), "merge_sha": ready}
        if pa.publish_authorization_source(plan_dir, st, lane="local", cand=cand) == "land_ack" and not lp._held(plan_dir, st):
            ack_tree = st.get("land_worktree") if st.get("land_worktree") and Path(st["land_worktree"]).is_dir() else ctx["plan_tree"]
            return _publish_and_land(plan_dir, ctx, st, auto, base, head, ack_tree, ready, "land_ack")
        st["invalidated_from"] = st.pop("ack")
        lst.save(plan_dir, ctx, st)
    st["head_moved"] = bool(st.get("plan_head")) and head != st["plan_head"]
    tree, merged = _merge_tree(plan_dir, ctx, st, base, head)
    lane = ll.classify_range(tree, base, ctx["slug"], target=ctx["default"])
    if lane["lane"] == ll.LANE_PARK:
        raise Stop(lane["reason"], f"no land lane could be picked ({lane['reason']}): "
                   + json.dumps({k: v for k, v in lane.items() if v and k not in ("changed", "lane")}))
    if lane["lane"] != ll.LANE_LOCAL and again:
        raise Stop("lane-changed", f"after {ctx['default']} moved, this land's lane is {lane['lane']} "
                   f"({lane['reason']}). Nothing was published. Land again.")
    if lane["lane"] != ll.LANE_LOCAL:
        inv["other_lane"] = True
        return {"action": "lane-not-local", "lane": lane["lane"], "reason": lane["reason"], "base_sha": base}
    if st.get("plan_head") == head and st.get("base_sha") == base:
        st["reviewed_sha"] = merged               # a new merge commit of the same two commits is no restart
    lp._start(plan_dir, ctx, st, lane, base, merged, auto, again=bool(again))
    inv["started"] = True
    st.update(state="gating", lane="local", plan_head=head, reviewed_sha=merged)
    st.pop("publishing", None)
    lst.save(plan_dir, ctx, st)
    directive = al.run_with_transient_retry(
        plan_dir, ctx, st, auto, lambda: lp._gates(plan_dir, ctx, st, base, tree, restarts=restarts))
    if directive:
        if directive["action"] == "land-repair":
            _sync_for_repair(ctx, base)
        return directive
    return _finish_step(plan_dir, ctx, st, auto, base, head, tree, merged)


def _finish_step(plan_dir, ctx, st, auto, base, head, tree, merged):
    if _plan_head(ctx) != head:
        raise Stop("head-moved", f"{ctx['branch']} changed while the gates ran. Land again.")
    held = lp._held(plan_dir, st)
    if auto and not held and (flaky := lp.flake_hold(plan_dir, ctx, st, tree)):
        return flaky                              # LND-12, before the publish
    _check_open_repair(plan_dir, st)
    cand = {"plan_head": head, "main_head": base, "gate_digest": st.get("gate_digest"), "merge_sha": merged}
    auth_src = pa.publish_authorization_source(plan_dir, st, lane="local", cand=cand)
    implicit_blocked = (not held) and auth_src is None and pa.is_implicit_default_commit_only(plan_dir, st)
    if held or not auto or implicit_blocked:
        st["publishing"] = merged
        lst.save(plan_dir, ctx, st)
        _unchanged(plan_dir, ctx)
        if implicit_blocked:
            rc, _, err = git(["update-ref", f"{READY_REF}/{ctx['slug']}", merged], ctx["root"])
            if rc:
                raise Stop("ready-ref-failed", f"could not keep {merged[:12]}: {err}")
            return pa.park_for_publish_ack(plan_dir, ctx, st, lane="local", cand=cand,
                                           extra={"merged_sha": merged, "command": _command(ctx, base, merged)})
        note = f"\n{st['at_land_warning']}" if st.get("at_land_warning") else ""
        _wait_for_person(ctx, base, merged, (f"a person merges: {held}" if held else "no --auto") + note)
    return _publish_and_land(plan_dir, ctx, st, auto, base, head, tree, merged, auth_src or "explicit_auto")


def _steps(plan_dir, ctx, st, auto, inv):
    restarts = {"total": 0, "counted": 0, "uncarried": 0, "carried": 0, "can_carry": False}
    while True:
        if restarts["total"]:
            _drop_tree(plan_dir, ctx, st)
            if auto:
                al.enforce_plan_clock(plan_dir)
        base = st.get("base_sha")
        try:
            return _step_once(plan_dir, ctx, st, auto, inv, restarts)
        except Stop as stop:
            cur_base = st.get("base_sha") or base
            if (stop.kind != "default-moved" or not (cur_base and _is_forward_move(ctx, cur_base))
                    or restarts["total"] >= lp.MAX_CARRIED_BASE_RESTARTS
                    or (restarts["uncarried"] >= lp.MAX_BASE_RESTARTS and not restarts["can_carry"])):
                raise
            restarts["total"] += 1


def _land(plan_dir, auto):
    import land  # noqa: PLC0415 — land will call this module once s05 wires it
    ctx = lst.context(plan_dir)
    if ctx is None:
        return {"action": "not-isolated", "message": "this plan has no isolated branch to land."}
    st = lst.load(plan_dir, ctx) or lst.new_state(ctx)
    inv, out = {"started": False}, None
    try:
        ctx = {**ctx, **_push_target(ctx)}        # cleanup and checkout must never push elsewhere
        if st.get("pr_url") and (merged_pr := lpr.reconcile_merged_pr(plan_dir, st)):
            inv["other_lane"] = True
            return merged_pr
        if done := _resume(plan_dir, ctx, st):
            return done
        guard = land._preflight(plan_dir, ctx) or lev.check(plan_dir, ctx) or al.enforce_auto_land_entry(plan_dir, auto)
        if guard is not None:
            return guard
        al.start_land_clock(plan_dir, auto)
        # An on-box park another run left in this state still holds the publish.
        prev = st.pop("park", None) or {}
        lp._hold_on_box(plan_dir, ctx, st, prev.get("on_box") or [], prev.get("on_box_causes"),
                        auto=auto, cwd=ctx["plan_tree"])
        lst.clear_notice(plan_dir)
        _drop_tree(plan_dir, ctx, st)
        out = _steps(plan_dir, ctx, st, auto, inv)
    except Stop as stop:
        out = lst.park(plan_dir, ctx, st, stop.kind, stop.brief, **stop.extra)
    finally:
        al.pause_land_clock(plan_dir, auto)
        # _finalize already wrote the event of a landed plan.
        if not inv.get("other_lane") and (out or {}).get("action") not in (None, "landed"):
            lp._complete(plan_dir, ctx, st, inv["started"], out, "local")
    # A skill or a person still has to read the merged tree; every other ending removes it.
    if out["action"] != "invoke-skill" and out.get("kind") != lp.lgt.ON_BOX_PARK:
        _drop_tree(plan_dir, ctx, st)
        out.pop("land_worktree", None)
    return out


def land_local(plan_dir, auto=False):
    """Run (or resume) the Local Lane under the per-plan run lock. Safe to run again."""
    return la.run_locked(plan_dir, lambda p: _land(p, auto))
def main(argv=None):
    ap = argparse.ArgumentParser(description="Land a plan by a local merge (Local Lane).")
    ap.add_argument("plan_dir"); ap.add_argument("--auto", action="store_true", help="publish when every local gate is green")  # noqa: E702
    a = ap.parse_args(argv); out = land_local(a.plan_dir, a.auto)  # noqa: E702
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if out.get("action") == "error" else 0
if __name__ == "__main__":  # pragma: no cover — operator entry point
    sys.exit(main())
