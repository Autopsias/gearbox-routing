"""Finish's temporary checkout: made detached for the record commit, removed after it.
Split from ``finish_record.py`` to keep each file under 500 lines."""

import shutil
import uuid
from pathlib import Path

import worktree as wt
from worktree import git

ADD_TIMEOUT_S = 900   # a full checkout passed git's 300 s default at load 35


def temp_tree(root, slug, sha):
    wt._exclude_worktree_dir(root)
    path = Path(root) / wt.WORKTREE_DIRNAME / f"{slug}__finish-{uuid.uuid4().hex[:8]}"
    try:
        git(["worktree", "add", "--detach", str(path), sha], root, check=True, timeout=ADD_TIMEOUT_S)
    except BaseException:
        # A killed add leaves a partial tree locked "initializing", which prune skips.
        git(["worktree", "unlock", str(path)], root)
        drop_temp(root, path)
        raise
    return path


def drop_temp(root, path):
    # Only ever our own `<slug>__finish-<token>` directory; `rmtree` + `prune`
    # because `worktree remove` would need `--force`, which finish never uses.
    if path.parent.name == wt.WORKTREE_DIRNAME and "__finish-" in path.name:
        shutil.rmtree(path, ignore_errors=True)
    git(["worktree", "prune"], root)
