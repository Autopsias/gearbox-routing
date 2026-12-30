#!/usr/bin/env python3
"""Verify and load pinned model-eval result bundles offline.

Validates an immutable vendored bundle under ``evals/routing/modeval-bundle/``
against Gearbox's independent SHA-256 pin (``docs/modeval-bundle-pin.json``),
manifest digests, scorecard ``payload_sha256``, schema compatibility,
freshness bounds, task-class coverage, run completeness, and absence of
private prompts or answers. Fails closed via ``BundleValidationError`` so a
damaged, stale, incomplete, or missing bundle never mutates routing policy.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from modeval_scorecard_checks import (
    CORE36_REQUIRED_CLASSES,
    FORBIDDEN_PRIVATE_KEYS,
    SUPPORTED_SCORECARD_DESIGN_REVISIONS,
    WORKFLOW24_REQUIRED_CLASSES,
    BundleValidationError,
    active_row_arm_ids,
    canonical_payload_sha256,
    check_no_private_keys,
    is_int,
    validate_manifest_allowlist,
    validate_manifest_provenance,
    validate_metadata_json,
    validate_pin_allowlist,
    validate_scorecard,
)

__all__ = [
    "BundleValidationError",
    "CORE36_REQUIRED_CLASSES",
    "DEFAULT_MAX_AGE_DAYS",
    "FORBIDDEN_PRIVATE_KEYS",
    "MAX_FUTURE_SKEW_SECONDS",
    "SUPPORTED_BUNDLE_SCHEMA_VERSIONS",
    "SUPPORTED_PIN_SCHEMA_VERSIONS",
    "SUPPORTED_SCORECARD_DESIGN_REVISIONS",
    "WORKFLOW24_REQUIRED_CLASSES",
    "canonical_payload_sha256",
    "default_bundle_dir",
    "default_pin_path",
    "load_json_object",
    "load_pin",
    "load_verified_bundle",
    "parse_as_of",
    "reject_pin",
    "repo_root",
    "resolve_scorecard_input",
    "validate_bundle_files",
    "validate_freshness",
    "validate_pin",
    "validate_scorecard",
]

SUPPORTED_BUNDLE_SCHEMA_VERSIONS: frozenset[int] = frozenset({1})
SUPPORTED_PIN_SCHEMA_VERSIONS: frozenset[int] = frozenset({1})
DEFAULT_MAX_AGE_DAYS: int = 90
MAX_FUTURE_SKEW_SECONDS: int = 300
FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def repo_root() -> Path:
    """Return the Gearbox repository or deployed ~/.claude root."""
    return Path(__file__).resolve().parents[3]


def default_bundle_dir(root: Path | None = None) -> Path:
    """Return the vendored modeval bundle directory."""
    return (root or repo_root()) / "evals" / "routing" / "modeval-bundle"


def default_pin_path(root: Path | None = None) -> Path:
    """Return Gearbox's independent SHA-256 pin path."""
    return (root or repo_root()) / "docs" / "modeval-bundle-pin.json"


def reject_pin(pin: Path, scorecard: str | Path | None) -> Path | None:
    """`pin`, or None in an install that has no pin (a public copy) and names no scorecard: the ledger decides alone."""
    return pin if scorecard or os.path.lexists(pin) else None


def load_json_object(path: Path, label: str, *, missing_code: str = "missing_bundle") -> tuple[dict[str, Any], bytes]:
    """Read raw bytes and parse a JSON object with guarded UTF-8 decoding."""
    if not path.is_file():
        raise BundleValidationError(missing_code, f"{label} not found: {path}")
    try:
        raw = path.read_bytes()
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise BundleValidationError("invalid_json", f"cannot parse {label} ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise BundleValidationError("invalid_manifest", f"{label} must be a JSON object: {path}")
    return data, raw


def _resolve_inside(base: Path, rel_name: str) -> Path:
    if not isinstance(rel_name, str) or not rel_name or "\x00" in rel_name:
        raise BundleValidationError("path_escape", f"invalid relative bundle path: {rel_name!r}")
    rel = Path(rel_name)
    if rel.is_absolute() or ".." in rel.parts:
        raise BundleValidationError("path_escape", f"bundle path escapes directory: {rel_name!r}")
    root = base.resolve()
    target = (base / rel).resolve()
    if target == root or not target.is_relative_to(root):
        raise BundleValidationError("path_escape", f"bundle path resolves outside root: {rel_name!r}")
    return target


def _resolve_scorecard_selector(bundle_dir: Path, selector: str | Path | None) -> str | None:
    """Resolve a scorecard filename or path, refusing any path outside bundle_dir."""
    if selector is None:
        return None
    raw = str(selector)
    if not raw.strip() or "\x00" in raw:
        raise BundleValidationError("path_escape", f"invalid scorecard selector: {raw!r}")
    sel_path = Path(raw)
    if not sel_path.is_absolute() and len(sel_path.parts) == 1 and sel_path.parts[0] not in (".", ".."):
        _resolve_inside(bundle_dir, raw)
        return raw
    root = bundle_dir.resolve()
    candidate = sel_path.resolve() if sel_path.is_absolute() else (Path.cwd() / sel_path).resolve()
    if candidate == root or not candidate.is_relative_to(root):
        raise BundleValidationError(
            "path_escape",
            f"scorecard path {raw!r} is outside bundle directory {bundle_dir}",
        )
    return candidate.relative_to(root).as_posix()


def parse_as_of(raw: str | None) -> datetime | None:
    """Parse an optional ISO-8601 UTC evaluation clock override."""
    if not raw:
        return None
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _parse_iso_utc(raw: Any, label: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise BundleValidationError("stale_bundle", f"missing or invalid {label}: {raw!r}")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BundleValidationError("stale_bundle", f"invalid ISO-8601 {label}: {raw!r}") from exc
    if dt.tzinfo is None:
        raise BundleValidationError("stale_bundle", f"{label} must include timezone offset: {raw!r}")
    return dt.astimezone(UTC)


def _validate_manifest_header(manifest: dict[str, Any]) -> list[str]:
    sv = manifest.get("schema_version")
    if not is_int(sv) or sv not in SUPPORTED_BUNDLE_SCHEMA_VERSIONS:
        raise BundleValidationError("unsupported_version", f"unsupported bundle schema_version {sv!r}")
    compat = manifest.get("compatible_consumer_versions")
    if not isinstance(compat, list) or not any(is_int(v) and v in SUPPORTED_BUNDLE_SCHEMA_VERSIONS for v in compat):
        raise BundleValidationError("unsupported_version", f"incompatible compatible_consumer_versions {compat!r}")
    if manifest.get("source_repo") != "<your-org>/<your-eval-repo>":
        raise BundleValidationError("invalid_manifest", f"unexpected source_repo: {manifest.get('source_repo')!r}")
    commit = manifest.get("source_commit")
    if not isinstance(commit, str) or not FULL_SHA_RE.match(commit):
        raise BundleValidationError("invalid_manifest", f"invalid source_commit SHA: {commit!r}")
    bid = manifest.get("bundle_id")
    if not isinstance(bid, str) or not bid.strip():
        raise BundleValidationError("invalid_manifest", "bundle_id must be a non-empty string")
    return validate_manifest_provenance(manifest)


def load_pin(pin_path: Path) -> dict[str, Any]:
    """Load and validate Gearbox's independent SHA-256 pin schema and bundle_path."""
    pin, _ = load_json_object(pin_path, "independent bundle pin", missing_code="missing_pin")
    validate_pin_allowlist(pin)
    psv = pin.get("pin_schema_version")
    if not is_int(psv) or psv not in SUPPORTED_PIN_SCHEMA_VERSIONS:
        raise BundleValidationError("unsupported_version", f"unsupported pin_schema_version: {psv!r}")
    supported = pin.get("supported_bundle_schema_versions")
    if not isinstance(supported, list) or not supported or not all(is_int(v) for v in supported):
        raise BundleValidationError("unsupported_version", f"invalid pin supported_bundle_schema_versions: {supported!r}")
    bundle_rel = pin.get("bundle_path")
    if not isinstance(bundle_rel, str) or not bundle_rel.strip():
        raise BundleValidationError("invalid_manifest", "pin missing non-empty bundle_path")
    _resolve_inside(repo_root(), bundle_rel)
    expected_sha = pin.get("manifest_sha256")
    if not isinstance(expected_sha, str) or not SHA256_RE.match(expected_sha):
        raise BundleValidationError("pin_mismatch", f"invalid pinned manifest_sha256: {expected_sha!r}")
    return pin


def _verify_manifest_against_pin(pin: dict[str, Any], manifest: dict[str, Any], manifest_bytes: bytes) -> None:
    supported = pin["supported_bundle_schema_versions"]
    if manifest.get("schema_version") not in supported:
        raise BundleValidationError(
            "unsupported_version",
            f"bundle schema_version {manifest.get('schema_version')!r} not allowed by pin {supported!r}",
        )
    expected_sha = pin["manifest_sha256"]
    actual_sha = hashlib.sha256(manifest_bytes).hexdigest()
    if actual_sha != expected_sha:
        raise BundleValidationError(
            "pin_mismatch",
            f"bundle-manifest.json sha256 {actual_sha} does not match pinned {expected_sha!r}",
        )
    for field in ("bundle_id", "source_repo", "source_commit"):
        if manifest.get(field) != pin.get(field):
            raise BundleValidationError(
                "pin_mismatch",
                f"manifest {field}={manifest.get(field)!r} does not match pinned {pin.get(field)!r}",
            )


def validate_pin(pin_path: Path, manifest: dict[str, Any], manifest_bytes: bytes) -> dict[str, Any]:
    """Verify manifest bytes and identity against Gearbox's independent pin."""
    pin = load_pin(pin_path)
    _verify_manifest_against_pin(pin, manifest, manifest_bytes)
    return pin


def validate_freshness(
    manifest: dict[str, Any],
    pin: dict[str, Any] | None,
    now: datetime | None,
    max_age_days: int | None,
) -> tuple[float, int]:
    """Enforce bundle freshness and clock-skew bounds; overrides may only tighten."""
    published = _parse_iso_utc(manifest.get("published_at"), "published_at")
    clock = (now or datetime.now(UTC)).astimezone(UTC)
    raw_fresh = manifest.get("freshness")
    fresh: dict[str, Any] = raw_fresh if isinstance(raw_fresh, dict) else {}
    skew = fresh.get("clock_skew_seconds", MAX_FUTURE_SKEW_SECONDS)
    if not is_int(skew) or skew < 0 or skew > MAX_FUTURE_SKEW_SECONDS:
        raise BundleValidationError(
            "invalid_manifest",
            f"freshness.clock_skew_seconds {skew!r} must be in 0..{MAX_FUTURE_SKEW_SECONDS}",
        )
    age_seconds = (clock - published).total_seconds()
    if age_seconds < -skew:
        raise BundleValidationError(
            "stale_bundle",
            f"bundle published_at {published.isoformat()} is in the future relative to {clock.isoformat()}",
        )
    manifest_cap = fresh.get("max_age_days", DEFAULT_MAX_AGE_DAYS)
    pin_cap = (pin or {}).get("max_age_days", DEFAULT_MAX_AGE_DAYS)
    if not is_int(manifest_cap) or manifest_cap <= 0 or not is_int(pin_cap) or pin_cap <= 0:
        raise BundleValidationError("invalid_manifest", "max_age_days must be a positive integer")
    policy_cap = min(manifest_cap, pin_cap, DEFAULT_MAX_AGE_DAYS)
    if max_age_days is not None:
        if not is_int(max_age_days) or max_age_days <= 0:
            raise BundleValidationError("invalid_manifest", f"max_age_days must be positive: {max_age_days!r}")
        if max_age_days > policy_cap:
            raise BundleValidationError(
                "freshness_override_refused",
                f"requested max_age_days={max_age_days} exceeds pinned/manifest limit {policy_cap}",
            )
        limit_days = max_age_days
    else:
        limit_days = policy_cap
    age_days = max(0.0, age_seconds / 86400.0)
    if age_days > float(limit_days):
        raise BundleValidationError(
            "stale_bundle",
            f"bundle {manifest.get('bundle_id')!r} is {age_days:.1f} days old (limit {limit_days} days)",
        )
    return round(age_days, 3), limit_days


def validate_bundle_files(bundle_dir: Path, manifest: dict[str, Any]) -> dict[str, bytes]:
    """Verify every declared file exists inside bundle_dir with exact bytes and SHA-256."""
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise BundleValidationError("invalid_manifest", "manifest files map must be a non-empty object")
    roles: set[str] = set()
    raw_by_rel: dict[str, bytes] = {}
    for rel, meta in sorted(files.items()):
        if not isinstance(meta, dict):
            raise BundleValidationError("invalid_manifest", f"invalid file entry for {rel!r}")
        target = _resolve_inside(bundle_dir, rel)
        if not target.is_file():
            raise BundleValidationError("missing_bundle", f"bundle file missing: {rel}")
        raw = target.read_bytes()
        expected_bytes = meta.get("bytes")
        expected_sha = meta.get("sha256")
        if not is_int(expected_bytes) or len(raw) != expected_bytes:
            raise BundleValidationError("hash_mismatch", f"{rel} byte length {len(raw)} != expected {expected_bytes!r}")
        actual_sha = hashlib.sha256(raw).hexdigest()
        if not isinstance(expected_sha, str) or actual_sha != expected_sha:
            raise BundleValidationError("hash_mismatch", f"{rel} sha256 {actual_sha} != expected {expected_sha!r}")
        role = meta.get("role")
        if role not in ("scorecard", "baseline", "metadata"):
            raise BundleValidationError("invalid_manifest", f"unexpected file role {role!r} for {rel}")
        roles.add(role)
        raw_by_rel[rel] = raw
    if not {"scorecard", "baseline"}.issubset(roles):
        raise BundleValidationError("invalid_manifest", f"bundle must include scorecard and baseline roles; got {sorted(roles)}")
    return raw_by_rel


def _resolve_bundle_target(
    bundle_path: str | Path | None,
    pin: dict[str, Any] | None,
    scorecard_name: str | Path | None,
) -> tuple[Path, str | None]:
    if bundle_path is not None:
        target = Path(bundle_path)
        if target.name == "bundle-manifest.json":
            bundle_dir, implied_name = target.parent, None
        elif target.suffix == ".json":
            bundle_dir, implied_name = target.parent, target.name
        else:
            bundle_dir, implied_name = target, None
    elif pin is not None:
        bundle_dir = _resolve_inside(repo_root(), pin["bundle_path"])
        implied_name = None
    else:
        bundle_dir, implied_name = default_bundle_dir(), None
    selected = _resolve_scorecard_selector(bundle_dir, scorecard_name) if scorecard_name is not None else implied_name
    return bundle_dir, selected


def _validate_bundle_arm_consistency(
    scorecards: dict[str, dict[str, Any]], jury_arms: set[str]
) -> None:
    by_mode: dict[str, set[str]] = {}
    for sc_obj in scorecards.values():
        mode = str(sc_obj["mode"])
        by_mode[mode] = active_row_arm_ids(sc_obj["rows"])
    if "combined" in by_mode:
        for split_mode in ("core36", "workflow24"):
            if split_mode in by_mode and not by_mode[split_mode].issubset(by_mode["combined"]):
                missing = sorted(by_mode[split_mode] - by_mode["combined"])
                raise BundleValidationError(
                    "incomplete_run", f"combined scorecard missing active {split_mode} arms: {missing}"
                )
    if jury_arms:
        if "workflow24" in by_mode and not jury_arms.issubset(by_mode["workflow24"]):
            missing = sorted(jury_arms - by_mode["workflow24"])
            raise BundleValidationError("incomplete_run", f"workflow24 scorecard missing jury arms: {missing}")
        if "combined" in by_mode and not jury_arms.issubset(by_mode["combined"]):
            missing = sorted(jury_arms - by_mode["combined"])
            raise BundleValidationError("incomplete_run", f"combined scorecard missing jury arms: {missing}")


def _parse_and_validate_bundle_entries(
    manifest: dict[str, Any], raw_by_rel: dict[str, bytes], expected_providers: list[str]
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    scorecards: dict[str, dict[str, Any]] = {}
    summaries: dict[str, dict[str, Any]] = {}
    jury_arms: set[str] = set()
    for rel, meta in sorted(manifest["files"].items()):
        role = meta.get("role")
        if role == "metadata" and rel.endswith(".json"):
            try:
                meta_obj = json.loads(raw_by_rel[rel])
            except (UnicodeDecodeError, ValueError, RecursionError) as exc:
                raise BundleValidationError("invalid_json", f"cannot parse metadata {rel}: {exc}") from exc
            jury_arms.update(validate_metadata_json(meta_obj, rel))
            continue
        if role != "scorecard":
            continue
        try:
            sc_obj = json.loads(raw_by_rel[rel])
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise BundleValidationError("invalid_json", f"cannot parse scorecard {rel}: {exc}") from exc
        if not isinstance(sc_obj, dict):
            raise BundleValidationError("invalid_manifest", f"scorecard {rel} must be a JSON object")
        summaries[rel] = validate_scorecard(sc_obj, rel, manifest, expected_providers)
        scorecards[rel] = sc_obj
    declared_scs = manifest.get("scorecards")
    if isinstance(declared_scs, dict):
        for sc_rel in declared_scs.values():
            if sc_rel not in scorecards:
                raise BundleValidationError("invalid_manifest", f"declared scorecard {sc_rel!r} missing from files")
    _validate_bundle_arm_consistency(scorecards, jury_arms)
    return scorecards, summaries


def load_verified_bundle(
    bundle_path: str | Path | None = None,
    *,
    pin_path: str | Path | None = None,
    scorecard_name: str | Path | None = None,
    now: datetime | None = None,
    max_age_days: int | None = None,
    require_pin: bool = True,
) -> dict[str, Any]:
    """Validate and load a vendored modeval result bundle offline."""
    pin: dict[str, Any] | None = None
    resolved_pin = Path(pin_path) if pin_path is not None else default_pin_path()
    if require_pin:
        pin = load_pin(resolved_pin)

    bundle_dir, selected_name = _resolve_bundle_target(bundle_path, pin, scorecard_name)
    manifest_path = bundle_dir / "bundle-manifest.json"
    manifest, manifest_bytes = load_json_object(manifest_path, "bundle manifest", missing_code="missing_bundle")
    validate_manifest_allowlist(manifest)
    check_no_private_keys(manifest, "bundle-manifest.json")
    expected_providers = _validate_manifest_header(manifest)

    if pin is not None:
        _verify_manifest_against_pin(pin, manifest, manifest_bytes)
    age_days, effective_max_age = validate_freshness(manifest, pin, now, max_age_days)
    raw_by_rel = validate_bundle_files(bundle_dir, manifest)
    scorecards, summaries = _parse_and_validate_bundle_entries(manifest, raw_by_rel, expected_providers)

    chosen = selected_name or manifest.get("primary_scorecard")
    if not isinstance(chosen, str) or chosen not in scorecards:
        raise BundleValidationError("missing_bundle", f"scorecard {chosen!r} not in verified {sorted(scorecards)}")
    baseline_rel = manifest.get("baseline")
    if not isinstance(baseline_rel, str) or baseline_rel not in raw_by_rel:
        raise BundleValidationError("invalid_manifest", f"baseline {baseline_rel!r} missing from manifest files")

    return {
        "bundle_dir": str(bundle_dir), "bundle_id": manifest["bundle_id"],
        "schema_version": manifest["schema_version"], "source_repo": manifest["source_repo"],
        "source_commit": manifest["source_commit"], "replay_commit": manifest.get("replay_commit"),
        "published_at": manifest["published_at"], "age_days": age_days, "max_age_days": effective_max_age,
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "pin_verified": pin is not None, "pin_path": str(resolved_pin) if pin is not None else None,
        "previous_bundle": manifest.get("previous_bundle"), "provenance": manifest["provenance"],
        "scorecard_name": chosen, "scorecard": scorecards[chosen], "scorecards": scorecards,
        "scorecard_summaries": summaries, "baseline_path": str(bundle_dir / baseline_rel),
    }


def _looks_like_bundle_path(path: Path) -> bool:
    return (
        path.is_dir()
        or path.name == "bundle-manifest.json"
        or (path.parent / "bundle-manifest.json").is_file()
        or "modeval-bundle" in path.parts
    )


def resolve_scorecard_input(
    scorecard_path: str | Path | None = None, *, bundle_path: str | Path | None = None,
    pin_path: str | Path | None = None, now: datetime | None = None, max_age_days: int | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Load either a verified pinned bundle or a standalone legacy scorecard JSON."""
    if bundle_path is not None:
        loaded = load_verified_bundle(
            bundle_path, pin_path=pin_path, scorecard_name=scorecard_path,
            now=now, max_age_days=max_age_days, require_pin=True,
        )
        return loaded["scorecard"], {k: v for k, v in loaded.items() if k not in ("scorecard", "scorecards")}
    if pin_path is not None:
        if scorecard_path is not None and _looks_like_bundle_path(Path(scorecard_path)):
            loaded = load_verified_bundle(
                scorecard_path, pin_path=pin_path, now=now, max_age_days=max_age_days, require_pin=True,
            )
        else:
            loaded = load_verified_bundle(
                None, pin_path=pin_path, scorecard_name=scorecard_path,
                now=now, max_age_days=max_age_days, require_pin=True,
            )
        return loaded["scorecard"], {k: v for k, v in loaded.items() if k not in ("scorecard", "scorecards")}
    if scorecard_path is None:
        return None, None
    target = Path(scorecard_path)
    if _looks_like_bundle_path(target):
        loaded = load_verified_bundle(target, pin_path=pin_path, now=now, max_age_days=max_age_days, require_pin=True)
        return loaded["scorecard"], {k: v for k, v in loaded.items() if k not in ("scorecard", "scorecards")}
    raw_sc, _ = load_json_object(target, "scorecard", missing_code="missing_bundle")
    return raw_sc, None
