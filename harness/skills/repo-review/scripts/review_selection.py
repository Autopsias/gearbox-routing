#!/usr/bin/env python3
"""review_selection.py — interactive reviewer & thinking-level picker for /repo-review.

Stdlib-only. Uses ModelCatalog from review_models.py with zero provider calls.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import review_levels as rl  # noqa: E402
import review_models as rm  # noqa: E402
import review_selection_format as rsf  # noqa: E402

STABLE_PROVIDER_ORDER = rsf.STABLE_PROVIDER_ORDER
detect_host_provider = rsf.detect_host_provider
ordered_providers = rsf.ordered_providers
all_providers_ordered = rsf.all_providers_ordered
ordered_selectable_models = rsf.ordered_selectable_models
common_thinking_levels = rsf.common_thinking_levels
find_compatible_alternatives = rsf.find_compatible_alternatives
collect_missing_capabilities = rsf.collect_missing_capabilities
parse_custom_selection = rsf.parse_custom_selection

Responder = Callable[[str], str]


@dataclass(frozen=True)
class FrozenReviewer:
    position: int
    destination_provider: str
    canonical_model_id: str
    display_name: str
    client: str
    account_boundary: str
    thinking_level: str | None
    preserves_host_settings: bool
    is_fixed_level: bool
    is_policy_recommended: bool
    access_verified: bool
    substituted_from: str | None = None
    substitution_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SelectionOutcome:
    status: str  # "confirmed" | "cancelled"
    mode: str  # "current_session" | "individual" | "all_providers"
    interactive: bool
    reviewers: tuple[FrozenReviewer, ...]
    shared_thinking_level: str | None
    preserves_host_settings: bool
    fresh_session_required: bool
    fresh_session_reason: str | None
    usage_implications: tuple[str, ...]
    missing_capabilities: tuple[str, ...]
    warnings: tuple[str, ...]
    transcript: tuple[str, ...]
    dispatched: bool = False

    @property
    def confirmed(self) -> bool:
        return self.status == "confirmed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "confirmed": self.confirmed,
            "mode": self.mode,
            "interactive": self.interactive,
            "dispatched": self.dispatched,
            "reviewers": [r.to_dict() for r in self.reviewers],
            "shared_thinking_level": self.shared_thinking_level,
            "preserves_host_settings": self.preserves_host_settings,
            "fresh_session_required": self.fresh_session_required,
            "fresh_session_reason": self.fresh_session_reason,
            "usage_implications": list(self.usage_implications),
            "missing_capabilities": list(self.missing_capabilities),
            "warnings": list(self.warnings),
            "transcript": list(self.transcript),
        }


class ScriptedResponder:
    """Deterministic responder for testing interactive transcripts."""

    def __init__(self, replies: Sequence[str]) -> None:
        self._replies = list(replies)
        self._index = 0
        self.exchanges: list[tuple[str, str]] = []

    def __call__(self, prompt: str) -> str:
        if self._index >= len(self._replies):
            raise EOFError("scripted responder exhausted before flow completed")
        reply = self._replies[self._index]
        self._index += 1
        self.exchanges.append((prompt, reply))
        return reply

    @property
    def remaining(self) -> int:
        return len(self._replies) - self._index


def _stderr_responder(prompt: str) -> str:
    """Write interactive prompts to stderr so stdout stays clean for JSON/text output."""
    sys.stderr.write(f"{prompt}\n")
    sys.stderr.flush()
    if sys.stdin is None:
        raise EOFError("stdin closed before selection completed")
    try:
        line = sys.stdin.readline()
    except ValueError as exc:
        raise EOFError("stdin closed before selection completed") from exc
    if line == "":
        raise EOFError("stdin closed before selection completed")
    return line.rstrip("\r\n")


class _SessionIO:
    """Tracks transcript and delivers buffered diagnostics before the next prompt."""

    def __init__(self, responder: Responder) -> None:
        self._responder = responder
        self.transcript: list[str] = []
        self._pending: list[str] = []

    def notice(self, message: str) -> None:
        self.transcript.append(message)
        self._pending.append(message)

    def record(self, message: str) -> None:
        self.transcript.append(message)

    def ask(self, prompt: str) -> str:
        self.transcript.append(prompt)
        if self._pending:
            delivered = "\n\n".join([*self._pending, prompt])
            self._pending.clear()
        else:
            delivered = prompt
        reply = self._responder(delivered)
        self.transcript.append(f"> {reply}")
        return reply.strip()


def _ask_custom_models(
    catalog: rm.ModelCatalog,
    selectable: Sequence[rm.ModelEntry],
    io: _SessionIO,
) -> tuple[str, list[rm.ModelEntry]]:
    if not selectable:
        io.notice(
            "No selectable external models are available. Returning to model selection."
        )
        return "back", []
    while True:
        reply = io.ask(rsf.format_custom_prompt(selectable))
        low = reply.lower()
        if low in {"back", "b"}:
            return "back", []
        if low in {"cancel", "q", "quit"}:
            return "cancel", []
        chosen, errors = parse_custom_selection(reply, catalog, selectable)
        if errors:
            io.notice(
                "Invalid model selection: " + "; ".join(errors) + ". Try again."
            )
            continue
        return "ok", chosen


def _ask_model_choice(
    catalog: rm.ModelCatalog,
    host_provider: str | None,
    io: _SessionIO,
) -> tuple[str, str, list[rm.ModelEntry], dict[str, rm.ProviderRecommendation]]:
    all_items = all_providers_ordered(catalog, host_provider)
    selectable = ordered_selectable_models(catalog, host_provider)
    while True:
        prompt = rsf.format_model_question(catalog, host_provider, all_items)
        reply = io.ask(prompt)
        low = reply.lower()
        if low in {"cancel", "q", "quit"}:
            return "cancel", "current_session", [], {}
        if low in {"1", "current", "current model", "current_session"}:
            return "ok", "current_session", [catalog.current_session], {}
        if low in {"2", "choose", "choose models", "custom"}:
            status, chosen = _ask_custom_models(catalog, selectable, io)
            if status == "cancel":
                return "cancel", "individual", [], {}
            if status == "ok":
                return "ok", "individual", chosen, {}
            continue
        if low in {"3", "all", "all providers"}:
            if not all_items:
                io.notice(
                    "All providers has 0 eligible external models. Choose 1 or cancel."
                )
                continue
            chosen = [e for e, _ in all_items]
            subs = {r.destination_provider: r for _, r in all_items}
            return "ok", "all_providers", chosen, subs
        io.notice(
            f"Invalid choice: '{rsf.preview_token(reply)}'. Enter 1, 2, 3, or cancel."
        )


def _ask_preserve_host_settings(
    chosen: Sequence[rm.ModelEntry],
    fresh_session_levels: Sequence[str],
    io: _SessionIO,
) -> tuple[str, str | None, bool]:
    prompt = rsf.format_thinking_question(chosen, (), fresh_session_levels)
    while True:
        reply = io.ask(prompt)
        low = reply.lower()
        if low in {"back", "b"}:
            return "back", None, False
        if low in {"cancel", "q", "quit"}:
            return "cancel", None, False
        if low in {"1", "keep", "current", "preserve", "keep current session settings"}:
            return "ok", None, True
        io.notice(
            f"Invalid choice: '{rsf.preview_token(reply)}'. "
            "Enter 1 (keep), 'back', or 'cancel'."
        )


def _ask_thinking_level(
    catalog: rm.ModelCatalog,
    chosen: Sequence[rm.ModelEntry],
    host_provider: str | None,
    fresh_session_levels: Sequence[str],
    io: _SessionIO,
) -> tuple[str, str | None, bool, tuple[str, ...] | None]:
    """Return (status, shared level, preserves host, per-model levels in chosen order)."""
    common = common_thinking_levels(chosen)
    if not common:
        is_uncontrolled_current = (
            len(chosen) == 1
            and chosen[0].destination_provider == "current_session"
            and not chosen[0].eligible_levels
        )
        if is_uncontrolled_current:
            return (*_ask_preserve_host_settings(chosen, fresh_session_levels, io), None)
        alts = find_compatible_alternatives(catalog, chosen, host_provider)
        io.notice(rsf.format_incompatibility(chosen, alts))
        prompt = rl.format_per_model_question(chosen)
    else:
        prompt = rsf.format_thinking_question(chosen, common, fresh_session_levels)
    while True:
        reply = io.ask(prompt)
        low = reply.lower()
        if low in {"back", "b"}:
            if not common:
                io.notice("Returning to model selection without dropping models or changing effort.")
            return "back", None, False, None
        if low in {"cancel", "q", "quit"}:
            return "cancel", None, False, None
        idx = rsf.parse_menu_index(low, len(common))
        if idx is not None:
            return "ok", common[idx - 1], False, None
        if low in common:
            return "ok", low, False, None
        shared, levels, problem = rl.parse_level_reply(reply, chosen, common, rsf.preview_token)
        if problem is None:
            return "ok", shared, False, levels
        io.notice(problem)


def _ask_confirmation(prompt: str, io: _SessionIO) -> str:
    while True:
        reply = io.ask(prompt)
        low = reply.lower()
        if low in {"1", "start", "start review", "y", "yes", "confirm"}:
            return "start"
        if low in {"2", "edit", "change", "change choices", "back"}:
            return "edit"
        if low in {"3", "cancel", "n", "no", "q", "quit"}:
            return "cancel"
        io.notice(
            f"Invalid choice: '{rsf.preview_token(reply)}'. Enter 1 (Start review), "
            "2 (Change choices), or 3 (Cancel)."
        )


def _freeze_reviewers(
    chosen: Sequence[rm.ModelEntry],
    shared_level: str | None,
    preserves_host: bool,
    subs: dict[str, rm.ProviderRecommendation],
    levels: Sequence[str] | None = None,
) -> tuple[FrozenReviewer, ...]:
    out: list[FrozenReviewer] = []
    for idx, m in enumerate(chosen, start=1):
        rec = subs.get(m.destination_provider)
        level = levels[idx - 1] if levels else shared_level
        out.append(
            FrozenReviewer(
                position=idx,
                destination_provider=m.destination_provider,
                canonical_model_id=m.canonical_model_id,
                display_name=m.display_name,
                client=m.client,
                account_boundary=m.account_boundary,
                thinking_level=None if preserves_host else level,
                preserves_host_settings=preserves_host,
                is_fixed_level=m.is_fixed_level,
                is_policy_recommended=m.is_policy_recommended,
                access_verified=m.access_verified,
                substituted_from=rec.substituted_from if rec else None,
                substitution_reason=rec.substitution_reason if rec else None,
            )
        )
    return tuple(out)


def _cancelled_outcome(
    mode: str,
    transcript: Sequence[str],
    missing: Sequence[str],
    warnings: Sequence[str] = (),
) -> SelectionOutcome:
    return SelectionOutcome(
        status="cancelled", mode=mode, interactive=True, reviewers=(),
        shared_thinking_level=None, preserves_host_settings=False,
        fresh_session_required=False, fresh_session_reason=None,
        usage_implications=(), missing_capabilities=tuple(missing),
        warnings=tuple(warnings), transcript=tuple(transcript), dispatched=False,
    )


def _unattended_outcome(
    catalog: rm.ModelCatalog, host_provider: str | None
) -> SelectionOutcome:
    chosen = [catalog.current_session]
    usage = ("1 review in the current session (non-interactive default; no external providers).",)
    missing = collect_missing_capabilities(catalog, chosen, host_provider)
    disclosure = (
        "Non-interactive mode: keeping the default current-only review "
        f"({catalog.current_session.display_name}; host settings preserved)."
    )
    return SelectionOutcome(
        status="confirmed", mode="current_session", interactive=False,
        reviewers=_freeze_reviewers(chosen, None, True, {}),
        shared_thinking_level=None, preserves_host_settings=True,
        fresh_session_required=False, fresh_session_reason=None,
        usage_implications=usage, missing_capabilities=missing,
        warnings=(disclosure,), transcript=(disclosure,), dispatched=False,
    )


def _run_one_round(
    catalog: rm.ModelCatalog,
    effective_host: str | None,
    fresh_session_levels: Sequence[str],
    io: _SessionIO,
) -> SelectionOutcome | None:
    m_status, mode, chosen, subs = _ask_model_choice(catalog, effective_host, io)
    if m_status == "cancel":
        io.record("Review cancelled.")
        return _cancelled_outcome(mode, io.transcript, collect_missing_capabilities(catalog, (), effective_host))

    t_status, shared_level, preserves_host, levels = _ask_thinking_level(
        catalog, chosen, effective_host, fresh_session_levels, io
    )
    if t_status == "cancel":
        io.record("Review cancelled.")
        return _cancelled_outcome(mode, io.transcript, collect_missing_capabilities(catalog, chosen, effective_host))
    if t_status == "back":
        return None

    req = rm.SelectionRequest(
        mode="current_session" if mode == "current_session" else "individual",
        selected_keys=() if mode == "current_session" else tuple(m.key for m in chosen),
        shared_thinking_level=None if preserves_host else shared_level,
        per_model_levels=tuple(
            (f"{m.destination_provider}:{m.canonical_model_id}", lvl)
            for m, lvl in zip(chosen, levels or ())
        ),
    )
    resolved = rm.resolve_selection(catalog, req)
    if not resolved.ok:
        io.notice("Selection validation failed: " + "; ".join(resolved.errors))
        return None

    host_level = shared_level if levels is None else next(
        (lvl for m, lvl in zip(chosen, levels) if m.destination_provider == "current_session"), None
    )
    fresh_req, fresh_reason = rsf.fresh_session_info(chosen, host_level, fresh_session_levels)
    usage = rsf.build_usage_implications(chosen, subs)
    missing = collect_missing_capabilities(catalog, chosen, effective_host)
    confirm_prompt = rsf.format_confirmation(
        chosen, shared_level, preserves_host, usage, missing, fresh_reason, levels
    )
    action = _ask_confirmation(confirm_prompt, io)
    if action == "start":
        io.record("Selection frozen. Ready to start review (no reviewers dispatched yet).")
        return SelectionOutcome(
            status="confirmed", mode=mode, interactive=True,
            reviewers=_freeze_reviewers(chosen, shared_level, preserves_host, subs, levels),
            shared_thinking_level=None if preserves_host else shared_level,
            preserves_host_settings=preserves_host, fresh_session_required=fresh_req,
            fresh_session_reason=fresh_reason, usage_implications=usage,
            missing_capabilities=missing, warnings=resolved.warnings,
            transcript=tuple(io.transcript), dispatched=False,
        )
    if action == "edit":
        io.notice("Returning to model selection to change choices.")
        return None
    io.record("Review cancelled.")
    return _cancelled_outcome(mode, io.transcript, missing)


def run_selection_flow(
    catalog: rm.ModelCatalog,
    *,
    interactive: bool = True,
    responder: Responder | None = None,
    host_provider: str | None = None,
    fresh_session_levels: Sequence[str] = (),
) -> SelectionOutcome:
    """Run the mandatory opening Q&A (or unattended default) and return a frozen plan."""
    effective_host = host_provider if host_provider is not None else detect_host_provider(catalog)
    if not interactive:
        return _unattended_outcome(catalog, effective_host)

    io = _SessionIO(responder if responder is not None else _stderr_responder)
    try:
        while True:
            outcome = _run_one_round(catalog, effective_host, fresh_session_levels, io)
            if outcome is not None:
                return outcome
    except EOFError:
        msg = "Input closed before selection completed. Review cancelled."
        io.record(msg)
        missing = collect_missing_capabilities(catalog, (), effective_host)
        return _cancelled_outcome("current_session", io.transcript, missing, warnings=(msg,))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Interactive reviewer and thinking picker for /repo-review."
    )
    parser.add_argument("--routing", default=None, help="Path to model-routing.yaml")
    parser.add_argument("--host-provider", default=None, help="Host provider name (ordered first)")
    parser.add_argument("--unattended", action="store_true", help="Non-interactive current-only default")
    parser.add_argument("--format", choices=("json", "text"), default="text")
    args = parser.parse_args(argv)
    catalog = rm.build_catalog(routing_path=args.routing, unattended=args.unattended)
    try:
        outcome = run_selection_flow(
            catalog, interactive=not args.unattended, host_provider=args.host_provider
        )
    except KeyboardInterrupt:
        msg = "Selection interrupted before completion. Review cancelled."
        eff_host = args.host_provider or detect_host_provider(catalog)
        missing = collect_missing_capabilities(catalog, (), eff_host)
        outcome = _cancelled_outcome("current_session", (msg,), missing, warnings=(msg,))
    print(json.dumps(outcome.to_dict(), indent=2) if args.format == "json" else "\n".join(outcome.transcript))
    return 0 if outcome.confirmed else 1


if __name__ == "__main__":
    raise SystemExit(main())
