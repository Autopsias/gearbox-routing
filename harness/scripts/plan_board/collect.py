"""Cached 7-state plan collector with host-aware locks and worktree ranking."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import contextlib
from datetime import datetime, timezone
import os
from pathlib import Path
from types import ModuleType
from typing import Any

from ._io_cache import (
    ABSENT_SENTINEL as _ABSENT, STALE_LOCK_SECONDS, CacheLockToken,
    build_fast_board_sigs, build_signature, cache_lock, evaluate_lock_holder,
    is_associated_linked_copy, is_held_lock, load_cache_entries, read_json_dict, read_json_with_bak,
    remove_fast_board_snapshot, save_cache_entries, save_fast_board_snapshot,
    try_fast_board_hit,
)
from . import discover as _discover
from .discover import DiscoveredCopy, PlanGroup, discover_workspace_with_inventory
from .model import BoardSnapshot, HardeningInfo, LandInfo, LifecycleState, PlanRecord, to_deterministic_json
from .touches import verified_target_roots

DEFAULT_CACHE_PATH: Path = Path("~/.gearbox-state/plan-board/cache.json").expanduser()
_ACTIVE_SESSIONS = frozenset({"DOING", "AWAITS_REVIEW", "BLOCKED", "PARTIAL"})
_REPO_ROOT = Path(__file__).resolve().parents[2]
_MODS: dict[str, ModuleType] = {}

__all__ = [
    "DEFAULT_CACHE_PATH",
    "STALE_LOCK_SECONDS",
    "collect_board",
    "collect_plan_copy",
    "evaluate_lock_holder",
]


def _load_isolated(alias: str, rel_path: str) -> ModuleType:
    if alias not in _MODS:
        import importlib.util

        full_path = _REPO_ROOT / rel_path
        spec = importlib.util.spec_from_file_location(alias, str(full_path))
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {alias} from {full_path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MODS[alias] = mod
    return _MODS[alias]


def _article_block() -> ModuleType:
    return _load_isolated("_plan_board_article_block", "skills/plan-execute/scripts/article_block.py")


def _dispatch() -> ModuleType:
    return _load_isolated("_plan_board_dispatch", "skills/plan-execute/scripts/dispatch.py")


def _hardening_banner() -> ModuleType:
    return _load_isolated("_plan_board_hardening_banner", "skills/plan-builder/scripts/hardening_banner.py")


def _opt_s(d: Mapping[str, Any], key: str) -> str | None:
    v = d.get(key)
    return v if isinstance(v, str) else None


def _opt_str_default(d: Mapping[str, Any], key: str, default: str = "") -> str:
    v = d.get(key)
    if v is None:
        return default
    return v if isinstance(v, str) else str(v)


def _extract_relations(
    spec_status: str, spec: dict[str, Any] | None, manifest: dict[str, Any] | None, warnings: list[str],
) -> tuple[list[str] | None, list[str] | None, bool]:
    if spec_status == "unreadable":
        warnings.append("spec.json unreadable; scheduling blocked until relations can be read")
        return None, None, True
    src = spec if spec_status == "valid" else (manifest if spec_status == "absent" else None)
    if not isinstance(src, dict):
        return None, None, False
    tr, dp = src.get("target_repos"), src.get("depends_on_plans")
    if tr is not None and not isinstance(tr, list):
        warnings.append("plan metadata 'target_repos' is not a list")
    if dp is not None and not isinstance(dp, list):
        warnings.append("plan metadata 'depends_on_plans' is not a list")
    return (
        [str(x) for x in tr] if isinstance(tr, list) else None,
        [str(x) for x in dp] if isinstance(dp, list) else None,
        False,
    )


def _extract_touches(meta: Mapping[str, Any], warnings: list[str]) -> list[Any]:
    raw_items = meta.get("items")
    if raw_items is None:
        return []
    if not isinstance(raw_items, list):
        warnings.append("plan metadata 'items' is not a list")
        return []
    return [it["touches"] for it in raw_items if isinstance(it, dict) and it.get("touches") is not None]


def _extract_halt_set(run_state: dict[str, Any] | None, warnings: list[str]) -> bool:
    if not isinstance(run_state, dict):
        return False
    halt_obj = run_state.get("halt")
    if halt_obj is None:
        return False
    if not isinstance(halt_obj, dict):
        warnings.append("run_state.json 'halt' is not an object")
        return False
    return bool(halt_obj.get("set"))


def _read_session_statuses(plan_dir: Path, manifest: dict[str, Any] | None, warnings: list[str]) -> tuple[dict[str, str], int, int]:
    sessions = manifest.get("sessions") if isinstance(manifest, dict) else None
    if sessions is None:
        sids: list[str] = []
    elif isinstance(sessions, list):
        sids = [s["id"] for s in sessions if isinstance(s, dict) and isinstance(s.get("id"), str)]
    else:
        warnings.append("manifest.json 'sessions' is not a list")
        sids = []
    all_statuses: dict[str, str] = {}
    html_path = plan_dir / "PLAN.html"
    if html_path.is_file():
        try:
            all_statuses = _article_block().read_all_statuses(html_path.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            warnings.append(f"PLAN.html unreadable: {exc}")
    filtered = {sid: all_statuses.get(sid, "TODO") for sid in sids}
    return filtered, len(sids), sum(1 for st in filtered.values() if st in _dispatch().DONE_STATES)


def _find_close_marker(plan_dir: Path, primary_plan_dir: str | None) -> str | None:
    if primary_plan_dir:
        for name in ("CLOSEOUT.md", "SUPERSEDED.md"):
            if (Path(primary_plan_dir) / name).is_file():
                return f"primary:{name}"
    for name in ("CLOSEOUT.md", "SUPERSEDED.md"):
        if (plan_dir / name).is_file():
            return name
    return None


def _is_primary_retired(plan_dir: Path, primary_plan_dir: str | None) -> bool:
    if not primary_plan_dir or os.path.realpath(primary_plan_dir) == os.path.realpath(plan_dir):
        return False
    pp = Path(primary_plan_dir)
    p_wt_st, p_wt, _ = read_json_with_bak(pp / "_plan_worktree.json")
    if p_wt_st == "valid" and isinstance(p_wt, dict) and p_wt.get("retired"):
        return True
    p_rs_st, p_rs, _ = read_json_dict(pp / "run_state.json")
    return bool(p_rs_st == "valid" and isinstance(p_rs, dict) and p_rs.get("retired"))


def _build_land_info(
    l_st: str, ld: dict[str, Any] | None, f_st: str, fd: dict[str, Any] | None,
) -> LandInfo | None:
    if l_st == "absent" and f_st == "absent":
        return None
    l_d, f_d = ld or {}, fd or {}
    return LandInfo(
        state=_opt_s(l_d, "state"), default_branch=_opt_s(l_d, "default_branch"),
        base_branch=_opt_s(l_d, "base_branch"), remote=_opt_s(l_d, "remote"),
        branch=_opt_s(l_d, "branch"), landed_sha=_opt_s(l_d, "landed_sha"),
        landed_base=_opt_s(l_d, "landed_base"), finished_at=_opt_s(f_d, "finished_at"),
        has_land_record=(l_st != "absent"), has_finish_record=(f_st != "absent"),
        land_unreadable=(l_st == "unreadable"), finish_unreadable=(f_st == "unreadable"),
        updated_at=_opt_s(l_d, "updated_at"),
    )


def _eval_hardening(plan_dir: Path, spec: dict[str, Any] | None, warnings: list[str]) -> tuple[LifecycleState, HardeningInfo]:
    hb = _hardening_banner()
    eff_spec = dict(spec) if isinstance(spec, dict) else {}
    if eff_spec.get("hardening") is not None:
        try:
            hb.validate_hardening(eff_spec)
        except ValueError as exc:
            warnings.append(f"invalid spec hardening block: {exc}")
            eff_spec.pop("hardening", None)
    if (plan_dir / "PLAN-HARDEN-SUMMARY.md").is_file() and hb.parse_summary_fallback(plan_dir) is None:
        warnings.append("PLAN-HARDEN-SUMMARY.md is partial or invalid")
    res = hb.resolve_hardening_state(eff_spec, plan_dir=plan_dir)
    h_raw = eff_spec.get("hardening") if res["source"] == "spec" else hb.parse_summary_fallback(plan_dir)
    hd = h_raw if isinstance(h_raw, dict) else {}
    raw_blockers = hd.get("blockers_remaining", 0)
    blockers = raw_blockers if isinstance(raw_blockers, int) and not isinstance(raw_blockers, bool) else 0
    applied = hd.get("hardenings_applied")
    info = HardeningInfo(
        state=str(res["state"]), source=str(res["source"]),
        blockers_remaining=blockers,
        recommend_exit_now=bool(hd.get("recommend_exit_now", False)),
        timestamp=_opt_s(hd, "timestamp"), mode=_opt_s(hd, "mode"), spec_sha256=_opt_s(hd, "spec_sha256"),
        hardenings_applied=applied if isinstance(applied, int) and not isinstance(applied, bool) else None,
        verify_outcome=_opt_s(hd, "verify_outcome"),
    )
    mapping = {
        "blocked": LifecycleState.HARDEN_BLOCKED, "stale": LifecycleState.HARDEN_STALE,
        "unhardened": LifecycleState.UNHARDENED, "ready": LifecycleState.READY,
    }
    return mapping.get(info.state, LifecycleState.UNHARDENED), info


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _classify_all_terminal(
    claim_unreadable: bool, has_claim: bool, l_st: str, ld: dict[str, Any] | None,
    f_st: str, fd: dict[str, Any] | None, warnings: list[str],
) -> tuple[LifecycleState, str | None]:
    finish_done = False
    if f_st == "valid" and fd is not None:
        if "finished_at" in fd:
            finish_done = _is_nonempty_str(fd["finished_at"])
            if not finish_done:
                warnings.append("finish.json: 'finished_at' must be a non-empty string")
    land_landed = l_st == "valid" and (ld or {}).get("state") == "landed"
    land_has_base, land_malformed = False, False
    if l_st == "valid" and ld is not None and "landed_base" in ld:
        if _is_nonempty_str(ld["landed_base"]):
            land_has_base = True
        else:
            land_malformed = True
            warnings.append("land.json: 'landed_base' must be a non-empty string")
    case_a = not claim_unreadable and not has_claim and l_st == "absent" and (f_st == "absent" or finish_done)
    case_b = (
        not claim_unreadable and not land_malformed and land_landed
        and (finish_done if (land_has_base or f_st != "absent") else True)
    )
    return (LifecycleState.CLOSED, "all_sessions_terminal") if (case_a or case_b) else (LifecycleState.NEEDS_CLOSEOUT, None)


def _read_plan_state_sidecars(
    copy: DiscoveredCopy, warnings: list[str],
) -> tuple[str, dict[str, Any] | None, str, dict[str, Any] | None, str, dict[str, Any] | None]:
    if not copy.common_dir:
        return "absent", None, "absent", None, "absent", None
    ps = Path(copy.common_dir) / "plan-state" / copy.slug
    sw_st, sw, sw_err = read_json_with_bak(ps / "worktree.json")
    l_st, ld, l_err = read_json_dict(ps / "land.json")
    f_st, fd, f_err = read_json_dict(ps / "finish.json")
    warnings.extend(e for e in (sw_err, l_err, f_err) if e)
    return sw_st, sw, l_st, ld, f_st, fd


def _resolve_lifecycle(
    plan_dir: Path, primary_plan_dir: str | None, spec: dict[str, Any] | None,
    statuses: Mapping[str, str], total_s: int, done_s: int, halt_set: bool, lock_active: bool,
    sidecars: Mapping[str, Any], warnings: list[str],
) -> tuple[LifecycleState, HardeningInfo | None, bool, str | None]:
    marker = _find_close_marker(plan_dir, primary_plan_dir)
    if marker is not None:
        return LifecycleState.CLOSED, None, False, marker
    lw, sw, rs = sidecars["local_wt"], sidecars["shared_wt"], sidecars["run_state"]
    if bool(lw and lw.get("retired")) or bool(rs and rs.get("retired")) or bool(sw and sw.get("state") == "abandoned"):
        return LifecycleState.CLOSED, None, False, "retired"
    if _is_primary_retired(plan_dir, primary_plan_dir):
        return LifecycleState.CLOSED, None, False, "primary:retired"
    if total_s > 0 and done_s == total_s:
        claim_unreadable = sidecars["lw_status"] == "unreadable" or sidecars["sw_status"] == "unreadable"
        has_claim = (not claim_unreadable) and (sidecars["lw_status"] == "valid" or sidecars["sw_status"] == "valid")
        st, reason = _classify_all_terminal(
            claim_unreadable, has_claim, sidecars["l_st"], sidecars["ld"], sidecars["f_st"], sidecars["fd"], warnings,
        )
        if st == LifecycleState.NEEDS_CLOSEOUT or not halt_set:
            return st, None, False, reason
    in_flight = any(st in _ACTIVE_SESSIONS for st in statuses.values()) or (0 < done_s < total_s) or halt_set or lock_active
    h_state, hardening = _eval_hardening(plan_dir, spec, warnings)
    return (LifecycleState.IN_FLIGHT, hardening, h_state == LifecycleState.HARDEN_STALE, None) if in_flight else (
        h_state, hardening, False, None
    )


def _newest_mtime_ns(plan_dir: Path) -> int:
    best = 0
    for name in ("run_state.json", "PLAN.html"):
        try:
            best = max(best, os.stat(plan_dir / name).st_mtime_ns)
        except OSError:
            continue
    return best


def _read_and_build_copy(copy: DiscoveredCopy, primary_plan_dir: str | None, *, now: datetime | None = None) -> PlanRecord:
    plan_dir, warnings = Path(copy.plan_dir), []
    m_st, manifest, m_err = read_json_dict(plan_dir / "manifest.json")
    s_st, spec, s_err = read_json_dict(plan_dir / "spec.json")
    rs_st, run_state, rs_err = read_json_dict(plan_dir / "run_state.json")
    lw_st, local_wt, lw_err = read_json_with_bak(plan_dir / "_plan_worktree.json")
    warnings.extend(e for e in (m_err, s_err, rs_err, lw_err) if e)
    sw_st, shared_wt, l_st, ld, f_st, fd = _read_plan_state_sidecars(copy, warnings)

    statuses, total_s, done_s = _read_session_statuses(plan_dir, manifest if m_st == "valid" else None, warnings)
    target_repos, depends_on, rel_unreadable = _extract_relations(s_st, spec, manifest, warnings)
    meta = spec if s_st == "valid" and spec else (manifest or {})
    touches = _extract_touches(meta, warnings)
    halt_set = _extract_halt_set(run_state if rs_st == "valid" else None, warnings)
    lock_info = evaluate_lock_holder(plan_dir, now=now)
    sidecars = {"lw_status": lw_st, "local_wt": local_wt, "sw_status": sw_st, "shared_wt": shared_wt,
                "run_state": run_state, "l_st": l_st, "ld": ld, "f_st": f_st, "fd": fd}
    state, hardening, stale_warn, close_reason = _resolve_lifecycle(
        plan_dir, primary_plan_dir, spec if s_st == "valid" else None,
        statuses, total_s, done_s, halt_set, lock_info is not None, sidecars, warnings,
    )
    iso_path = next((r["path"] for r in (shared_wt, local_wt) if isinstance(r, dict) and isinstance(r.get("path"), str) and r["path"].strip()), None)
    return PlanRecord(
        slug=copy.slug, plan_dir=copy.plan_dir, canonical_primary_repo_root=copy.canonical_primary_repo_root,
        repo_id=copy.repo_id, lifecycle_state=state, title=_opt_str_default(meta, "title"),
        priority=_opt_str_default(meta, "priority", "P2"), created=_opt_str_default(meta, "created"),
        total_sessions=total_s, done_sessions=done_s, session_statuses=statuses, touches=touches,
        target_repos=target_repos, depends_on_plans=depends_on, worktree_name=copy.worktree_name,
        verified_target_roots=(verified_target_roots(spec, manifest)
                               if state == LifecycleState.READY and hardening and hardening.source == "spec"
                               and hardening.spec_sha256 and spec and manifest else []),
        primary_plan_dir=primary_plan_dir, isolated_worktree_path=iso_path, copy_paths=[copy.plan_dir],
        common_dir=copy.common_dir, harden_stale_warning=stale_warn, relations_unreadable=rel_unreadable,
        hardening=hardening, land=_build_land_info(l_st, ld, f_st, fd), close_reason=close_reason,
        warnings=warnings, mtime_ns=_newest_mtime_ns(plan_dir),
        lock_active=(lock_info is not None), lock_info=lock_info, halt_set=halt_set,
    )


def _try_cache_hit(copy: DiscoveredCopy, sig: dict[str, Any], cache_entries: Mapping[str, Any], *, now: datetime | None = None) -> PlanRecord | None:
    cached = cache_entries.get(copy.plan_dir)
    if not isinstance(cached, dict) or cached.get("sig") != sig or not isinstance(cached.get("record"), Mapping):
        return None
    if cached["record"].get("target_repos") and "verified_target_roots" not in cached["record"]:
        return None
    try:
        record = PlanRecord.from_dict(cached["record"])
    except (KeyError, ValueError, TypeError):
        return None
    if record.lifecycle_state not in (LifecycleState.CLOSED, LifecycleState.NEEDS_CLOSEOUT):
        if sig.get(str(Path(copy.plan_dir) / ".lock")) != _ABSENT or record.lock_active:
            live_lock = evaluate_lock_holder(Path(copy.plan_dir), now=now)
            if (live_lock is not None) != record.lock_active:
                return None
            record.lock_info = live_lock
    return record


def collect_plan_copy(
    copy: DiscoveredCopy, primary_plan_dir: str | None, cache_entries: dict[str, Any], *, now: datetime | None = None,
) -> tuple[PlanRecord, bool]:
    """Collect one plan copy with stat-signature caching and tear-proof retry."""
    sig_before = build_signature(copy, primary_plan_dir)
    hit = _try_cache_hit(copy, sig_before, cache_entries, now=now)
    if hit is not None:
        return hit, False
    for attempt in range(2):
        before = sig_before if attempt == 0 else build_signature(copy, primary_plan_dir)
        record = _read_and_build_copy(copy, primary_plan_dir, now=now)
        after = build_signature(copy, primary_plan_dir)
        if before == after:
            cache_entries[copy.plan_dir] = {"sig": after, "record": record.to_dict()}
            return record, False
    cache_entries.pop(copy.plan_dir, None)
    record.warnings.append("sidecar stat signature changed twice during collection; result left uncached")
    return record, True


def _state_group_rank(state: LifecycleState) -> int:
    if state == LifecycleState.IN_FLIGHT:
        return 0
    if state == LifecycleState.NEEDS_CLOSEOUT:
        return 1
    if state == LifecycleState.CLOSED:
        return 2
    return 3


def _rank_group_records(group: PlanGroup, records: list[tuple[DiscoveredCopy, PlanRecord]]) -> PlanRecord:
    primary_rec = next((r for c, r in records if c.is_primary), None)
    isolated_paths = {
        os.path.realpath(r.isolated_worktree_path)
        for _, r in records
        if r.isolated_worktree_path
    }

    def _sort_key(pair: tuple[DiscoveredCopy, PlanRecord]) -> tuple[int, int, int, int, str]:
        copy, rec = pair
        stale_unassoc = (
            1
            if (
                primary_rec is not None
                and not copy.is_primary
                and not is_associated_linked_copy(copy, rec, isolated_paths)
            )
            else 0
        )
        return (stale_unassoc, _state_group_rank(rec.lifecycle_state), -rec.mtime_ns, 0 if copy.is_primary else 1, copy.plan_dir)

    records.sort(key=_sort_key)
    winning_copy, winner = records[0]
    winner.copy_paths = sorted(c.plan_dir for c in group.copies)
    winner.primary_plan_dir = group.primary_plan_dir
    winner.worktree_name = winning_copy.worktree_name
    return winner


def collect_board(
    roots: Sequence[str] | None = None,
    *,
    config_path: Path | None = None,
    cache_path: Path | None = None,
    now: datetime | None = None,
    held_lock: CacheLockToken | None = None,
) -> BoardSnapshot:
    """Discover repos and plans across roots and collect a cached 7-state snapshot."""
    effective_cache = DEFAULT_CACHE_PATH if cache_path is None else Path(cache_path).expanduser()
    eff_config = _discover.DEFAULT_CONFIG_PATH if config_path is None else Path(config_path).expanduser()
    roots_key = [os.path.realpath(os.path.expanduser(r)) for r in roots] if roots is not None else None
    scheduling_unsafe, plans = False, []
    lock_cm: contextlib.AbstractContextManager[Any] = (
        contextlib.nullcontext(held_lock) if is_held_lock(held_lock, effective_cache) else cache_lock(effective_cache)
    )
    with lock_cm:
        fast_hit = try_fast_board_hit(effective_cache, roots_key, eff_config, now)
        if fast_hit is not None:
            return fast_hit
        repos, groups, diagnostics, checkout_roots, pre_dir_sigs = discover_workspace_with_inventory(
            roots=roots, config_path=config_path,
        )
        pre_plan_dirs, pre_file_sigs = build_fast_board_sigs(
            roots, eff_config, repos, groups, checkout_roots=checkout_roots,
        )
        for d, tok in pre_plan_dirs.items():
            pre_dir_sigs.setdefault(d, tok)
        cache_entries, cache_diags = load_cache_entries(effective_cache)
        diagnostics.extend(cache_diags)
        for group in groups:
            collected: list[tuple[DiscoveredCopy, PlanRecord]] = []
            for copy in group.copies:
                rec, copy_unsafe = collect_plan_copy(copy, group.primary_plan_dir, cache_entries, now=now)
                if copy_unsafe:
                    scheduling_unsafe = True
                    diagnostics.append(f"{copy.repo_id}/{copy.slug}: sidecar changed twice during collection (uncached)")
                collected.append((copy, rec))
            winner = _rank_group_records(group, collected)
            if winner.relations_unreadable and winner.lifecycle_state != LifecycleState.CLOSED:
                scheduling_unsafe = True
                diagnostics.append(f"{winner.repo_id}/{winner.slug}: spec.json unreadable; relations unavailable")
            plans.append(winner)
        save_cache_entries(effective_cache, cache_entries)
        cur_now = now if now is not None else datetime.now(timezone.utc)
        snap = BoardSnapshot(
            generated_at=cur_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            repos=repos, plans=plans, waves=[], conflicts=[],
            diagnostics=diagnostics, scheduling_unsafe=scheduling_unsafe,
        )
        if not scheduling_unsafe:
            from .waves import compute_schedule

            dir_sigs, file_sigs = build_fast_board_sigs(
                roots, eff_config, repos, groups, plans, checkout_roots=checkout_roots,
            )
            sigs_stable = dir_sigs == pre_dir_sigs and all(pre_file_sigs.get(fp) == tok for fp, tok in file_sigs.items())
            if sigs_stable:
                snap_dict = snap.to_dict()
                sched_json = to_deterministic_json(compute_schedule(snap, config_path=eff_config).snapshot)
                save_fast_board_snapshot(effective_cache, roots_key, eff_config, dir_sigs, file_sigs, snap_dict, sched_json)
            else:
                remove_fast_board_snapshot(effective_cache)
        else:
            remove_fast_board_snapshot(effective_cache)
        return snap
