"""LND-02 — this plan's two ways out: `land-success` cleanup (this module's
original `step_cleanup`) and the `abandon` path (`remove_plan_worktree` +
`retire_plan`, moved here from ``plan_worktree.py`` — see WHY THIS MODULE
HOLDS BOTH, below). Both are worktree/branch/lock teardown for a plan; neither
is the isolation SETUP that ``plan_worktree.py`` still owns.

Authority: ``../references/plan-isolation-contract.md`` §15. `land-success`:
``unlock -> remove -> prune`` the plan worktree (§12.3, via
``worktree.teardown_worktree``), THEN delete the plan branch — local and
remote — because a landed branch's only copy is now on the default branch.
That is exactly what makes deleting it safe in ``step_cleanup`` and not in
``remove_plan_worktree`` below (also `retire-plan`'s primitive, where §15.1
keeps the branch unconditionally). `abandon`: mark the plan retired
unconditionally, remove the worktree only when clean, ALWAYS keep the branch
(local and remote) — the operator's decision to make, not this module's.

WHY THIS MODULE HOLDS BOTH. A file named for "land cleanup" alone would be the
wrong home for `retire_plan` — abandon is explicitly NOT landing (§15's
`abandon` row is its own case, not a land outcome). Renamed from
``land_cleanup.py`` to ``plan_teardown.py`` (s09) once `remove_plan_worktree`
and `retire_plan` moved in from ``plan_worktree.py`` — a straight relocation,
not a redesign, done to clear ``plan_worktree.py``'s 500-LOC file-size bound.

**Why ``step_cleanup`` does NOT call ``remove_plan_worktree``, despite the
obvious reuse.** That function also clears the plan's RUNTIME claim
(``plan_worktree._clear_claim``) on any non-preserved teardown.
``land_state.context`` — which every `land`/`land-status`/`land-ack` call
resolves through — reads its slug FROM that claim, so clearing it mid-cleanup
made every later read of this plan's own land history (``lst.load``) return
``None``, breaking idempotent resume, `land-status`, and ten pre-existing
tests that inspect ``landed_sha``/``final_record_sha`` after a landed result.
MEASURED in this session's own fixture. The worktree teardown is
reused at the ``worktree.py`` layer instead — one level below where the claim
gets touched.

**Why branch deletion verifies ancestry itself instead of plain ``git branch
-d``.** ``-d`` checks merge-into-HEAD (or a configured upstream), and HEAD in
the PRIMARY checkout is deliberately never advanced by land (§4.2's forbidden
list — see ``land_brief.catch_up``): the push lands on the REMOTE, and the
operator's local default branch stays exactly where it was. Plain ``-d`` run
there refuses a branch that unambiguously IS merged — MEASURED as the very
first thing this module's own tests hit. Ancestry is checked directly against
``st["landed_sha"]`` (the exact commit ``land_push._verify_landed`` already
proved is on the target), and only then deleted — the same safety property
``-d`` provides, pointed at the ref this protocol actually cares about instead
of one it promises never to move. Both deletes are LEASED on the exact sha
that check tested (LND-11): ``update-ref -d <ref> <sha>`` locally,
``push --force-with-lease=<ref>:<sha>`` remotely, so a branch that moved after
the check survives instead of losing the commits that moved it.

A worktree teardown refusal (uncommitted, untracked, or ignored-but-locally-
created content — ``worktree.teardown_worktree``'s own check, §12.4) PRESERVES
the worktree exactly like every other teardown in this repo, and on the same
reasoning preserves the branch too: a branch is not deleted out from under a
worktree still holding content nobody looked at. The land itself already
succeeded by the time this runs, so a preserved cleanup is reported on the
`landed` result, never turned into a park — a stuck cleanup after a successful
land is visible and retried simply by calling `land` again (idempotent,
`step_cleanup` is safe to re-run), never silently dropped.
"""

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path

import land_state as lst
import plan_worktree as pwt
import run_state_io as rsi
import ship_locks as sl
import ship_state_io as ssio
import uv_envs as uve
import uv_prune as uvp
import worktree as wt
from worktree import git, repo_root


def _delete_local_branch(root, branch, landed_sha):
    """Deletes the EXACT sha the ancestry check tested (``update-ref -d <ref>
    <old>``): a branch advanced after the check no longer matches and survives."""
    rc, tip, _ = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], root)
    if rc != 0:
        return "absent"                       # already gone — a retried cleanup
    if not landed_sha or git(["merge-base", "--is-ancestor", tip, landed_sha], root)[0] != 0:
        return {"kept": f"{branch} is not (yet) an ancestor of the landed commit"}
    rc, _, err = git(["update-ref", "-d", f"refs/heads/{branch}", tip], root)
    return "deleted" if rc == 0 else {"kept": err}


def _remote_tip(root, remote, branch):
    """``(rc, sha)`` from ``ls-remote --exit-code``: rc 2 is "no such branch";
    any other non-zero rc is a failed look (network, auth), never an absence."""
    ref = f"refs/heads/{branch}"
    rc, out, err = git(["ls-remote", "--exit-code", "--heads", remote, ref], root)
    if rc != 0:
        return rc, err
    sha = next((ln.split()[0] for ln in out.splitlines() if ln.split()[1:] == [ref]), None)
    return (0, sha) if sha else (2, None)


def _delete_remote_branch(root, remote, branch, landed_sha):
    """Deletes the remote plan branch only when its tip is proven to be on the
    landed commit, and only AT that tip (LND-11). ``no-remote`` and
    ``not-pushed`` (never pushed, §4.8a) are tolerated silently, as before.

    The tip ``ls-remote`` reports is the ONE sha this function trusts: it is
    fetched, tested for ancestry, and used as the push lease's <expect>, so a
    branch that moved in between is refused by the remote itself. Every doubt
    keeps the branch with a reason: ``{"kept": "<reason>"}``."""
    if not remote:
        return "no-remote"
    rc, tip = _remote_tip(root, remote, branch)
    if rc == 2:
        return "not-pushed"
    if rc != 0:
        return {"kept": f"ls-remote failed: {tip}"}
    if not landed_sha:
        return {"kept": "no landed sha"}
    rc, _, err = git(["fetch", "--no-tags", "--quiet", remote, f"refs/heads/{branch}"], root)
    if rc != 0:
        return {"kept": f"fetch failed: {err}"}
    rc, _, err = git(["merge-base", "--is-ancestor", tip, landed_sha], root)
    if rc == 1:
        return {"kept": f"{remote}/{branch} at {tip[:12]} has commits not on the landed commit"}
    if rc != 0:
        return {"kept": f"ancestry check failed for {tip[:12]}: {err}"}
    rc, _, err = git(["push", f"--force-with-lease=refs/heads/{branch}:{tip}", remote,
                      f":refs/heads/{branch}"], root)
    if rc == 0:
        return "deleted"
    rc, now = _remote_tip(root, remote, branch)       # refused: look once more
    if rc == 2:
        return "already-gone"
    if rc == 0 and now != tip:
        return {"kept": f"{remote}/{branch} moved from {tip[:12]} to {now[:12]}; not deleted"}
    return {"kept": f"push --delete refused: {err}"}


def retry_remote_branch(plan_dir, ctx, st):
    """`finish`'s retry of a remote branch a landed cleanup KEPT (for example a
    transient ls-remote or fetch failure), alone: the worktree and the local
    branch are already gone. Same checks and lease; the answer is recorded."""
    prior = (st.get("cleanup") or {}).get("branch_remote")
    result = _delete_remote_branch(ctx["root"], ctx["remote"], ctx["branch"],
                                   st.get("landed_sha"))
    if result == "not-pushed" and isinstance(prior, dict):
        result = "already-gone"          # it was there once (kept): now it is gone
    st.setdefault("cleanup", {})["branch_remote"] = result
    lst.save(plan_dir, ctx, st)
    rsi.log_event(plan_dir, "plan_land_cleanup", session_ids=[], slug=ctx["slug"],
                  branch_remote=result)
    return result


def manual_remote_delete(plan_dir, ctx, st):
    """For a remote plan branch still KEPT after a finished apply-mode finish:
    the sentence that gives the exact manual delete, never a promised retry.
    None when the branch is not kept or finish has not finished in apply mode."""
    if not isinstance(((st or {}).get("cleanup") or {}).get("branch_remote"), dict):
        return None
    fin = ssio.read_json_with_bak(pwt.plan_state_dir(ctx["root"], ctx["slug"])
                                  / "finish.json") or {}
    if not (fin.get("finished_at") and fin.get("mode") == "apply"):
        return None
    branch, remote, landed = ctx["branch"], ctx["remote"], st.get("landed_sha")
    ref = f"refs/heads/{branch}"
    if remote is None:                 # the remote itself was removed after the plan
        return (f"finish will not retry it again, and this repository no longer has a "
                f"remote, so {ref} is gone with it: there is nothing remote left to delete.")
    rc, tip = _remote_tip(ctx["root"], remote, branch)
    if rc == 2:
        return (f"finish will not retry it again, and {remote} no longer has {ref}: "
                "it is already gone, so there is nothing to delete.")
    if rc != 0:
        return (f"finish will not retry it again, and the branch tip could not be read "
                f"({tip}). First look it up: `{shlex.join(['git', 'ls-remote', remote, ref])}`. "
                f"Then fetch that sha, check it is an ancestor of {landed}, and delete the "
                f"branch with a --force-with-lease push at exactly that sha.")
    fetch = shlex.join(["git", "fetch", remote, ref])
    check = shlex.join(["git", "merge-base", "--is-ancestor", tip, str(landed)])
    push = shlex.join(["git", "push", f"--force-with-lease={ref}:{tip}", remote, f":{ref}"])
    return (f"finish will not retry it again. Fetch the tip (`{fetch}`), check it is on "
            f"the landed commit (`{check}`), then delete it yourself: {push}")


def _cleanup_groups(plan_dir):
    """Tear down every parallel-group member this plan left behind, through
    ``wt.cleanup_group`` (refuses dirty, `branch -d` never `-D`, never `rm -rf`).
    ``{group: {status, removed, preserved, branches_kept}}`` — {} when none."""
    out = {}
    for sp in sorted((Path(plan_dir) / "_worktrees").glob("*.json")):
        state = ssio.read_json_with_bak(sp)
        group = (state or {}).get("group")
        if not group:
            continue
        res = wt.cleanup_group(plan_dir, group)
        out[group] = {k: res.get(k) for k in ("status", "removed", "preserved", "branches_kept")}
    return out


def step_cleanup(plan_dir, ctx, st):
    """Run (or retry) the cleanup and record it on the land state.

    Never a park: by the time this is reachable the land already succeeded —
    only what it tears down can still refuse, and a refusal there is a report,
    not a rollback of an irreversible push that already happened.

    §15's `land-success` row: "Lease -> released". The land resource itself
    is released by `land.land`'s own `finally` right after this returns; the
    two releases below catch anything ELSE this plan might still hold (a stray
    parallel-group lease from an interrupted run, the `begin` pidfile) so a
    landed plan holds NOTHING, not just the one lease `land` knows by name.
    """
    cleanup = teardown_plan_tree(plan_dir, ctx, st)
    sl.release_all_ship_locks(plan_dir)
    rsi.release_lock(plan_dir)
    return cleanup


def _save_merged(root, path, base=None):
    """``(tip, archive folder or None)`` when the worktree's work is in ``base`` (default: the
    repo's default branch) and every ignored file a removal would lose is saved, so teardown may
    drop those files. ``(None, None)`` otherwise: teardown then preserves the tree as always.

    Merged plans kept their worktree for weeks over a few ignored files (session memory, gate
    output): 22 of them in one repo. Uncommitted and untracked files still preserve."""
    scripts = str(Path(__file__).resolve().parents[3] / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    try:
        import worktree_archive as wa  # noqa: PLC0415 — absent where only the skill is installed
        import worktree_facts as wf  # noqa: PLC0415
    except ImportError:
        return None, None
    try:
        if not path.is_dir() or any(xy != "!!" for xy, _ in wa.changes(str(path))):
            return None, None
        tip = git(["rev-parse", "HEAD"], path, check=True)[1]
        if not wf.merged(str(path), base or wf.default_ref(str(root)), tip):
            return None, None
        return tip, wa.save(str(root), str(path))
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        print(f"ignored files not saved, so the worktree stays: {e}", file=sys.stderr)
        return None, None


def _tree_path(root, slug, branch):  # as git has it: a second checkout keeps its own (2.1 GB stayed)
    path = pwt.plan_worktree_path(root, slug)
    if not path.is_dir():
        for block in git(["worktree", "list", "--porcelain"], root)[1].split("\n\n"):
            found = Path(block.split("\n")[0].removeprefix("worktree "))
            if f"branch refs/heads/{branch}" in block.split("\n") and found.parts[-2:] == (wt.WORKTREE_DIRNAME, slug):
                return found
    return path


def teardown_plan_tree(plan_dir, ctx, st):
    """`step_cleanup` minus its two releases — the plan worktree, the group
    members and the landed plan branch, recorded on the land state.

    `finish` retries a `preserved` cleanup through THIS, never `step_cleanup`:
    finish holds one `git:` lease from its preflight through its checkout step
    and no callee may release it (finish-contract.md, "Lock-ownership rule").
    """
    root = ctx["root"]
    # Recomputed STRUCTURALLY, like every other teardown in this repo: after a
    # whole-project move the re-resolved root is correct while a recorded
    # absolute path is not.
    path = _tree_path(root, ctx["slug"], ctx["branch"])
    # Parallel-group member worktrees/branches go FIRST: `branch -d` judges them
    # against the plan worktree (their merge root), which is still there now.
    groups = _cleanup_groups(plan_dir)
    tip, saved = _save_merged(root, path, st.get("landed_sha")) if st.get("landed_sha") else (None, None)
    status, extra = wt.teardown_worktree(root, path, False, drop_ignored=bool(tip))
    git(["worktree", "prune"], root)
    cleanup = {"worktree": status, "at": lst.now()}
    if saved:
        cleanup["saved"] = saved
    if groups:
        cleanup["groups"] = groups
    if status == "preserved":
        cleanup["detail"] = extra
        cleanup["branch_local"] = cleanup["branch_remote"] = "worktree-preserved"
    else:
        # The directory is gone but the claim `ensure_plan_worktree` wrote at
        # `begin` still names it — never cleared here (see this module's
        # docstring: a full `_clear_claim` would drop `branch` too, and
        # `land_state.context` reads that on every later call). Nulling only
        # `path` is enough for `require_live` to stop refusing a landed plan.
        pwt._clear_claim_path(root, ctx["slug"])
        cleanup["branch_local"] = _delete_local_branch(root, ctx["branch"], st.get("landed_sha"))
        cleanup["branch_remote"] = _delete_remote_branch(root, ctx["remote"], ctx["branch"],
                                                         st.get("landed_sha"))
    cleanup.update(_prune_uv(plan_dir))   # the landed plan's uv environments (contract §5)
    st["cleanup"] = cleanup
    lst.save(plan_dir, ctx, st)
    rsi.log_event(plan_dir, "plan_land_cleanup", session_ids=[], slug=ctx["slug"],
                  worktree=cleanup["worktree"], branch_local=cleanup["branch_local"],
                  branch_remote=cleanup["branch_remote"])
    return cleanup


# ---- Teardown — §12.3's unlock -> remove -> prune, and its two recoveries -
def remove_plan_worktree(plan_dir, *, force=False):
    """Remove this plan's worktree. An unmerged BRANCH is kept: it
    is the only copy of work nobody merged, and deleting it is §15.1's
    operator-named decision, not a lifecycle transition. A merged one goes with its worktree. ``wt.teardown_worktree``
    is the single implementation of the fixed order — ``repair`` (the
    moved-worktree recovery) -> the dirty-content refusal -> ``unlock`` ->
    ``remove``, and ``unlock`` + ``prune`` when the directory was deleted by
    hand. Reused, never re-derived."""
    state = pwt.load_state(plan_dir)
    if not state:
        return {"status": "noop", "reason": f"no {pwt.STATE_FILENAME}"}
    root = repo_root(plan_dir) or Path(state["repo_root"])
    # Recomputed STRUCTURALLY, like `cleanup_group`: after a whole-project move
    # the re-resolved root is correct while the recorded absolute string is not.
    path = _tree_path(root, state["plan_slug"], state["branch"])
    tip, saved = _save_merged(root, path)
    status, extra = wt.teardown_worktree(root, path, force, drop_ignored=bool(tip))
    git(["worktree", "prune"], root)
    kept = "kept"
    if tip and status != "preserved":  # deletes only the tip that was just proven merged
        kept = _delete_local_branch(root, state["branch"], tip)
    state["teardown"] = {"status": status, "detail": extra, "saved": saved, "branch_local": kept, "at": lst.now()}
    pwt._save(plan_dir, state)
    if status != "preserved":
        pwt._clear_claim(root, state["plan_slug"])
    rsi.log_event(plan_dir, "plan_worktree_teardown", session_ids=[],
                  slug=state["plan_slug"], status=status, path=str(path),
                  branch=state["branch"], detail=extra)
    return {"status": status, "path": str(path), "branch": state["branch"],
            "detail": extra, "saved": saved, "branch_local": kept}


def merged_refusal(plan_dir):
    """The refusal for a plan whose work already merged (done, not abandoned), or None."""
    land = lst.load(plan_dir) or {}
    if land.get("landed_sha") or (land.get("park") or {}).get("kind") == "pr-merged-unexpected":
        return {"status": "refused", "reason": f"the plan's work is merged ({land.get('pr_url') or land.get('landed_sha')}); "
                "retire-plan would mark finished work as abandoned",
                "fix": "close it instead: `run.py finish <plan-dir>` after a land, or, when the pull request was "
                       "merged by hand or with red local gates, `run.py land-verify <plan-dir> --decision verified-on-box --note '<what you checked>'`"}
    return None


# ---- Abandon — §15's `abandon` row (LND-02, s09) -------------------------
def retire_plan(plan_dir, *, reason=None):
    """The operator ends this plan without landing it.

    Two INDEPENDENT actions, not one: the plan is marked retired unconditionally
    (item 2's "mark the plan retired in its state"); the worktree is removed
    ONLY when ``wt.teardown_worktree``'s dirty-content refusal lets it (§12.4 —
    never overridden with ``force`` here, so a dirty abandon PRESERVES its
    content and reports the exact path instead of losing it). An UNMERGED
    branch — local and remote — is ALWAYS kept (§15.1): it is the
    only copy of work nobody merged, and deleting it is an operator decision
    naming the branch, never a lifecycle transition this function makes on its
    own. Work that is already on the default branch (merged by hand, where land
    cannot push) closes completely: ``remove_plan_worktree`` saves the ignored
    files, then removes the worktree and the local branch (owner decision C1).

    Idempotent — retiring an already-retired plan just re-reports its current
    worktree state. `run.py retire-plan` refuses a merged plan first (`merged_refusal`).
    """
    state = pwt.load_state(plan_dir)
    if not state:
        # Never isolated: no worktree or branch to touch; record the mark where
        # the registry reads it for such plans.
        rstate = rsi.load_state(plan_dir)
        rstate["retired"] = {"reason": reason, "at": lst.now(), "worktree": "none"}
        rsi.save_state(plan_dir, rstate)
        rstate["retired"].update(_prune_uv(plan_dir))   # after the mark, like the isolated path
        rsi.save_state(plan_dir, rstate)
        sl.release_all_ship_locks(plan_dir)
        rsi.release_lock(plan_dir)
        rsi.log_event(plan_dir, "plan_retired", session_ids=[], reason=reason)
        return {"status": "retired", "reason": reason,
                "detail": "never isolated — no worktree or branch to remove"}
    result = remove_plan_worktree(plan_dir, force=False)
    root = repo_root(plan_dir) or Path(state["repo_root"])
    slug = state["plan_slug"]
    state = pwt.load_state(plan_dir) or state          # re-read: teardown just wrote to it
    state["retired"] = {"reason": reason, "at": lst.now(), "worktree": result["status"]}
    pwt._save(plan_dir, state)
    state["retired"].update(_prune_uv(plan_dir))
    pwt._save(plan_dir, state)
    # §15's table keeps `plan-state/<slug>/` for `abandon` (stamped
    # `state: abandoned`), never blank the way a landed plan's claim is
    # cleared — a later `plan-adopt`/sweep needs to see a DELIBERATE
    # retirement, not an orphan (§1.5's UNKNOWN, untouchable-by-default class).
    # Written regardless of the teardown result above: a preserved (dirty)
    # worktree is still a retired plan. `path` is carried over ONLY when the
    # teardown above left the directory in place ("preserved") — anything else
    # means it is gone, and re-stamping the dead path here (s09 rework: this is
    # exactly what made `require_live` refuse right after a clean retire-plan)
    # would undo the null `remove_plan_worktree` just wrote.
    pwt._write_claim(root, slug, {
        "plan_slug": slug, "branch": state["branch"],
        "path": state["path"] if result["status"] == "preserved" else None,
        "base_ref": state.get("base_ref"), "default_branch": state.get("default_branch"),
        "created_at": state.get("created_at"), "plan_dir": str(plan_dir),
        "state": "abandoned", "abandoned_at": lst.now(), "reason": reason,
    })
    sl.release_all_ship_locks(plan_dir)
    rsi.release_lock(plan_dir)
    rsi.log_event(plan_dir, "plan_retired", session_ids=[], slug=slug,
                  status=result["status"], path=result["path"], branch=result["branch"],
                  reason=reason)
    return {**result, "reason": reason}


# ---- uv environments (contract §5, "External uv environments", cleanup) ---------------
def _prune_uv(plan_dir):
    """``{"uv_cleanup": done|pending|failed, "uv_cleanup_detail": {...}}`` for the state
    record teardown already writes. Never raises: a busy plan lock or a refusal is logged
    with the retry command, because land returns early once its Git cleanup succeeded."""
    res = uvp.prune_plan_uv(plan_dir)
    detail = {k: res[k] for k in ("removed", "kept", "retry", "error") if res.get(k)}
    rsi.log_event(plan_dir, "plan_uv_cleanup", session_ids=[], uv_cleanup=res["uv_cleanup"], **detail)
    if res["uv_cleanup"] != "done":
        print(f"uv cleanup {res['uv_cleanup']}: {res.get('error')}. Retry: {res['retry']}", file=sys.stderr)
    return {"uv_cleanup": res["uv_cleanup"], "uv_cleanup_detail": detail}


def _terminal_record(plan_dir):
    """``(kind, save)`` for the record holding this plan's RECORDED end (landed in the land
    state, or retired in ``_plan_worktree.json`` or ``run_state.json``), else None."""
    ctx = lst.context(plan_dir)
    st = lst.load(plan_dir, ctx) if ctx else None
    if st and st.get("state") == "landed":
        # Land records carry no plan folder today; one that does must name THIS folder.
        made_for = st.get("plan_dir")
        if made_for is not None and (not isinstance(made_for, str) or
                                     uve.folder_identity(made_for) != uve.folder_identity(plan_dir)):
            return None
        return "landed", lambda u: lst.save(plan_dir, ctx, {**st, "cleanup": {**(st.get("cleanup") or {}), **u}})
    pst = pwt.load_state(plan_dir)
    if pst and _retired(pst):
        return "retired", lambda u: pwt._save(plan_dir, {**pst, "retired": {**pst["retired"], **u}})
    rst = rsi.load_state(plan_dir)
    if _retired(rst, worktree="none"):
        return "retired", lambda u: rsi.save_state(plan_dir, {**rst, "retired": {**rst["retired"], **u}})
    return None


def _retired(state, worktree=None):
    """True only for a record ``retire_plan`` wrote: a dict holding ``reason`` (None or a
    string), ``at`` (a timestamp string) and ``worktree`` (a string; ``"none"`` in
    run_state.json, which only the never-isolated path writes). A partial record such as
    ``{"schema": 1}`` is not a recorded end."""
    rec = state.get("retired")
    return (isinstance(rec, dict) and isinstance(rec.get("at"), str) and bool(rec["at"])
            and "reason" in rec and (rec["reason"] is None or isinstance(rec["reason"], str))
            and isinstance(rec.get("worktree"), str)
            and (worktree is None or rec["worktree"] == worktree))


def prune_plan_uv_cli(plan_dir):
    """`--prune-plan-uv`: the retry route of a pending uv cleanup. Refuses, before it
    writes a tombstone or removes anything, unless the plan's recorded state is terminal."""
    rec = _terminal_record(plan_dir)
    if rec is None:
        return 2, {"uv_cleanup": "refused", "reason": (
            f"{plan_dir} is not recorded as landed or retired; its uv environments may still "
            "be in use. Nothing was written or removed.")}
    upd = _prune_uv(plan_dir)
    rec[1](upd)
    return (0 if upd["uv_cleanup"] == "done" else 1), {"plan_state": rec[0], **upd}


def main(argv=None):
    p = argparse.ArgumentParser(description="Remove external uv environments (contract §5).")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--prune-plan-uv", metavar="PLAN_DIR",
                   help="remove a landed or retired plan's uv environments (the teardown retry)")
    g.add_argument("--prune-unmarked-uv", action="store_true",
                   help="list key folders with no owner.json idle for 7 days (dry run)")
    g.add_argument("--prune-merged-uv", action="store_true",
                   help="list plans that own uv environments and whose pull request merged (dry run)")
    p.add_argument("--apply", action="store_true",
                   help="with --prune-unmarked-uv or --prune-merged-uv: remove them")
    a = p.parse_args(argv)
    if a.apply and a.prune_plan_uv:
        p.error("--apply goes with --prune-unmarked-uv or --prune-merged-uv")
    if a.prune_plan_uv:
        rc, out = prune_plan_uv_cli(a.prune_plan_uv)
    elif a.prune_merged_uv:
        import uv_merged  # noqa: PLC0415 — it imports land_pr_merged, which imports this module
        rc, out = 0, uv_merged.prune_merged(apply=a.apply)
    else:
        rc, out = 0, uvp.prune_unmarked(apply=a.apply)
    print(json.dumps(out, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
