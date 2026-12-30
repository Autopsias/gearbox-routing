#!/usr/bin/env python3
"""Provider isolation, privacy gating, and invocation for /council.

Standard-library only.
Every privacy check, mode check, model/effort check, and event parser fails closed.
"""
from __future__ import annotations

import contextlib, hashlib, hmac, json, os, re, secrets, sys, time  # noqa: E401
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from client_names import DEFAULT_DENY_TERMS, _blocked_default_terms, _find_deny_term  # noqa: E402
from proc_runner import private_temp_dir, validate_empty_guest_dir  # noqa: E402
from protocol import (  # noqa: E402, F401
    DEFAULT_MAX_OUTPUT_BYTES, MAX_TIMEOUT_S, MIN_MAX_OUTPUT_BYTES, ProviderProtocolError, parse_agy_output, parse_claude_output, parse_codex_output, run_isolated_process,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
_CANON_ROOT = REPO_ROOT if (REPO_ROOT / "model-routing.yaml").is_file() else Path(os.environ.get("CLAUDE_DIR", Path.home() / ".claude")).expanduser()
EGRESS_SCRIPTS_DIR = _CANON_ROOT / "skills" / "plan-execute" / "scripts"
DEFAULT_SSOT_PATH = _CANON_ROOT / "model-routing.yaml"
SUPPORTED_GUESTS: tuple[str, ...] = ("claude", "codex", "gemini")
SUPPORTED_ISOLATION_MODES: tuple[str, ...] = ("strict",)
SUPPORTED_EFFORTS: tuple[str, ...] = ("low", "medium", "high", "xhigh")
NON_CONFIDENTIAL_TOKEN = "NON_CONFIDENTIAL_OK"
DEFAULT_MODELS: dict[str, str] = {"claude": "opus", "codex": "gpt-6.3-astra", "gemini": "gemini-4-neon-high"}
DEFAULT_EFFORTS: dict[str, str] = {"claude": "medium", "codex": "medium", "gemini": "high"}
CLAUDE_ALLOWED_ALIASES: frozenset[str] = frozenset({"opus", "sonnet", "haiku", "fable"})
CODEX_ALLOWED_EXACT: frozenset[str] = frozenset({"o1", "o3", "o4"})
CODEX_ALLOWED_PREFIXES: tuple[str, ...] = ("gpt-", "o1-", "o3-", "o4-", "codex-")
FORBIDDEN_GEMINI_PREFIXES: tuple[str, ...] = ("gemini-4-carbon",)
FORBIDDEN_GEMINI_MODELS: tuple[str, ...] = ("gemini-pro-orchestrator",)
_SAFE_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
DEFAULT_TIMEOUT_S = 180
COUNCIL_RECURSION_GUARD_ENV = "GEARBOX_COUNCIL_ACTIVE"
_APPROVAL_HMAC_KEY = secrets.token_bytes(32)


class CouncilError(RuntimeError):
    """Base error for council operations."""
class CouncilInputError(CouncilError):
    """Raised on invalid guest selection, duplicate names, or bad arguments."""
class PrivacyGateError(CouncilError):
    """Raised when project or payload fails fail-closed privacy/egress checks."""
class UnsupportedModeError(CouncilError):
    """Raised when an unsupported or weakened isolation mode is requested."""

@dataclass(frozen=True)
class PrivacyConfig:
    brief_approved: bool = False
    payload_clearance_token: str = ""
    gemini_approved_projects: tuple[str, ...] = ()
    deny_terms: tuple[str, ...] = DEFAULT_DENY_TERMS
    isolation_mode: str = "strict"

@dataclass(frozen=True)
class GuestSpec:
    guest: str
    model: str
    effort: str
    timeout_s: int = DEFAULT_TIMEOUT_S
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
    executable: str | None = None
    ephemeral: bool = False

@dataclass(frozen=True)
class PreparedGuest:
    """Validated per-guest dispatch plan created before any worker is launched."""
    spec: GuestSpec
    outgoing_payload: str
    input_transport: str
    isolation: dict[str, Any]
    agy_settings: dict[str, Any] | None = None
    approved_repo_root: str = ""
    _approval_mac: str = field(default="", repr=False, compare=False)


@dataclass(frozen=True)
class GuestResult:
    guest: str
    status: str
    requested_model: str
    actual_model: str | None = None
    model_verified: bool = False
    answer: str | None = None
    session_id: str | None = None
    resume_command: list[str] = field(default_factory=list)
    input_transport: str = ""
    isolation: dict[str, Any] = field(default_factory=dict)
    limitations: list[str] = field(default_factory=list)
    can_grant_permission: bool = False
    elapsed_s: float = 0.0
    error_kind: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["can_grant_permission"] = False
        return out


def _load_egress_modules() -> tuple[Any, Any]:
    egress_dir = str(EGRESS_SCRIPTS_DIR)
    if egress_dir not in sys.path:
        sys.path.insert(0, egress_dir)
    import egress  # type: ignore[import-not-found]
    import ssot_policy  # type: ignore[import-not-found]
    return egress, ssot_policy


def _read_ssot_text() -> str:
    """Read the fixed routing SSOT fail-closed; callers cannot supply an alternate policy file."""
    try:
        return DEFAULT_SSOT_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PrivacyGateError(f"routing SSOT could not be read: {DEFAULT_SSOT_PATH}") from exc


def validate_isolation_mode(mode: Any) -> None:
    if not isinstance(mode, str) or mode not in SUPPORTED_ISOLATION_MODES:
        raise UnsupportedModeError(f"unsupported isolation mode {mode!r}; only 'strict' is permitted")


def _require_str_tuple(value: Any, field_name: str) -> None:
    if not isinstance(value, tuple) or not all(isinstance(item, str) for item in value):
        raise PrivacyGateError(f"{field_name} must be a tuple of strings")


def validate_privacy_config(privacy: Any) -> None:
    """Reject non-exact field types so truthy values (e.g. 'false', 1) can never grant approval."""
    if not isinstance(privacy, PrivacyConfig):
        raise PrivacyGateError("privacy configuration must be a PrivacyConfig instance")
    validate_isolation_mode(privacy.isolation_mode)
    if not isinstance(privacy.brief_approved, bool):
        raise PrivacyGateError("brief_approved must be a strict boolean")
    if not isinstance(privacy.payload_clearance_token, str):
        raise PrivacyGateError("payload_clearance_token must be a string")
    _require_str_tuple(privacy.gemini_approved_projects, "gemini_approved_projects")
    _require_str_tuple(privacy.deny_terms, "deny_terms")


def validate_guest_model(guest: str, model: str) -> str:
    """Normalize and strictly validate a guest model against its family catalog."""
    if not isinstance(model, str) or not model.strip():
        raise CouncilInputError(f"empty model name for guest {guest!r}")
    norm = model.strip().lower()
    if not _SAFE_MODEL_RE.fullmatch(norm):
        raise CouncilInputError(f"invalid model identifier {model!r} for guest {guest!r}")
    if guest == "claude":
        if norm not in CLAUDE_ALLOWED_ALIASES and not norm.startswith("claude-"):
            raise CouncilInputError(f"model {model!r} is not a valid Claude model")
        return norm
    if guest == "codex":
        if norm not in CODEX_ALLOWED_EXACT and not norm.startswith(CODEX_ALLOWED_PREFIXES):
            raise CouncilInputError(f"model {model!r} is not a valid Codex model")
        return norm
    if guest == "gemini":
        if norm in FORBIDDEN_GEMINI_MODELS or any(norm.startswith(p) for p in FORBIDDEN_GEMINI_PREFIXES):
            raise UnsupportedModeError(f"retired or forbidden Gemini model: {model!r}")
        if not norm.startswith("gemini-"):
            raise CouncilInputError(f"model {model!r} is not a valid Gemini model")
        return norm
    raise CouncilInputError(f"unsupported guest: {guest!r}")


def validate_guest_effort(guest: str, effort: str) -> str:
    """Normalize and validate reasoning effort against the safe allowlist."""
    if not isinstance(effort, str) or not effort.strip():
        raise CouncilInputError(f"empty effort for guest {guest!r}")
    norm = effort.strip().lower()
    if norm not in SUPPORTED_EFFORTS:
        raise CouncilInputError(f"unsupported effort {effort!r} for guest {guest!r}; allowed: {', '.join(SUPPORTED_EFFORTS)}")
    return norm


def validate_guest_spec(spec: GuestSpec) -> GuestSpec:
    """Return a normalized GuestSpec or fail closed on invalid fields."""
    if not isinstance(spec, GuestSpec) or not isinstance(spec.guest, str) or spec.guest not in SUPPORTED_GUESTS:
        raise CouncilInputError(f"unsupported guest: {getattr(spec, 'guest', spec)!r}")
    clean_exe: str | None = None
    if spec.executable is not None:
        if not isinstance(spec.executable, str) or not spec.executable.strip() or spec.executable.strip().startswith("-") or "\x00" in spec.executable:
            raise CouncilInputError(f"invalid executable for guest {spec.guest!r}")
        clean_exe = spec.executable.strip()
    clean_model = validate_guest_model(spec.guest, spec.model)
    clean_effort = validate_guest_effort(spec.guest, spec.effort)
    if isinstance(spec.timeout_s, bool) or not isinstance(spec.timeout_s, int) or spec.timeout_s < 1 or spec.timeout_s > MAX_TIMEOUT_S:
        raise CouncilInputError(f"timeout_s must be an integer between 1 and {MAX_TIMEOUT_S}, got {spec.timeout_s!r}")
    if isinstance(spec.max_output_bytes, bool) or not isinstance(spec.max_output_bytes, int) or spec.max_output_bytes < MIN_MAX_OUTPUT_BYTES:
        raise CouncilInputError(f"max_output_bytes must be >= {MIN_MAX_OUTPUT_BYTES}, got {spec.max_output_bytes!r}")
    if not isinstance(spec.ephemeral, bool):
        raise CouncilInputError(f"ephemeral must be a strict boolean, got {spec.ephemeral!r}")
    if spec.ephemeral and spec.guest == "gemini":
        raise UnsupportedModeError("guest 'gemini' does not support non-persistent one-shot execution")
    return replace(spec, model=clean_model, effort=clean_effort, executable=clean_exe)


def format_outgoing_payload(guest: str, brief: str) -> str:
    """Return the exact outgoing payload sent to `guest` on stdin."""
    if guest == "gemini":
        return json.dumps({"event": "user", "message": {"role": "user", "content": brief}}, ensure_ascii=False) + "\n"
    return brief


def _is_project_approved_for_gemini(real_repo: Path, privacy: PrivacyConfig, ssot_text: str, ssot_policy: Any) -> bool:
    if ssot_policy._google_egress_opt_in(ssot_text, real_repo) or ssot_policy.client_path_approved(ssot_text, real_repo, "google"):
        return True
    repo_key = str(real_repo)
    return any(entry.strip() and os.path.realpath(os.path.expanduser(entry)) == repo_key for entry in privacy.gemini_approved_projects)


def _check_destination_project_clearance(
    guest: str, real_repo: Path, restricted_hit: str | None, privacy: PrivacyConfig, ssot_text: str, ssot_policy: Any,
) -> None:
    if guest == "gemini":
        if not _is_project_approved_for_gemini(real_repo, privacy, ssot_text, ssot_policy):
            raise PrivacyGateError("destination gemini blocked: project lacks explicit project-specific consumer approval")
        if restricted_hit and not ssot_policy._google_egress_opt_in(ssot_text, real_repo):
            raise PrivacyGateError(f"destination gemini blocked on restricted project: {restricted_hit}")
        return
    if guest == "codex":
        if restricted_hit and not ssot_policy._egress_opt_in(ssot_text, real_repo):
            raise PrivacyGateError(f"destination codex blocked on restricted project: {restricted_hit}")
        return
    if restricted_hit:
        raise PrivacyGateError(f"destination {guest} blocked on restricted project: {restricted_hit}")


def build_agy_restricted_settings() -> dict[str, Any]:
    """Strict agy settings denying file, shell, web, and MCP access."""
    deny = [
        "read_file(*)", "write_file(*)", "edit_file(*)", "command(*)", "run_command(*)", "mcp(*)", "call_mcp_tool(*)",
        "list_resources(*)", "read_resource(*)", "read_url(*)", "execute_url(*)", "download_url(*)", "search_web(*)",
        "invoke_subagent(*)", "run_workflow(*)", "swarm(*)",
    ]
    return {"allowNonWorkspaceAccess": False, "enableTerminalSandbox": True, "toolPermission": "strict", "disableSlashCommands": True, "trustedWorkspaces": [], "permissions": {"allow": [], "ask": [], "deny": deny}}


def _assert_closed_argv(
    spec: GuestSpec, cmd: list[str], *, ws_dir: Path | None = None, out_file: Path | None = None, settings_path: Path | None = None,
) -> None:
    """Verify argv matches the closed per-guest flag grammar so prompt text can never enter argv."""
    ok = (
        (spec.guest == "claude" and cmd == build_claude_command(spec) and "-p" in cmd)
        or (spec.guest == "codex" and ws_dir is not None and out_file is not None and cmd == build_codex_command(spec, ws_dir, out_file) and cmd[-1] == "-")
        or (spec.guest == "gemini" and settings_path is not None and cmd == build_agy_command(spec, settings_path) and cmd[cmd.index("-p") + 1] == "")
    )
    if not ok:
        raise PrivacyGateError("command argv violated closed no-prompt contract")


def build_claude_command(spec: GuestSpec) -> list[str]:
    clean = validate_guest_spec(spec)
    cmd = [
        clean.executable or "claude", "-p", "--model", clean.model, "--effort", clean.effort,
        "--restricted", "--tools", "", "--setting-sources", "", "--strict-mcp-config",
        "--disable-slash-commands", "--no-chrome", "--permission-prompts", "none", "--output-format", "json",
        *(["--no-session-persistence"] if clean.ephemeral else []),
    ]
    forbidden = {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--add-dir"} | (set() if clean.ephemeral else {"--no-session-persistence"})
    if any(flag in cmd for flag in forbidden):
        raise UnsupportedModeError("unsafe or non-persistent Claude flags are forbidden")
    return cmd

def build_codex_command(spec: GuestSpec, ws_dir: Path, out_file: Path) -> list[str]:
    clean = validate_guest_spec(spec)
    cmd = [
        clean.executable or "codex", "exec", "-m", clean.model,
        "-c", f"model_reasoning_effort={clean.effort}", "-c", 'web_search="disabled"',
        "-s", "read-only", "--ignore-user-config", "--ignore-rules", "--no-subagents",
        "--disable", "shell_tool", "--disable", "unified_exec",
        "--disable", "apps", "--disable", "browser_use", "--disable", "computer_use",
        "--skip-git-repo-check", "--json", "-o", str(out_file), "-C", str(ws_dir),
        *(["--ephemeral"] if clean.ephemeral else []), "-",
    ]
    forbidden = {"--dangerously-bypass-approvals-and-sandbox", "--approve-for-me", "--trust", "workspace-write", "danger-full-access"} | (set() if clean.ephemeral else {"--ephemeral"})
    if any(flag in cmd for flag in forbidden):
        raise UnsupportedModeError("unsafe or ephemeral Codex flags are forbidden")
    return cmd


def build_agy_command(spec: GuestSpec, settings_path: Path) -> list[str]:
    clean = validate_guest_spec(spec)
    cmd = [
        clean.executable or "agy", "--sandbox", "--mode", "plan", "--disable-slash-commands",
        "--settings", str(settings_path), "--model", clean.model, "--effort", clean.effort,
        "--print-timeout", f"{clean.timeout_s}s",
        "--input-format", "stream-json", "--output-format", "stream-json", "-p", "",
    ]
    forbidden = {"--dangerously-skip-permissions", "--add-dir", "--remote-agent"}
    if any(flag in cmd for flag in forbidden) or any(cmd[i] == "--mode" and cmd[i + 1] != "plan" for i in range(len(cmd) - 1)):
        raise UnsupportedModeError("unsafe agy flags are forbidden")
    return cmd


def _isolation_profile(guest: str, *, ephemeral: bool = False) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    if guest == "claude":
        iso = {"empty_cwd": True, "tools_disabled": True, "restricted": True, "strict_mcp_config": True, "disable_slash_commands": True, "persistence_enabled": not ephemeral, "prompt_in_argv": False, **({"no_session_persistence": True} if ephemeral else {})}
        return "stdin:text", iso, None
    if guest == "codex":
        iso = {"empty_cwd": True, "sandbox": "read-only", "ignore_user_config": True, "ignore_rules": True, "no_subagents": True, "shell_tool_disabled": True, "unified_exec_disabled": True, "web_search_disabled": True, "apps_disabled": True, "prompt_in_argv": False, **({"ephemeral": True} if ephemeral else {})}
        return "stdin:text(-)", iso, None
    return "stdin:stream-json(user)+empty-print-arg", {"empty_cwd": True, "sandbox": True, "restricted_settings": True, "plan_mode_alone_insufficient": True, "disable_slash_commands": True, "prompt_in_argv": False}, build_agy_restricted_settings()


def _preflight_command_check(spec: GuestSpec) -> None:
    if spec.guest == "claude":
        _assert_closed_argv(spec, build_claude_command(spec))
    elif spec.guest == "codex":
        ws, out = Path("/nonexistent-preflight-ws"), Path("/nonexistent-preflight-meta/last_message.txt")
        _assert_closed_argv(spec, build_codex_command(spec, ws, out), ws_dir=ws, out_file=out)
    else:
        cfg = Path("/nonexistent-preflight-cfg/restricted-settings.json")
        _assert_closed_argv(spec, build_agy_command(spec, cfg), settings_path=cfg)


def _effective_deny_terms(privacy: PrivacyConfig, guests: Any, ssot_text: str) -> tuple[str, ...]:
    """Terms that stop this request. A client approval never clears a term the caller added (`--deny-term`),
    also when it repeats a default one."""
    extra = tuple(t for t in privacy.deny_terms if t not in DEFAULT_DENY_TERMS or privacy.deny_terms.count(t) > 1)
    return _blocked_default_terms(_load_egress_modules()[1], guests, ssot_text) + extra


def _validate_brief_and_repo(brief: Any, repo_root: Any, privacy: PrivacyConfig, deny_terms: tuple[str, ...]) -> Path:
    if privacy.brief_approved is not True:
        raise PrivacyGateError("explicit brief approval is required before contacting any guest")
    if privacy.payload_clearance_token != NON_CONFIDENTIAL_TOKEN:
        raise PrivacyGateError("missing affirmative non-confidential payload clearance token")
    if not isinstance(brief, str) or not brief.strip():
        raise PrivacyGateError("empty brief cannot be sent to guests")
    try:
        brief.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CouncilInputError("brief must be valid UTF-8 text") from exc
    if not isinstance(repo_root, Path):
        raise PrivacyGateError("project root must be a Path")
    real_repo = Path(os.path.realpath(str(repo_root)))
    if not real_repo.is_dir():
        raise PrivacyGateError(f"project root does not exist: {repo_root}")
    for candidate in (str(repo_root), os.path.abspath(str(repo_root)), str(real_repo)):
        if (path_hit := _find_deny_term(candidate, deny_terms)):
            raise PrivacyGateError(f"project path matched confidential denylist term {path_hit!r}")
    return real_repo


def prepare_dispatch_plans(
    brief: str, repo_root: Path, specs: list[GuestSpec], privacy: PrivacyConfig,
) -> list[PreparedGuest]:
    """Validate project, raw brief, every transport payload, and every command BEFORE any call."""
    if os.environ.get(COUNCIL_RECURSION_GUARD_ENV, "").strip():
        raise PrivacyGateError(f"recursive council invocation blocked ({COUNCIL_RECURSION_GUARD_ENV} is active)")
    validate_privacy_config(privacy)
    egress, ssot_policy = _load_egress_modules()
    ssot_text = _read_ssot_text()
    deny_terms = _effective_deny_terms(privacy, [getattr(s, "guest", None) for s in specs], ssot_text)
    real_repo = _validate_brief_and_repo(brief, repo_root, privacy, deny_terms)

    if (raw_term_hit := _find_deny_term(brief, deny_terms)):
        raise PrivacyGateError(f"raw brief matched confidential denylist term {raw_term_hit!r}")
    if (raw_secret_hit := egress._text_hit(brief, "council_brief.txt")):
        raise PrivacyGateError(f"raw brief blocked by gitleaks ({raw_secret_hit})")
    scanned_payloads: set[str] = {brief}
    restricted_hit = egress._find_restricted(real_repo, ssot_policy._content_allowlist(ssot_text))

    plans: list[PreparedGuest] = []
    seen_guests: set[str] = set()
    for raw_spec in specs:
        spec = validate_guest_spec(raw_spec)
        if spec.guest in seen_guests:
            raise CouncilInputError(f"duplicate guest {spec.guest!r}; each guest may be named once")
        seen_guests.add(spec.guest)
        _check_destination_project_clearance(spec.guest, real_repo, restricted_hit, privacy, ssot_text, ssot_policy)
        outgoing = format_outgoing_payload(spec.guest, brief)
        if outgoing not in scanned_payloads:
            if (term_hit := _find_deny_term(outgoing, deny_terms)):
                raise PrivacyGateError(f"destination {spec.guest} blocked: payload matched denylist term {term_hit!r}")
            if (secret_hit := egress._text_hit(outgoing, f"council_{spec.guest}.txt")):
                raise PrivacyGateError(f"destination {spec.guest} blocked: gitleaks flagged payload ({secret_hit})")
            scanned_payloads.add(outgoing)
        _preflight_command_check(spec)
        transport, iso, agy_settings = _isolation_profile(spec.guest, ephemeral=spec.ephemeral)
        mac, _ = _plan_mac_and_agy(spec, outgoing, transport, iso, agy_settings, str(real_repo))
        plans.append(PreparedGuest(spec=spec, outgoing_payload=outgoing, input_transport=transport, isolation=iso, agy_settings=agy_settings, approved_repo_root=str(real_repo), _approval_mac=mac))
    return plans


def _plan_mac_and_agy(
    spec: GuestSpec, outgoing_payload: str, input_transport: str,
    isolation: dict[str, Any], agy_settings: dict[str, Any] | None, approved_repo_root: str = "",
) -> tuple[str, str | None]:
    agy_json = json.dumps(agy_settings, sort_keys=True, separators=(",", ":"), ensure_ascii=False) if agy_settings is not None else None
    body = json.dumps({"spec": asdict(spec), "outgoing_payload": outgoing_payload, "input_transport": input_transport, "isolation": isolation, "agy_settings_json": agy_json, "approved_repo_root": approved_repo_root}, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(_APPROVAL_HMAC_KEY, body, hashlib.sha256).hexdigest(), agy_json


def _verify_prepared_guest(plan: Any, brief: Any, *, repo_root: Path | None = None) -> str | None:
    if not isinstance(plan, PreparedGuest) or not isinstance(plan.spec, GuestSpec) or not isinstance(brief, str) or not isinstance(plan._approval_mac, str) or not plan._approval_mac:
        raise PrivacyGateError("guest plan must be created by prepare_dispatch_plans")
    try:
        expected_mac, agy_json = _plan_mac_and_agy(plan.spec, plan.outgoing_payload, plan.input_transport, plan.isolation, plan.agy_settings, plan.approved_repo_root)
    except (TypeError, ValueError) as exc:
        raise PrivacyGateError("guest plan failed approval integrity check") from exc
    if not hmac.compare_digest(plan._approval_mac, expected_mac):
        raise PrivacyGateError("guest plan was modified or not created by prepare_dispatch_plans")
    if plan.outgoing_payload != format_outgoing_payload(plan.spec.guest, brief):
        raise PrivacyGateError("guest plan payload does not match the approved brief")
    if repo_root is not None and (not isinstance(repo_root, Path) or not isinstance(plan.approved_repo_root, str) or not plan.approved_repo_root or plan.approved_repo_root != os.path.realpath(str(repo_root))):
        raise PrivacyGateError("guest plan was approved for a different project root")
    return agy_json


def _redact_prompt(text: str, brief: str) -> str:
    cleaned = text.strip()
    if not cleaned or not isinstance(brief, str) or not brief:
        return cleaned
    candidates = [brief, brief.strip()] + [ln.strip() for ln in brief.split("\n") if len(ln.strip()) >= 16]
    needles = {c for c in candidates if len(c) >= 4}
    needles.update(json.dumps(c, ensure_ascii=False)[1:-1] for c in list(needles))
    for needle in sorted((n for n in needles if len(n) >= 4), key=len, reverse=True):
        if needle in cleaned:
            cleaned = cleaned.replace(needle, "[REDACTED_BRIEF]")
    return cleaned


def _guest_error(plan: PreparedGuest, elapsed_s: float, error_kind: str, error: str) -> GuestResult:
    return GuestResult(
        guest=plan.spec.guest, status="error", requested_model=plan.spec.model,
        input_transport=plan.input_transport, isolation=plan.isolation,
        limitations=["guest failed; no silent retry or substitution performed"],
        can_grant_permission=False, elapsed_s=round(elapsed_s, 3), error_kind=error_kind, error=error[:300],
    )


def _execute_and_parse(
    plan: PreparedGuest, cmd: list[str], brief: str, ws_path: Path, *, parse_fn: Any, resume_builder: Any,
    out_file: Path | None = None, settings_path: Path | None = None, safe_tmp_dir: Path | None = None,
) -> GuestResult:
    spec, t0 = plan.spec, time.monotonic()
    _assert_closed_argv(spec, cmd, ws_dir=ws_path, out_file=out_file, settings_path=settings_path)
    try:
        rc, stdout, stderr = run_isolated_process(cmd, stdin_text=plan.outgoing_payload, cwd=ws_path, timeout_s=spec.timeout_s, max_output_bytes=spec.max_output_bytes, safe_tmp_dir=safe_tmp_dir, extra_env={COUNCIL_RECURSION_GUARD_ENV: "1"})
        if rc != 0:
            return _guest_error(plan, time.monotonic() - t0, "nonzero_exit", f"{spec.guest} exited with code {rc}: {_redact_prompt(stderr, brief)[:200]}")
        reply, sid, actual_model, verified = parse_fn(stdout)
        if verified is not True or not isinstance(reply, str) or not reply.strip():
            raise ProviderProtocolError(f"{spec.guest} parser returned unverified or empty reply")
    except TimeoutError as exc:
        return _guest_error(plan, time.monotonic() - t0, "timeout", str(exc))
    except (ProviderProtocolError, OSError) as exc:
        kind = "protocol_error" if isinstance(exc, ProviderProtocolError) else "exec_error"
        return _guest_error(plan, time.monotonic() - t0, kind, _redact_prompt(str(exc), brief))
    return GuestResult(
        guest=spec.guest, status="ok", requested_model=spec.model, actual_model=actual_model,
        model_verified=verified, answer=reply, session_id=None if spec.ephemeral else sid,
        resume_command=[] if spec.ephemeral else resume_builder(sid),
        input_transport=plan.input_transport, isolation=plan.isolation, limitations=[],
        can_grant_permission=False, elapsed_s=round(time.monotonic() - t0, 3),
    )


def invoke_prepared_guest(plan: PreparedGuest, brief: str, *, guest_dir: Path | None = None, repo_root: Path | None = None) -> GuestResult:
    """Invoke a pre-validated guest plan in strict isolation. No silent retry or substitution."""
    verified_agy_json = _verify_prepared_guest(plan, brief, repo_root=repo_root)
    spec, t0, extra_roots = plan.spec, time.monotonic(), ((Path(plan.approved_repo_root),) if plan.approved_repo_root else ())
    forbidden = tuple(r for r in (repo_root, *extra_roots) if r is not None)
    ws_ctx: Any = contextlib.nullcontext(validate_empty_guest_dir(guest_dir, repo_root=repo_root, extra_repo_roots=extra_roots, error_cls=PrivacyGateError)) if guest_dir is not None else private_temp_dir(f"council-{spec.guest}-ws-", forbidden_roots=forbidden, error_cls=PrivacyGateError)
    try:
        with ws_ctx as ws_path, private_temp_dir("council-env-tmp-", forbidden_roots=forbidden, error_cls=PrivacyGateError) as env_tmp:
            if spec.guest == "claude":
                return _execute_and_parse(plan, build_claude_command(spec), brief, ws_path, parse_fn=lambda out: parse_claude_output(out, spec.model), resume_builder=lambda sid: [spec.executable or "claude", "-p", "--resume", sid], safe_tmp_dir=env_tmp)
            if spec.guest == "codex":
                with private_temp_dir("council-codex-meta-", forbidden_roots=forbidden, error_cls=PrivacyGateError) as meta:
                    out_file = meta / "last_message.txt"
                    return _execute_and_parse(plan, build_codex_command(spec, ws_path, out_file), brief, ws_path, out_file=out_file, parse_fn=lambda out: parse_codex_output(out, out_file, spec.model, max_output_bytes=spec.max_output_bytes), resume_builder=lambda sid: [spec.executable or "codex", "exec", "resume", sid], safe_tmp_dir=env_tmp)
            if spec.guest == "gemini":
                settings_json = verified_agy_json or json.dumps(build_agy_restricted_settings(), sort_keys=True)
                with private_temp_dir("council-agy-cfg-", forbidden_roots=forbidden, error_cls=PrivacyGateError) as cfg:
                    settings_path = cfg / "restricted-settings.json"
                    settings_path.write_text(settings_json, encoding="utf-8")  # single-writer: private per-call tempdir
                    return _execute_and_parse(plan, build_agy_command(spec, settings_path), brief, ws_path, settings_path=settings_path, parse_fn=lambda out: parse_agy_output(out, spec.model), resume_builder=lambda sid: [spec.executable or "agy", "--conversation", sid], safe_tmp_dir=env_tmp)
    except PrivacyGateError:
        raise
    except Exception as exc:  # noqa: BLE001 — isolate per-guest runtime failures so sibling answers survive
        return _guest_error(plan, time.monotonic() - t0, "exec_error", f"{type(exc).__name__}: {_redact_prompt(str(exc), brief)}")
    raise CouncilInputError(f"unsupported guest: {spec.guest!r}")
