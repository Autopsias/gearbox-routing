"""Git/land reconciler for Plan Board (HYG-01).

Classifies ``NEEDS_CLOSEOUT`` plans into ``merged_zombie``, ``unmerged_parked``,
or ``stale_abandoned`` using real Git ancestry, historical patch proofs, and
current-content merge-tree checks. Integration results may be cached in
``~/.gearbox-state/plan-board/cache.json`` keyed by ``(base_ref_sha, sorted candidate
commit IDs)`` while worktree dirty checks are always read fresh.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any

from ._git_ops import (
    branch_to_full_ref, is_git_repo, list_worktrees_with_branches, resolve_branch_tips,
    rev_parse_commit_status, rev_parse_tree, symbolic_ref, verify_tip_integrated,
    worktree_head_sha, worktree_status_dirty,
)
from ._io_cache import (
    cache_lock, load_cache_entries, read_json_dict, read_json_with_bak, save_cache_entries,
)
from .collect import DEFAULT_CACHE_PATH
from .discover import resolve_common_dir
from .model import BoardSnapshot, LifecycleState, PlanRecord, _RecordMixin

STALE_DAYS = 14.0
_RECONCILE_CACHE_NS = "__reconcile__"


@dataclass
class ReconcileResult(_RecordMixin):
    """Structured Git reconciliation result for a single plan."""

    classification: str
    integrated: bool
    base_ref: str | None = None
    base_sha: str | None = None
    candidate_tips: list[dict[str, Any]] = field(default_factory=list)
    dirty_worktrees: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    incomplete_evidence: bool = False
    non_git_repo: bool = False
    cached: bool = False


@dataclass
class _SidecarBundle:
    land: dict[str, Any] | None
    worktree_shared: dict[str, Any] | None
    worktree_locals: list[dict[str, Any]]
    incomplete: bool
    reasons: list[str]


def _plan_age_days(plan: PlanRecord, now: datetime) -> float:
    if plan.mtime_ns > 0:
        return max(0.0, (now.timestamp() - plan.mtime_ns / 1_000_000_000.0) / 86400.0)
    for raw in (plan.land.updated_at if plan.land else None, plan.created):
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            return max(0.0, (now - dt).total_seconds() / 86400.0)
        except ValueError:
            continue
    try:
        return max(0.0, (now.timestamp() - os.stat(plan.plan_dir).st_mtime) / 86400.0)
    except OSError:
        return 0.0


def _read_shared_sidecars(plan: PlanRecord) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool, list[str]]:
    if not plan.common_dir:
        return None, None, False, []
    ps = Path(plan.common_dir) / "plan-state" / plan.slug
    l_st, l_d, l_err = read_json_dict(ps / "land.json")
    sw_st, sw_d, sw_err = read_json_with_bak(ps / "worktree.json")
    reasons = [e for e in (l_err, sw_err) if e]
    incomplete = (l_st == "unreadable") or (sw_st == "unreadable")
    return (l_d if l_st == "valid" else None), (sw_d if sw_st == "valid" else None), incomplete, reasons


def _is_valid_candidate_branch(name: str) -> bool:
    cleaned = name.strip()
    if not cleaned or cleaned == "HEAD" or cleaned.endswith("/HEAD"):
        return False
    return not cleaned.startswith("refs/remotes/")


def _get_wt_list(repo: Path, memo: dict[str, Any] | None) -> list[tuple[str, str | None]] | None:
    wt_cache = memo.setdefault("wt_list", {}) if memo is not None else None
    repo_key = os.path.realpath(repo)
    if wt_cache is not None and repo_key in wt_cache:
        return wt_cache[repo_key]
    wt_list = list_worktrees_with_branches(repo)
    if wt_cache is not None:
        wt_cache[repo_key] = wt_list
    return wt_list


def _sidecar_applies_to_copy(
    plan: PlanRecord, real_dir: str, lw_d: Mapping[str, Any], wt_branches: Mapping[str, str | None],
) -> bool:
    if not plan.primary_plan_dir or Path(real_dir).parent.name != "_plans":
        return True
    wt_root = os.path.realpath(Path(real_dir).parents[1])
    if wt_root == os.path.realpath(plan.canonical_primary_repo_root):
        return True
    if plan.isolated_worktree_path and os.path.realpath(plan.isolated_worktree_path) == wt_root:
        return True
    for key in ("path", "worktree_path"):
        val = lw_d.get(key)
        if isinstance(val, str) and val.strip():
            return os.path.realpath(val.strip()) == wt_root
    actual_br = wt_branches.get(wt_root)
    br = lw_d.get("branch")
    return bool(
        actual_br and isinstance(br, str) and _is_valid_candidate_branch(br)
        and branch_to_full_ref(br.strip()) == actual_br
    )


def _read_sidecars(plan: PlanRecord, repo: Path, memo: dict[str, Any] | None = None) -> _SidecarBundle:
    land_data, wt_shared, incomplete, reasons = _read_shared_sidecars(plan)
    wt_branches = {wt_path: br for wt_path, br in (_get_wt_list(repo, memo) or ())}
    wt_locals: list[dict[str, Any]] = []
    seen_dirs: set[str] = set()
    for raw_dir in [plan.plan_dir, plan.primary_plan_dir, *plan.copy_paths]:
        if not raw_dir:
            continue
        real = os.path.realpath(raw_dir)
        if real in seen_dirs:
            continue
        seen_dirs.add(real)
        lw_st, lw_d, lw_err = read_json_with_bak(Path(real) / "_plan_worktree.json")
        if lw_st == "valid" and lw_d is not None:
            if _sidecar_applies_to_copy(plan, real, lw_d, wt_branches):
                wt_locals.append(lw_d)
        elif lw_st == "unreadable":
            incomplete = True
            reasons.append(lw_err or "_plan_worktree.json unreadable")
    return _SidecarBundle(land_data, wt_shared, wt_locals, incomplete, reasons)


def _norm_branch_name(name: str, remote: str | None = None) -> str:
    cleaned = name.strip()
    if cleaned.startswith("refs/heads/"):
        return cleaned[len("refs/heads/"):]
    if remote and cleaned.startswith(f"refs/remotes/{remote}/"):
        return cleaned[len(f"refs/remotes/{remote}/"):]
    if remote and cleaned.startswith(f"{remote}/"):
        return cleaned[len(f"{remote}/"):]
    return cleaned


def _extract_explicit_target(plan: PlanRecord, sidecars: _SidecarBundle) -> tuple[str | None, str | None, str | None]:
    land = sidecars.land or {}
    remote_raw = land.get("remote") or (plan.land.remote if plan.land else None)
    remote = remote_raw.strip() if isinstance(remote_raw, str) and remote_raw.strip() else None
    explicit: list[str] = []
    sources: list[Any] = [
        land.get("default_branch"), land.get("base_branch"),
        plan.land.default_branch if (plan.land and not sidecars.land) else None,
        plan.land.base_branch if (plan.land and not sidecars.land) else None,
        *(rec.get("default_branch") for rec in [sidecars.worktree_shared, *sidecars.worktree_locals] if isinstance(rec, Mapping)),
    ]
    for raw in sources:
        if isinstance(raw, str) and raw.strip():
            explicit.append(raw.strip())
    if not explicit:
        return None, remote, None
    normalized = {_norm_branch_name(v, remote) for v in explicit}
    if len(normalized) > 1:
        return None, remote, f"conflicting_base: {sorted(normalized)}"
    return explicit[0], remote, None


def _base_ref_candidates(repo: Path, target: str | None, remote: str | None) -> list[str]:
    if target is not None:
        if target.startswith("refs/"):
            return [target]
        if remote:
            return [f"refs/remotes/{remote}/{_norm_branch_name(target, remote)}"]
        cands = [f"refs/heads/{target}", f"refs/remotes/origin/{target}"]
        if "/" in target:
            cands.append(f"refs/remotes/{target}")
        return cands
    rem = remote or "origin"
    sym = symbolic_ref(repo, f"refs/remotes/{rem}/HEAD")
    cands = [sym] if sym else []
    if remote:
        cands.extend([f"refs/remotes/{rem}/main", f"refs/remotes/{rem}/master"])
    else:
        cands.extend(["refs/heads/main", "refs/heads/master", "refs/remotes/origin/main", "refs/remotes/origin/master"])
    return cands


def _resolve_base_ref(
    repo: Path,
    plan: PlanRecord,
    sidecars: _SidecarBundle,
    candidate_full_refs: set[str],
) -> tuple[str | None, str | None, str | None]:
    target, remote, conflict = _extract_explicit_target(plan, sidecars)
    if conflict is not None:
        return None, None, conflict
    for ref in _base_ref_candidates(repo, target, remote):
        st, sha, err = rev_parse_commit_status(repo, ref)
        if st == "error":
            return None, None, f"base_ref_probe_failed: {err}"
        if st != "ok" or sha is None:
            continue
        if ref in candidate_full_refs:
            return None, None, f"base_equals_candidate_branch: {ref}"
        return ref, sha, None
    if target is not None:
        return None, None, f"unresolved_base: {target} (remote={remote})"
    return None, None, "unresolved_base: no distinct default branch found"


def _candidate_branches(plan: PlanRecord, sidecars: _SidecarBundle) -> tuple[list[str], set[str]]:
    explicit: list[str] = [
        rec["branch"].strip()
        for rec in [sidecars.land, sidecars.worktree_shared, *sidecars.worktree_locals]
        if isinstance(rec, Mapping) and isinstance(rec.get("branch"), str) and _is_valid_candidate_branch(rec["branch"])
    ]
    if plan.land and plan.land.branch and not sidecars.land and _is_valid_candidate_branch(plan.land.branch):
        explicit.append(plan.land.branch.strip())
    explicit_refs = {branch_to_full_ref(n) for n in explicit}
    all_names: list[str] = []
    seen_refs: set[str] = set()
    for name in [f"plan/{plan.slug}", *explicit]:
        full_ref = branch_to_full_ref(name)
        if full_ref not in seen_refs:
            seen_refs.add(full_ref)
            all_names.append(name)
    return all_names, explicit_refs


def _dedupe_existing_dirs(paths: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in paths:
        if os.path.isdir(raw):
            real = os.path.realpath(raw)
            if real not in seen:
                seen.add(real)
                out.append(real)
    return out


def _has_local_wt_for_copy(cp: str, wt_root: str, actual_wt_branch: str | None) -> bool:
    st, data, _ = read_json_with_bak(Path(cp) / "_plan_worktree.json")
    if st != "valid" or not isinstance(data, Mapping):
        return False
    for key in ("path", "worktree_path"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            return os.path.realpath(val.strip()) == wt_root
    br = data.get("branch")
    return bool(isinstance(br, str) and br.strip() and actual_wt_branch and branch_to_full_ref(br.strip()) == actual_wt_branch)


def _collect_associated_worktrees(
    repo: Path, plan: PlanRecord, sidecars: _SidecarBundle,
    candidate_full_refs: set[str], memo: dict[str, Any] | None = None,
) -> tuple[list[str], bool]:
    raw_paths: list[str] = [plan.canonical_primary_repo_root]
    if plan.isolated_worktree_path:
        raw_paths.append(plan.isolated_worktree_path)
    raw_paths.extend(
        rec["path"].strip()
        for rec in [sidecars.worktree_shared, *sidecars.worktree_locals]
        if isinstance(rec, Mapping) and isinstance(rec.get("path"), str) and rec["path"].strip()
    )
    wt_list = _get_wt_list(repo, memo)
    wt_branches = {wt_path: br for wt_path, br in (wt_list or ())}
    if wt_list:
        raw_paths.extend(wt_path for wt_path, br in wt_list if br and br in candidate_full_refs)
    primary_real = os.path.realpath(plan.canonical_primary_repo_root)
    for cp in [plan.plan_dir, *plan.copy_paths]:
        if not cp or Path(cp).parent.name != "_plans":
            continue
        wt_root = os.path.realpath(Path(cp).parents[1])
        if wt_root != primary_real and (not plan.primary_plan_dir or _has_local_wt_for_copy(cp, wt_root, wt_branches.get(wt_root))):
            raw_paths.append(wt_root)
    return _dedupe_existing_dirs(raw_paths), wt_list is None


def _collect_fork_hints(sidecars: _SidecarBundle) -> list[str]:
    hints: list[str] = []
    for rec in [*sidecars.worktree_locals, sidecars.worktree_shared]:
        if isinstance(rec, Mapping):
            for key in ("base_sha", "base_ref"):
                val = rec.get(key)
                if isinstance(val, str) and val.strip() and val.strip() not in hints:
                    hints.append(val.strip())
    return hints


def _read_integration_cache(cache_path: Path, key: str) -> dict[str, Any] | None:
    with cache_lock(cache_path):
        entries, _ = load_cache_entries(cache_path)
    ns = entries.get(_RECONCILE_CACHE_NS)
    return dict(ns[key]) if isinstance(ns, dict) and isinstance(ns.get(key), dict) else None


def _write_integration_cache(cache_path: Path, key: str, value: dict[str, Any]) -> None:
    with cache_lock(cache_path):
        entries, _ = load_cache_entries(cache_path)
        ns = entries.get(_RECONCILE_CACHE_NS)
        if not isinstance(ns, dict):
            ns = {}
            entries[_RECONCILE_CACHE_NS] = ns
        ns[key] = value
        save_cache_entries(cache_path, entries)


def _probe_worktree(wt: str, memo: dict[str, Any] | None) -> tuple[str | None, str | None, str | None, bool | None, str | None]:
    cache = memo.setdefault("wt_probe", {}) if memo is not None else None
    if cache is not None and wt in cache:
        return cache[wt]
    head_sha, head_err = worktree_head_sha(wt)
    sym = symbolic_ref(wt, "HEAD") if head_sha is not None else None
    is_dirty, dirty_detail = worktree_status_dirty(wt)
    res = (head_sha, head_err, sym, is_dirty, dirty_detail)
    if cache is not None:
        cache[wt] = res
    return res


def _check_worktrees(
    worktrees: Sequence[str], primary_root: str, base_full_ref: str, base_sha: str, memo: dict[str, Any] | None = None,
) -> tuple[list[tuple[str, str, str]], list[str], bool, list[str]]:
    extra_tips, dirty, incomplete, reasons = [], [], False, []
    for wt in worktrees:
        head_sha, head_err, sym, is_dirty, dirty_detail = _probe_worktree(wt, memo)
        if head_sha is None:
            incomplete = True
            reasons.append(f"unresolvable_head: {head_err}")
        elif wt != primary_root and sym != base_full_ref:
            extra_tips.append((f"worktree:{wt}:HEAD", sym or "HEAD(detached)", head_sha))
        elif wt == primary_root and sym is None and head_sha != base_sha:
            extra_tips.append((f"worktree:{wt}:HEAD", "HEAD(detached)", head_sha))
        if is_dirty is True and dirty_detail:
            dirty.append(dirty_detail)
        elif is_dirty is None:
            incomplete = True
            reasons.append(f"worktree_status_failed: {dirty_detail}")
    return extra_tips, dirty, incomplete, reasons


def _evaluate_tips(
    repo: Path, base_sha: str, tip_specs: Sequence[tuple[str, str, str]], fork_hints: Sequence[str],
    cache_path: Path, *, bypass_cache: bool, memo: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], bool, bool, list[str], bool]:
    unique_shas = sorted({sha for _, _, sha in tip_specs})
    cache_key = f"{base_sha}:{','.join(unique_shas)}"
    cached_val = None if bypass_cache else _read_integration_cache(cache_path, cache_key)
    cached_by_sha = cached_val.get("tips") if isinstance(cached_val, dict) else None

    repo_key = os.path.realpath(repo)
    bt_cache = memo.setdefault("base_tree", {}) if memo is not None else None
    bt_key = (repo_key, base_sha)
    if bt_cache is not None and bt_key in bt_cache:
        base_tree = bt_cache[bt_key]
    else:
        base_tree = rev_parse_tree(repo, base_sha)
        if bt_cache is not None:
            bt_cache[bt_key] = base_tree
    if base_tree is None:
        return [], False, True, ["base_tree_probe_failed"], False

    used_cache = isinstance(cached_by_sha, dict)
    by_sha: dict[str, dict[str, Any]] = dict(cached_by_sha) if isinstance(cached_by_sha, dict) else {}
    tip_cache = memo.setdefault("tip_res", {}) if memo is not None else None
    fh_key = tuple(fork_hints)
    if not used_cache:
        for sha in unique_shas:
            t_key = (repo_key, base_sha, sha, fh_key)
            if tip_cache is not None and t_key in tip_cache:
                by_sha[sha] = tip_cache[t_key]
            else:
                ok, inc, detail = verify_tip_integrated(repo, base_sha, base_tree, sha, fork_hints)
                val = {"integrated": ok, "incomplete": inc, "detail": detail}
                by_sha[sha] = val
                if tip_cache is not None:
                    tip_cache[t_key] = val
        if not bypass_cache and not any(v["incomplete"] for v in by_sha.values()):
            _write_integration_cache(cache_path, cache_key, {"tips": by_sha})

    records, all_ok, any_inc, reasons = [], True, False, []
    for label, ref, sha in tip_specs:
        entry = by_sha[sha]
        records.append({
            "label": label, "ref": ref, "sha": sha,
            "integrated": bool(entry["integrated"]), "incomplete": bool(entry["incomplete"]),
            "detail": str(entry["detail"]),
        })
        if entry["incomplete"] or not entry["integrated"]:
            all_ok = False
            any_inc = any_inc or bool(entry["incomplete"])
            reasons.append(f"{label} ({sha[:12]}): {entry['detail']}")
    return records, all_ok, any_inc, reasons, used_cache


def reconcile_plan(
    plan: PlanRecord, *, cache_path: Path | None = None, bypass_cache: bool = False,
    now: datetime | None = None, _memo: dict[str, Any] | None = None,
) -> ReconcileResult:
    """Reconcile one plan against Git and return its classification and evidence."""
    age_days = _plan_age_days(plan, now or datetime.now(timezone.utc))
    repo = Path(plan.canonical_primary_repo_root)
    if plan.common_dir is None and resolve_common_dir(repo) is None and not is_git_repo(repo):
        cls = "stale_abandoned" if age_days > STALE_DAYS else "unmerged_parked"
        return ReconcileResult(
            classification=cls, integrated=False, notes=["non_git_repo"],
            reasons=["non_git_repo: git reconciliation unavailable"], non_git_repo=True,
        )

    sidecars = _read_sidecars(plan, repo, _memo)
    branch_names, explicit_refs = _candidate_branches(plan, sidecars)
    cand_refs = {branch_to_full_ref(n) for n in branch_names}
    base_ref, base_sha, base_err = _resolve_base_ref(repo, plan, sidecars, cand_refs)
    if base_err is not None or base_ref is None or base_sha is None:
        return ReconcileResult(
            classification="unmerged_parked", integrated=False,
            reasons=[*sidecars.reasons, base_err or "unresolved_base"], incomplete_evidence=True,
        )

    worktrees, wt_failed = _collect_associated_worktrees(repo, plan, sidecars, cand_refs, _memo)
    tip_specs, br_inc, br_reasons = resolve_branch_tips(repo, branch_names, explicit_refs)
    wt_tips, dirty_wts, wt_inc, wt_reasons = _check_worktrees(
        worktrees, os.path.realpath(repo), base_ref, base_sha, _memo,
    )
    tip_specs.extend(wt_tips)
    incomplete = sidecars.incomplete or wt_failed or br_inc or wt_inc
    reasons = [
        *sidecars.reasons, *br_reasons, *wt_reasons,
        *(["git worktree list failed"] if wt_failed else []),
    ]

    if not tip_specs:
        cls = "stale_abandoned" if (age_days > STALE_DAYS and not dirty_wts and not incomplete) else "unmerged_parked"
        return ReconcileResult(
            classification=cls, integrated=False, base_ref=base_ref, base_sha=base_sha,
            dirty_worktrees=dirty_wts, notes=["missing_branch"],
            reasons=[*reasons, "missing_branch: no live branch or verifiable tip found"],
            incomplete_evidence=incomplete,
        )

    eff_cache = DEFAULT_CACHE_PATH if cache_path is None else Path(cache_path).expanduser()
    tip_records, all_ok, tips_inc, tip_reasons, used_cache = _evaluate_tips(
        repo, base_sha, tip_specs, _collect_fork_hints(sidecars), eff_cache, bypass_cache=bypass_cache, memo=_memo,
    )
    incomplete = incomplete or tips_inc
    reasons.extend(tip_reasons)
    reasons.extend(f"dirty_worktree: {d}" for d in dirty_wts)
    integrated = all_ok and not incomplete and not dirty_wts
    return ReconcileResult(
        classification="merged_zombie" if integrated else "unmerged_parked",
        integrated=integrated, base_ref=base_ref, base_sha=base_sha,
        candidate_tips=tip_records, dirty_worktrees=dirty_wts,
        reasons=reasons, incomplete_evidence=incomplete, cached=used_cache,
    )


def reconcile_board(
    snapshot: BoardSnapshot, *, cache_path: Path | None = None, bypass_cache: bool = False, now: datetime | None = None,
) -> dict[str, ReconcileResult]:
    """Reconcile every ``NEEDS_CLOSEOUT`` plan in ``snapshot`` keyed by ``plan_dir``."""
    memo: dict[str, Any] = {}
    return {
        plan.plan_dir: reconcile_plan(plan, cache_path=cache_path, bypass_cache=bypass_cache, now=now, _memo=memo)
        for plan in snapshot.plans
        if plan.lifecycle_state == LifecycleState.NEEDS_CLOSEOUT
    }
