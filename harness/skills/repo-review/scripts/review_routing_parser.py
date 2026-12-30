#!/usr/bin/env python3
"""review_routing_parser.py — stdlib-only parser for private and public model-routing.yaml.

Delegates strict YAML parsing to review_yaml (fail-closed) and file I/O to
review_io (exact allowlist, no symlinks, pre-open regular-file check). Zero
hard imports from scripts/resolve_route.py or skills/plan-execute/scripts/*.
Optionally delegates deep_reasoning lookup ONLY to this skill's own installed
scripts/resolve_route.py (never derived from caller-supplied routing paths).
"""
from __future__ import annotations

import importlib.util
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import review_io as rio
from review_yaml import YamlParseError, parse_yaml_subset

CANONICAL_THINKING_LEVELS: tuple[str, ...] = ("minimal", "low", "medium", "high", "xhigh", "max")
NON_THINKING_MODES: tuple[str, ...] = ("ultra", "persistent")
# Modes the operator may pick for one named model; never a shared level or a default.
OPERATOR_ELECTED_MODES: tuple[str, ...] = ("persistent",)
PROVIDER_ALIASES: dict[str, str] = {"gemini": "google"}

NATIVE_PROVIDER_PREFIXES: dict[str, tuple[str, ...]] = {
    "anthropic": ("claude-",), "openai": ("gpt-", "o1-", "o3-", "o4-", "codex-"),
    "google": ("gemini-", "gemma-"), "zai": ("glm-",),
}
NATIVE_PROVIDER_EXACT: dict[str, frozenset[str]] = {
    "anthropic": frozenset({"haiku", "sonnet", "opus", "fable"}), "openai": frozenset({"o1", "o3", "o4"}),
}
KNOWN_MODEL_PREFIXES: tuple[str, ...] = tuple(
    p for prefixes in NATIVE_PROVIDER_PREFIXES.values() for p in prefixes
)
INVALID_CEILING = "__invalid__"
_MODEL_ID_TOKEN_RX = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)*$")
_SENTENCE_SPLIT_RX = re.compile(r"(?:\.(?=\s|$)|[!\n])+")
_ASTRA_RECORD_ONLY_RX = re.compile(
    r"^\s*RECORD\s+ONLY\s*(?:\([^)]*\))?\s*[\u2014-]\s*gpt-6-astra"
    r"(?=$|\s*(?:[.,;()\u2014]|$)|\s+is\s+NOT\b)"
)


@dataclass(frozen=True)
class ProviderPolicy:
    raw_name: str
    destination_provider: str
    calibration_status: str
    is_example_profile: bool
    models: dict[str, str]
    effort_control: str | None
    effort_map: dict[str, dict[str, str | None]]
    native_effort_ceiling: dict[str, str]
    task_classes: dict[str, dict[str, str]]
    effort_ladder: dict[str, tuple[str, ...]]
    model_ladder: tuple[str, ...]
    apex_model: str | None
    apex_effort_ladder: tuple[str, ...]
    degrade_floor: str | None
    disabled_models: tuple[str, ...]
    unattended_excluded: tuple[str, ...]


@dataclass(frozen=True)
class RoutingPolicy:
    source_path: str | None
    is_public_example: bool
    active_provider: str | None
    task_classes: dict[str, dict[str, str]]
    providers: dict[str, ProviderPolicy]
    alias_resolutions: dict[str, str]
    codex_non_route_models: tuple[str, ...]
    codex_never_default: tuple[str, ...]
    model_prices_ids: tuple[str, ...]
    disabled_models: tuple[str, ...] = ()
    unattended_excluded: tuple[str, ...] = ()
    source_verified: bool = False
    non_route_codex_levels: dict[str, tuple[str, ...]] = field(default_factory=dict)
    price_allowed_levels: dict[str, tuple[str, ...]] = field(default_factory=dict)
    price_fixed_effort: dict[str, tuple[str, ...]] = field(default_factory=dict)
    price_effort_ceiling: dict[str, str] = field(default_factory=dict)


def stricter_ceiling(a: str | None, b: str | None) -> str | None:
    """Return the stricter of two ceilings, or INVALID_CEILING if either is unknown."""
    if a is None:
        return b
    if b is None:
        return a
    la, lb = a.strip().lower(), b.strip().lower()
    if la not in CANONICAL_THINKING_LEVELS or lb not in CANONICAL_THINKING_LEVELS:
        return INVALID_CEILING
    return CANONICAL_THINKING_LEVELS[min(CANONICAL_THINKING_LEVELS.index(la), CANONICAL_THINKING_LEVELS.index(lb))]


def normalize_provider(name: str) -> str:
    low = name.strip().lower()
    return PROVIDER_ALIASES.get(low, low)


def is_native_provider_model(destination_provider: str, model_id: str) -> bool:
    """Return True only when model_id belongs to destination_provider's vendor family."""
    low = model_id.strip().lower()
    if low in NATIVE_PROVIDER_EXACT.get(destination_provider, frozenset()):
        return True
    return any(low.startswith(p) for p in NATIVE_PROVIDER_PREFIXES.get(destination_provider, ()))


def resolve_canonical_id(
    raw_id: str, alias_map: Mapping[str, str]
) -> tuple[str, tuple[str, ...]]:
    """Resolve raw_id transitively through alias_map with deterministic cycle handling."""
    cur = raw_id
    order: list[str] = []
    while cur not in order and cur in alias_map:
        order.append(cur)
        nxt = alias_map[cur]
        if not nxt or nxt == cur:
            break
        cur = nxt
    if cur in order:
        cur = min(order[order.index(cur) :])
    return cur, tuple(a for a in order if a != cur)


def _req_dict(value: Any, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise YamlParseError(f"{name} must be a mapping")
    return value


def _as_scalar(value: Any, strict_name: str | None = None) -> str | None:
    if isinstance(value, (dict, list)):
        if strict_name:
            raise YamlParseError(f"{strict_name} must be a scalar")
        return None
    s = "" if value is None else str(value).strip()
    return None if (not s or s in ("null", "~")) else s


def _req_str_list(value: Any, name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise YamlParseError(f"{name} must be a list")
    return [s for item in value if (s := _as_scalar(item, f"{name} items")) is not None]


def _as_str_dict(value: Any, name: str) -> dict[str, str]:
    return {
        str(k): s for k, v in _req_dict(value, name).items()
        if (s := _as_scalar(v, f"{name}.{k}")) is not None
    }


def _parse_task_classes_map(raw: Any, name: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for cls_name, row in _req_dict(raw, name).items():
        row_map = _req_dict(row, f"{name}.{cls_name}")
        tier, effort = _as_scalar(row_map.get("tier")), _as_scalar(row_map.get("effort"))
        if tier and effort:
            out[str(cls_name)] = {"tier": tier, "intent": effort}
    return out


def _parse_effort_map(raw: Any, tiers: list[str]) -> dict[str, dict[str, str | None]]:
    map_data = _req_dict(raw, "effort.map")
    out: dict[str, dict[str, str | None]] = {}
    for tier in tiers:
        if tier in map_data and map_data[tier] is not None:
            if row := _req_dict(map_data[tier], f"effort.map.{tier}"):
                out[tier] = {str(k): _as_scalar(v) for k, v in row.items()}
    return out


def _parse_effort_ladder(raw: Any) -> dict[str, tuple[str, ...]]:
    return {
        str(tier): tuple(lst)
        for tier, items in _req_dict(raw, "escalation.effort_ladder").items()
        if (lst := _req_str_list(items, f"escalation.effort_ladder.{tier}"))
    }


def _parse_provider_policy(raw_name: str, data: dict[str, Any]) -> ProviderPolicy:
    cal = _req_dict(data.get("calibration"), f"providers.{raw_name}.calibration")
    cal_status = _as_scalar(cal.get("status")) or "unknown"
    ref = (_as_scalar(cal.get("research_ref")) or "").upper()
    is_example = (
        "ILLUSTRATIVE" in ref or "EXAMPLE" in ref
        or cal_status.lower() in ("unresearched", "example", "illustrative")
    )
    models = _as_str_dict(data.get("models"), f"providers.{raw_name}.models")
    effort = _req_dict(data.get("effort"), f"providers.{raw_name}.effort")
    esc = _req_dict(data.get("escalation"), f"providers.{raw_name}.escalation")
    deg = _req_dict(data.get("degrade"), f"providers.{raw_name}.degrade")
    ceil = _as_str_dict(effort.get("native_effort_ceiling"), f"providers.{raw_name}.effort.native_effort_ceiling")
    return ProviderPolicy(
        raw_name=raw_name, destination_provider=normalize_provider(raw_name),
        calibration_status=cal_status, is_example_profile=is_example, models=models,
        effort_control=_as_scalar(effort.get("control")),
        effort_map=_parse_effort_map(effort.get("map"), list(models)),
        native_effort_ceiling={k: v.lower() for k, v in ceil.items()},
        task_classes=_parse_task_classes_map(data.get("task_classes"), f"providers.{raw_name}.task_classes"),
        effort_ladder=_parse_effort_ladder(esc.get("effort_ladder")),
        model_ladder=tuple(_req_str_list(esc.get("model_ladder"), "model_ladder")),
        apex_model=_as_scalar(esc.get("apex_model")),
        apex_effort_ladder=tuple(_req_str_list(esc.get("apex_effort_ladder"), "apex_effort_ladder")),
        degrade_floor=_as_scalar(deg.get("floor")),
        disabled_models=tuple(_req_str_list(data.get("disabled_models"), "disabled_models")),
        unattended_excluded=tuple(_req_str_list(data.get("unattended_excluded"), "unattended_excluded")),
    )


def _extract_price_effort(
    key: str, val: dict[str, Any]
) -> tuple[set[str] | None, str | None, str | None]:
    declared: set[str] | None = None
    for field_name in ("effort_levels", "allowed_levels"):
        if field_name in val and val[field_name] is not None:
            items = _req_str_list(val[field_name], f"prices.{key}.{field_name}")
            cur = {x.lower() for x in items if x.lower() in CANONICAL_THINKING_LEVELS}
            declared = cur if declared is None else (declared & cur)
    fixed = _as_scalar(val.get("fixed_effort"), f"prices.{key}.fixed_effort")
    if fixed:
        fixed = fixed.lower()
        if declared is None and fixed in CANONICAL_THINKING_LEVELS:
            declared = {fixed}
    ceiling = _as_scalar(val.get("native_effort_ceiling"), f"prices.{key}.native_effort_ceiling")
    return declared, fixed, (ceiling.lower() if ceiling else None)


def _extract_alias_target(key: str, note: str, explicit_target: str | None = None) -> str | None:
    if explicit_target is not None:
        if not _MODEL_ID_TOKEN_RX.fullmatch(explicit_target):
            raise YamlParseError(f"prices.{key}.resolves_to must be a valid model ID")
        return explicit_target
    if key == "astra" and _ASTRA_RECORD_ONLY_RX.match(note):
        return "gpt-6-astra"
    esc_key = re.escape(key)
    decl_rx = re.compile(
        r"^(?:v\d+(?:\.\d+)*\s*(?:\([^)]*\))?\s*:\s*)?"
        r"(?:(?:[Tt]he\s+)?(?:([`\"']?)" + esc_key + r"\1(?:\s+alias)?)\s+)?"
        r"RESOLVES\s+TO\s+([`\"']?)([A-Za-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)*)\2"
        r"(?=$|\s*(?:[,;()\]\u2014]|$)|\.(?:$|\s*(?:[,;()\]\u2014]|$)))"
    )
    for sent in _SENTENCE_SPLIT_RX.split(note):
        s = sent.strip()
        if s and (m := decl_rx.match(s)) is not None:
            return m.group(3)
    return None


def _parse_prices_metadata(
    doc: dict[str, Any],
) -> tuple[dict[str, str], list[str], dict[str, set[str]], dict[str, str], dict[str, str]]:
    aliases: dict[str, str] = {}
    codex_models: list[str] = []
    raw_levels: dict[str, set[str]] = {}
    fixed_map: dict[str, str] = {}
    ceil_map: dict[str, str] = {}
    for raw_key, val in _req_dict(doc.get("prices"), "prices").items():
        if not isinstance(val, dict):
            continue
        key, note = str(raw_key), _as_scalar(val.get("note")) or ""
        explicit = _as_scalar(val.get("resolves_to"), f"prices.{key}.resolves_to")
        target = _extract_alias_target(key, note, explicit)
        if target:
            aliases[key] = target
        if is_native_provider_model("openai", key):
            codex_models.append(key)
        elif target and is_native_provider_model("openai", target):
            codex_models.append(target)
        lvls, fixed, ceiling = _extract_price_effort(key, val)
        if lvls is not None:
            raw_levels[key] = lvls
        if fixed:
            fixed_map[key] = fixed
        if ceiling:
            ceil_map[key] = ceiling
    return aliases, codex_models, raw_levels, fixed_map, ceil_map


def _add_canonical_level(bucket: dict[str, set[str]], model: str, raw_lvl: Any) -> None:
    lvl = _as_scalar(raw_lvl)
    if lvl and lvl.lower() in CANONICAL_THINKING_LEVELS:
        bucket.setdefault(model, set()).add(lvl.lower())


def _parse_codex_non_route(
    doc: dict[str, Any],
    price_codex: list[str],
    price_levels: dict[str, set[str]],
    aliases: dict[str, str],
) -> tuple[tuple[str, ...], tuple[str, ...], dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    models: list[str] = []
    lvls_by_raw: dict[str, set[str]] = {}
    orch = _req_dict(doc.get("codex_orchestrator"), "codex_orchestrator")
    orch_model = _as_scalar(orch.get("model"))
    if orch_model:
        models.append(orch_model)
        _add_canonical_level(lvls_by_raw, orch_model, orch.get("effort"))

    raw_lane = _req_dict(doc.get("codex_peer"), "codex_peer").get("lane")
    lane = raw_lane if isinstance(raw_lane, dict) else {}
    review_model = _as_scalar(lane.get("review_model"))
    if review_model:
        models.append(review_model)
        _add_canonical_level(lvls_by_raw, review_model, lane.get("review_effort"))
        triggers = _req_dict(lane.get("effort_by_trigger"), "codex_peer.lane.effort_by_trigger")
        for t_lvl in triggers.values():
            _add_canonical_level(lvls_by_raw, review_model, t_lvl)

    never_val = lane.get("never_default")
    never_list = (
        [s.lower() for s in _req_str_list(never_val, "codex_peer.lane.never_default")]
        if isinstance(never_val, list)
        else ([s.lower()] if (s := _as_scalar(never_val)) else [])
    )

    pub_orch = _req_dict(doc.get("orchestrator_lane"), "orchestrator_lane")
    if _as_scalar(pub_orch.get("vendor")) == "openai":
        ex_model = _as_scalar(pub_orch.get("model_example"))
        if ex_model:
            models.append(ex_model)
    models.extend(price_codex)

    price_canon: dict[str, set[str]] = {}
    for raw_id, items in price_levels.items():
        canon, _ = resolve_canonical_id(raw_id, aliases)
        price_canon[canon] = set(items) if canon not in price_canon else (price_canon[canon] & items)
    lvls_by_canon: dict[str, set[str]] = {k: set(v) for k, v in price_canon.items()}
    for raw_id, items in lvls_by_raw.items():
        canon, _ = resolve_canonical_id(raw_id, aliases)
        if canon not in price_canon:
            lvls_by_canon.setdefault(canon, set()).update(items)
    ordered_price = {k: tuple(x for x in CANONICAL_THINKING_LEVELS if x in v) for k, v in price_canon.items()}
    ordered_map = {k: tuple(x for x in CANONICAL_THINKING_LEVELS if x in v) for k, v in lvls_by_canon.items()}
    return tuple(dict.fromkeys(models)), tuple(dict.fromkeys(never_list)), ordered_map, ordered_price


def _canonicalize_price_constraints(
    fixed_raw: Mapping[str, str], ceil_raw: Mapping[str, str], aliases: Mapping[str, str]
) -> tuple[dict[str, tuple[str, ...]], dict[str, str]]:
    fixed_sets: dict[str, set[str]] = {}
    for k, v in fixed_raw.items():
        fixed_sets.setdefault(resolve_canonical_id(k, aliases)[0], set()).add(v)
    ceil_canon: dict[str, str] = {}
    for k, v in ceil_raw.items():
        ck = resolve_canonical_id(k, aliases)[0]
        if (merged_c := stricter_ceiling(ceil_canon.get(ck), v)) is not None:
            ceil_canon[ck] = merged_c
    return {k: tuple(sorted(vs)) for k, vs in fixed_sets.items()}, ceil_canon


def parse_routing_yaml(
    text: str, source_path: str | None = None, *, source_verified: bool = False
) -> RoutingPolicy:
    """Parse private or public model-routing.yaml strictly using stdlib only."""
    doc = parse_yaml_subset(text)
    active_raw = _as_scalar(doc.get("active_provider"))
    providers: dict[str, ProviderPolicy] = {}
    for raw_name, p_val in _req_dict(doc.get("providers"), "providers").items():
        pp = _parse_provider_policy(str(raw_name), _req_dict(p_val, f"providers.{raw_name}"))
        if pp.destination_provider in providers:
            raise YamlParseError(f"duplicate provider '{pp.destination_provider}'")
        providers[pp.destination_provider] = pp

    task_classes = _parse_task_classes_map(doc.get("task_classes_v2"), "task_classes_v2") or _parse_task_classes_map(doc.get("task_classes"), "task_classes")
    aliases, price_codex, price_lvls, fixed_raw, ceil_raw = _parse_prices_metadata(doc)
    codex_non_route, never_default, non_route_lvls, price_allowed = _parse_codex_non_route(doc, price_codex, price_lvls, aliases)
    fixed_canon, ceil_canon = _canonicalize_price_constraints(fixed_raw, ceil_raw, aliases)
    mp_ids = tuple(str(k) for k in _req_dict(doc.get("model_prices"), "model_prices"))
    is_public = "THIS GRID IS AN ILLUSTRATION" in text or (
        bool(providers) and all(p.is_example_profile for p in providers.values())
    )
    return RoutingPolicy(
        source_path=source_path, is_public_example=is_public,
        active_provider=normalize_provider(active_raw) if active_raw else None,
        task_classes=task_classes, providers=providers, alias_resolutions=aliases,
        codex_non_route_models=codex_non_route, codex_never_default=never_default,
        model_prices_ids=mp_ids,
        disabled_models=tuple(_req_str_list(doc.get("disabled_models"), "disabled_models")),
        unattended_excluded=tuple(_req_str_list(doc.get("unattended_excluded"), "unattended_excluded")),
        source_verified=source_verified, non_route_codex_levels=non_route_lvls,
        price_allowed_levels=price_allowed, price_fixed_effort=fixed_canon,
        price_effort_ceiling=ceil_canon,
    )


def _default_routing_candidates() -> list[Path]:
    here = Path(__file__).resolve()
    cands: list[Path] = []
    if len(here.parents) > 3:
        cands.extend((here.parents[3] / "model-routing.yaml", here.parents[3] / "claude" / "model-routing.yaml"))
    for key in ("CLAUDE_CONFIG_DIR", "CLAUDE_DIR"):
        if raw := (os.environ.get(key) or "").strip():
            base = Path(raw).expanduser()
            cands.extend((base / "model-routing.yaml", base / "claude" / "model-routing.yaml"))
    cands.append(Path.home() / ".claude" / "model-routing.yaml")
    return cands


def find_default_routing_path() -> Path | None:
    """Return the first valid, non-symlink allowlisted routing file path."""
    override = os.environ.get("REPO_REVIEW_ROUTING_SSOT") or os.environ.get("PLAN_EXECUTE_ROUTING_SSOT")
    if override:
        cand = Path(override)
        return cand if rio.validate_safe_file_path(cand, rio.ROUTING_ALLOWED_NAMES) else None
    for cand in _default_routing_candidates():
        if rio.validate_safe_file_path(cand, rio.ROUTING_ALLOWED_NAMES):
            return cand
    return None


def _parse_verified_file(path: Path, label: str) -> tuple[RoutingPolicy | None, list[str]]:
    text, err = rio.read_safe_regular_file(path, rio.ROUTING_ALLOWED_NAMES)
    if text is None:
        return None, [f"{label} unavailable: {err}"]
    try:
        resolved = str(path.resolve(strict=True))
        return parse_routing_yaml(text, source_path=resolved, source_verified=True), []
    except (YamlParseError, RecursionError, OSError):
        return None, [f"failed to parse {label}"]


def load_routing_policy(
    routing_path: Path | str | None = None, routing_text: str | None = None,
) -> tuple[RoutingPolicy | None, list[str]]:
    """Load and strictly parse routing policy using fail-closed file checks."""
    if routing_text is not None:
        try:
            return parse_routing_yaml(routing_text, source_path=None, source_verified=False), []
        except (YamlParseError, RecursionError):
            return None, ["failed to parse routing policy"]
    if routing_path is not None:
        return _parse_verified_file(Path(routing_path), "routing policy")
    if override := (os.environ.get("REPO_REVIEW_ROUTING_SSOT") or os.environ.get("PLAN_EXECUTE_ROUTING_SSOT")):
        return _parse_verified_file(Path(override), "routing policy override")
    for cand in _default_routing_candidates():
        pol, errs = _parse_verified_file(cand, "routing policy")
        if pol is not None:
            return pol, []
        if errs != ["routing policy unavailable: not_found"]:
            return None, errs
    return None, ["no model-routing.yaml found; keeping current-session option"]


def _load_optional_resolver() -> Any | None:
    """Load scripts/resolve_route.py ONLY from this skill's own install root."""
    here = Path(__file__).resolve()
    if len(here.parents) <= 3:
        return None
    trusted_root = here.parents[3]
    scripts_dir, cand = trusted_root / "scripts", trusted_root / "scripts" / "resolve_route.py"
    try:
        if scripts_dir.is_symlink() or cand.is_symlink() or not stat.S_ISREG(os.lstat(cand).st_mode):
            return None
        resolved = cand.resolve(strict=True)
        resolved.relative_to(trusted_root)
        spec = importlib.util.spec_from_file_location("_opt_resolve_route", resolved)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod if hasattr(mod, "resolve") else None
    except (ImportError, OSError, SyntaxError, AttributeError, ValueError):
        return None
    return None


def resolve_deep_reasoning(
    policy: RoutingPolicy, provider: ProviderPolicy, use_external_resolver: bool = True,
) -> tuple[str | None, str | None, str]:
    """Resolve deep_reasoning -> (model_id, native_effort, source_label)."""
    if (
        use_external_resolver and policy.source_verified and policy.source_path
        and rio.validate_safe_file_path(Path(policy.source_path), rio.ROUTING_ALLOWED_NAMES)
    ):
        if (mod := _load_optional_resolver()) is not None:
            err_cls = getattr(mod, "RouteResolverError", ValueError)
            try:
                res = mod.resolve("deep_reasoning", provider.raw_name, ssot_path=policy.source_path)
                if isinstance(res, dict) and res.get("model_id") in provider.models.values():
                    return res.get("model_id"), res.get("native_effort"), "resolve_route.py"
            except (err_cls, ValueError, KeyError, AttributeError, OSError):
                pass
    row = {**policy.task_classes, **provider.task_classes}.get("deep_reasoning")
    if not row:
        return None, None, "stdlib_fallback"
    tier, intent = row.get("tier", ""), row.get("intent", "standard")
    tier_map = provider.effort_map.get(tier, {})
    effort = tier_map.get(intent, tier_map.get("standard")) if tier_map else None
    return provider.models.get(tier), effort, "stdlib_fallback"
