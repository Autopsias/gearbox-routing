"""Per-model thinking levels for /repo-review: elected modes, max out and reply parsing."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Sequence

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_routing_parser as rrp  # noqa: E402

if TYPE_CHECKING:
    from review_models import ModelEntry

MAX_OUT_REPLIES = frozenset({"m", "max out", "maxout"})


def elected_modes(entry: ModelEntry) -> tuple[str, ...]:
    """Modes the operator may pick for this one model because its installed client lists them."""
    # shortcut: codex only (persistent probed on codex-cli 0.179.0), extend when another client's mode is probed
    if entry.client != "codex" or entry.is_fixed_level or len(entry.eligible_levels) <= 1:
        return ()
    return tuple(m for m in rrp.OPERATOR_ELECTED_MODES if m in entry.excluded_modes)


def model_levels(entry: ModelEntry) -> tuple[str, ...]:
    """Every level one model may run at when the operator picks a level per model."""
    return (*entry.eligible_levels, *elected_modes(entry))


def apply_per_model_levels(
    chosen: Sequence[ModelEntry], pairs: tuple[tuple[str, str], ...]
) -> tuple[dict[str, str | None], list[str]]:
    wanted = dict(pairs)
    effective: dict[str, str | None] = {}
    errors: list[str] = []
    for m in chosen:
        key = f"{m.destination_provider}:{m.canonical_model_id}"
        lvl = (wanted.get(key) or "").strip().lower()
        allowed = model_levels(m)
        effective[key] = lvl if lvl in allowed else None
        if lvl not in allowed:
            errors.append(
                f"thinking level '{lvl}' is not eligible for {m.destination_provider}/"
                f"{m.canonical_model_id} (eligible: {list(allowed)})"
            )
    return effective, errors


def per_model_lines(chosen: Sequence[ModelEntry], header: str) -> list[str]:
    lines = [header]
    for idx, m in enumerate(chosen, start=1):
        lines.append(f"      {idx}. {m.canonical_model_id}: {', '.join(model_levels(m)) or 'none'}")
    if all(model_levels(m) for m in chosen):
        tops = ", ".join(f"{m.canonical_model_id} {model_levels(m)[-1]}" for m in chosen)
        lines.append(f"   M. Max out (reply 'm') — each model at its top level: {tops}")
    return lines


def shared_question_lines(chosen: Sequence[ModelEntry]) -> list[str]:
    """Per-model lines to add under the shared-level question, or nothing for one plain model."""
    if len(chosen) <= 1 and not any(elected_modes(m) for m in chosen):
        return []
    return per_model_lines(
        chosen, "   Or one level per model, in this order, comma-separated (e.g. 'high, medium'):"
    )


def format_per_model_question(chosen: Sequence[ModelEntry]) -> str:
    lines = ["2  Which thinking level should each reviewer use?"]
    lines.extend(per_model_lines(chosen, "   One level per model, in this order, comma-separated:"))
    lines.append("Reply with one level per model, 'back', or 'cancel':")
    return "\n".join(lines)


def parse_level_reply(
    reply: str, chosen: Sequence[ModelEntry], common: Sequence[str], preview: Callable[[str], str]
) -> tuple[str | None, tuple[str, ...] | None, str | None]:
    """Return (shared level, per-model levels, problem); problem is None when the reply is valid."""
    low = reply.lower()
    tokens = [t.strip() for t in low.split(",")]
    if low in MAX_OUT_REPLIES and all(model_levels(m) for m in chosen):
        tokens = [model_levels(m)[-1] for m in chosen]
    if len(tokens) == len(chosen) and (len(tokens) > 1 or tokens[0] in elected_modes(chosen[0])):
        bad = [
            f"{m.canonical_model_id}: '{preview(t)}' (choose: {', '.join(model_levels(m))})"
            for m, t in zip(chosen, tokens) if t not in model_levels(m)
        ]
        if bad:
            return None, None, "Invalid per-model level: " + "; ".join(bad) + "."
        if len(set(tokens)) == 1 and tokens[0] in common:
            return tokens[0], None, None
        return None, tuple(tokens), None
    if len(tokens) > 1 or not common:
        return None, None, (
            f"Give one level per model ({len(chosen)}, in the order shown), "
            "comma-separated, or 'back' or 'cancel'."
        )
    if low in rrp.NON_THINKING_MODES:
        return None, None, (
            f"'{low}' is a delegation/persistent mode, not a thinking level. "
            f"Choose one of: {', '.join(common)}."
        )
    return None, None, (
        f"Invalid thinking level: '{preview(reply)}'. "
        f"Choose 1..{len(common)} or one of: {', '.join(common)}."
    )
