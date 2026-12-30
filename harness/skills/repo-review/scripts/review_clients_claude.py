#!/usr/bin/env python3
"""review_clients_claude.py — Claude (`anthropic`) and GLM (`zai`) adapter for /repo-review.

Stdlib-only. Keeps Anthropic direct and GLM profile boundaries strictly separate,
explicitly sets CLAUDE_CODE_EFFORT_LEVEL=<chosen_level> in the child environment
so profile settings.json env entries cannot silently override --effort, preserves
OAuth/keychain refresh without mutating permanent settings.json, and restricts
headless `claude -p` to `--tools Read --allowedTools Read` against a private
read-only input directory.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, Mapping

import review_cli_discovery as rcd
import review_clients_exec as rce
import review_clients_types as rct
import review_io as rio
import review_models as rm
import review_packet_approvals as rpa
import review_packet_fs as rpf
import review_packet_types as rpt
import review_routing_parser as rrp

_CLAUDE_DISALLOWED_TOOLS = (
    "Bash,Edit,Write,NotebookEdit,WebFetch,WebSearch,Agent,Task,Skill"
)
_GLM_TOKEN_ENV_KEYS: Mapping[str, str] = {
    "opus": "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "sonnet": "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "haiku": "ANTHROPIC_DEFAULT_HAIKU_MODEL",
}


def _is_inside_dir(candidate: str, root: str) -> bool:
    return candidate == root or candidate.startswith(root + os.sep)


def _validate_profile_dir(raw_dir: str | None, target_root: Path) -> tuple[str | None, str | None]:
    if not raw_dir or not os.path.isabs(raw_dir):
        return None, "invalid_profile_dir: config directory must be an absolute path"
    if not os.path.exists(raw_dir):
        return None, "invalid_profile_dir: config directory does not exist"
    real_dir = os.path.realpath(raw_dir)
    try:
        st = os.stat(real_dir)
    except OSError:
        return None, "invalid_profile_dir: config directory unreadable"
    if not stat.S_ISDIR(st.st_mode):
        return None, "invalid_profile_dir: config directory is not a directory"
    if st.st_mode & stat.S_IWOTH:
        return None, "invalid_profile_dir: config directory cannot be world-writable"
    real_target = os.path.realpath(str(target_root))
    if _is_inside_dir(real_dir, real_target):
        return None, "invalid_profile_dir: config directory cannot be inside target repository"
    if rio._git_root_for(real_dir) is not None:
        return None, "invalid_profile_dir: config directory cannot be inside a git checkout"
    return real_dir, None


def _load_live_glm_route(
    glm_dir: str,
    glm_profile: rcd.GlmProfile,
    parent_env: Mapping[str, str] | None = None,
) -> tuple[Mapping[str, str] | None, str | None, str | None]:
    """Re-verify the live GLM route from its authoritative source; never fall back to cache."""
    if glm_profile.source == "credential_free_glm_profile":
        glm_file = Path(glm_dir) / rcd._GLM_PROFILE_FILENAME
        disk_map, disk_fixed = rcd._read_credential_free_glm_file(glm_file)
        if not disk_map:
            return None, None, "glm_profile_stale: glm-models.json missing or empty in config_dir"
        if disk_fixed == rrp.INVALID_CEILING:
            return None, None, "glm_profile_stale: invalid fixed_effort in glm-models.json"
        return disk_map, disk_fixed, None
    if glm_profile.source == "process_env":
        cur_env = os.environ if parent_env is None else parent_env
        live = rcd._glm_from_process_env(cur_env)
        if live is None or not live.configured or not live.token_to_wire:
            return None, None, "glm_profile_stale: process_env GLM configuration missing or inactive"
        if not live.config_dir or os.path.realpath(live.config_dir) != glm_dir:
            return None, None, "glm_profile_stale: process_env CLAUDE_CONFIG_DIR does not match profile"
        if live.fixed_effort == rrp.INVALID_CEILING:
            return None, None, "glm_profile_stale: invalid CLAUDE_CODE_EFFORT_LEVEL in process_env"
        return live.token_to_wire, live.fixed_effort, None
    return (
        None,
        None,
        f"glm_profile_unverified_source: unsupported GLM profile source '{glm_profile.source}'",
    )


def _resolve_glm_route(
    entry: rm.ModelEntry,
    thinking_level: str,
    glm_profile: rcd.GlmProfile | None,
    target_root: Path,
    claude_config_dir: Path | str | None,
    parent_env: Mapping[str, str] | None = None,
) -> tuple[str | None, str | None, tuple[str, ...], dict[str, str], str | None]:
    """Return (cli_model_arg, glm_config_dir, accepted_ids, model_env, error) for zai/GLM."""
    if glm_profile is None or not glm_profile.configured:
        return None, None, (), {}, "glm_profile_unconfigured: explicit local GLM route required"
    glm_dir, dir_err = _validate_profile_dir(glm_profile.config_dir, target_root)
    if glm_dir is None:
        return None, None, (), {}, f"glm_profile_invalid: {dir_err or 'missing config_dir'}"
    default_claude = os.path.realpath(str(Path.home() / ".claude"))
    if glm_dir == default_claude:
        return None, None, (), {}, "glm_boundary_violation: GLM config_dir cannot equal default ~/.claude"
    if claude_config_dir is not None and glm_dir == os.path.realpath(str(claude_config_dir)):
        return None, None, (), {}, "glm_boundary_violation: GLM config_dir cannot equal Anthropic config_dir"

    live_map, live_fixed, live_err = _load_live_glm_route(glm_dir, glm_profile, parent_env=parent_env)
    if live_err is not None or live_map is None:
        return None, None, (), {}, live_err or "glm_profile_stale"

    for fixed_val in (glm_profile.fixed_effort, live_fixed):
        if fixed_val is not None and fixed_val != thinking_level:
            return (
                None, None, (), {},
                f"fixed_level_mismatch: GLM profile is fixed at '{fixed_val}', "
                f"cannot run at '{thinking_level}'",
            )

    accepted = {entry.canonical_model_id, *entry.aliases}
    matched_tok: str | None = None
    matched_wire: str | None = None
    for tok, wire_id in live_map.items():
        if wire_id in accepted:
            matched_tok, matched_wire = tok, wire_id
            break
    if matched_tok is None or matched_wire is None:
        return (
            None, None, (), {},
            f"glm_mapping_missing: no explicit GLM route for '{entry.canonical_model_id}'",
        )
    model_env = {
        _GLM_TOKEN_ENV_KEYS[tok]: wire_id
        for tok, wire_id in live_map.items()
        if tok in _GLM_TOKEN_ENV_KEYS
    }
    all_accepted = tuple(dict.fromkeys((entry.canonical_model_id, matched_wire, *entry.aliases)))
    return matched_tok, glm_dir, all_accepted, model_env, None


def _resolve_anthropic_env_dir(
    claude_config_dir: Path | str | None,
    glm_profile: rcd.GlmProfile | None,
    target_root: Path,
) -> tuple[str | None, str | None]:
    parser = rpa.load_client_approvals()  # without it no client is approved, so there is nothing to protect here
    file = Path(claude_config_dir or Path.home() / ".claude", "settings.json")
    try:
        settings = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    except (OSError, ValueError):
        settings = None
    if parser is not None and not parser.settings_go_to_anthropic(settings):
        return None, "anthropic_boundary_violation: the settings of this profile send text to another company"
    if claude_config_dir is None:
        return None, None
    real_dir, err = _validate_profile_dir(str(claude_config_dir), target_root)
    if real_dir is None:
        return None, err
    if real_dir.rstrip(os.sep).endswith(".claude-glm"):
        return None, "anthropic_boundary_violation: anthropic route cannot use .claude-glm profile"
    if (Path(real_dir) / rcd._GLM_PROFILE_FILENAME).exists():
        return None, "anthropic_boundary_violation: anthropic route cannot use GLM profile directory"
    if glm_profile and glm_profile.config_dir and real_dir == os.path.realpath(glm_profile.config_dir):
        return None, "anthropic_boundary_violation: anthropic route cannot share GLM config_dir"
    return real_dir, None


def _build_claude_argv(
    exe_path: str,
    cli_model: str,
    level: str,
    input_ro_dir: Path,
    schema: Mapping[str, Any],
) -> tuple[str, ...]:
    real_input_dir = os.path.realpath(str(input_ro_dir))
    scoped_read_tool = f"Read(//{real_input_dir.lstrip('/')}/**)"
    schema_json = json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return (
        exe_path,
        "-p",
        rct.STATIC_REVIEW_PROMPT,
        "--model",
        cli_model,
        "--effort",
        level,
        "--output-format",
        "json",
        "--json-schema",
        schema_json,
        "--no-session-persistence",
        "--disable-slash-commands",
        "--strict-mcp-config",
        "--no-chrome",
        "--setting-sources",
        "user",
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--tools",
        "Read",
        "--allowedTools",
        scoped_read_tool,
        "--disallowedTools",
        _CLAUDE_DISALLOWED_TOOLS,
    )


def build_claude_invocation(
    *,
    entry: rm.ModelEntry,
    recipient: rpt.RecipientBinding,
    thinking_level: str | None,
    packet_bytes: bytes,
    target_root: Path,
    input_ro_dir: Path,
    schema: Mapping[str, Any],
    executables: rct.ClientExecutables,
    glm_profile: rcd.GlmProfile | None = None,
    claude_config_dir: Path | str | None = None,
    parent_env: Mapping[str, str] | None = None,
) -> tuple[rct.ClientInvocation | None, str | None]:
    """Validate eligibility and build an isolated `claude -p` invocation for Anthropic or GLM."""
    elig_err = rct.validate_level_eligibility(entry, thinking_level, recipient)
    if elig_err is not None:
        return None, elig_err
    valid_pair = (
        (entry.destination_provider == "anthropic" and entry.client == "claude")
        or (entry.destination_provider == "zai" and entry.client in {"claude-glm", "claude"})
    )
    if not valid_pair:
        return None, f"invalid_claude_target: {entry.destination_provider}/{entry.client}"

    exe_path, exe_err = rpf.resolve_safe_executable(
        executables.claude,
        target_root=target_root,
        allow_explicit_path=executables.allow_explicit_paths,
    )
    if exe_path is None:
        return None, exe_err or "claude_executable_not_found"

    level = str(thinking_level).strip().lower()
    child_env = rio.safe_child_env(str(input_ro_dir), target_root=target_root)
    child_env.pop("CLAUDE_CONFIG_DIR", None)
    for env_key in _GLM_TOKEN_ENV_KEYS.values():
        child_env.pop(env_key, None)

    if entry.destination_provider == "zai":
        cli_model, glm_dir, accepted_ids, model_env, glm_err = _resolve_glm_route(
            entry, level, glm_profile, target_root, claude_config_dir, parent_env=parent_env
        )
        if glm_err is not None or cli_model is None or glm_dir is None:
            return None, glm_err or "glm_profile_invalid"
        child_env["CLAUDE_CONFIG_DIR"] = glm_dir
        child_env.update(model_env)
    else:
        anth_dir, anth_err = _resolve_anthropic_env_dir(claude_config_dir, glm_profile, target_root)
        if anth_err is not None:
            return None, anth_err
        if anth_dir is not None:
            child_env["CLAUDE_CONFIG_DIR"] = anth_dir
        cli_model = entry.canonical_model_id
        accepted_ids = tuple(dict.fromkeys((entry.canonical_model_id, *entry.aliases)))

    # [HARDENED:G-02] Explicitly override CLAUDE_CODE_EFFORT_LEVEL in the child
    # environment so profile settings.json env entries (e.g. ~/.claude-glm/settings.json
    # setting CLAUDE_CODE_EFFORT_LEVEL=max) cannot silently override --effort.
    child_env["CLAUDE_CODE_EFFORT_LEVEL"] = level

    argv = _build_claude_argv(exe_path, cli_model, level, input_ro_dir, schema)
    return (
        rct.ClientInvocation(
            argv=argv,
            cwd=str(input_ro_dir),
            env=child_env,
            stdin_bytes=packet_bytes,
            requested_model=entry.canonical_model_id,
            requested_thinking_level=level,
            accepted_model_ids=accepted_ids,
        ),
        None,
    )


def _extract_claude_model(envelope: Mapping[str, Any]) -> tuple[str | None, str | None]:
    candidates: list[Any] = [envelope.get("model"), envelope.get("served_model")]
    usage = envelope.get("modelUsage")
    if isinstance(usage, Mapping):
        candidates.extend(usage.keys())
    return rct.resolve_observed_field(candidates)


def _extract_claude_effort(envelope: Mapping[str, Any]) -> tuple[str | None, str | None]:
    out_cfg = envelope.get("output_config")
    candidates: list[Any] = []
    if isinstance(out_cfg, Mapping):
        candidates.append(out_cfg.get("effort"))
    candidates.extend(
        (envelope.get("effort"), envelope.get("thinking_level"), envelope.get("reasoning_effort"))
    )
    return rct.resolve_observed_field(candidates)


def _extract_claude_cost(envelope: Mapping[str, Any]) -> float | None:
    raw = envelope.get("total_cost_usd")
    if raw is None:
        raw = envelope.get("cost_usd")
    return rct.parse_optional_cost_usd(raw)


def _decode_claude_envelope(stdout_text: str) -> dict[str, Any] | None:
    if not stdout_text:
        return None
    try:
        parsed = rct.loads_strict_json(stdout_text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_claude_review_field(envelope: Mapping[str, Any]) -> tuple[Any, str | None]:
    raw_review: Any = envelope.get("structured_output")
    if raw_review is not None:
        return raw_review, None
    res_field = envelope.get("result")
    if isinstance(res_field, dict):
        return res_field, None
    if isinstance(res_field, str) and res_field.strip():
        try:
            return rct.loads_strict_json(res_field), None
        except ValueError:
            return None, "malformed_response: claude result field is not valid JSON"
    return None, None


def parse_claude_output(outcome: rce.SubprocessOutcome) -> rct.ParsedClientOutput:
    """Parse `claude -p --output-format json` envelope and validate structured review JSON."""
    stderr_text = outcome.stderr_bytes.decode("utf-8", errors="replace").strip()
    if outcome.stdout_truncated:
        return rct.ParsedClientOutput(
            None, None, None, None, "malformed_response: claude stdout exceeded output cap",
            is_malformed=True,
        )
    try:
        stdout_text = outcome.stdout_bytes.decode("utf-8").strip()
    except UnicodeDecodeError:
        return rct.ParsedClientOutput(
            None, None, None, None, "malformed_response: claude stdout is invalid UTF-8",
            is_malformed=True,
        )

    envelope = _decode_claude_envelope(stdout_text)
    obs_model, model_conflict = (
        _extract_claude_model(envelope) if envelope is not None else (None, None)
    )
    obs_effort, level_conflict = (
        _extract_claude_effort(envelope) if envelope is not None else (None, None)
    )
    cost_usd = _extract_claude_cost(envelope) if envelope is not None else None

    if outcome.returncode != 0:
        err_detail = (
            rct.extract_explicit_error(envelope)
            or rct.normalize_optional_str(envelope.get("result"))
            if envelope is not None else None
        )
        combined = " ".join(x for x in (err_detail, stderr_text, stdout_text[:400]) if x)
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd,
            err_detail or stderr_text or f"claude exited with code {outcome.returncode}",
            is_quota_error=rct.is_quota_error_text(combined),
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    if envelope is None:
        return rct.ParsedClientOutput(
            None, None, None, None,
            "malformed_response: claude stdout is not a JSON object", is_malformed=True,
        )
    explicit_err = rct.check_terminal_response(
        envelope,
        allowed_types=frozenset({"result"}),
        allowed_subtypes=frozenset({"success"}),
        require_type=True,
        require_subtype=True,
    )
    if explicit_err is not None:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd, explicit_err,
            is_quota_error=rct.is_quota_error_text(explicit_err),
            model_conflict=model_conflict, level_conflict=level_conflict,
        )

    raw_review, field_err = _extract_claude_review_field(envelope)
    if field_err is not None:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd, field_err, is_malformed=True,
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    valid_payload, val_err = rct.validate_review_payload(raw_review)
    if val_err is not None:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd, val_err, is_malformed=True,
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    return rct.ParsedClientOutput(
        valid_payload, obs_model, obs_effort, cost_usd, None,
        model_conflict=model_conflict, level_conflict=level_conflict,
    )
