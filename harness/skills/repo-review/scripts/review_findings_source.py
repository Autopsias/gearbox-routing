#!/usr/bin/env python3
"""review_findings_source.py — pinned source hashing and streaming bounded line lookup.

Stdlib-only. Verifies expected SHA-256 digests against a pinned O_NOFOLLOW root_fd,
caches small files (<= 1 MiB) in memory, and supports bounded streaming line/window
verification for source files larger than 1 MiB without buffering the full file.
"""
from __future__ import annotations

import hashlib
import os
from collections import deque
from pathlib import Path
from typing import Mapping

import review_packet_fs as rpf
import review_packet_policy as rpp

MAX_SOURCE_FILE_BYTES = 1_048_576
MAX_STREAM_SOURCE_BYTES = 64 * 1024 * 1024


def _verify_single_file_hash(
    clean_rel: str,
    expected_sha: str,
    target_root: Path,
    root_fd: int,
    file_cache: dict[str, tuple[str, ...]],
) -> str | None:
    data, err = rpf.read_regular_file_bytes(
        target_root / clean_rel, target_root, max_bytes=MAX_SOURCE_FILE_BYTES, root_fd=root_fd,
    )
    if err == "file_too_large":
        cur_sha, s_err = rpf.sha256_regular_file_from_fd(root_fd, clean_rel, target_root)
        if s_err is not None or cur_sha is None:
            return f"reviewed_file_missing:{clean_rel}"
        return f"reviewed_file_modified:{clean_rel}" if cur_sha != expected_sha else None
    if err is not None or data is None:
        return f"reviewed_file_missing:{clean_rel}"
    if hashlib.sha256(data).hexdigest() != expected_sha:
        return f"reviewed_file_modified:{clean_rel}"
    file_cache[clean_rel] = tuple(data.decode("utf-8", errors="replace").splitlines())
    return None


def verify_and_cache_file_hashes(
    target_root: Path,
    expected_hashes: Mapping[str, str],
    file_cache: dict[str, tuple[str, ...]],
) -> str | None:
    """Verify every expected SHA-256 against a pinned root and cache decoded verified lines."""
    if not expected_hashes:
        return None
    root_fd, _rid, r_err = rpf.open_pinned_root(target_root)
    if root_fd < 0:
        return f"root_open_failed:{r_err or 'open_failed'}"
    try:
        for clean_rel in sorted(expected_hashes):
            err = _verify_single_file_hash(clean_rel, expected_hashes[clean_rel], target_root, root_fd, file_cache)
            if err is not None:
                return err
    finally:
        os.close(root_fd)
    return None


def _open_stream_leaf(
    clean_rel: str, target_root: Path, max_stream_bytes: int
) -> tuple[int, int, bool, int, str | None]:
    parts = rpp.split_relpath_strict(clean_rel)
    if parts is None:
        return -1, -1, False, -1, "outside_target_root"
    root_fd, _rid, r_err = rpf.open_pinned_root(target_root)
    if root_fd < 0:
        return -1, -1, False, -1, r_err or "root_open_failed"
    parent_fd, owned_parent, p_err = rpf._walk_rel_parent_from_fd(root_fd, target_root, parts[:-1])
    if parent_fd < 0:
        os.close(root_fd)
        return -1, -1, False, -1, p_err or "open_failed"
    leaf_fd, l_err = rpf._open_regular_leaf_fd(
        parent_fd, parts[-1], target_root.joinpath(*parts), target_root, max_stream_bytes
    )
    if leaf_fd < 0:
        if owned_parent:
            os.close(parent_fd)
        os.close(root_fd)
        return -1, -1, False, -1, l_err or "open_failed"
    return root_fd, parent_fd, owned_parent, leaf_fd, None


def stream_large_file_lines_info(
    clean_rel: str,
    target_root: Path,
    expected_hashes: Mapping[str, str] | None = None,
    *,
    start_line: int | None = None,
    end_line: int | None = None,
    max_stream_bytes: int = MAX_STREAM_SOURCE_BYTES,
) -> tuple[int | None, tuple[str, ...] | None, str | None]:
    """Stream a > 1 MiB regular file via O_NOFOLLOW to verify hash, count lines, and capture a small window."""
    root_fd, parent_fd, owned_parent, leaf_fd, o_err = _open_stream_leaf(clean_rel, target_root, max_stream_bytes)
    if o_err is not None or leaf_fd < 0:
        return None, None, f"unreadable_or_missing_path:{clean_rel}:{o_err or 'missing'}"
    win_start = max(1, start_line - 2) if start_line is not None else 0
    win_end = (end_line if end_line is not None else start_line) + 2 if start_line is not None else 0
    window: list[str] = []
    line_count = 0
    total_bytes = 0
    hasher = hashlib.sha256()
    try:
        with os.fdopen(leaf_fd, "rb") as handle:
            leaf_fd = -1
            for raw_line in handle:
                total_bytes += len(raw_line)
                if total_bytes > max_stream_bytes:
                    return None, None, f"unreadable_or_missing_path:{clean_rel}:file_too_large"
                hasher.update(raw_line)
                line_count += 1
                if start_line is not None and win_start <= line_count <= win_end:
                    window.append(raw_line.rstrip(b"\r\n").decode("utf-8", errors="replace"))
    except OSError:
        return None, None, f"unreadable_or_missing_path:{clean_rel}:read_failed"
    finally:
        if leaf_fd >= 0:
            os.close(leaf_fd)
        if owned_parent:
            os.close(parent_fd)
        os.close(root_fd)
    if expected_hashes is not None and hasher.hexdigest() != expected_hashes[clean_rel]:
        return None, None, f"packet_file_hash_mismatch:{clean_rel}"
    return line_count, tuple(window), None


def stream_snippet_in_large_file(
    clean_rel: str,
    target_root: Path,
    snippet: str,
    *,
    start_line: int | None = None,
    end_line: int | None = None,
    max_stream_bytes: int = MAX_STREAM_SOURCE_BYTES,
) -> bool:
    """Return True iff snippet appears in the cited window (or anywhere when start_line is None)."""
    if start_line is not None:
        _count, window, err = stream_large_file_lines_info(
            clean_rel, target_root, None, start_line=start_line, end_line=end_line,
            max_stream_bytes=max_stream_bytes,
        )
        return err is None and window is not None and snippet in "\n".join(window)

    root_fd, parent_fd, owned_parent, leaf_fd, o_err = _open_stream_leaf(clean_rel, target_root, max_stream_bytes)
    if o_err is not None or leaf_fd < 0:
        return False
    needed_lines = max(1, len(snippet.splitlines()) + 1)
    ring: deque[str] = deque(maxlen=needed_lines)
    total_bytes = 0
    try:
        with os.fdopen(leaf_fd, "rb") as handle:
            leaf_fd = -1
            for raw_line in handle:
                total_bytes += len(raw_line)
                if total_bytes > max_stream_bytes:
                    return False
                ring.append(raw_line.rstrip(b"\r\n").decode("utf-8", errors="replace"))
                if snippet in "\n".join(ring):
                    return True
    except OSError:
        return False
    finally:
        if leaf_fd >= 0:
            os.close(leaf_fd)
        if owned_parent:
            os.close(parent_fd)
        os.close(root_fd)
    return False
