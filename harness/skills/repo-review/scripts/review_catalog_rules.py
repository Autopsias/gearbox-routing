#!/usr/bin/env python3
"""review_catalog_rules.py — shared level math, alias helpers, and entry merging.

Stdlib-only helper shared by review_provider_catalog.py and review_models.py.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

import review_routing_parser as rrp
from review_routing_parser import is_native_provider_model, stricter_ceiling

STATUS_SELECTABLE = "selectable"
STATUS_RESTRICTED = "restricted"
STATUS_UNAVAILABLE = "unavailable"
STATUS_UNKNOWN = "unknown"

ZAI_WIRE_LEVELS: tuple[str, ...] = ("low", "high", "max")

_STATUS_STRICTNESS: dict[str, int] = {
    STATUS_SELECTABLE: 0, STATUS_UNKNOWN: 1, STATUS_UNAVAILABLE: 2, STATUS_RESTRICTED: 3,
}
_LVL_ALT = "minimal|low|medium|high|xhigh|max"
_EFFORT_SUFFIX_RX = re.compile(rf"^(?P<base>.+)-(?P<level>{_LVL_ALT})$")
_MODE_SUFFIX_RX = re.compile(r"^(?P<base>.+)-(?P<mode>ultra|persistent)$")
_EFFORT_ARG_RX = re.compile(r"--effort(?:\s+|=)(?:<([^>]+)>|\[([^\]]+)\])")
_CHOICES_PREFIX_RX = re.compile(r"^choices\s*:\s*(.+)$", re.I)
_STRICT_CHOICE_LIST_RX = re.compile(r"""^(['"]?[A-Za-z0-9_-]+['"]?)(?:\s*[,|]\s*(['"]?[A-Za-z0-9_-]+['"]?))*$""")
_NEUTRAL_LEAD_WORDS: frozenset[str] = frozenset({
    "set", "the", "a", "an", "effort", "level", "levels", "thinking", "reasoning", "for", "current",
    "session", "valid", "choices", "choice", "values", "value", "options", "option", "mode", "modes",
    "of", "in", "on", "to", "default", "defaults",
})
_STRICT_ONLY_POSITIVE_RX = re.compile(
    rf"^only\s+(?P<lvls>(?:{_LVL_ALT})(?:(?:\s*,\s*|\s+and\s+|\s*,\s*and\s+)(?:{_LVL_ALT}))*)"
    r"\s+(?:is|are)\s+(?:supported|allowed|valid|available|enabled)\s*$", re.I,
)
_COMPLEMENT_WORD_RX = re.compile(
    r"\b(?:only|all|every|everything|other|others|except|besides|apart|unless|instead|replace|replaced|use|prefer|switch)\b", re.I,
)
_DEFAULT_CLAUSE_RX = re.compile(
    rf"(?:\(\s*defaults?(?:\s*(?:[:=]|is|to))?\s*['\"]?(?:{_LVL_ALT})['\"]?\s*\)"
    rf"|\[\s*defaults?(?:\s*(?:[:=]|is|to))?\s*['\"]?(?:{_LVL_ALT})['\"]?\s*\]"
    rf"|\bdefaults?(?:\s*(?:[:=]|is|to)|\s+level(?:\s*(?:[:=]|is))?)\s*['\"]?(?:{_LVL_ALT})['\"]?)", re.I,
)
_TRAILING_MODIFIERS_RX = re.compile(r"^(?:\s*(?:\([^()]*\)|\[[^\[\]]*\]))*\s*$")
_KNOWN_EFFORT_WORDS: frozenset[str] = frozenset(rrp.CANONICAL_THINKING_LEVELS) | frozenset(rrp.NON_THINKING_MODES) | {"none", "auto"}


def ordered_levels(levels: Any) -> tuple[str, ...]:
    lvl_set = {str(x).lower() for x in levels if x}
    return tuple(x for x in rrp.CANONICAL_THINKING_LEVELS if x in lvl_set)


def intersect_levels(wire: tuple[str, ...], policy: tuple[str, ...]) -> tuple[str, ...]:
    w_set, p_set = set(wire), set(policy)
    return tuple(x for x in rrp.CANONICAL_THINKING_LEVELS if x in w_set and x in p_set)


def apply_ceiling(levels: tuple[str, ...], ceiling: str | None) -> tuple[str, ...]:
    if ceiling is None:
        return levels
    low = ceiling.strip().lower()
    if low not in rrp.CANONICAL_THINKING_LEVELS:
        return ()
    cap = rrp.CANONICAL_THINKING_LEVELS.index(low)
    return tuple(x for x in levels if rrp.CANONICAL_THINKING_LEVELS.index(x) <= cap)


def apply_policy_constraints(
    levels: Iterable[str],
    dest_provider: str,
    prov: rrp.ProviderPolicy | None,
    policy: rrp.RoutingPolicy | None,
    canonical: str,
    aliases: Iterable[str],
) -> tuple[str, ...]:
    """Apply provider and price ceilings/fixed-effort constraints fail-closed."""
    cur = ordered_levels(levels)
    alias_list = list(aliases)
    if prov is not None:
        names = {canonical, *alias_list}
        ceiling: str | None = None
        for k, val in prov.native_effort_ceiling.items():
            if k not in prov.models and k != "apex_model" and k in names:
                ceiling = stricter_ceiling(ceiling, val)
        cur = apply_ceiling(cur, ceiling)
    if policy is not None:
        keys = [canonical, *(a for a in alias_list if is_native_provider_model(dest_provider, a))]
        p_ceiling: str | None = None
        for k in keys:
            p_ceiling = stricter_ceiling(p_ceiling, policy.price_effort_ceiling.get(k))
        cur = apply_ceiling(cur, p_ceiling)
        for k in keys:
            if (p_allow := policy.price_allowed_levels.get(k)) is not None:
                cur = intersect_levels(cur, p_allow)
            for fx_val in policy.price_fixed_effort.get(k, ()):
                cur = intersect_levels(cur, (fx_val,))
    return cur


def split_model_suffix(
    model_id: str, alias_map: Mapping[str, str] | None = None
) -> tuple[str, str | None, str | None]:
    """Split trailing Antigravity effort or mode suffix -> (base, effort, mode)."""
    if (m_eff := _EFFORT_SUFFIX_RX.match(model_id)) is not None:
        base = m_eff.group("base")
        if "-" in base or (alias_map and base in alias_map):
            return base, m_eff.group("level"), None
    if (m_mode := _MODE_SUFFIX_RX.match(model_id)) is not None:
        base = m_mode.group("base")
        if "-" in base or (alias_map and base in alias_map):
            return base, None, m_mode.group("mode")
    return model_id, None, None


def resolve_google_id(
    raw_id: str, alias_map: Mapping[str, str]
) -> tuple[str, tuple[str, ...], str | None, str | None]:
    """Resolve a Google/Antigravity ID to fixed point -> (canonical, aliases, effort_suffix, mode_suffix)."""
    cur = raw_id
    visited: list[str] = []
    seen_order: list[str] = []
    effort_sfx: str | None = None
    mode_sfx: str | None = None
    while True:
        if cur in visited:
            cur = min(visited[visited.index(cur) :])
            break
        visited.append(cur)
        add_unique(seen_order, cur)
        step, chain = rrp.resolve_canonical_id(cur, alias_map)
        for item in chain:
            add_unique(seen_order, item)
        if step != cur:
            cur = step
            continue
        base, e_sfx, m_sfx = split_model_suffix(cur, alias_map)
        if base == cur:
            break
        if m_sfx is not None and mode_sfx is None:
            mode_sfx = m_sfx
        if e_sfx is not None and effort_sfx is None:
            effort_sfx = e_sfx
        cur = base
    names = tuple(item for item in seen_order if item != cur)
    return cur, names, effort_sfx, mode_sfx


def slice_agy_live(live: Any, canonical: str, raw_id: str, mode_sfx: str | None) -> Any:
    """Project a discovered agy model entry onto one raw alias's canonical bucket."""
    _, eff_sfx, raw_mod = split_model_suffix(raw_id)
    eff_mod = mode_sfx or raw_mod
    if eff_mod:
        w_lvls: tuple[str, ...] = ()
        m_sfx: tuple[str, ...] = (eff_mod,)
    elif eff_sfx:
        w_lvls = (eff_sfx,) if eff_sfx in live.wire_levels else ()
        m_sfx = ()
    else:
        owned_lvls: set[str] = set()
        owned_modes: set[str] = set()
        for alias in live.aliases:
            _, a_lvl, a_mod = split_model_suffix(alias)
            if a_lvl:
                owned_lvls.add(a_lvl)
            if a_mod:
                owned_modes.add(a_mod)
        w_lvls = tuple(x for x in live.wire_levels if x not in owned_lvls)
        m_sfx = tuple(x for x in live.excluded_modes if x not in owned_modes)
    return replace(live, base_model_id=canonical, aliases=(raw_id,), wire_levels=w_lvls, excluded_modes=m_sfx)


def matches_restriction(
    entry: Any, tokens: Iterable[str], alias_map: Mapping[str, str]
) -> bool:
    """Match restriction tokens against entry using provider-specific canonical identity."""
    prov = entry.destination_provider.lower()
    entry_names = {n.lower() for n in (entry.canonical_model_id, *entry.aliases)}
    low_map = {k.lower(): v.lower() for k, v in alias_map.items()}
    for raw_tok in tokens:
        s = raw_tok.strip().lower()
        if not s:
            continue
        cuts = [i for i in (s.find("/"), s.find(":")) if i > 0]
        if cuts:
            cut = min(cuts)
            if rrp.normalize_provider(s[:cut]) != prov:
                continue
            model_tok = s[cut + 1 :].strip()
        else:
            model_tok = s
        if not model_tok:
            continue
        if model_tok in entry_names:
            return True
        if prov == "google":
            canon, _, _, _ = resolve_google_id(model_tok, low_map)
        else:
            canon, _ = rrp.resolve_canonical_id(model_tok, low_map)
        if canon.lower() in entry_names:
            return True
    return False


def policy_levels_for_tier(prov: rrp.ProviderPolicy, tier: str) -> tuple[str, ...]:
    lvls: set[str] = {
        v.lower()
        for v in (prov.effort_map.get(tier) or {}).values()
        if v and v.lower() in rrp.CANONICAL_THINKING_LEVELS
    }
    lvls.update(
        v.lower()
        for v in prov.effort_ladder.get(tier, ())
        if v.lower() in rrp.CANONICAL_THINKING_LEVELS
    )
    return apply_ceiling(ordered_levels(lvls), prov.native_effort_ceiling.get(tier))


def tier_rank(prov: rrp.ProviderPolicy, tier: str) -> int:
    tiers = list(prov.models)
    return (tiers.index(tier) + 1) * 10 if tier in tiers else 0


def validate_default(
    native_default: str | None, eligible: tuple[str, ...], model_id: str
) -> tuple[str | None, tuple[str, ...]]:
    if native_default is None:
        return (eligible[0] if eligible else None), ()
    low = native_default.lower()
    if low in eligible:
        return low, ()
    if not eligible:
        return None, (f"contradictory default '{low}' for {model_id}: no eligible levels",)
    fb = eligible[-1] if low in rrp.NON_THINKING_MODES else eligible[0]
    msg = f"contradictory default '{low}' for {model_id} not in {list(eligible)}; adjusted to '{fb}'"
    return fb, (msg,)


def add_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def reverse_aliases_for(
    dest_provider: str, policy: rrp.RoutingPolicy | None
) -> dict[str, list[str]]:
    rev: dict[str, list[str]] = {}
    if not policy:
        return rev
    for alias_key in policy.alias_resolutions:
        if dest_provider == "google":
            canon, names, _, mode_sfx = resolve_google_id(alias_key, policy.alias_resolutions)
            if mode_sfx is None and is_native_provider_model(dest_provider, canon):
                for item in (alias_key, *names):
                    if item != canon:
                        add_unique(rev.setdefault(canon, []), item)
            continue
        canon, _ = rrp.resolve_canonical_id(alias_key, policy.alias_resolutions)
        if alias_key != canon and is_native_provider_model(dest_provider, canon):
            add_unique(rev.setdefault(canon, []), alias_key)
    return rev


def attach_aliases(
    target_list: list[str],
    canonical: str,
    raw_id: str,
    chain: tuple[str, ...],
    rev_map: dict[str, list[str]],
) -> None:
    for item in (raw_id, *chain, *rev_map.get(canonical, ())):
        if item != canonical:
            add_unique(target_list, item)


def make_entry(
    cls: type[Any],
    provider: str,
    model_id: str,
    display: str,
    client: str,
    boundary: str,
    levels: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]],
    default_lvl: str | None,
    state: tuple[str, bool, str, str | None],
    rank: int,
    *,
    aliases: tuple[str, ...] = (),
    excluded_modes: tuple[str, ...] = (),
    warnings: tuple[str, ...] = (),
) -> Any:
    eligible, wire, pol = levels
    status, verified, evidence, reason = state
    return cls(
        destination_provider=provider, canonical_model_id=model_id, display_name=display,
        client=client, aliases=aliases, eligible_levels=eligible, wire_levels=wire,
        policy_levels=pol, excluded_modes=excluded_modes, native_default=default_lvl,
        status=status, access_verified=verified, availability_evidence=evidence,
        exclusion_reason=reason, policy_rank=rank, is_policy_recommended=False,
        is_fixed_level=len(eligible) == 1, account_boundary=boundary, warnings=warnings,
    )


def merge_duplicate_keys(entries: list[Any]) -> list[Any]:
    """Merge duplicate (provider, canonical_model_id) entries strictly before restrictions."""
    merged: dict[tuple[str, str], Any] = {}
    for entry in entries:
        prev = merged.get(entry.key)
        if prev is None:
            merged[entry.key] = entry
            continue
        aliases = tuple(dict.fromkeys([*prev.aliases, *entry.aliases]))
        modes = tuple(dict.fromkeys([*prev.excluded_modes, *entry.excluded_modes]))
        warns = tuple(dict.fromkeys([*prev.warnings, *entry.warnings]))
        strict_prev = _STATUS_STRICTNESS.get(prev.status, 3)
        strict_cur = _STATUS_STRICTNESS.get(entry.status, 3)
        status, reason, evidence = (
            (entry.status, entry.exclusion_reason, entry.availability_evidence)
            if strict_cur > strict_prev
            else (prev.status, prev.exclusion_reason, prev.availability_evidence)
        )
        eligible = intersect_levels(prev.eligible_levels, entry.eligible_levels)
        if status == STATUS_SELECTABLE:
            def_lvl, def_warns = validate_default(prev.native_default, eligible, prev.canonical_model_id)
            warns = tuple(dict.fromkeys([*warns, *def_warns]))
        else:
            def_lvl = None
        merged[entry.key] = replace(
            prev, aliases=aliases, excluded_modes=modes, warnings=warns,
            status=status, exclusion_reason=reason, availability_evidence=evidence,
            eligible_levels=eligible, native_default=def_lvl, is_fixed_level=len(eligible) == 1,
            policy_rank=max(prev.policy_rank, entry.policy_rank),
            access_verified=prev.access_verified and entry.access_verified,
            display_name=prev.display_name if status == STATUS_SELECTABLE else prev.canonical_model_id,
        )
    return list(merged.values())


def claude_cli_blocker(claude: Any) -> tuple[str, bool, str, str | None] | None:
    if not claude.client_installed:
        return STATUS_UNAVAILABLE, False, "claude_cli_missing", claude.error or "claude CLI not installed"
    if not claude.ok:
        return STATUS_UNKNOWN, False, "claude_discovery_failed", claude.error or "claude CLI discovery failed"
    if not claude.wire_levels:
        return (
            STATUS_UNAVAILABLE, False, "claude_effort_unsupported",
            claude.error or "installed claude CLI does not advertise --effort levels",
        )
    return None


def _parse_strict_choice_tokens(body: str, *, min_count: int) -> set[str] | None:
    if not _STRICT_CHOICE_LIST_RX.fullmatch(body):
        return None
    tokens = [t.strip().strip("'\"").lower() for t in re.split(r"\s*[,|]\s*", body) if t.strip()]
    if len(tokens) < min_count or not all(t in _KNOWN_EFFORT_WORDS for t in tokens):
        return None
    return {t for t in tokens if t in rrp.CANONICAL_THINKING_LEVELS}


def _split_top_level_sentences(text: str) -> list[str] | None:
    sentences: list[str] = []
    start = 0
    stack: list[str] = []
    pairs = {"(": ")", "[": "]"}
    for idx, ch in enumerate(text):
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch in (")", "]"):
            if not stack or stack[-1] != ch:
                return None
            stack.pop()
        elif ch in (".", ";") and not stack:
            sentences.append(text[start:idx])
            start = idx + 1
    if stack:
        return None
    sentences.append(text[start:])
    return sentences


def _top_level_parens(text: str) -> list[tuple[int, int]] | None:
    spans: list[tuple[int, int]] = []
    depth, open_idx = 0, -1
    for idx, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                open_idx = idx
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return None
            if depth == 0:
                spans.append((open_idx, idx + 1))
    return spans if depth == 0 else None


def _extract_modifier_clauses(text: str) -> list[str]:
    clauses: list[str] = []
    sentences = _split_top_level_sentences(text)
    if sentences is None:
        return ["__unbalanced__"]
    for sent in sentences:
        s = sent.strip()
        if not s:
            continue
        if _TRAILING_MODIFIERS_RX.fullmatch(s):
            for part in re.findall(r"\([^()]*\)|\[[^\[\]]*\]", s):
                clauses.extend(seg.strip() for seg in re.split(r"[.;]", part[1:-1]) if seg.strip())
            continue
        clauses.append(s)
    return clauses


def _is_neutral_lead(lead: str) -> bool:
    cleaned = _DEFAULT_CLAUSE_RX.sub(" ", lead).strip()
    if not cleaned:
        return True
    if not re.fullmatch(r"[A-Za-z0-9 _:-]+", cleaned):
        return False
    toks = re.findall(r"[A-Za-z0-9_-]+", cleaned.lower())
    return all(t in _NEUTRAL_LEAD_WORDS for t in toks)


def _apply_trailing_modifiers(
    levels: set[str], tail: str, *, allow_neutral_lead: bool = False
) -> set[str] | None:
    kept = set(levels)
    for idx, clause in enumerate(_extract_modifier_clauses(tail)):
        if clause == "__unbalanced__":
            return None
        cleaned = _DEFAULT_CLAUSE_RX.sub(" ", clause).strip()
        if not any(ch.isalnum() for ch in cleaned):
            continue
        if allow_neutral_lead and idx == 0 and _is_neutral_lead(cleaned):
            continue
        if (only_m := _STRICT_ONLY_POSITIVE_RX.fullmatch(cleaned)) is not None:
            only_lvls = {
                t for t in re.findall(r"[a-z]+", only_m.group("lvls").lower())
                if t in rrp.CANONICAL_THINKING_LEVELS
            }
            kept &= only_lvls
            continue
        toks = re.findall(r"[A-Za-z0-9_-]+", cleaned.lower())
        known = {t for t in toks if t in _KNOWN_EFFORT_WORDS}
        canon = {t for t in toks if t in rrp.CANONICAL_THINKING_LEVELS}
        if known:
            if not canon or _COMPLEMENT_WORD_RX.search(cleaned):
                return None
            kept -= canon
            continue
        return None
    return kept


def _extract_sentence_choices(sent: str) -> set[str] | None:
    for p_start, p_end in _top_level_parens(sent) or ():
        if not _is_neutral_lead(sent[:p_start]):
            continue
        after = sent[p_end:]
        if not _TRAILING_MODIFIERS_RX.fullmatch(after):
            continue
        inner = sent[p_start + 1 : p_end - 1].strip()
        pref_m = _CHOICES_PREFIX_RX.match(inner)
        lvls = (
            _parse_strict_choice_tokens(pref_m.group(1).strip(), min_count=1)
            if pref_m else _parse_strict_choice_tokens(inner, min_count=2)
        )
        if lvls is not None and (kept := _apply_trailing_modifiers(lvls, after)) is not None:
            return kept
    return None


def parse_claude_effort_levels(block: str | None) -> tuple[str, ...]:
    """Parse strictly positive effort choices from a bounded `--effort` help block."""
    if not block or (arg_m := _EFFORT_ARG_RX.search(block)) is None:
        return ()
    desc = block[arg_m.end() :]
    sentences = _split_top_level_sentences(desc)
    if sentences is None:
        return ()
    arg_body = (arg_m.group(1) or arg_m.group(2) or "").strip()
    if "|" in arg_body and (arg_lvls := _parse_strict_choice_tokens(arg_body, min_count=2)) is not None:
        kept = _apply_trailing_modifiers(arg_lvls, desc, allow_neutral_lead=True)
        return ordered_levels(kept) if kept is not None else ()
    for s_idx, sent in enumerate(sentences):
        if (kept := _extract_sentence_choices(sent)) is not None:
            modifiers = ".".join((*sentences[:s_idx], *sentences[s_idx + 1 :]))
            kept_final = _apply_trailing_modifiers(kept, modifiers)
            return ordered_levels(kept_final) if kept_final is not None else ()
    return ()
