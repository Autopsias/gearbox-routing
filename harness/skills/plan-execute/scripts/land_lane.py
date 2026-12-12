#!/usr/bin/env python3
"""land_lane.py — pick how a plan lands: PR Lane, Local Lane, no git land, or a park.

The rule is stated once, in plan-isolation-contract.md §19.1 (Two-Lane PR Land, R8).
This module only applies it, in this order:

1. Not a git checkout                                   -> `non-git` (skip git land).
2. git itself failed in a way that is not "not a repo"  -> `park` (`git-error`).
3. Any `.github/workflows/*.yml|*.yaml`, or a folder on the way, cannot be read on disk
   or from HEAD                                         -> `park` (`unreadable-workflow`).
   Fail closed: an unread file could hold the workflow that matches, so no lane is
   picked, and the Local Lane is never a silent fallback for it.
   The workflows judged are the ones in HEAD, the commit that is pushed, never the
   folder on disk. When the two can differ (`git status` shows a change under the
   folder, a file is on one side only or differs, or git hides one with skip-worktree
   or assume-unchanged)                                 -> `park` (`workflow-not-committed`).
4. Remote: the writable remotes are those with no `DISABLED://` push URL. Use
   `origin` if it is writable, else the sole writable one. None and no remote at all
   -> `local` (`no-remote`); none but some remote -> `local` (`push-disabled`);
   several and no writable `origin` -> `park` (`remote-ambiguous`); a chosen remote
   that is not one GitHub repo -> `park` (`remote-unrecognised`) when PR workflows
   exist (it may be GitHub under an SSH alias), else `local` (`not-github`).
5. No workflow whose `on:` names `pull_request` -> `local` (`no-pr-workflow`).
6. A PR workflow's trigger is not a plain shape the strict reader knows
                                                 -> `park` (`unsupported-filter`).
   A branch filter and no known target branch    -> `park` (`target-branch-unknown`).
   A path filter and more than 3000 changed files (GitHub matches only the first 3000;
   counted before plan records are left out)     -> `park` (`diff-too-large`).
7. None of them runs for the changed files       -> `local` (`no-matching-pr-workflow`).
8. The merge helper would expect a different set of workflows than GitHub runs for
   this diff                                     -> `park` (`helper-disagrees`).
9. Otherwise                                     -> `pr` (`pr-workflow-matched`).
10. `classify_range` (the CLI and the land) then asks GitHub: a matched workflow that is
    switched off -> `park` (`workflow-disabled`); no answer -> `park` (`workflow-state-unknown`).
For step 8, a renamed file counts both with and without its old path.

Trigger reading (`land_trigger.py`) is strict and separate: `read_trigger` accepts only plain shapes
(a scalar or a list of plain words for `on:`, or a block mapping whose `pull_request:`
holds plain block lists of `paths`, `paths-ignore`, `branches`, `branches-ignore`,
`types`) and raises `Unsupported` on anything else, which parks. The merge helper
`scripts/merge_when_green.py` is used unchanged: its `is_expected` reads triggers more
loosely, so step 8 checks, for this exact diff, that it expects exactly the workflows
GitHub runs. Any doubt parks; nothing ever falls back to the PR Lane.
Changed files exclude `_plans/<slug>/` for the lane choice; when that leaves nothing,
the full list is used. Step 8 uses the full list, as the helper and GitHub see it.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import safe_json as sj
from land_trigger import _MWG, Unsupported, read_trigger, trigger_verdict

LANE_PR, LANE_LOCAL, LANE_SKIP, LANE_PARK = "pr", "local", "non-git", "park"
LANES = (LANE_PR, LANE_LOCAL, LANE_SKIP, LANE_PARK)
DISABLED_PREFIX = "DISABLED://"
WORKFLOW_DIR = ".github/workflows"
_WORKFLOW_RX = re.compile(r"\.ya?ml$")
_GITHUB_RX = re.compile(
    r"^(?:https?://(?:[^@/\s]+@)?(?:www\.)?github\.com/"
    r"|(?:ssh://)?git@(?:ssh\.)?github\.com(?::443)?[:/])"
    r"([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
_NOT_A_REPO = "not a git repository"
GIT_TIMEOUT_S = 30
GH_TIMEOUT_S = 60
GITHUB_DIFF_FILE_LIMIT = 3000  # GitHub reads path filters against the first 3000 files only


is_expected = _MWG.is_expected  # the helper, unchanged; land_lane never edits or widens it


def helper_changed(changed):
    """The changed list as the merge helper sees it: it splits the PR files listing on whitespace."""
    return "\n".join(changed).split()


class LaneError(Exception):
    """git failed in a way the classifier must not read as an answer."""


def run_git(args, cwd):
    """(exit code, stdout, stderr). A missing git binary or a timeout reads as exit 128."""
    try:
        p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                           timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        return 128, "", str(exc)
    return p.returncode, p.stdout, p.stderr


def github_repo(url):
    """`owner/name` for a GitHub remote URL, else None."""
    m = _GITHUB_RX.match((url or "").strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


def _remotes(toplevel, git):
    """{remote name: [push URLs]}; raises LaneError when git cannot list them."""
    rc, out, err = git(["remote"], toplevel)
    if rc:
        raise LaneError(f"git remote: {err.strip() or rc}")
    remotes = {}
    for name in out.split():
        rc, urls, err = git(["remote", "get-url", "--push", "--all", name], toplevel)
        if rc:
            raise LaneError(f"git remote get-url --push {name}: {err.strip() or rc}")
        remotes[name] = urls.splitlines()
    return remotes


def is_push_disabled(urls):
    """True when ANY push URL is `DISABLED://`: a push would fail part-way, so no PR is tried.
    An empty URL list (git never returns one for a listed remote) also counts as disabled."""
    return not urls or any(u.startswith(DISABLED_PREFIX) for u in urls)


def pick_remote(remotes):
    """(remote name or None, reason or None). The reason is set only when there is no usable remote."""
    if not remotes:
        return None, "no-remote"
    writable = [n for n, urls in remotes.items() if not is_push_disabled(urls)]
    if "origin" in writable:
        return "origin", None
    if len(writable) == 1:
        return writable[0], None
    return None, ("push-disabled" if not writable else "remote-ambiguous")


def read_workflows(toplevel):
    """({relative path: text}, [unreadable relative paths]) for the top-level workflow files.
    A folder on the way that exists but cannot be looked at is itself unreadable: only
    FileNotFoundError means "no workflows" (Path.exists() reads a PermissionError as absent)."""
    wdir = Path(toplevel) / WORKFLOW_DIR
    for folder in (wdir.parent, wdir):
        try:
            folder.lstat()
        except FileNotFoundError:
            return {}, []
        except OSError:
            return {}, [str(folder.relative_to(toplevel))]
        try:
            folder.stat()  # a dangling or looping symlink is there but unreadable, never "no workflows"
        except OSError:
            return {}, [str(folder.relative_to(toplevel))]
    try:
        names = sorted(p.name for p in wdir.iterdir())
    except OSError:
        return {}, [WORKFLOW_DIR]
    texts, unreadable = {}, []
    for name in names:
        if not _WORKFLOW_RX.search(name):
            continue
        rel = f"{WORKFLOW_DIR}/{name}"
        try:
            texts[rel] = (wdir / name).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            unreadable.append(rel)
    return texts, unreadable


def committed_workflows(toplevel, disk, git):
    """({relative path: text}, [unreadable], [drifted]) for the top-level workflow files in
    HEAD, the commit that is pushed. `disk` is read_workflows' {path: text}. A drifted path
    is one where the folder on disk and HEAD can differ: any `git status` entry under the
    folder, a file on one side only or with other text, or an index entry git hides from
    `git status` (skip-worktree, assume-unchanged, unmerged). Raises LaneError when git
    cannot list HEAD or the status."""
    rc, out, err = git(["status", "--porcelain", "-z", "--untracked-files=all", "--", WORKFLOW_DIR], toplevel)
    if rc:
        raise LaneError(f"git status {WORKFLOW_DIR}: {err.strip() or rc}")
    drifted = {e[3:] for e in out.split("\0") if len(e) > 3}
    rc, out, err = git(["ls-files", "-v", "-z", "--", WORKFLOW_DIR], toplevel)
    if rc:
        raise LaneError(f"git ls-files {WORKFLOW_DIR}: {err.strip() or rc}")
    drifted |= {e[2:] for e in out.split("\0") if e and not e.startswith("H ")}
    rc, out, err = git(["ls-tree", "-z", "HEAD", "--", f"{WORKFLOW_DIR}/"], toplevel)
    if rc:
        raise LaneError(f"git ls-tree HEAD {WORKFLOW_DIR}: {err.strip() or rc}")
    texts, unreadable = {}, []
    for entry in out.split("\0"):
        meta, _, rel = entry.partition("\t")
        name = rel[len(WORKFLOW_DIR) + 1:]
        if not rel.startswith(WORKFLOW_DIR + "/") or "/" in name or not _WORKFLOW_RX.search(name):
            continue
        mode, kind = (meta.split() + ["", ""])[:2]
        rc, text, _ = git(["show", f"HEAD:{rel}"], toplevel) if kind == "blob" else (1, "", "")
        if rc or mode not in ("100644", "100755"):
            unreadable.append(rel)
            continue
        texts[rel] = text
    drifted |= set(disk) ^ (set(texts) | set(unreadable))
    # git's text output reads newlines universally; read the disk copy the same way to compare
    drifted |= {p for p, t in texts.items() if p in disk and disk[p].replace("\r\n", "\n").replace("\r", "\n") != t}
    return texts, unreadable, sorted(drifted)


def considered_changes(changed, slug=None):
    """The changed files the lane is judged on: minus `_plans/<slug>/`, unless that leaves none."""
    changed = [f for f in (changed or []) if isinstance(f, str) and f]
    if not slug:
        return changed
    prefix = f"_plans/{slug}/"
    rest = [f for f in changed if not f.startswith(prefix)]
    return rest or changed


def names_pull_request(text):
    """True when the workflow has a pull_request trigger; a trigger the strict reader cannot
    read counts, so classify parks on it instead of skipping it."""
    try:
        return read_trigger(text) is not None
    except Unsupported:
        return True


def _result(lane, reason, **kw):
    out = {"lane": lane, "reason": reason, "toplevel": None, "remote": None, "github_repo": None,
           "push_disabled_remotes": [], "workflows": [], "pr_workflows": [], "matched_workflows": [],
           "unreadable_workflows": [], "workflow_drift": [], "unreadable_filters": [],
           "helper_disagrees": [],
           "target_branch": None, "changed": []}
    out.update(kw)
    return out


def _toplevel(root, git):
    """The checkout's top level, None for a non-git folder; LaneError for any other git failure."""
    if not Path(root).is_dir():
        raise LaneError(f"not a directory: {root}")
    rc, out, err = git(["rev-parse", "--show-toplevel"], root)
    if rc == 0 and out.strip():
        return out.strip()
    if _NOT_A_REPO in err:
        return None
    raise LaneError(f"git rev-parse: {err.strip() or rc}")


def _judge_triggers(texts, pr_wfs, used, changed, new_only, target):
    """({path: (verdict on `used`, on `changed`, on `new_only`)}, [unsupported paths], {park reasons})."""
    verdicts, unsupported, why = {}, [], set()
    for p in pr_wfs:
        try:
            filters = read_trigger(texts[p]) or {}
            if ("paths" in filters or "paths-ignore" in filters) and len(changed) > GITHUB_DIFF_FILE_LIMIT:
                raise Unsupported("diff-too-large")
            verdicts[p] = tuple(trigger_verdict(filters, files, target) for files in (used, changed, new_only))
        except Unsupported as exc:
            unsupported.append(p)
            why.add(str(exc) if str(exc) in ("target-branch-unknown", "diff-too-large") else "unsupported-filter")
    return verdicts, unsupported, why


def classify(root, changed, slug=None, *, target=None, renamed_from=(), git=run_git, remotes=None):
    """The lane for landing the checkout at `root` with these changed files, for a pull request
    into branch `target` (None: unknown) (see module doc). `renamed_from`: the old paths of
    renamed files, which the merge helper's listing of the pull request leaves out. `remotes`:
    `_remotes` as the caller already read it (None: read it here)."""
    try:
        top = _toplevel(root, git)
        if top is None:
            return _result(LANE_SKIP, "non-git")
        texts, unreadable = read_workflows(top)
        drift = []
        if not unreadable:
            texts, unreadable, drift = committed_workflows(top, texts, git)
        remotes = _remotes(top, git) if remotes is None else remotes
    except LaneError as exc:
        return _result(LANE_PARK, "git-error", error=str(exc))
    changed = considered_changes(changed)
    used = considered_changes(changed, slug)
    pr_wfs = [p for p, t in texts.items() if names_pull_request(t)]
    base = {"toplevel": top, "workflows": sorted(texts), "pr_workflows": pr_wfs,
            "unreadable_workflows": unreadable, "workflow_drift": drift, "changed": used,
            "target_branch": target,
            "push_disabled_remotes": sorted(n for n, u in remotes.items() if is_push_disabled(u))}
    if unreadable:
        return _result(LANE_PARK, "unreadable-workflow", **base)
    if drift:
        return _result(LANE_PARK, "workflow-not-committed", **base)
    name, why = pick_remote(remotes)
    if name is None:
        return _result(LANE_PARK if why == "remote-ambiguous" else LANE_LOCAL, why, **base)
    repos = {github_repo(u) for u in remotes[name]}
    repo = repos.pop() if len(repos) == 1 else None
    base.update(remote=name, github_repo=repo)
    if repo is None:
        return _result(LANE_PARK if pr_wfs else LANE_LOCAL,
                       "remote-unrecognised" if pr_wfs else "not-github", **base)
    if not pr_wfs:
        return _result(LANE_LOCAL, "no-pr-workflow", **base)
    new_only = [f for f in changed if f not in set(renamed_from)]
    verdicts, unsupported, why = _judge_triggers(texts, pr_wfs, used, changed, new_only, target)
    base["unreadable_filters"] = unsupported
    if unsupported:
        reason = why.pop() if len(why) == 1 else "unsupported-filter"
        return _result(LANE_PARK, reason, **base)
    matched = [p for p, (v, *_) in verdicts.items() if v == "runs"]
    base["matched_workflows"] = matched
    # the helper waits for what the whole pull request matches, plan record included
    base["waited_workflows"] = [p for p, v in verdicts.items() if "runs" in v]
    if not matched:
        return _result(LANE_LOCAL, "no-matching-pr-workflow", **base)
    # The PR Lane hands the wait to merge_when_green, which reads triggers its own (looser)
    # way. Every workflow it would expect must be one GitHub runs, and the reverse, for
    # this exact diff; else the helper would wait to its timeout or merge early: park.
    # It reads only a renamed file's new path; whether GitHub also matches the old one is
    # not assumed, so both views must give one answer.
    views = (helper_changed(changed), helper_changed(new_only))
    differ = [p for p, t in texts.items()
              if len({is_expected(t, v) for v in views}
                     | {v == "runs" for v in verdicts.get(p, ("", "skips"))[1:]}) > 1]
    if differ:
        return _result(LANE_PARK, "helper-disagrees", helper_disagrees=differ, **base)
    return _result(LANE_PR, "pr-workflow-matched", **base)


def changed_files(root, base_ref, *, git=run_git):
    """Files the plan changed against `base_ref` (`base...HEAD`, the pull request's diff).
    `--no-renames` lists both sides of a rename: more paths can only match more workflows."""
    # --no-relative: diff.relative=true would cut and shorten the paths when run below the top
    rc, out, err = git(["diff", "--no-relative", "--no-renames", "--name-only", "-z", f"{base_ref}...HEAD"], root)
    if rc:
        raise LaneError(f"git diff {base_ref}...HEAD: {err.strip() or rc}")
    return [f for f in out.split("\0") if f]


def renamed_from(root, base_ref, *, git=run_git):
    """Old paths of the files `base...HEAD` renames. A low similarity bar finds more renames,
    which only adds caution."""
    rc, out, err = git(["diff", "--no-relative", "--find-renames=30%", "-l0", "--name-status", "-z",
                        f"{base_ref}...HEAD"], root)
    if rc:
        raise LaneError(f"git diff --name-status {base_ref}...HEAD: {err.strip() or rc}")
    fields, old = iter(out.split("\0")), []
    for status in fields:
        if not status:
            continue
        path = next(fields, "")
        if status.startswith("R"):
            old.append(path)
            next(fields, "")
    return old


def require_active_workflows(result):
    """A PR Lane pick parks unless GitHub says every workflow the full diff
    matches (plan record included) is switched on: a disabled workflow is never triggered, so
    the helper would wait for it to its timeout. A workflow GitHub does not list yet (new in
    this pull request) is fine."""
    if result["lane"] != LANE_PR:
        return result
    argv = ["gh", "api", "--paginate", f"repos/{result['github_repo']}/actions/workflows?per_page=100",
            "--jq", ".workflows[]|{path,state}"]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=GH_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        return {**result, "lane": LANE_PARK, "reason": "workflow-state-unknown", "error": str(exc)}
    rows, skipped = sj.load_rows(p.stdout)
    if p.returncode or skipped:
        return {**result, "lane": LANE_PARK, "reason": "workflow-state-unknown",
                "error": p.stderr.strip() or f"unreadable answer (exit {p.returncode})"}
    off = [r["path"] for r in rows
           if sj.get_str(r, "path") in result["waited_workflows"] and sj.get_str(r, "state") != "active"]
    if off:
        return {**result, "lane": LANE_PARK, "reason": "workflow-disabled", "disabled_workflows": off}
    return result


def classify_range(root, base_ref, slug=None, *, target=None, git=run_git, remotes=None):
    """`classify` for what `base_ref...HEAD` changes in the checkout at `root`, plus the check
    that GitHub has the matched workflows switched on. The one entry the CLI and the land use."""
    try:
        top = _toplevel(root, git)
        changed = changed_files(top, base_ref, git=git) if top else []
        old = renamed_from(top, base_ref, git=git) if top else []
        target = target or (target_branch(top, base_ref, git=git) if top else None)
    except LaneError as exc:
        return _result(LANE_PARK, "git-error", error=str(exc))
    return require_active_workflows(
        classify(root, changed, slug, target=target, renamed_from=old, git=git, remotes=remotes))


def target_branch(root, base_ref, *, git=run_git):
    """The branch a pull request into `base_ref` targets: `origin/main` -> `main` when `origin` is
    a remote, a local branch name as it is, else None (a sha or a tag names no branch)."""
    rc, out, _ = git(["remote"], root)
    head, sep, rest = base_ref.partition("/")
    if rc == 0 and sep and rest and head in out.split():
        return rest
    rc, _, _ = git(["show-ref", "--verify", "--quiet", f"refs/heads/{base_ref}"], root)
    return base_ref if rc == 0 else None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Print the land lane for a checkout as JSON.")
    ap.add_argument("root")
    ap.add_argument("--base", required=True, help="the ref the plan branched from, e.g. origin/main")
    ap.add_argument("--slug", default=None, help="plan slug; _plans/<slug>/ is left out of the match")
    ap.add_argument("--target", default=None, help="the pull request's base branch (default: read from --base)")
    a = ap.parse_args(argv)
    result = classify_range(a.root, a.base, a.slug, target=a.target)
    print(json.dumps(result))
    return 2 if result["reason"] == "git-error" else 0

if __name__ == "__main__":
    sys.exit(main())
