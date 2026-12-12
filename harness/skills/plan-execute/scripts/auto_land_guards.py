"""Pre-publish safety rails, plan active-clock guard, and fail-closed test-diff guard for auto-land."""

from __future__ import annotations

import contextlib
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
import land_state as lst
import manifest_io as mio
import shipping as shp

_SECURITY_GATE_PREFIXES = ("security-", "gitleaks")
_PRE_PUBLISH_RAIL_FLAGS = (
    "guards_irreversible", "irreversible", "prod_deploy", "is_prod_deploy",
    "destructive_db", "destructive_data", "external_comms", "force_push",
)


def breaker_config(
    plan_dir: str | Path, *, max_rework: int | None = None, args: Any = None,
) -> ap.CircuitBreakerConfig:
    """Build `CircuitBreakerConfig` honoring persisted `auto_overrides` and CLI `args`."""
    cfg = arw.build_breaker_config(plan_dir, args)
    if max_rework is not None:
        return ap.CircuitBreakerConfig(
            max_rework=min(cfg.max_rework, max_rework),
            session_wall_min=cfg.session_wall_min,
            plan_wall_min=cfg.plan_wall_min,
            total_sessions=cfg.total_sessions,
        )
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
    limit_s = cfg.plan_wall_min * 60.0
    rem = limit_s - elapsed["plan_active_elapsed_s"]
    if rem <= 0:
        return False, 0.0, f"plan active wall-clock cap reached ({elapsed['plan_active_elapsed_s']:.0f}s/{limit_s:.0f}s)"
    return True, rem, ""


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
                candidates.append(item.relative_to(pdir).as_posix())
                try:
                    candidates.append(item.resolve().as_posix())
                except OSError:
                    return True
            elif item.is_file():
                candidates.append(item.relative_to(pdir).as_posix())
    return any(app._matches_secret_pattern(p.strip()) for p in candidates if p.strip())


def _scan_manifest_rails(plan_dir: str | Path) -> tuple[str, str, str] | None:
    try:
        manifest = mio.load_manifest(str(plan_dir))
    except (mio.ManifestError, OSError, ValueError, KeyError) as exc:
        return "auto-land-manifest-unreadable", f"could not read manifest.json: {exc}", ap.RAIL_UNKNOWN_FAIL_CLOSED
    entries = [(manifest, "manifest"), *[(s, f"session {s.get('id', '?')}") for s in manifest.get("sessions", [])]]
    for container, label in entries:
        if not isinstance(container, dict):
            continue
        dispatch = container.get("dispatch") if isinstance(container.get("dispatch"), dict) else {}
        for obj in (container, dispatch):
            for flag in _PRE_PUBLISH_RAIL_FLAGS:
                if flag in obj and ap._parse_strict_bool(obj[flag]) is not False:
                    rail = ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT if "irreversible" in flag else ap.RAIL_IRREVERSIBLE_EXTERNAL
                    return "auto-land-rail-blocked", f"{label} declares {flag}={obj[flag]!r}", rail
    for sid in mio.all_session_ids(manifest):
        why = shp.checkpoint_pending(manifest, sid, str(plan_dir))
        if why:
            return (
                "auto-land-checkpoint-open",
                f"open human checkpoint in {sid}: {why}"
                " — re-run with --no-auto-land to open the PR and stop at pr-ready",
                ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT,
            )
    return None


def _check_restricted_paths(non_plan: list[str], plan_dir: str | Path) -> tuple[str, str, str] | None:
    restricted = ap.find_restricted_or_secret_paths(non_plan, plan_dir)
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


def pre_publish_check(
    plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any],
    base_sha: str, head_sha: str, tree: str | Path,
) -> tuple[str, str, str] | None:
    """Pre-publish safety gate: clock, manifest rails/checkpoints, restricted/secret paths, test-diff, local security."""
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
    if hit := _check_restricted_paths(non_plan, plan_dir):
        return hit
    if _plan_record_has_secret(plan_dir, tree, own_prefix, changed):
        return "auto-land-restricted-path", "plan record touches secret path", ap.RAIL_SECURITY_EGRESS_WAIVER
    if test_err := _check_test_diff(tree, base_sha, head_sha, ctx["slug"]):
        return "auto-land-test-guard", test_err, ap.RAIL_HUMAN_ONLY_OR_SCOPE_CUT
    if st.get("gates_sha") == head_sha:
        for rec in (st.get("gates") or []):
            gid = str(rec.get("gate_id") or "")
            if (gid == "adversarial-review" or gid.startswith(_SECURITY_GATE_PREFIXES)) and rec.get("outcome") != "pass":
                return "auto-land-security-gate-red", f"security/adversarial gate {gid} is {rec.get('outcome')}", ap.RAIL_SECURITY_EGRESS_WAIVER
    return None


def enforce_pre_publish(
    plan_dir: str | Path, ctx: dict[str, Any], st: dict[str, Any],
    base_sha: str, head_sha: str, tree: str | Path,
) -> None:
    """Run pre-publish check and raise `land_pr.Stop` on any violation."""
    hit = pre_publish_check(plan_dir, ctx, st, base_sha, head_sha, tree)
    if hit is not None:
        import land_pr  # noqa: PLC0415
        kind, reason, rail = hit
        raise land_pr.Stop(kind, reason, rail=rail)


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
