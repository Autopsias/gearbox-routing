"""Facts about a git worktree or branch: is its work merged, does an open plan own it, is it in use.

Users: worktree_report.py (daily job, /repo-tidy) and plan-execute's plan_teardown.py, so a
plan close-out and the daily clean-up never disagree about "merged". Reads only.
"""
import glob
import json
import os
import subprocess
import sys

from orca_path import never_here, orca_path
from worktree_archive import git

LSOF_TIMEOUT_S = 60
ORCA = orca_path()
IN_USE = "a process has a file open in it"
TAB_OPEN = "an Orca tab is open in it"
NO_TABS = "Orca gave no list of its open tabs"
PR_HEADS = {}  # repo -> last commits of its merged pull requests; asked once per run
NO_ANSWER = set()  # main checkouts for which GitHub gave no list: their squash merges look unmerged
ADDS_NOTHING = {}  # (default branch commit, tip) -> answer; it can never change


def worktrees(repo):
    """[{path, locked}] for every LINKED worktree of `repo` (the main one is skipped)."""
    out, cur = [], None
    for line in git(["worktree", "list", "--porcelain"], repo).splitlines():
        if line.startswith("worktree "):
            cur = {"path": line[9:], "locked": None}
            out.append(cur)
        elif cur is not None and line.startswith("locked"):
            cur["locked"] = line[7:].strip()
    return [w for w in out[1:] if os.path.isdir(w["path"])]


def default_ref(repo):
    """The default remote branch (`origin/main`). With no `origin` remote at all, the local
    trunk (`main`/`master`): such a repo merges by hand, so the trunk is the merge target.
    None when an origin exists but has no default branch, or no trunk exists."""
    for ref in ("origin/HEAD", "origin/main", "origin/master"):
        try:
            return git(["rev-parse", "--abbrev-ref", ref], repo).strip()
        except RuntimeError:
            continue
    if "origin" in git(["remote"], repo).split():
        return None
    for ref in ("main", "master"):
        try:
            git(["rev-parse", "--verify", "-q", f"refs/heads/{ref}"], repo)
            return ref
        except RuntimeError:
            continue
    return None


def default_name(base):
    return (base or "").split("/", 1)[-1]


def pr_heads(repo, base):
    """The last commit of every merged pull request into the default branch. Empty without a
    GitHub remote, or when GitHub does not answer: then only the local checks decide."""
    common = os.path.realpath(os.path.join(repo, git(["rev-parse", "--git-common-dir"], repo).strip()))
    if common not in PR_HEADS:
        PR_HEADS[common] = set()
        remotes = git(["remote", "-v"], repo)
        if base.startswith("origin/") and "github.com" in remotes:
            env = {**os.environ, "PATH": f"/usr/local/bin:{os.environ.get('PATH', '/usr/bin:/bin')}"}
            try:
                r = subprocess.run(["gh", "pr", "list", "--state", "merged", "--base", default_name(base), "--limit",
                                    "5000", "--json", "headRefOid", "--jq", ".[].headRefOid"],
                                   cwd=repo, env=env, capture_output=True, text=True, timeout=120)
                r.check_returncode()
                PR_HEADS[common] = set(r.stdout.split())
            except (OSError, subprocess.SubprocessError):
                NO_ANSWER.add(os.path.dirname(common))
    return PR_HEADS[common]


def merged(path, base, ref="HEAD"):
    """True when the work on `ref` is in the default branch `base`: it is in the history, or in the
    history of a merged pull request (a session branch of a squashed plan), or a merge into `base`
    would change nothing (a squash or rebase by hand). A git error or timeout counts as not merged."""
    if base is None:
        return False
    try:
        main, tip = git(["rev-parse", base, ref], path).split()
        heads = pr_heads(path, base)
        if tip in heads:
            return True
        if (main, tip) not in ADDS_NOTHING:  # --ignore-missing: GitHub also names commits that are not on this Mac
            ADDS_NOTHING[main, tip] = _adds_nothing(path, main, tip) or bool(heads) and not git(
                ["rev-list", "--ignore-missing", "-1", tip, "--not", *heads], path).strip()
        return ADDS_NOTHING[main, tip]
    except (RuntimeError, subprocess.TimeoutExpired):
        return False


def _adds_nothing(path, main, tip):
    try:
        start = git(["merge-base", main, tip], path).strip()
        if start == tip:
            return True
        if len(set(git(["rev-parse", f"{start}^{{tree}}", f"{tip}^{{tree}}"], path).split())) == 1:
            return False  # commits that undo each other: no trace of them is on the default branch
        # `git cherry` said yes to three things that were not merged (review of 2026-12-26): work
        # inside a merge commit, an indentation fix, and reverted work beside an empty commit.
        whole = git(["merge-tree", "--write-tree", main, tip], path).split()[0]  # a conflict raises
        return whole == git(["rev-parse", f"{main}^{{tree}}"], path).strip()
    except RuntimeError:
        return False


def free_branches(repo, base):
    """Local branches that no worktree has checked out or rebases, the default branch left out."""
    out = git(["for-each-ref", "--format=%(refname:short)\t%(worktreepath)", "refs/heads"], repo)
    common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], repo).strip()
    busy = set()  # git calls a branch free while a worktree rebases it
    for name in glob.glob(f"{glob.escape(common)}/rebase-*/head-name") + glob.glob(f"{glob.escape(common)}/worktrees/*/rebase-*/head-name"):
        with open(name, encoding="utf-8") as fh:
            busy.add(fh.read().strip().removeprefix("refs/heads/"))
    return [name for name, _, wt in (ln.partition("\t") for ln in out.splitlines())
            if name and not wt and name != default_name(base) and name not in busy]


def branch_facts(path, base, ref):
    """One line that helps the owner decide about unmerged work: its age, what it still adds, and
    whether a tag or a remote also holds it. "New" is a line that the same file on `base` lacks."""
    facts = git(["log", "-1", "--format=last commit %cs", ref, "--"], path).split("\n")[:1]
    facts.append(git(["rev-list", "--count", f"{base}..{ref}"], path).strip() + " commits")
    added = new = binary = 0
    have = set()
    # Prefixes are set here: the user's Git settings can remove or change them.
    for line in git(["-c", "core.quotePath=false", "diff", "-U0", "--no-renames", "--no-ext-diff", "--no-textconv",
                     "--no-color", "--src-prefix=a/", "--dst-prefix=b/", f"{base}...{ref}"], path).split("\n"):
        if line.startswith("diff --git "):
            have, header = None, True
        elif line.startswith("@@"):
            header = False
        elif header and line.startswith("+++ b/"):
            try:
                have = set(git(["show", f"{base}:{line[6:].rstrip(chr(9))}"], path).split("\n"))
            except RuntimeError:  # the file is not on the default branch
                have = set()
        elif header and line.startswith("Binary files "):
            binary += 1
        elif not header and line.startswith("+") and line[1:].strip():
            added += 1
            new += line[1:] not in (have or ())
    facts.append(f"adds {added} lines, {new} of them new" + (f", and changes {binary} binary files" if binary else ""))
    if subprocess.run(["git", "-C", path, "merge-tree", "--write-tree", base, ref], capture_output=True, timeout=120).returncode:
        facts.append("conflicts with " + base)
    if tag := git(["tag", "--contains", ref], path).split():
        facts.append(f"tag {tag[0]} holds it")
    if not git(["log", "-1", "--format=%h", ref, "--not", "--remotes"], path).strip():
        facts.append("a remote branch holds it")
    return ", ".join(facts)


def release_facts(repo, base):
    """What is not released or not pushed yet, one line each."""
    out = []
    try:
        tag = git(["describe", "--tags", "--abbrev=0", "--match", "v[0-9]*", "--match", "[0-9]*", base], repo).strip()
        n = git(["rev-list", "--count", f"{tag}..{base}"], repo).strip()
        out.append(f"{n} commits on {base} since release tag {tag} ({git(['log', '-1', '--format=%cs', tag], repo).strip()})")
    except RuntimeError:
        out.append(f"no release tag on {base}")
    name = default_name(base)
    if base != name:
        try:
            n = git(["rev-list", "--count", f"{base}..refs/heads/{name}"], repo).strip()
            out += [f"{n} commits on local {name} are not on {base}"] if n != "0" else []
        except RuntimeError:  # no local copy of the default branch
            pass
    dirty = len(git(["status", "--porcelain"], repo).splitlines())
    out += [f"{dirty} uncommitted files in the main checkout"] if dirty else []
    stashes = len(git(["stash", "list"], repo).splitlines())
    out += [f"{stashes} stashes"] if stashes else []
    skills = glob.glob(os.path.join(glob.escape(repo), ".claude", "skills", "*release*", "SKILL.md"))
    return out + [f"release skill of this repo: {os.path.basename(os.path.dirname(s))}" for s in sorted(skills)]


def plan_last_event(repo, plan):
    """Date and name of the last event in the plan's run record, to see if it still runs."""
    for root in [repo] + [w["path"] for w in worktrees(repo)]:
        try:
            with open(os.path.join(root, "_plans", plan, "run.ndjson"), encoding="utf-8") as fh:
                last = json.loads(fh.read().rstrip().rsplit("\n", 1)[-1])
            return f"last event {str(last.get('ts'))[:10]} {last.get('event')}"
        except (OSError, ValueError, AttributeError):
            continue
    return "no run record"


def open_plan(repo, branch):
    """The name of the open plan that owns this `plan/...` branch, or None."""
    plan = branch[5:].split("__")[0] if branch.startswith("plan/") else ""
    return plan if plan and plan_state(repo, plan) == "open" else None


def plan_of(repo, path):
    """The open plan that owns the worktree at `path`: by its branch, or by its folder name when
    no branch is checked out (`<plan>__<wave>__<session>`)."""
    branch = git(["branch", "--show-current"], path).strip()
    return open_plan(repo, branch or f"plan/{os.path.basename(path)}")


def merged_branches(repo, base):
    """Free local branches whose work is in `base` and that no open plan owns."""
    return [n for n in free_branches(repo, base) if not open_plan(repo, n) and merged(repo, base, n)]


def idle_days(repo, branch, now):
    """Days since the branch last moved or was made (its reflog); no reflog counts as old. 0 when
    the branch is gone: another session removed it during the run."""
    # %gd is the date of the reflog entry (`name@{1766700000}`); %ct would be the commit's date.
    try:
        entry = git(["log", "-g", "-1", "--date=unix", "--format=%gd", f"refs/heads/{branch}", "--"], repo).strip()
    except RuntimeError:
        return 0
    return (now - int(entry.rpartition("@{")[2].rstrip("}"))) / 86400 if entry else float("inf")


def finish_recorded(folder):
    """True when the plan's run record says that its work reached the default branch, and no session
    started after that."""
    done = False
    try:
        with open(os.path.join(folder, "run.ndjson"), encoding="utf-8") as fh:
            for line in fh:
                if '"plan_finish"' in line or '"dispatch_started"' in line:
                    e = json.loads(line)
                    done = (e.get("event"), e.get("mode"), e.get("action")) == ("plan_finish", "apply", "finished") \
                        and bool(e.get("landed_sha"))
    except (OSError, ValueError, AttributeError):
        return False
    return done


def _closed_in(d):
    """True when the plan folder `d` says that its plan ended."""
    try:
        with open(os.path.join(d, "LAND_NOTICE.txt"), encoding="utf-8") as fh:
            text = fh.read()
        if text.startswith("LANDED") or "THE LAND SUCCEEDED" in text:
            return True
    except OSError:
        pass
    for name in ("_plan_worktree.json", "run_state.json"):
        try:
            with open(os.path.join(d, name), encoding="utf-8") as fh:
                retired = json.load(fh).get("retired")
        except FileNotFoundError:
            continue
        except (OSError, ValueError, AttributeError):
            print("worktree_facts: skipped an unreadable row", file=sys.stderr)
            continue
        if isinstance(retired, dict) and retired.get("at"):
            return True
    return finish_recorded(d)


def plan_state(repo, plan):
    """"closed" when the plan's own record says it ended, "open" when it does not, None without
    a plan folder. The main checkout's record wins. A plan that ran from another worktree leaves its
    run record there, and main gets only the tracked files: then that worktree's record decides."""
    dirs = [os.path.join(root, "_plans", plan) for root in [repo] + [w["path"] for w in worktrees(repo)]] if plan else []
    dirs = [d for d in dirs if os.path.isdir(d)]
    ran = [d for d in dirs if any(os.path.exists(os.path.join(d, n)) for n in ("run.ndjson", "run_state.json"))]
    if any(_closed_in(d) for d in dirs[:1] + ran[:1]):
        return "closed"
    return "open" if dirs else None


def lock_is_stale(repo, reason):
    """A plan lock is stale only when that plan is closed."""
    return plan_state(repo, reason.split()[0] if reason else "") == "closed"


def open_files(path):
    """True when some process has a file open, or its working folder, under `path`. One list of
    all open files takes 0.4 s; `lsof +D` walked every folder. No answer counts as open."""
    try:
        r = subprocess.run(["lsof", "-nPFn"], capture_output=True, text=True, errors="replace", timeout=LSOF_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return True
    if r.returncode not in (0, 1):  # 1: some process could not be read, which is normal
        return True
    names = [ln[1:] for ln in r.stdout.splitlines() if ln.startswith("n/")]
    # lsof writes a non-ASCII path with escapes, so such a path cannot be compared: it stays. The
    # Mac's disk ignores letter case, so a worktree added as ~/Repo is ~/repo in lsof's list.
    here = path.casefold()
    return (not names or not path.isascii()
            or any(n == here or n.startswith(here + os.sep) for n in map(str.casefold, names)))


def open_tabs():
    """The folders with an open Orca tab, or None when Orca gave no full list (the app is closed).
    None of them on a computer that never had Orca.
    A tab can be open in a folder that no process uses: its session works elsewhere, or it sleeps.
    Orca closes the tab, and stops its session, when the folder goes."""
    found = set()
    if never_here(ORCA):
        return found
    for kind in ("terminal", "agent"):  # terminals only; then chats and sleeping sessions too
        try:
            r = subprocess.run([ORCA, kind, "list", "--json"], capture_output=True, text=True, timeout=60, check=True)
            answer = json.loads(r.stdout)["result"]
            if answer["truncated"]:
                return None
            found.update(row["worktreeId"].partition("::")[2] for row in answer[kind + "s"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            return None
    return found - {""}


def in_use(path):
    """Why nobody may remove `path` now, or None."""
    if open_files(path):
        return IN_USE
    tabs, here = open_tabs(), path.casefold()
    if tabs is None:
        return NO_TABS
    return TAB_OPEN if any(t == here or t.startswith(here + os.sep) for t in map(str.casefold, tabs)) else None
