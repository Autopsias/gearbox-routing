"""The plan's own `_plans_index.md` row, committed onto the plan branch before the land candidate
is reviewed. `plan_record` stages only `_plans/<slug>/` (it refuses any other staged path), so the
row gets a second commit of its own. Without it the row sits uncommitted in the main checkout
after the merge (`build_plan.py --register-in` writes it there) and the owner is asked what to do."""
from pathlib import Path

import finish_record as fr
import safe_json
import worktree as wt
from worktree import git

INDEX = fr.INDEX


def commit_index_row(tree, root, slug):
    """Commit `slug`'s row from `root`'s `_plans_index.md` onto `tree`'s branch, touching no other
    line of the file. `{"status": ...}`; raises `WorktreeError` when git refuses."""
    mark = fr.marker(slug)
    local = (Path(root) / INDEX)
    ours = [ln for ln in (local.read_text() if local.is_file() and not local.is_symlink() else "").splitlines(keepends=True)
            if mark in ln]
    before = fr.read_inside(tree, INDEX)
    before = None if before is None else before.decode("utf-8")
    after = fr.apply_index(before, ours, mark)
    if not ours or after == before:
        return {"status": "none-to-commit"}
    if staged := git(["diff", "--cached", "--name-only"], tree)[1]:
        raise wt.WorktreeError(f"index row not committed: {staged.splitlines()[:5]} already staged in {tree}")
    safe_json.resolve_inside(tree, INDEX).write_text(after)  # single-writer: the plan's own worktree
    for args in (["add", "--", INDEX], ["commit", "-m", f"plan({slug}): index row", "--", INDEX]):
        rc, out, err = git(args, tree)
        if rc != 0:
            raise wt.WorktreeError(f"index row commit failed in {tree}: {(err or out).strip()}")
    return {"status": "committed"}
