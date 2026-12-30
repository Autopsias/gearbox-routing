"""Which plans are finished and merged, so that nothing about them waits for anyone.

All of it must hold: every session is DONE or WONTFIX; GitHub has a merged pull request for the plan's branch into its main
branch; the branch on GitHub is gone or stands exactly where that pull request ended; the local branch is gone or holds only
commits of that pull request; and no on-box hold is open, because that work is left after a merge. The dates of commits prove
nothing here: a commit from before the merge can be one that nobody pushed.

A plan can also reach the main branch with no pull request (a merge on this Mac, or a repository with no `origin`). Then the
commit that its land recorded must itself be in the main branch, and so must the local branch when it still exists.

The last yes of GitHub stays in FILE and counts only while GitHub gives no answer. No answer at all leaves a plan visible.
"""
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from collect_live_probes import _exclusive

FILE = Path.home() / ".gearbox-state" / "fleet" / "merged_plans.json"
TIMEOUT_S, AT_ONCE = 30, 6
FINISHED = {"DONE", "WONTFIX"}
ON_BOX_PARK = "gate-on-box-verification"  # land_gate.ON_BOX_PARK


def run(cwd, *args):
    """What the command printed, or None when it gave no answer."""
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def load(path):
    try:
        found = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def when(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def open_hold(plan):
    """True when someone must still check this plan on the machine."""
    land = plan.get("land") or {}
    held = load(Path(plan["plan_dir"]) / "_verify_state" / "land.json").get("on_box_hold")
    return bool(held) or (land.get("state") == "parked" and land.get("park_kind") == ON_BOX_PARK)


def github(root, branch, base):
    """{"number", "head"} of the pull request that merged all of the branch, False for a no, None for no answer."""
    said = run(root, "gh", "pr", "list", "--state", "merged", "--head", branch, "--base", base, "--json", "number,mergedAt,headRefOid")
    if said is None:
        return None
    try:
        last = max(json.loads(said), key=lambda pr: when(pr["mergedAt"]), default=None)
        if last is None:
            return False
        yes, head = {"number": int(last["number"]), "head": last["headRefOid"]}, last["headRefOid"]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    remote = run(root, "git", "ls-remote", "--heads", "origin", "refs/heads/" + branch)
    if remote is None:
        return None
    return False if remote and remote.split()[0] != head else yes


def look(plan, root, known):
    """(key, the answer of GitHub now, the number of the pull request or None) for one plan."""
    made = load(Path(plan["plan_dir"]) / "_plan_worktree.json")
    branch = str(made.get("branch") or "plan/" + plan["plan"])
    base = str(made.get("default_branch") or "main").removeprefix("origin/")
    key = "|".join([plan["plan_dir"], branch, base])
    now = github(root, branch, base)
    said = known.get(key) if now is None else now
    if not isinstance(said, dict) or not isinstance(said.get("number"), int) or not said.get("head") or not isinstance(said["head"], str):
        return key, now, None
    tip = run(root, "git", "for-each-ref", "--format=%(objectname)", "refs/heads/" + branch)              # empty: the branch is gone
    inside = tip in ("", said["head"]) or bool(tip) and run(root, "git", "merge-base", "--is-ancestor", tip, said["head"]) is not None
    return key, now, said["number"] if inside else None


def on_main(plan, root):
    """True when the commit that the plan's land recorded, and all of its local branch, are in the main branch."""
    common = run(root, "git", "rev-parse", "--path-format=absolute", "--git-common-dir")
    land = load(Path(common) / "plan-state" / plan["plan"] / "land.json") if common else {}
    head, branch = land.get("plan_head"), str(land.get("branch") or "plan/" + plan["plan"])
    remotes = run(root, "git", "remote")
    if not isinstance(head, str) or not head or remotes is None:
        return False
    place = "refs/remotes/origin/" if "origin" in remotes.split() else "refs/heads/"           # with a remote, a local main proves nothing
    main = next((place + name for name in ("main", "master") if run(root, "git", "rev-parse", "--verify", "-q", place + name)), None)
    tip = run(root, "git", "for-each-ref", "--format=%(objectname)", "refs/heads/" + branch)      # empty: the branch is gone
    return bool(main) and tip is not None and all(
        run(root, "git", "merge-base", "--is-ancestor", commit, main) is not None for commit in (head, tip) if commit)


def candidate(plan):
    states = plan.get("sessions_by_status") or {}
    return any(states.values()) and all(k in FINISHED for k, ids in states.items() if ids) and not open_hold(plan)


def keep(file, found):
    """Store the answers of now beside those that another run stored meanwhile. With no answer at all the file stays as it is."""
    if all(now is None for _, now, _ in found):
        return
    fresh = {key: now for key, now, _ in found if now is not None}
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        with _exclusive(file, file.parent):
            every = {k: v for k, v in {**load(file), **fresh}.items() if v and Path(k.split("|")[0]).is_dir()}
            part = file.with_name("%s.%d.tmp" % (file.name, os.getpid()))
            part.write_text(json.dumps(every, indent=1), encoding="utf-8")
            os.replace(part, file)
    except OSError:
        pass                                      # only the memory for an hour with no GitHub is lost


def apply(out, file=None):
    """Mark each finished and merged plan in the collected part `out`; its alerts and its question about the merge leave."""
    file = Path(file or FILE)
    paths, known = {r["name"]: r["path"] for r in out["repos"]}, load(file)
    asked = [p for p in out["plans"] if p["lifecycle"] in ("active", "stale-lock") and candidate(p)]
    with ThreadPoolExecutor(AT_ONCE) as pool:
        found = list(pool.map(lambda p: look(p, paths[p["repo"]], known), asked))
    for plan, (_, _, number) in zip(asked, found):
        plan["merged_pull_request"] = number
    merged = [p for p in asked if p["merged_pull_request"] or on_main(p, paths[p["repo"]])]
    gone = {(p["repo"], p["plan"]) for p in merged}
    for plan in merged:                                      # the pages and the counts read these, not the number
        plan.update(lifecycle="done", stale=False, next_action=None)
    for repo in out["repos"]:
        own = [p for p in out["plans"] if p["repo"] == repo["name"]]
        repo.update(active_count=sum(p["lifecycle"] in ("active", "stale-lock") for p in own), stale_count=sum(bool(p.get("stale")) for p in own))
    out["alerts"] = [a for a in out["alerts"] if (a.get("repo"), a.get("plan")) not in gone]
    out["decisions"] = [d for d in out["decisions"] if d["kind"] != "land_ack" or (d["repo"], d["plan"]) not in gone]
    keep(file, found)
