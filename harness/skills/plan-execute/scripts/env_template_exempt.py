#!/usr/bin/env python3
"""Git-tracked .env template exemption for egress.py's filename rule.

Tracked non-symlink template files (`.env.example`, `.env.template`,
`.env.sample`, `.env.*.example`, etc.) are exempt from the `.env*` filename
block so clean git worktrees do not need per-worktree opt-ins; they remain
subject to the `gitleaks dir` content scan. Untracked templates, symlinks,
non-template `.env*` files, and non-git trees fail closed.
"""
import os
import shutil
import subprocess

_ENV_TEMPLATE_SUFFIXES = (".example", ".template", ".sample")
_GIT_TIMEOUT_S = 60


def is_env_template_name(name):
    low = name.lower()
    return low.startswith(".env.") and low.endswith(_ENV_TEMPLATE_SUFFIXES)


def _git_tracked(real_root):
    git = shutil.which("git")
    if git is None:
        return None
    try:
        proc = subprocess.run([git, "-C", str(real_root), "ls-files", "-z"],
                              capture_output=True, text=True, timeout=_GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return {p for p in proc.stdout.split("\0") if p}


def is_exempt_env_template(entry, real_root, tracked_cache):
    """Return True iff `entry` is a git-tracked, non-symlink `.env` template."""
    if not is_env_template_name(entry.name):
        return False
    try:
        if entry.is_symlink():
            return False
    except OSError:
        return False
    if "tracked" not in tracked_cache:
        tracked_cache["tracked"] = _git_tracked(real_root)
    tracked = tracked_cache["tracked"]
    if tracked is None:
        return False
    rel = os.path.relpath(entry.path, real_root).replace(os.sep, "/")
    return rel in tracked


def owner_for_subdir(path, is_link, owner_root, owner_cache):
    """Return `(owner_root, tracked_cache)` for a child directory, switching to
    the child itself when it is a non-symlink nested git worktree or submodule."""
    if not is_link:
        try:
            if os.path.exists(os.path.join(path, ".git")):
                return path, {}
        except OSError:
            pass
    return owner_root, owner_cache
