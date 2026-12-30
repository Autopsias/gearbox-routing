#!/usr/bin/env python3
"""Isolated candidate build, validation, diffing, and staging for /council (S03).

Standard-library only. Starts a fresh restricted build conversation linked to a room
without touching any guest's discussion session ID or independent answers. Validates
all structured outputs and source hashes before staging complete files in a private,
newly created 0700 directory outside the project. Never executes guest commands or
applies, commits, or pushes changes automatically.
"""
from __future__ import annotations

import contextlib
import copy
import os
import secrets
import shutil
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from candidate_validate import (  # noqa: E402
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_TOTAL_BYTES,
    CandidateFile,
    CandidateValidationError,
    SourceFileSnapshot,
    compute_candidate_diffs,
    compute_scope_digest,
    parse_candidate_response,
    read_private_file_bytes_under_root,
    render_build_request,
    safe_utf8_text,
    sha256_bytes,
    snapshot_allowed_files,
    validate_brief_text,
    validate_max_file_bytes,
    validate_scope_digest,
    verify_source_hashes_unchanged,
)
from proc_runner import private_temp_dir  # noqa: E402
from providers import (  # noqa: E402
    DEFAULT_EFFORTS,
    DEFAULT_MAX_OUTPUT_BYTES,
    DEFAULT_MODELS,
    DEFAULT_TIMEOUT_S,
    SUPPORTED_GUESTS,
    CouncilInputError,
    GuestResult,
    GuestSpec,
    PrivacyConfig,
    PrivacyGateError,
    invoke_prepared_guest,
    validate_guest_effort,
    validate_guest_model,
    validate_privacy_config,
)
from resume import (  # noqa: E402
    assert_project_alias,
    prepare_room_plans,
    resolved_gemini_projects,
)
from room import (  # noqa: E402
    RoomError,
    _ensure_private_dir,
    _room_dir_for,
    assert_no_pending_call,
    begin_guest_call,
    canonical_guest_ws,
    load_or_create_room_locked,
    resolve_private_state_root,
    sha256_text,
    state_lock,
    validate_room_id,
    write_room_json_atomic,
)

HostCheckFn = Callable[
    [Path, dict[str, CandidateFile], dict[str, SourceFileSnapshot]],
    tuple[bool, str],
]


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _normalize_build_target(
    guest: Any, model: str | None, effort: str | None,
) -> tuple[str, str, str]:
    if not isinstance(guest, str) or guest.strip().lower() not in SUPPORTED_GUESTS:
        raise CouncilInputError(
            f"unsupported build guest {guest!r}; supported guests: {', '.join(SUPPORTED_GUESTS)}"
        )
    norm_guest = guest.strip().lower()
    norm_model = validate_guest_model(norm_guest, model or DEFAULT_MODELS[norm_guest])
    norm_effort = validate_guest_effort(norm_guest, effort or DEFAULT_EFFORTS[norm_guest])
    return norm_guest, norm_model, norm_effort


def preview_build_scope(
    room_id: str,
    repo_root: Path,
    guest: str,
    brief: str,
    allowed_files: list[str] | tuple[str, ...],
    privacy: PrivacyConfig,
    *,
    state_root: Path | None = None,
    model: str | None = None,
    effort: str | None = None,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, Any]:
    """Validate and display the proposed build scope and source hashes with 0 provider calls."""
    clean_id = validate_room_id(room_id)
    validate_privacy_config(privacy)
    norm_guest, norm_model, norm_effort = _normalize_build_target(guest, model, effort)
    clean_brief = validate_brief_text(brief)
    cap = validate_max_file_bytes(max_file_bytes)
    real_repo, _ = resolve_private_state_root(repo_root, state_root, create=False)
    assert_project_alias(repo_root, str(real_repo), privacy, [norm_guest])
    snapshots = snapshot_allowed_files(real_repo, allowed_files, max_file_bytes=cap, max_total_bytes=max_total_bytes)
    source_hashes = {s.rel_path: s.sha256 for s in snapshots.values()}
    scope_digest = compute_scope_digest(
        room_id=clean_id, project_root=str(real_repo), guest=norm_guest,
        requested_model=norm_model, effort=norm_effort, brief=clean_brief, source_hashes=source_hashes,
    )

    return {
        "mode": "build_preview", "status": "preview", "room_id": clean_id, "project_root": str(real_repo),
        "guest": norm_guest, "requested_model": norm_model, "effort": norm_effort,
        "brief_sha256": sha256_text(clean_brief)[:16], "brief_length_chars": len(clean_brief),
        "allowed_files": [{"path": s.rel_path, "size_bytes": s.size_bytes, "sha256": s.sha256} for s in snapshots.values()],
        "source_hashes": source_hashes, "scope_digest": scope_digest,
        "staging_policy": {
            "staging_location": "private newly created 0700 directory outside project",
            "project_files_modified": False, "executes_guest_commands": False,
            "auto_apply": False, "auto_commit": False, "auto_push": False,
        },
        "providers_called": 0, "can_grant_permission": False,
        "note": (
            "Scope preview only; pass --confirm-build --scope-digest <scope_digest> "
            "(with --approve-brief and --payload-clearance NON_CONFIDENTIAL_OK) to run the restricted build."
        ),
    }


def _is_private_dir(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return not stat.S_ISLNK(st.st_mode) and stat.S_ISDIR(st.st_mode) and (st.st_mode & 0o077) == 0


def _write_private_staged_file(files_dir: Path, rel_path: str, content: str) -> Path:
    parts = rel_path.split("/")
    cur = files_dir
    for part in parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            raise PrivacyGateError(f"refusing symlink in staging directory: {cur}")
        if not cur.exists():
            os.mkdir(cur, 0o700)
            os.chmod(cur, 0o700)
        if not _is_private_dir(cur):
            raise PrivacyGateError(f"unsafe staging subdirectory: {cur}")
    resolved_root = files_dir.resolve()
    resolved_target = (resolved_root / rel_path).resolve()
    if not resolved_target.is_relative_to(resolved_root) or resolved_target == resolved_root:
        raise PrivacyGateError(f"staged file path escaped staging directory: {rel_path!r}")
    payload = content.encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(resolved_target, flags, 0o600)  # single-writer: newly created private candidate staging dir
    try:
        view, written = memoryview(payload), 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError(f"short write staging {rel_path!r}")
            written += n
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        with contextlib.suppress(OSError):
            resolved_target.unlink()
        raise
    os.close(fd)
    return resolved_target


def _stage_candidate_files(
    room_dir: Path, candidate_id: str, real_repo: Path, parsed_files: dict[str, CandidateFile],
) -> tuple[Path, Path]:
    """Create a fresh 0700 staging directory outside real_repo and write all validated files atomically."""
    candidates_root = _ensure_private_dir(room_dir / "candidates")
    cand_dir = candidates_root / candidate_id
    if cand_dir.exists() or cand_dir.is_symlink():
        raise PrivacyGateError(f"candidate staging path already exists: {candidate_id!r}")
    os.mkdir(cand_dir, 0o700)
    os.chmod(cand_dir, 0o700)
    try:
        real_cand = Path(os.path.realpath(str(cand_dir)))
        if real_cand == real_repo or real_cand.is_relative_to(real_repo) or real_repo.is_relative_to(real_cand):
            raise PrivacyGateError("candidate staging directory must be strictly outside project root")
        files_dir = cand_dir / "files"
        os.mkdir(files_dir, 0o700)
        os.chmod(files_dir, 0o700)
        for rel, cf in parsed_files.items():
            _write_private_staged_file(files_dir, rel, cf.content)
        return cand_dir, Path(os.path.realpath(str(files_dir)))
    except BaseException:
        shutil.rmtree(cand_dir, ignore_errors=True)
        raise


def _verify_staged_file(staging_dir: Path, rel: str, expected: CandidateFile) -> str | None:
    try:
        raw = read_private_file_bytes_under_root(staging_dir, rel)
    except CandidateValidationError as exc:
        return str(exc)
    if sha256_bytes(raw) != expected.sha256:
        return f"staged file digest mismatch: {rel}"
    return None


def _verify_staged_tree(staging_dir: Path, parsed_files: dict[str, CandidateFile]) -> tuple[bool, str]:
    if not _is_private_dir(staging_dir):
        return False, "unsafe staging root mode/type"
    expected_dirs = {"/".join(rel.split("/")[:i]) for rel in parsed_files for i in range(1, rel.count("/") + 1)}
    found: set[str] = set()
    for root, dirs, files in os.walk(staging_dir, followlinks=False):
        root_p = Path(root)
        for d in dirs:
            dp = root_p / d
            rel_d = dp.relative_to(staging_dir).as_posix()
            if not _is_private_dir(dp) or rel_d not in expected_dirs:
                return False, f"unexpected or unsafe staging directory: {rel_d}"
        for f in files:
            rel = (root_p / f).relative_to(staging_dir).as_posix()
            found.add(rel)
            if rel not in parsed_files:
                return False, f"unexpected extra file in staging: {rel}"
            if (err := _verify_staged_file(staging_dir, rel, parsed_files[rel])):
                return False, err
    if found != set(parsed_files):
        return False, "staged file set does not match validated candidate files"
    return True, f"verified {len(found)} staged file(s) with 0600 mode and exact SHA-256"


def _append_integrity_checks(
    checks: list[dict[str, Any]],
    real_repo: Path,
    staging_dir: Path,
    snapshots: dict[str, SourceFileSnapshot],
    parsed_files: dict[str, CandidateFile],
    *,
    max_file_bytes: int,
    prefix: str = "",
) -> bool:
    tree_ok, tree_detail = _verify_staged_tree(staging_dir, parsed_files)
    checks.append({"name": f"{prefix}staged_tree_integrity", "passed": tree_ok, "detail": tree_detail})
    try:
        verify_source_hashes_unchanged(real_repo, snapshots, max_file_bytes=max_file_bytes)
        src_ok = True
        checks.append({"name": f"{prefix}project_originals_unchanged", "passed": True, "detail": "all approved source hashes match"})
    except CandidateValidationError as exc:
        src_ok = False
        checks.append({"name": f"{prefix}project_originals_unchanged", "passed": False, "detail": str(exc)})
    return tree_ok and src_ok


def _run_host_checks(
    real_repo: Path, staging_dir: Path, snapshots: dict[str, SourceFileSnapshot],
    parsed_files: dict[str, CandidateFile], *, max_file_bytes: int, host_check: HostCheckFn | None,
) -> tuple[bool, bool, list[dict[str, Any]]]:
    checks: list[dict[str, Any]] = []
    pre_ok = _append_integrity_checks(
        checks, real_repo, staging_dir, snapshots, parsed_files, max_file_bytes=max_file_bytes,
    )
    if host_check is not None and pre_ok:
        try:
            raw_verdict: Any = host_check(staging_dir, dict(parsed_files), dict(snapshots))
            if (
                not isinstance(raw_verdict, tuple) or len(raw_verdict) != 2
                or not isinstance(raw_verdict[0], bool) or not isinstance(raw_verdict[1], str)
            ):
                checks.append({
                    "name": "host_deterministic_check", "passed": False,
                    "detail": f"malformed host_check verdict: expected (bool, str), got {type(raw_verdict).__name__}",
                })
            else:
                custom_ok, custom_detail = raw_verdict
                try:
                    custom_detail.encode("utf-8")
                except UnicodeEncodeError:
                    checks.append({"name": "host_deterministic_check", "passed": False, "detail": "malformed host_check verdict: detail is not valid UTF-8"})
                else:
                    checks.append({"name": "host_deterministic_check", "passed": custom_ok is True, "detail": custom_detail})
        except Exception as exc:  # noqa: BLE001 — fail closed on host check exceptions
            checks.append({"name": "host_deterministic_check", "passed": False, "detail": safe_utf8_text(f"{type(exc).__name__}: {exc}") or "host_check exception"})
        _append_integrity_checks(
            checks, real_repo, staging_dir, snapshots, parsed_files, max_file_bytes=max_file_bytes, prefix="post_check_",
        )
    all_ok = all(c["passed"] is True for c in checks)
    host_verified = host_check is not None and all_ok and any(c["name"] == "host_deterministic_check" and c["passed"] is True for c in checks)
    return all_ok, host_verified, checks


def _build_candidate_record(
    *, candidate_id: str, room_id: str, guest: str, requested_model: str, result: GuestResult,
    brief_sha256: str, snapshots: dict[str, SourceFileSnapshot], status: str, summary: str = "",
    staging_dir: Path | None = None, parsed_files: dict[str, CandidateFile] | None = None,
    diffs: dict[str, str] | None = None, host_checks: list[dict[str, Any]] | None = None,
    host_check_verified: bool = False, error_kind: str | None = None, error: str | None = None,
) -> dict[str, Any]:
    return {
        "candidate_id": candidate_id, "room_id": room_id, "timestamp": _utc_now(),
        "guest": guest, "requested_model": requested_model,
        "actual_model": safe_utf8_text(result.actual_model),
        "model_verified": result.model_verified is True,
        "build_session_id": safe_utf8_text(result.session_id),
        "brief_sha256": brief_sha256,
        "allowed_files": list(snapshots.keys()),
        "source_hashes": {rel: snap.sha256 for rel, snap in snapshots.items()},
        "status": status, "host_check_verified": host_check_verified is True,
        "summary": summary,
        "staging_dir": str(staging_dir) if staging_dir is not None else None,
        "staged_files": {
            rel: {"sha256": cf.sha256, "size_bytes": cf.size_bytes}
            for rel, cf in (parsed_files or {}).items()
        },
        "diffs": dict(diffs or {}), "host_checks": list(host_checks or []),
        "applied": False,
        "error_kind": safe_utf8_text(error_kind),
        "error": safe_utf8_text(error),
    }


def _validate_and_stage_result(
    *, candidate_id: str, clean_id: str, norm_guest: str, norm_model: str, result: GuestResult,
    brief_sha: str, snapshots: dict[str, SourceFileSnapshot], room_dir: Path, bound_repo: Path,
    max_file_bytes: int, max_total_bytes: int, host_check: HostCheckFn | None,
) -> tuple[dict[str, Any], Path | None]:
    if result.status != "ok" or result.model_verified is not True or not isinstance(result.answer, str):
        return _build_candidate_record(
            candidate_id=candidate_id, room_id=clean_id, guest=norm_guest, requested_model=norm_model,
            result=result, brief_sha256=brief_sha, snapshots=snapshots, status="error",
            error_kind=result.error_kind or "guest_error", error=result.error or "guest build call failed",
        ), None
    try:
        summary, parsed_files = parse_candidate_response(
            result.answer, allowed_files=tuple(snapshots.keys()),
            max_file_bytes=max_file_bytes, max_total_bytes=max_total_bytes,
        )
        diffs = compute_candidate_diffs(snapshots, parsed_files)
        verify_source_hashes_unchanged(bound_repo, snapshots, max_file_bytes=max_file_bytes)
    except CandidateValidationError as exc:
        return _build_candidate_record(
            candidate_id=candidate_id, room_id=clean_id, guest=norm_guest, requested_model=norm_model,
            result=result, brief_sha256=brief_sha, snapshots=snapshots, status="rejected",
            error_kind=exc.error_kind, error=str(exc),
        ), None
    cand_dir, staging_dir = _stage_candidate_files(room_dir, candidate_id, bound_repo, parsed_files)
    checks_ok, host_verified, host_checks = _run_host_checks(
        bound_repo, staging_dir, snapshots, parsed_files, max_file_bytes=max_file_bytes, host_check=host_check,
    )
    if not checks_ok:
        shutil.rmtree(cand_dir, ignore_errors=True)
        failed_details = "; ".join(c["detail"] for c in host_checks if not c["passed"])
        return _build_candidate_record(
            candidate_id=candidate_id, room_id=clean_id, guest=norm_guest, requested_model=norm_model,
            result=result, brief_sha256=brief_sha, snapshots=snapshots, status="rejected",
            summary=summary, host_checks=host_checks, error_kind="host_check_failed", error=failed_details,
        ), None
    rec_status = "staged_verified" if host_verified else "staged_unverified"
    return _build_candidate_record(
        candidate_id=candidate_id, room_id=clean_id, guest=norm_guest, requested_model=norm_model,
        result=result, brief_sha256=brief_sha, snapshots=snapshots, status=rec_status,
        summary=summary, staging_dir=staging_dir, parsed_files=parsed_files, diffs=diffs,
        host_checks=host_checks, host_check_verified=host_verified,
    ), cand_dir


def _execute_build_locked(
    *, room_dir: Path, clean_id: str, repo_root: Path, real_repo: Path, norm_guest: str, norm_model: str,
    privacy: PrivacyConfig, plan: Any, build_prompt: str, brief_sha: str, actual_digest: str,
    snapshots: dict[str, SourceFileSnapshot], cap: int, max_total_bytes: int, host_check: HostCheckFn | None,
) -> dict[str, Any]:
    candidate_id = f"cand-{secrets.token_hex(6)}"
    with state_lock(room_dir):
        assert_project_alias(repo_root, str(real_repo), privacy, [norm_guest])
        state = load_or_create_room_locked(room_dir, clean_id, real_repo, create=True)
        bound_repo = Path(state["project_root"])
        assert_no_pending_call(state, norm_guest)
        existing = state["guests"].get(norm_guest)
        if isinstance(existing, dict) and existing.get("status") == "abandoned":
            raise RoomError(f"guest {norm_guest!r} was abandoned after reconciliation and cannot build")
        verify_source_hashes_unchanged(bound_repo, snapshots, max_file_bytes=cap)
        with private_temp_dir(
            f"council-build-{norm_guest}-", forbidden_roots=(bound_repo, real_repo), error_cls=PrivacyGateError,
        ) as build_ws:
            call_id = begin_guest_call(
                state, guest=norm_guest, kind="build", prompt=build_prompt,
                requested_model=norm_model, guest_dir=canonical_guest_ws(room_dir, norm_guest),
                expected_session_id=None,
            )
            write_room_json_atomic(room_dir, state)
            try:
                result = invoke_prepared_guest(plan, build_prompt, guest_dir=build_ws, repo_root=bound_repo)
            except PrivacyGateError:
                state["pending_calls"].pop(call_id, None)
                write_room_json_atomic(room_dir, state)
                raise
        record, cand_dir = _validate_and_stage_result(
            candidate_id=candidate_id, clean_id=clean_id, norm_guest=norm_guest, norm_model=norm_model,
            result=result, brief_sha=brief_sha, snapshots=snapshots, room_dir=room_dir, bound_repo=bound_repo,
            max_file_bytes=cap, max_total_bytes=max_total_bytes, host_check=host_check,
        )
        try:
            record["scope_digest"] = actual_digest
            state["pending_calls"].pop(call_id, None)
            state.setdefault("candidates", []).append(record)
            write_room_json_atomic(room_dir, state)
        except BaseException:
            if cand_dir is not None:
                shutil.rmtree(cand_dir, ignore_errors=True)
            raise
    return record


def build_candidate(
    room_id: str, repo_root: Path, guest: str, brief: str, allowed_files: list[str] | tuple[str, ...],
    privacy: PrivacyConfig, *, build_approved: bool = False, expected_scope_digest: str | None = None,
    state_root: Path | None = None, model: str | None = None, effort: str | None = None,
    executable: str | None = None, timeout_s: int = DEFAULT_TIMEOUT_S, max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES, max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    host_check: HostCheckFn | None = None,
) -> dict[str, Any]:
    """Run an isolated candidate build in a fresh restricted thread and stage validated files outside the project."""
    if not isinstance(build_approved, bool):
        raise CouncilInputError("build_approved must be a strict boolean")
    if build_approved is not True:
        return preview_build_scope(
            room_id, repo_root, guest, brief, allowed_files, privacy,
            state_root=state_root, model=model, effort=effort,
            max_file_bytes=max_file_bytes, max_total_bytes=max_total_bytes,
        )
    clean_id = validate_room_id(room_id)
    validate_privacy_config(privacy)
    norm_guest, norm_model, norm_effort = _normalize_build_target(guest, model, effort)
    clean_brief, cap = validate_brief_text(brief), validate_max_file_bytes(max_file_bytes)
    want_digest = validate_scope_digest(expected_scope_digest)
    real_repo = Path(os.path.realpath(str(repo_root)))
    assert_project_alias(repo_root, str(real_repo), privacy, [norm_guest])
    snapshots = snapshot_allowed_files(real_repo, allowed_files, max_file_bytes=cap, max_total_bytes=max_total_bytes)
    actual_digest = compute_scope_digest(
        room_id=clean_id, project_root=str(real_repo), guest=norm_guest,
        requested_model=norm_model, effort=norm_effort, brief=clean_brief,
        source_hashes={rel: snap.sha256 for rel, snap in snapshots.items()},
    )
    if actual_digest != want_digest:
        raise CandidateValidationError(
            "build scope or source hashes changed since preview; re-preview and confirm the updated scope_digest",
            error_kind="stale_scope",
        )
    build_prompt = render_build_request(clean_brief, snapshots)
    spec = GuestSpec(
        guest=norm_guest, model=norm_model, effort=norm_effort,
        timeout_s=timeout_s, max_output_bytes=max_output_bytes, executable=executable,
    )
    plan = prepare_room_plans(
        build_prompt, repo_root, real_repo, [spec], privacy, initial_gemini=resolved_gemini_projects(privacy),
    )[0]
    real_repo, real_state = resolve_private_state_root(real_repo, state_root, create=True)
    record = _execute_build_locked(
        room_dir=_room_dir_for(real_state, clean_id), clean_id=clean_id, repo_root=repo_root, real_repo=real_repo,
        norm_guest=norm_guest, norm_model=norm_model, privacy=privacy, plan=plan, build_prompt=build_prompt,
        brief_sha=sha256_text(clean_brief)[:16], actual_digest=actual_digest, snapshots=snapshots,
        cap=cap, max_total_bytes=max_total_bytes, host_check=host_check,
    )
    rec_status = record["status"]
    verif_map = {"staged_verified": "verified", "staged_unverified": "unverified", "rejected": "failed"}
    return {
        "mode": "build", "status": "ok" if rec_status == "staged_verified" else rec_status,
        "verification_status": verif_map.get(rec_status, "not_run"),
        "room_id": clean_id, "project_root": str(real_repo), "guest": norm_guest,
        "providers_called": 1, "can_grant_permission": False, "candidate": copy.deepcopy(record),
    }
