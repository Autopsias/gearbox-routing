"""Say where a running plan is in Orca: project > workspace > tab.

Takes the plan folder, or the terminal handle that `orca agent launch` returned (before the first step,
the plan folder does not name its terminal yet). A workspace marked completed goes back to in-progress.
"""
import subprocess
import sys
from pathlib import Path

from open_plan_orca import orca, sj


def handle_of(target):
    if target.startswith("term_"):
        return target
    state = sj.load_dict((Path(target) / "run_state.json").read_text(encoding="utf-8")) or {}
    handle = (state.get("last_batch") or {}).get("orchestrator_terminal")
    if not handle:
        raise RuntimeError("the plan names no terminal yet; pass the handle from `orca agent launch`")
    return handle


def place(handle):
    term = orca("terminal", "show", "--terminal", handle)["terminal"]
    where = "id:" + term["worktreeId"]
    tree = orca("worktree", "show", "--worktree", where)["worktree"]
    project = next(r["displayName"] for r in orca("repo", "list")["repos"] if r["id"] == tree["repoId"])
    if tree.get("workspaceStatus") == "completed":
        orca("worktree", "set", "--worktree", where, "--workspace-status", "in-progress")
    return f"In Orca: {project} > {tree['displayName']} > {term['title']}"


if __name__ == "__main__":
    try:
        print(place(handle_of(sys.argv[1])))
    except (IndexError, OSError, ValueError, KeyError, TypeError, StopIteration, RuntimeError,
            subprocess.SubprocessError) as exc:
        sys.exit(f"Orca could not say where the plan runs: {exc!r}")
