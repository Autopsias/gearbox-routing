"""review_selection_format.py — ordering, parsing, diagnostics, and prompt formatting."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Mapping, Sequence

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_levels as rl  # noqa: E402
import review_models as rm  # noqa: E402
import review_provider_catalog as rpc  # noqa: E402
import review_routing_parser as rrp  # noqa: E402

STABLE_PROVIDER_ORDER: tuple[str, ...] = ("anthropic", "openai", "google", "zai")

_HOST_ENV_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("CODEX_THREAD_ID", "openai"),
    ("CODEX_SANDBOX", "openai"),
    ("CODEX_CI", "openai"),
    ("CODEX_COMPANION_SESSION_ID", "openai"),
    ("ANTIGRAVITY_AGENT", "google"),
    ("ANTIGRAVITY_CLI_ALIAS", "google"),
    ("GEMINI_CLI", "google"),
    ("CLAUDECODE", "anthropic"),
    ("CLAUDE_CODE_ENTRYPOINT", "anthropic"),
    ("CLAUDE_CODE_SESSION_ID", "anthropic"),
)

_MODEL_PREFIX_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("claude", "anthropic"),
    ("gpt", "openai"),
    ("codex", "openai"),
    ("o1", "openai"),
    ("o3", "openai"),
    ("o4", "openai"),
    ("gemini", "google"),
    ("glm", "zai"),
)


_ASCII_DIGITS = frozenset("0123456789")


def is_ascii_digits(raw: str) -> bool:
    """Return True iff raw is a non-empty string of ASCII 0-9 digits."""
    return bool(raw) and all(ch in _ASCII_DIGITS for ch in raw)


def parse_menu_index(raw: str, max_index: int) -> int | None:
    """Parse a 1-based ASCII menu index in [1, max_index] without calling int()."""
    if max_index < 1 or not raw or raw[0] == "0":
        return None
    if len(raw) > len(str(max_index)) or not is_ascii_digits(raw):
        return None
    value = 0
    for ch in raw:
        value = value * 10 + (ord(ch) - 48)
    return value if 1 <= value <= max_index else None


def preview_token(raw: str, limit: int = 40) -> str:
    """Bound user-supplied tokens shown in re-prompt diagnostics."""
    return raw if len(raw) <= limit else f"{raw[:limit]}... ({len(raw)} chars)"


def _matches_model_name(
    entry: rm.ModelEntry, low: str, *, include_display: bool = True
) -> bool:
    if low == entry.canonical_model_id.lower():
        return True
    if include_display and low == entry.display_name.lower():
        return True
    return any(low == a.lower() for a in entry.aliases)


def _provider_from_current_model(catalog: rm.ModelCatalog) -> str | None:
    model_id = catalog.current_session.canonical_model_id.strip()
    low = model_id.lower()
    if not low or low in {"current", "current-session", "current_session"}:
        return None
    matched = [
        prov
        for prov, entries in catalog.providers.items()
        if any(_matches_model_name(e, low, include_display=False) for e in entries)
    ]
    if len(matched) == 1:
        return matched[0]
    for prefix, prov in _MODEL_PREFIX_PROVIDERS:
        if low.startswith(prefix):
            return prov
    return None


def detect_host_provider(
    catalog: rm.ModelCatalog, env: Mapping[str, str] | None = None
) -> str | None:
    """Infer host provider from current_session model or non-secret runtime markers."""
    from_model = _provider_from_current_model(catalog)
    if from_model is not None:
        return from_model
    source = os.environ if env is None else env
    for key, prov in _HOST_ENV_PROVIDERS:
        if source.get(key):
            return prov
    return None


def ordered_providers(
    catalog: rm.ModelCatalog, host_provider: str | None = None
) -> tuple[str, ...]:
    """Return catalog providers with host provider first, then stable order."""
    available = list(catalog.providers.keys())
    result: list[str] = []
    if host_provider:
        norm = rrp.normalize_provider(host_provider)
        if norm in available and norm != "current_session":
            result.append(norm)
    for prov in STABLE_PROVIDER_ORDER:
        if prov in available and prov not in result:
            result.append(prov)
    for prov in sorted(available):
        if prov not in result:
            result.append(prov)
    return tuple(result)


def all_providers_ordered(
    catalog: rm.ModelCatalog, host_provider: str | None = None
) -> tuple[tuple[rm.ModelEntry, rm.ProviderRecommendation], ...]:
    """Expand All providers into 1 policy recommendation per eligible provider."""
    rec_by_prov = {r.destination_provider: r for r in catalog.all_providers_recommendations}
    items: list[tuple[rm.ModelEntry, rm.ProviderRecommendation]] = []
    for prov in ordered_providers(catalog, host_provider):
        rec = rec_by_prov.get(prov)
        if rec is None or not rec.model_id:
            continue
        entry = catalog.get_entry(prov, rec.model_id)
        if entry is not None and entry.status == rm.STATUS_SELECTABLE:
            items.append((entry, rec))
    return tuple(items)


def ordered_selectable_models(
    catalog: rm.ModelCatalog, host_provider: str | None = None
) -> tuple[rm.ModelEntry, ...]:
    """Return all selectable provider models in host-first, stable provider order."""
    return tuple(
        entry
        for prov in ordered_providers(catalog, host_provider)
        for entry in catalog.providers.get(prov, ())
        if entry.status == rm.STATUS_SELECTABLE
    )


def common_thinking_levels(models: Sequence[rm.ModelEntry]) -> tuple[str, ...]:
    if not models:
        return ()
    common = set(models[0].eligible_levels)
    for item in models[1:]:
        common &= set(item.eligible_levels)
    return rpc.ordered_levels(common)


def find_compatible_alternatives(
    catalog: rm.ModelCatalog,
    chosen: Sequence[rm.ModelEntry],
    host_provider: str | None = None,
) -> tuple[str, ...]:
    """Suggest compatible subsets or same-provider swaps when intersection is empty."""
    suggestions: list[str] = []
    if len(chosen) >= 2:
        for idx, dropped in enumerate(chosen):
            subset = [m for i, m in enumerate(chosen) if i != idx]
            lvls = common_thinking_levels(subset)
            if lvls:
                names = ", ".join(
                    f"{m.destination_provider}/{m.canonical_model_id}" for m in subset
                )
                suggestions.append(
                    f"Keep [{names}] (shared levels: {', '.join(lvls)}) — "
                    f"excludes {dropped.destination_provider}/{dropped.canonical_model_id}"
                )
    selectable = ordered_selectable_models(catalog, host_provider)
    chosen_keys = {m.key for m in chosen}
    for idx, target in enumerate(chosen):
        others = [m for i, m in enumerate(chosen) if i != idx]
        if not others:
            continue
        for alt in selectable:
            if alt.destination_provider != target.destination_provider:
                continue
            if alt.key in chosen_keys:
                continue
            lvls = common_thinking_levels([*others, alt])
            if lvls:
                suggestions.append(
                    f"Replace {target.destination_provider}/{target.canonical_model_id} with "
                    f"{alt.destination_provider}/{alt.canonical_model_id} "
                    f"(shared levels: {', '.join(lvls)})"
                )
    if not suggestions:
        suggestions.append(
            "Pick a single model or Current model so one native level applies."
        )
    return tuple(suggestions)


def collect_missing_capabilities(
    catalog: rm.ModelCatalog,
    chosen: Sequence[rm.ModelEntry],
    host_provider: str | None = None,
) -> tuple[str, ...]:
    items: list[str] = []
    for prov in ordered_providers(catalog, host_provider):
        non_sel = [e for e in catalog.providers.get(prov, ()) if e.status != rm.STATUS_SELECTABLE]
        if non_sel:
            summary = ", ".join(f"{e.canonical_model_id} [{e.status}]" for e in non_sel)
            items.append(f"{prov}: unavailable/restricted — {summary}")
    for m in chosen:
        if m.excluded_modes:
            items.append(
                f"{m.destination_provider}/{m.canonical_model_id}: "
                f"excluded non-thinking modes ({', '.join(m.excluded_modes)})"
            )
        if not m.access_verified:
            items.append(
                f"{m.destination_provider}/{m.canonical_model_id}: "
                f"access unverified ({m.availability_evidence})"
            )
    items.extend(f"catalog warning: {warn}" for warn in catalog.warnings)
    return tuple(items)


def fresh_session_info(
    chosen: Sequence[rm.ModelEntry],
    shared_level: str | None,
    fresh_session_levels: Sequence[str],
) -> tuple[bool, str | None]:
    if shared_level is None:
        return False, None
    if shared_level in {lvl.lower() for lvl in fresh_session_levels}:
        return True, f"Thinking level '{shared_level}' requires a fresh session before starting."
    for m in chosen:
        if m.destination_provider == "current_session" and m.native_default and shared_level != m.native_default:
            return (
                True,
                f"Changing current session thinking level from '{m.native_default}' "
                f"to '{shared_level}' requires a fresh session.",
            )
    return False, None


def build_usage_implications(
    chosen: Sequence[rm.ModelEntry],
    subs: dict[str, rm.ProviderRecommendation],
) -> tuple[str, ...]:
    lines: list[str] = []
    has_external = any(m.destination_provider != "current_session" for m in chosen)
    if len(chosen) == 1 and not has_external:
        lines.append("1 review in the current session (no external providers).")
    else:
        noun = "review" if len(chosen) == 1 else "reviews"
        lines.append(f"{len(chosen)} {noun} in order. Additional usage may be billed.")
    for m in chosen:
        rec = subs.get(m.destination_provider)
        if rec and rec.substituted_from:
            reason = rec.substitution_reason or "policy fallback"
            lines.append(
                f"{m.destination_provider}: using {m.canonical_model_id} instead of "
                f"{rec.substituted_from} ({reason})."
            )
    return tuple(lines)


def format_model_question(
    catalog: rm.ModelCatalog,
    host_provider: str | None,
    all_items: Sequence[tuple[rm.ModelEntry, rm.ProviderRecommendation]],
) -> str:
    lines = [
        "1  Which models should review this repository?",
        f"   1. Current model — {catalog.current_session.display_name}",
        "   2. Choose models — pick one or more models in order",
    ]
    if all_items:
        names = ", ".join(
            f"{e.destination_provider}/{e.canonical_model_id}" for e, _ in all_items
        )
        lines.append(f"   3. All providers ({len(all_items)}) — {names}")
        lines.append(
            "   All providers picks one recommended model from each eligible provider."
        )
    else:
        lines.append("   3. All providers (0) — no eligible external providers available")
    lines.append("")
    for prov in ordered_providers(catalog, host_provider):
        entries = [e for e in catalog.providers.get(prov, ()) if e.status == rm.STATUS_SELECTABLE]
        if not entries:
            continue
        tags = []
        for e in entries:
            label = f"{e.canonical_model_id} recommended" if e.is_policy_recommended else e.canonical_model_id
            if e.is_fixed_level and e.eligible_levels:
                label += f" [fixed: {e.eligible_levels[0]}]"
            tags.append(label)
        lines.append(f"   {prov:<10} {' · '.join(tags)}")
    lines.append("Reply with 1, 2, 3, or cancel:")
    return "\n".join(lines)


def format_custom_prompt(selectable: Sequence[rm.ModelEntry]) -> str:
    lines = [
        "Select models in the exact order to run (numbers or names, comma-separated):"
    ]
    for idx, entry in enumerate(selectable, start=1):
        rec = " (recommended)" if entry.is_policy_recommended else ""
        lvls = ", ".join(entry.eligible_levels) if entry.eligible_levels else "none"
        lines.append(
            f"   {idx}. {entry.destination_provider}/{entry.canonical_model_id}{rec} "
            f"[{entry.client}; levels: {lvls}]"
        )
    lines.append(
        "Enter ordered numbers or names (e.g. '2, 1' or 'openai/gpt-6.2-astra'), "
        "'back', or 'cancel':"
    )
    return "\n".join(lines)


def format_thinking_question(
    chosen: Sequence[rm.ModelEntry],
    common_levels: Sequence[str],
    fresh_session_levels: Sequence[str],
) -> str:
    lines = ["2  Which thinking level should all reviewers use?"]
    if not common_levels:
        lines.append(
            "   No thinking-level control is known for the current session; "
            "host settings will be preserved."
        )
        lines.append("   1. Keep current session settings")
        lines.append("Reply with 1 (keep), 'back', or 'cancel':")
        return "\n".join(lines)
    for idx, lvl in enumerate(common_levels, start=1):
        needs_fresh, _ = fresh_session_info(chosen, lvl, fresh_session_levels)
        note = " (requires fresh session)" if needs_fresh else ""
        lines.append(f"   {idx}. {lvl.capitalize()}{note}")
    fixed = [m for m in chosen if m.is_fixed_level and m.eligible_levels]
    if fixed:
        f_txt = ", ".join(
            f"{m.canonical_model_id}={m.eligible_levels[0]}" for m in fixed
        )
        lines.append(f"   Fixed-level reviewer(s): {f_txt}.")
    lines.extend(rl.shared_question_lines(chosen))
    lines.append("Reply with a number or level name, 'back', or 'cancel':")
    return "\n".join(lines)


def format_incompatibility(
    chosen: Sequence[rm.ModelEntry], alternatives: Sequence[str]
) -> str:
    lines = [
        "No shared thinking level is supported by all selected models.",
        "Affected models:",
    ]
    for m in chosen:
        lvls = ", ".join(m.eligible_levels) if m.eligible_levels else "none"
        fixed = " (fixed)" if m.is_fixed_level else ""
        lines.append(f"   - {m.destination_provider}/{m.canonical_model_id}: {lvls}{fixed}")
    lines.append("Compatible alternatives:")
    for alt in alternatives:
        lines.append(f"   - {alt}")
    return "\n".join(lines)


def format_confirmation(
    chosen: Sequence[rm.ModelEntry],
    shared_level: str | None,
    preserves_host: bool,
    usage: Sequence[str],
    missing: Sequence[str],
    fresh_reason: str | None,
    levels: Sequence[str] | None = None,
) -> str:
    shared_label = "Host settings" if preserves_host else (shared_level or "").capitalize()
    labels = [lvl.capitalize() for lvl in levels] if levels else [shared_label] * len(chosen)
    chain = "  ->  ".join(f"{m.canonical_model_id} · {lbl}" for m, lbl in zip(chosen, labels))
    lines = ["Confirm review plan:", f"   {chain}", "", "Recipients (in order):"]
    for idx, (m, lbl) in enumerate(zip(chosen, labels), start=1):
        lines.append(
            f"   {idx}. {m.destination_provider}/{m.canonical_model_id} "
            f"(client={m.client}, account={m.account_boundary}, level={lbl})"
        )
    lines.append("Usage implications:")
    for u in usage:
        lines.append(f"   - {u}")
    if fresh_reason:
        lines.append(f"Fresh session notice: {fresh_reason}")
    lines.append("Missing capabilities / notes:")
    if missing:
        for item in missing:
            lines.append(f"   - {item}")
    else:
        lines.append("   - None")
    lines.append("   1. Start review  |  2. Change choices  |  3. Cancel")
    lines.append("Reply with 1 (start), 2 (edit), or 3 (cancel):")
    return "\n".join(lines)


def _match_non_selectable(
    shown: str, low: str, catalog: rm.ModelCatalog
) -> tuple[rm.ModelEntry | None, str | None]:
    for entries in catalog.providers.values():
        for entry in entries:
            if entry.status != rm.STATUS_SELECTABLE and _matches_model_name(
                entry, low, include_display=False
            ):
                return None, f"model '{shown}' is {entry.status}: {entry.exclusion_reason}"
    return None, f"unknown model '{shown}'"


def _lookup_provider_entry(
    catalog: rm.ModelCatalog, p_raw: str, m_raw: str
) -> rm.ModelEntry | None:
    entry = catalog.get_entry(p_raw, m_raw)
    if entry is not None:
        return entry
    norm_p = rrp.normalize_provider(p_raw)
    m_low = m_raw.lower()
    pool: Sequence[rm.ModelEntry] = (
        (catalog.current_session,)
        if norm_p == "current_session"
        else catalog.providers.get(norm_p, ())
    )
    return next((e for e in pool if _matches_model_name(e, m_low)), None)


def resolve_custom_token(
    token: str,
    catalog: rm.ModelCatalog,
    selectable: Sequence[rm.ModelEntry],
) -> tuple[rm.ModelEntry | None, str | None]:
    raw = token.strip()
    shown = preview_token(raw)
    if is_ascii_digits(raw):
        idx = parse_menu_index(raw, len(selectable))
        if idx is not None:
            return selectable[idx - 1], None
        return None, f"number '{shown}' is out of range (1..{len(selectable)})"
    low = raw.lower()
    if low in {"current", "current-session", "current_session"}:
        return catalog.current_session, None
    if "/" in raw or ":" in raw:
        sep = "/" if "/" in raw else ":"
        p_raw, m_raw = raw.split(sep, 1)
        entry = _lookup_provider_entry(catalog, p_raw.strip(), m_raw.strip())
        if entry is None:
            return None, f"unknown model '{shown}'"
        if entry.status != rm.STATUS_SELECTABLE:
            return None, f"model '{shown}' is {entry.status}: {entry.exclusion_reason}"
        return entry, None
    matches = [e for e in selectable if _matches_model_name(e, low)]
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        opts = ", ".join(f"{m.destination_provider}/{m.canonical_model_id}" for m in matches)
        return None, f"ambiguous model '{shown}' (matches {opts}); use provider/model"
    return _match_non_selectable(shown, low, catalog)


def parse_custom_selection(
    reply: str,
    catalog: rm.ModelCatalog,
    selectable: Sequence[rm.ModelEntry],
) -> tuple[list[rm.ModelEntry], list[str]]:
    tokens = [t.strip() for t in re.split(r"[,;]+", reply) if t.strip()]
    if len(tokens) == 1 and " " in tokens[0]:
        single_entry, _ = resolve_custom_token(tokens[0], catalog, selectable)
        if single_entry is None:
            tokens = [p for p in tokens[0].split() if p]
    if not tokens:
        return [], ["no models entered"]
    chosen: list[rm.ModelEntry] = []
    seen: set[tuple[str, str]] = set()
    errors: list[str] = []
    for tok in tokens:
        entry, err = resolve_custom_token(tok, catalog, selectable)
        if err:
            errors.append(err)
        elif entry is not None and entry.key not in seen:
            seen.add(entry.key)
            chosen.append(entry)
    return chosen, errors
