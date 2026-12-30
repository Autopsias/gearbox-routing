"""Which files in a finished worktree are worth keeping. `worktree.teardown_worktree` asks before it removes one."""
import os
from pathlib import Path

# Only what a tool writes again by itself: never build outputs or agent work.
CACHE_DIRS = frozenset((
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
    ".venv", ".hypothesis", ".import_linter_cache", ".mypy_cache_strict",
))
CACHE_SUFFIXES = (".pyc", ".pyo")
CACHE_NAMES = frozenset((".DS_Store",))
# Files a repo's own tests write again, one exact path per value (`git config --add`).
REBUILDABLE_KEY = "planexecute.rebuildable"


def is_cache(path):
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    if any(p in CACHE_DIRS for p in parts):
        return True
    name = parts[-1] if parts else ""
    return name in CACHE_NAMES or name.endswith(CACHE_SUFFIXES)


def _raise(err):
    raise err


def rebuildable(tree, path, listed):
    """An ignored path whose every file is a tool cache or a file the repo lists as rebuildable.

    git reports a whole ignored folder as one line, so one unknown file inside keeps it. So does
    a folder that cannot be read."""
    if is_cache(path):
        return True
    full = Path(tree) / path
    if full.is_symlink() or not full.is_dir():
        return path in listed
    try:
        for base, dirs, files in os.walk(full, onerror=_raise):
            names = files + [d for d in dirs if (Path(base) / d).is_symlink()]
            rels = [(Path(base) / n).relative_to(tree).as_posix() for n in names]
            if any(not is_cache(r) and r not in listed for r in rels):
                return False
    except OSError:
        return False
    return True


def worth_keeping(tree, lines, paths, listed, drop_ignored):
    """The porcelain `lines` (with their `paths`) that must stop a removal."""
    return [ln for ln, p in zip(lines, paths)
            if not (is_cache(p) or ln.startswith("!! ") and (drop_ignored or rebuildable(tree, p, listed)))]
