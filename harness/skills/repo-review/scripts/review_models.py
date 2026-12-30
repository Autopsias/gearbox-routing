#!/usr/bin/env python3
"""review_models.py — trusted model catalog and frozen interfaces for /repo-review.

Stdlib-only. Keyed by (destination_provider, canonical_model_id) so provider and
account boundaries never collapse. Keeps a working current_session option even if
all discovery fails.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_catalog_rules as rcr  # noqa: E402
import review_cli_discovery as rcd  # noqa: E402
import review_levels as rl  # noqa: E402
import review_provider_catalog as rpc  # noqa: E402
import review_routing_parser as rrp  # noqa: E402

SCHEMA_VERSION = "1.0"
STATUS_SELECTABLE = rpc.STATUS_SELECTABLE
STATUS_RESTRICTED = rpc.STATUS_RESTRICTED
STATUS_UNAVAILABLE = rpc.STATUS_UNAVAILABLE
STATUS_UNKNOWN = rpc.STATUS_UNKNOWN

CANONICAL_THINKING_LEVELS = rrp.CANONICAL_THINKING_LEVELS
NON_THINKING_MODES = rrp.NON_THINKING_MODES
PROVIDER_ALIASES = rrp.PROVIDER_ALIASES




@dataclass(frozen=True)
class ModelEntry:
    destination_provider: str
    canonical_model_id: str
    display_name: str
    client: str
    aliases: tuple[str, ...]
    eligible_levels: tuple[str, ...]
    wire_levels: tuple[str, ...]
    policy_levels: tuple[str, ...]
    excluded_modes: tuple[str, ...]
    native_default: str | None
    status: str
    access_verified: bool
    availability_evidence: str
    exclusion_reason: str | None
    policy_rank: int
    is_policy_recommended: bool
    is_fixed_level: bool
    account_boundary: str
    warnings: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[str, str]:
        return (self.destination_provider, self.canonical_model_id)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ProviderRecommendation:
    destination_provider: str
    model_id: str | None
    client: str | None
    native_default: str | None
    eligible_levels: tuple[str, ...]
    substituted_from: str | None
    substitution_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ModelCatalog:
    schema_version: str
    current_session: ModelEntry
    providers: dict[str, tuple[ModelEntry, ...]]
    all_providers_recommendations: tuple[ProviderRecommendation, ...]
    warnings: tuple[str, ...]
    discovery_meta: dict[str, Any]
    glm_profile: rcd.GlmProfile | None = None

    def selectable_models(self) -> tuple[ModelEntry, ...]:
        return tuple(
            e
            for entries in self.providers.values()
            for e in entries
            if e.status == STATUS_SELECTABLE
        )

    def get_entry(self, provider: str, model_id: str) -> ModelEntry | None:
        norm = rrp.normalize_provider(provider)
        if norm == "current_session":
            cs = self.current_session
            return cs if (model_id == cs.canonical_model_id or model_id in cs.aliases) else None
        entries = self.providers.get(norm, ())
        exact = next((e for e in entries if e.canonical_model_id == model_id), None)
        if exact is not None:
            return exact
        return next((e for e in entries if model_id in e.aliases), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version, "current_session": self.current_session.to_dict(),
            "providers": {p: [e.to_dict() for e in items] for p, items in self.providers.items()},
            "all_providers_recommendations": [r.to_dict() for r in self.all_providers_recommendations],
            "warnings": list(self.warnings), "discovery_meta": dict(self.discovery_meta),
        }


@dataclass(frozen=True)
class SelectionRequest:
    mode: str  # "current_session" | "all_providers" | "individual"
    selected_keys: tuple[tuple[str, str], ...] = ()
    shared_thinking_level: str | None = None
    per_model_levels: tuple[tuple[str, str], ...] = ()  # ("provider:model", level) pairs

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "mode": self.mode,
            "selected_keys": [list(k) for k in self.selected_keys],
            "shared_thinking_level": self.shared_thinking_level,
        }
        if self.per_model_levels:
            out["per_model_levels"] = [list(p) for p in self.per_model_levels]
        return out


@dataclass(frozen=True)
class ResolvedSelection:
    mode: str
    models: tuple[ModelEntry, ...]
    shared_thinking_level: str | None
    common_eligible_levels: tuple[str, ...]
    effective_levels: dict[str, str | None]
    substitutions: tuple[ProviderRecommendation, ...]
    errors: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode, "ok": self.ok, "models": [m.to_dict() for m in self.models],
            "shared_thinking_level": self.shared_thinking_level,
            "common_eligible_levels": list(self.common_eligible_levels),
            "effective_levels": dict(self.effective_levels),
            "substitutions": [s.to_dict() for s in self.substitutions],
            "errors": list(self.errors), "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class ModelReviewResult:
    destination_provider: str
    canonical_model_id: str
    client: str
    thinking_level: str | None
    status: str  # "completed" | "failed" | "skipped" | "unavailable"
    findings_path: str | None = None
    duration_seconds: float | None = None
    cost_usd: float | None = None
    error: str | None = None
    observed_model: str | None = None
    observed_thinking_level: str | None = None
    model_confirmation: str = "unknown"
    thinking_level_confirmation: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)





def _apply_restrictions(
    entry: ModelEntry,
    disabled: set[str],
    unatt_excl: set[str],
    unattended: bool,
    alias_map: dict[str, str],
) -> ModelEntry:
    if rcr.matches_restriction(entry, disabled, alias_map):
        return replace(entry, status=STATUS_RESTRICTED, display_name=entry.canonical_model_id,
                       exclusion_reason="disabled by local policy")
    if unattended and rcr.matches_restriction(entry, unatt_excl, alias_map):
        return replace(entry, status=STATUS_RESTRICTED, display_name=entry.canonical_model_id,
                       exclusion_reason="excluded from unattended runs by local policy")
    if entry.status == STATUS_SELECTABLE and not entry.eligible_levels:
        return replace(entry, status=STATUS_RESTRICTED, display_name=entry.canonical_model_id,
                       exclusion_reason="no eligible thinking levels (empty intersection)")
    return entry


def _build_current_session(info: dict[str, Any] | None = None) -> ModelEntry:
    meta = info or {}
    raw_lvls = meta.get("eligible_levels")
    levels = rpc.ordered_levels(raw_lvls) if raw_lvls else ()
    raw_default = meta.get("native_default")
    default_lvl = (
        str(raw_default).strip().lower()
        if isinstance(raw_default, str) and raw_default.strip()
        else None
    )
    warns: list[str] = []
    if default_lvl is not None:
        if default_lvl in NON_THINKING_MODES or default_lvl not in CANONICAL_THINKING_LEVELS:
            warns.append(
                f"invalid host default '{default_lvl}'; preserving host settings"
            )
            default_lvl = None
        elif levels and default_lvl not in levels:
            warns.append(
                f"contradictory host default '{default_lvl}' not in {list(levels)}; preserving host settings"
            )
            default_lvl = None
    display = str(meta.get("display_name") or "Current session (keep host settings)")
    return ModelEntry(
        destination_provider="current_session",
        canonical_model_id=str(meta.get("model_id") or "current-session"),
        display_name=display, client="host", aliases=("current",),
        eligible_levels=levels, wire_levels=levels, policy_levels=levels, excluded_modes=(),
        native_default=default_lvl, status=STATUS_SELECTABLE, access_verified=True,
        availability_evidence="host_session_active", exclusion_reason=None, policy_rank=100,
        is_policy_recommended=True, is_fixed_level=len(levels) == 1,
        account_boundary="host:current-session", warnings=tuple(warns),
    )


def _provider_explicit_local(
    policy: rrp.RoutingPolicy | None,
    prov_name: str,
    explicit_local_config: bool | None,
) -> bool:
    if explicit_local_config is not None:
        return explicit_local_config
    if policy is None or policy.is_public_example:
        return False
    prov = policy.providers.get(prov_name)
    return prov is not None and not prov.is_example_profile


def build_catalog(
    *,
    routing_path: Path | str | None = None,
    routing_text: str | None = None,
    codex_discovery: rcd.CodexDiscovery | None = None,
    agy_discovery: rcd.AgyDiscovery | None = None,
    claude_discovery: rcd.ClaudeDiscovery | None = None,
    glm_profile: rcd.GlmProfile | None = None,
    disabled_models: tuple[str, ...] | list[str] = (),
    unattended_excluded: tuple[str, ...] | list[str] = (),
    unattended: bool = False,
    explicit_local_config: bool | None = None,
    current_session_info: dict[str, Any] | None = None,
    agy_timeout: float = 6.0,
    zai_wire_levels: tuple[str, ...] = rpc.ZAI_WIRE_LEVELS,
    use_external_resolver: bool = True,
    target_root: Path | str | None = None,
) -> ModelCatalog:
    """Build the deduplicated, provider-grouped model catalog."""
    policy, warnings = rrp.load_routing_policy(routing_path, routing_text)
    codex = codex_discovery if codex_discovery is not None else rcd.discover_codex_models(target_root=target_root)
    agy = agy_discovery if agy_discovery is not None else rcd.discover_agy_models(timeout=agy_timeout, target_root=target_root)
    claude = claude_discovery if claude_discovery is not None else rcd.discover_claude_cli(target_root=target_root)
    glm = glm_profile if glm_profile is not None else rcd.detect_glm_profile()
    anth_explicit = _provider_explicit_local(policy, "anthropic", explicit_local_config)
    openai_explicit = _provider_explicit_local(policy, "openai", explicit_local_config)
    raw_map = {
        "anthropic": rpc.build_anthropic_entries(ModelEntry, policy, claude, anth_explicit),
        "openai": rpc.build_openai_entries(ModelEntry, policy, codex, openai_explicit),
        "google": rpc.build_google_entries(ModelEntry, policy, agy),
        "zai": rpc.build_zai_entries(ModelEntry, policy, claude, glm, zai_wire_levels=zai_wire_levels),
    }

    final_providers: dict[str, tuple[ModelEntry, ...]] = {}
    recs: list[ProviderRecommendation] = []
    top_dis = {x.lower() for x in (policy.disabled_models if policy else ())}
    top_unatt = {x.lower() for x in (policy.unattended_excluded if policy else ())}
    arg_dis = {x.lower() for x in disabled_models}
    arg_unatt = {x.lower() for x in unattended_excluded}
    for prov_name, entries in raw_map.items():
        if not entries:
            continue
        prov_pol = policy.providers.get(prov_name) if policy else None
        dis = arg_dis | top_dis | {x.lower() for x in (prov_pol.disabled_models if prov_pol else ())}
        unatt = (
            arg_unatt
            | top_unatt
            | {x.lower() for x in (prov_pol.unattended_excluded if prov_pol else ())}
        )
        alias_map = policy.alias_resolutions if policy else {}
        merged = rpc.merge_duplicate_keys(entries)
        restricted = [_apply_restrictions(e, dis, unatt, unattended, alias_map) for e in merged]
        updated, rec = rpc.resolve_provider_recommendation(
            ProviderRecommendation, prov_name, restricted, policy, glm, use_external_resolver
        )
        final_providers[prov_name] = tuple(updated)
        if rec is not None:
            recs.append(rec)

    routing_src = (
        "public_example" if (policy and policy.is_public_example)
        else ("local_policy" if policy else "none")
    )
    meta = {
        "discovery_cwd": rcd.safe_discovery_cwd(target_root), "routing_source": routing_src,
        "codex_ok": codex.ok, "agy_ok": agy.ok, "agy_timed_out": agy.timed_out,
        "claude_installed": claude.client_installed, "claude_ok": claude.ok,
        "glm_configured": glm.configured,
        "sends_repo_content": False, "billed_inference": False, "reads_credentials": False,
    }
    return ModelCatalog(
        schema_version=SCHEMA_VERSION, current_session=_build_current_session(current_session_info),
        providers=final_providers, all_providers_recommendations=tuple(recs),
        warnings=tuple(warnings), discovery_meta=meta, glm_profile=glm,
    )


def _select_individual(
    catalog: ModelCatalog, keys: tuple[tuple[str, str], ...]
) -> tuple[list[ModelEntry], list[str]]:
    chosen: list[ModelEntry] = []
    errors: list[str] = []
    seen_raw: set[tuple[str, str]] = set()
    seen_resolved: set[tuple[str, str]] = set()
    for raw_prov, mid in keys:
        key = (rrp.normalize_provider(raw_prov), mid)
        if key in seen_raw:
            continue
        seen_raw.add(key)
        entry = catalog.get_entry(*key)
        if entry is None:
            errors.append(f"unknown model: {key[0]}/{key[1]}")
        elif entry.status != STATUS_SELECTABLE:
            errors.append(
                f"model {key[0]}/{key[1]} is {entry.status}: {entry.exclusion_reason}"
            )
        elif entry.key not in seen_resolved:
            seen_resolved.add(entry.key)
            chosen.append(entry)
    if not chosen and not errors:
        errors.append("no models selected")
    return chosen, errors


def _select_models_for_request(
    catalog: ModelCatalog, request: SelectionRequest
) -> tuple[list[ModelEntry], list[ProviderRecommendation], list[str], list[str]]:
    if request.mode == "current_session":
        return [catalog.current_session], [], [], []
    if request.mode == "all_providers":
        chosen: list[ModelEntry] = []
        subs: list[ProviderRecommendation] = []
        warnings: list[str] = []
        for rec in catalog.all_providers_recommendations:
            entry = catalog.get_entry(rec.destination_provider, rec.model_id) if rec.model_id else None
            if entry is not None:
                chosen.append(entry)
            if rec.substituted_from is not None:
                subs.append(rec)
        if not chosen:
            warnings.append("no eligible external providers; falling back to current_session")
            chosen.append(catalog.current_session)
        return chosen, subs, [], warnings
    if request.mode == "individual":
        chosen, errors = _select_individual(catalog, request.selected_keys)
        return chosen, [], errors, []
    return [], [], [f"unknown selection mode: {request.mode}"], []


def _apply_shared_level(
    chosen: list[ModelEntry],
    shared_level: str | None,
    common_levels: tuple[str, ...],
) -> tuple[dict[str, str | None], list[str]]:
    effective: dict[str, str | None] = {}
    if shared_level is None:
        for m in chosen:
            effective[f"{m.destination_provider}:{m.canonical_model_id}"] = m.native_default
        return effective, []

    lvl = shared_level.strip().lower()
    if lvl in NON_THINKING_MODES:
        msg = f"'{lvl}' is a delegation/persistent mode, not a simple thinking level"
        return effective, [msg]
    if lvl not in CANONICAL_THINKING_LEVELS:
        return effective, [f"unsupported thinking level: '{lvl}'"]

    errors: list[str] = []
    bad = [m for m in chosen if lvl not in m.eligible_levels]
    if bad:
        names = ", ".join(
            f"{m.destination_provider}/{m.canonical_model_id} "
            f"(eligible: {list(m.eligible_levels)})"
            for m in bad
        )
        suffix = (
            " (empty common level intersection across selected models)"
            if not common_levels
            else f" (common eligible levels: {list(common_levels)})"
        )
        errors.append(
            f"shared thinking level '{lvl}' is not eligible for {names}{suffix}"
        )
    for m in chosen:
        effective[f"{m.destination_provider}:{m.canonical_model_id}"] = (
            lvl if lvl in m.eligible_levels else None
        )
    return effective, errors


def resolve_selection(
    catalog: ModelCatalog, request: SelectionRequest
) -> ResolvedSelection:
    """Validate and resolve a selection (All providers, individual, or current_session)."""
    chosen, subs, errors, warnings = _select_models_for_request(catalog, request)
    if chosen:
        common = set(chosen[0].eligible_levels)
        for item in chosen[1:]:
            common &= set(item.eligible_levels)
        common_levels = rpc.ordered_levels(common)
    else:
        common_levels = ()
    if request.per_model_levels:
        effective, lvl_errors = rl.apply_per_model_levels(chosen, request.per_model_levels)
    else:
        effective, lvl_errors = _apply_shared_level(
            chosen, request.shared_thinking_level, common_levels
        )
    errors.extend(lvl_errors)
    return ResolvedSelection(
        mode=request.mode, models=tuple(chosen), shared_thinking_level=request.shared_thinking_level,
        common_eligible_levels=common_levels, effective_levels=effective,
        substitutions=tuple(subs), errors=tuple(errors), warnings=tuple(warnings),
    )


def format_catalog_text(catalog: ModelCatalog) -> str:
    cs = catalog.current_session
    cs_levels = list(cs.eligible_levels) if cs.eligible_levels else "host-settings"
    lines = [
        f"Repo Review Model Catalog (schema v{catalog.schema_version})",
        f"Current session: {cs.canonical_model_id} [{cs.status}] levels={cs_levels}",
    ]
    if catalog.warnings:
        lines.append("\nWarnings:")
        for w in catalog.warnings:
            lines.append(f"  - {w}")
    if catalog.all_providers_recommendations:
        lines.append("\nAll providers recommendation (1 per eligible provider):")
        for r in catalog.all_providers_recommendations:
            sub = f" (substituted from {r.substituted_from})" if r.substituted_from else ""
            lines.append(
                f"  - {r.destination_provider}: {r.model_id} "
                f"(default={r.native_default}, levels={list(r.eligible_levels)}){sub}"
            )
    for prov, entries in catalog.providers.items():
        lines.append(f"\nProvider: {prov}")
        for e in entries:
            rec = " *recommended*" if e.is_policy_recommended else ""
            ver = "" if e.access_verified else " [unverified]"
            why = f" — {e.exclusion_reason}" if e.exclusion_reason else ""
            lines.append(
                f"  - {e.canonical_model_id} ({e.client}) [{e.status}]{rec}{ver} "
                f"levels={list(e.eligible_levels)} default={e.native_default}{why}"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List usable models for /repo-review.")
    parser.add_argument("--format", choices=("json", "text"), default="text")
    parser.add_argument("--routing", default=None, help="Path to model-routing.yaml")
    parser.add_argument("--unattended", action="store_true")
    args = parser.parse_args(argv)
    catalog = build_catalog(routing_path=args.routing, unattended=args.unattended)
    if args.format == "json":
        print(json.dumps(catalog.to_dict(), indent=2))
    else:
        print(format_catalog_text(catalog))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
