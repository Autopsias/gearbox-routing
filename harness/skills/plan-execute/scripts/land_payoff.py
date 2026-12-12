#!/usr/bin/env python3
"""LND-06 pay-off data check: join land-attempt telemetry from ``run.ndjson``.

For one land attempt, extracts and validates four required fields:
  1. ``terminal_cause`` — why the attempt stopped (e.g. ``landed``, ``land-awaits-review``,
     or the ``plan_land_parked`` kind / ``plan_land_complete`` park_reason/outcome).
  2. ``load_at_stop`` — 1-minute load average recorded at the terminal event.
  3. ``review_carry_switch_mode`` — ``land_phase2.PHASE2_MODE`` (``off`` | ``shadow`` | ``on``).
  4. ``gate_decisions`` — mapping of ``{gate_id: "executed" | "carried" | "reused" | "cached"}``.

Fails with ``ValueError`` (CLI exit 1) if any of the four fields is missing or empty.
"""

from __future__ import annotations

import sys
from pathlib import Path

import safe_json as sj

_PAIRABLE_TERMINALS = frozenset((
    "plan_landed",
    "plan_land_parked",
    "plan_land_awaits_review",
))
TERMINAL_EVENTS = _PAIRABLE_TERMINALS | frozenset(("plan_land_complete",))


def _load_events(ndjson_path: Path) -> list[dict]:
    if not ndjson_path.is_file():
        raise ValueError(f"run.ndjson not found: {ndjson_path}")
    events, _ = sj.load_rows(ndjson_path.read_text())
    return events


def _terminal_info(events: list[dict]) -> tuple[str | None, float | None, int | None]:
    for idx in range(len(events) - 1, -1, -1):
        ev = events[idx]
        name = ev.get("event")
        if name not in TERMINAL_EVENTS:
            continue
        load = ev.get("load1")
        if name == "plan_landed":
            return "landed", load, idx
        if name == "plan_land_awaits_review":
            return "land-awaits-review", load, idx
        if name == "plan_land_parked":
            return ev.get("kind"), load, idx
        if name == "plan_land_complete":
            cause = ev.get("park_reason") or ev.get("outcome")
            return cause, load, idx
    return None, None, None


def _switch_and_gates(window: list[dict]) -> tuple[str | None, dict[str, str] | None]:
    switch_mode: str | None = None
    gate_decisions: dict[str, str] | None = None
    for ev in reversed(window):
        name = ev.get("event")
        if switch_mode is None:
            mode = ev.get("switch_mode") if name in ("land_carry", "plan_land_regate") else (
                ev.get("mode") if name == "land_phase2" else None
            )
            if mode:
                switch_mode = str(mode)
        if gate_decisions is None and name == "plan_land_regate":
            raw = ev.get("gate_decisions")
            if isinstance(raw, dict) and raw:
                gate_decisions = {str(k): str(v) for k, v in raw.items()}
        if switch_mode is not None and gate_decisions is not None:
            break
    return switch_mode, gate_decisions


def _attempt_window(events: list[dict], term_idx: int | None) -> list[dict]:
    """Slice ``events`` to the single land attempt ending at ``term_idx``."""
    if term_idx is None:
        return events
    is_complete = events[term_idx].get("event") == "plan_land_complete"
    skipped_pair = False
    start = 0
    for idx in range(term_idx - 1, -1, -1):
        name = events[idx].get("event")
        if name == "plan_land_start":
            start = idx
            break
        if name in TERMINAL_EVENTS:
            if is_complete and not skipped_pair and name in _PAIRABLE_TERMINALS:
                skipped_pair = True
                continue
            start = idx + 1
            break
    return events[start : term_idx + 1]


def extract_land_payoff(ndjson_path: Path | str) -> dict:
    """Join one land attempt's payoff fields from ``run.ndjson``. Raises ``ValueError`` if any is missing."""
    events = _load_events(Path(ndjson_path))
    cause, load, term_idx = _terminal_info(events)
    window = _attempt_window(events, term_idx)
    switch_mode, gate_decisions = _switch_and_gates(window)

    fields = {
        "terminal_cause": cause,
        "load_at_stop": load,
        "review_carry_switch_mode": switch_mode,
        "gate_decisions": gate_decisions,
    }
    missing = [k for k, v in fields.items() if v is None or v == "" or v == {}]
    if missing:
        raise ValueError(f"missing required land payoff field(s): {', '.join(missing)}")
    return fields


def format_payoff(data: dict) -> str:
    lines = [
        f"terminal_cause: {data['terminal_cause']}",
        f"load_at_stop: {data['load_at_stop']}",
        f"review_carry_switch_mode: {data['review_carry_switch_mode']}",
        "gate_decisions:",
    ]
    for gid, dec in sorted(data["gate_decisions"].items()):
        lines.append(f"  - {gid}: {dec}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(f"usage: {Path(__file__).name} <path/to/run.ndjson>", file=sys.stderr)
        return 2
    try:
        data = extract_land_payoff(Path(args[0]))
    except ValueError as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    print(format_payoff(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
