"""Auto-land safety rails, pre-publish guards, hygiene/retry, review self-repair, and on-box Claude verifier.

Implements RL-02 and RL-03 for `/plan-execute --auto` so capped land modules stay under 500 LOC.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext, suppress
import os
from pathlib import Path
import re
import time
from typing import Any

import auto_hygiene as ah
import auto_hygiene_git as ahg
from auto_land_guards import (  # noqa: F401
    breaker_config, check_plan_active_clock, enforce_auto_land_entry, enforce_plan_clock,
    enforce_pre_publish, pause_land_clock, pre_publish_check, start_land_clock,
)
import auto_policy as ap
import auto_policy_state as aps
import auto_rework as arw
import land_state as lst
import publish_auth as pa
import run_state_io as rsi
import safe_json as sj
import scoped_claude_review as scr
import verifier_park as vpk
import verify_pass as vp
from worktree import WorktreeError

MAX_TRANSIENT_RETRIES = 2
MAX_REVIEW_REPAIR_ROUNDS = 3
REVIEW_GATE_PREFIXES = ("llm-review-", "cross-family-review-")
_TRANSIENT_RE = re.compile(
    r"timeout|timed out|network|transport|connection (?:reset|refused)|unexpected eof"
    r"|http 5\d\d|5xx|\b50[234]\b|temporarily unavailable|service unavailable",
    re.I,
)


def add_land_flags(sp: Any, *, env_name: str = "PLAN_EXECUTE_TWO_LANE") -> None:
    """Shared CLI flags for `land` and `land-resume` (reused by standalone `land.py`)."""
    import run_parsers as rp  # noqa: PLC0415
    sp.add_argument("--cost-report", default=None, help="path of the cost report to attach")
    sp.add_argument("--auto", action="store_true", default=None, help="two-lane: merge once every gate is green")
    sp.add_argument("--two-lane", action="store_true", help=f"use the two-lane router (default; or {env_name}=1)")
    sp.add_argument("--legacy-land", action="store_true", help=f"opt out to the legacy local land path (or {env_name}=0)")
    rp.add_auto_flags(sp, include_auto=False)


def _no_auto_flag(args: Any) -> bool:
    return bool(getattr(args, "no_auto_land", False) or getattr(args, "no_auto", False))


def _persisted_no_auto_land(plan_dir: str | Path) -> bool:
    try:
        return bool(arw.get_auto_overrides(plan_dir).get("no_auto_land"))
    except (OSError, ValueError, ap.CorruptStateError):
        return False


def is_auto_active(plan_dir: str | Path, st: dict[str, Any] | None = None, args: Any = None) -> bool:
    """Effective auto-land mode: opt-outs win; else explicit publish auto or manifest push/PR shipping."""
    if _no_auto_flag(args):
        return False
    if getattr(args, "auto", None) is True:
        return True
    if st and (st.get("no_auto_land") or st.get("auto") is False):
        return False
    if _persisted_no_auto_land(plan_dir):
        return False
    if st and st.get("auto") and not pa.is_implicit_default_commit_only(plan_dir, st, args):
        return True
    if pa.is_explicit_publish_auto(plan_dir, st, args):
        return True
    return (not pa._is_opted_out(plan_dir, st, args)) and pa.manifest_declares_publish(plan_dir)


def _persist_explicit_auto_land(plan_dir: str | Path, enabled: bool) -> None:
    """Persist `explicit_auto_land` in `run_state.json` without altering `auto_mode_source`."""
    with aps.state_lock(plan_dir, "run_state.json"):
        state = aps._load_run_state_strict(plan_dir)
        if state.get("explicit_auto_land") != bool(enabled):
            state["explicit_auto_land"] = bool(enabled)
            rsi.save_state(plan_dir, state)


def is_auto_repair_authorized(plan_dir: str | Path, st: dict[str, Any] | None = None) -> bool:
    """True when `--auto` authorizes bounded land-repair rounds 1-3 (even if `--no-auto-land` opted out of auto-merge)."""
    if is_auto_active(plan_dir, st):
        return True
    try:
        return bool(ap.get_auto_mode(plan_dir))
    except (OSError, ValueError, ap.CorruptStateError):
        return False


def apply_no_auto_land(
    plan_dir: str | Path, ctx: dict[str, Any] | None, st: dict[str, Any] | None, args: Any,
) -> bool:
    """When `--no-auto` or `--no-auto-land` is set, persist the opt-out in `run_state.json` and `land.json`.

    `--no-auto` turns off `auto_mode` plan-wide; `--no-auto-land` opts out of auto-merge only
    while preserving `run_state.json["auto_mode"]` so bounded land-repair rounds stay authorized.
    """
    if not _no_auto_flag(args):
        return False
    if getattr(args, "no_auto", False):
        with suppress(OSError, ValueError, ap.CorruptStateError):
            ap.set_auto_mode(plan_dir, False)
    elif getattr(args, "no_auto_land", False):
        with suppress(OSError, ValueError, ap.CorruptStateError):
            arw.sync_auto_overrides(plan_dir, args)
    with suppress(OSError, ValueError, ap.CorruptStateError):
        _persist_explicit_auto_land(plan_dir, False)
    if ctx is not None:
        existing = st if (isinstance(st, dict) and st) else lst.load(str(plan_dir), ctx)
        if existing and existing.get("lane") in ("pr", "local"):
            existing["auto"] = False
            existing["no_auto_land"] = True
            existing["explicit_auto_land"] = False
            lst.save(str(plan_dir), ctx, existing)
    return True


def sync_land_auto_mode(
    plan_dir: str | Path, ctx: dict[str, Any] | None, st: dict[str, Any] | None, args: Any,
) -> bool:
    """Single entrypoint for land CLI auto-mode sync: persist opt-out or clear it on explicit `--auto`."""
    arw.sync_auto_overrides(plan_dir, args)
    if apply_no_auto_land(plan_dir, ctx, st, args):
        return False
    if getattr(args, "auto", None) is True:
        with suppress(OSError, ValueError, ap.CorruptStateError):
            _persist_explicit_auto_land(plan_dir, True)
        if ctx is not None:
            existing = st if (isinstance(st, dict) and st) else lst.load(str(plan_dir), ctx)
            if existing and existing.get("lane") in ("pr", "local"):
                existing.pop("no_auto_land", None)
                existing["auto"] = True
                existing["explicit_auto_land"] = True
                lst.save(str(plan_dir), ctx, existing)
        return True
    return is_auto_active(plan_dir, st, args)


def should_use_two_lane(
    plan_dir: str | Path, args: Any = None, st: dict[str, Any] | None = None,
    *, env_name: str = "PLAN_EXECUTE_TWO_LANE",
) -> bool:
    """Two-lane is ON by default unless opted out via `--legacy-land` or `PLAN_EXECUTE_TWO_LANE=0`.

    Sticky True once `land.json` holds `lane`. Explicit `--two-lane` or `PLAN_EXECUTE_TWO_LANE=1` wins.
    """
    if st and st.get("lane"):
        return True
    if getattr(args, "two_lane", False) or os.environ.get(env_name) == "1":
        return True
    if getattr(args, "legacy_land", False) or os.environ.get(env_name) == "0":
        return False
    return True


def _check_budget(plan_dir: str | Path, session_id: str = "land", *, args: Any = None) -> tuple[bool, str]:
    try:
        counts = ap.get_auto_action_counts(plan_dir, session_id)
        elapsed = ap.clock_elapsed(plan_dir, session_id)
        cfg = breaker_config(plan_dir, args=args)
    except (OSError, ValueError, ap.CorruptStateError) as exc:
        return False, f"auto policy state unreadable: {exc}"
    verdict = ap.evaluate_breaker(
        {
            **counts,
            "session_active_elapsed_s": elapsed["session_active_elapsed_s"],
            "plan_active_elapsed_s": elapsed["plan_active_elapsed_s"],
        },
        cfg,
    )
    return (False, str(verdict["reason"])) if verdict["action"] == "halt" else (True, "")


def _declared_touches(plan_dir: str | Path) -> list[str]:
    touches: list[str] = []
    for fname in ("manifest.json", "spec.json"):
        p = Path(plan_dir) / fname
        if not p.is_file():
            continue
        data = sj.load_dict(p.read_bytes()) or {}
        for item in sj.get_list(data, "items", []) + sj.get_list(data, "sessions", []):
            if isinstance(item, dict) and item.get("touches"):
                t = item["touches"]
                touches.extend(t if isinstance(t, list) else [str(t)])
    return touches


def try_auto_hygiene(
    plan_dir: str | Path, ctx: dict[str, Any], tree: str | Path, auto: bool, session_id: str = "land",
) -> bool:
    """Under `--auto`, run `auto_hygiene.clean_worktree_for_auto_land()` before parking on dirty worktree."""
    if not auto:
        return False
    try:
        git_dir = ahg.git_common_dir(tree)
    except WorktreeError:
        return False
    res = ah.clean_worktree_for_auto_land(tree, plan_dir, _declared_touches(plan_dir), git_dir, session_id=session_id)
    return res.get("status") in ("clean", "cleaned") and not lst.porcelain(str(tree)).strip()


_TRANSPORT_KINDS = frozenset({
    "fetch-failed", "push-failed", "pr-gh-error", "pr-lookup-failed", "pr-create-failed",
})


def _gate_record_is_transient(rec: dict[str, Any]) -> bool:
    if rec.get("outcome") != "skipped":
        return False
    if rec.get("returncode") is None or rec.get("timed_out"):
        return True
    for field in ("cause", "error"):
        val = str(rec.get(field) or "")
        if val and _TRANSIENT_RE.search(val):
            return True
    return False


def is_transient_failure(
    kind: str, extra: dict[str, Any] | None, text: str, st: dict[str, Any] | None = None,
) -> bool:
    """True ONLY for transient failures (timeout/network/transport/5xx); NEVER short-review, held flakes, or excerpts."""
    info = extra or {}
    if kind == "gate-indeterminate":
        if info.get("short_review"):
            return False
        gates = [r for r in ((st or {}).get("gates") or []) if isinstance(r, dict)]
        if any(r.get("short_review") for r in gates):
            return False
        cause = str(info.get("cause") or "")
        if cause:
            return bool(_TRANSIENT_RE.search(cause))
        return any(_gate_record_is_transient(r) for r in gates)
    if kind in _TRANSPORT_KINDS or (kind == "pr-not-merged" and info.get("helper_exit") == 3):
        return bool(_TRANSIENT_RE.search(text or ""))
    return False


def run_with_transient_retry(
    plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any], auto: bool,
    fn: Callable[[], Any], *, backoff: tuple[float, ...] = (1.0, 2.0),
    sleep_fn: Callable[[float], None] = time.sleep, session_id: str = "land",
) -> Any:
    """Run `fn()` and retry transient indeterminate/transport failures up to 2x with budget + atomic audit."""
    import land_pr  # noqa: PLC0415
    for attempt in range(MAX_TRANSIENT_RETRIES + 1):
        try:
            res = fn()
        except land_pr.Stop as stop:
            if not (auto and attempt < MAX_TRANSIENT_RETRIES and is_transient_failure(stop.kind, stop.extra, stop.brief, st)):
                raise
            if not _charge_transient_retry(plan_dir, session_id, attempt + 1, stop.kind, stop.brief):
                raise
            sleep_fn(backoff[min(attempt, len(backoff) - 1)])
            continue
        if (isinstance(res, dict) and res.get("action") == "land-parked" and auto and attempt < MAX_TRANSIENT_RETRIES
                and is_transient_failure(str(res.get("kind") or ""), res, str(res.get("brief") or ""), st)):
            if not _charge_transient_retry(plan_dir, session_id, attempt + 1, str(res.get("kind")), str(res.get("brief") or "")):
                return res
            sleep_fn(backoff[min(attempt, len(backoff) - 1)])
            continue
        return res
    return None


def _charge_transient_retry(plan_dir: str | Path, session_id: str, retry_num: int, kind: str, brief: str) -> bool:
    rail = ap.classify_safety_rail("transport_retry", {"plan_dir": str(plan_dir)})
    if not rail.allowed_auto:
        return False
    ok_budget, _ = _check_budget(plan_dir, session_id)
    if not ok_budget:
        return False
    ap.charge_auto_action(plan_dir, session_id, "retry")
    ap.record_auto_decision(
        plan_dir, session_id, "land_transient_retry", f"retry_attempt_{retry_num}",
        ["retry_transient_failure", "park_for_human"], rail,
        f"Transient land failure ({kind}) on attempt {retry_num}/{MAX_TRANSIENT_RETRIES}: {brief[:180]}",
    )
    return True


def is_land_review_gate(gid: str, gate_def: dict[str, Any] | None = None) -> bool:
    """True for `llm-review-*`, `cross-family-review-*`, `adversarial-review`, or any `verify_pass` review gate."""
    return (gid == "adversarial-review" or gid.startswith(REVIEW_GATE_PREFIXES)
            or bool(gate_def and vp.is_review_gate(gate_def)))


def has_findings_artifact(rec: dict[str, Any]) -> bool:
    """True when the gate record names an existing, non-empty findings artifact (`result_file` or `log`)."""
    for key in ("result_file", "log"):
        val = rec.get(key)
        if val:
            p = Path(str(val))
            if p.is_file() and p.stat().st_size > 0:
                return True
    return False


def is_auto_repairable_gate(
    plan_dir: str | Path, st: dict[str, Any], gates: dict[str, Any], rec: dict[str, Any],
) -> bool:
    """Under `--auto`, allow land review gates (and `adversarial-review` with a findings artifact) into repair."""
    if rec.get("outcome") != "fail" or not is_auto_active(plan_dir, st):
        return False
    gid = str(rec.get("gate_id") or "")
    g = gates.get(gid) or {}
    if gid == "adversarial-review":
        return has_findings_artifact(rec)
    return is_land_review_gate(gid, g) and g.get("kind") == "argv"


def gate_findings_count(gid: str, gate_spec: dict[str, Any] | None, outcome: str, raw_output: str) -> int:
    """Real blocking finding count for failing review gates; 1 for other failing gates; 0 otherwise."""
    if outcome != "fail":
        return 0
    if is_land_review_gate(gid, gate_spec):
        count, _sig, _items = arw.extract_blocking_findings(raw_output, gate=gid, gate_spec=gate_spec)
        return max(1, count)
    return 1


def _review_finding_entry(f: dict[str, Any], gid: str) -> tuple[int, str]:
    raw_text = ""
    log_path = f.get("log")
    if log_path:
        try:
            raw_text = Path(str(log_path)).read_text(errors="replace")
        except OSError:
            raw_text = ""
    if not raw_text:
        raw_text = str(f.get("excerpt") or "")
    explicit = f.get("findings_count")
    explicit_int = int(explicit) if explicit is not None and int(explicit) > 0 else None
    if raw_text.strip():
        ext_cnt, ext_sig, _items = arw.extract_blocking_findings(raw_text, gate=gid)
        cnt = explicit_int if (explicit_int is not None and explicit_int > 1) else max(1, ext_cnt)
        return cnt, ext_sig
    cnt = explicit_int if explicit_int is not None else max(1, len(f.get("tests") or []))
    return cnt, ap.canonical_finding_signature(f.get("tests") or gid)


def gate_repair_allowed(
    plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any],
    failing: list[dict[str, Any]], rounds: list[dict[str, Any]], *, session_id: str = "land",
) -> dict[str, Any] | None:
    """Enforce auto_policy stagnation + action budget + decision audit before emitting a review land-repair."""
    if not is_auto_active(plan_dir, st) or not any(is_land_review_gate(str(f.get("gate") or "")) for f in failing):
        return None
    rail = ap.classify_safety_rail("auto_repair", {"plan_dir": str(plan_dir)})
    if not rail.allowed_auto:
        return lst.park(plan_dir, ctx, st, "repair-rail-blocked", f"LAND PARKED — {rail.reason}", rail=rail.rail)
    history = {k: list(v) for k, v in (st.get("auto_review_history") or {}).items() if isinstance(v, list)}
    for f in failing:
        gid = str(f.get("gate") or "")
        if is_land_review_gate(gid):
            cnt, sig = _review_finding_entry(f, gid)
            history.setdefault(gid, []).append({"count": cnt, "signature": sig})
    counts = ap.get_auto_action_counts(plan_dir, session_id)
    elapsed = ap.clock_elapsed(plan_dir, session_id)
    verdict = ap.evaluate_breaker(
        {
            **counts, "rework_round": len(rounds), "findings_by_gate": history,
            "session_active_elapsed_s": elapsed["session_active_elapsed_s"],
            "plan_active_elapsed_s": elapsed["plan_active_elapsed_s"],
        },
        breaker_config(plan_dir, max_rework=MAX_REVIEW_REPAIR_ROUNDS),
    )
    if verdict["action"] == "halt":
        return lst.park(plan_dir, ctx, st, "repair-stagnated", f"LAND PARKED — {verdict['reason']}",
                        rail=ap.RAIL_CIRCUIT_BREAKER, failed=[f["gate"] for f in failing], rounds=len(rounds))
    st["auto_review_history"] = history
    ap.charge_auto_action(plan_dir, session_id, "repair")
    ap.record_auto_decision(
        plan_dir, session_id, "land_review_repair", f"emit_land_repair_round_{len(rounds) + 1}",
        ["emit_land_repair", "park_for_human_review"], rail,
        f"Emitting bounded land-repair round {len(rounds) + 1}/{MAX_REVIEW_REPAIR_ROUNDS} for {[f['gate'] for f in failing]}.",
    )
    return None


def claude_verifier_allowed(cwd: str | Path | None) -> bool:
    """Authoritative explicit opt-in check: SSOT `claude_verifier_under_codex_harness` or `scoped_claude_review.approved`."""
    if vpk.claude_verifier_opted_in():
        return True
    return bool(cwd and scr.approved(vpk._ssot_path(), str(cwd)))


def record_on_box_hold(
    st: dict[str, Any], gates: list[str], causes: dict[str, Any] | None = None,
    *, auto: bool = False, cwd: str | Path | None = None,
) -> bool:
    """Cause-tag `on_box_hold` in `land.json`; skip fresh hold ONLY for opted-in `CAUSE_NO_OPT_IN` under `--auto`."""
    if not gates:
        return False
    opted_in = bool(auto) and claude_verifier_allowed(cwd)
    hold_causes = st.setdefault("on_box_hold_causes", {})
    existing_holds = set(st.get("on_box_hold") or [])
    changed = False
    for gid in gates:
        if gid in existing_holds and gid not in hold_causes:
            hold_causes[gid] = "unknown"
            changed = True
            continue
        cause = str((causes or {}).get(gid) or "unknown")
        if cause == vpk.CAUSE_NO_OPT_IN and opted_in:
            continue
        existing = hold_causes.get(gid)
        if existing is None or (existing == vpk.CAUSE_NO_OPT_IN and cause != vpk.CAUSE_NO_OPT_IN):
            hold_causes[gid] = cause
        st["on_box_hold"] = sorted({*st.get("on_box_hold", []), gid})
        changed = True
    return changed


def clear_opted_in_on_box_hold(st: dict[str, Any], gid: str, *, cwd: str | Path | None = None) -> bool:
    """On a passing rerun, clear ONLY `CAUSE_NO_OPT_IN` for `gid` when opt-in is verified; permanent causes stay sticky."""
    if not claude_verifier_allowed(cwd):
        return False
    hold_causes = st.get("on_box_hold_causes") or {}
    if hold_causes.get(gid) != vpk.CAUSE_NO_OPT_IN:
        return False
    hold_causes.pop(gid, None)
    remaining = [g for g in (st.get("on_box_hold") or []) if g != gid]
    st["on_box_hold"] = remaining
    if not remaining:
        st.pop("on_box_hold", None)
    return True


def try_auto_on_box_claude(
    plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any], gid: str,
    cwd: str, rec: dict[str, Any], rerun_fn: Callable[[], dict[str, Any]],
    *, session_id: str = "land", lock: Any = None,
) -> dict[str, Any]:
    """Reachable recovery for opted-in `CAUSE_NO_OPT_IN`: rerun the gate on the pinned candidate (never `land.py:339`)."""
    if rec.get("outcome") != "on-box" or rec.get("cause") != vpk.CAUSE_NO_OPT_IN:
        return rec
    if not (is_auto_active(plan_dir, st) and claude_verifier_allowed(cwd)):
        return rec
    rail = ap.classify_safety_rail("auto_repair", {"plan_dir": str(plan_dir)})
    ok_budget, _ = _check_budget(plan_dir, session_id)
    if not (rail.allowed_auto and ok_budget):
        return rec
    ap.charge_auto_action(plan_dir, session_id, "retry")
    ap.record_auto_decision(
        plan_dir, session_id, "on_box_claude_verifier", "rerun_approved_claude_verifier",
        ["rerun_approved_claude_verifier", "park_for_human_on_box"], rail,
        f"Explicit Claude-verifier opt-in verified for {gid}; rerunning on pinned candidate.",
    )
    again = rerun_fn()
    if again.get("outcome") == "pass":
        with (lock or nullcontext()):
            clear_opted_in_on_box_hold(st, gid, cwd=cwd)
            lst.save(str(plan_dir), ctx, st)
    return again
