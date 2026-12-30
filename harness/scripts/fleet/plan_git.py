"""Is a parked plan's work already on the main branch? Two read-only git questions.

A land that parks leaves the operator one real question — "is my work safe?" — and the
plan tool's alert never answers it. 2026-09-18: 7 of 11 red rows were plans whose work
had been on main for weeks.
"""
import json
import subprocess
from pathlib import Path

TIMEOUT_S = 30


def _count(root, *args):
    try:
        r = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,
                           timeout=TIMEOUT_S)
        return int(r.stdout.strip()) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def landed_facts(plan_dir):
    """-> {"commits_not_on_default": int|None, "commits_naming_plan_on_default": int|None}.

    The first is exact but needs the plan branch to still exist. The second is a weaker
    witness for when it does not: session commits carry the plan's slug in their subject.
    None always means "could not tell", never zero.
    """
    out = {"commits_not_on_default": None, "commits_naming_plan_on_default": None}
    try:
        st = json.loads((Path(plan_dir) / "_plan_worktree.json").read_text(encoding="utf-8"))
        root, branch, default = st["repo_root"], st["branch"], st["default_branch"]
    except (OSError, ValueError, KeyError, TypeError):
        return out
    out["commits_not_on_default"] = _count(root, "rev-list", "--count", "%s..%s" % (default, branch))
    out["commits_naming_plan_on_default"] = _count(
        root, "rev-list", "--count", "--fixed-strings", "--grep", Path(plan_dir).name, default)
    return out
