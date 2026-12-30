#!/usr/bin/env python3
"""land_pr.py <plan_dir> [--auto] — the PR Lane of a plan land (plan-isolation-contract.md §19.2).

In order: merge `origin/<default>` into the plan branch, commit the plan record, pick the lane
(`land_lane.classify_range`), push, open or reuse a pull request, run every local gate while
CI runs, then hand the pull request to `scripts/merge_when_green.py
--expect-head <reviewed_sha> --expect-base-sha <base>`. A base that moved since the gates means a
re-sync and a re-gate, never a merge on the old results. Without `--auto`, or after a human
checkpoint or an on-box review, the helper only waits (`--dry-run`) and the answer is `pr-ready`. A red gate, a refused
merge and everything after a merge are `land_pr_repair`'s.

Only the per-plan run lock is taken, never the repo's `git:` land lease: the helper waits for that one.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import auto_land as al
import auto_land_guards as alg
import land_answer as la
import land_at_land as lal
import land_env as lev
import land_flaky as lfk
import land_gate_parallel as lgp
import land_gate as lgt
import land_index_row as lir
import land_lane as ll
import land_pr_body as lpb
import land_pr_carry as lpc
import land_pr_merged as lpm
import land_pr_repair as lpr
import land_pr_telemetry as lpt
import land_reservation as lr
import land_state as lst
import manifest_io as mio
import plan_record as prc
import publish_auth as pa
import review_context as rvs
import safe_json as sj
import shipping as shp
import verifier_park as vpk
import verify_pass as vp
import worktree as wt
from land_pr_telemetry import _complete, _start  # callers use land_pr._complete
from worktree import git

MERGE_HELPER = Path(__file__).resolve().parents[3] / "scripts" / "merge_when_green.py"
HELPER_TIMEOUT_S = 3900   # the helper gives up after 3600 s on its own
NET_TIMEOUT_S = 600
MAX_BASE_RESTARTS = 2     # uncarried base-moved restarts park instead of looping
MAX_CARRIED_BASE_RESTARTS = 5  # total base-moved restarts cap when reviews carry (bounded by plan clock)
REVIEW_FAMILIES = ("llm-review", "cross-family-review")


class Stop(Exception):
    """The land ends here with a park: `kind`, the brief, and extra fields."""

    def __init__(self, kind, brief, **extra):
        super().__init__(brief)
        self.kind, self.brief, self.extra = kind, f"LAND PARKED — {brief}", extra


class BaseMoved(Stop):
    """The helper refused: the default branch is no longer the commit the gates ran on (§19.5)."""


def _run(argv, cwd, timeout=NET_TIMEOUT_S):
    """(exit code, stdout, stderr); a missing program or a timeout is exit None."""
    try:
        p = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        return None, "", str(exc)
    return p.returncode, p.stdout, p.stderr


# --- step 2 and 3: sync the plan branch, commit the record --------------------------------
def _sync(ctx, st, plan_dir=None, auto=False):
    """Merge the default branch into the plan branch; returns the commit that was merged in."""
    tree = ctx["plan_tree"]
    if not tree or not Path(tree).is_dir():
        raise Stop("plan-worktree-missing", f"the plan worktree {tree} is gone. Re-run `begin`.")
    if ctx["remote"]:
        rc, _, err = git(["fetch", ctx["remote"], ctx["default"]], ctx["root"], timeout=NET_TIMEOUT_S)
        if rc:
            raise Stop("fetch-failed", f"git fetch {ctx['remote']} {ctx['default']}: {err[:500]}")
    # Read after the fetch, just before the merge: the checkout can switch branch while it runs.
    head = git(["symbolic-ref", "--quiet", "--short", "HEAD"], tree)[1]
    if head != ctx["branch"]:
        raise Stop("plan-branch-not-checked-out", f"{tree} is on {head or 'no branch'!r}, not {ctx['branch']}.")
    if lst.porcelain(tree).strip() and not (plan_dir and al.try_auto_hygiene(plan_dir, ctx, tree, auto)):
        raise Stop("plan-worktree-dirty", f"{tree} holds uncommitted content. Commit or discard it.")
    st["head_moved"] = bool(st.get("reviewed_sha")) and lst.rev(tree, "HEAD") != st["reviewed_sha"]
    base = lst.rev(tree, ctx["upstream"])
    if base is None:
        raise Stop("default-unresolved", f"{ctx['upstream']} does not resolve.")
    rc, out, err = git(["merge", "--no-edit", "--no-overwrite-ignore", base], tree, timeout=NET_TIMEOUT_S)
    if rc:
        paths = lst.conflicted(tree)
        git(["merge", "--abort"], tree)
        raise Stop("sync-conflict", f"merging {ctx['upstream']} into {ctx['branch']} failed. Conflicted "
                   f"paths: {paths}. Resolve it in {tree}, commit, and land again.\n{(err or out)[:1000]}",
                   conflicts=paths)
    return base


def _record(plan_dir, ctx):
    """Commit `_plans/<slug>/`, then the plan's index row (own commit), onto the plan branch; returns HEAD."""
    try:
        prc.record_plan(ctx["plan_tree"], plan_dir, f"plan({ctx['slug']}): record")
        lir.commit_index_row(ctx["plan_tree"], wt.repo_root(plan_dir), ctx["slug"])
    except wt.WorktreeError as e:
        raise Stop("record-plan-failed", f"record-plan refused: {e}") from e
    return lst.rev(ctx["plan_tree"], "HEAD")


# --- step 4: push, then open or reuse the pull request ------------------------------------
def _usable(pr, default):
    return sj.get_str(pr, "baseRefName") == default and sj.get_bool(pr, "isDraft") is False


def _gh_rows(args, cwd, kind):
    rc, out, err = _run(["gh", *args], cwd)
    rows, skipped = sj.load_rows(out)
    if rc != 0 or skipped:
        raise Stop(kind, f"gh {args[0]} {args[1]} failed (exit {rc}): {(err or out)[:500]}")
    return rows


def _pr_url(repo):
    """A pull request URL of `repo`. GitHub answers with its own capitals for owner and repo."""
    return rf"https://github\.com/(?i:{re.escape(repo)})/pull/\d+"


def _open_pr(plan_dir, ctx, repo):
    """The one open, non-draft pull request from the plan branch into the default branch."""
    tree, default, fields = ctx["plan_tree"], ctx["default"], "number,url,baseRefName,isDraft,isCrossRepository"
    rows = _gh_rows(["pr", "list", "--repo", repo, "--head", ctx["branch"], "--state", "open",
                     "--json", fields, "--jq", ".[]"], tree, "pr-lookup-failed")
    own = [r for r in rows if sj.get_bool(r, "isCrossRepository") is not True]
    if not own:
        body, fallback_reason = lpb.build_pr_body_with_status(plan_dir, ctx, repo=repo)
        rc, out, err = _run(["gh", "pr", "create", "--repo", repo, "--head", ctx["branch"], "--base", default,
                             "--title", f"plan({ctx['slug']}): land", "--body", body], tree)
        made = re.findall(_pr_url(repo), out)
        if rc != 0 or not made:
            raise Stop("pr-create-failed", f"gh pr create failed (exit {rc}): {(err or out)[:500]}")
        own = _gh_rows(["pr", "view", made[-1], "--repo", repo, "--json", fields, "--jq", "."],
                       tree, "pr-lookup-failed")
        if fallback_reason is not None:
            pr_num = sj.get_int(own[0], "number") if own else None
            lpb.log_fallback("plan-execute-pr", fallback_reason, pr_url=made[-1],
                             pr_number=pr_num, plan_dir=plan_dir)
    good = [r for r in own if _usable(r, default)]
    url = sj.get_str(good[0], "url", "") if good else ""
    if not re.fullmatch(_pr_url(repo), url):
        seen = [(sj.get_str(r, "url"), sj.get_str(r, "baseRefName"), sj.get_bool(r, "isDraft")) for r in own]
        raise Stop("pr-unusable", f"no open, non-draft pull request into {default} from {ctx['branch']}. "
                   f"Found (url, base, draft): {seen}. Mark it ready, retarget it or close it.")
    return url, sj.get_int(good[0], "number")


def _publish(plan_dir, ctx, st, reviewed, auth_source=None):
    """Push `reviewed` to the remote, open/reuse the PR, and log `land_published` after both succeed."""
    pa.stamp_pre_publish_auth(plan_dir, ctx, st, auth_source)
    rc, out, err = git(["push", ctx["remote"], f"{reviewed}:refs/heads/{ctx['branch']}"],
                       ctx["plan_tree"], timeout=NET_TIMEOUT_S)
    if rc:
        raise Stop("push-failed", f"pushing {ctx['branch']} to {ctx['remote']} failed: {(err or out)[:1000]}")
    url, number = _open_pr(plan_dir, ctx, ctx["github_repo"])
    st.update(state="pr-open", lane="pr", pr_url=url, pr_number=number, reviewed_sha=reviewed, pr_head=reviewed)
    lst.save(plan_dir, ctx, st)
    pa.record_published(plan_dir, ctx, st, lane="pr", auth_source=auth_source, pr_url=url, reviewed_sha=reviewed)


# --- step 5 and 6: the local gates, all of them (§19.3) -----------------------------------
def _resolve(plan_dir, ctx, view):
    try:
        gates = lgt._resolve_all(plan_dir, ctx, view)
    except lal.Unreadable as e:
        raise Stop("at-land-registry-unreadable", f"a gate registry could not be read: {e}") from e
    except shp.StepResolveError as e:
        raise Stop("gate-unresolvable", f"a verify gate does not resolve ({e.reason}): {e}") from e
    for gid, g in gates:
        scoped = {rvs.BASE_ENV, rvs.EXCLUDE_ENV} <= set(g.get("env_allowlist") or [])
        if g["kind"] == "argv" and gid.startswith(REVIEW_FAMILIES) and not scoped:
            raise Stop("review-gate-unscoped", f"gate {gid} does not allow {rvs.BASE_ENV} and "
                       f"{rvs.EXCLUDE_ENV}, so it would not review the plan's diff.")
    return gates


def _unchanged(ctx, reviewed, after):
    """Park unless the plan worktree still is exactly the reviewed commit."""
    tree = ctx["plan_tree"]
    if lst.rev(tree, "HEAD") != reviewed or lst.porcelain(tree).strip() or lst.hidden(tree):
        raise Stop("head-moved", f"{tree} changed {after}, so {reviewed[:12]} is not what the gates "
                   "checked. Land again.")


def _skill_directive(plan_dir, ctx, st, gid, g, base, key):
    """The `invoke-skill` answer. A skill reads no env, so the review scope is in its words."""
    exclude = lpt.excludes(ctx, base)
    scope = (f"Review scope: `git diff {base}` in {ctx['plan_tree']}, every change since that commit. "
             f"Exclude these paths: {', '.join(exclude)}.")
    return {"action": "invoke-skill", "skill": g["skill"], "args": f"{g.get('args', '')}\n{scope}".strip(),
            "review_base": base, "review_exclude": exclude, "gate": gid, "cwd": ctx["plan_tree"],
            "stage": "land-regate", "gate_key": key,
            **({"pushed": True, "pr_url": st["pr_url"]} if st.get("pr_url") else {}),
            "record_with": f"run.py land-record {plan_dir} --gate {gid} --status passed|failed"}


def _hold_on_box(plan_dir, ctx, st, gates, causes=None, *, auto=False, cwd=None):
    """Cause-tagged on-box hold; skips fresh hold only for opted-in CAUSE_NO_OPT_IN under --auto."""
    if gates and al.record_on_box_hold(st, gates, causes, auto=auto, cwd=cwd):
        lst.save(plan_dir, ctx, st)


def _run_gate(plan_dir, ctx, st, gid, g, view, key):
    """One gate's record: a recorded human or skill verdict, a cached pass, or a run now.
    A skill gate with no verdict yet returns the directive to run it (it has `action`).
    `view["land_path"]` is the checkout under test: the plan worktree (PR Lane) or the merged one."""
    tested = {**ctx, "plan_tree": view["land_path"]}
    _unchanged(tested, st["reviewed_sha"], f"before gate {gid} ran")
    if rec := lgt.disposition(st, gid, key):      # the owner's on-box answer: no model is asked
        return rec
    if g["kind"] == "skill":
        rec = (st.get("skill_gates") or {}).get(gid)
        if rec and rec.get("gate_key") == key:
            if not rec.get("carried_from") and not rec.get("_exec_logged"):
                lpt.record_executed(st, gid)
                rec["_exec_logged"] = True
            return {"gate_id": gid, **rec, "outcome": la.effective_gate_outcome(rec)}
        return _skill_directive(plan_dir, tested, st, gid, g, view["expected"], key)
    # A gate not told to leave the plan record out may read it, and every land changes the record
    # (its event log grows): such a gate never reuses a pass.
    reads_record = rvs.EXCLUDE_ENV not in (g.get("env_allowlist") or [])
    if not reads_record and (rec := lgt._cached_pass(st, gid, key)):
        return rec
    cwd = lgt.gate_cwd(g.get("cwd"), ctx["plan_tree"], view["land_path"])
    if cwd is None:
        raise Stop("gate-cwd-outside-land", f"gate {gid} declares a cwd outside the plan worktree.")
    lpt.record_executed(st, gid)
    rec = lgt._run_argv_gate(plan_dir, ctx, view, gid, g, cwd, hold=False)
    rec = al.try_auto_on_box_claude(
        plan_dir, ctx, st, gid, cwd, rec, lambda: lgt._run_argv_gate(plan_dir, ctx, view, gid, g, cwd, hold=False))
    lfk.record(plan_dir, ctx, _flakes(st, view["land_path"], view["expected"]), rec, saved=st)   # LND-12
    rec = lgt.rerun_alone(ctx, _flakes(st, view["land_path"], view["expected"]), gid, g, rec)   # LND-14
    # Saved before anything can stop this run: a red gate or a moved checkout outranks the on-box park.
    _hold_on_box(plan_dir, ctx, st, [gid] if rec["outcome"] == lgt.ON_BOX else [],
                 {gid: rec.get("cause")} if rec["outcome"] == lgt.ON_BOX else None, auto=al.is_auto_active(plan_dir, st), cwd=cwd)
    _unchanged(tested, st["reviewed_sha"], f"while gate {gid} ran (it said {rec['outcome']})")
    if rec["outcome"] == "pass":
        cleared = al.clear_opted_in_on_box_hold(st, gid, cwd=cwd)
        if not reads_record:
            st.setdefault("argv_gates", {})[gid] = {**rec, "gate_key": key}
        if cleared or not reads_record:
            lst.save(plan_dir, ctx, st)
    return rec


def _flakes(st, tree, base):
    """The tested tree as `land_flaky` reads it: the records stay in `st`, each anchored on the
    commit under test and its base. Never saved: it holds `land_path`."""
    return {"land_path": tree, "expected": base, "plan_head": st["reviewed_sha"],
            **{k: st.setdefault(k, v) for k, v in (("plan_touched_flakes", {}), ("named_failures", {}),
                                                    ("red_then_green", []))}}


def flake_hold(plan_dir, ctx, st, tree):
    """LND-12 before this lane merges or publishes: `gate-flaky` while a held check failed on this
    tree, then passed, and nothing changed it since; else None. The rule is `land_flaky`'s."""
    view = {**_flakes(st, tree, st["base_sha"]), "start_pending": {"sid": lpr.open_repair(plan_dir, st)}}
    return lfk.flake_hold(plan_dir, ctx, view, saved=st)


def _gate_verdict(plan_dir, results):
    """Raise the park a not-green result set calls for; the most severe answer first."""
    by = {o: [r for r in results if la.effective_gate_outcome(r) == o]
          for o in ("fail", lgt.BLOCKED, lgt.ON_BOX, "skipped")}
    tail = "".join(f"\n--- {r['gate_id']} ({r['outcome']}) ---\n{r.get('excerpt', '')}"
                   for rows in by.values() for r in rows)
    ids = {o: [r["gate_id"] for r in rows] for o, rows in by.items()}
    if ids["fail"]:
        raise Stop("gate-failed", f"local gates failed: {ids['fail']}. Nothing was merged.{tail}",
                   failed=ids["fail"], undecided=ids["skipped"])
    if ids[lgt.BLOCKED]:
        raise Stop(lgt.BLOCKED_PARK, f"you recorded BLOCKED for {ids[lgt.BLOCKED]}. Nothing was merged.",
                   blocked=ids[lgt.BLOCKED])
    if ids[lgt.ON_BOX]:
        causes = {r["gate_id"]: r.get("cause") for r in by[lgt.ON_BOX]}
        why = "; ".join(sorted({vpk.reason_for(c) for c in causes.values() if c}))
        raise Stop(lgt.ON_BOX_PARK, f"no model may review this diff: {ids[lgt.ON_BOX]} ({why}). Review it "
                   f"yourself, then record the answer:\n  run.py land-verify {plan_dir} --decision "
                   f"{lgt.VERIFIED_ON_BOX}|{lgt.BLOCKED} --note '<what you checked>'{tail}",
                   on_box=ids[lgt.ON_BOX], on_box_causes=causes)
    if ids["skipped"]:
        short = {r["gate_id"]: r["short_review"] for r in by["skipped"] if r.get("short_review")} or None
        raise Stop("gate-indeterminate", f"{ids['skipped']} could not decide. Nothing was merged. "
                   f"Land again.{tail}", undecided=ids["skipped"], short_review=short)


def _gates(plan_dir, ctx, st, base, tree=None, restarts=None):
    """Run the gates on `reviewed_sha`, checked out at `tree` (default: the plan worktree). A directive, or None."""
    view = {"land_path": tree or ctx["plan_tree"], "expected": base}   # never saved: finish removes a saved land_path
    gates = _resolve(plan_dir, ctx, view)
    st.update(covered=view["covered"], at_land_warning=view["at_land_warning"])     # for the person who approves
    tested = {**ctx, "plan_tree": view["land_path"]}
    key = f"{base}:{lpt.tree_id(tested, Stop)}:{lgt._gate_set_digest(gates)}:{','.join(lpt.excludes(ctx, base))}"
    carry = lpc.prepare_gates(plan_dir, ctx, st, gates, base, view, key)
    lpt.record_carry(st, carry)
    lpt.track_restart(restarts, carry, ctx, base, gates, lpc, MAX_BASE_RESTARTS, BaseMoved)
    results, refused = [], None
    for gid, g in sorted(gates, key=lambda kv: (kv[0] != lgp.FIRST_GATE, not lgp.is_review(*kv))):
        if refused and vp.is_review_gate(g):
            # A person has to read this tree: no model is asked, and the gate waits on that person.
            results.append({"gate_id": gid, "outcome": lgt.ON_BOX, "cause": refused.get("cause"),
                            "excerpt": f"not run: {refused['gate_id']} said no model may read this tree"})
            continue
        rec = _run_gate(plan_dir, ctx, st, gid, g, view, key)
        if "action" in rec:
            return rec
        if gid == lgp.FIRST_GATE and rec["outcome"] == "fail":     # before any model review
            raise Stop("gate-failed", lgp.closeout_brief(plan_dir, rec), failed=[gid])
        refused = refused or (rec if rec["outcome"] in (lgt.ON_BOX, lgt.BLOCKED) else None)
        results.append(rec)
        if rec["outcome"] == "fail" and lgp.is_review(gid, g):     # its repair changes the tree: no test runs on this one
            break
    st["gates"] = [{k: v for k, v in r.items() if k != "gate_key"} for r in results]
    st.update(gates_sha=st.get("reviewed_sha"), gates_key=key)
    st["gate_digest"] = lst.gate_digest(results)
    if st.get("lane") == "pr":                   # what a merge made by someone else is checked against
        st["pr_gated"] = {"head": st["reviewed_sha"], "gate_key": key,
                          "red": sorted({gid for gid, _ in gates}     # a gate that did not run is not settled
                                        - {r["gate_id"] for r in results if r["outcome"] in lgt._SETTLED})}
    lst.save(plan_dir, ctx, st)
    if repair := lpr.local_gate_repair(plan_dir, ctx, st, view, results, dict(gates)):
        return repair
    _gate_verdict(plan_dir, results)
    return None


# --- step 7: the merge helper -------------------------------------------------------------
def _held(plan_dir, st):
    """Why a person has to merge, or None."""
    on_box = sorted({*st.get("on_box_hold", []), *st.get("on_box_gates", {})})
    if on_box:
        return f"on-box review of {on_box}"
    manifest = mio.load_manifest(plan_dir)
    for sid in mio.all_session_ids(manifest):
        why = shp.checkpoint_pending(manifest, sid, plan_dir)
        if why:
            return f"human checkpoint in {sid} ({why})"
    return None


def _merge(plan_dir, ctx, st, auto):
    """Call the helper on the reviewed commit: it merges only with `auto` and nothing held."""
    reviewed, url = st["reviewed_sha"], st["pr_url"]
    _unchanged(ctx, reviewed, "while the gates ran")
    held = _held(plan_dir, st)
    merge = auto and not held
    if merge and (flaky := flake_hold(plan_dir, ctx, st, ctx["plan_tree"])):
        return flaky
    repairing = lpr.open_repair(plan_dir, st)
    if merge and repairing:
        raise Stop("repair-in-progress", f"repair session {repairing} is still open. Finish it, or retire "
                   f"it with `run.py retire-session {plan_dir} --session {repairing} --reason 'not needed'`, "
                   "then land again.")
    rem_s = al.enforce_plan_clock(plan_dir) if merge else None
    merge_flags = (["--expect-base-sha", st["base_sha"], "--strict-required-checks",
                    "--deadline-epoch", f"{time.time() + rem_s:.3f}", "--publish-plan", ctx["slug"]]
                   if rem_s is not None else ["--dry-run"])
    argv = [sys.executable, str(MERGE_HELPER), "--expect-head", reviewed, "--expect-base", ctx["default"], *merge_flags, url]
    rc, out, err = _run(argv, ctx["root"], HELPER_TIMEOUT_S)
    print(out + err, file=sys.stderr, end="")
    if lpt.record_publish_output(plan_dir, ctx, st, out + err):
        lst.save(plan_dir, ctx, st)
    said = (out + err).strip()[-2000:]
    answer = {"pr_url": url, "reviewed_sha": reviewed, "helper_exit": rc}
    lpt.check_merge_exit(ctx, st, url, reviewed, rc, said, merge, Stop, BaseMoved)
    if rc == 4 and merge:
        st["state"] = "pr-queued"
        lst.save(plan_dir, ctx, st)
        return {"action": "pr-queued", **answer, "message": f"Merge requested, not merged yet: {url}"}
    if rc != 0:
        return lpr.after_refusal(plan_dir, ctx, st, rc, said)
    if not merge:
        st["state"] = "pr-ready"
        lst.save(plan_dir, ctx, st)
        why = alg.pr_ready_why(plan_dir, ctx, st, reviewed, held)
        return {"action": "pr-ready", **answer, "checks_green": True, "held": held,
                "message": f"Pull request ready: {url}. {why} Checks are green."}
    merged = lpr.reconcile_merged_pr(plan_dir, st, ctx)
    if merged is None:
        raise Stop("merge-unconfirmed", f"the merge helper merged {url}, but GitHub does not report it "
                   "MERGED. Land again.", helper_exit=rc)
    return {**answer, **merged}


# --- the entry point ----------------------------------------------------------------------
def _steps(plan_dir, ctx, st, auto, inv):
    # Restart arithmetic (G8): uncarried <= MAX_BASE_RESTARTS (2), total <= MAX_CARRIED_BASE_RESTARTS (5).
    restarts = {"total": 0, "counted": 0, "uncarried": 0, "carried": 0, "can_carry": False}
    while True:
        again = restarts["total"]
        if again and auto:
            al.enforce_plan_clock(plan_dir)
        base = al.run_with_transient_retry(plan_dir, ctx, st, auto, lambda: _sync(ctx, st, plan_dir, auto))
        reviewed = _record(plan_dir, ctx)
        lane = ll.classify_range(ctx["plan_tree"], base, ctx["slug"], target=ctx["default"],
                                 remotes=ctx.get("remotes"))
        if lane["lane"] == ll.LANE_PARK:
            raise Stop(lane["reason"], f"no land lane could be picked ({lane['reason']}): "
                       + json.dumps({k: v for k, v in lane.items() if v and k not in ("changed", "lane")}))
        if lane["lane"] != ll.LANE_PR and again:
            raise Stop("lane-changed", f"after {ctx['default']} moved, this land's lane is {lane['lane']} "
                       f"({lane['reason']}). Nothing was merged. Land again.")
        if lane["lane"] != ll.LANE_PR:
            inv["other_lane"] = True
            return {"action": "lane-not-pr", "lane": lane["lane"], "reason": lane["reason"], "base_sha": base}
        _start(plan_dir, ctx, st, lane, base, reviewed, auto, again=bool(again))
        inv["started"] = True
        cand = {"plan_head": reviewed, "main_head": base, "gate_digest": pa.PR_PRE_PUBLISH_DIGEST, "merge_sha": None}
        auth_src = pa.publish_authorization_source(plan_dir, st, lane="pr", cand=cand, plan_tree=ctx["plan_tree"], slug=ctx["slug"])
        if pa.is_implicit_default_commit_only(plan_dir, st) and auth_src is None:
            return pa.park_for_publish_ack(plan_dir, ctx, st, lane="pr", cand=cand)
        if auto:
            al.enforce_pre_publish(plan_dir, ctx, st, base, reviewed, ctx["plan_tree"])
        al.run_with_transient_retry(plan_dir, ctx, st, auto, lambda: _publish(plan_dir, ctx, st, reviewed, auth_source=auth_src))
        directive = al.run_with_transient_retry(plan_dir, ctx, st, auto, lambda: _gates(plan_dir, ctx, st, base, restarts=restarts))
        if directive:
            return directive
        try:
            return al.run_with_transient_retry(plan_dir, ctx, st, auto, lambda: _merge(plan_dir, ctx, st, auto))
        except BaseMoved:       # never a merge on the old gate results: sync the new base, gate again
            if restarts["total"] >= MAX_CARRIED_BASE_RESTARTS or (
                restarts["uncarried"] >= MAX_BASE_RESTARTS and not restarts["can_carry"]
            ):
                raise
            restarts["total"] += 1


def _land(plan_dir, auto):
    import land  # noqa: PLC0415 — land will call this module once s05 wires it
    ctx = lst.context(plan_dir)
    if ctx is None:
        return {"action": "not-isolated", "message": "this plan has no isolated branch to land."}
    st = lst.load(plan_dir, ctx) or lst.new_state(ctx)
    # A pull request this lane opened may be merged already: finish that, do not land again.
    opened = st.get("lane") == "pr" and bool(st.get("pr_url"))
    if st.get("state") == "landed":
        if opened:
            return lpr.reconcile_merged_pr(plan_dir, st)   # finishes what a killed run left
        return {"action": "landed", "merge_sha": st.get("landed_sha"), "landed_on": st.get("landed_on"),
                "pr_url": st.get("pr_url"), "message": "already landed — nothing to do"}
    ctx, mixed = lpm.one_repository(ctx)
    guard = land._preflight(plan_dir, ctx) or lev.check(plan_dir, ctx) or al.enforce_auto_land_entry(plan_dir, auto)
    if guard is not None:
        return guard
    lr.end(plan_dir, ctx["resource"], "pr-lane")
    prev = st.pop("park", None) or {}
    _hold_on_box(plan_dir, ctx, st, prev.get("on_box") or [], prev.get("on_box_causes"), auto=auto, cwd=ctx["plan_tree"])
    lst.clear_notice(plan_dir)
    inv, out = {"started": False}, None
    al.start_land_clock(plan_dir, auto)
    try:
        if mixed:
            raise Stop("mixed-repository", mixed)
        out = (lpr.reconcile_merged_pr(plan_dir, st, ctx) if opened else None) or _steps(plan_dir, ctx, st, auto, inv)
    except Stop as stop:
        out = lst.park(plan_dir, ctx, st, stop.kind, stop.brief, **stop.extra)
    finally:
        al.pause_land_clock(plan_dir, auto)
        if not inv.get("other_lane") and (out or {}).get("action") != "landed":
            _complete(plan_dir, ctx, st, inv["started"], out)
    return out


def land_pr(plan_dir, auto=False):
    """Run (or resume) the PR Lane under the per-plan run lock. Safe to run again."""
    return la.run_locked(plan_dir, lambda p: _land(p, auto))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Land a plan through a pull request (PR Lane).")
    ap.add_argument("plan_dir")
    ap.add_argument("--auto", action="store_true", help="merge when the local gates and every check are green")
    a = ap.parse_args(argv)
    out = land_pr(a.plan_dir, a.auto)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if out.get("action") == "error" else 0


if __name__ == "__main__":  # pragma: no cover — operator entry point
    sys.exit(main())
