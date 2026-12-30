#!/usr/bin/env python3
"""worktree report — daily check of every git worktree; `--apply` removes the finished ones.

Why: the disk filled to 99% and again, both times
mostly from old git worktrees (64 GB in November, from plans that had LANDED
weeks earlier but kept their plan lock). A report alone did not help: on 2026-12-21
it called 25 of 287 worktrees SAFE and nobody acted on it. Owner decision C1,
2026-12-26: the job removes merged work itself, after it saves what git does not
hold. Owner decision N3, 2026-12-30: it also parks old unmerged work itself, after it proves that
the saved copy can be restored, and asks one question about what it cannot park. Weekly was too slow: on 2026-12-27
34 finished worktrees held 18 GB, so it runs daily. It asks its question on Mondays only.

For every main checkout under ROOTS it walks `git worktree list --porcelain`
and calls a worktree SAFE only when ALL hold:
  - `git status --porcelain` is empty, apart from untracked rebuildable folders (.venv ...)
  - its commits are MERGED into the default remote branch (worktree_facts.merged: in its
    history, the end of a merged pull request, or a merge would change nothing), or else
    `git log HEAD --not --remotes` is empty.
    A repo with no `origin` remote (work merged by hand) uses its
    local `main` or `master` as the default branch instead
  - no file changed in the last AGE_DAYS days, or MERGED_AGE_DAYS when merged
    (.venv / node_modules ignored)
  - no plan lock, or that plan is closed: its LAND_NOTICE.txt starts with LANDED or says
    THE LAND SUCCEEDED, or `run.py retire-plan` marked it
  - merged: worktree_archive.py can save every ignored file that is not rebuildable (not a
    secret, not over 2 GB, no other worktree inside). Not merged: there is no such file
  - no process has a file open, or its working folder, inside it (`lsof`), and no Orca tab is
    open in it. When Orca gives no list of its tabs, everything stays
Anything else is KEEP, with the first failing reason. App-made worktrees
(`<repo>/.claude/worktrees/<name>-<hex>`) are checked too: three of them
had stayed for weeks. The report also lists local branches merged into the default
remote branch that no worktree has checked out and no open plan owns.

Modes:
  (no flag)            write the daily report; delete nothing
  --apply              the launchd job: also remove the SAFE worktrees whose work is merged
                       and the merged branches unused for MERGED_AGE_DAYS, park the work that is
                       unmerged or uncommitted for AGE_DAYS, then book ONE owner question
                       (followup.py) for what it could not park.
                       It also clears a Git lock that a stopped housekeeping run left behind
  --repo DIR           print the report for one repo, with every reason, and what the owner must
                       decide: unmerged work, plans that look finished, unreleased commits (/repo-tidy)
  --repo DIR --apply   remove every SAFE row and merged branch of that repo
  --repo DIR --park [NAME ...]
                       save old unmerged work (commits, edits, ignored files) in the archive,
                       then remove its worktree and branch. NAME: only these worktree paths or
                       branches. The copy is restored once and compared before anything goes
Every removed sha is written to `worktree-apply-<stamp>.txt` in --out-dir before the first
removal; saved files go to worktree_archive.ARCHIVE.

launchd wakes it every 6 h (a missed interval during sleep is never caught up,
see com.gearbox.agent-janitor.prune.plist); it runs only when the newest report
is older than RUN_EVERY_S, so the real cadence is daily.
"""
import argparse
import datetime
import glob
import json
import os
import subprocess
import sys
import time

import worktree_archive as wa
from worktree_archive import git, rebuildable
from worktree_facts import (IN_USE, NO_ANSWER, NO_TABS, TAB_OPEN, branch_facts, default_name, default_ref,
                            free_branches, idle_days, in_use, lock_is_stale, merged, merged_branches, open_files,
                            open_plan, open_tabs, plan_last_event, plan_of, release_facts, worktrees)

HOME = os.path.expanduser("~")
ROOTS = os.environ.get("REPO_ROOTS", f"{HOME}/code:{HOME}/projects:{HOME}/src").split(":")  # your folders of repositories
OUT_DIR = f"{HOME}/.claude/logs"
AGE_DAYS = 14
MERGED_AGE_DAYS = 2  # merged work loses nothing; 2 days still spares a worktree in use today
RUN_EVERY_S = 86400 - 3600  # an hour of slack so a 6-hourly tick never slips a day
ASK_WEEKDAY = 0  # Monday: a daily question about the same old work is noise
WALK_SKIP = {".venv", "node_modules", ".git"}
ASK_KEY = "old-unmerged-work"
LOCK_AGE_DAYS = 1  # Git's housekeeping of a large repository takes minutes
ONLY_HERE = "branch with commits that are only on this Mac"


def main_checkouts(roots):
    """Main checkouts only: a `.git` DIRECTORY (a linked worktree has a `.git` file)."""
    found = set()
    for root in roots:
        for pat in (".git", "*/.git", "*/*/.git"):
            for g in glob.glob(os.path.join(root, pat)):
                if os.path.isdir(g):
                    found.add(os.path.realpath(os.path.dirname(g)))
    return sorted(found)


def newest_mtime(path):
    newest = 0.0
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = [d for d in dirnames if d not in WALK_SKIP]
        for name in filenames:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                pass
    return newest


def size_gb(path):
    out = subprocess.run(["du", "-sk", path], capture_output=True, text=True).stdout.split()
    return int(out[0]) / 2**20 if out else 0.0


def edits(entries):
    """The files that hold work which no commit has: not ignored, and not a file that a tool rebuilds."""
    return [rel for xy, rel in entries if xy != "!!" and not (xy == "??" and rebuildable(rel))]


def keep_reasons(repo, wt, age_days, is_merged, every=False):
    """Failing reasons, cheap checks first; [] when SAFE. Stops at the first unless `every`
    (--repo mode: a card that clears one reason must see the next). in_use runs
    only when nothing else failed."""
    path, out = wt["path"], []
    entries = wa.changes(path)
    if edits(entries):
        out.append("uncommitted changes")
    if not is_merged and git(["log", "HEAD", "--not", "--remotes", "--oneline"], path).strip():
        out.append("commits not pushed")
    if out and not every:
        return out[:1]
    if wt["locked"] is not None and not lock_is_stale(repo, wt["locked"]):
        out.append(f"plan lock not landed ({wt['locked'] or 'no reason'})")
    elif plan := plan_of(repo, path):  # a session's folder has no lock of its own
        out.append(f"its plan is open ({plan})")
    # A tool's own folder in ~/.cache (repo-health) is always merged, and its next run expects it.
    if age_days < (MERGED_AGE_DAYS if is_merged and "/.cache/" not in path else AGE_DAYS):
        out.append(f"a file changed {age_days:.0f} days ago")
    if out and not every:
        return out[:1]
    kept = [rel for xy, rel in entries if xy == "!!" and not rebuildable(rel)]
    if is_merged:  # saved before the removal, see worktree_archive.py
        try:
            wa.leftovers(repo, path)
        except wa.CannotSave as exc:  # one more reason; raised, it would replace the others
            out.append(str(exc))
    elif kept:
        out.append("ignored files that are not rebuildable: " + ", ".join(kept[:5]))
    if not out and (why := in_use(path)):
        out.append(why)
    return out if every else out[:1]


def check(repo, wt, now, base=None, every=False):
    age, done = (now - newest_mtime(wt["path"])) / 86400, False
    try:
        done = merged(wt["path"], base)
        reason = "; ".join(keep_reasons(repo, wt, age, done, every)) or None
    except wa.CannotSave as exc:
        reason = str(exc)
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        reason = f"check failed: {exc}"
    return {"verdict": "KEEP" if reason else "SAFE", "gb": size_gb(wt["path"]),
            "age_days": age, "reason": reason or "all checks passed", "path": wt["path"],
            "repo": repo, "locked": wt["locked"], "merged": done}


def old_work(rows, repos, now, names=()):
    """[(repo, name, why)]: everything unmerged or uncommitted that nobody changed for AGE_DAYS.
    `names`: look at these branches only."""
    old = [(r["repo"], r["path"], r["reason"]) for r in rows
           if r["verdict"] == "KEEP" and r["age_days"] >= AGE_DAYS and not r["reason"].startswith((IN_USE, TAB_OPEN, NO_TABS, "check failed"))]
    for repo in repos:
        base = default_ref(repo)
        old += [(repo, n, ONLY_HERE) for n in free_branches(repo, base) if base
                and (not names or n in names) and idle_days(repo, n, now) >= AGE_DAYS
                and git(["log", "-1", "--oneline", n, "--not", "--remotes"], repo).strip()
                and not merged(repo, base, n)]
    return old


def scan_repo(repo, now, every=False, names=()):
    """(rows, merged local branches) for one main checkout. `names`: check these worktrees only,
    and look for no merged branches (5 names of 51 worktrees took 35 minutes)."""
    try:
        wts, base = [w for w in worktrees(repo) if not names or w["path"] in names], default_ref(repo)
        branches = [] if names else merged_branches(repo, base)
    except (RuntimeError, subprocess.TimeoutExpired):
        return [], []
    rows = []
    for i, wt in enumerate(wts, 1):  # stderr: 86 worktrees took 51 silent minutes
        print(f"[{i}/{len(wts)}] {wt['path']}", file=sys.stderr, flush=True)
        rows.append(check(repo, wt, now, base, every))
    return rows, branches


def scan(roots, now=None, repos=None, every=False, names=()):
    """(rows sorted SAFE first, {repo: merged branches}) over `repos` or every repo under `roots`."""
    now = time.time() if now is None else now
    rows, branches = [], {}
    for repo in repos or main_checkouts(roots):
        r, b = scan_repo(repo, now, every, names)
        rows += r
        if b:
            branches[repo] = b
    return sorted(rows, key=lambda r: (r["verdict"] != "SAFE", -r["gb"])), branches


def render(rows, stamp, branches=None, list_branches=False, applying=False):
    safe = [r for r in rows if r["verdict"] == "SAFE"]
    mode = ("APPLY RUN - see APPLIED at the end for what was removed."
            if applying else "REPORT ONLY, nothing was deleted.")
    lines = [f"Worktree report {stamp} - {mode}",
             f"SAFE: {len(safe)} worktrees, {sum(r['gb'] for r in safe):.1f} GB. "
             f"KEEP: {len(rows) - len(safe)}. Checked: {len(rows)}.",
             *(f"WARNING: GitHub gave no answer for {r}. Merged work can be listed as not merged: run it again."
               for r in sorted(NO_ANSWER)), "",
             f"{'VERDICT':7}  {'SIZE GB':>7}  {'AGE d':>5}  REASON | PATH"]
    lines += [f"{r['verdict']:7}  {r['gb']:7.1f}  {r['age_days']:5.0f}  {r['reason']} | {r['path']}"
              for r in rows]
    if branches is None:  # nobody looked for them: "(none)" would be false
        return "\n".join(lines) + "\n"
    lines += ["", "MERGED LOCAL BRANCHES (tip is on the default branch, no worktree uses it)"]
    for repo, names in sorted(branches.items()):
        lines.append(f"  {len(names):4}  {repo}")
        lines += [f"          {n}" for n in names] if list_branches else []
    if not branches:
        lines.append("  (none)")
    return "\n".join(lines) + "\n"


def to_decide(repo, rows):
    """The part of the --repo report that no rule can settle. Reads only."""
    base = default_ref(repo)
    if base is None:
        return "\nTO DECIDE: unknown, this repo has no default branch\n"
    work, plans = [], set()
    items = [(n, repo, n) for n in free_branches(repo, base)] + [(r["path"], r["path"], "HEAD") for r in rows]
    for name, path, ref in items:
        try:
            plan = plan_of(repo, path) if ref == "HEAD" else open_plan(repo, name)
            loose = edits(wa.changes(path)) if ref == "HEAD" else []
            done = merged(path, base, ref)
            if loose or not done:
                work.append(f"  {name}: {'merged' if done else branch_facts(path, base, ref)}"
                            + (f", but not committed: {', '.join(loose[:5])}" if loose else "")
                            + (f" and {len(loose) - 5} more" if len(loose) > 5 else "")
                            + (f", open plan {plan}" if plan else ""))
            elif plan:
                plans.add(plan)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            work.append(f"  {name}: check failed: {exc}")
    ended = [f"  {p}: {plan_last_event(repo, p)}" for p in sorted(plans)]
    return "\n".join(["", f"UNMERGED WORK ({len(work)})", *(work or ["  (none)"]),
                      "", "OPEN PLANS WITH MERGED WORK (finished, or between two sessions)", *(ended or ["  (none)"]),
                      "", "NOT RELEASED OR NOT PUSHED", *(f"  {ln}" for ln in release_facts(repo, base)), ""])


def remove(repo, path, locked, before, unmerged=False):
    """Remove one worktree. `before`: its wa.all_work from before the copy. The copy can take minutes,
    so look again: a tab can open, and a file can come in or change. Without `unmerged` (--park)
    force is for untracked caches only."""
    if why := in_use(path):
        raise RuntimeError(why)
    new = [rel for xy, rel in before[1] if xy != "!!"]
    if wa.all_work(repo, path, unmerged) != before or not (unmerged or all(map(rebuildable, new))):
        raise RuntimeError("it changed after the check")
    if locked is not None:
        git(["worktree", "unlock", path], repo)
    git(["worktree", "remove", *(["--force"] if new else []), path], repo)


def apply(repo, rows, out_dir, stamp, weekly=False):
    """Remove the SAFE worktrees of `repo` (each re-checked, then its files saved), then its
    merged branches. `weekly`: only merged work, and only branches unused for MERGED_AGE_DAYS.

    Every removed sha is written to the recovery file BEFORE the first removal."""
    if open_tabs() is None:  # no branch goes either; FAILED: the summary of the run counts it
        return [f"FAILED  {repo}: {NO_TABS}, so nothing was removed"], "none"
    base, now = default_ref(repo), time.time()
    names = [n for n in merged_branches(repo, base) if not weekly or idle_days(repo, n, now) >= MERGED_AGE_DAYS]
    safe = [r for r in rows if r["verdict"] == "SAFE" and (r["merged"] or not weekly) and os.path.isdir(r["path"])]
    lines = [f"# {repo} - restore a branch with: git branch <name> <sha>"]
    for r in safe:
        lines.append(f"{git(['rev-parse', 'HEAD'], r['path']).strip()} worktree {r['path']}")
        br = git(["branch", "--show-current"], r["path"]).strip()
        if br:
            names.append(br)
    lines += [f"{git(['rev-parse', n], repo).strip()} branch {n}" for n in names]
    rec = wa.record(out_dir, stamp, "\n".join(lines) + "\n")
    done = []
    for r in safe:
        try:
            again = check(repo, {"path": r["path"], "locked": r["locked"]}, time.time(), base)
            if again["verdict"] != "SAFE":
                done.append(f"kept    {r['path']}: {again['reason']}")
                continue
            before = wa.all_work(repo, r["path"], False)
            saved = wa.save(repo, r["path"])
            remove(repo, r["path"], r["locked"], before)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:  # one bad row never stops the rest
            done.append(f"kept    {r['path']}: {exc}")
            continue
        done.append(f"removed {r['path']} ({r['gb']:.1f} GB)" + (f"; files saved in {saved}" if saved else ""))
    for n in merged_branches(repo, base):  # recomputed: removed worktrees free their branches
        if n in names:
            try:
                git(["branch", "-D", n], repo)
                done.append(f"deleted branch {n}")
            except RuntimeError as exc:
                done.append(f"kept    {n}: {exc}")
    return done, rec


def park_gate(repo, path):
    """(lock, branch) of a worktree that may be parked now, else raise. The scan can be an hour old."""
    lock = {w["path"]: w["locked"] for w in worktrees(repo)}[path]
    if lock is not None and not lock_is_stale(repo, lock):
        raise RuntimeError(f"its plan is open ({lock.split()[0] if lock else 'no name'}): finish or close the plan")
    if plan := plan_of(repo, path):
        raise RuntimeError(f"its plan is open ({plan}): finish or close the plan")
    if (age := (time.time() - newest_mtime(path)) / 86400) < AGE_DAYS:
        raise RuntimeError(f"a file changed {age:.0f} days ago")
    if why := in_use(path):
        raise RuntimeError(why)
    return lock, git(["branch", "--show-current"], path).strip()


def drop_branch(repo, branch, sha):
    """Delete a saved branch, or say why it stays. `branch -D` refuses one that another worktree uses; `update-ref` does not."""
    if git(["rev-parse", f"refs/heads/{branch}"], repo).strip() != sha:
        return "it moved after the copy"
    try:
        git(["branch", "-D", "--", branch], repo)
    except RuntimeError as exc:
        return str(exc)
    return None


def park(repo, rows, names, out_dir, stamp):
    """Save old unmerged work of `repo` in the archive, then remove it. Work of an open plan stays."""
    now, base, done = time.time(), default_ref(repo), []
    folders = {r["path"] for r in rows}
    old = [(name, why) for _, name, why in old_work(rows, [repo], now, names)]
    done += [f"kept    {n}: not in the list of old unmerged work" for n in names if n not in dict(old)]
    for name, _ in old:
        if names and name not in names:
            continue
        try:
            lock, branch = park_gate(repo, name) if name in folders else (None, name)
            if branch and branch == default_name(base):
                raise RuntimeError("it has the default branch checked out")
            if open_plan(repo, branch):
                raise RuntimeError(f"its plan is open ({open_plan(repo, branch)}): finish or close the plan")
            sha = git(["rev-parse", f"refs/heads/{branch}" if branch else "HEAD"], name if name in folders else repo).strip()
            before = wa.all_work(repo, name, True) if name in folders else None
            saved = wa.save(repo, name, base, unmerged=True) if name in folders else wa.save_branch(repo, name, base)
            wa.record(out_dir, stamp, f"{sha} parked {name} ({branch or 'no branch'}) in {saved}\n")
            if name in folders:
                remove(repo, name, lock, before, unmerged=True)
            stays = drop_branch(repo, branch, sha) if branch else None
            if stays and name not in folders:
                raise RuntimeError(stays)
        except KeyError:  # park_gate: another session removed the folder during the run
            continue
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            done.append(f"kept    {name}: {exc}")
            continue
        done.append(f"parked  {name}; saved in {saved}" + (f"; its branch stays: {stays}" if stays else ""))
    return done


def ask_owner(old, report):
    """Book ONE question for the owner about `old`. While it waits for an answer, ask nothing new."""
    tool = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "followup.py")]
    listed = subprocess.run([*tool, "list", "--json"], capture_output=True, text=True, check=True)
    if any(i.get("key") == ASK_KEY for i in json.loads(listed.stdout)):
        return "the owner question is already open"
    per = {}
    for repo, _, _ in old:
        per[os.path.basename(repo)] = per.get(os.path.basename(repo), 0) + 1
    where = ", ".join(f"{k} {v}" for k, v in sorted(per.items(), key=lambda kv: -kv[1]))
    text = (f"The daily cleanup could not save and remove {len(old)} work folders and branches that nobody "
            f"changed for {AGE_DAYS} days ({where}). The list, with the reason for each one, is at the end of {report}. "
            "A1 (my pick): a session goes through the list: it finishes or closes the open plans, repairs what stops "
            "the copy, and asks you only before it deletes something that has no copy. "
            "A2: leave them and ask again in 30 days (followup.py defer <id> --to <date>).")
    r = subprocess.run([*tool, "add", "--owner", "--key", ASK_KEY, "--due", datetime.date.today().isoformat(),
                        "--title", f"{len(old)} old pieces of unmerged work that the cleanup could not save",
                        "--check", text, "--repo", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))],
                       capture_output=True, text=True)
    return (r.stdout if r.returncode == 0 else f"NOT asked: {r.stderr}").strip()


def due(out_dir, now):
    reports = glob.glob(os.path.join(out_dir, "worktree-report-*.txt"))
    return not reports or now - max(os.path.getmtime(p) for p in reports) >= RUN_EVERY_S


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--force", action="store_true", help="run even if a report is under a day old")
    ap.add_argument("--root", action="append", help="scan this folder instead of the defaults")
    ap.add_argument("--out-dir", default=OUT_DIR)
    ap.add_argument("--repo", help="report on this one main checkout and print it; no weekly file")
    ap.add_argument("--apply", action="store_true",
                    help="remove merged work; with --repo: every SAFE row and merged branch of it")
    ap.add_argument("--park", nargs="*", metavar="NAME",
                    help="with --repo: save old unmerged work in the archive, then remove it")
    args = ap.parse_args(argv)
    now = time.time()
    stamp = datetime.date.today().isoformat()
    if args.park is not None and (args.apply or not args.repo):
        ap.error("--park needs --repo and goes without --apply")
    if args.repo:
        repo = os.path.realpath(args.repo)
        if not os.path.isdir(os.path.join(repo, ".git")):
            ap.error("--repo needs the main checkout, not a linked worktree")
        rows, branches = scan([], now, repos=[repo], every=True, names=args.park or ())
        print(render(rows, stamp, None if args.park else branches, list_branches=True, applying=args.apply), end="")
        if not args.apply and args.park is None:
            print(to_decide(repo, rows), end="")
        if args.apply:
            done, rec = apply(repo, rows, args.out_dir, stamp)
            print("\nAPPLIED (recovery file: " + rec + ")")
            print("\n".join(f"  {d}" for d in done) or "  nothing to remove")
        if args.park is not None:
            print("\nPARKED")
            print("\n".join(f"  {d}" for d in park(repo, rows, args.park, args.out_dir, stamp)) or "  nothing to park")
        return 0
    if not args.force and not due(args.out_dir, now):
        return 0
    repos = main_checkouts(args.root or ROOTS)
    rows, branches = scan([], now, repos=repos)
    os.makedirs(args.out_dir, exist_ok=True)
    out = os.path.join(args.out_dir, f"worktree-report-{stamp}.txt")
    with open(out, "w") as fh:
        fh.write(render(rows, stamp, branches, applying=args.apply))
    safe = [r for r in rows if r["verdict"] == "SAFE"]
    msg = f"{len(safe)} worktrees look safe to remove ({sum(r['gb'] for r in safe):.1f} GB). Nothing deleted."
    if args.apply:
        msg = weekly_apply(rows, repos, out, args.out_dir, stamp)
    print(f"{msg} Report: {out}")
    return 0


def clear_git_lock(repo, now):
    """Remove the lock of a Git housekeeping run that was stopped, or None. Git never clears it and
    then skips all housekeeping without a word: 73,559 loose files in seven weeks. A
    running one keeps the file open."""
    lock = os.path.join(repo, ".git", "objects", "maintenance.lock")
    try:
        st = os.lstat(lock)
    except FileNotFoundError:
        return None
    if st.st_size or now - st.st_mtime < LOCK_AGE_DAYS * 86400 or open_files(lock):
        return None
    os.remove(lock)
    return f"cleared {lock}: an old Git lock that no process used"


def weekly_apply(rows, repos, report, out_dir, stamp):
    """The owner's standing yes: remove merged work (C1), park old unmerged work after
    the restore proof (N3), and ask once about what cannot be parked."""
    done, old = [], []
    for repo in repos:
        mine = [r for r in rows if r["repo"] == repo]
        try:
            done += filter(None, [clear_git_lock(repo, time.time())])
            done += apply(repo, mine, out_dir, stamp, weekly=True)[0]
            if repo not in NO_ANSWER and open_tabs() is not None:  # never park or ask from a wrong list
                lines = park(repo, [r for r in mine if os.path.isdir(r["path"])], [], out_dir, stamp)
                done += lines
                old += [(repo, *ln.removeprefix("kept").strip().split(": ", 1)) for ln in lines if ln.startswith("kept")]
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:  # one repo never stops the rest
            done.append(f"FAILED  {repo}: {exc}")
    monday = datetime.date.fromisoformat(stamp).weekday() == ASK_WEEKDAY
    asked = "no old unmerged work" if not old else ask_owner(old, report) if monday else "asked on Mondays"
    with open(report, "a") as fh:  # single-writer: the run that wrote this report
        fh.write("\nAPPLIED\n" + ("".join(f"  {d}\n" for d in done) or "  nothing to remove\n"))
        fh.write(f"\nOLD UNMERGED WORK ({asked})\n" + "".join(f"  {name}: {why}\n" for _, name, why in old))
    count = {k: sum(d.startswith(k) for d in done) for k in ("removed", "deleted", "parked", "FAILED")}
    return (f"Removed {count['removed']} worktrees and {count['deleted']} branches, {count['FAILED']} repos failed. "
            f"Old unmerged work: {count['parked']} saved and removed, {len(old)} left ({asked}).")


if __name__ == "__main__":
    sys.exit(main())
