#!/usr/bin/env python3
"""review_cli_discovery.py — safe, sanitized CLI capability discovery for /repo-review.

All commands run strictly outside the target repository (and any git checkout),
perform no billed inference, and never open credentials or credential-bearing
settings files. All parsed fields and error strings are strictly sanitized.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import review_catalog_rules as rcr
import review_io as rio
import review_routing_parser as rrp
from review_io import safe_discovery_cwd

_NON_THINKING_DESC_RX = re.compile(
    r"\b(?:delegat\w*|persist\w*|long[- ]running|sub[- ]?agents?|"
    r"other\s+agents?|multi[- ]?agent|autonomous|"
    r"background\s+(?:work|tasks?|agents?|execution))\b",
    re.I,
)
_MODEL_ID_RX = re.compile(r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$")
_AGY_MODEL_ID_RX = re.compile(r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)+$")
_SAFE_DISPLAY_RX = re.compile(r"^[A-Za-z0-9 .()-]{1,80}$")
_SAFE_MODE_TOKEN_RX = re.compile(r"^[a-z0-9-]{1,24}$")

_EFFORT_OPT_RX = re.compile(r"^([ \t]*)(?:-[A-Za-z],\s*)?--effort(?:\s+|=|<)")
_FLAG_START_RX = re.compile(r"^-[A-Za-z-]")

_GLM_PROFILE_FILENAME = "glm-models.json"
_SECRET_KEY_MARKERS = ("key", "token", "secret", "auth", "password")

CommandRunner = Callable[[list[str], str, float], tuple[int, str, str]]


@dataclass(frozen=True)
class DiscoveredCodexModel:
    slug: str
    display_name: str
    default_reasoning_level: str | None
    wire_levels: tuple[str, ...]
    excluded_modes: tuple[str, ...]
    visibility: str
    supported_in_api: bool
    priority: int


@dataclass(frozen=True)
class CodexDiscovery:
    client_installed: bool
    ok: bool
    error: str | None
    models: tuple[DiscoveredCodexModel, ...]


@dataclass(frozen=True)
class DiscoveredAgyModel:
    base_model_id: str
    display_name: str
    aliases: tuple[str, ...]
    wire_levels: tuple[str, ...]
    excluded_modes: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgyDiscovery:
    client_installed: bool
    ok: bool
    timed_out: bool
    error: str | None
    models: tuple[DiscoveredAgyModel, ...]


@dataclass(frozen=True)
class ClaudeDiscovery:
    client_installed: bool
    ok: bool
    error: str | None
    wire_levels: tuple[str, ...]


@dataclass(frozen=True)
class GlmProfile:
    configured: bool
    config_dir: str | None
    token_to_wire: dict[str, str]
    fixed_effort: str | None
    source: str


def _sanitize_display(raw: Any, fallback: str) -> str:
    if not isinstance(raw, str):
        return fallback
    cleaned = raw.strip()
    if _SAFE_DISPLAY_RX.fullmatch(cleaned):
        return cleaned
    return fallback


def _is_valid_model_id(value: Any, *, require_separator: bool = False) -> bool:
    if not isinstance(value, str) or len(value) > 80:
        return False
    rx = _AGY_MODEL_ID_RX if require_separator else _MODEL_ID_RX
    return rx.fullmatch(value) is not None


def _default_run(
    argv: list[str],
    cwd: str,
    timeout: float,
    target_root: Path | str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    child_env = rio.safe_child_env(cwd, target_root=target_root) if env is None else env
    try:
        proc = subprocess.run(
            argv, cwd=cwd, env=child_env, stdin=subprocess.DEVNULL,
            capture_output=True, text=False, timeout=timeout, check=False,
        )
    except FileNotFoundError:
        return 127, "", "command_not_found"
    except subprocess.TimeoutExpired:
        return 124, "", "command_timed_out"
    except OSError:
        return 126, "", "command_execution_error"
    try:
        stdout = (proc.stdout or b"").decode("utf-8")
        stderr = (proc.stderr or b"").decode("utf-8")
    except UnicodeDecodeError:
        return 125, "", "command_output_decode_error"
    return proc.returncode, stdout, stderr


def _extract_level_item(item: Any) -> tuple[str, str | None]:
    if isinstance(item, dict):
        raw_eff = item.get("effort")
        if not isinstance(raw_eff, str):
            return "", None
        raw_desc = item.get("description")
        if raw_desc is None:
            return raw_eff.strip().lower(), ""
        if not isinstance(raw_desc, str):
            return raw_eff.strip().lower(), None
        return raw_eff.strip().lower(), raw_desc.strip().lower()
    if isinstance(item, str):
        return item.strip().lower(), ""
    return "", None


def _classify_codex_levels(raw: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Separate simple thinking levels from delegation/persistent modes."""
    if not isinstance(raw, list):
        return (), ()
    wire: set[str] = set()
    excluded: list[str] = []
    excluded_set: set[str] = set()
    for item in raw:
        lvl, desc = _extract_level_item(item)
        if not lvl:
            continue
        is_mode = (
            desc is None
            or lvl in rrp.NON_THINKING_MODES
            or _NON_THINKING_DESC_RX.search(desc) is not None
        )
        if is_mode or lvl not in rrp.CANONICAL_THINKING_LEVELS:
            excluded_set.add(lvl)
            if _SAFE_MODE_TOKEN_RX.fullmatch(lvl) and lvl not in excluded:
                excluded.append(lvl)
        else:
            wire.add(lvl)
    wire -= excluded_set
    ordered = tuple(x for x in rrp.CANONICAL_THINKING_LEVELS if x in wire)
    return ordered, tuple(excluded)


def _parse_codex_entry(entry: dict[str, Any]) -> DiscoveredCodexModel | None:
    raw_slug = entry.get("slug")
    slug = raw_slug.strip() if isinstance(raw_slug, str) else ""
    if not _is_valid_model_id(slug):
        return None
    wire, excluded = _classify_codex_levels(entry.get("supported_reasoning_levels"))
    raw_def_val = entry.get("default_reasoning_level")
    raw_def = raw_def_val.strip().lower() if isinstance(raw_def_val, str) else ""
    valid_defs = set(rrp.CANONICAL_THINKING_LEVELS) | set(rrp.NON_THINKING_MODES)
    default_lvl = raw_def if raw_def in valid_defs else None
    raw_vis = entry.get("visibility")
    visibility = "list" if (isinstance(raw_vis, str) and raw_vis.strip().lower() == "list") else "hide"
    supported_in_api = entry.get("supported_in_api") is True
    prio = entry.get("priority", 999)
    safe_prio = prio if (isinstance(prio, int) and not isinstance(prio, bool)) else 999
    return DiscoveredCodexModel(
        slug=slug, display_name=_sanitize_display(entry.get("display_name"), slug),
        default_reasoning_level=default_lvl, wire_levels=wire, excluded_modes=excluded,
        visibility=visibility, supported_in_api=supported_in_api, priority=safe_prio,
    )


def _run_checked(
    argv: list[str],
    label: str,
    runner: CommandRunner | None,
    timeout: float,
    which_fn: Callable[[str], str | None],
    target_root: Path | str | None,
) -> tuple[bool, bool, str | None, str]:
    """Run argv outside target_root -> (installed, timed_out, error, stdout)."""
    cwd = safe_discovery_cwd(target_root)
    if cwd is None:
        if runner is None and which_fn is not shutil.which and which_fn(argv[0]) is None:
            return False, False, f"{argv[0]} CLI not installed", ""
        return True, False, "no safe discovery directory outside target checkout", ""
    if runner is None:
        safe_env = rio.safe_child_env(cwd, target_root=target_root)
        found = (
            shutil.which(argv[0], path=safe_env.get("PATH", ""))
            if which_fn is shutil.which
            else which_fn(argv[0])
        )
        if found is None:
            return False, False, f"{argv[0]} CLI not installed", ""
        rc, stdout, _stderr = _default_run(argv, cwd, timeout, target_root=target_root, env=safe_env)
    else:
        rc, stdout, _stderr = runner(argv, cwd, timeout)
    if rc == 127:
        return False, False, f"{argv[0]} CLI not installed", ""
    if rc == 124:
        return True, True, f"{label} timed out after {timeout:.1f}s", ""
    if rc == 125 and _stderr == "command_output_decode_error":
        return True, False, f"{label} returned invalid UTF-8 output", ""
    if rc != 0:
        return True, False, f"{label} failed (exit {rc})", ""
    return True, False, None, stdout


def discover_codex_models(
    runner: CommandRunner | None = None,
    timeout: float = 10.0,
    which_fn: Callable[[str], str | None] = shutil.which,
    target_root: Path | str | None = None,
) -> CodexDiscovery:
    """Discover Codex models via `codex debug models` outside the target repo."""
    installed, _, err, stdout = _run_checked(
        ["codex", "debug", "models"], "codex debug models", runner, timeout, which_fn, target_root
    )
    if err is not None:
        return CodexDiscovery(installed, False, err, ())
    try:
        payload = json.loads(stdout)
    except (ValueError, RecursionError):
        return CodexDiscovery(True, False, "codex debug models returned invalid JSON", ())
    raw_models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(raw_models, list):
        return CodexDiscovery(True, False, "unexpected codex models payload shape", ())
    parsed = [m for e in raw_models if isinstance(e, dict) and (m := _parse_codex_entry(e))]
    return CodexDiscovery(True, True, None, tuple(parsed))


def _parse_agy_line(raw_line: str) -> tuple[str, str, str | None, str | None, str] | None:
    line = raw_line.split("\r")[-1].strip()
    if not line or line.lower().startswith("fetching "):
        return None
    parts = line.split("\t", 1) if "\t" in line else re.split(r"\s{2,}", line, maxsplit=1)
    if len(parts) != 2:
        return None
    model_id = parts[0].strip()
    raw_display = parts[1].strip()
    if not raw_display or not _is_valid_model_id(model_id, require_separator=True):
        return None
    if not model_id.startswith(rrp.KNOWN_MODEL_PREFIXES):
        return None

    base, level, mode = rcr.split_model_suffix(model_id)
    if level or mode:
        cleaned = _sanitize_display(re.sub(r"\s*\([^)]+\)\s*$", "", raw_display).strip(), base)
        return base, model_id, level, mode, cleaned
    return model_id, model_id, None, None, _sanitize_display(raw_display, model_id)


def _parse_agy_output(stdout: str) -> tuple[DiscoveredAgyModel, ...]:
    grouped: dict[str, dict[str, Any]] = {}
    for raw_line in stdout.splitlines():
        parsed = _parse_agy_line(raw_line)
        if parsed is None:
            continue
        base, model_id, level, mode, display = parsed
        bucket = grouped.setdefault(
            base, {"display_name": display, "aliases": [], "levels": [], "modes": []}
        )
        if model_id not in bucket["aliases"]:
            bucket["aliases"].append(model_id)
        if level and level not in bucket["levels"]:
            bucket["levels"].append(level)
        if mode and mode not in bucket["modes"]:
            bucket["modes"].append(mode)
    return tuple(
        DiscoveredAgyModel(
            base_model_id=base, display_name=info["display_name"],
            aliases=tuple(info["aliases"]),
            wire_levels=tuple(x for x in rrp.CANONICAL_THINKING_LEVELS if x in info["levels"]),
            excluded_modes=tuple(info["modes"]),
        )
        for base, info in grouped.items()
    )


def discover_agy_models(
    runner: CommandRunner | None = None,
    timeout: float = 6.0,
    which_fn: Callable[[str], str | None] = shutil.which,
    target_root: Path | str | None = None,
) -> AgyDiscovery:
    """Discover Antigravity models via `agy models` with a short bounded timeout."""
    installed, timed_out, err, stdout = _run_checked(
        ["agy", "models"], "agy models", runner, timeout, which_fn, target_root
    )
    if err is not None:
        return AgyDiscovery(installed, False, timed_out, err, ())
    parsed = _parse_agy_output(stdout)
    if not parsed:
        return AgyDiscovery(True, False, False, "agy models returned no models", ())
    return AgyDiscovery(True, True, False, None, parsed)


def _extract_effort_option_block(help_text: str) -> str | None:
    """Extract only the `--effort` option declaration and its own continuation lines."""
    lines = help_text.splitlines()
    for idx, line in enumerate(lines):
        m = _EFFORT_OPT_RX.match(line)
        if not m:
            continue
        opt_indent = len(m.group(1).expandtabs(4))
        collected = [line.strip()]
        for nxt in lines[idx + 1 :]:
            stripped = nxt.strip()
            if not stripped:
                break
            lead = nxt[: len(nxt) - len(nxt.lstrip(" \t"))]
            if len(lead.expandtabs(4)) <= opt_indent or _FLAG_START_RX.match(stripped):
                break
            collected.append(stripped)
        return " ".join(collected)
    return None


def _parse_claude_effort_levels(help_text: str) -> tuple[str, ...]:
    return rcr.parse_claude_effort_levels(_extract_effort_option_block(help_text))


def discover_claude_cli(
    runner: CommandRunner | None = None,
    timeout: float = 5.0,
    which_fn: Callable[[str], str | None] = shutil.which,
    target_root: Path | str | None = None,
) -> ClaudeDiscovery:
    """Inspect `claude --help` outside the target repo for wire effort levels."""
    installed, _, err, stdout = _run_checked(
        ["claude", "--help"], "claude --help", runner, timeout, which_fn, target_root
    )
    if err is not None:
        return ClaudeDiscovery(installed, False, err, ())
    ordered = _parse_claude_effort_levels(stdout)
    if not ordered:
        return ClaudeDiscovery(
            True, True, "installed claude CLI does not advertise --effort levels", ()
        )
    return ClaudeDiscovery(True, True, None, ordered)


def _read_credential_free_glm_file(profile_path: Path) -> tuple[dict[str, str], str | None]:
    """Read ONLY a non-symlink regular `glm-models.json` file (never settings.json)."""
    text, err = rio.read_safe_regular_file(
        profile_path, rio.GLM_ALLOWED_NAMES, max_bytes=65_536
    )
    if text is None or err is not None:
        return {}, None
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError):
        return {}, None
    if not isinstance(raw, dict):
        return {}, None
    raw_models = (
        raw.get("models") if isinstance(raw.get("models"), dict) else raw.get("token_to_wire")
    )
    token_map: dict[str, str] = {}
    if isinstance(raw_models, dict):
        for tok in ("opus", "sonnet", "haiku"):
            val = raw_models.get(tok)
            if isinstance(val, str) and _is_valid_model_id(val.strip()):
                token_map[tok] = val.strip()
    fixed_raw = raw.get("fixed_effort")
    fixed = None
    if fixed_raw is not None:
        if not isinstance(fixed_raw, str):
            fixed = rrp.INVALID_CEILING
        elif fixed_raw.strip():
            cand = fixed_raw.strip().lower()
            fixed = cand if _SAFE_MODE_TOKEN_RX.fullmatch(cand) else rrp.INVALID_CEILING
    return token_map, fixed


def _parse_env_effort(cur_env: Mapping[str, str]) -> str | None:
    fixed_raw = (cur_env.get("CLAUDE_CODE_EFFORT_LEVEL") or "").strip().lower()
    if not fixed_raw:
        return None
    return fixed_raw if _SAFE_MODE_TOKEN_RX.fullmatch(fixed_raw) else rrp.INVALID_CEILING


def _combine_fixed_effort(file_fixed: str | None, env_fixed: str | None) -> str | None:
    if file_fixed is None:
        return env_fixed
    if env_fixed is None:
        return file_fixed
    if file_fixed == env_fixed and file_fixed != rrp.INVALID_CEILING:
        return file_fixed
    return rrp.INVALID_CEILING


def _glm_from_process_env(cur_env: Mapping[str, str]) -> GlmProfile | None:
    """Read ONLY allowlisted non-secret GLM model env vars when GLM mode is active."""
    env_cfg = (cur_env.get("CLAUDE_CONFIG_DIR") or "").strip()
    is_glm_env = (cur_env.get("PLAN_EXECUTE_ROUTING_PROVIDER") or "").strip().lower() == "zai" or (
        bool(env_cfg) and env_cfg.rstrip("/").endswith(".claude-glm")
    )
    if not is_glm_env:
        return None
    token_map: dict[str, str] = {}
    for tok, key in (
        ("opus", "ANTHROPIC_DEFAULT_OPUS_MODEL"),
        ("sonnet", "ANTHROPIC_DEFAULT_SONNET_MODEL"),
        ("haiku", "ANTHROPIC_DEFAULT_HAIKU_MODEL"),
    ):
        val = (cur_env.get(key) or "").strip()
        if _is_valid_model_id(val) and not any(m in key.lower() for m in _SECRET_KEY_MARKERS):
            token_map[tok] = val
    if not token_map:
        return None
    return GlmProfile(True, env_cfg or None, token_map, _parse_env_effort(cur_env), "process_env")


def detect_glm_profile(
    config_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> GlmProfile:
    """Detect local GLM profile using ONLY credential-free sources (never settings.json)."""
    cur_env = os.environ if env is None else env
    env_fixed = _parse_env_effort(cur_env)
    candidates: list[Path] = []
    if config_dir is not None:
        candidates.append(config_dir)
    else:
        env_cfg = (cur_env.get("CLAUDE_CONFIG_DIR") or "").strip()
        if env_cfg and env_cfg.rstrip("/").endswith(".claude-glm"):
            candidates.append(Path(env_cfg))
        candidates.append(Path.home() / ".claude-glm")

    for cfg_dir in candidates:
        token_map, file_fixed = _read_credential_free_glm_file(cfg_dir / _GLM_PROFILE_FILENAME)
        if token_map:
            fixed = _combine_fixed_effort(file_fixed, env_fixed)
            return GlmProfile(True, str(cfg_dir), token_map, fixed, "credential_free_glm_profile")

    if config_dir is None or env is not None:
        env_prof = _glm_from_process_env(cur_env)
        if env_prof is not None:
            return env_prof
    return GlmProfile(False, None, {}, None, "absent")
