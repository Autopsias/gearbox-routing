#!/usr/bin/env python3
"""Fail-closed path, source-hash, and structured response validation for /council S03.

Standard-library only. Validates every approved source path and every guest-proposed
candidate file BEFORE any staging directory or file is created on disk.
"""
from __future__ import annotations

import difflib
import errno
import hashlib
import json
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from protocol import ProviderProtocolError, parse_strict_json_object  # noqa: E402
from providers import CouncilError, CouncilInputError  # noqa: E402

DEFAULT_MAX_FILE_BYTES = 256 * 1024
MAX_ALLOWED_FILE_BYTES = 2 * 1024 * 1024
MIN_ALLOWED_FILE_BYTES = 64
DEFAULT_MAX_TOTAL_BYTES = 512 * 1024
MAX_ALLOWED_FILES = 20
MAX_SUMMARY_BYTES = 4096
_SINGLE_FENCE_RE = re.compile(r"^```(?:json)?[ \t]*\r?\n(.*?)\r?\n```$", re.DOTALL)
_HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DIFF_ESCAPES: tuple[tuple[str, str], ...] = (
    ("\\", "\\\\"), ("\r", "\\r"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029"), ("\x85", "\\x85"),
)


class CandidateValidationError(CouncilError):
    """Raised when a candidate scope, source snapshot, or guest output fails validation."""

    def __init__(self, message: str, *, error_kind: str = "invalid_candidate") -> None:
        super().__init__(message)
        self.error_kind = error_kind


@dataclass(frozen=True)
class SourceFileSnapshot:
    rel_path: str
    content: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class CandidateFile:
    rel_path: str
    content: str
    sha256: str
    size_bytes: int


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_utf8_text(text: str | None) -> str | None:
    """Ensure diagnostic text is valid UTF-8 so serialization cannot raise UnicodeEncodeError."""
    return None if text is None else text.encode("utf-8", errors="replace").decode("utf-8")


def validate_summary_text(summary: Any) -> str:
    """Require candidate summary to be valid non-binary UTF-8 within MAX_SUMMARY_BYTES."""
    if not isinstance(summary, str):
        raise CandidateValidationError("candidate summary must be a string", error_kind="invalid_response")
    try:
        encoded = summary.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CandidateValidationError("candidate summary is not valid UTF-8", error_kind="invalid_response") from exc
    if len(encoded) > MAX_SUMMARY_BYTES:
        raise CandidateValidationError(f"candidate summary exceeds max size of {MAX_SUMMARY_BYTES} bytes", error_kind="invalid_response")
    if _is_binary_bytes(encoded):
        raise CandidateValidationError("candidate summary contains binary control characters", error_kind="invalid_response")
    return summary.strip()


def validate_max_file_bytes(max_file_bytes: int) -> int:
    if (
        isinstance(max_file_bytes, bool)
        or not isinstance(max_file_bytes, int)
        or max_file_bytes < MIN_ALLOWED_FILE_BYTES
        or max_file_bytes > MAX_ALLOWED_FILE_BYTES
    ):
        raise CouncilInputError(
            f"max_file_bytes must be an integer between {MIN_ALLOWED_FILE_BYTES} and {MAX_ALLOWED_FILE_BYTES}"
        )
    return max_file_bytes


def validate_relative_path(raw_path: Any, *, label: str = "path") -> str:
    """Validate a strict POSIX relative file path; reject absolute, parent, control, and backslash paths."""
    if not isinstance(raw_path, str) or not raw_path or raw_path != raw_path.strip():
        raise CandidateValidationError(f"{label} must be a non-empty trimmed string", error_kind="invalid_path")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
        raise CandidateValidationError(f"{label} contains control or NUL characters", error_kind="invalid_path")
    try:
        raw_path.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CandidateValidationError(f"{label} is not valid UTF-8", error_kind="invalid_path") from exc
    if "\\" in raw_path:
        raise CandidateValidationError(f"{label} must use forward slashes only: {raw_path!r}", error_kind="invalid_path")
    if raw_path.startswith("/") or os.path.isabs(raw_path) or (len(raw_path) >= 2 and raw_path[1] == ":"):
        raise CandidateValidationError(f"{label} must be relative, not absolute: {raw_path!r}", error_kind="absolute_path")
    parts = raw_path.split("/")
    for part in parts:
        if part == "..":
            raise CandidateValidationError(f"{label} must not traverse parent directories: {raw_path!r}", error_kind="parent_path")
        if not part or part == ".":
            raise CandidateValidationError(f"{label} contains empty or '.' segment: {raw_path!r}", error_kind="invalid_path")
    return "/".join(parts)


def _classify_open_error(
    exc: OSError, cur_fd: int, part: str, rel_path: str, *, is_dir: bool,
) -> CandidateValidationError:
    if exc.errno == errno.ENOENT:
        return CandidateValidationError(f"approved source file missing: {rel_path!r}", error_kind="missing_source")
    if exc.errno == errno.ELOOP:
        return CandidateValidationError(f"symlink component rejected: {rel_path!r}", error_kind="symlink_escape")
    try:
        st = os.lstat(part, dir_fd=cur_fd)
    except OSError:
        st = None
    if st is not None and stat.S_ISLNK(st.st_mode):
        return CandidateValidationError(f"symlink component rejected: {rel_path!r}", error_kind="symlink_escape")
    if is_dir and exc.errno == errno.ENOTDIR:
        return CandidateValidationError(f"parent component is not a directory: {rel_path!r}", error_kind="invalid_path")
    return CandidateValidationError(f"could not open source file {rel_path!r}: {exc}", error_kind="invalid_path")


def _dir_open_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )


def _file_open_flags() -> int:
    return (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )


def _open_dir_component(cur_fd: int, part: str, rel_path: str) -> int:
    try:
        next_fd = os.open(part, _dir_open_flags(), dir_fd=cur_fd)
    except OSError as exc:
        raise _classify_open_error(exc, cur_fd, part, rel_path, is_dir=True) from exc
    if not stat.S_ISDIR(os.fstat(next_fd).st_mode):
        os.close(next_fd)
        raise CandidateValidationError(f"parent component is not a directory: {rel_path!r}", error_kind="invalid_path")
    return next_fd


def _open_file_fd_under_root(real_repo: Path, rel_path: str) -> int:
    """Walk every path component from real_repo via dir_fd + O_NOFOLLOW + O_NONBLOCK; return open file fd."""
    try:
        cur_fd = os.open(str(real_repo), _dir_open_flags())
    except OSError as exc:
        raise CandidateValidationError(f"could not open project root: {exc}", error_kind="invalid_path") from exc
    parts = rel_path.split("/")
    try:
        for part in parts[:-1]:
            next_fd = _open_dir_component(cur_fd, part, rel_path)
            os.close(cur_fd)
            cur_fd = next_fd
        try:
            file_fd = os.open(parts[-1], _file_open_flags(), dir_fd=cur_fd)
        except OSError as exc:
            raise _classify_open_error(exc, cur_fd, parts[-1], rel_path, is_dir=False) from exc
    finally:
        os.close(cur_fd)
    return file_fd


def _is_binary_bytes(raw: bytes) -> bool:
    if b"\x00" in raw:
        return True
    if any((b < 32 and b not in (9, 10, 13)) or b == 127 for b in raw):
        return True
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def read_private_file_bytes_under_root(
    root: Path, rel_path: str, *, max_file_bytes: int = MAX_ALLOWED_FILE_BYTES,
) -> bytes:
    """Read an owner-only regular file under root via dir_fd + O_NOFOLLOW + O_NONBLOCK."""
    fd = _open_file_fd_under_root(root, rel_path)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (st.st_mode & 0o077) != 0:
            raise CandidateValidationError(f"unsafe staged file mode/type: {rel_path!r}", error_kind="invalid_path")
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        raw = fh.read(max_file_bytes + 1)
    if len(raw) > max_file_bytes:
        raise CandidateValidationError(
            f"staged file {rel_path!r} exceeds max size of {max_file_bytes} bytes", error_kind="oversized_content"
        )
    return raw


def _read_regular_file_bytes_under_root(real_repo: Path, rel_path: str, *, max_file_bytes: int) -> bytes:
    fd = _open_file_fd_under_root(real_repo, rel_path)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CandidateValidationError(f"source path is not a regular file: {rel_path!r}", error_kind="invalid_path")
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        raw = fh.read(max_file_bytes + 1)
    if len(raw) > max_file_bytes:
        raise CandidateValidationError(
            f"file {rel_path!r} exceeds max size of {max_file_bytes} bytes", error_kind="oversized_content"
        )
    if _is_binary_bytes(raw):
        raise CandidateValidationError(f"binary or non-UTF-8 content rejected: {rel_path!r}", error_kind="binary_content")
    return raw


def assert_text_content(content: Any, *, max_file_bytes: int, label: str) -> bytes:
    """Validate candidate text content is valid non-binary UTF-8 within max_file_bytes."""
    if not isinstance(content, str):
        raise CandidateValidationError(f"candidate content for {label!r} must be a string", error_kind="invalid_response")
    try:
        encoded = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CandidateValidationError(f"candidate content for {label!r} is not valid UTF-8", error_kind="binary_content") from exc
    if len(encoded) > max_file_bytes:
        raise CandidateValidationError(
            f"candidate file {label!r} exceeds max size of {max_file_bytes} bytes", error_kind="oversized_content"
        )
    if _is_binary_bytes(encoded):
        raise CandidateValidationError(f"binary control characters rejected in {label!r}", error_kind="binary_content")
    return encoded


def snapshot_allowed_files(
    real_repo: Path,
    allowed_files: list[str] | tuple[str, ...],
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, SourceFileSnapshot]:
    """Validate explicit allowed_files inside real_repo and capture immutable content snapshots."""
    cap = validate_max_file_bytes(max_file_bytes)
    if not isinstance(allowed_files, (list, tuple)) or not allowed_files:
        raise CouncilInputError("allowed_files must be a non-empty list of relative file paths")
    if len(allowed_files) > MAX_ALLOWED_FILES:
        raise CouncilInputError(f"too many allowed_files ({len(allowed_files)}); max is {MAX_ALLOWED_FILES}")

    snapshots: dict[str, SourceFileSnapshot] = {}
    total_bytes = 0
    for raw in allowed_files:
        rel = validate_relative_path(raw, label="allowed_file")
        if rel in snapshots:
            raise CandidateValidationError(f"duplicate allowed file: {rel!r}", error_kind="repeated_path")
        raw_bytes = _read_regular_file_bytes_under_root(real_repo, rel, max_file_bytes=cap)
        total_bytes += len(raw_bytes)
        if total_bytes > max_total_bytes:
            raise CandidateValidationError(
                f"total approved source bytes exceed limit of {max_total_bytes}", error_kind="oversized_content"
            )
        snapshots[rel] = SourceFileSnapshot(
            rel_path=rel,
            content=raw_bytes.decode("utf-8"),
            sha256=sha256_bytes(raw_bytes),
            size_bytes=len(raw_bytes),
        )
    return snapshots


def verify_source_hashes_unchanged(
    real_repo: Path,
    snapshots: dict[str, SourceFileSnapshot],
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> None:
    """Re-read every approved source file via dir_fd and fail closed if any file changed or became a symlink."""
    cap = validate_max_file_bytes(max_file_bytes)
    for rel, snap in snapshots.items():
        try:
            raw_bytes = _read_regular_file_bytes_under_root(real_repo, rel, max_file_bytes=cap)
        except CandidateValidationError as exc:
            if exc.error_kind == "missing_source":
                raise CandidateValidationError(
                    f"approved source file disappeared before staging (stale): {rel!r}",
                    error_kind="stale_source",
                ) from exc
            raise
        if sha256_bytes(raw_bytes) != snap.sha256:
            raise CandidateValidationError(
                f"approved source file changed before staging (stale): {rel!r}",
                error_kind="stale_source",
            )


def compute_scope_digest(
    *,
    room_id: str,
    project_root: str,
    guest: str,
    requested_model: str,
    effort: str,
    brief: str,
    source_hashes: dict[str, str],
) -> str:
    """Return a canonical SHA-256 binding room, project, guest, model, effort, brief, and source hashes."""
    payload = {
        "room_id": room_id,
        "project_root": project_root,
        "guest": guest,
        "requested_model": requested_model,
        "effort": effort,
        "brief_sha256": hashlib.sha256(brief.encode("utf-8")).hexdigest(),
        "source_hashes": {k: source_hashes[k] for k in sorted(source_hashes)},
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def validate_scope_digest(raw_digest: Any) -> str:
    """Require a 64-char hex SHA-256 scope_digest returned by preview_build_scope."""
    if not isinstance(raw_digest, str) or not _HEX_SHA256_RE.fullmatch(raw_digest.strip().lower()):
        raise CouncilInputError(
            "expected_scope_digest must be the 64-character hex SHA-256 scope_digest from preview_build_scope"
        )
    return raw_digest.strip().lower()


def _encode_diff_lines(text: str) -> list[str]:
    """Split strictly on LF with injective backslash escaping so distinct bytes never collapse."""
    if not text:
        return []
    parts = text.split("\n")
    has_trailing_lf = text.endswith("\n")
    raw_lines = parts[:-1] if has_trailing_lf else parts
    last_idx = len(raw_lines) - 1
    rendered: list[str] = []
    for idx, line in enumerate(raw_lines):
        vis = line
        for ch, marker in _DIFF_ESCAPES:
            if ch in vis:
                vis = vis.replace(ch, marker)
        if idx < last_idx or has_trailing_lf:
            vis += "\\n"
        rendered.append(vis)
    return rendered


def compute_candidate_diffs(
    snapshots: dict[str, SourceFileSnapshot],
    parsed_files: dict[str, CandidateFile],
) -> dict[str, str]:
    """Compute unified diffs with injective line encoding; fail closed if differing bytes yield an empty diff."""
    diffs: dict[str, str] = {}
    for rel, cf in parsed_files.items():
        snap = snapshots[rel]
        if snap.sha256 == cf.sha256 and snap.content == cf.content:
            diffs[rel] = ""
            continue
        orig = _encode_diff_lines(snap.content)
        cand = _encode_diff_lines(cf.content)
        diff_lines = list(
            difflib.unified_diff(orig, cand, fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm="")
        )
        if orig == cand or not diff_lines:
            raise CandidateValidationError(
                f"candidate diff concealed byte change in {rel!r}",
                error_kind="concealed_diff",
            )
        diffs[rel] = "\n".join(diff_lines)
    return diffs


def validate_brief_text(brief: Any) -> str:
    """Require a non-empty valid UTF-8 build brief."""
    if not isinstance(brief, str) or not brief.strip():
        raise CouncilInputError("build brief must be a non-empty string")
    try:
        brief.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CouncilInputError("build brief must be valid UTF-8 text") from exc
    return brief


def render_build_request(brief: str, snapshots: dict[str, SourceFileSnapshot]) -> str:
    """Assemble the approved brief and exact approved file contents into a structured JSON task."""
    allowed_list = ", ".join(snapshots.keys())
    parts = [
        "Prepare an isolated candidate change for host inspection.",
        "Do NOT run commands, tests, or hooks, and do NOT modify or inspect external files.",
        "Return ONLY a strict JSON object with no surrounding prose:",
        '{"summary": "<short summary>", "files": [{"path": "<approved relative path>", "content": "<complete updated file content>"}]}',
        f"Approved relative paths (ONLY these paths are permitted): {allowed_list}",
        "",
        "=== APPROVED BRIEF ===",
        brief.strip(),
        "",
        "=== APPROVED SOURCE FILES ===",
    ]
    for rel, snap in snapshots.items():
        parts.extend([
            f"--- FILE: {rel} (sha256={snap.sha256}, bytes={snap.size_bytes}) ---",
            snap.content,
            f"--- END FILE: {rel} ---",
        ])
    return "\n".join(parts)


def _extract_json_body(raw_answer: str) -> str:
    trimmed = raw_answer.strip()
    if not trimmed:
        raise CandidateValidationError("guest returned empty candidate response", error_kind="invalid_response")
    match = _SINGLE_FENCE_RE.fullmatch(trimmed)
    return match.group(1).strip() if match else trimmed


def parse_candidate_response(
    raw_answer: str,
    *,
    allowed_files: tuple[str, ...],
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> tuple[str, dict[str, CandidateFile]]:
    """Parse and strictly validate guest structured file contents before any disk write."""
    cap = validate_max_file_bytes(max_file_bytes)
    if not isinstance(raw_answer, str):
        raise CandidateValidationError("guest candidate response must be a string", error_kind="invalid_response")
    body = _extract_json_body(raw_answer)
    try:
        data = parse_strict_json_object(body, context="candidate response")
    except ProviderProtocolError as exc:
        raise CandidateValidationError(f"invalid structured JSON response: {exc}", error_kind="invalid_response") from exc

    extra_top = set(data) - {"summary", "files"}
    if extra_top:
        raise CandidateValidationError(f"unexpected top-level keys in candidate response: {sorted(extra_top)!r}", error_kind="invalid_response")
    summary = validate_summary_text(data.get("summary", ""))
    raw_files = data.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise CandidateValidationError("candidate response 'files' must be a non-empty list", error_kind="invalid_response")

    allowed_set = set(allowed_files)
    parsed: dict[str, CandidateFile] = {}
    total_bytes = 0
    for idx, entry in enumerate(raw_files):
        if not isinstance(entry, dict) or set(entry) != {"path", "content"}:
            raise CandidateValidationError(
                f"candidate files[{idx}] must be an object with exact keys 'path' and 'content'",
                error_kind="invalid_response",
            )
        rel = validate_relative_path(entry["path"], label=f"candidate files[{idx}].path")
        if rel in parsed:
            raise CandidateValidationError(f"repeated path in candidate response: {rel!r}", error_kind="repeated_path")
        if rel not in allowed_set:
            raise CandidateValidationError(f"unauthorized path in candidate response: {rel!r}", error_kind="unknown_path")
        encoded = assert_text_content(entry["content"], max_file_bytes=cap, label=rel)
        total_bytes += len(encoded)
        if total_bytes > max_total_bytes:
            raise CandidateValidationError(
                f"total candidate output bytes exceed limit of {max_total_bytes}", error_kind="oversized_content"
            )
        parsed[rel] = CandidateFile(
            rel_path=rel,
            content=entry["content"],
            sha256=sha256_bytes(encoded),
            size_bytes=len(encoded),
        )
    return summary, parsed
