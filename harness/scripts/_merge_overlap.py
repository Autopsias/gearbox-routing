"""Refuse a merge when the base branch changed a file of the pull request after its CI run started.

CI tests the head merged with the base of that moment, so a later base change to the same file is untested
(2026-12-13: PR #626 and #627 each passed; together `scripts/skill_evals.py` broke the 500-line limit on main).
"""
import base64
import json
import subprocess
import sys

# record files that no test reads and that harvest commits change often
SKIP = ("_plans/", "_plans_index.md", "MISROUTES.md", "evals/routing/outcomes")
LIMIT_FILES = (".file-size-exceptions", ".function-length-exceptions")



def local_ahead(sha):
    """[reason] when the current folder holds commits on top of `sha`, the pull request head: the merge would leave them behind.
    (2026-12-28: a merge that started while the push still ran took the older commit with its green checks, example-project PR 1170;
    PR 869, 909 and 942 left commits behind in the same week.) A folder that does not know `sha` gives []."""
    try:
        def git(*a):
            return subprocess.run(["git", "--no-optional-locks", *a], capture_output=True, text=True, timeout=15)  # timeout: local_ahead handles it
        if git("merge-base", "--is-ancestor", sha, "HEAD").returncode:
            return []
        n = git("rev-list", "--count", "--first-parent", f"{sha}..HEAD").stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        print(f"merge-when-green: could not compare this folder with the pull request (non-fatal): {e}", file=sys.stderr)
        return []
    if n in ("", "0"):
        return []
    return [f"this folder has {n} newer commit(s) that are not in the pull request; push them and wait for the end of the push. "
            f"To merge the older version on purpose, give --expect-head {sha}"]


def _limits(gh, repo, path, ref):
    text = base64.b64decode(gh("api", f"repos/{repo}/contents/{path}?ref={ref}", "--jq", ".content"))
    rows = json.loads(text)["exceptions"]
    rows = rows.values() if isinstance(rows, dict) else rows
    return {(r["file"], r.get("name")): r.get("loc", r.get("lines")) for r in rows}


def _relimited(gh, repo, pr, base, path):
    """The files whose size limit in `path` the pull request changes. Such a change clashes with a base change to that file
    (2026-12-27: PR #906 lowered the limit of verify.py, which PR #900 had just grown; neither diff showed the other)."""
    head = f"refs/pull/{pr}/head"
    fork = gh("api", f"repos/{repo}/compare/{base}...{head}", "--jq", ".merge_base_commit.sha").strip()
    old, new = _limits(gh, repo, path, fork), _limits(gh, repo, path, head)
    return {k[0] for k in old.keys() | new.keys() if old.get(k) != new.get(k)}


def overlap_refusals(gh, repo, pr, base, runs):
    """[reason] when a base commit newer than the oldest deciding run touches a file of the pull request.
    The reason starts with 'base commit moved', which the land PR Lane answers with a restart."""
    latest = {r["path"]: r for r in sorted(runs, key=lambda r: r.get("id") or 0) if r.get("event") == "pull_request"}
    since = min((r["created_at"] for r in latest.values() if r.get("created_at")), default=None)
    if not since:
        return []  # no pull_request run to date from: a repo without workflows
    shas = gh("api", "--paginate", f"repos/{repo}/commits?sha={base}&since={since}&per_page=100", "--jq", ".[].sha").split()
    if not shas:
        return []
    mine = set(gh("api", "--paginate", f"repos/{repo}/pulls/{pr}/files?per_page=100", "--jq", ".[].filename").split("\n"))
    mine = {f for f in mine if f and not f.startswith(SKIP)}
    for path in mine.intersection(LIMIT_FILES):
        mine |= _relimited(gh, repo, pr, base, path)
    hit = set()
    for sha in shas:
        hit |= mine & set(gh("api", "--paginate", f"repos/{repo}/commits/{sha}?per_page=100", "--jq", ".files[].filename").split("\n"))
    if not hit:
        return []
    return [f"base commit moved: {base} changed {', '.join(sorted(hit)[:5])} after CI ran; merge {base} into the branch and push"]
