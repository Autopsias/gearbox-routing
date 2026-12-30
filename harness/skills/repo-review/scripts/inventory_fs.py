"""inventory_fs.py — O_NOFOLLOW root-contained filesystem helpers for inventory_checks.py.

Stdlib Python 3 only. Never follows symlinks when checking containment or reading
repository files, so escaping file or directory symlinks cannot leak host data into
repo_inventory.py or review_packet.py.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
_DIR_NOFOLLOW_FLAGS = _DIR_FLAGS | getattr(os, "O_NOFOLLOW", 0)
_FILE_NOFOLLOW_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def walk_contained_parts(path: Path, root: Path) -> tuple[Path, tuple[str, ...]] | None:
    try:
        real_root = root.resolve()
        rel = path.relative_to(root)
    except (OSError, ValueError):
        try:
            real_root = root.resolve()
            rel = path.relative_to(real_root)
        except (OSError, ValueError):
            return None
    parts = rel.parts
    if not parts or any(seg in {"", ".", ".."} for seg in parts):
        return None
    return real_root, parts


def open_contained_parent_fd(real_root: Path, parent_parts: tuple[str, ...]) -> int:
    try:
        cur_fd = os.open(str(real_root), _DIR_FLAGS)
    except OSError:
        return -1
    for seg in parent_parts:
        try:
            lst = os.lstat(seg, dir_fd=cur_fd)
            if stat.S_ISLNK(lst.st_mode) or not stat.S_ISDIR(lst.st_mode):
                os.close(cur_fd)
                return -1
            nxt_fd = os.open(seg, _DIR_NOFOLLOW_FLAGS, dir_fd=cur_fd)
        except OSError:
            os.close(cur_fd)
            return -1
        os.close(cur_fd)
        fst = os.fstat(nxt_fd)
        if not stat.S_ISDIR(fst.st_mode) or (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
            os.close(nxt_fd)
            return -1
        cur_fd = nxt_fd
    return cur_fd


def is_safe_regular_file(path: Path, root: Path) -> bool:
    """Return True iff path stays strictly inside root with zero symlink segments and is a regular file."""
    walk = walk_contained_parts(path, root)
    if walk is None:
        return False
    real_root, parts = walk
    parent_fd = open_contained_parent_fd(real_root, parts[:-1])
    if parent_fd < 0:
        return False
    try:
        lst = os.lstat(parts[-1], dir_fd=parent_fd)
        return not stat.S_ISLNK(lst.st_mode) and stat.S_ISREG(lst.st_mode)
    except OSError:
        return False
    finally:
        os.close(parent_fd)


def is_safe_dir(path: Path, root: Path) -> bool:
    """Return True iff path stays strictly inside root with zero symlink segments and is a directory."""
    walk = walk_contained_parts(path, root)
    if walk is None:
        return False
    real_root, parts = walk
    dir_fd = open_contained_parent_fd(real_root, parts)
    if dir_fd < 0:
        return False
    os.close(dir_fd)
    return True


def _open_leaf_fd(path: Path, root: Path | None) -> tuple[int, int, os.stat_result | None]:
    if root is not None:
        walk = walk_contained_parts(path, root)
        if walk is None:
            return -1, -1, None
        real_root, parts = walk
        parent_fd = open_contained_parent_fd(real_root, parts[:-1])
        if parent_fd < 0:
            return -1, -1, None
        try:
            lst = os.lstat(parts[-1], dir_fd=parent_fd)
            if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
                os.close(parent_fd)
                return -1, -1, None
            leaf_fd = os.open(parts[-1], _FILE_NOFOLLOW_FLAGS, dir_fd=parent_fd)
            return parent_fd, leaf_fd, lst
        except OSError:
            os.close(parent_fd)
            return -1, -1, None
    try:
        lst = os.lstat(path)
        if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
            return -1, -1, None
        return -1, os.open(str(path), _FILE_NOFOLLOW_FLAGS), lst
    except OSError:
        return -1, -1, None


def read_file_bytes(path: Path, root: Path | None = None, *, max_bytes: int | None = 512_000) -> bytes | None:
    """Read a regular file without following symlinks; enforce root containment when root is supplied."""
    parent_fd, leaf_fd, lst = _open_leaf_fd(path, root)
    if leaf_fd < 0 or lst is None:
        return None
    try:
        fst = os.fstat(leaf_fd)
        if not stat.S_ISREG(fst.st_mode) or (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
            return None
        with os.fdopen(leaf_fd, "rb") as handle:
            leaf_fd = -1
            return handle.read(max_bytes) if max_bytes is not None else handle.read()
    except OSError:
        return None
    finally:
        if leaf_fd >= 0:
            os.close(leaf_fd)
        if parent_fd >= 0:
            os.close(parent_fd)
