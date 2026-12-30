#!/usr/bin/env python3
"""review_provider_catalog.py — per-provider entry builders and policy recommendations.

Stdlib-only helper for review_models.py. Enforces unconditional provider/account
boundaries, applies unified canonical alias resolution and grouping across ALL
providers before restriction checks, and computes eligible_levels strictly as
wire_levels ∩ policy_levels with no allow-by-default fallbacks.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any

import review_catalog_rules as rcr
import review_cli_discovery as rcd
import review_routing_parser as rrp
from review_catalog_rules import (
    STATUS_RESTRICTED,
    STATUS_SELECTABLE,
    STATUS_UNAVAILABLE,
    STATUS_UNKNOWN,
    ZAI_WIRE_LEVELS,
    intersect_levels,
    is_native_provider_model,
    merge_duplicate_keys,
    ordered_levels,
    policy_levels_for_tier,
    tier_rank,
    validate_default,
)

__all__ = [
    "STATUS_RESTRICTED", "STATUS_SELECTABLE", "STATUS_UNAVAILABLE", "STATUS_UNKNOWN",
    "ZAI_WIRE_LEVELS", "build_anthropic_entries", "build_google_entries",
    "build_openai_entries", "build_zai_entries", "intersect_levels",
    "is_native_provider_model", "merge_duplicate_keys", "ordered_levels",
    "policy_levels_for_tier", "resolve_provider_recommendation", "tier_rank",
    "validate_default",
]


def _anthropic_state(
    canonical: str, claude: rcd.ClaudeDiscovery, prov: rrp.ProviderPolicy, explicit_local: bool
) -> tuple[str, bool, str, str | None]:
    if not is_native_provider_model("anthropic", canonical):
        return (STATUS_RESTRICTED, False, "provider_boundary",
                "cross-vendor model on anthropic endpoint; excluded to preserve provider boundary")
    if (blk := rcr.claude_cli_blocker(claude)) is not None:
        return blk
    if not explicit_local:
        why = (
            "example profile only; explicit local configuration required"
            if prov.is_example_profile else "explicit local configuration required"
        )
        return STATUS_UNKNOWN, False, "example_profile_only", why
    return STATUS_SELECTABLE, False, "local_config_unverified", None


def _group_anthropic_specs(
    policy: rrp.RoutingPolicy | None, prov: rrp.ProviderPolicy
) -> dict[str, dict[str, Any]]:
    specs: list[tuple[str, str, tuple[str, ...], int]] = [
        (tier, raw_id, policy_levels_for_tier(prov, tier), tier_rank(prov, tier))
        for tier, raw_id in prov.models.items()
    ]
    if prov.apex_model:
        apex_lvls = rcr.apply_ceiling(
            ordered_levels(prov.apex_effort_ladder), prov.native_effort_ceiling.get("apex_model")
        )
        specs.append(("apex_model", prov.apex_model, apex_lvls, (len(prov.models) + 1) * 10))
    alias_map = policy.alias_resolutions if policy else {}
    rev_map = rcr.reverse_aliases_for("anthropic", policy)
    grouped: dict[str, dict[str, Any]] = {}
    for tier, raw_id, p_lvls, rank in specs:
        canonical, chain = rrp.resolve_canonical_id(raw_id, alias_map)
        b = grouped.setdefault(canonical, {
            "aliases": [], "p_lvls": set(), "rank": rank, "raw_def": None, "def_rank": -1,
        })
        rcr.attach_aliases(b["aliases"], canonical, raw_id, chain, rev_map)
        b["p_lvls"].update(p_lvls)
        b["rank"] = max(b["rank"], rank)
        tier_def = (prov.effort_map.get(tier) or {}).get("standard")
        if tier_def is not None and rank >= b["def_rank"]:
            b["raw_def"], b["def_rank"] = tier_def.lower(), rank
    return grouped


def build_anthropic_entries(
    entry_cls: type[Any], policy: rrp.RoutingPolicy | None,
    claude: rcd.ClaudeDiscovery, explicit_local: bool,
) -> list[Any]:
    prov = policy.providers.get("anthropic") if policy else None
    if prov is None:
        return []
    wire = claude.wire_levels if claude.ok else ()
    entries: list[Any] = []
    for canonical, info in _group_anthropic_specs(policy, prov).items():
        native = is_native_provider_model("anthropic", canonical)
        p_lvls = (
            rcr.apply_policy_constraints(
                info["p_lvls"], "anthropic", prov, policy, canonical, info["aliases"]
            )
            if native else ()
        )
        eligible = intersect_levels(wire, p_lvls) if native else ()
        raw_def = info["raw_def"] or (eligible[0] if eligible else None)
        default_lvl, warns = validate_default(raw_def, eligible, canonical) if native else (None, ())
        state = _anthropic_state(canonical, claude, prov, explicit_local)
        entries.append(rcr.make_entry(
            entry_cls, "anthropic", canonical, canonical, "claude", "anthropic:direct",
            (eligible, wire, p_lvls), default_lvl, state, info["rank"] if native else 0,
            aliases=tuple(info["aliases"]), warnings=warns,
        ))
    return entries


def _group_openai_specs(
    policy: rrp.RoutingPolicy | None, prov: rrp.ProviderPolicy | None, codex: rcd.CodexDiscovery,
) -> dict[str, dict[str, Any]]:
    alias_map = policy.alias_resolutions if policy else {}
    rev_map = rcr.reverse_aliases_for("openai", policy)
    grouped: dict[str, dict[str, Any]] = {}

    def _bucket(raw_id: str) -> dict[str, Any]:
        canonical, chain = rrp.resolve_canonical_id(raw_id, alias_map)
        b = grouped.setdefault(canonical, {
            "aliases": [], "tiers": [], "is_non_route": False, "live": [],
        })
        rcr.attach_aliases(b["aliases"], canonical, raw_id, chain, rev_map)
        return b

    for tier, raw_id in (prov.models.items() if prov else ()):
        _bucket(raw_id)["tiers"].append(tier)
    for raw_id in (policy.codex_non_route_models if policy else ()):
        _bucket(raw_id)["is_non_route"] = True
    for live in codex.models:
        _bucket(live.slug)["live"].append(live)
    return grouped


def _merge_live_codex(
    canonical: str, live_items: list[rcd.DiscoveredCodexModel]
) -> tuple[bool, bool, tuple[str, ...], tuple[str, ...], str | None, str]:
    hidden = any(m.visibility == "hide" for m in live_items)
    api_ok = all(m.supported_in_api for m in live_items)
    wire_set = set(live_items[0].wire_levels)
    for m in live_items[1:]:
        wire_set &= set(m.wire_levels)
    modes: list[str] = []
    for m in live_items:
        for mode in m.excluded_modes:
            rcr.add_unique(modes, mode)
    wire_set -= set(modes)
    primary = next((m for m in live_items if m.slug == canonical), live_items[0])
    return (hidden, api_ok, ordered_levels(wire_set), tuple(modes),
            primary.default_reasoning_level, primary.display_name)


def _openai_policy_levels(
    canonical: str, aliases: list[str], tiers: list[str], is_non_route: bool,
    policy: rrp.RoutingPolicy | None, prov: rrp.ProviderPolicy | None,
) -> tuple[tuple[str, ...], int, str | None]:
    if not is_native_provider_model("openai", canonical):
        return (), 0, None
    if tiers and prov is not None:
        lvls: set[str] = set()
        best_rank, raw_def = -1, None
        for tier in tiers:
            lvls.update(policy_levels_for_tier(prov, tier))
            rk = tier_rank(prov, tier)
            if rk > best_rank:
                best_rank, raw_def = rk, (prov.effort_map.get(tier) or {}).get("standard")
        base = ordered_levels(lvls)
    elif is_non_route and policy is not None:
        base = ordered_levels(policy.non_route_codex_levels.get(canonical, ()))
        best_rank, raw_def = 5, None
    else:
        return (), 0, None

    constrained = rcr.apply_policy_constraints(base, "openai", prov, policy, canonical, aliases)
    return constrained, best_rank, raw_def


def _openai_state(
    canonical: str, codex: rcd.CodexDiscovery, live_flags: tuple[bool, bool, bool],
    policy_flags: tuple[bool, bool, bool, bool],
    prov: rrp.ProviderPolicy | None, explicit_local: bool,
) -> tuple[str, bool, str, str | None]:
    has_live, hidden, api_ok = live_flags
    has_tiers, is_non_route, has_pol, has_elig = policy_flags
    if not is_native_provider_model("openai", canonical):
        return (STATUS_RESTRICTED, has_live, "provider_boundary",
                "cross-vendor model on openai/codex endpoint; excluded to preserve provider boundary")
    if not codex.client_installed:
        return STATUS_UNAVAILABLE, False, "codex_cli_missing", codex.error or "codex CLI not installed"
    if not codex.ok:
        why = (
            "example profile only and codex discovery failed"
            if (prov and prov.is_example_profile and not explicit_local)
            else (codex.error or "codex debug models failed")
        )
        return STATUS_UNKNOWN, False, "codex_discovery_failed", why
    if not has_live:
        return (STATUS_UNAVAILABLE, False, "codex_debug_models",
                "not present in installed codex catalog (stale or unsupported client)")
    if hidden or not api_ok:
        why = "hidden in codex catalog (visibility=hide)" if hidden else "not supported in API"
        return STATUS_UNAVAILABLE, True, "codex_debug_models", why
    if not has_tiers and not is_non_route:
        return (STATUS_RESTRICTED, True, "codex_debug_models",
                "outside local routing policy (not in providers.openai.models, codex_orchestrator, or prices)")
    if not has_tiers and not has_pol:
        return (STATUS_RESTRICTED, True, "codex_debug_models",
                "no policy-permitted thinking levels declared for non-route model")
    if not has_elig:
        return (STATUS_RESTRICTED, True, "codex_debug_models",
                "no eligible thinking levels (empty intersection)")
    return STATUS_SELECTABLE, True, "codex_debug_models", None


def build_openai_entries(
    entry_cls: type[Any], policy: rrp.RoutingPolicy | None,
    codex: rcd.CodexDiscovery, explicit_local: bool,
) -> list[Any]:
    prov = policy.providers.get("openai") if policy else None
    if prov is None and not codex.models and not (policy and policy.codex_non_route_models):
        return []
    entries: list[Any] = []
    for canonical, info in _group_openai_specs(policy, prov, codex).items():
        tiers, is_non_route, live_items = info["tiers"], info["is_non_route"], info["live"]
        p_lvls, rank, route_def = _openai_policy_levels(
            canonical, info["aliases"], tiers, is_non_route, policy, prov
        )
        if live_items:
            hidden, api_ok, live_wire, modes, live_def, live_disp = _merge_live_codex(canonical, live_items)
        else:
            hidden, api_ok, live_wire, modes, live_def, live_disp = False, False, (), (), None, canonical
        wire = live_wire if (codex.ok and live_items) else ()
        can_use = (
            is_native_provider_model("openai", canonical) and (bool(tiers) or is_non_route)
            and codex.ok and bool(live_items) and not hidden and api_ok
        )
        eligible = intersect_levels(wire, p_lvls) if can_use else ()
        default_lvl, warns = validate_default(route_def if tiers else live_def, eligible, canonical) if can_use else (None, ())
        state = _openai_state(
            canonical, codex, (bool(live_items), hidden, api_ok),
            (bool(tiers), is_non_route, bool(p_lvls), bool(eligible)), prov, explicit_local,
        )
        display = live_disp if state[0] == STATUS_SELECTABLE else canonical
        entries.append(rcr.make_entry(
            entry_cls, "openai", canonical, display, "codex", "openai:codex",
            (eligible, wire, p_lvls), default_lvl, state, rank,
            aliases=tuple(info["aliases"]), excluded_modes=modes, warnings=warns,
        ))
    return entries


def _group_google_specs(
    policy: rrp.RoutingPolicy | None, prov: rrp.ProviderPolicy | None, agy: rcd.AgyDiscovery,
) -> dict[str, dict[str, Any]]:
    alias_map = policy.alias_resolutions if policy else {}
    rev_map = rcr.reverse_aliases_for("google", policy)
    grouped: dict[str, dict[str, Any]] = {}

    def _bucket(raw_id: str) -> tuple[str, dict[str, Any], str | None]:
        canonical, chain, _, mode_sfx = rcr.resolve_google_id(raw_id, alias_map)
        b = grouped.setdefault(canonical, {
            "aliases": [], "p_lvls": set(), "tiers": [], "rank": 0,
            "raw_def": None, "def_rank": -1, "live": [], "modes": [],
        })
        rcr.attach_aliases(b["aliases"], canonical, raw_id, chain, rev_map)
        return canonical, b, mode_sfx

    if prov is not None:
        for tier, raw_id in prov.models.items():
            _, b, mode_sfx = _bucket(raw_id)
            if mode_sfx is not None:
                rcr.add_unique(b["modes"], mode_sfx)
                continue
            rk = tier_rank(prov, tier)
            b["tiers"].append(tier)
            b["p_lvls"].update(policy_levels_for_tier(prov, tier))
            b["rank"] = max(b["rank"], rk)
            if (t_def := (prov.effort_map.get(tier) or {}).get("standard")) is not None and rk >= b["def_rank"]:
                b["raw_def"], b["def_rank"] = t_def.lower(), rk
    for live in agy.models:
        for raw_id in (live.aliases or (live.base_model_id,)):
            canonical, b, mode_sfx = _bucket(raw_id)
            b["live"].append(rcr.slice_agy_live(live, canonical, raw_id, mode_sfx))
    return grouped


def _google_state(
    canonical: str, is_allowed: bool, agy: rcd.AgyDiscovery, has_live: bool, eligible: tuple[str, ...]
) -> tuple[str, bool, str, str | None]:
    if not is_native_provider_model("google", canonical):
        return (STATUS_RESTRICTED, has_live, "provider_boundary",
                "proxied cross-vendor model on antigravity endpoint; excluded to preserve provider boundary")
    if not is_allowed:
        return STATUS_RESTRICTED, has_live, "agy_models", "not in providers.google.models policy allowlist"
    if not agy.client_installed:
        return STATUS_UNAVAILABLE, False, "agy_cli_missing", agy.error or "agy CLI not installed"
    if not agy.ok:
        return STATUS_UNKNOWN, False, "agy_discovery_failed", agy.error or "agy discovery failed"
    if not has_live:
        return STATUS_UNAVAILABLE, False, "agy_models", "not returned by agy models"
    if not eligible:
        return STATUS_RESTRICTED, True, "agy_models", "no eligible thinking levels (empty intersection)"
    return STATUS_SELECTABLE, True, "agy_models", None


def build_google_entries(
    entry_cls: type[Any], policy: rrp.RoutingPolicy | None, agy: rcd.AgyDiscovery
) -> list[Any]:
    prov = policy.providers.get("google") if policy else None
    if prov is None and not agy.models:
        return []
    entries: list[Any] = []
    for canonical, info in _group_google_specs(policy, prov, agy).items():
        live_items: list[rcd.DiscoveredAgyModel] = info["live"]
        can_use = is_native_provider_model("google", canonical) and bool(info["tiers"])
        p_lvls = (
            rcr.apply_policy_constraints(
                info["p_lvls"], "google", prov, policy, canonical, info["aliases"]
            )
            if (can_use and prov is not None) else ()
        )
        wire = ordered_levels({lvl for m in live_items for lvl in m.wire_levels}) if (agy.ok and live_items) else ()
        modes = tuple(dict.fromkeys([*info["modes"], *(mode for m in live_items for mode in m.excluded_modes)]))
        eligible = intersect_levels(wire, p_lvls) if can_use else ()
        raw_def = info["raw_def"] or (eligible[0] if eligible else None)
        default_lvl, warns = validate_default(raw_def, eligible, canonical) if can_use else (None, ())
        state = _google_state(canonical, bool(info["tiers"]), agy, bool(live_items), eligible)
        primary_disp = next(
            (m.display_name for m in live_items if m.base_model_id == canonical),
            live_items[0].display_name if live_items else canonical,
        )
        entries.append(rcr.make_entry(
            entry_cls, "google", canonical, primary_disp if state[0] == STATUS_SELECTABLE else canonical,
            "agy", "google:antigravity", (eligible, wire, p_lvls), default_lvl, state,
            info["rank"] if can_use else 0, aliases=tuple(info["aliases"]),
            excluded_modes=modes, warnings=warns,
        ))
    return entries


def _zai_state(
    canonical: str, claude: rcd.ClaudeDiscovery, glm: rcd.GlmProfile, prov: rrp.ProviderPolicy,
    policy_is_public: bool, is_mapped: bool, raw_id: str, eligible: tuple[str, ...],
) -> tuple[str, bool, str, str | None]:
    if is_mapped and not is_native_provider_model("zai", canonical):
        return (STATUS_RESTRICTED, False, "provider_boundary",
                "cross-vendor model mapped into zai profile; excluded to preserve provider boundary")
    if (blk := rcr.claude_cli_blocker(claude)) is not None:
        return blk
    if not glm.configured:
        if prov.is_example_profile or policy_is_public:
            return STATUS_UNKNOWN, False, "example_profile_only", "example profile only; no credential-free local GLM profile"
        return STATUS_UNAVAILABLE, False, "glm_profile_absent", "no credential-free local GLM model mapping configured"
    if not is_mapped:
        return STATUS_UNAVAILABLE, False, "glm_mapping_missing", f"no explicit local GLM mapping for '{raw_id}'"
    if not eligible:
        return STATUS_RESTRICTED, False, "local_config_unverified", "no eligible thinking levels (empty wire/policy intersection)"
    return STATUS_SELECTABLE, False, "local_config_unverified", None


def _resolve_zai_mapping(
    raw_id: str, glm: rcd.GlmProfile, policy: rrp.RoutingPolicy | None
) -> tuple[str, bool, tuple[str, ...]]:
    alias_map = policy.alias_resolutions if policy else {}
    if raw_id in glm.token_to_wire:
        wire_id = glm.token_to_wire[raw_id]
    elif raw_id in glm.token_to_wire.values():
        wire_id = raw_id
    else:
        raw_canon, _ = rrp.resolve_canonical_id(raw_id, alias_map)
        if not is_native_provider_model("zai", raw_canon):
            return raw_id, False, ()
        matched = next(
            (w for w in glm.token_to_wire.values() if rrp.resolve_canonical_id(w, alias_map)[0] == raw_canon),
            None,
        )
        if matched is None:
            return raw_id, False, ()
        wire_id = matched
    canon, chain = rrp.resolve_canonical_id(wire_id, alias_map)
    if canon != wire_id and is_native_provider_model("zai", canon):
        return canon, True, (wire_id, *chain)
    return wire_id, True, ()


def _group_zai_specs(
    policy: rrp.RoutingPolicy | None, prov: rrp.ProviderPolicy, glm: rcd.GlmProfile
) -> dict[str, dict[str, Any]]:
    rev_map = rcr.reverse_aliases_for("zai", policy)
    for tok, wire_id in glm.token_to_wire.items():
        w_canon, w_mapped, _ = _resolve_zai_mapping(wire_id, glm, policy)
        if w_mapped and w_canon != tok and is_native_provider_model("zai", w_canon):
            rcr.add_unique(rev_map.setdefault(w_canon, []), tok)
    grouped: dict[str, dict[str, Any]] = {}
    for tier, raw_id in prov.models.items():
        canonical, is_mapped, chain = _resolve_zai_mapping(raw_id, glm, policy)
        rank = tier_rank(prov, tier)
        b = grouped.setdefault(canonical, {
            "aliases": [], "raw_id": raw_id, "is_mapped": False,
            "p_lvls": set(), "rank": rank, "raw_def": None, "def_rank": -1,
        })
        rcr.attach_aliases(b["aliases"], canonical, raw_id, chain, rev_map)
        b["is_mapped"] = b["is_mapped"] or is_mapped
        b["p_lvls"].update(policy_levels_for_tier(prov, tier))
        b["rank"] = max(b["rank"], rank)
        tier_def = glm.fixed_effort or (prov.effort_map.get(tier) or {}).get("standard")
        if tier_def is not None and rank >= b["def_rank"]:
            b["raw_def"], b["def_rank"] = tier_def.lower(), rank
    return grouped


def build_zai_entries(
    entry_cls: type[Any], policy: rrp.RoutingPolicy | None, claude: rcd.ClaudeDiscovery,
    glm: rcd.GlmProfile, zai_wire_levels: tuple[str, ...] = ZAI_WIRE_LEVELS,
) -> list[Any]:
    prov = policy.providers.get("zai") if policy else None
    if prov is None:
        return []
    effective_wire = intersect_levels(claude.wire_levels, zai_wire_levels) if claude.ok else ()
    policy_is_public = bool(policy and policy.is_public_example)
    entries: list[Any] = []
    for canonical, info in _group_zai_specs(policy, prov, glm).items():
        is_mapped = bool(info["is_mapped"])
        native = is_native_provider_model("zai", canonical)
        base_pol = rcr.apply_policy_constraints(
            info["p_lvls"], "zai", prov, policy, canonical, info["aliases"]
        )
        p_lvls = intersect_levels(base_pol, (glm.fixed_effort,)) if glm.fixed_effort else base_pol
        eligible = intersect_levels(effective_wire, p_lvls) if (is_mapped and native) else ()
        raw_def = info["raw_def"] or (eligible[0] if eligible else None)
        default_lvl, warns = validate_default(raw_def, eligible, canonical) if (is_mapped and native) else (None, ())
        state = _zai_state(canonical, claude, glm, prov, policy_is_public, is_mapped, info["raw_id"], eligible)
        entries.append(rcr.make_entry(
            entry_cls, "zai", canonical, canonical, "claude-glm", "zai:claude-glm",
            (eligible, effective_wire, p_lvls if native else ()), default_lvl, state,
            info["rank"] if native else 0, aliases=tuple(info["aliases"]), warnings=warns,
        ))
    return entries


def resolve_provider_recommendation(
    rec_cls: type[Any], dest_provider: str, entries: list[Any],
    policy: rrp.RoutingPolicy | None, glm: rcd.GlmProfile, use_external_resolver: bool,
) -> tuple[list[Any], Any | None]:
    selectable = [e for e in entries if e.status == STATUS_SELECTABLE]
    if not selectable:
        return entries, None
    prov = policy.providers.get(dest_provider) if policy else None
    rec_raw, rec_effort, _ = (
        rrp.resolve_deep_reasoning(policy, prov, use_external_resolver=use_external_resolver)
        if (policy and prov) else (None, None, "none")
    )
    if rec_raw and dest_provider == "zai":
        rec_canon, _, _ = _resolve_zai_mapping(rec_raw, glm, policy)
    elif rec_raw and dest_provider == "google":
        rec_canon, _, _, _ = rcr.resolve_google_id(rec_raw, policy.alias_resolutions if policy else {})
    elif rec_raw and policy:
        rec_canon, _ = rrp.resolve_canonical_id(rec_raw, policy.alias_resolutions)
    else:
        rec_canon = rec_raw

    chosen = next((e for e in selectable if e.canonical_model_id == rec_canon or (rec_raw and rec_raw in e.aliases)), None)
    sub_from, sub_reason = None, None
    if chosen is None:
        chosen = sorted(selectable, key=lambda e: (-e.policy_rank, e.canonical_model_id))[0]
        if rec_canon:
            sub_from = rec_canon
            orig = next((e for e in entries if e.canonical_model_id == rec_canon or (rec_raw and rec_raw in e.aliases)), None)
            why = (orig.exclusion_reason if orig else None) or "unavailable"
            sub_reason = f"policy deep_reasoning model '{rec_canon}' is unavailable ({why}); substituted '{chosen.canonical_model_id}'"

    chosen_def, extra_warns = chosen.native_default, []
    if rec_effort and sub_from is None:
        rec_eff_low = rec_effort.lower()
        if rec_eff_low in chosen.eligible_levels:
            chosen_def = rec_eff_low
        else:
            extra_warns.append(f"contradictory deep_reasoning effort '{rec_eff_low}' for {chosen.canonical_model_id} not in {list(chosen.eligible_levels)}")

    updated = [
        replace(e, is_policy_recommended=True, native_default=chosen_def, warnings=tuple([*e.warnings, *extra_warns]))
        if e.canonical_model_id == chosen.canonical_model_id else e for e in entries
    ]
    rec = rec_cls(
        destination_provider=dest_provider, model_id=chosen.canonical_model_id, client=chosen.client,
        native_default=chosen_def, eligible_levels=chosen.eligible_levels,
        substituted_from=sub_from, substitution_reason=sub_reason,
    )
    return updated, rec
