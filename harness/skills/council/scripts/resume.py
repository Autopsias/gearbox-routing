#!/usr/bin/env python3
"""Continuation/resume command builders and strict session-ID verification for /council.

Standard-library only. Reuses S01 closed-grammar parsers and privacy gates.
Never falls back to a fresh thread, never allows --last/--all/--continue/--fork-session,
and verifies the returned session_id matches the saved session_id exactly.
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from proc_runner import private_temp_dir, validate_empty_guest_dir  # noqa: E402

from protocol import (  # noqa: E402
    ProviderProtocolError,
    _require_safe_id,
    parse_agy_output,
    parse_claude_output,
    parse_codex_output,
    run_isolated_process,
)
from providers import (  # noqa: E402
    CouncilInputError,
    GuestResult,
    GuestSpec,
    PreparedGuest,
    PrivacyConfig,
    PrivacyGateError,
    UnsupportedModeError,
    _effective_deny_terms,
    _find_deny_term,
    _guest_error,
    _read_ssot_text,
    _redact_prompt,
    _verify_prepared_guest,
    build_agy_restricted_settings,
    prepare_dispatch_plans,
    validate_guest_spec,
)

_CLAUDE_FORBIDDEN_RESUME_FLAGS: frozenset[str] = frozenset({
    "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions",
    "--add-dir", "--no-session-persistence", "--continue", "-c",
    "--fork-session", "--allow-account-switch",
})
_CODEX_FORBIDDEN_RESUME_FLAGS: frozenset[str] = frozenset({
    "--dangerously-bypass-approvals-and-sandbox", "--dangerously-bypass-hook-trust",
    "--approve-for-me", "--trust", "--ephemeral", "--last", "--all",
    "--cloud", "--worktree", "workspace-write", "danger-full-access",
})
_AGY_FORBIDDEN_RESUME_FLAGS: frozenset[str] = frozenset({
    "--dangerously-skip-permissions", "--add-dir", "--remote-agent",
    "--continue", "-c", "--new-project",
})


def validate_guest_dir(
    guest_dir: Path, *, repo_root: Path | None = None, extra_repo_roots: tuple[Path, ...] = (),
) -> Path:
    """Verify a persistent guest working directory is real, owner-only, empty, and outside repo_root."""
    return validate_empty_guest_dir(
        guest_dir, repo_root=repo_root, extra_repo_roots=extra_repo_roots, error_cls=PrivacyGateError,
    )


def assert_project_alias(orig_repo: Path, expected_real_repo: str, privacy: PrivacyConfig, guests: list[str]) -> None:
    """Reject denied caller project paths and any symlink drift away from the room's bound project."""
    if not isinstance(orig_repo, Path):
        raise PrivacyGateError("project root must be a Path")
    deny = _effective_deny_terms(privacy, guests, _read_ssot_text())
    real_orig = os.path.realpath(str(orig_repo))
    for cand in (str(orig_repo), os.path.abspath(str(orig_repo)), real_orig):
        if (hit := _find_deny_term(cand, deny)):
            raise PrivacyGateError(f"project path matched confidential denylist term {hit!r}")
    if real_orig != expected_real_repo:
        raise PrivacyGateError("project root target changed; refusing approval across projects")


def resolved_gemini_projects(privacy: PrivacyConfig) -> tuple[str, ...]:
    """Resolve non-empty consumer Gemini-approved project paths once for a call."""
    return tuple(os.path.realpath(os.path.expanduser(e)) for e in privacy.gemini_approved_projects if e.strip())


def prepare_room_plans(
    message: str, orig_repo: Path, bound_repo: Path, specs: list[GuestSpec],
    privacy: PrivacyConfig, *, initial_gemini: tuple[str, ...] | None = None,
) -> list[PreparedGuest]:
    """Preflight against the room's exact canonical project root without re-resolving orig_repo."""
    expected = os.path.realpath(str(bound_repo))
    guests = [s.guest for s in specs]
    assert_project_alias(orig_repo, expected, privacy, guests)
    eff_privacy = privacy
    if initial_gemini is not None:
        current = set(resolved_gemini_projects(privacy))
        eff_privacy = replace(privacy, gemini_approved_projects=tuple(e for e in initial_gemini if e in current))
    plans = prepare_dispatch_plans(message, Path(expected), specs, eff_privacy)
    assert_project_alias(orig_repo, expected, privacy, guests)
    if any(p.approved_repo_root != expected for p in plans):
        raise PrivacyGateError("prepared plan project root does not match the room's bound project")
    return plans


def build_claude_resume_command(spec: GuestSpec, session_id: str) -> list[str]:
    clean = validate_guest_spec(spec)
    sid = _require_safe_id(session_id, "claude resume session_id")
    cmd = [
        clean.executable or "claude", "-p", "--resume", sid,
        "--model", clean.model, "--effort", clean.effort,
        "--restricted", "--tools", "", "--setting-sources", "", "--strict-mcp-config",
        "--disable-slash-commands", "--no-chrome", "--permission-prompts", "none",
        "--output-format", "json",
    ]
    if any(flag in cmd for flag in _CLAUDE_FORBIDDEN_RESUME_FLAGS):
        raise UnsupportedModeError("unsafe or non-exact Claude resume flags are forbidden")
    return cmd


def build_codex_resume_command(spec: GuestSpec, session_id: str, out_file: Path) -> list[str]:
    clean = validate_guest_spec(spec)
    sid = _require_safe_id(session_id, "codex resume session_id")
    cmd = [
        clean.executable or "codex", "exec", "resume",
        "-m", clean.model,
        "-c", f"model_reasoning_effort={clean.effort}",
        "-c", 'web_search="disabled"',
        "-c", 'sandbox_mode="read-only"',
        "--ignore-user-config", "--ignore-rules",
        "--disable", "shell_tool", "--disable", "unified_exec",
        "--disable", "apps", "--disable", "browser_use",
        "--disable", "computer_use", "--disable", "multi_agent",
        "--skip-git-repo-check", "--json", "-o", str(out_file),
        sid, "-",
    ]
    if any(flag in cmd for flag in _CODEX_FORBIDDEN_RESUME_FLAGS):
        raise UnsupportedModeError("unsafe or non-exact Codex resume flags are forbidden")
    return cmd


def build_agy_resume_command(spec: GuestSpec, session_id: str, settings_path: Path) -> list[str]:
    clean = validate_guest_spec(spec)
    sid = _require_safe_id(session_id, "agy resume session_id")
    cmd = [
        clean.executable or "agy", "--conversation", sid,
        "--sandbox", "--mode", "plan", "--disable-slash-commands",
        "--settings", str(settings_path), "--model", clean.model, "--effort", clean.effort,
        "--print-timeout", f"{clean.timeout_s}s",
        "--input-format", "stream-json", "--output-format", "stream-json", "-p", "",
    ]
    if any(flag in cmd for flag in _AGY_FORBIDDEN_RESUME_FLAGS) or any(
        cmd[i] == "--mode" and cmd[i + 1] != "plan" for i in range(len(cmd) - 1)
    ):
        raise UnsupportedModeError("unsafe or non-exact agy resume flags are forbidden")
    return cmd


def _assert_closed_resume_argv(
    spec: GuestSpec,
    cmd: list[str],
    session_id: str,
    *,
    out_file: Path | None = None,
    settings_path: Path | None = None,
) -> None:
    """Verify resume argv matches the closed per-guest grammar so prompt text cannot enter argv."""
    ok = (
        (spec.guest == "claude" and cmd == build_claude_resume_command(spec, session_id) and "--resume" in cmd)
        or (
            spec.guest == "codex"
            and out_file is not None
            and cmd == build_codex_resume_command(spec, session_id, out_file)
            and cmd[-2:] == [session_id, "-"]
        )
        or (
            spec.guest == "gemini"
            and settings_path is not None
            and cmd == build_agy_resume_command(spec, session_id, settings_path)
            and cmd[cmd.index("-p") + 1] == ""
        )
    )
    if not ok:
        raise PrivacyGateError("resume command argv violated closed no-prompt contract")


def _execute_resumed_and_parse(
    plan: PreparedGuest,
    cmd: list[str],
    message: str,
    ws_path: Path,
    expected_session_id: str,
    *,
    parse_fn: Any,
    resume_builder: Any,
    out_file: Path | None = None,
    settings_path: Path | None = None,
    safe_tmp_dir: Path | None = None,
) -> GuestResult:
    spec, t0 = plan.spec, time.monotonic()
    _assert_closed_resume_argv(spec, cmd, expected_session_id, out_file=out_file, settings_path=settings_path)
    try:
        rc, stdout, stderr = run_isolated_process(
            cmd, stdin_text=plan.outgoing_payload, cwd=ws_path,
            timeout_s=spec.timeout_s, max_output_bytes=spec.max_output_bytes, safe_tmp_dir=safe_tmp_dir,
        )
        if rc != 0:
            return _guest_error(
                plan, time.monotonic() - t0, "nonzero_exit",
                f"{spec.guest} resume exited with code {rc}: {_redact_prompt(stderr, message)[:200]}",
            )
        reply, sid, actual_model, verified = parse_fn(stdout)
        if verified is not True or not isinstance(reply, str) or not reply.strip():
            raise ProviderProtocolError(f"{spec.guest} resume parser returned unverified or empty reply")
        if sid != expected_session_id:
            return _guest_error(
                plan, time.monotonic() - t0, "session_id_mismatch",
                f"{spec.guest} returned session_id {sid!r} instead of expected {expected_session_id!r}; fresh thread rejected",
            )
    except TimeoutError as exc:
        return _guest_error(plan, time.monotonic() - t0, "timeout", str(exc))
    except (ProviderProtocolError, OSError) as exc:
        kind = "protocol_error" if isinstance(exc, ProviderProtocolError) else "exec_error"
        return _guest_error(plan, time.monotonic() - t0, kind, _redact_prompt(str(exc), message))
    return GuestResult(
        guest=spec.guest, status="ok", requested_model=spec.model, actual_model=actual_model,
        model_verified=verified, answer=reply, session_id=sid, resume_command=resume_builder(sid),
        input_transport=plan.input_transport, isolation=plan.isolation, limitations=[],
        can_grant_permission=False, elapsed_s=round(time.monotonic() - t0, 3),
    )


def invoke_resumed_guest(
    plan: PreparedGuest,
    message: str,
    *,
    expected_session_id: str,
    guest_dir: Path,
    repo_root: Path | None = None,
) -> GuestResult:
    """Resume one guest in its saved isolated guest_dir with exact session_id verification."""
    if not isinstance(repo_root, Path):
        raise PrivacyGateError("invoke_resumed_guest requires the room's bound repo_root Path")
    verified_agy_json = _verify_prepared_guest(plan, message, repo_root=repo_root)
    try:
        clean_sid = _require_safe_id(expected_session_id, f"{plan.spec.guest} expected session_id")
    except ProviderProtocolError as exc:
        raise CouncilInputError(str(exc)) from exc
    extra_roots = (Path(plan.approved_repo_root),) if plan.approved_repo_root else ()
    ws_path = validate_guest_dir(guest_dir, repo_root=repo_root, extra_repo_roots=extra_roots)
    forbidden = (repo_root, *extra_roots)
    spec, t0 = plan.spec, time.monotonic()
    try:
        with private_temp_dir("council-env-tmp-", forbidden_roots=forbidden, error_cls=PrivacyGateError) as env_tmp:
            if spec.guest == "claude":
                cmd = build_claude_resume_command(spec, clean_sid)
                return _execute_resumed_and_parse(
                    plan, cmd, message, ws_path, clean_sid, safe_tmp_dir=env_tmp,
                    parse_fn=lambda out: parse_claude_output(out, spec.model),
                    resume_builder=lambda sid: [spec.executable or "claude", "-p", "--resume", sid],
                )
            if spec.guest == "codex":
                with private_temp_dir("council-codex-resume-meta-", forbidden_roots=forbidden, error_cls=PrivacyGateError) as meta:
                    out_file = meta / "last_message.txt"
                    cmd = build_codex_resume_command(spec, clean_sid, out_file)
                    return _execute_resumed_and_parse(
                        plan, cmd, message, ws_path, clean_sid, out_file=out_file, safe_tmp_dir=env_tmp,
                        parse_fn=lambda out: parse_codex_output(out, out_file, spec.model, max_output_bytes=spec.max_output_bytes),
                        resume_builder=lambda sid: [spec.executable or "codex", "exec", "resume", sid],
                    )
            if spec.guest == "gemini":
                settings_json = verified_agy_json or json.dumps(build_agy_restricted_settings(), sort_keys=True)
                with private_temp_dir("council-agy-resume-cfg-", forbidden_roots=forbidden, error_cls=PrivacyGateError) as cfg:
                    settings_path = cfg / "restricted-settings.json"
                    settings_path.write_text(settings_json, encoding="utf-8")  # single-writer: private per-call tempdir
                    cmd = build_agy_resume_command(spec, clean_sid, settings_path)
                    return _execute_resumed_and_parse(
                        plan, cmd, message, ws_path, clean_sid, settings_path=settings_path, safe_tmp_dir=env_tmp,
                        parse_fn=lambda out: parse_agy_output(out, spec.model),
                        resume_builder=lambda sid: [spec.executable or "agy", "--conversation", sid],
                    )
    except Exception as exc:  # noqa: BLE001 — isolate per-guest runtime failures
        return _guest_error(plan, time.monotonic() - t0, "exec_error", f"{type(exc).__name__}: {_redact_prompt(str(exc), message)}")
    raise CouncilInputError(f"unsupported guest: {spec.guest!r}")
