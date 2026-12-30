"""Commit a DONE session's work on the plan branch, so `land` does not park on it.

Only under plan-level isolation, and only for sessions with no `post_session` commit
of their own. A file is a session's when an item of that session declares it in
`touches`; anything else stays uncommitted and is named in the output. Nothing under
`_plans/` is staged (contract §8.b).

A session with `post_session.git: owner` is the owner's to commit: its declared files are never
committed here, by any session's sweep, and are named as `left_for_owner`.

Waits while any session is DOING: parallel sessions share the plan worktree, and a
pre-commit hook may stash or rewrite their unfinished files. So every finalize sweeps
all DONE sessions, and the last one commits what earlier ones left.
"""
from pathlib import Path

import article_block as ab
import manifest_io as mio
import plan_scope as ps
import plan_ship as pship
import run_state_io as rsi
import touch_guard as tg
import worktree as wt


def attach(plan_dir, out):
    """`out` plus `plan_commit` when its session just became DONE. Never raises: the
    session is already recorded, so a commit problem is reported, not fatal."""
    try:
        report = _sweep(plan_dir, out.get("session"))
    except Exception as e:  # noqa: BLE001 — run state is already written; report, never lose `out`
        report = {"status": "failed", "reason": str(e)}
    return {**out, "plan_commit": report} if report else out


def _sweep(plan_dir, session_id):
    """The report, or None when this finalize has nothing to commit or to say."""
    tree = ps.plan_worktree(plan_dir)
    if not session_id or not tree:
        return None
    manifest = mio.load_manifest(plan_dir)
    statuses = ab.read_all_statuses((Path(plan_dir) / "PLAN.html").read_text())
    if statuses.get(session_id) != "DONE" or _own_commit(mio.session_by_id(manifest)[session_id]):
        return None
    dirty = _dirty(tree)
    if not dirty:
        return None
    running = sorted(s for s, st in statuses.items() if st == "DOING"
                     and s in mio.session_by_id(manifest))
    if running:
        return {"status": "deferred", "left_uncommitted": sorted(dirty),
                "reason": f"{', '.join(running)} still running in the plan worktree; the "
                          "last session to finish commits"}
    branch = wt.git(["rev-parse", "--abbrev-ref", "HEAD"], tree, check=True)[1]
    if branch != ps.plan_branch(plan_dir):
        return {"status": "skipped", "left_uncommitted": sorted(dirty),
                "reason": f"{tree} is on {branch!r}, not the plan branch"}
    return _commit_done(plan_dir, tree, manifest, statuses, dirty)


def _own_commit(session):
    return (session.get("post_session") or {}).get("git", "none") not in ("none", "owner")


def _dirty(tree):
    """{path: worktree status column} for every change outside `_plans/`."""
    out = wt.git(["status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"],
                 tree, check=True, strip=False)[1]
    return {e[3:]: e[1] for e in out.split("\0")
            if e and Path(e[3:]).parts[0] != ps.PLANS_DIR}


def _under(path, declared):
    return any(path == d or path.startswith(d + "/") for d in declared)


def _commit_done(plan_dir, tree, manifest, statuses, dirty):
    # Files an unfinished session also declares may hold its unverified work.
    unfinished = [p for s in manifest["sessions"]
                  if statuses.get(s["id"]) != "DONE" and tg.dispatched_at(plan_dir, s["id"])
                  for p in wt.member_touches(manifest, s["id"])]
    owned = pship.owner_files(manifest)
    theirs = sorted(p for p in dirty if _under(p, owned))
    left, commits, undeclared = {p: c for p, c in dirty.items() if p not in theirs}, [], []
    for s in manifest["sessions"]:
        sid = s["id"]
        if statuses.get(sid) != "DONE" or _own_commit(s):
            continue
        declared = wt.member_touches(manifest, sid)
        if not declared:
            undeclared.append(sid)
        mine = sorted(p for p in left if _under(p, declared) and not _under(p, unfinished))
        if not mine:
            continue
        sha, error = _commit(tree, mine, left,
                             f"feat({Path(plan_dir).resolve().name}): {sid} session work")
        if error:
            rsi.log_event(plan_dir, "session_commit_failed", session_ids=[sid], reason=error)
            return {"status": "failed", "session": sid, "reason": error,
                    "commits": commits, "left_uncommitted": sorted(left)}
        rsi.log_event(plan_dir, "session_committed", session_ids=[sid], commit=sha)
        commits.append({"session": sid, "sha": sha, "files": mine})
        for p in mine:
            del left[p]
    report = {"status": "committed" if commits else "skipped", "commits": commits}
    if theirs:
        report["left_for_owner"] = theirs
    if left:
        report["left_uncommitted"] = sorted(left)
        report["reason"] = (
            "not attributable to a finished session: no item `touches` covers these files, "
            "or an unfinished session also declares them"
            + (f"; no declared files at all for {', '.join(undeclared)}" if undeclared else "")
            + ". Commit or discard them before `land`.")
    return report


def _commit(tree, paths, columns, message):
    """(sha, None), or (None, why). Commits `paths` only, whatever else is staged."""
    specs = [f":(literal){p}" for p in paths]
    for _attempt in (1, 2):
        # A path with a clean worktree column is already staged (`git add` refuses a
        # staged deletion). The second pass re-adds what a formatting hook rewrote.
        # `-u` for a tracked file: `-A` refuses one whose folder an ignore rule covers.
        new = [p for p in paths if columns[p] == "?"] if _attempt == 1 else []
        old = [p for p in paths if p not in new and (columns[p] != " " or _attempt == 2)]
        rc, out, err = 0, "", ""
        for flag, group in (("-A", new), ("-u", old)):
            if rc == 0 and group:
                rc, out, err = wt.git(["add", flag, "--", *(f":(literal){p}" for p in group)], tree)
        if rc == 0:
            rc, out, err = wt.git(["commit", "-m", message, "--", *specs], tree,
                                  timeout=pship.GIT_TIMEOUT)
        if rc == 0:
            return wt.git(["rev-parse", "HEAD"], tree, check=True)[1], None
        if not wt._hooks_rewrote_the_tree(tree):  # noqa: SLF001 — the one retry rule
            break
    wt.git(["reset", "-q", "--", *specs], tree)
    return None, f"git refused the commit in {tree} (nothing left staged): {(err or out).strip()}"
