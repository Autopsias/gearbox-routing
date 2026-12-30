#!/usr/bin/env python3
"""review_packet_tree.py — uncapped dir_fd tree manifest, streaming byte scan, and safe copy.

Stdlib-only. Extracted from review_packet_fs.py to keep each module cohesive and under
the 500-LOC and complexity limits. Every filesystem operation runs through pinned dir_fds
with O_NOFOLLOW | O_NONBLOCK and fstat (st_dev, st_ino) verification.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, Any, Sequence

import review_packet_fs as rpf
import review_packet_policy as rpp

_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
_FILE_NOFOLLOW_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_DST_FILE_FLAGS = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
)


@dataclass(frozen=True)
class TreeManifest:
    digest: str
    entry_count: int
    content_relpaths: tuple[str, ...]
    nested_git_dirs: tuple[str, ...] = ()
    ignored_records: tuple[tuple[str, str], ...] = ()


@dataclass
class _ManifestState:
    hasher: Any
    entry_count: int
    content_paths: list[str]
    nested_git: set[str]
    seen_dirs: set[tuple[int, int]]
    skip_tree_dirs: AbstractSet[str]
    skip_content_dirs: AbstractSet[str]
    skip_content_rel_dirs: AbstractSet[str]
    ignored: AbstractSet[str] = frozenset()
    ignored_records: dict[str, str] = field(default_factory=dict)


@dataclass
class _CopyCounts:
    copied: int = 0
    skipped_links: int = 0
    skipped_special: int = 0


def scan_file_bytes_for_terms_from_fd(
    parent_fd: int,
    name: str,
    expected_st: os.stat_result,
    term_pairs: Sequence[tuple[str, bytes]],
    *,
    max_bytes: int,
) -> tuple[str | None, str | None]:
    """Stream-scan a regular file for lowercase ASCII terms with cross-chunk overlap; fail closed."""
    if expected_st.st_size > max_bytes:
        return None, "file_too_large"
    overlap = max((len(tb) for _raw, tb in term_pairs), default=1) - 1
    fd = -1
    try:
        fd = os.open(name, _FILE_NOFOLLOW_FLAGS, dir_fd=parent_fd)
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or (fst.st_dev, fst.st_ino) != (expected_st.st_dev, expected_st.st_ino):
            return None, "file_changed_during_scan"
        if fst.st_size > max_bytes:
            return None, "file_too_large"
        handle = os.fdopen(fd, "rb")
        fd = -1
        return _scan_open_handle_chunks(handle, term_pairs, overlap, max_bytes)
    except OSError as exc:
        return None, exc.strerror or type(exc).__name__
    finally:
        if fd >= 0:
            os.close(fd)


def _scan_open_handle_chunks(
    handle: Any,
    term_pairs: Sequence[tuple[str, bytes]],
    overlap: int,
    max_bytes: int,
) -> tuple[str | None, str | None]:
    tail = b""
    seen = 0
    with handle:
        while True:
            chunk = handle.read(rpf.STREAM_CHUNK_BYTES)
            if not chunk:
                break
            seen += len(chunk)
            if seen > max_bytes:
                return None, "file_too_large"
            window = tail + chunk.lower()
            for raw, term_b in term_pairs:
                if term_b in window:
                    return raw, None
            tail = window[-overlap:] if overlap > 0 else b""
    return None, None


def _is_ignored(rel: str, ignored: AbstractSet[str]) -> bool:
    """True for a git-ignored file, or anything under a git-ignored directory (listed as 'dir/')."""
    if not ignored:
        return False
    parts = rel.split("/")
    return rel in ignored or any("/".join(parts[:i]) + "/" in ignored for i in range(1, len(parts) + 1))


def _hash_non_dir_entry(
    cur_fd: int, name: str, lst: os.stat_result, rel: str, state: _ManifestState
) -> str | None:
    link_target = ""
    if stat.S_ISLNK(lst.st_mode):
        try:
            link_target = os.readlink(name, dir_fd=cur_fd)
        except OSError as exc:
            return f"tree_walk_failed: {rel} ({exc.strerror or type(exc).__name__})"
    rec = (
        f"F\0{rel}\0{lst.st_mode}\0{lst.st_size}\0{lst.st_ino}\0"
        f"{lst.st_mtime_ns}\0{lst.st_ctime_ns}\0{link_target}\0"
    )
    if _is_ignored(rel, state.ignored):
        state.ignored_records[rel] = rec
    else:
        state.hasher.update(rec.encode("utf-8", errors="surrogateescape"))
    return None


def _visit_manifest_dir(
    cur_fd: int, prefix: str, in_skipped_content: bool, state: _ManifestState
) -> str | None:
    cst = os.fstat(cur_fd)
    ident = (cst.st_dev, cst.st_ino)
    if ident in state.seen_dirs:
        return None
    state.seen_dirs.add(ident)
    items, err = rpf.scandir_fresh(cur_fd)
    if items is None:
        return f"tree_walk_failed: {err}"
    for name, lst in items:
        is_dir = stat.S_ISDIR(lst.st_mode)
        if name == ".git" and prefix and (is_dir or stat.S_ISREG(lst.st_mode)):
            state.nested_git.add(prefix)
        if is_dir and name in state.skip_tree_dirs:
            continue
        rel = f"{prefix}/{name}" if prefix else name
        ign = _is_ignored(rel, state.ignored)
        state.entry_count += 0 if ign else 1
        if is_dir:
            if not ign:
                state.hasher.update(f"D\0{rel}\0".encode("utf-8", errors="surrogateescape"))
            sub_skip = in_skipped_content or name in state.skip_content_dirs or rel in state.skip_content_rel_dirs
            sub_err = _descend_manifest_dir(cur_fd, name, lst, rel, sub_skip, state)
            if sub_err is not None:
                return sub_err
            continue
        f_err = _hash_non_dir_entry(cur_fd, name, lst, rel, state)
        if f_err is not None:
            return f_err
        if not in_skipped_content and name != ".git" and not ign:
            state.content_paths.append(rel)  # an ignored file is not review content: a change only warns
    return None


def _descend_manifest_dir(
    cur_fd: int,
    name: str,
    lst: os.stat_result,
    rel: str,
    sub_skip: bool,
    state: _ManifestState,
) -> str | None:
    child_fd, c_err = rpf.open_child_dir_fd(cur_fd, name, lst)
    if child_fd < 0:
        return f"tree_walk_failed: {rel} ({c_err})"
    try:
        return _visit_manifest_dir(child_fd, rel, sub_skip, state)
    finally:
        os.close(child_fd)


def walk_tree_manifest(
    root_fd: int,
    *,
    skip_tree_dirs: AbstractSet[str] = frozenset({".git"}),
    skip_content_dirs: AbstractSet[str] = frozenset(),
    skip_content_rel_dirs: AbstractSet[str] = frozenset(),
    ignored: AbstractSet[str] = frozenset(),
) -> tuple[TreeManifest | None, str | None]:
    """Uncapped, fail-closed dir_fd walk hashing every non-.git entry and collecting content paths."""
    state = _ManifestState(
        hasher=hashlib.sha256(),
        entry_count=0,
        content_paths=[],
        nested_git=set(),
        seen_dirs=set(),
        skip_tree_dirs=skip_tree_dirs,
        skip_content_dirs=skip_content_dirs,
        skip_content_rel_dirs=skip_content_rel_dirs,
        ignored=ignored,
    )
    walk_err = _visit_manifest_dir(root_fd, "", False, state)
    if walk_err is not None:
        return None, walk_err
    return TreeManifest(
        state.hasher.hexdigest(),
        state.entry_count,
        tuple(sorted(state.content_paths)),
        tuple(sorted(state.nested_git)),
        tuple(sorted(state.ignored_records.items())),
    ), None


def _copy_single_regular_file(
    src_parent_fd: int, dst_parent_fd: int, name: str, lst: os.stat_result
) -> str | None:
    src_fd = -1
    dst_fd = -1
    try:
        src_fd = os.open(name, _FILE_NOFOLLOW_FLAGS, dir_fd=src_parent_fd)
        fst = os.fstat(src_fd)
        if not stat.S_ISREG(fst.st_mode) or (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
            return f"copy_file_changed: {name}"
        mode = 0o700 if (fst.st_mode & stat.S_IXUSR) else 0o600
        dst_fd = os.open(name, _DST_FILE_FLAGS, mode, dir_fd=dst_parent_fd)
        src_h = os.fdopen(src_fd, "rb")
        src_fd = -1
        with src_h:
            dst_h = os.fdopen(dst_fd, "wb")
            dst_fd = -1
            with dst_h:
                shutil.copyfileobj(src_h, dst_h, length=rpf.STREAM_CHUNK_BYTES)
        return None
    except OSError as exc:
        return f"copy_file_failed: {name} ({exc.strerror or type(exc).__name__})"
    finally:
        if src_fd >= 0:
            os.close(src_fd)
        if dst_fd >= 0:
            os.close(dst_fd)


def _copy_dir_entries(
    src_fd: int,
    dst_fd: int,
    ignore_dirs: AbstractSet[str],
    skip_env: bool,
    counts: _CopyCounts,
) -> str | None:
    items, err = rpf.scandir_fresh(src_fd)
    if items is None:
        return f"copy_walk_failed: {err}"
    for name, lst in items:
        if skip_env and rpp.is_env_name(name):
            continue
        if stat.S_ISLNK(lst.st_mode):
            counts.skipped_links += 1
            continue
        if stat.S_ISDIR(lst.st_mode):
            if name in ignore_dirs:
                continue
            sub_err = _copy_subdir(src_fd, dst_fd, name, lst, ignore_dirs, skip_env, counts)
            if sub_err is not None:
                return sub_err
            continue
        if not stat.S_ISREG(lst.st_mode):
            counts.skipped_special += 1
            continue
        f_err = _copy_single_regular_file(src_fd, dst_fd, name, lst)
        if f_err is not None:
            return f_err
        counts.copied += 1
    return None


def _copy_subdir(
    src_fd: int,
    dst_fd: int,
    name: str,
    lst: os.stat_result,
    ignore_dirs: AbstractSet[str],
    skip_env: bool,
    counts: _CopyCounts,
) -> str | None:
    child_src, c_err = rpf.open_child_dir_fd(src_fd, name, lst)
    if child_src < 0:
        return f"copy_dir_failed: {name} ({c_err})"
    child_dst = -1
    try:
        os.mkdir(name, 0o700, dir_fd=dst_fd)
        child_dst = os.open(name, _DIR_FLAGS | getattr(os, "O_NOFOLLOW", 0), dir_fd=dst_fd)
        return _copy_dir_entries(child_src, child_dst, ignore_dirs, skip_env, counts)
    except OSError as exc:
        return f"copy_dir_failed: {name} ({exc.strerror or type(exc).__name__})"
    finally:
        if child_dst >= 0:
            os.close(child_dst)
        os.close(child_src)


def copy_regular_tree_from_fd(
    root_fd: int,
    dst_root: Path,
    *,
    ignore_dirs: AbstractSet[str],
    skip_env: bool = True,
) -> tuple[int, int, int, str | None]:
    """Copy only regular non-symlink files via dir_fd; zero symlinks, .env*, or special files."""
    counts = _CopyCounts()
    try:
        os.makedirs(dst_root, mode=0o700, exist_ok=True)
        dst_fd = os.open(dst_root, _DIR_FLAGS | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        return 0, 0, 0, f"copy_root_failed: {exc.strerror or type(exc).__name__}"
    try:
        copy_err = _copy_dir_entries(root_fd, dst_fd, ignore_dirs, skip_env, counts)
    finally:
        os.close(dst_fd)
    return counts.copied, counts.skipped_links, counts.skipped_special, copy_err


def decode_bounded_slice(slice_bytes: bytes, *, truncated: bool) -> str:
    """Decode slice_bytes as UTF-8, dropping an incomplete trailing multi-byte sequence if truncated."""
    if not truncated or not slice_bytes:
        return slice_bytes.decode("utf-8", errors="replace")
    end = len(slice_bytes)
    cut = 0
    while cut < 3 and end - cut > 0 and (slice_bytes[end - cut - 1] & 0xC0) == 0x80:
        cut += 1
    if end - cut > 0 and (slice_bytes[end - cut - 1] & 0xC0) == 0xC0:
        lead = slice_bytes[end - cut - 1]
        expected = 2 if (lead & 0xE0) == 0xC0 else 3 if (lead & 0xF0) == 0xE0 else 4
        if cut + 1 < expected:
            slice_bytes = slice_bytes[: end - cut - 1]
    return slice_bytes.decode("utf-8", errors="replace")


def detect_nested_projects(
    relpaths: Sequence[str], nested_git_dirs: Sequence[str], manifest_names: AbstractSet[str]
) -> tuple[str, ...]:
    nested: set[str] = set(nested_git_dirs)
    for rel in relpaths:
        parts = rel.split("/")
        if len(parts) > 1 and parts[-1] in manifest_names:
            nested.add("/".join(parts[:-1]))
    return tuple(sorted(nested))
