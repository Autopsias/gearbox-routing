#!/usr/bin/env python3
"""land_pr_merged.py — what follows a merged pull request (plan-isolation-contract.md §19.2 step 3).

`reconcile_merged_pr`, whoever merged it: `landed_sha` in `land.json`, `finished_at` in
`finish.json`, the plan worktree removed, and the checkout that owns the default branch
fast-forwarded only when that can lose nothing. `land_pr_repair` re-exports it. Also the
`gh` calls both modules share.
"""
from __future__ import annotations

import contextlib
import os  # noqa: F401 — the kept-copy writes moved to land_ff_lines; tests patch lpm.os
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path

import land_brief as lb
import land_broker as lbk
import land_gate as lgt
import land_index_merge as lim
import land_lane as ll
import land_state as lst
import plan_teardown as pt
import plan_worktree as pwt
import safe_json as sj
from land_ff_lines import (LINE_LISTS, _blobs, _both_lines, _keep_copies, _only_added,  # noqa: F401 — re-exported
                           _remaining, _stuck_action, _tmp_dir, _write_copy, checkout_lock, in_repo, write_lock)
from worktree import git

GH_TIMEOUT_S = 600


class GhFailed(Exception):
    """`gh` did not answer in a readable form. The caller parks; it never guesses."""


def gh(args, cwd):
    try:
        p = subprocess.run(["gh", *args], cwd=str(cwd), capture_output=True, text=True,
                           errors="replace", timeout=GH_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GhFailed(f"gh {args[0]} {args[1]}: {exc}") from exc
    if p.returncode != 0:
        raise GhFailed(f"gh {args[0]} {args[1]} failed (exit {p.returncode}): {p.stderr.strip()[:500]}")
    return p.stdout


def gh_object(args, cwd):
    data = sj.load_dict(gh(args, cwd))
    if data is None:
        raise GhFailed(f"gh {args[0]} {args[1]} did not answer with a JSON object")
    return data


def park(plan_dir, ctx, st, kind, why, **extra):
    return lst.park(plan_dir, ctx, st, kind, f"LAND PARKED — {why}", **extra)


def one_repository(ctx):
    """`(ctx, None)` with the lane rule's remote for fetch, push and cleanup, or `(ctx, why)` when
    that remote fetches from and pushes to different repositories. With no writable remote by
    the rule, `ctx` is unchanged: the lane pick then parks or leaves the pull request path."""
    try:
        remotes = ll._remotes(ctx["root"], ll.run_git)
    except ll.LaneError as e:
        return ctx, str(e)
    name = ll.pick_remote(remotes)[0]
    if name is None:
        return {**ctx, "remotes": remotes}, None
    rc, out, err = git(["remote", "get-url", "--all", name], ctx["root"])
    urls = out.splitlines() + remotes[name]
    if rc or len({(ll.github_repo(u) or "").lower() or u for u in urls}) != 1:
        return ctx, (f"remote {name} fetches from {out.splitlines() or err} and pushes to {remotes[name]}. "
                     "The gates, the push and the pull request must use one repository. Fix its URLs, "
                     "then land again.")
    return {**ctx, "remotes": remotes, "remote": name, "upstream": f"{name}/{ctx['default']}",
            "github_repo": ll.github_repo(urls[0])}, None


def guarded(owner, ref, at):
    """Shell test: the checkout `owner` still is on branch `ref` at commit `at`."""
    def line(*argv):
        return shlex.join(["git", "-C", str(owner), *argv])
    now = f'"$({line("symbolic-ref", "HEAD")}) $({line("rev-parse", "HEAD")})"'
    return f"test {now} = {shlex.quote(f'{ref} {at}')}"


# --- after the merge ----------------------------------------------------------------------

INDEX = "_plans_index.md"   # merged by plan row (`land_index_merge`), not by line union
_FF_BOUND = threading.local()


def _ff_bound():
    return getattr(_FF_BOUND, "deadline", None), getattr(_FF_BOUND, "now_fn", time.time)


def _git_bounded(deadline, now_fn=time.time):
    if deadline is None:
        return git

    def _run(args, cwd, *, check=False, strip=True, timeout=300):
        return git(args, cwd, check=check, strip=strip, timeout=_remaining(deadline, timeout, now_fn))

    return _run


def _rev(run_git, cwd, expr, deadline=None):
    if deadline is None:
        return lst.rev(cwd, expr)
    rc, out, _ = run_git(["rev-parse", "--verify", "--quiet", expr], cwd)
    return out if rc == 0 and out else None


def _line_list(owner, target, head, path):
    """A line list may be carried over only when both sides did nothing but add lines to it."""
    p = Path(owner) / path
    old, new = _blobs(owner, path, (head, target), *_ff_bound())
    if path == INDEX:
        return lim.index_verdict(owner, path, (old, new))
    linked = p.is_symlink() or p.resolve() != Path(owner).resolve() / path
    if old.returncode or new.returncode or linked or not p.is_file():
        return "blocks", None
    mine = p.read_bytes()
    added = _only_added(old.stdout, mine) and _only_added(old.stdout, new.stdout)
    return ("grown", mine) if added else ("blocks", None)


def _plan_copy(owner, target, path, *, deadline=None, now_fn=None):
    """How a plan file stands against `target`: `(verdict, its bytes)`."""
    if deadline is None:
        deadline, now_fn = _ff_bound()
    elif now_fn is None:
        now_fn = time.time
    p = Path(owner) / path
    blob = _blobs(owner, path, (target,), deadline, now_fn)[0]
    if blob.returncode != 0:
        return "stays", None                      # not in the target: nothing overwrites it
    if p.is_symlink() or p.resolve() != Path(owner).resolve() / path or not p.is_file():
        return "blocks", None
    mine = p.read_bytes()
    if mine == blob.stdout:
        return "same", mine
    # The event log and a findings list only grow: the merged copy is their start. They are put back after the merge.
    if path.endswith(("/run.ndjson", ".findings.ndjson")) and mine.startswith(blob.stdout):
        return "grown", mine
    return "blocks", None


def _removable(owner, target, head):
    """`(files to take out of the way, paths that forbid touching the checkout)`. A local file the
    incoming commits do not touch is neither: git keeps it through the fast-forward."""
    run_git = _git_bounded(*_ff_bound())
    rc, out, err = run_git(["status", "--porcelain", "-z", "-uall", "--no-renames",
                            "--ignore-submodules=none"], owner, strip=False)
    changed_rc, changed, changed_err = run_git(["diff", "--name-only", "-z", "--no-renames", head, target],
                                               owner, strip=False)
    if rc != 0 or changed_rc != 0:
        return [], [f"git status failed: {(err or changed_err).strip()}"]
    incoming = set(changed.split("\0"))
    take, blocking = [], []
    for entry in filter(None, out.split("\0")):
        path = entry[3:]
        if path not in incoming:
            continue
        if entry[:2] == " M" and path in LINE_LISTS:
            verdict, mine = _line_list(owner, target, head, path)
        elif entry[:2] in ("??", " M") and path.startswith("_plans/"):
            verdict, mine = _plan_copy(owner, target, path)
        elif entry[:2] in ("M ", "A ") and path.startswith("_plans/") and _plan_copy(owner, target, path)[0] == "same":
            continue                              # staged as the target has it: git keeps it through the fast-forward
        else:
            verdict, mine = "blocks", None
        if verdict == "blocks":
            blocking.append(path)
        elif verdict != "stays":
            take.append((path, verdict, mine, entry[:2] == " M"))
    return take, blocking


def _saved_dir(ctx):
    """Copies of the files a fast-forward moved aside. It holds files only after a killed run."""
    return pwt.plan_state_dir(ctx["root"], ctx["slug"]) / "ff-saved"


def _checkout_lock_path(ctx):
    """One lock file per repository, beside every plan's state folder: all plans take the same one."""
    return pwt.plan_state_dir(ctx["root"], ctx["slug"]).parent / "ff-checkout.lock"


def _restore_saved(ctx, deadline=None, now_fn=time.time):
    """Put back what a killed fast-forward moved aside, under the shared checkout lock, so no other
    plan's fast-forward resets a file between this read and this write. A file that is missing, or
    is still the start of its copy, gets the copy. The event log only grows, so it gets the copy
    plus the lines written since, and so does the outcomes log. The plans index is never put back:
    its rows need a person (`saved_note` says so). Any other file that moved on is left, and so is
    its copy. Each file is written whole or not at all. With `deadline`, no wait and no write
    outlasts it: what is not put back by then stays in `ff-saved`."""
    saved = _saved_dir(ctx)
    if not saved.is_dir():
        return
    try:
        owner = lb.owner_of_default(git, ctx["root"], ctx["default"])
        if owner is None:
            return
        with checkout_lock(_checkout_lock_path(ctx), deadline, now_fn):
            rc, out, _ = git(["status", "--porcelain", "-z", "-uall", "--no-renames"], owner, strip=False,
                             timeout=_remaining(deadline, 300, now_fn))
            plan = f"_plans/{ctx['slug']}/"
            others = rc != 0 or any(not e[3:].startswith(plan) for e in out.split("\0") if e)
            for copy in sorted(p for p in saved.rglob("*") if p.is_file()):
                with contextlib.suppress(TimeoutError, ValueError):
                    _restore_one(owner, saved, copy, others, deadline, now_fn)
    except (TimeoutError, subprocess.TimeoutExpired):
        return                                    # the copies stay; the next run puts them back


def _restore_one(owner, saved, copy, others, deadline, now_fn):
    rel = copy.relative_to(saved).as_posix()
    # With someone else's edits there, only what merges and loses nothing is put back.
    if others and copy.name != "run.ndjson" and rel not in LINE_LISTS:
        return
    dest = sj.resolve_inside(owner, rel)
    if dest.is_symlink():
        return
    if rel == INDEX:       # never by line: that brings back a row we deleted, or keeps two versions of one
        if dest.is_file() and dest.read_bytes() == copy.read_bytes():
            copy.unlink()                         # the checkout never lost it: nothing to merge
        return
    with write_lock(dest, deadline, now_fn):      # a writer may append between the read and the write
        data, now = copy.read_bytes(), (dest.read_bytes() if dest.is_file() else b"")
        if dest.name == "run.ndjson":
            had = set(data.splitlines(keepends=True))
            data += b"".join(ln for ln in now.splitlines(keepends=True) if ln not in had)
        elif rel in LINE_LISTS:
            data = _both_lines(now, data)
        elif dest.exists() and not (now and data.startswith(now)) and \
                _plan_copy(owner, "HEAD", rel, deadline=deadline, now_fn=now_fn)[0] != "same":
            return                                # neither ours half-written nor HEAD's copy: not ours
        _write_copy(dest, data, _tmp_dir(saved), deadline, now_fn)   # an interrupt leaves the old file
    copy.unlink()                                 # only once the combined file is in place


def saved_note(ctx):
    """Where the copies are that `_restore_saved` did not put back, or ""."""
    saved = _saved_dir(ctx)
    left = sorted(p.relative_to(saved).as_posix() for p in saved.rglob("*") if p.is_file())
    rows = (f" {INDEX} is never merged for you: compare the copy with the checkout's file, make each plan's "
            "row right by hand, then move the copy away.") if INDEX in left else ""
    return f"\nNot put back into the checkout: {left}. Copies are in {saved}.{rows}" if left else ""


def safe_fast_forward(ctx, fetch_error=None, publish=None, *, deadline=None, now_fn=time.time):
    """Fast-forward the checkout that owns the default branch only when nothing can be lost.
    After a failed fetch the remote-tracking ref is stale, so nothing is compared with it.
    `publish` (the Local Lane with no writable remote) is `(base, commit)`: the checkout moves to
    `commit` only while it is on the default branch at exactly `base`. No command is given for it.
    `deadline` (the publish window) bounds every git call and wait: TimeoutError when it runs out."""
    root, default, remote = ctx["root"], ctx["default"], ctx["remote"]
    run_git = _git_bounded(deadline, now_fn)
    prev_dl, prev_now = _ff_bound()
    _FF_BOUND.deadline, _FF_BOUND.now_fn = deadline, now_fn
    try:
        try:
            owner = lb.owner_of_default(run_git, root, default) if remote or publish else None
            if owner is None:
                return {"status": "no-owner" if remote else "no-remote", "owner": None, "command": None}
            head = _rev(run_git, owner, "HEAD", deadline)
            pin, new = publish or (head, None)            # read once: the merge holds only while it stays
            command = (None if publish else
                       f"git -C {shlex.quote(owner)} fetch {shlex.quote(remote)} && "
                       f"{guarded(owner, f'refs/heads/{default}', head)} && "
                       f"git -C {shlex.quote(owner)} merge --ff-only --no-overwrite-ignore {shlex.quote(f'{remote}/{default}')}")
            res = {"owner": owner, "command": command, "blocking": []}
            if fetch_error:
                return {**res, "status": "fetch-failed", "blocking": [f"git fetch failed: {fetch_error}"]}
            target = new or _rev(run_git, root, f"refs/remotes/{remote}/{default}", deadline)
            if not head or not target or run_git(["merge-base", "--is-ancestor", head, target], owner)[0] != 0:
                return {**res, "status": "blocked", "blocking": [f"{default} has commits {remote} does not"]}
            if head == target:
                return {**res, "status": "up-to-date", "command": None}
        except subprocess.TimeoutExpired as exc:
            if deadline is not None:
                raise TimeoutError("publish window expired before local fast-forward") from exc
            raise
        rc, why, blocking = _ff_locked(ctx, owner, head, target, pin, run_git, deadline, now_fn)
    finally:
        _FF_BOUND.deadline, _FF_BOUND.now_fn = prev_dl, prev_now
    if blocking:
        return {**res, "status": "blocked", "blocking": blocking}
    if rc != 0:
        return {**res, "status": "ff-failed", "blocking": [why]}
    return {**res, "status": "fast-forwarded", "command": None}


def _ff_locked(ctx, owner, head, target, pin, run_git, deadline, now_fn):
    """The read, reset, merge and put back under the shared checkout lock, which `_restore_saved`
    takes too: no plan puts a line back between another plan's read and its reset. Bounded by
    `deadline` (TimeoutError, nothing touched). `(exit code, git's message, blocking paths)`."""
    with checkout_lock(_checkout_lock_path(ctx), deadline, now_fn):
        try:
            take, blocking = _removable(owner, target, head)
        except subprocess.TimeoutExpired as exc:
            if deadline is not None:
                raise TimeoutError("publish window expired before local fast-forward") from exc
            raise
        if blocking:
            return 1, "", blocking
        return (*_merge_around(ctx, owner, target, take, pin, run_git=run_git, deadline=deadline, now_fn=now_fn), [])


def _merge_around(ctx, owner, target, take, pin, *, run_git=git, deadline=None, now_fn=time.time):
    """Fast-forward with the plan files in the way moved aside: `(exit code, git's message)`."""
    saved = _saved_dir(ctx)
    take, stuck = _keep_copies(saved, take, owner, deadline, now_fn)   # a copy first: a crash loses nothing
    if stuck:
        return 1, _stuck_action(saved, owner, stuck)
    rc, out, err, raised = 1, "", "", None
    try:
        try:
            for path, _, _, tracked in take:
                if tracked:
                    run_git(["checkout", "--", path], owner)
                else:
                    (Path(owner) / path).unlink()
            # `--ff-only` accepts any ancestor on any branch, so the checkout is read last, just before it.
            want = [pin, f"refs/heads/{ctx['default']}"]
            on_pin = [_rev(run_git, owner, "HEAD", deadline), run_git(["symbolic-ref", "--quiet", "HEAD"], owner)[1]] == want
            merge_timeout = _remaining(deadline, 600, now_fn) if on_pin else 600
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            if deadline is not None:
                raise TimeoutError("publish window expired before local fast-forward merge") from exc
            raise
        if not on_pin:
            rc, out, err = 1, "", f"{owner} is no longer on {ctx['default']} at {pin[:12]}"
        else:
            rc, out, err = git(["merge", "--ff-only", "--no-overwrite-ignore", target], owner, timeout=merge_timeout)
    except Exception as exc:  # noqa: BLE001 — re-raised after restore; BaseException keeps ff-saved
        raised = exc
    kept = _put_back(owner, take, rc, deadline, now_fn, pin, _tmp_dir(saved))
    for path, _, _, _ in take:                    # put back: no copy is needed
        if path not in kept:
            (saved / path).unlink(missing_ok=True)
    late = [path for path, exc in kept.items() if isinstance(exc, TimeoutError)]
    if raised is None and late:
        raised = TimeoutError(f"could not put back {late} in the publish window; copies stay in {saved}")
    if raised is not None:
        raise raised
    # An index row conflict is no timeout: git's answer stands, and `saved_note` tells what to do.
    return rc, (err or out).strip()[:1000] + (saved_note(ctx) if kept else "")


def _put_back(owner, take, rc, deadline, now_fn, pin, tmp_dir):
    """Write back what the fast-forward moved aside: every file after a failed or stopped merge, the
    grown ones after a good one. A grown file is merged by line with what is there now, under its
    writer's lock: another session may have appended while git ran. Returns `{path: why}` for what it
    could not write (TimeoutError: the window ran out; ValueError: index rows that cannot merge, or a
    path that leaves the checkout). Their copy stays in `ff-saved`: `_restore_saved` puts it back on
    the next run, except the plans index, whose rows a person merges."""
    kept = {}
    for path, verdict, mine, _ in take:
        if rc == 0 and verdict not in ("grown", "reconciled"):
            continue
        try:
            dest = sj.resolve_inside(owner, path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if verdict == "reconciled":
                lim.write_index(dest, _blobs(owner, INDEX, (pin,), deadline, now_fn)[0], mine, rc, deadline, now_fn)
                continue
            with write_lock(dest, deadline, now_fn):
                data = mine
                if verdict == "grown" and dest.is_file():
                    now = dest.read_bytes()   # after a failed merge, keep the local order
                    data = _both_lines(now, mine) if rc == 0 else _both_lines(mine, now)
                _write_copy(dest, data, tmp_dir, deadline, now_fn)
        except (TimeoutError, ValueError) as exc:
            kept[path] = exc
    return kept


def _finish_record(ctx, landed_sha=None):
    """Read `finish.json`; with a sha, stamp the plan finished (registry_plans.py reads it)."""
    import finish  # noqa: PLC0415 — s05 turns finish into a shim that calls this module
    with finish._exclusive(ctx):
        path = finish.state_path(ctx["root"], ctx["slug"])
        rec = finish.ssio.read_json_with_bak(path) or {}
        if landed_sha:
            rec.update(finished_at=lst.now(), mode="apply", landed_sha=landed_sha)
            finish.ssio.durable_write_json(path, rec)
    return rec


def reconcile_merged_pr(plan_dir, land_state=None, ctx=None):
    """Finish a land whose pull request GitHub says is MERGED, whoever merged it.

    None when there is no pull request or it is not merged; else a `landed` answer, or a
    park when GitHub cannot be read. Safe to run again. The caller holds the run lock.
    It writes the land's one `plan_land_complete`; the caller writes none for `landed`.
    `ctx`: the land's context with its one remote already resolved (`one_repository`)."""
    resolved, ctx = ctx is not None, ctx or lst.context(plan_dir)
    if ctx is None:
        return None
    st = land_state if land_state is not None else lst.load(plan_dir, ctx)
    url = sj.get_str(st, "pr_url")
    if not url:
        return None
    answer = {"action": "landed", "pr_url": url, "reviewed_sha": st.get("reviewed_sha"),
              "landed_on": ctx["default"]}
    ctx, mixed = (ctx, None) if resolved else one_repository(ctx)
    if mixed:
        return park(plan_dir, ctx, st, "mixed-repository", mixed)
    if st.get("state") == "landed" and st.get("landed_sha"):
        # Already known merged: never ask again, only redo what a crash left undone.
        done = _finish_record(ctx).get("finished_at")
        rest = {"message": "already landed — nothing to do"} if done else _finalize(plan_dir, ctx, st)
        return {**answer, **rest, "merge_sha": st["landed_sha"]}
    try:
        pr = gh_object(["pr", "view", url, "--json", "state,mergeCommit,baseRefName,headRefOid"], ctx["root"])
    except GhFailed as e:
        return park(plan_dir, ctx, st, "pr-lookup-failed", f"cannot tell whether {url} merged: {e}")
    if pr.get("state") != "MERGED":
        return None
    # Before the checks below: a merge that parks keeps the plan folder, and so its brokers.
    lbk.stop_brokers(pwt.plan_worktree_path(ctx["root"], ctx["slug"]))
    sha = sj.get_str(sj.get_dict(pr, "mergeCommit"), "oid", "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or pr.get("baseRefName") != ctx["default"]:
        return park(plan_dir, ctx, st, "pr-merged-unexpected", f"{url} is merged into "
                     f"{pr.get('baseRefName')!r} with merge commit {sha!r}, not into {ctx['default']}.")
    # The head is the branch's last commit under a squash merge and a merge queue too.
    pushed = st.get("pr_head") or st.get("reviewed_sha")   # the Local Lane rewrites `reviewed_sha`
    accepted = pr.get("headRefOid") == (st.get("hand_merge") or {}).get("head")   # land_hand_merge
    if not accepted and pr.get("headRefOid") != pushed:
        return park(plan_dir, ctx, st, "pr-merged-unexpected", f"{url} is merged with head "
                    f"{pr.get('headRefOid')!r}, not the reviewed commit {pushed!r}. Commits no local gate "
                    f"read are on {ctx['default']}: check them yourself.")
    if not accepted and (missing := _ungated(st, pushed)):
        return park(plan_dir, ctx, st, "pr-merged-unexpected", f"{url} is merged with head {pushed}, but "
                    f"{missing}. Check what is on {ctx['default']} yourself.")
    st.pop("park", None)
    st.update(state="landed", landed_sha=sha, landed_on=ctx["default"])
    lst.save(plan_dir, ctx, st)
    return {**answer, **_finalize(plan_dir, ctx, st), "merge_sha": sha}


def merged_red_gates(st):
    """(red gates, gate_key) of the local run that read the merged PR head, or None. Lets the owner
    answer a gate that failed here but whose PR merged on green CI (`land-verify`); no other case."""
    run, pushed = sj.get_dict(st, "pr_gated") or {}, st.get("pr_head") or st.get("reviewed_sha")
    red = [g for g in run.get("red") or [] if isinstance(g, str)]
    if (st.get("state") != "parked" or (st.get("park") or {}).get("kind") != "pr-merged-unexpected"
            or not red or not pushed or run.get("head") != pushed or not run.get("gate_key")):
        return None
    return red, run["gate_key"]


def _ungated(st, head):
    """Why the local gates do not vouch for pull request head `head`, or None. A gate the owner
    answered `verified-on-box` for that run counts."""
    run = sj.get_dict(st, "pr_gated") or {}
    if run.get("head") != head:
        return "no local gate run finished on that commit"
    answered = {g for g, r in (st.get("on_box_gates") or {}).items()
                if r.get("gate_key") == run.get("gate_key") and r.get("outcome") == lgt.VERIFIED_ON_BOX}
    red = sorted(set(run.get("red") or []) - answered)
    return f"these local gates have no pass and no recorded owner answer: {red}" if red else None


def _logged(plan_dir, sha):
    """Does the event log already hold this land's completion?"""
    log = Path(plan_dir) / "run.ndjson"
    rows = sj.load_rows(log.read_text(errors="replace"))[0] if log.is_file() else []
    return any(r.get("event") == "plan_land_complete" and r.get("outcome") == "landed"
               and r.get("landed_sha") == sha for r in rows)


def _finalize(plan_dir, ctx, st):
    """The event, the cleanup, the fast-forward, and `finished_at` LAST so a killed run redoes
    them all. Each step is safe to repeat."""
    url, sha = st["pr_url"], st["landed_sha"]
    _restore_saved(ctx)                           # first: the event log may be among them
    lst.clear_notice(plan_dir)
    if not _logged(plan_dir, sha):
        import land_pr  # noqa: PLC0415 — land_pr imports this module
        land_pr._complete(plan_dir, ctx, st, True, {"action": "landed"})
    fetched = git(["fetch", ctx["remote"], ctx["default"]], ctx["root"], timeout=GH_TIMEOUT_S)
    cleanup = pt.step_cleanup(plan_dir, ctx, st)
    checkout = safe_fast_forward(ctx, (fetched[2] or fetched[1])[:500] or "no output" if fetched[0] else None)
    note = saved_note(ctx)
    message = f"Merged {url} into {ctx['default']}."
    if checkout["status"] in ("blocked", "ff-failed", "fetch-failed"):
        message += (f"\nThe checkout {checkout['owner']} was left untouched: {checkout['blocking']}. "
                    f"Clear that, then run:\n  {checkout['command']}")
    message += note
    if note or checkout["status"] in ("blocked", "ff-failed", "fetch-failed"):
        lst.write_notice(plan_dir, message)
    _finish_record(ctx, sha)
    return {"cleanup": cleanup, "checkout": checkout, "message": message}
