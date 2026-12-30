#!/usr/bin/env python3
"""SSOT-governed policy-auto dispatch, strict top-level parser, and narrow CLI entrypoints (CC-01).

Standard-library only. Enforces a single top-level council_auto_policy block in canonical
model-routing.yaml (read via O_NOFOLLOW), mints HMAC-signed in-process PolicyAutoGrant objects,
enforces fail-closed egress/Gemini/budget guards, and records metadata-only auto_events.ndjson.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import providers  # noqa: E402
from caller_budget import BudgetExceededError, CallerPolicyError  # noqa: E402
from callers import (  # noqa: E402
    ALLOWED_CALLERS, CALLER_POLICIES, RecursionGuardError, _parse_one_shot_guests,
    assert_not_recursive, run_one_shot,
)
from policy_auto_triggers import (  # noqa: E402, F401
    AUTO_EVENTS_FILENAME, AUTO_TRIGGERS_FILENAME, TRIGGER_LEDGER_SCHEMA, PolicyAutoGrant,
    PolicyAutoSkipError, _mint_policy_auto_grant, append_auto_event, claim_trigger,
    read_regular_file_nofollow, release_trigger, trigger_consumed,
    validate_trigger_and_derive_brief, verify_auto_events_writable, verify_policy_auto_grant,
)
from providers import (  # noqa: E402
    DEFAULT_DENY_TERMS, DEFAULT_MAX_OUTPUT_BYTES, DEFAULT_TIMEOUT_S,
    NON_CONFIDENTIAL_TOKEN, SUPPORTED_GUESTS, CouncilError, CouncilInputError, PrivacyConfig,
    PrivacyGateError, UnsupportedModeError, _blocked_default_terms, _find_deny_term, _load_egress_modules,
    format_outgoing_payload,
)
from room import resolve_private_state_root  # noqa: E402

POLICY_BLOCK_KEY = "council_auto_policy"
REQUIRED_POLICY_KEYS: frozenset[str] = frozenset({
    "enabled", "allowed_callers", "allowed_operations", "allowed_guests", "require_strict_isolation",
})
ALLOWED_AUTO_OPERATIONS: frozenset[str] = frozenset({"one_shot"})
_FAMILY_TO_GUEST: dict[str, str] = {
    "anthropic": "claude", "claude": "claude", "openai": "codex", "codex": "codex",
    "google": "gemini", "gemini": "gemini",
}
_POLICY_KEY_ANY_RE = re.compile(
    rf"^\s*(?:(?:-\s*)?['\"]?{re.escape(POLICY_BLOCK_KEY)}['\"]?\s*:(.*)|\?\s*['\"]?{re.escape(POLICY_BLOCK_KEY)}['\"]?(?:\s|$).*)$"
)
_IDENT_RE = re.compile(r"^[a-z_]+$")
_mint_grant = _mint_policy_auto_grant


@dataclass(frozen=True)
class CouncilAutoPolicy:
    enabled: bool
    allowed_callers: tuple[str, ...]
    allowed_operations: tuple[str, ...]
    allowed_guests: tuple[str, ...]
    require_strict_isolation: bool


def _strip_inline_comment(raw: str) -> str:
    in_single = in_double = False
    for idx, ch in enumerate(raw):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (idx == 0 or raw[idx - 1].isspace()):
            return raw[:idx].rstrip()
    return raw.rstrip()


def _parse_strict_bool(raw: str, key: str) -> bool:
    if raw in ("true", "false"):
        return raw == "true"
    raise PolicyAutoSkipError("policy_malformed", f"council_auto_policy.{key} must be strict boolean true/false, got {raw!r}")


def _parse_scalar_token(raw: str, key: str) -> str:
    token = raw.strip()
    if not token:
        raise PolicyAutoSkipError("policy_malformed", f"empty list item in council_auto_policy.{key}")
    if token[0] in {"'", '"'} or token[-1] in {"'", '"'}:
        if len(token) < 2 or token[0] != token[-1]:
            raise PolicyAutoSkipError("policy_malformed", f"unmatched quote in council_auto_policy.{key}: {raw!r}")
        inner = token[1:-1]
        if not inner or inner != inner.strip() or any(ch in inner for ch in "[]{}:'\""):
            raise PolicyAutoSkipError("policy_malformed", f"invalid quoted item in council_auto_policy.{key}: {raw!r}")
        return inner
    if any(ch in token for ch in "[]{}:'\"") or any(ch.isspace() for ch in token):
        raise PolicyAutoSkipError("policy_malformed", f"invalid list item {raw!r} in council_auto_policy.{key}")
    return token


def _parse_inline_list(raw: str, key: str) -> list[str]:
    if not (raw.startswith("[") and raw.endswith("]")):
        raise PolicyAutoSkipError("policy_malformed", f"council_auto_policy.{key} must be a YAML list")
    inner = raw[1:-1].strip()
    if not inner:
        raise PolicyAutoSkipError("policy_malformed", f"council_auto_policy.{key} must be a non-empty list")
    return [_parse_scalar_token(part, key) for part in inner.split(",")]


def _parse_policy_entries(body: list[tuple[int, str]]) -> dict[str, Any]:
    if not body:
        raise PolicyAutoSkipError("policy_malformed", "council_auto_policy block is empty")
    base_indent, raw_map, idx = body[0][0], {}, 0
    while idx < len(body):
        indent, content = body[idx]
        if indent != base_indent or ":" not in content:
            raise PolicyAutoSkipError("policy_malformed", f"malformed line in council_auto_policy: {content!r}")
        key, _, rest = content.partition(":")
        if rest and not rest[0].isspace():
            raise PolicyAutoSkipError("policy_malformed", f"missing whitespace after ':' in council_auto_policy.{key}")
        val = rest.strip()
        if not _IDENT_RE.fullmatch(key) or key in raw_map:
            raise PolicyAutoSkipError("policy_malformed", f"invalid or duplicate key {key!r} in council_auto_policy")
        if val:
            raw_map[key] = val
            idx += 1
            continue
        items, item_indent = [], None
        idx += 1
        while idx < len(body) and body[idx][0] > base_indent:
            cur_indent, item_text = body[idx]
            if item_indent is None:
                item_indent = cur_indent
            elif cur_indent != item_indent:
                raise PolicyAutoSkipError("policy_malformed", f"inconsistent list indentation under council_auto_policy.{key}")
            if not item_text.startswith("- "):
                raise PolicyAutoSkipError("policy_malformed", f"nested mapping not allowed under council_auto_policy.{key}")
            items.append(_parse_scalar_token(item_text[2:], key))
            idx += 1
        if not items:
            raise PolicyAutoSkipError("policy_malformed", f"council_auto_policy.{key} has empty block value")
        raw_map[key] = items
    return raw_map


def _validate_policy_list(raw_val: Any, key: str, valid_set: set[str] | frozenset[str]) -> tuple[str, ...]:
    items = raw_val if isinstance(raw_val, list) else _parse_inline_list(str(raw_val), key)
    if not items or len(set(items)) != len(items):
        raise PolicyAutoSkipError("policy_malformed", f"council_auto_policy.{key} must be non-empty with unique entries")
    bad = [item for item in items if item not in valid_set]
    if bad:
        raise PolicyAutoSkipError("policy_malformed", f"council_auto_policy.{key} contains unknown value(s): {bad!r}")
    return tuple(items)


def _extract_single_policy_block(ssot_text: str) -> list[tuple[int, str]]:
    block_count, in_block, body = 0, False, []
    for raw_line in ssot_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        leading = raw_line[: len(raw_line) - len(raw_line.lstrip())]
        if "\t" in leading:
            raise PolicyAutoSkipError("policy_malformed", "tab indentation is forbidden in SSOT")
        indent = len(leading)
        no_comment = _strip_inline_comment(raw_line)
        m = _POLICY_KEY_ANY_RE.match(raw_line)
        if POLICY_BLOCK_KEY in no_comment or m:
            if not m or indent != 0 or not raw_line.startswith(f"{POLICY_BLOCK_KEY}:"):
                raise PolicyAutoSkipError("policy_malformed", "nested, tagged, flow, quoted, or spaced council_auto_policy block is forbidden")
            if _strip_inline_comment(m.group(1)).strip():
                raise PolicyAutoSkipError("policy_malformed", "council_auto_policy header must not carry an inline value")
            block_count += 1
            if block_count > 1:
                raise PolicyAutoSkipError("policy_malformed", "duplicate council_auto_policy blocks are forbidden")
            in_block = True
            continue
        if in_block:
            if indent == 0:
                in_block = False
            elif (cleaned := _strip_inline_comment(stripped)):
                body.append((indent, cleaned))
    if block_count == 0:
        raise PolicyAutoSkipError("policy_disabled", "council_auto_policy block is absent from model-routing.yaml")
    return body


def parse_council_auto_policy(ssot_text: str) -> CouncilAutoPolicy:
    """Strictly parse a SINGLE top-level council_auto_policy block; fail closed on any defect."""
    if not isinstance(ssot_text, str):
        raise PolicyAutoSkipError("policy_malformed", "SSOT content must be a string")
    raw_map = _parse_policy_entries(_extract_single_policy_block(ssot_text))
    if set(raw_map) != REQUIRED_POLICY_KEYS:
        missing = sorted(REQUIRED_POLICY_KEYS - set(raw_map))
        extra = sorted(set(raw_map) - REQUIRED_POLICY_KEYS)
        raise PolicyAutoSkipError("policy_malformed", f"council_auto_policy keys mismatch (missing={missing}, extra={extra})")
    if not isinstance(raw_map["enabled"], str) or not isinstance(raw_map["require_strict_isolation"], str):
        raise PolicyAutoSkipError("policy_malformed", "boolean fields in council_auto_policy must be scalars")
    enabled = _parse_strict_bool(raw_map["enabled"], "enabled")
    if _parse_strict_bool(raw_map["require_strict_isolation"], "require_strict_isolation") is not True:
        raise PolicyAutoSkipError("policy_malformed", "council_auto_policy.require_strict_isolation must be true")
    callers_t = _validate_policy_list(raw_map["allowed_callers"], "allowed_callers", set(ALLOWED_CALLERS))
    ops_t = _validate_policy_list(raw_map["allowed_operations"], "allowed_operations", ALLOWED_AUTO_OPERATIONS)
    guests_t = _validate_policy_list(raw_map["allowed_guests"], "allowed_guests", set(SUPPORTED_GUESTS))
    if not enabled:
        raise PolicyAutoSkipError("policy_disabled", "council_auto_policy.enabled is false")
    return CouncilAutoPolicy(True, callers_t, ops_t, guests_t, True)


def load_council_auto_policy(*, ssot_path: Path | None = None) -> tuple[CouncilAutoPolicy, str]:
    """Load and strictly parse canonical model-routing.yaml via O_NOFOLLOW (ssot_path for tests only)."""
    target = providers.DEFAULT_SSOT_PATH if ssot_path is None else ssot_path
    ssot_text = read_regular_file_nofollow(
        target, missing_reason="policy_disabled", error_reason="policy_malformed", label="routing SSOT",
    )
    return parse_council_auto_policy(ssot_text), ssot_text


def _guest_cleared_for_repo(guest: str, restricted_hit: str | None, codex_ok: bool) -> bool:
    if guest == "gemini":
        return False  # providers.py forbids ephemeral gemini for one_shot
    return ((not restricted_hit) or codex_ok) if guest == "codex" else (not restricted_hit)


def available_auto_guests(repo_root: Path, *, exclude_family: str | None = None) -> list[str]:
    """Return policy-allowed, egress-cleared one-shot guests for repo_root, excluding exclude_family."""
    try:
        policy, ssot_text = load_council_auto_policy()
    except PolicyAutoSkipError:
        return []
    if not isinstance(repo_root, Path) or not (real_repo := Path(os.path.realpath(str(repo_root)))).is_dir():
        return []
    egress, ssot_policy = _load_egress_modules()
    restricted_hit = egress._find_restricted(real_repo, ssot_policy._content_allowlist(ssot_text))
    codex_ok = bool(ssot_policy._egress_opt_in(ssot_text, real_repo))
    excluded = _FAMILY_TO_GUEST.get((exclude_family or "").strip().lower())
    paths = "\n".join((str(repo_root), os.path.abspath(str(repo_root)), str(real_repo)))
    return [g for g in policy.allowed_guests if g != excluded and _guest_cleared_for_repo(g, restricted_hit, codex_ok)
            and not _find_deny_term(paths, _blocked_default_terms(ssot_policy, [g], ssot_text))]


def _check_guest_egress(
    guest: str, brief: str, restricted_hit: str | None, codex_ok: bool, google_ok: bool, egress: Any,
    deny_terms: tuple[str, ...], google_client: bool = False,
) -> str | None:
    if guest == "gemini" and not (google_ok or google_client):
        return "destination gemini blocked: missing unexpired google_egress_opt_ins entry"
    if restricted_hit and not {"codex": codex_ok, "gemini": google_ok}.get(guest, False):
        return f"destination {guest} blocked on restricted project: {restricted_hit}"
    payload = format_outgoing_payload(guest, brief)
    if payload != brief:
        if (p_hit := _find_deny_term(payload, deny_terms)):
            return f"destination {guest} payload matched denylist term {p_hit!r}"
        if (p_sec := egress._text_hit(payload, f"council_{guest}.txt")):
            return f"destination {guest} payload blocked by gitleaks ({p_sec})"
    return None


def _has_env_marker(d: Path) -> bool:
    with contextlib.suppress(OSError):
        return any(e.name.lower().startswith(".env") for e in os.scandir(d))
    return False


def _artifact_check_roots(art_path: Path, real_repo: Path) -> list[Path]:
    real_art = Path(os.path.realpath(str(art_path)))
    art_dir = real_art if real_art.is_dir() else real_art.parent
    inside_repo = art_dir == real_repo or str(art_dir).startswith(str(real_repo) + os.sep)
    if art_dir == real_repo:
        return []
    roots: list[Path] = [] if inside_repo else [art_dir]
    home = Path(os.path.realpath(os.path.expanduser("~")))
    for cur in (art_dir, *art_dir.parents):
        if (inside_repo and cur == real_repo) or cur == home or cur.parent == cur:
            break
        is_git = (cur / ".git").exists()
        if (is_git or _has_env_marker(cur)) and cur not in roots:
            roots.append(cur)
        if is_git:
            break
    return roots


def _check_artifacts_egress(
    artifact_paths: list[Path] | None, real_repo: Path, brief: str, guests: list[str],
    ssot_text: str, egress: Any, ssot_policy: Any, allowlist: Any, deny_terms: tuple[str, ...],
) -> tuple[bool, bool, str | None]:
    seen_roots: set[Path] = set()
    for art in artifact_paths or ():
        for cand in (str(art), os.path.abspath(str(art)), os.path.realpath(str(art))):
            if (hit := _find_deny_term(cand, deny_terms)):
                return False, False, f"trigger artifact path matched confidential denylist term {hit!r}"
        for check_dir in _artifact_check_roots(art, real_repo):
            if check_dir in seen_roots or not check_dir.is_dir():
                continue
            seen_roots.add(check_dir)
            if not (art_rest := egress._find_restricted(check_dir, allowlist)):
                continue
            art_codex_ok = bool(ssot_policy._egress_opt_in(ssot_text, check_dir))
            art_google_ok = bool(ssot_policy._google_egress_opt_in(ssot_text, check_dir))
            for guest in guests:
                if (err := _check_guest_egress(guest, brief, art_rest, art_codex_ok, art_google_ok, egress, deny_terms)):
                    return True, art_google_ok, err
    return False, True, None


def _check_auto_egress(
    repo_root: Path, brief: str, guests: list[str], ssot_text: str, *, artifact_paths: list[Path] | None = None,
) -> tuple[bool, bool, str | None]:
    real_repo = Path(os.path.realpath(str(repo_root)))
    if not real_repo.is_dir():
        return False, False, f"project root does not exist: {repo_root}"
    egress, ssot_policy = _load_egress_modules()
    deny_terms = _blocked_default_terms(ssot_policy, guests, ssot_text)
    for cand in (str(repo_root), os.path.abspath(str(repo_root)), str(real_repo)):
        if (hit := _find_deny_term(cand, deny_terms)):
            return False, False, f"project path matched confidential denylist term {hit!r}"
    if (hit := _find_deny_term(brief, deny_terms)):
        return False, False, f"brief matched confidential denylist term {hit!r}"
    if (secret_hit := egress._text_hit(brief, "council_brief.txt")):
        return False, False, f"brief blocked by gitleaks ({secret_hit})"
    allowlist = ssot_policy._content_allowlist(ssot_text)
    restricted_hit = egress._find_restricted(real_repo, allowlist)
    google_ok, codex_ok = bool(ssot_policy._google_egress_opt_in(ssot_text, real_repo)), bool(ssot_policy._egress_opt_in(ssot_text, real_repo))
    google_client = ssot_policy.client_path_approved(ssot_text, real_repo, "google")
    for guest in guests:
        if (err := _check_guest_egress(guest, brief, restricted_hit, codex_ok, google_ok, egress, deny_terms, google_client)):
            return bool(restricted_hit), google_ok, err
    art_rest, art_google_ok, art_err = _check_artifacts_egress(artifact_paths, real_repo, brief, guests, ssot_text, egress, ssot_policy, allowlist, deny_terms)
    if art_err is not None:
        return bool(restricted_hit) or art_rest, google_ok and art_google_ok, art_err
    return bool(restricted_hit), google_ok, None


def _resolve_auto_guests(
    policy: CouncilAutoPolicy, caller_pol: Any, repo_root: Path,
    guests: list[str] | None, exclude_family: str | None,
) -> list[str]:
    if guests is None:
        selected = available_auto_guests(repo_root, exclude_family=exclude_family)[: caller_pol.max_initial_guests]
        if not selected:
            raise PrivacyGateError("no policy-allowed, egress-cleared guests available for automatic dispatch")
        return selected
    try:
        eff = _parse_one_shot_guests(guests, allow_duplicates=False)
    except CouncilInputError as exc:
        raise PolicyAutoSkipError("guest_not_allowed", str(exc)) from exc
    disallowed = [g for g in eff if g not in policy.allowed_guests]
    if not eff or disallowed:
        raise PolicyAutoSkipError("guest_not_allowed", f"guest(s) {disallowed or eff!r} not allowed by council_auto_policy")
    excluded = _FAMILY_TO_GUEST.get((exclude_family or "").strip().lower())
    if excluded and excluded in eff:
        raise PolicyAutoSkipError("guest_not_allowed", f"guest {excluded!r} excluded by exclude_family={exclude_family!r}")
    if len(eff) > caller_pol.max_initial_guests:
        raise BudgetExceededError(f"caller {caller_pol.caller_id!r} requested {len(eff)} guests > limit {caller_pol.max_initial_guests}")
    return eff


def _post_claim_skip_reason(exc: BaseException) -> str:
    for cls, code in (
        (RecursionGuardError, "recursion_blocked"), (BudgetExceededError, "shared_budget_exhausted"),
        (PrivacyGateError, "egress_refused"), (UnsupportedModeError, "unsupported_mode"), (CouncilInputError, "invalid_input"),
    ):
        if isinstance(exc, cls):
            return code
    return "policy_refused"


def dispatch_authorized_one_shot(
    *, caller: str, trigger_kind: str, trigger_artifact: Any, repo_root: Path,
    guests: list[str] | None = None, budget_token: str | None = None, state_root: Path | None = None,
    exclude_family: str | None = None,
    models: dict[str, str] | None = None, efforts: dict[str, str] | None = None,
    executables: dict[str, str] | None = None, timeout_s: int = DEFAULT_TIMEOUT_S,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES, isolation_mode: str = "strict",
    synthetic: bool = False, proposed_brief: str | None = None,
) -> dict[str, Any]:
    """Authorize and dispatch one bounded policy-auto Council consultation with full telemetry."""
    eff_guests: list[str] = list(guests or [])
    restricted_flag = google_ok = egress_ok = False
    egress_err: str | None = None

    def _log(status: str, calls: int, skip_reason: str | None) -> None:
        with contextlib.suppress(CouncilError, OSError):
            append_auto_event(
                state_root=state_root, repo_root=repo_root, caller=caller, trigger_kind=trigger_kind,
                budget_token=budget_token, status=status, providers_called=calls, guests=eff_guests,
                egress_cleared=egress_ok, egress_violation_reason=egress_err,
                restricted_hit=restricted_flag, google_opt_in_verified=google_ok,
                skip_reason=skip_reason, synthetic=synthetic,
            )

    try:
        assert_not_recursive()
        if isolation_mode != "strict":
            _log("skipped", 0, "unsupported_mode")
            raise UnsupportedModeError(f"policy-auto requires strict isolation mode, got {isolation_mode!r}")
        policy, ssot_text = load_council_auto_policy()
        norm_caller = caller.strip().lower() if isinstance(caller, str) else ""
        if norm_caller not in CALLER_POLICIES or norm_caller not in policy.allowed_callers or "one_shot" not in policy.allowed_operations:
            raise PolicyAutoSkipError("caller_not_allowed", f"caller {caller!r} is not allowed by council_auto_policy")
        eff_guests = _resolve_auto_guests(policy, CALLER_POLICIES[norm_caller], repo_root, guests, exclude_family)
        artifact_paths: list[Path] = []
        trigger_key, brief = validate_trigger_and_derive_brief(
            trigger_kind, trigger_artifact, proposed_brief=proposed_brief, artifact_paths=artifact_paths,
        )
        real_repo, real_state = resolve_private_state_root(repo_root, state_root, create=True)
        if trigger_consumed(real_repo, real_state, norm_caller, trigger_key):
            raise PolicyAutoSkipError("trigger_already_consumed", f"trigger already consumed for {norm_caller}:{trigger_kind}")
        restricted_flag, google_ok, egress_err = _check_auto_egress(repo_root, brief, eff_guests, ssot_text, artifact_paths=artifact_paths)
        if egress_err is not None:
            raise PrivacyGateError(egress_err)
        verify_auto_events_writable(state_root, repo_root)
        egress_ok = True
        claim_trigger(real_repo, real_state, norm_caller, trigger_kind, trigger_key)
    except RecursionGuardError:
        _log("skipped", 0, "recursion_blocked")
        raise
    except PolicyAutoSkipError as exc:
        egress_ok = False
        _log("skipped", 0, exc.skip_reason)
        raise
    except BudgetExceededError:
        _log("skipped", 0, "shared_budget_exhausted")
        raise
    except PrivacyGateError as exc:
        egress_ok, egress_err = False, egress_err or str(exc)
        _log("skipped", 0, "egress_refused")
        raise

    grant = _mint_policy_auto_grant(caller=norm_caller, guests=eff_guests, real_repo=real_repo, brief=brief, trigger_kind=trigger_kind, trigger_key=trigger_key)
    privacy = PrivacyConfig(brief_approved=True, payload_clearance_token=NON_CONFIDENTIAL_TOKEN, deny_terms=DEFAULT_DENY_TERMS, isolation_mode="strict")
    try:
        result = run_one_shot(
            repo_root=repo_root, privacy=privacy, caller=norm_caller, guests=eff_guests, brief=brief,
            models=models, efforts=efforts, executables=executables, timeout_s=timeout_s,
            max_output_bytes=max_output_bytes, budget_token=budget_token, state_root=state_root,
            dispatch_mode="policy-auto", policy_auto_grant=grant,
        )
    except (BudgetExceededError, PrivacyGateError, RecursionGuardError, CallerPolicyError, UnsupportedModeError, CouncilInputError) as exc:
        release_trigger(real_repo, real_state, norm_caller, trigger_key)
        if isinstance(exc, PrivacyGateError):
            egress_ok, egress_err = False, str(exc)
        _log("skipped", 0, _post_claim_skip_reason(exc))
        raise
    _log(str(result.get("status", "error")), int(result.get("providers_called", 0)), None)
    return {**result, "dispatch_mode": "policy-auto", "trigger_kind": trigger_kind, "egress_cleared": True}


def _build_cli() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Narrow trigger-validating policy-auto entrypoints for /council.")
    sub = ap.add_subparsers(dest="subcommand", required=True)
    for name, default_caller, help_text in (
        ("run-design-comparison", "plan-builder", "Policy-auto one-shot for a validated plan spec design comparison"),
        ("run-review-inquiry", "adversarial-review", "Policy-auto one-shot for a validated review dispute"),
        ("run-worth-adopting-challenge", "worth-adopting", "Policy-auto one-shot for a validated worth-adopting artifact"),
    ):
        p = sub.add_parser(name, help=help_text)
        for flag, default in (("--caller", default_caller), ("--repo-root", str(Path.cwd())), ("--exclude-family", None), ("--budget-token", None), ("--state-root", None)):
            p.add_argument(flag, default=default)
        p.add_argument("--guest", dest="guests", action="append", default=None)
        p.add_argument("--synthetic", action="store_true")
        if name == "run-design-comparison":
            p.add_argument("--spec", required=True, help="Path to plan spec.json or plan directory")
            p.add_argument("--item-id", default=None, help="Optional Aurora spec item id to compare")
        elif name == "run-review-inquiry":
            for flag in ("--artifact", "--findings-a", "--findings-b"):
                p.add_argument(flag, default=None)
        else:
            p.add_argument("--artifact", required=True, help="Path to worth-adopting JSON or Markdown artifact")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    kind_map = {"run-design-comparison": "design_comparison", "run-review-inquiry": "review_inquiry", "run-worth-adopting-challenge": "worth_adopting_challenge"}
    if args.subcommand == "run-design-comparison":
        artifact: Any = {"spec": Path(args.spec), "item_id": args.item_id} if args.item_id else Path(args.spec)
    else:
        artifact = ({"findings_a": args.findings_a, "findings_b": args.findings_b} if (args.findings_a or args.findings_b) else Path(args.artifact or "")) if args.subcommand == "run-review-inquiry" else Path(args.artifact)
    try:
        res = dispatch_authorized_one_shot(
            caller=args.caller, trigger_kind=kind_map[args.subcommand], trigger_artifact=artifact,
            repo_root=Path(args.repo_root), guests=args.guests, exclude_family=args.exclude_family,
            budget_token=args.budget_token, state_root=Path(args.state_root) if args.state_root else None, synthetic=bool(args.synthetic),
        )
    except CouncilError as exc:
        payload = {"status": "refused", "error_type": type(exc).__name__, "error": str(exc), **({"skip_reason": exc.skip_reason} if isinstance(exc, PolicyAutoSkipError) else {})}
        print(json.dumps(payload, indent=2), file=sys.stderr)
        return 2
    sys.stdout.write(json.dumps(res, indent=2) + "\n")
    return 0 if res.get("status") == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
