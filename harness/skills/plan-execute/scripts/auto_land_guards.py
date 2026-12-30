"""Pre-publish safety rails, plan active-clock guard, and fail-closed test-diff guard for auto-land."""

from __future__ import annotations

import contextlib
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from auto_land_test_guard import (  # noqa: F401
    _check_py_test_file,
    _check_test_diff,
    _is_test_file,
    _is_test_or_config_file,
    _is_test_or_conftest_file,
)
import auto_policy as ap
import auto_rework as arw
import land_at_land as lal
import land_state as lst
import manifest_io as mio
import safe_json as sj
import shipping as shp

_SECURITY_GATE_PREFIXES = ("security-", "gitleaks")
_PRE_PUBLISH_RAIL_FLAGS = (
    "guards_irreversible", "irreversible", "prod_deploy", "is_prod_deploy",
    "destructive_db", "destructive_data", "external_comms", "force_push",
)


def breaker_config(
    plan_dir: str | Path, *, max_rework: int | None = None, args: Any = None,
) -> ap.CircuitBreakerConfig:
    """Build `CircuitBreakerConfig` honoring persisted `auto_overrides` and CLI `args`. The default limit is
    for a session; a land step brings its own `max_rework`, and only a limit that somebody set lowers it."""
    cfg = arw.build_breaker_config(plan_dir, args)
    if max_rework is not None:
        return replace(cfg, max_rework=max_rework if cfg.max_rework_source == "default" else min(cfg.max_rework, max_rework))
    return cfg


def plan_clock_remaining_s(
    plan_dir: str | Path, session_id: str = "land", *, args: Any = None,
) -> tuple[bool, float, str]:
    """Fail-closed check of `auto_policy`'s persisted plan active wall-clock; returns `(ok, remaining_s, reason)`."""
    try:
        elapsed = ap.clock_elapsed(plan_dir, session_id)
        cfg = breaker_config(plan_dir, args=args)
    except (OSError, ValueError, ap.CorruptStateError) as exc:
        return False, 0.0, f"corrupt or unreadable auto clock state: {exc}"
    if stop := cfg.plan_stop_reason(elapsed["plan_active_elapsed_s"]):
        return False, 0.0, stop
    return True, cfg.plan_stop_s - elapsed["plan_active_elapsed_s"], ""


def check_plan_active_clock(
    plan_dir: str | Path, session_id: str = "land", *, args: Any = None,
) -> tuple[bool, str]:
    """Fail-closed check of `auto_policy`'s persisted plan active wall-clock."""
    ok, _, reason = plan_clock_remaining_s(plan_dir, session_id, args=args)
    return ok, reason


def enforce_plan_clock(
    plan_dir: str | Path, session_id: str = "land", *, args: Any = None,
) -> float:
    """Return remaining plan active-clock seconds, or raise `land_pr.Stop` if expired."""
    ok, rem_s, reason = plan_clock_remaining_s(plan_dir, session_id, args=args)
    if not ok:
        import land_pr  # noqa: PLC0415
        raise land_pr.Stop("auto-clock-expired", reason, rail=ap.RAIL_CIRCUIT_BREAKER)
    return rem_s


def start_land_clock(plan_dir: str | Path, auto: bool) -> None:
    """Open a plan-wide active clock interval for the `land` phase under `--auto`."""
    if auto:
        with contextlib.suppress(OSError, ValueError, ap.CorruptStateError):
            ap.clock_start(plan_dir, "land")


def pause_land_clock(plan_dir: str | Path, auto: bool) -> None:
    """Close the `land` active clock interval on exit under `--auto`."""
    if auto:
        with contextlib.suppress(OSError, ValueError, ap.CorruptStateError):
            ap.clock_pause(plan_dir, "land")


def _plan_record_has_secret(plan_dir: str | Path, tree: str | Path, own_prefix: str, changed: list[str]) -> bool:
    """Screen changed, staged, untracked, and on-disk plan-record files against `SECRET_PATH_PATTERNS`."""
    import auto_policy_paths as app  # noqa: PLC0415
    from worktree import git  # noqa: PLC0415

    policy_names = {Path(p).name.lower() for p in app.HARD_RESTRICTED_PATTERNS}
    candidates = [p for p in changed if p == own_prefix.rstrip("/") or p.startswith(own_prefix)]
    rc, out, _ = git(["status", "--porcelain", "-z", "--", own_prefix.rstrip("/")], str(tree), strip=False)
    if rc == 0 and out:
        for tok in out.split("\0"):
            if len(tok) > 3:
                candidates.append(tok[3:])
    pdir = Path(plan_dir)
    if pdir.is_dir():
        for item in pdir.rglob("*"):
            if item.is_symlink():
                # The last target hides the names that a chain of links passes through, so a link must
                # stay in the plan folder, where this loop screens each file and each link.
                candidates.append(item.relative_to(pdir).as_posix())
                try:
                    target = item.resolve()
                except (OSError, RuntimeError):
                    return True
                if not target.is_relative_to(pdir.resolve()) or target.is_dir() or target.name.lower() in policy_names:
                    return True
            elif item.is_file():
                candidates.append(item.relative_to(pdir).as_posix())
    return any(app._matches_secret_pattern(p.strip()) for p in candidates if p.strip())


_PRE_DISPATCH_ANSWERABLE_FLAGS = frozenset({"guards_irreversible", "irreversible"})


def _session_statuses(plan_dir: str | Path) -> dict[str, str]:
    import article_block as ab  # noqa: PLC0415
    html_p = Path(plan_dir) / "PLAN.html"
    if not html_p.is_file():
        return {}
    try:
        return ab.read_all_statuses(html_p.read_text(encoding="utf-8"))
    except OSError:
        return {}


def _pre_dispatch_answered_done(plan_dir: str | Path, sid: str, statuses: dict[str, str]) -> bool:
    """True iff `sid` reached DONE after a verified, non-empty pre-dispatch checkpoint answer."""
    if statuses.get(sid) != "DONE":
        return False
    import findings_digest as fd  # noqa: PLC0415
    ans = fd.live_answer(plan_dir, sid)
    if not ans or ans[0] != "ok":
        return False
    rec = ans[1]
    return rec.get("given") is True and isinstance(rec.get("answer"), str) and bool(rec["answer"].strip())


def _is_answered_done(
    plan_dir: str | Path, sid: str, statuses: dict[str, str], cache: dict[str, bool],
) -> bool:
    if sid not in cache:
        cache[sid] = _pre_dispatch_answered_done(plan_dir, sid, statuses)
    return cache[sid]


def _check_container_rails(
    plan_dir: str | Path, container: Any, label: str, sid: str | None,
    statuses: dict[str, str], answered_done: dict[str, bool],
) -> tuple[str, str, str] | None:
    if not isinstance(container, dict):
        return None
    dispatch = container.get("dispatch") if isinstance(container.get("dispatch"), dict) else {}
    for obj in (container, dispatch):
        for flag in _PRE_PUBLISH_RAIL_FLAGS:
            if flag in obj and ap._parse_strict_bool(obj[flag]) is not False:
                if sid and flag in _PRE_DISPATCH_ANSWERABLE_FLAGS and _is_answered_done(
                    plan_dir, sid, statuses, answered_done,
                ):
                    continue
                rail = ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT if "irreversible" in flag else ap.RAIL_IRREVERSIBLE_EXTERNAL
                return "auto-land-rail-blocked", f"{label} declares {flag}={obj[flag]!r}", rail
    return None


def _parse_iso_ts(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _closeout_checkpoint_closed(plan_dir: str | Path, sid: str, statuses: dict[str, str]) -> bool:
    """True iff `sid` is DONE and run.ndjson records a human closeout ack/mark_done at or after `_persisted_at`."""
    if statuses.get(sid) != "DONE":
        return False
    import closeout_pipeline as cp  # noqa: PLC0415
    try:
        co = cp.load_closeout(str(plan_dir), sid)
    except (OSError, ValueError):
        return False
    persisted = _parse_iso_ts(co.get("_persisted_at") if isinstance(co, dict) else None)
    if persisted is None:
        return False
    ndjson = Path(plan_dir) / "run.ndjson"
    if not ndjson.is_file():
        return False
    try:
        raw_lines = ndjson.read_bytes().split(b"\n")
    except OSError:
        return False
    for raw in raw_lines:
        if not raw.strip():
            continue
        rec = sj.load_dict(raw)
        if not rec or rec.get("event") not in ("checkpoint_approved", "mark_done"):
            continue
        sids = rec.get("session_ids") if isinstance(rec.get("session_ids"), list) else []
        if sid not in sids and rec.get("session") != sid:
            continue
        ev_ts = _parse_iso_ts(rec.get("ts"))
        if ev_ts is not None and ev_ts >= persisted:
            return True
    return False


def _scan_manifest_rails(plan_dir: str | Path) -> tuple[str, str, str] | None:
    try:
        manifest = mio.load_manifest(str(plan_dir))
    except (mio.ManifestError, OSError, ValueError, KeyError) as exc:
        return "auto-land-manifest-unreadable", f"could not read manifest.json: {exc}", ap.RAIL_UNKNOWN_FAIL_CLOSED
    statuses = _session_statuses(plan_dir)
    answered_done: dict[str, bool] = {}
    entries = [(manifest, "manifest", None), *[(s, f"session {s.get('id', '?')}", s.get("id")) for s in manifest.get("sessions", [])]]
    for container, label, sid in entries:
        if hit := _check_container_rails(plan_dir, container, label, sid, statuses, answered_done):
            return hit
    for sid in mio.all_session_ids(manifest):
        why = shp.checkpoint_pending(manifest, sid, str(plan_dir))
        if why == "dispatch.requires_human_checkpoint" and _is_answered_done(plan_dir, sid, statuses, answered_done):
            continue
        if why == "closeout.human_checkpoint_reason" and _closeout_checkpoint_closed(plan_dir, sid, statuses):
            continue
        if why:
            return (
                "auto-land-checkpoint-open",
                f"open human checkpoint in {sid}: {why}"
                " — re-run with --no-auto-land to open the PR and stop at pr-ready",
                ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT,
            )
    return None


def _declared_plan_paths(plan_dir: str | Path) -> set[str]:
    """Normalized paths declared in manifest.json items' touches; empty set on read error."""
    from touch_guard import declared_paths  # noqa: PLC0415
    try:
        manifest = mio.load_manifest(str(plan_dir))
    except (mio.ManifestError, OSError, ValueError, KeyError):
        return set()
    out: set[str] = set()
    for item in manifest.get("items") or []:
        if isinstance(item, dict) and item.get("touches"):
            out.update(declared_paths(item["touches"])[0])
    return out


def _check_restricted_paths(non_plan: list[str], plan_dir: str | Path, tree: str | Path) -> tuple[str, str, str] | None:
    restricted = ap.find_restricted_or_secret_paths(non_plan, plan_dir, tree=tree)
    if restricted is None:
        return (
            "auto-land-restricted-path",
            "could not verify restricted paths (fail-closed) — re-run with --no-auto-land to open a human-reviewed PR",
            ap.RAIL_SECURITY_EGRESS_WAIVER,
        )
    if not restricted:
        return None
    shown = ", ".join(restricted[:5])
    extra = f" (+{len(restricted) - 5} more)" if len(restricted) > 5 else ""
    return (
        "auto-land-restricted-path",
        f"diff touches restricted or secret path: {shown}{extra} — re-run with --no-auto-land to open a human-reviewed PR",
        ap.RAIL_SECURITY_EGRESS_WAIVER,
    )


def _check_gate_changes(plan_dir: str | Path, tree: str | Path, base_sha: str, asked: bool) -> tuple[str, str, str] | None:
    lines = [line for line in lal.rewritten_gates(tree, base_sha, shp.eval_gates(plan_dir))
             if not (asked and line.startswith("NOTE: this plan "))]     # an unreadable registry always stops
    if not lines:
        return None
    return ("auto-land-gate-change", " ".join(lines) + " A plan does not approve its own gate: re-run with "
            "--no-auto-land, and a person reads the change before the merge", ap.RAIL_SECURITY_EGRESS_WAIVER)


def pre_publish_check(
    plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any],
    base_sha: str, head_sha: str, tree: str | Path, *, asked: Any = (),
) -> tuple[str, str, str] | None:
    """Pre-publish safety gate: clock, manifest rails/checkpoints, restricted/secret paths, test-diff, local security.

    `asked` leaves out the questions of start_merge.py that the owner had before the start. Only `_early` passes it,
    to learn if anything else stops the merge; no caller that merges does."""
    import start_merge as sm  # noqa: PLC0415 -- it imports this module
    ok_clock, clock_reason = check_plan_active_clock(plan_dir)
    if not ok_clock:
        return "auto-clock-expired", clock_reason, ap.RAIL_CIRCUIT_BREAKER
    if rail_hit := _scan_manifest_rails(plan_dir):
        return rail_hit
    hold_causes = st.get("on_box_hold_causes") or {}
    for gid in (st.get("on_box_hold") or []):
        cause = hold_causes.get(gid) or "unknown"
        if cause == "cross_family":
            return "auto-land-on-box-hold", f"permanent on-box hold on {gid} ({cause})", ap.RAIL_SECURITY_EGRESS_WAIVER
    changed = lst.range_files(str(tree), base_sha, head_sha)
    if changed is None:
        return "auto-land-diff-unreadable", "could not list changed files for pre-publish check", ap.RAIL_UNKNOWN_FAIL_CLOSED
    own_prefix = f"_plans/{ctx['slug']}/"
    non_plan = [p for p in changed if p != own_prefix.rstrip("/") and not p.startswith(own_prefix)]
    open_paths = [p for p in non_plan if p not in sm.names(asked, sm.RESTRICTED)]
    if hit := (_check_restricted_paths(open_paths, plan_dir, tree)
               or _check_gate_changes(plan_dir, tree, base_sha, bool(sm.names(asked, sm.GATES)))):
        return hit
    if _plan_record_has_secret(plan_dir, tree, own_prefix, changed):
        return "auto-land-restricted-path", "plan record touches secret path", ap.RAIL_SECURITY_EGRESS_WAIVER
    if test_err := _check_test_diff(tree, base_sha, head_sha, ctx["slug"], declared_paths=_declared_plan_paths(plan_dir),
                                    asked=sm.names(asked, sm.TESTS)):
        return "auto-land-test-guard", test_err, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT
    if st.get("gates_sha") == head_sha:
        for rec in (st.get("gates") or []):
            gid = str(rec.get("gate_id") or "")
            if (gid == "adversarial-review" or gid.startswith(_SECURITY_GATE_PREFIXES)) and rec.get("outcome") != "pass":
                return "auto-land-security-gate-red", f"security/adversarial gate {gid} is {rec.get('outcome')}", ap.RAIL_SECURITY_EGRESS_WAIVER
    return None


def _early(plan_dir, ctx, st, base_sha, head_sha, tree):
    """`{"early_answer": path}` when the owner was asked about all that stops this merge, else {}."""
    import start_merge as sm  # noqa: PLC0415 -- it imports this module
    found = sm.early_answer(plan_dir, lambda asked: pre_publish_check(
        plan_dir, ctx, st, base_sha, head_sha, tree, asked=asked))
    return found, sm.said(found)


def pr_ready_why(plan_dir, ctx, st, reviewed, held):
    """The next step for an open pull request. It never names `--auto` when `--auto` would refuse."""
    if held:
        return f"A person merges it: {held}."
    hit = pre_publish_check(plan_dir, ctx, st, st["base_sha"], reviewed, ctx["plan_tree"])
    if hit is None:
        return "Merge it, or land again with --auto."
    return (f"`--auto` refuses this merge ({hit[0]}: {hit[1]}). After the owner's yes, merge the pull request "
            f"with the repo's own merge route, then run `run.py finish {plan_dir}`."
            + _early(plan_dir, ctx, st, st["base_sha"], reviewed, ctx["plan_tree"])[1])


def enforce_pre_publish(
    plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any],
    base_sha: str, head_sha: str, tree: str | Path,
) -> None:
    """Run pre-publish check and raise `land_pr.Stop` on any violation."""
    hit = pre_publish_check(plan_dir, ctx, st, base_sha, head_sha, tree)
    if hit is not None:
        import land_pr  # noqa: PLC0415
        kind, reason, rail = hit
        found, said = _early(plan_dir, ctx, st, base_sha, head_sha, tree)
        raise land_pr.Stop(kind, reason + said, rail=rail, **found)


def _emit_land_park(plan_dir: Path, out: dict[str, Any]) -> dict[str, Any]:
    import land_pr_telemetry as lpt  # noqa: PLC0415
    lst.write_notice(str(plan_dir), str(out.get("brief") or "LAND PARKED"))
    ctx = lst.context(str(plan_dir)) or {"slug": plan_dir.name}
    lpt._complete(str(plan_dir), ctx, {}, False, out)
    return out


def enforce_auto_land_entry(
    plan_dir: str | Path, auto: bool = False, *, args: Any = None,
) -> dict[str, Any] | None:
    """Shared land-entry guard for `land`, `land-resume`, `land-local`, and `land-pr`.

    Refuses landing while any session is `BLOCKED`, or (under `--auto`) when any
    plan-wide stop or expired active wall-clock is active.
    """
    import article_block as ab  # noqa: PLC0415
    import auto_dispatch as ad  # noqa: PLC0415

    pdir = Path(plan_dir)
    manifest: dict[str, Any] | None = None
    statuses: dict[str, str] = {}
    html_p = pdir / "PLAN.html"
    if (pdir / "manifest.json").is_file() and html_p.is_file():
        try:
            manifest = mio.load_manifest(str(pdir))
            statuses = ab.read_all_statuses(html_p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — fail closed only under --auto
            if auto:
                return _emit_land_park(pdir, {"action": "land-parked", "kind": "auto-land-state-unreadable",
                                              "brief": "LAND PARKED — could not read manifest.json or PLAN.html",
                                              "rail": ap.RAIL_UNKNOWN_FAIL_CLOSED})
    if manifest is not None:
        blocked = [s["id"] for s in manifest.get("sessions", []) if statuses.get(s["id"]) == "BLOCKED"]
        if blocked:
            return _emit_land_park(pdir, {"action": "land-parked", "kind": "blocked-session", "sessions": blocked,
                                          "brief": f"LAND PARKED — cannot land while session(s) are BLOCKED: {', '.join(blocked)}"})
    if not auto:
        return None
    ok_clock, clock_reason = check_plan_active_clock(pdir, args=args)
    if not ok_clock:
        return _emit_land_park(pdir, {"action": "land-parked", "kind": "auto-clock-expired",
                                      "brief": f"LAND PARKED — {clock_reason}", "rail": ap.RAIL_CIRCUIT_BREAKER})
    if (stop := ad.active_plan_wide_stop(
        pdir, manifest, statuses, args=args, include_land_on_box_hold=False,
    )) is not None:
        return _emit_land_park(pdir, {"action": "land-parked", "kind": f"auto-stop-{stop['kind']}",
                                      "brief": f"LAND PARKED — {stop['reason']}", "rail": stop.get("rail"),
                                      "plan_wide_stop": stop})
    return None
