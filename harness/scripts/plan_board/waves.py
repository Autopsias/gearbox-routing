"""Cross-plan conflict graph, dependency resolution, cycle detection, and wave scheduler."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import heapq
import os
from pathlib import Path
import re

from .discover import load_board_config, normalize_repo_id
from .model import BoardSnapshot, ConflictEdge, LifecycleState, PlanRecord, RepoInfo, WaveGroup
from .touches import NormalizedTouch, find_overlapping_touches, parse_touches

_PRIORITY_RE = re.compile(r"^p(\d+)$", re.IGNORECASE)
_WORD_PRIORITY: dict[str, int] = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_HARDEN_STATES = frozenset({LifecycleState.HARDEN_BLOCKED, LifecycleState.HARDEN_STALE, LifecycleState.UNHARDENED})

__all__ = ["ScheduleResult", "compute_schedule", "plan_key", "schedule_board", "tie_break_key"]


@dataclass
class ScheduleResult:
    """Complete lane and wave schedule derived from a ``BoardSnapshot``."""

    snapshot: BoardSnapshot
    in_flight: list[str] = field(default_factory=list)
    waves: list[WaveGroup] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    blocked_reasons: dict[str, list[str]] = field(default_factory=dict)
    harden_unblock: list[str] = field(default_factory=list)
    closeout: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    conflicts: list[ConflictEdge] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    cycles: list[list[str]] = field(default_factory=list)
    scheduling_unsafe: bool = False


@dataclass(frozen=True)
class _RepoIndex:
    by_root: dict[str, RepoInfo]
    by_id: dict[str, list[RepoInfo]]
    aliases: dict[str, str]
    lower_aliases: dict[str, str]
    dup_ids: frozenset[str]

    def resolve(self, raw_ref: str) -> list[RepoInfo]:
        ref = raw_ref.strip()
        if not ref:
            return []
        mapped = self.aliases.get(ref.lower(), ref)
        for cand in (ref, mapped):
            stripped = cand.rstrip("/\\")
            if stripped in self.by_root:
                return [self.by_root[stripped]]
            if "/" in stripped or stripped.startswith("~"):
                real = os.path.realpath(os.path.expanduser(stripped))
                if real in self.by_root:
                    return [self.by_root[real]]
        return list(self.by_id.get(normalize_repo_id(mapped, self.lower_aliases), ()))

    def display_plan(self, plan: PlanRecord) -> str:
        if plan.repo_id.strip().lower() in self.dup_ids:
            return f"{plan.repo_id}[{plan.canonical_primary_repo_root}]/{plan.slug}"
        return f"{plan.repo_id}/{plan.slug}"

    def repo_label(self, root: str) -> str:
        repo = self.by_root.get(root)
        if repo is None:
            return root
        return f"{repo.repo_id}[{root}]" if repo.repo_id.strip().lower() in self.dup_ids else repo.repo_id


def plan_key(plan: PlanRecord) -> str:
    """Return canonical globally unique plan key ``<canonical_primary_repo_root>::<slug>``."""
    if not plan.canonical_primary_repo_root:
        raise ValueError(f"Plan '{plan.slug}' is missing canonical_primary_repo_root")
    return f"{plan.canonical_primary_repo_root}::{plan.slug}"


def tie_break_key(plan: PlanRecord, aliases: Mapping[str, str] | None = None) -> tuple[int, str, int, str, str, str, str]:
    """Deterministic tie-break tuple ``(priority, sessions, date, slug, repo_id, root)``."""
    text = plan.priority.strip()
    m = _PRIORITY_RE.match(text)
    p_rank = int(m.group(1)) if m else _WORD_PRIORITY.get(text.lower(), 99)
    return (
        p_rank, text.upper(), int(plan.total_sessions), plan.created.strip() or "9999-99-99",
        plan.slug, normalize_repo_id(plan.repo_id, aliases), plan.canonical_primary_repo_root,
    )


def _load_aliases(config_path: Path | None, repo_aliases: Mapping[str, str] | None) -> tuple[dict[str, str], list[str]]:
    config, diags = load_board_config(config_path)
    raw = config.get("repo_aliases") if isinstance(config.get("repo_aliases"), Mapping) else config.get("aliases")
    aliases = {
        str(k).strip().lower(): str(v).strip()
        for k, v in (raw.items() if isinstance(raw, Mapping) else ())
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
    }
    for k, v in (repo_aliases or {}).items():
        if k.strip() and v.strip():
            aliases[k.strip().lower()] = v.strip()
    return aliases, diags


def _build_repo_index(snapshot: BoardSnapshot, aliases: dict[str, str]) -> _RepoIndex:
    by_root = {r.canonical_primary_repo_root: r for r in snapshot.repos}
    for plan in snapshot.plans:
        root = plan.canonical_primary_repo_root
        if not root:
            raise ValueError(f"Plan '{plan.slug}' is missing canonical_primary_repo_root")
        by_root.setdefault(root, RepoInfo(canonical_primary_repo_root=root, repo_id=plan.repo_id))
    lower_aliases = {k: v.lower() for k, v in aliases.items()}
    by_id: dict[str, list[RepoInfo]] = {}
    for root in sorted(by_root):
        repo = by_root[root]
        for key in {
            repo.repo_id.strip().lower(),
            normalize_repo_id(repo.repo_id, lower_aliases),
            normalize_repo_id(repo.canonical_primary_repo_root, lower_aliases),
        }:
            by_id.setdefault(key, []).append(repo)
    for repos in by_id.values():
        repos.sort(key=lambda r: r.canonical_primary_repo_root)
    return _RepoIndex(by_root, by_id, aliases, lower_aliases, frozenset(k for k, v in by_id.items() if len(v) > 1))


def _proven_duplicate(plan: PlanRecord, matches: list[RepoInfo]) -> bool:
    if plan.lifecycle_state != LifecycleState.READY or not plan.verified_target_roots:
        return False
    roots = {m.canonical_primary_repo_root for m in matches}
    permitted = {os.path.expanduser(r.rstrip("/")) for r in plan.verified_target_roots} & roots
    paths = [os.path.expanduser(t.pattern) for t in parse_touches(plan.touches, plan.repo_id)]
    touched = {r for r in roots if any(p == r or p.startswith(r + "/") for p in paths)}
    return len(permitted) == 1 and touched == permitted


def _resolve_target_repos(
    plans: Sequence[PlanRecord], ridx: _RepoIndex,
) -> tuple[dict[str, set[str]], dict[str, list[str]], list[str], list[str]]:
    resolved: dict[str, set[str]] = {}
    blockers: dict[str, list[str]] = {}
    diags: list[str] = []
    in_flight_unknown: list[str] = []
    for plan in plans:
        key = plan_key(plan)
        resolved[key] = set()
        if plan.lifecycle_state == LifecycleState.CLOSED:
            continue
        disp = ridx.display_plan(plan)
        if plan.relations_unreadable:
            msg = f"relations_unreadable: {disp} spec.json unreadable"
            diags.append(msg)
            blockers.setdefault(key, []).append(msg)
        for raw_ref in plan.target_repos or ():
            if not raw_ref.strip():
                continue
            matches = ridx.resolve(raw_ref)
            if len(matches) == 1:
                resolved[key].add(matches[0].canonical_primary_repo_root)
            elif matches and _proven_duplicate(plan, matches):
                # Scheduling only. Reserve every namesake so no conflict disappears.
                resolved[key].update(m.canonical_primary_repo_root for m in matches)
            elif not matches:
                msg = f"unknown_target_repo: {disp} references unknown target repo '{raw_ref}'"
                diags.append(msg)
                if plan.lifecycle_state == LifecycleState.IN_FLIGHT:
                    in_flight_unknown.append(f"waits on in-flight {disp} (unknown_target_repo '{raw_ref}')")
                else:
                    blockers.setdefault(key, []).append(msg)
            else:
                roots = ", ".join(r.canonical_primary_repo_root for r in matches)
                msg = f"ambiguous_target_repo: {disp} target repo '{raw_ref}' matches multiple repos: {roots}"
                diags.append(msg)
                if plan.lifecycle_state == LifecycleState.IN_FLIGHT:
                    resolved[key].update(m.canonical_primary_repo_root for m in matches)
                else:
                    blockers.setdefault(key, []).append(msg)
    return resolved, blockers, diags, in_flight_unknown


def _resolve_single_dep(
    plan: PlanRecord, raw_dep: str, by_root_slug: Mapping[tuple[str, str], PlanRecord],
    by_slug: Mapping[str, list[PlanRecord]], ridx: _RepoIndex,
) -> tuple[PlanRecord | None, str | None]:
    disp, dep = ridx.display_plan(plan), raw_dep.strip()
    if "/" in dep:
        repo_part, slug_part = dep.rsplit("/", 1)
        matches = ridx.resolve(repo_part)
        if not matches:
            return None, f"missing_dependency: {disp} depends on '{dep}' (unknown repo '{repo_part}')"
        if len(matches) > 1:
            roots = ", ".join(r.canonical_primary_repo_root for r in matches)
            return None, f"ambiguous_dependency: {disp} dependency '{dep}' matches multiple repos: {roots}"
        target = by_root_slug.get((matches[0].canonical_primary_repo_root, slug_part))
        return (target, None) if target is not None else (None, f"missing_dependency: {disp} depends on '{dep}' (plan not found)")
    same_repo = by_root_slug.get((plan.canonical_primary_repo_root, dep))
    if same_repo is not None:
        return same_repo, None
    cands = by_slug.get(dep, [])
    if not cands:
        return None, f"missing_dependency: {disp} depends on '{dep}' (plan not found)"
    if len(cands) == 1:
        return cands[0], None
    names = sorted(ridx.display_plan(c) for c in cands)
    return None, f"ambiguous_dependency: {disp} dependency '{dep}' matches multiple plans: {', '.join(names)}"


def _resolve_dependencies(
    plans: Sequence[PlanRecord], ridx: _RepoIndex,
) -> tuple[dict[str, list[str]], list[ConflictEdge], dict[str, list[str]], list[str]]:
    by_root_slug = {(p.canonical_primary_repo_root, p.slug): p for p in plans}
    by_slug: dict[str, list[PlanRecord]] = {}
    for p in plans:
        by_slug.setdefault(p.slug, []).append(p)
    for items in by_slug.values():
        items.sort(key=lambda p: (p.canonical_primary_repo_root, p.slug))
    open_deps, dep_edges, blockers, diags = {}, [], {}, []
    for plan in plans:
        if plan.lifecycle_state == LifecycleState.CLOSED:
            continue
        src_key, targets = plan_key(plan), set()
        for raw_dep in plan.depends_on_plans or ():
            if not raw_dep.strip():
                continue
            target, err = _resolve_single_dep(plan, raw_dep, by_root_slug, by_slug, ridx)
            if err is not None:
                diags.append(err)
                blockers.setdefault(src_key, []).append(err)
            elif target is not None and target.lifecycle_state != LifecycleState.CLOSED:
                tgt_key = plan_key(target)
                targets.add(tgt_key)
                dep_edges.append(ConflictEdge(src_key, tgt_key, "depends_on", ridx.display_plan(target), True))
        open_deps[src_key] = sorted(targets)
    return open_deps, dep_edges, blockers, diags


def _directed_cycle_for_scc(scc: Sequence[str], open_deps: Mapping[str, Sequence[str]]) -> list[str]:
    scc_set = set(scc)
    start = min(scc_set)
    if start in open_deps.get(start, ()):
        return [start, start]
    queue: list[tuple[str, list[str]]] = [
        (nxt, [start, nxt]) for nxt in open_deps.get(start, ()) if nxt in scc_set
    ]
    seen: set[str] = set()
    while queue:
        cur, path = queue.pop(0)
        if cur == start:
            return path
        if cur in seen:
            continue
        seen.add(cur)
        for nxt in open_deps.get(cur, ()):
            if nxt in scc_set and (nxt == start or nxt not in seen):
                queue.append((nxt, [*path, nxt]))
    return [*sorted(scc_set), start]


def _find_cycles(open_deps: Mapping[str, Sequence[str]]) -> list[list[str]]:
    counter, indices, lowlink, on_stack, stack, cycles = 0, {}, {}, set(), [], []

    def _strongconnect(node: str) -> None:
        nonlocal counter
        indices[node] = lowlink[node] = counter
        counter += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in open_deps.get(node, ()):
            if nxt not in open_deps:
                continue
            if nxt not in indices:
                _strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])
        if lowlink[node] == indices[node]:
            scc: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                scc.append(w)
                if w == node:
                    break
            if len(scc) > 1 or node in open_deps.get(node, ()):
                cycles.append(_directed_cycle_for_scc(scc, open_deps))

    for node in sorted(open_deps):
        if node not in indices:
            _strongconnect(node)
    return sorted(cycles)


def _pair_conflict(
    pa: PlanRecord, pb: PlanRecord, touches_map: Mapping[str, list[NormalizedTouch]],
    targets_map: Mapping[str, set[str]], ridx: _RepoIndex,
) -> tuple[str, str] | None:
    ka, kb = plan_key(pa), plan_key(pb)
    ha, hb = pa.canonical_primary_repo_root, pb.canonical_primary_repo_root
    ta, tb = targets_map.get(ka, set()), targets_map.get(kb, set())
    repo_overlaps = (ta & ({hb} | tb)) | (tb & ({ha} | ta))
    if repo_overlaps:
        return "repo", ", ".join(sorted(ridx.repo_label(r) for r in repo_overlaps))
    if ha == hb:
        file_overlaps = find_overlapping_touches(touches_map[ka], touches_map[kb])
        if file_overlaps:
            return "file", ", ".join(file_overlaps)
    return None


def _propagate_blocked(
    ready_keys: Sequence[str], plans_by_key: Mapping[str, PlanRecord], open_deps: Mapping[str, Sequence[str]],
    blockers: dict[str, list[str]], in_flight_unknown: Sequence[str], ridx: _RepoIndex,
) -> None:
    if in_flight_unknown:
        for k in ready_keys:
            blockers.setdefault(k, []).extend(in_flight_unknown)
    for k in ready_keys:
        for dep_k in open_deps.get(k, ()):
            dep_plan = plans_by_key[dep_k]
            dep_disp = ridx.display_plan(dep_plan)
            reason = f"waits on dependency {dep_disp} ({dep_plan.lifecycle_state.value})"
            if reason not in blockers.get(k, ()):
                blockers.setdefault(k, []).append(reason)


def _build_pair_conflicts(
    active_plans: Sequence[PlanRecord], touches_map: Mapping[str, list[NormalizedTouch]],
    targets_map: Mapping[str, set[str]], ridx: _RepoIndex,
) -> tuple[dict[tuple[str, str], tuple[str, str]], list[ConflictEdge]]:
    ordered = sorted(active_plans, key=lambda p: tie_break_key(p, ridx.lower_aliases))
    pair_map: dict[tuple[str, str], tuple[str, str]] = {}
    edges: list[ConflictEdge] = []
    for i, pa in enumerate(ordered):
        ka = plan_key(pa)
        for pb in ordered[i + 1 :]:
            kb = plan_key(pb)
            conflict = _pair_conflict(pa, pb, touches_map, targets_map, ridx)
            if conflict is not None:
                pair_map[(ka, kb)] = pair_map[(kb, ka)] = conflict
                edges.append(ConflictEdge(ka, kb, conflict[0], conflict[1], False))
    return pair_map, edges


def _min_wave_and_reasons(
    key: str, in_flight_keys: Sequence[str], plans_by_key: Mapping[str, PlanRecord],
    pair_map: Mapping[tuple[str, str], tuple[str, str]], ridx: _RepoIndex,
) -> tuple[int, list[str]]:
    min_wave, reasons = 1, []
    for inf_k in in_flight_keys:
        conflict = pair_map.get((key, inf_k))
        if conflict is not None:
            min_wave = max(min_wave, 2)
            reasons.append(f"waits on in-flight {ridx.display_plan(plans_by_key[inf_k])} ({conflict[1]})")
    return min_wave, reasons


def _find_open_wave(
    key: str, start_wave: int, wave_members: Mapping[int, list[str]],
    plans_by_key: Mapping[str, PlanRecord], pair_map: Mapping[tuple[str, str], tuple[str, str]], ridx: _RepoIndex,
) -> tuple[int, list[str]]:
    wave_no, reasons = start_wave, []
    while True:
        slot = [
            f"waits on {ridx.display_plan(plans_by_key[m])} ({pair_map[(key, m)][1]})"
            for m in wave_members.get(wave_no, ()) if (key, m) in pair_map
        ]
        if not slot:
            return wave_no, reasons
        reasons.extend(slot)
        wave_no += 1


def _place_schedulable_waves(
    schedulable_keys: Sequence[str], in_flight_keys: Sequence[str], plans_by_key: Mapping[str, PlanRecord],
    pair_map: Mapping[tuple[str, str], tuple[str, str]], ridx: _RepoIndex,
) -> list[WaveGroup]:
    heap = [(tie_break_key(plans_by_key[k], ridx.lower_aliases), k) for k in schedulable_keys]
    heapq.heapify(heap)
    wave_members: dict[int, list[str]] = {}
    wave_blockers: dict[int, dict[str, list[str]]] = {}
    while heap:
        _, key = heapq.heappop(heap)
        min_wave, reasons = _min_wave_and_reasons(key, in_flight_keys, plans_by_key, pair_map, ridx)
        wave_no, slot_reasons = _find_open_wave(key, min_wave, wave_members, plans_by_key, pair_map, ridx)
        wave_members.setdefault(wave_no, []).append(key)
        dedup = sorted(dict.fromkeys(reasons + slot_reasons))
        if dedup:
            wave_blockers.setdefault(wave_no, {})[key] = dedup
    return [WaveGroup(w, f"Wave {w}", wave_members[w], wave_blockers.get(w, {})) for w in sorted(wave_members)]


def compute_schedule(
    snapshot: BoardSnapshot, *, config_path: Path | None = None, repo_aliases: Mapping[str, str] | None = None,
) -> ScheduleResult:
    """Build conflict/dependency graph and assign plans to lanes and parallel waves."""
    aliases, cfg_diags = _load_aliases(config_path, repo_aliases)
    repos_sorted = sorted(snapshot.repos, key=lambda r: (r.repo_id, r.canonical_primary_repo_root))
    if snapshot.scheduling_unsafe:
        diags = list(snapshot.diagnostics) + cfg_diags
        guard = "scheduling_unsafe: snapshot unstable; no execution waves emitted"
        if guard not in diags:
            diags.append(guard)
        out = BoardSnapshot(snapshot.generated_at, repos_sorted, list(snapshot.plans), [], [], diags, True, snapshot.schema_version)
        return ScheduleResult(snapshot=out, diagnostics=diags, scheduling_unsafe=True)

    ridx = _build_repo_index(snapshot, aliases)
    plans_sorted = sorted(snapshot.plans, key=lambda p: tie_break_key(p, ridx.lower_aliases))
    plans_by_key = {plan_key(p): p for p in plans_sorted}
    targets_map, blockers, target_diags, in_flight_unknown = _resolve_target_repos(plans_sorted, ridx)
    open_deps, dep_edges, dep_blockers, dep_diags = _resolve_dependencies(plans_sorted, ridx)
    for k, msgs in dep_blockers.items():
        blockers.setdefault(k, []).extend(msgs)
    cycles = _find_cycles(open_deps)
    cycle_diags: list[str] = []
    for cyc in cycles:
        msg = f"dependency_cycle: {' -> '.join(ridx.display_plan(plans_by_key[k]) for k in cyc)}"
        cycle_diags.append(msg)
        for k in cyc:
            blockers.setdefault(k, []).append(msg)

    in_flight_keys = [plan_key(p) for p in plans_sorted if p.lifecycle_state == LifecycleState.IN_FLIGHT]
    ready_keys = [plan_key(p) for p in plans_sorted if p.lifecycle_state == LifecycleState.READY]
    harden_keys = [plan_key(p) for p in plans_sorted if p.lifecycle_state in _HARDEN_STATES]
    closeout_keys = [plan_key(p) for p in plans_sorted if p.lifecycle_state == LifecycleState.NEEDS_CLOSEOUT]
    closed_keys = [plan_key(p) for p in plans_sorted if p.lifecycle_state == LifecycleState.CLOSED]
    _propagate_blocked(ready_keys, plans_by_key, open_deps, blockers, in_flight_unknown, ridx)
    blocked_keys = [k for k in ready_keys if k in blockers]
    schedulable_keys = [k for k in ready_keys if k not in blockers]

    active_plans = [plans_by_key[k] for k in in_flight_keys + schedulable_keys]
    touches_map = {plan_key(p): parse_touches(p.touches, p.repo_id, p.canonical_primary_repo_root) for p in active_plans}
    pair_map, pair_edges = _build_pair_conflicts(active_plans, touches_map, targets_map, ridx)
    waves = _place_schedulable_waves(schedulable_keys, in_flight_keys, plans_by_key, pair_map, ridx)
    all_conflicts = sorted(dep_edges + pair_edges, key=lambda e: (e.source_key, e.target_key, e.kind, e.detail, e.directed))
    all_diags = list(snapshot.diagnostics) + cfg_diags + target_diags + dep_diags + cycle_diags
    blocked_reasons = {k: sorted(dict.fromkeys(blockers[k])) for k in blocked_keys}
    out_snap = BoardSnapshot(
        snapshot.generated_at, repos_sorted, plans_sorted, waves, all_conflicts, all_diags, False, snapshot.schema_version,
    )
    return ScheduleResult(
        out_snap, in_flight_keys, waves, blocked_keys, blocked_reasons, harden_keys,
        closeout_keys, closed_keys, all_conflicts, all_diags, cycles, False,
    )


def schedule_board(
    snapshot: BoardSnapshot, *, config_path: Path | None = None, repo_aliases: Mapping[str, str] | None = None,
) -> BoardSnapshot:
    """Return a ``BoardSnapshot`` populated with waves, conflicts, and diagnostics."""
    return compute_schedule(snapshot, config_path=config_path, repo_aliases=repo_aliases).snapshot
