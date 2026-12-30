#!/usr/bin/env python3
"""review_packet_fs.py — pinned dir_fd I/O, streaming reads, walks, and safe executable lookup.

Stdlib-only. Opens target roots strictly from / with O_DIRECTORY | O_NOFOLLOW and
pins (st_dev, st_ino). All directory traversal, file hashing, streaming denylist
scanning, and isolated check copies run through pinned dir_fds without following
any symlink or retaining unbounded file contents in memory.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import review_io as rio
import review_packet_policy as rpp

STREAM_CHUNK_BYTES = 65_536
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
_DIR_NOFOLLOW_FLAGS = _DIR_FLAGS | getattr(os, "O_NOFOLLOW", 0)
_FILE_NOFOLLOW_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


@dataclass(frozen=True)
class FileStreamResult:
    prefix: bytes
    total_bytes: int
    sha256: str
    is_binary: bool


def _forbidden_exec_roots(target_root: Path | None) -> list[str]:
    roots: list[str] = []
    if target_root is not None:
        real_target = os.path.realpath(str(target_root))
        roots.append(real_target)
        t_git = rio._git_root_for(real_target)
        if t_git and t_git not in roots:
            roots.append(t_git)
    try:
        real_cwd = os.path.realpath(os.getcwd())
        if real_cwd != os.path.sep and real_cwd not in roots:
            roots.append(real_cwd)
        c_git = rio._git_root_for(real_cwd)
        if c_git and c_git != os.path.sep and c_git not in roots:
            roots.append(c_git)
    except OSError:
        pass
    return roots


def safe_executable_path(target_root: Path | None) -> str:
    """Return a sanitized PATH excluding relative, world-writable, target_root, and cwd dirs."""
    forbidden = _forbidden_exec_roots(target_root)
    raw_path = os.environ.get("PATH", "")
    parts: list[str] = []
    for entry in raw_path.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        try:
            real_entry = os.path.realpath(entry)
            st = os.stat(real_entry)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or (st.st_mode & stat.S_IWOTH):
            continue
        if any(rpp.is_inside(real_entry, root) for root in forbidden):
            continue
        parts.append(entry)
    return os.pathsep.join(parts)


def _inside_any_target(path_str: str, real_root: str | None, target_git: str | None) -> bool:
    if real_root is not None and rpp.is_inside(path_str, real_root):
        return True
    return bool(target_git is not None and target_git != os.path.sep and rpp.is_inside(path_str, target_git))


def resolve_safe_executable(
    name_or_path: str,
    *,
    target_root: Path | None,
    safe_path: str | None = None,
    allow_explicit_path: bool = False,
    preserve_venv_path: bool = False,
) -> tuple[str | None, str | None]:
    """Resolve an executable strictly outside target_root using a sanitized PATH."""
    raw = (name_or_path or "").strip()
    if not raw:
        return None, "empty_executable"
    real_root = os.path.realpath(str(target_root)) if target_root is not None else None
    target_git = rio._git_root_for(real_root) if real_root is not None else None
    has_sep = os.sep in raw or (os.altsep is not None and os.altsep in raw)
    if has_sep:
        if not allow_explicit_path:
            return None, f"explicit_executable_path_rejected: {raw}"
        if not os.path.isabs(raw):
            return None, f"relative_executable_path_rejected: {raw}"
        norm_raw = os.path.normpath(raw)
        if _inside_any_target(norm_raw, real_root, target_git):
            return None, f"executable_inside_target_rejected: {raw}"
        cand = norm_raw
    else:
        search_path = safe_path if safe_path is not None else safe_executable_path(target_root)
        found = shutil.which(raw, path=search_path)
        if not found:
            return None, f"executable_not_found: {raw}"
        cand = os.path.normpath(found)
    try:
        real_exe = os.path.realpath(cand)
        st = os.stat(real_exe)
    except OSError:
        return None, f"executable_unreadable: {raw}"
    if not stat.S_ISREG(st.st_mode) or not os.access(real_exe, os.X_OK):
        return None, f"not_executable_file: {raw}"
    if _inside_any_target(real_exe, real_root, target_git):
        return None, f"executable_inside_target_rejected: {raw}"
    if preserve_venv_path and has_sep:
        return cand, None
    return real_exe, None


class PrivateWorkspace:
    """Private 0o700 temp dir strictly outside target_root, always cleaned on exit."""

    def __init__(self, target_root: Path | str, *, prefix: str = "rr-priv-") -> None:
        self._target_root = Path(os.path.realpath(str(target_root)))
        self._prefix = prefix
        self.path: Path | None = None

    def __enter__(self) -> Path:
        safe_parent = rio.safe_discovery_cwd(self._target_root)
        if safe_parent is None:
            raise RuntimeError("no safe temp directory outside target repository")
        created = tempfile.mkdtemp(prefix=self._prefix, dir=safe_parent)
        os.chmod(created, 0o700)
        self.path = Path(created)
        return self.path

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)


def open_pinned_root(
    real_root: Path | str, *, expected_id: tuple[int, int] | None = None
) -> tuple[int, tuple[int, int] | None, str | None]:
    """Open a canonical directory from / step-by-step with O_DIRECTORY | O_NOFOLLOW."""
    p = Path(real_root)
    if not p.is_absolute():
        return -1, None, "root_not_absolute"
    parts = [seg for seg in p.parts[1:] if seg]
    if any(seg in {".", ".."} for seg in parts):
        return -1, None, "root_invalid_segment"
    try:
        cur_fd = os.open(os.path.sep, _DIR_FLAGS)
    except OSError:
        return -1, None, "root_open_failed"
    for seg in parts:
        try:
            lst = os.lstat(seg, dir_fd=cur_fd)
        except OSError:
            os.close(cur_fd)
            return -1, None, "root_stat_failed"
        if stat.S_ISLNK(lst.st_mode):
            os.close(cur_fd)
            return -1, None, "root_symlink_rejected"
        if not stat.S_ISDIR(lst.st_mode):
            os.close(cur_fd)
            return -1, None, "root_not_directory"
        try:
            nxt_fd = os.open(seg, _DIR_NOFOLLOW_FLAGS, dir_fd=cur_fd)
        except OSError:
            os.close(cur_fd)
            return -1, None, "root_open_failed"
        os.close(cur_fd)
        fst = os.fstat(nxt_fd)
        if not stat.S_ISDIR(fst.st_mode) or (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
            os.close(nxt_fd)
            return -1, None, "root_identity_mismatch"
        cur_fd = nxt_fd
    final_st = os.fstat(cur_fd)
    ident = (final_st.st_dev, final_st.st_ino)
    if expected_id is not None and ident != expected_id:
        os.close(cur_fd)
        return -1, None, "root_identity_changed"
    return cur_fd, ident, None


def verify_root_path_matches_id(real_root: Path | str, expected_id: tuple[int, int]) -> bool:
    fd, _ident, _err = open_pinned_root(real_root, expected_id=expected_id)
    if fd >= 0:
        os.close(fd)
        return True
    return False


def scandir_fresh(dir_fd: int) -> tuple[list[tuple[str, os.stat_result]] | None, str | None]:
    """List (name, lstat) entries of dir_fd using a fresh open description at offset 0."""
    fresh_fd = -1
    try:
        fresh_fd = os.open(".", _DIR_FLAGS, dir_fd=dir_fd)
        with os.scandir(fresh_fd) as it:
            names = sorted(entry.name for entry in it)
        items = [(name, os.lstat(name, dir_fd=dir_fd)) for name in names]
        return items, None
    except OSError as exc:
        return None, exc.strerror or type(exc).__name__
    finally:
        if fresh_fd >= 0:
            os.close(fresh_fd)


def open_child_dir_fd(parent_fd: int, name: str, expected_st: os.stat_result) -> tuple[int, str | None]:
    try:
        nxt_fd = os.open(name, _DIR_NOFOLLOW_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        return -1, exc.strerror or type(exc).__name__
    fst = os.fstat(nxt_fd)
    if not stat.S_ISDIR(fst.st_mode) or (fst.st_dev, fst.st_ino) != (expected_st.st_dev, expected_st.st_ino):
        os.close(nxt_fd)
        return -1, "directory_identity_changed"
    return nxt_fd, None


def _classify_symlink_reason(link_path: Path, real_root: Path) -> str:
    try:
        resolved = link_path.resolve(strict=True)
    except OSError:
        return "broken_symlink"
    try:
        resolved.relative_to(real_root)
    except ValueError:
        return "escaping_symlink"
    return "symlink_excluded"


def _walk_rel_parent_from_fd(
    root_fd: int, real_root: Path, parts: Sequence[str]
) -> tuple[int, bool, str | None]:
    """Return (parent_fd, should_close, err) walking parts strictly with O_NOFOLLOW."""
    if not parts:
        return root_fd, False, None
    cur_fd = root_fd
    owned = False
    cur_path = real_root
    for seg in parts:
        cur_path = cur_path / seg
        try:
            lst = os.lstat(seg, dir_fd=cur_fd)
        except OSError:
            if owned:
                os.close(cur_fd)
            return -1, False, "stat_failed"
        if stat.S_ISLNK(lst.st_mode):
            if owned:
                os.close(cur_fd)
            return -1, False, _classify_symlink_reason(cur_path, real_root)
        if not stat.S_ISDIR(lst.st_mode):
            if owned:
                os.close(cur_fd)
            return -1, False, "non_directory_ancestor"
        nxt_fd, err = open_child_dir_fd(cur_fd, seg, lst)
        if owned:
            os.close(cur_fd)
        if nxt_fd < 0:
            return -1, False, "open_failed" if err != "directory_identity_changed" else "non_directory_ancestor"
        cur_fd = nxt_fd
        owned = True
    return cur_fd, owned, None


def _open_regular_leaf_fd(
    parent_fd: int, leaf: str, full_path: Path, real_root: Path, max_bytes: int | None
) -> tuple[int, str | None]:
    try:
        lst = os.lstat(leaf, dir_fd=parent_fd)
    except OSError:
        return -1, "stat_failed"
    if stat.S_ISLNK(lst.st_mode):
        return -1, _classify_symlink_reason(full_path, real_root)
    if not stat.S_ISREG(lst.st_mode):
        return -1, "non_regular_file"
    if max_bytes is not None and lst.st_size > max_bytes:
        return -1, "file_too_large"
    try:
        fd = os.open(leaf, _FILE_NOFOLLOW_FLAGS, dir_fd=parent_fd)
    except OSError:
        return -1, "open_failed"
    fst = os.fstat(fd)
    if not stat.S_ISREG(fst.st_mode) or (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
        os.close(fd)
        return -1, "non_regular_file"
    if max_bytes is not None and fst.st_size > max_bytes:
        os.close(fd)
        return -1, "file_too_large"
    return fd, None


def stream_regular_file_from_fd(
    root_fd: int, rel_path: str, real_root: Path, *, max_capture_bytes: int
) -> tuple[FileStreamResult | None, str | None]:
    """Stream a regular file from pinned root_fd, capturing at most max_capture_bytes."""
    parts = rpp.split_relpath_strict(rel_path)
    if parts is None:
        return None, "outside_target_root"
    if any(seg.lower() == ".git" for seg in parts):
        return None, "excluded_git_metadata"
    parent_fd, owned, p_err = _walk_rel_parent_from_fd(root_fd, real_root, parts[:-1])
    if parent_fd < 0:
        return None, p_err or "open_failed"
    fd = -1
    try:
        fd, l_err = _open_regular_leaf_fd(parent_fd, parts[-1], real_root.joinpath(*parts), real_root, None)
        if fd < 0:
            return None, l_err or "open_failed"
        hasher = hashlib.sha256()
        prefix = bytearray()
        total = 0
        is_binary = False
        cap = max(0, max_capture_bytes)
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            while True:
                chunk = handle.read(STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                if b"\x00" in chunk:
                    is_binary = True
                    return FileStreamResult(b"", total + len(chunk), "", True), None
                hasher.update(chunk)
                if len(prefix) < cap:
                    prefix.extend(chunk[: cap - len(prefix)])
                total += len(chunk)
        return FileStreamResult(bytes(prefix), total, hasher.hexdigest(), is_binary), None
    except OSError:
        return None, "read_failed"
    finally:
        if fd >= 0:
            os.close(fd)
        if owned:
            os.close(parent_fd)


def sha256_regular_file_from_fd(root_fd: int, rel_path: str, real_root: Path) -> tuple[str | None, str | None]:
    """Compute SHA-256 of a regular file via pinned root_fd using bounded streaming reads."""
    res, err = stream_regular_file_from_fd(root_fd, rel_path, real_root, max_capture_bytes=0)
    if res is None:
        return None, err
    if res.is_binary:
        return None, "binary_file_changed"
    return res.sha256, None


def read_regular_file_bytes(
    path: Path,
    real_root: Path,
    *,
    max_bytes: int | None = None,
    root_fd: int | None = None,
    expected_root_id: tuple[int, int] | None = None,
) -> tuple[bytes | None, str | None]:
    """Read a regular file strictly inside real_root without following root, ancestor, or leaf links."""
    try:
        rel = path.relative_to(real_root)
    except ValueError:
        return None, "outside_target_root"
    parts = rel.parts
    if not parts or any(seg in {"", ".", ".."} for seg in parts):
        return None, "outside_target_root"
    opened_root = -1
    if root_fd is None:
        opened_root, _rid, r_err = open_pinned_root(real_root, expected_id=expected_root_id)
        if opened_root < 0:
            return None, r_err or "root_open_failed"
        active_root_fd = opened_root
    else:
        active_root_fd = root_fd
    parent_fd, owned_parent, leaf_fd = -1, False, -1
    try:
        parent_fd, owned_parent, p_err = _walk_rel_parent_from_fd(active_root_fd, real_root, parts[:-1])
        if parent_fd < 0:
            return None, p_err or "open_failed"
        leaf_fd, l_err = _open_regular_leaf_fd(parent_fd, parts[-1], real_root / rel, real_root, max_bytes)
        if leaf_fd < 0:
            return None, l_err or "open_failed"
        with os.fdopen(leaf_fd, "rb") as handle:
            leaf_fd = -1
            data = handle.read(max_bytes + 1) if max_bytes is not None else handle.read()
        if max_bytes is not None and len(data) > max_bytes:
            return None, "file_too_large"
        return data, None
    except OSError:
        return None, "read_failed"
    finally:
        if leaf_fd >= 0:
            os.close(leaf_fd)
        if owned_parent:
            os.close(parent_fd)
        if opened_root >= 0:
            os.close(opened_root)
