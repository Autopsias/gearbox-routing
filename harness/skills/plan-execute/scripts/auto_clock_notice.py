"""One-time notices of the `--auto` active clocks. A notice never halts and never charges budget."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import auto_policy as ap
import run_state_io as rsi


def _notice(plan_dir: str | Path, session_id: str, event: str, elapsed_s: float, limit_s: float, reason: str) -> bool:
    """Record `event` once per `session_id` and threshold; True only that first time."""
    if elapsed_s < limit_s or not ap.mark_session_clock_notice(plan_dir, session_id, limit_s):
        return False
    ap.record_auto_decision(plan_dir, session_id, event, "continue", ["continue"], ap.SafetyDecision(True, None, reason), reason)
    rsi.log_event(plan_dir, event, session_ids=[session_id], elapsed_s=round(elapsed_s), threshold_s=round(limit_s))
    return True


def _plan_reason(elapsed_s: float, cfg: ap.CircuitBreakerConfig) -> str:
    return (f"plan active wall-clock passed its warning limit ({elapsed_s:.0f}s; warning limit {cfg.plan_wall_min * 60:.0f}s, "
            f"stop limit {cfg.plan_stop_s:.0f}s); continuing")


def note_plan_clock(plan_dir: str | Path, elapsed_s: float, cfg: ap.CircuitBreakerConfig) -> None:
    _notice(plan_dir, "plan", "plan_clock_notice", elapsed_s, cfg.plan_wall_min * 60.0, _plan_reason(elapsed_s, cfg))


def note_session_clock(plan_dir: str | Path, session_id: str, elapsed: dict[str, Any], cfg: ap.CircuitBreakerConfig) -> bool:
    """Record the plan notice if due, then one `session_clock_notice` per threshold crossing."""
    note_plan_clock(plan_dir, float(elapsed.get("plan_active_elapsed_s", 0.0)), cfg)
    s_wall, limit_s = float(elapsed.get("session_active_elapsed_s", 0.0)), cfg.session_wall_min * 60.0
    reason = f"session active wall-clock passed its notice threshold ({s_wall:.0f}s/{limit_s:.0f}s); continuing"
    return _notice(plan_dir, session_id, "session_clock_notice", s_wall, limit_s, reason)


def tell_plan_clock(plan_dir: str | Path, cfg: ap.CircuitBreakerConfig) -> dict[str, str]:
    """`{"plan_clock_notice": text}` for the first `plan` call past the warning limit, else `{}`."""
    elapsed_s = ap.clock_elapsed(plan_dir)["plan_active_elapsed_s"]
    note_plan_clock(plan_dir, elapsed_s, cfg)
    limit_s = cfg.plan_wall_min * 60.0
    if elapsed_s < limit_s or not ap.mark_session_clock_notice(plan_dir, "plan-told", limit_s):
        return {}
    return {"plan_clock_notice": _plan_reason(elapsed_s, cfg)}
