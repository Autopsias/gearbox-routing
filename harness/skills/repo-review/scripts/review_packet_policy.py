#!/usr/bin/env python3
"""review_packet_policy.py — trusted Gearbox egress policy and path exclusion rules.

Stdlib-only with zero hard imports of skills/plan-execute/scripts/*.
Parses policy strictly through review_yaml under codex_peer.data_sensitivity_guard,
preserves exact canonical path casing, enforces the fail-closed host clock with no
caller override, and re-verifies live policy file digests at dispatch.
"""
from __future__ import annotations

import datetime
import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import review_io as rio
import review_packet_approvals as rpa
import review_yaml as ryaml

CONFIGURED_EXTERNAL_PROVIDERS: frozenset[str] = frozenset({
    "anthropic",
    "openai",
    "google",
    "zai",
})
LOCAL_DESTINATIONS: frozenset[str] = frozenset({"current_session"})
ALL_KNOWN_DESTINATIONS: frozenset[str] = CONFIGURED_EXTERNAL_PROVIDERS | LOCAL_DESTINATIONS

# The first six are examples. Your own clients: one name per line in ~/.claude/client-names.txt
DEFAULT_CONFIDENTIAL_DENY_TERMS: tuple[str, ...] = (
    "globex",
    "globexenergy",
    "globex.com",
    "initech",
    "vandelay",
    "hooli",
    "client-confidential",
    "strictly-confidential",
    "do-not-distribute",
) + rpa.own_client_names()

_SENSITIVE_DIR_NAMES: frozenset[str] = frozenset({
    ".aws",
    ".ssh",
    ".gnupg",
    ".kube",
    "keychains",
})
_SENSITIVE_SUFFIXES: tuple[str, ...] = (".pem", ".key", ".p12", ".pfx", ".jks", ".kdbx")
_SENSITIVE_BASENAMES: frozenset[str] = frozenset({
    "settings.local.json",
    "credentials",
    "credentials.json",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "npmrc",
    ".npmrc",
    ".pypirc",
    ".netrc",
})
_RAW_LOG_SUFFIXES: tuple[str, ...] = (".log", ".jsonl", ".ndjson")
_RAW_LOG_DIRS: frozenset[str] = frozenset({"logs", ".pytest_cache", ".mypy_cache", ".ruff_cache"})
_PRIOR_FINDINGS_DIRS: frozenset[str] = frozenset({"_evidence", ".review-cache"})
_CONVERSATION_DIRS: frozenset[str] = frozenset({"transcripts"})
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class TrustedPolicy:
    loaded: bool
    routing_path: str | None
    raw_text: str
    has_data_sensitivity_guard: bool
    error: str | None = None
    real_routing_path: str | None = None
    bound_target_root: str | None = None
    content_sha256: str = ""


@dataclass(frozen=True)
class AuthorizationDecision:
    destination_provider: str
    allowed: bool
    reason: str
    opt_in_used: str | None = None


def current_date_iso() -> str:
    """Return the fail-closed current calendar date (later of local and UTC)."""
    local_day = datetime.date.today()
    utc_day = datetime.datetime.now(datetime.timezone.utc).date()
    return max(local_day, utc_day).isoformat()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_env_name(name: str) -> bool:
    return name.lower().startswith(".env")


BACKSLASH_IS_SEP: bool = os.sep == "\\" or os.altsep == "\\"


def normalize_relpath(rel_path: str) -> str:
    """Normalize a relative path using only the host path separator (never rewrite POSIX '\\')."""
    posix = rel_path.replace("\\", "/") if BACKSLASH_IS_SEP else rel_path
    while posix.startswith("./"):
        posix = posix[2:]
    return posix.lstrip("/")


def split_relpath_strict(rel_path: str) -> tuple[str, ...] | None:
    """Split a canonical relative path on host separators without stripping or rewriting POSIX '\\'."""
    if not rel_path or "\x00" in rel_path:
        return None
    posix = rel_path.replace("\\", "/") if BACKSLASH_IS_SEP else rel_path
    if posix.startswith("/") or posix.endswith("/") or "//" in posix:
        return None
    parts = tuple(posix.split("/"))
    if any(seg in {"", ".", ".."} for seg in parts):
        return None
    return parts


def is_inside(candidate: str, root: str) -> bool:
    if root == os.path.sep:
        return True
    return candidate == root or candidate.startswith(root + os.sep)


def _policy_inside_target_or_checkout(real_policy: str, real_target: str) -> bool:
    if is_inside(real_policy, real_target):
        return True
    target_git = rio._git_root_for(real_target)
    return bool(target_git and target_git != os.path.sep and is_inside(real_policy, target_git))


def _policy_path_segments(real_policy: str) -> list[str] | None:
    p = Path(real_policy)
    if not p.is_absolute() or p.name not in rio.ROUTING_ALLOWED_NAMES:
        return None
    if rio.is_forbidden_filename(p.name) or any(part.lower() in _SENSITIVE_DIR_NAMES for part in p.parts[:-1]):
        return None
    parts = [seg for seg in p.parts[1:] if seg]
    return parts if parts and all(seg not in {".", ".."} for seg in parts) else None


def _read_leaf_policy_bytes(cur_fd: int, leaf: str, max_bytes: int) -> tuple[bytes | None, str | None]:
    lst = os.lstat(leaf, dir_fd=cur_fd)
    if stat.S_ISLNK(lst.st_mode):
        return None, "symlink_rejected"
    if not stat.S_ISREG(lst.st_mode):
        return None, "not_regular_file"
    if lst.st_size > max_bytes:
        return None, "file_too_large"
    leaf_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    leaf_fd = os.open(leaf, leaf_flags, dir_fd=cur_fd)
    try:
        fst = os.fstat(leaf_fd)
        if not stat.S_ISREG(fst.st_mode) or (fst.st_dev, fst.st_ino) != (lst.st_dev, lst.st_ino):
            return None, "not_regular_file"
        if fst.st_size > max_bytes:
            return None, "file_too_large"
        with os.fdopen(leaf_fd, "rb") as handle:
            leaf_fd = -1
            data = handle.read(max_bytes + 1)
    finally:
        if leaf_fd >= 0:
            os.close(leaf_fd)
    return (None, "file_too_large") if len(data) > max_bytes else (data, None)


def _read_pinned_policy_text(real_policy: str, *, max_bytes: int = 2_097_152) -> tuple[str | None, str | None]:
    """Read a canonical policy path by traversing every component from / with O_NOFOLLOW."""
    parts = _policy_path_segments(real_policy)
    if parts is None:
        return None, "disallowed_path"
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    step_flags = dir_flags | getattr(os, "O_NOFOLLOW", 0)
    try:
        cur_fd = os.open(os.path.sep, dir_flags)
    except OSError:
        return None, "open_failed"
    try:
        for seg in parts[:-1]:
            nxt_fd = os.open(seg, step_flags, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = nxt_fd
        data, err = _read_leaf_policy_bytes(cur_fd, parts[-1], max_bytes)
    except FileNotFoundError:
        return None, "not_found"
    except OSError:
        return None, "open_failed"
    finally:
        os.close(cur_fd)
    if data is None:
        return None, err or "open_failed"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "invalid_utf8"


def classify_excluded_relpath(rel_path: str) -> tuple[str, str] | None:
    """Return (category, reason) if rel_path must be excluded from packet content."""
    posix = normalize_relpath(rel_path)
    parts = [p for p in posix.split("/") if p]
    if not parts:
        return None
    low_parts = [p.lower() for p in parts]
    name = low_parts[-1]
    parent_parts = set(low_parts[:-1])

    if any(p == ".git" for p in low_parts):
        return "sensitive_path", "excluded git metadata"
    if any(is_env_name(p) for p in low_parts):
        return "sensitive_path", "excluded .env* file"
    if parent_parts & _SENSITIVE_DIR_NAMES:
        return "sensitive_path", "excluded credential directory"
    if name in _SENSITIVE_BASENAMES or any(name.endswith(s) for s in _SENSITIVE_SUFFIXES):
        return "sensitive_path", "excluded sensitive credential/key file"
    if name.startswith(("id_rsa", "id_ed25519", "secret", "credentials")):
        return "sensitive_path", "excluded sensitive filename"
    if posix.lower().startswith(".claude/settings"):
        return "sensitive_path", "excluded harness settings file"

    if (
        ".claude/projects/" in posix.lower()
        or parent_parts & _CONVERSATION_DIRS
        or name.startswith(("transcript", "conversation_history", "chat_history"))
        or name == "messages.jsonl"
    ):
        return "conversation_history", "excluded conversation history"

    if (
        parent_parts & _PRIOR_FINDINGS_DIRS
        or "findings" in name
        or name.startswith(("review-report", "prior_findings", "review_findings"))
    ):
        return "prior_findings", "excluded prior review findings"

    if parent_parts & _RAW_LOG_DIRS or any(name.endswith(s) for s in _RAW_LOG_SUFFIXES):
        return "raw_log", "excluded raw log output"

    return None


def _extract_guard_mapping(ssot_text: str) -> tuple[dict[str, Any] | None, str | None]:
    """Strictly parse YAML and return ONLY codex_peer.data_sensitivity_guard."""
    try:
        parsed = ryaml.parse_yaml_subset(ssot_text or "")
    except ryaml.YamlParseError as exc:
        return None, f"invalid_policy_yaml: {exc}"
    codex_peer = parsed.get("codex_peer")
    if not isinstance(codex_peer, dict):
        return None, "data_sensitivity_guard block missing"
    guard = codex_peer.get("data_sensitivity_guard")
    if not isinstance(guard, dict) or not guard:
        return None, "data_sensitivity_guard block missing"
    return guard, None


def _valid_iso_date(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not _ISO_DATE_RE.match(s):
        return None
    try:
        datetime.date.fromisoformat(s)
    except ValueError:
        return None
    return s


def _iter_guard_entries(ssot_text: str, block_key: str, path_key: str) -> list[tuple[str, str]]:
    """Return canonical (realpath, expiry) entries strictly inside codex_peer.data_sensitivity_guard."""
    guard, err = _extract_guard_mapping(ssot_text)
    if guard is None or err is not None:
        return []
    entries = guard.get(block_key)
    if not isinstance(entries, list):
        return []
    out: list[tuple[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_path = entry.get(path_key)
        expiry = _valid_iso_date(entry.get("expiry"))
        if not isinstance(raw_path, str) or not raw_path.strip() or expiry is None:
            continue
        canonical = os.path.realpath(os.path.expanduser(raw_path.strip()))
        out.append((canonical, expiry))
    return out


def _parse_content_allowlist_on_day(ssot_text: str, day: str) -> frozenset[str]:
    return frozenset(
        canonical
        for canonical, expiry in _iter_guard_entries(ssot_text, "content_scan_allowlist", "path")
        if expiry >= day
    )


def parse_content_allowlist(ssot_text: str) -> frozenset[str]:
    return _parse_content_allowlist_on_day(ssot_text, current_date_iso())


def _has_unexpired_opt_in_on_day(ssot_text: str, root: Path | str, block_key: str, day: str) -> bool:
    real_root = os.path.realpath(str(root))
    for canonical, expiry in _iter_guard_entries(ssot_text, block_key, "repo_path"):
        if canonical == real_root and expiry >= day:
            return True
    return False


def has_unexpired_opt_in(ssot_text: str, root: Path | str, block_key: str) -> bool:
    return _has_unexpired_opt_in_on_day(ssot_text, root, block_key, current_date_iso())


def load_trusted_policy(
    routing_path: Path | str | None,
    *,
    target_root: Path | str,
) -> TrustedPolicy:
    """Load model-routing.yaml strictly outside target_root and its git checkout; fail closed."""
    if not target_root:
        return TrustedPolicy(False, None, "", False, "unknown_policy: target_root required")
    if routing_path is None:
        return TrustedPolicy(False, None, "", False, "unknown_policy: routing_path missing")
    path = Path(routing_path).expanduser()
    try:
        lst = os.lstat(path)
    except FileNotFoundError:
        return TrustedPolicy(False, str(path), "", False, "unknown_policy: not_found")
    except OSError:
        return TrustedPolicy(False, str(path), "", False, "unknown_policy: stat_failed")
    if stat.S_ISLNK(lst.st_mode):
        return TrustedPolicy(False, str(path), "", False, "unknown_policy: symlink_rejected")
    try:
        real_policy = os.path.realpath(str(path))
        real_target = os.path.realpath(str(target_root))
    except OSError:
        return TrustedPolicy(False, str(path), "", False, "unknown_policy: resolve_failed")
    if _policy_inside_target_or_checkout(real_policy, real_target):
        return TrustedPolicy(
            False,
            str(path),
            "",
            False,
            "policy_inside_target_rejected: project files cannot grant policy",
        )
    text, err = _read_pinned_policy_text(real_policy)
    if text is None:
        return TrustedPolicy(False, str(path), "", False, f"unknown_policy: {err or 'unreadable'}")
    guard, guard_err = _extract_guard_mapping(text)
    if guard is None:
        return TrustedPolicy(
            False,
            str(path),
            text,
            False,
            f"unknown_policy: {guard_err or 'data_sensitivity_guard block missing'}",
        )
    return TrustedPolicy(
        True,
        str(path),
        text,
        True,
        None,
        real_routing_path=real_policy,
        bound_target_root=real_target,
        content_sha256=_sha256_text(text),
    )


def verify_policy_provenance(policy: TrustedPolicy, target_root: Path | str) -> tuple[bool, str | None]:
    """Re-read live policy file on disk via O_NOFOLLOW traversal and verify binding and digest."""
    if not policy.loaded or not policy.has_data_sensitivity_guard:
        return False, policy.error or "unknown_policy"
    if not policy.routing_path or not policy.real_routing_path or not policy.bound_target_root:
        return False, "unknown_policy: policy provenance missing"
    try:
        real_target = os.path.realpath(str(target_root))
        real_policy = os.path.realpath(str(policy.routing_path))
        bound_target = os.path.realpath(str(policy.bound_target_root))
        bound_policy = os.path.realpath(str(policy.real_routing_path))
    except OSError:
        return False, "unknown_policy: provenance resolve_failed"
    if _policy_inside_target_or_checkout(real_policy, real_target) or _policy_inside_target_or_checkout(
        bound_policy, real_target
    ):
        return False, "policy_inside_target_rejected: project files cannot grant policy"
    if real_policy != bound_policy:
        return False, "unknown_policy: policy path changed since load"
    if bound_target != real_target:
        return False, "policy_target_mismatch: policy is not bound to this target_root"
    if not policy.content_sha256:
        return False, "unknown_policy: policy content digest missing"

    live_text, err = _read_pinned_policy_text(real_policy)
    if live_text is None:
        return False, f"unknown_policy: live_policy_unreadable ({err or 'unreadable'})"
    live_sha = _sha256_text(live_text)
    if live_sha != policy.content_sha256 or _sha256_text(policy.raw_text) != policy.content_sha256:
        return False, "unknown_policy: policy_content_changed_or_forged"
    guard, guard_err = _extract_guard_mapping(live_text)
    if guard is None:
        return False, f"unknown_policy: {guard_err or 'data_sensitivity_guard block missing'}"
    return True, None


def find_deny_term(text: str, deny_terms: tuple[str, ...] = DEFAULT_CONFIDENTIAL_DENY_TERMS) -> str | None:
    lowered = text.lower()
    for raw in deny_terms:
        term = raw.strip().lower()
        if term and term in lowered:
            return raw
    return None


def find_deny_term_bytes(data: bytes, deny_terms: tuple[str, ...] = DEFAULT_CONFIDENTIAL_DENY_TERMS) -> str | None:
    lowered = data.lower()
    for raw in deny_terms:
        term_b = raw.strip().lower().encode("ascii", errors="ignore")
        if term_b and term_b in lowered:
            return raw
    return None


def blocked_deny_terms(
    policy: TrustedPolicy, target_root: Path | str, destination: str,
    terms: tuple[str, ...] = DEFAULT_CONFIDENTIAL_DENY_TERMS,
) -> tuple[str, ...]:
    """Terms the owner has not approved for `destination`, read only from the verified trusted policy."""
    parser = rpa.load_client_approvals()
    if parser is None or not verify_policy_provenance(policy, target_root)[0]:
        return terms
    return parser.client_blocked_terms(policy.raw_text, terms, [(destination or "").strip().lower()])


_OPT_IN_BLOCKS: dict[str, tuple[str, str]] = {
    "anthropic": ("anthropic_egress_opt_ins", "restricted_repo_anthropic_opt_in"),
    "openai": ("egress_opt_ins", "restricted_repo_openai_opt_in"),
    "google": ("google_egress_opt_ins", "restricted_repo_google_opt_in"),
}


def _allow_if_same_day(dest: str, day: str, reason: str, opt_in: str | None = None) -> AuthorizationDecision:
    if current_date_iso() != day:
        return AuthorizationDecision(dest, False, "stale_authorization: calendar date changed during authorization")
    return AuthorizationDecision(dest, True, reason, opt_in)


def authorize_destination(
    destination_provider: str,
    policy: TrustedPolicy,
    sensitivity: Any,
) -> AuthorizationDecision:
    """Authorize a single destination provider using trusted Gearbox controls (fail-closed)."""
    dest = (destination_provider or "").strip().lower()
    if dest not in ALL_KNOWN_DESTINATIONS:
        return AuthorizationDecision(dest, False, f"unknown_policy: unknown destination '{dest}'")
    prov_ok, prov_err = verify_policy_provenance(policy, sensitivity.real_root)
    if not prov_ok:
        return AuthorizationDecision(dest, False, prov_err or "unknown_policy")
    if sensitivity.scanner_error is not None or not sensitivity.scanner_ran:
        return AuthorizationDecision(
            dest, False, sensitivity.scanner_error or "scanner_error: sensitivity scanner did not run"
        )
    day = current_date_iso()
    checked_date = getattr(sensitivity, "checked_date", "")
    if not checked_date or checked_date != day:
        return AuthorizationDecision(dest, False, "stale_sensitivity_scan: calendar date changed since repository scan")
    if sensitivity.is_clean:
        return _allow_if_same_day(dest, day, "clean_repository_authorized")
    if dest == "current_session":
        return AuthorizationDecision(dest, True, "current_session_local_authorized")
    block_info = _OPT_IN_BLOCKS.get(dest)
    if block_info is None:
        return AuthorizationDecision(
            dest, False, "restricted_repo_denied: zai has no opt-in block and never inherits anthropic or openai opt-ins"
        )
    block_key, ok_reason = block_info
    if _has_unexpired_opt_in_on_day(policy.raw_text, sensitivity.real_root, block_key, day):
        return _allow_if_same_day(dest, day, ok_reason, block_key)
    # A client approval clears the client's names and nothing else.
    only_names = bool(sensitivity.denylist_terms) and sensitivity.env_hit is None and not sensitivity.gitleaks_hits
    if only_names and not blocked_deny_terms(policy, sensitivity.real_root, dest, sensitivity.denylist_terms):
        return _allow_if_same_day(dest, day, "client_model_approved", "client_model_approvals")
    return AuthorizationDecision(dest, False, f"restricted_repo_denied: missing unexpired {block_key} entry for {dest}")
