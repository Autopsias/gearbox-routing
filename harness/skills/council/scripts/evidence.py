#!/usr/bin/env python3
"""Structured host-verification evidence validation for /council (S04).

Standard-library only. Replaces free-text prose heuristics with a closed enum of
verifiable host check kinds (`command`, `file_inspection`, `candidate_check`) so
guest agreement or unverified prose can never pass as host verification.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, TypeGuard

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from protocol import ProviderProtocolError, parse_strict_json_object  # noqa: E402
from providers import CouncilInputError  # noqa: E402

VALID_OUTCOMES: frozenset[str] = frozenset({"changed", "confirmed", "unknown"})
VALID_EVIDENCE_KINDS: frozenset[str] = frozenset({"command", "file_inspection", "candidate_check"})
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_INSPECT_BYTES = 5 * 1024 * 1024
_COMMAND_KEYS: frozenset[str] = frozenset({"kind", "argv", "exit_code", "observed"})
_FILE_INSPECTION_KEYS: frozenset[str] = frozenset({"kind", "path", "line", "sha256", "observed"})
_FILE_INSPECTION_INPUT_KEYS: frozenset[str] = frozenset({"kind", "path", "line", "observed"})
_CANDIDATE_CHECK_KEYS: frozenset[str] = frozenset({"kind", "candidate_id", "observed"})


def is_strict_int(val: Any) -> TypeGuard[int]:
    return isinstance(val, int) and not isinstance(val, bool)


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def parse_host_evidence_json(raw: str) -> dict[str, Any]:
    """Parse CLI --host-evidence strictly as a JSON object; reject free-text prose."""
    if not isinstance(raw, str) or not raw.strip():
        raise CouncilInputError(
            "host_evidence must be a JSON object with kind in ('candidate_check', 'command', 'file_inspection')"
        )
    try:
        return parse_strict_json_object(raw, context="--host-evidence")
    except ProviderProtocolError as exc:
        raise CouncilInputError(
            "host_evidence must be a strict JSON object with kind in "
            "('candidate_check', 'command', 'file_inspection'); free-text prose is rejected"
        ) from exc


def _validate_command_evidence(ev: dict[str, Any]) -> tuple[bool, str, dict[str, Any] | None]:
    if set(ev) != _COMMAND_KEYS:
        return False, "command host_evidence requires exact keys: kind, argv, exit_code, observed", None
    argv = ev.get("argv")
    if not isinstance(argv, list) or not argv:
        return False, "command host_evidence requires non-empty argv list", None
    for tok in argv:
        if not isinstance(tok, str) or _has_control_chars(tok):
            return False, "command argv entries must be strings without control characters", None
    exe = argv[0]
    if not exe.strip() or exe != exe.strip() or any(ch.isspace() for ch in exe) or exe.startswith("-"):
        return False, "command argv[0] must be a single executable token without whitespace", None
    exit_code = ev.get("exit_code")
    if not is_strict_int(exit_code) or not (-128 <= exit_code <= 255):
        return False, "command host_evidence requires integer exit_code between -128 and 255", None
    observed = ev.get("observed")
    if not isinstance(observed, str) or not observed.strip():
        return False, "command host_evidence requires non-empty observed output", None
    return True, "", {"kind": "command", "argv": list(argv), "exit_code": exit_code, "observed": observed.strip()}


def _read_repo_file_checked(repo_root: Path, rel_path: str) -> tuple[bytes | None, str | None]:
    real_repo = Path(os.path.realpath(str(repo_root)))
    cur = real_repo
    for part in Path(rel_path).parts:
        cur = cur / part
        if cur.is_symlink():
            return None, f"inspected path {rel_path!r} traverses a symlink"
    real_target = Path(os.path.realpath(str(cur)))
    if real_target == real_repo or not real_target.is_relative_to(real_repo):
        return None, f"inspected path {rel_path!r} escapes repo_root"
    flags = (
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(cur, flags)
    except OSError:
        return None, f"inspected file {rel_path!r} does not exist or cannot be opened in repo_root"
    fh = None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, f"inspected path {rel_path!r} is not a regular file"
        if st.st_size == 0 or st.st_size > _MAX_INSPECT_BYTES:
            return None, f"inspected file {rel_path!r} must be non-empty and <= {_MAX_INSPECT_BYTES} bytes"
        fh = os.fdopen(fd, "rb")
    finally:
        if fh is None:
            os.close(fd)
    with fh:
        raw = fh.read(_MAX_INSPECT_BYTES + 1)
    if not raw or len(raw) > _MAX_INSPECT_BYTES:
        return None, f"inspected file {rel_path!r} size out of bounds"
    return raw, None


def _validate_file_inspection_evidence(
    ev: dict[str, Any], *, repo_root: Path | None,
) -> tuple[bool, str, dict[str, Any] | None]:
    keys = set(ev)
    allowed = (keys in (_FILE_INSPECTION_KEYS, _FILE_INSPECTION_INPUT_KEYS)) if repo_root is not None else (keys == _FILE_INSPECTION_KEYS)
    if not allowed:
        return False, "file_inspection host_evidence requires keys: kind, path, line, sha256, observed", None
    raw_path = ev.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip() or _has_control_chars(raw_path) or "\\" in raw_path:
        return False, "file_inspection path must be a non-empty relative path string", None
    clean_path = raw_path.strip()
    path_obj = Path(clean_path)
    if path_obj.is_absolute() or ".." in path_obj.parts or not path_obj.parts or clean_path.endswith("/"):
        return False, "file_inspection path must be a safe relative path without '..'", None
    line = ev.get("line")
    if not is_strict_int(line) or line < 1:
        return False, "file_inspection line must be a positive integer", None
    observed = ev.get("observed")
    if not isinstance(observed, str) or not observed.strip():
        return False, "file_inspection host_evidence requires non-empty observed detail", None
    provided_sha = ev.get("sha256")
    if "sha256" in ev and (not isinstance(provided_sha, str) or not _SHA256_HEX_RE.fullmatch(provided_sha)):
        return False, "file_inspection sha256 must be a 64-character lowercase hex digest", None
    if repo_root is not None:
        raw_bytes, err = _read_repo_file_checked(repo_root, clean_path)
        if raw_bytes is None:
            return False, err or "could not inspect file", None
        if line > len(raw_bytes.splitlines()):
            return False, f"file_inspection line {line} exceeds file line count", None
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if provided_sha is not None and provided_sha != actual_sha:
            return False, "file_inspection sha256 does not match file bytes on disk", None
        final_sha = actual_sha
    else:
        if not isinstance(provided_sha, str):
            return False, "file_inspection sha256 must be a 64-character lowercase hex digest", None
        final_sha = provided_sha
    return True, "", {
        "kind": "file_inspection", "path": clean_path, "line": line,
        "sha256": final_sha, "observed": observed.strip(),
    }


def _validate_candidate_check_evidence(
    ev: dict[str, Any], *, candidates: list[Any] | None,
) -> tuple[bool, str, dict[str, Any] | None]:
    if set(ev) != _CANDIDATE_CHECK_KEYS:
        return False, "candidate_check host_evidence requires exact keys: kind, candidate_id, observed", None
    raw_cid = ev.get("candidate_id")
    if not isinstance(raw_cid, str) or not raw_cid.strip():
        return False, "candidate_check requires non-empty candidate_id", None
    cid = raw_cid.strip()
    observed = ev.get("observed")
    if not isinstance(observed, str) or not observed.strip():
        return False, "candidate_check requires non-empty observed detail", None
    if not isinstance(candidates, list):
        return False, "candidate_check requires room candidate ledger for verification", None
    verified = any(
        isinstance(c, dict)
        and c.get("candidate_id") == cid
        and c.get("status") == "staged_verified"
        and c.get("host_check_verified") is True
        for c in candidates
    )
    if not verified:
        return False, f"candidate_id {cid!r} is not a host-verified staged candidate in this room", None
    return True, "", {"kind": "candidate_check", "candidate_id": cid, "observed": observed.strip()}


def check_host_evidence(
    host_evidence: Any,
    *,
    repo_root: Path | None = None,
    candidates: list[Any] | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Fail-closed structural check: accept only typed host verification records, never prose."""
    if not isinstance(host_evidence, dict):
        return (
            False,
            "host_evidence must be a structured verification object with kind in "
            "('candidate_check', 'command', 'file_inspection'); free-text prose or guest agreement cannot verify a change",
            None,
        )
    kind = host_evidence.get("kind")
    if not isinstance(kind, str) or kind not in VALID_EVIDENCE_KINDS:
        return (
            False,
            f"invalid host_evidence kind {kind!r}; expected one of: {', '.join(sorted(VALID_EVIDENCE_KINDS))}",
            None,
        )
    if kind == "command":
        return _validate_command_evidence(host_evidence)
    if kind == "file_inspection":
        return _validate_file_inspection_evidence(host_evidence, repo_root=repo_root)
    return _validate_candidate_check_evidence(host_evidence, candidates=candidates)


def validate_host_evidence(
    outcome: str,
    host_evidence: dict[str, Any] | None,
    *,
    repo_root: Path | None = None,
    candidates: list[Any] | None = None,
) -> dict[str, Any] | None:
    """Validate structured host verification evidence (mandatory for 'changed', strict if provided)."""
    if not isinstance(outcome, str) or outcome.strip().lower() not in VALID_OUTCOMES:
        raise CouncilInputError(
            f"invalid outcome {outcome!r}; expected one of: {', '.join(sorted(VALID_OUTCOMES))}"
        )
    norm = outcome.strip().lower()
    if norm == "changed":
        ok, msg, normalized = check_host_evidence(host_evidence, repo_root=repo_root, candidates=candidates)
        if not ok or normalized is None:
            raise CouncilInputError(msg)
        return normalized
    if host_evidence is None:
        return None
    ok, msg, normalized = check_host_evidence(host_evidence, repo_root=repo_root, candidates=candidates)
    if not ok or normalized is None:
        raise CouncilInputError(msg)
    return normalized
